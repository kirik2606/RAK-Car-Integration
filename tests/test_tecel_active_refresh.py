"""Reproduce the parked Tecel case without a live provider or real car."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from test_client import Client, FakeSocket, client_module


class ActiveRefresh(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.disconnects = []
        self.c = Client("test@example.invalid", "synthetic",
                        lambda d, data: self.events.append((d, data)),
                        lambda: self.disconnects.append(True), allow_commands=True)
        self.aux = FakeSocket()
        self.connects = 0
        self.open_calls = []
        self.watch_reply = {}
        self.handshake = {}
        async def negotiate(*args, **kwargs):
            self.open_calls.append("negotiate")
            return {"connectionToken": "aux-fixture"}, {}
        async def connect(*args, **kwargs):
            self.open_calls.append("connect")
            self.connects += 1
            if self.aux.closed:
                self.aux = FakeSocket()
                self.aux.send = send
            return self.aux
        async def send(value):
            frame = json.loads(value.rstrip("\x1e"))
            self.aux.sent.append(frame)
            if "protocol" in frame:
                if self.handshake is not None:
                    self.aux.messages.put_nowait(json.dumps(self.handshake)+"\x1e")
            elif frame.get("target") == "WatchDevice" and self.watch_reply is not None:
                self.aux.messages.put_nowait(json.dumps({"type":3, "invocationId":frame["invocationId"],
                                                        "result": self.watch_reply})+"\x1e")
        self.c.http.request = negotiate
        self.c.http.connect = connect
        self.aux.send = send
        self.s = self.c.websocket = FakeSocket()
        self.c.devices = [{"device_id": n, "possible_commands": ["GuardOn", "GuardOff"]} for n in (1, 2)]
        self.c.watch_confirmed = self.c._session_discovered = self.c.running = True
        self.old = (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat()
        self.event(1, guard="SafeGuardOn", ignition_switch="EngineOff", accum_voltage=12.1, last_device_exchange_time=self.old)
        self.event(2, guard="SafeGuardOn", last_device_exchange_time=self.old)
        self.settings = patch.multiple(client_module, ACTIVE_REFRESH_SECONDS=.06,
                                       ACTIVE_ACK_TIMEOUT=.035, ACTIVE_REFRESH_CHECK=.005,
                                       ACTIVE_RETRY_DELAY=.01, MANUAL_WATCH_SETUP_WAIT=.01, MANUAL_WATCH_DATA_WAIT=.01)
        self.settings.start()

    async def asyncTearDown(self):
        self.c.running = False
        await self.c._disconnect()
        self.settings.stop()

    def event(self, device, **fields):
        self.c.handle_event_object([{"device_id": device, "device_state": fields}])

    def active_frames(self):
        return [f for f in self.aux.sent if f.get("target") == "WatchDevice"
                and f["arguments"][0].get("keep_offline") is False]

    async def manual(self, authorize=lambda: True):
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, authorize), "accepted")
        await self.c._manual_watch_task
        self.assertEqual(self.s.sent[0]["target"], "RequestCachedState")
        await self.c._handle_record({"type": 3, "invocationId": self.s.sent[0]["invocationId"]})
        await asyncio.sleep(.025)

    async def test_issue13_primary_snapshot_from_active_watch_needs_no_cache_rpc(self):
        normal_send = self.aux.send
        async def send(value):
            await normal_send(value)
            if json.loads(value.rstrip("\x1e")).get("target") == "WatchDevice":
                # Simulate the full-status fan-out on the primary socket.
                self.event(1, guard="SafeGuardOn", accum_voltage=12.1, last_device_exchange_time=self.old)
                self.event(1, ignition_switch="EngineOff", last_device_exchange_time=self.old)
        self.aux.send = send
        before = self.c.field_observed_at[1].copy()
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        await asyncio.sleep(.025)
        self.assertEqual(len(self.active_frames()), 1)
        self.assertEqual(self.s.sent, [])
        self.assertEqual(self.c.field_observed_at[1], before)
        self.assertFalse(self.s.closed)

    async def test_issue13_reuse_uses_primary_receipt_without_new_watch(self):
        normal_send = self.aux.send
        async def send(value):
            await normal_send(value)
            if json.loads(value.rstrip("\x1e")).get("target") == "WatchDevice":
                self.event(1, guard="SafeGuardOn", ignition_switch="EngineOff", last_device_exchange_time=self.old)
        self.aux.send = send
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        await asyncio.sleep(.005)
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "reused")
        self.event(1, guard="SafeGuardOn", ignition_switch="EngineOff", last_device_exchange_time=self.old)
        self.assertIsNone(self.c._manual_watch_task)
        self.assertEqual(len(self.active_frames()), 1)
        self.assertFalse(self.s.sent)

    async def test_issue13_reuse_confirmed_delivered_window_only_resets_timer(self):
        normal_send = self.aux.send
        async def send(value):
            await normal_send(value)
            if json.loads(value.rstrip("\x1e")).get("target") == "WatchDevice":
                self.event(1, guard="SafeGuardOn", ignition_switch="EngineOff", last_device_exchange_time=self.old)
        self.aux.send = send
        with patch.object(client_module, "ACTIVE_REFRESH_SECONDS", .2):
            self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
            await self.c._manual_watch_task
            await asyncio.sleep(.005)
            self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "reused")
            # No new WatchDevice, no new initial status packet is expected.
            await asyncio.sleep(.035)
            self.assertEqual(len(self.active_frames()), 1)
            self.assertFalse(self.s.sent)

    async def test_issue13_one_status_is_not_a_complete_refresh(self):
        normal_send = self.aux.send
        async def send(value):
            await normal_send(value)
            if json.loads(value.rstrip("\x1e")).get("target") == "WatchDevice":
                self.event(1, guard="SafeGuardOn", last_device_exchange_time=self.old)
        self.aux.send = send
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        self.assertEqual([x["target"] for x in self.s.sent], ["RequestCachedState"])

    async def test_issue13_missing_valid_selected_status_falls_back_once(self):
        normal_send = self.aux.send
        async def send(value):
            await normal_send(value)
            if json.loads(value.rstrip("\x1e")).get("target") == "WatchDevice":
                self.event(2, guard="SafeGuardOn", last_device_exchange_time=self.old)
                self.event(1, connection_state="Connected", accum_voltage=-999,
                           last_device_exchange_time=self.old)
                self.event(1, accum_voltage="unknown", last_device_exchange_time=self.old)
        self.aux.send = send
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        self.assertEqual([x["target"] for x in self.s.sent], ["RequestCachedState"])
        self.assertEqual(self.s.sent[0]["arguments"], [{"device_id": 1}])
        self.assertEqual(len(self.active_frames()), 1)

    async def test_stale_cache_uses_distinct_authenticated_socket_only_selected_vehicle(self):
        old_receipt = self.c.field_observed_at[1]["accum_voltage"]
        await self.manual()
        self.assertEqual(self.open_calls, ["negotiate", "connect"])
        self.assertEqual([f.get("target", "handshake") for f in self.aux.sent], ["handshake","WatchDevice"])
        self.assertEqual([f["arguments"] for f in self.active_frames()],
                         [[{"device_ids": [1], "keep_offline": False}]])
        self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOn")  # ACK is not data
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "reused")
        # Separate simultaneous cars are covered using distinct sockets in
        # test_tecel_active_window rather than reusing this one-socket fixture.
        stamp = datetime.now(timezone.utc).isoformat()
        self.event(1, guard="SafeGuardOff", last_device_exchange_time=stamp)
        await asyncio.sleep(.08)
        self.event(1, guard="SafeGuardOn", last_device_exchange_time=self.old)
        self.assertTrue(self.aux.closed)
        self.assertFalse(self.s.closed)
        self.assertTrue(self.c.watch_confirmed)
        self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOff")
        self.assertEqual(self.c.field_observed_at[1]["accum_voltage"], old_receipt)
        self.assertEqual(self.c.device_states[2]["guard"], "SafeGuardOn")
        self.assertFalse(self.disconnects)
        self.assertEqual([f["target"] for f in self.s.sent], ["RequestCachedState"])

    async def test_timestamp_only_or_malformed_payload_does_not_prevent_wake(self):
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        self.event(1, accum_voltage=-999, last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        await asyncio.sleep(.025)
        self.assertEqual(len(self.active_frames()), 1)
        self.assertEqual(self.c.device_states[1]["accum_voltage"], 12.1)

    async def test_manual_refresh_stays_active_with_fresh_packet(self):
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        self.event(1, guard="SafeGuardOff", last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        await asyncio.sleep(.025)
        self.assertEqual(len(self.active_frames()), 1)
        self.assertFalse(self.aux.closed)

    async def test_accepted_command_without_new_state_activates_without_repeating_actuator(self):
        command = asyncio.create_task(self.c.send_command(1, "GuardOff"))
        await asyncio.sleep(0)
        await self.c._handle_record({"type": 3, "invocationId": self.s.sent[0]["invocationId"],
                                     "result": {"success": True}})
        self.assertTrue(await command)
        plan = self.c._post[1]
        plan.handle.cancel()
        plan.started -= 5
        await self.c._read_post(1, plan)
        await asyncio.sleep(.025)
        self.assertEqual([f["target"] for f in self.s.sent],
                         ["GuardOff", "RequestCachedState"])
        self.assertEqual(self.active_frames()[0]["arguments"], [{"device_ids": [1], "keep_offline": False}])

    async def test_revocation_before_fallback_prevents_active_watch(self):
        allowed = True
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: allowed), "accepted")
        # Revoke the grant before either queued operation executes.
        allowed = False
        await self.c._manual_watch_task
        await asyncio.sleep(.025)
        self.assertFalse(self.active_frames())

    async def test_rate_limit_on_cache_never_escalates(self):
        # The independent active negotiation may already be in progress when
        # the primary cache refusal arrives. It must not send a Watch after it.
        entered, release = asyncio.Event(), asyncio.Event()
        negotiate = self.c.http.request
        async def hold(*args, **kwargs):
            entered.set()
            await release.wait()
            return await negotiate(*args, **kwargs)
        self.c.http.request = hold
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        await entered.wait()
        await self.c._handle_record({"type": 3, "invocationId": self.s.sent[0]["invocationId"],
                                     "result": {"statusCode": 429}})
        release.set()
        await asyncio.sleep(.025)
        self.assertFalse(self.active_frames())
        self.assertFalse(self.s.closed)

    async def test_active_denial_leaves_economy_and_disables_repeat(self):
        self.watch_reply = {"statusCode": 403}
        await self.manual()
        await asyncio.sleep(.08)
        self.assertFalse(self.s.closed)
        self.assertTrue(self.c.watch_confirmed)
        self.assertTrue(self.c._active_denied)
        self.assertFalse(self.s.closed)

    async def test_command_push_cancels_cache_plan_not_active_connection(self):
        task = asyncio.create_task(self.c.send_command(1, "GuardOff"))
        await asyncio.sleep(0)
        await self.c._handle_record({"type": 3, "invocationId": self.s.sent[0]["invocationId"],"result":True})
        self.assertTrue(await task)
        plan = self.c._post[1]
        plan.handle.cancel()
        plan.started -= 5
        await self.c._read_post(1, plan)
        self.event(1, guard="SafeGuardOff", last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        await asyncio.sleep(.025)
        self.assertEqual(len(self.active_frames()), 1)
        self.assertFalse(self.aux.closed)
        self.assertNotIn(1, self.c._post)

    async def test_catalog_removal_during_wake_is_not_revived_by_auxiliary(self):
        await self.manual()
        self.c.get_devices_invocation_id = "discovery"
        await self.c._handle_record({"type": 3, "invocationId": "discovery",
                                     "result": {"data": {"devices": [self.c.devices[0]]}}})
        self.assertNotIn(2, self.c.device_states)
        self.assertNotIn(2, self.c.field_observed_at)
        self.assertEqual(self.c.websocket.sent[-1]["arguments"], [{"device_ids": [1], "keep_offline": True}])
        await asyncio.sleep(.08)
        self.assertTrue(self.aux.closed)
        self.assertFalse(self.s.closed)

    async def test_recent_but_unchanged_cache_still_activates(self):
        recent = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        self.event(1, guard="SafeGuardOn", last_device_exchange_time=recent)
        await self.manual()
        self.assertEqual(len(self.active_frames()), 1)
        self.assertEqual(self.c.device_states[1]["last_device_exchange_time"], recent)

    async def test_initial_cache_only_is_not_a_post_request_packet(self):
        # A first-open request might have no accepted per-car snapshot yet.
        for table in (self.c.device_states, self.c.field_observed_at,
                      self.c.field_observed_monotonic, self.c._split):
            table.pop(1, None)
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        self.event(1, guard="SafeGuardOn", last_device_exchange_time=self.old)
        await self.c._handle_record({"type": 3, "invocationId": self.s.sent[0]["invocationId"]})
        await asyncio.sleep(.025)
        self.assertEqual(len(self.active_frames()), 1)

    async def test_genuine_new_exchange_keeps_field_provenance_without_ending_watch(self):
        self.event(1, inside_temp=12, geo_ext={"gnss_sat_used":4, "gnss_height":10},
                   last_device_exchange_time=(datetime.now(timezone.utc)-timedelta(seconds=5)).isoformat())
        before = self.c.field_observed_at[1].copy()
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        stamp = datetime.now(timezone.utc).isoformat()
        self.event(1, guard="SafeGuardOn", accum_voltage=12.1, geo_ext={"gnss_sat_used":4},
                   last_device_exchange_time=stamp)
        await asyncio.sleep(.025)
        self.assertEqual(len(self.active_frames()), 1)
        self.assertFalse(self.aux.closed)
        self.assertEqual(self.c.device_states[1]["last_device_exchange_time"], stamp)
        self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOn")
        self.assertEqual(self.c.device_states[1]["accum_voltage"], 12.1)
        receipts = self.c.field_observed_at[1].copy()
        for key in ("guard", "accum_voltage", "geo_ext.gnss_sat_used"):
            self.assertGreater(receipts[key], before[key])
            self.assertLessEqual(self.c.packet_provenance(1)[key][0], receipts[key])
        for key in ("inside_temp", "geo_ext.gnss_height"):
            self.assertEqual(receipts[key], before[key])
        self.event(1, guard="SafeGuardOn", accum_voltage=12.1, geo_ext={"gnss_sat_used":4},
                   last_device_exchange_time=stamp)
        self.assertEqual(self.c.field_observed_at[1], receipts)

    async def test_late_command_preserves_active_socket_for_both_reads(self):
        from types import SimpleNamespace
        now = 100.0
        with patch.object(client_module, "time", SimpleNamespace(monotonic=lambda: now)), \
                patch.object(client_module, "ACTIVE_REFRESH_SECONDS", 30):
            await self.manual()
            now = 119.0
            task = asyncio.create_task(self.c.send_command(1, "GuardOff"))
            await asyncio.sleep(0)
            await self.c._handle_record({"type": 3, "invocationId": self.s.sent[-1]["invocationId"],
                                         "result": {}})
            self.assertTrue(await task)
            plan = self.c._post[1]
            for now in (124.0, 134.0):
                await asyncio.sleep(.025)
                self.assertFalse(self.s.closed)
                self.assertFalse(self.aux.closed)
                plan.handle.cancel()
                await self.c._read_post(1, plan)
                await self.c._handle_record({"type": 3, "invocationId": self.s.sent[-1]["invocationId"]})
            self.assertEqual([f["target"] for f in self.s.sent],
                             ["RequestCachedState", "GuardOff", "RequestCachedState", "RequestCachedState"])
            self.event(1, guard="SafeGuardOff", last_device_exchange_time=datetime.now(timezone.utc).isoformat())
            self.assertNotIn(1, self.c._post)
            now = 148.99
            await asyncio.sleep(.025)
            self.assertFalse(self.aux.closed)
            now = 149.0
            await asyncio.sleep(.025)
            self.assertFalse(self.s.closed)
            self.assertTrue(self.aux.closed)
            self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOff")
            self.assertEqual(self.connects, 1)

    async def test_late_command_without_state_releases_at_its_deadline(self):
        from types import SimpleNamespace
        now = 100.0
        with patch.object(client_module, "time", SimpleNamespace(monotonic=lambda: now)), \
                patch.object(client_module, "ACTIVE_REFRESH_SECONDS", 30):
            await self.manual()
            now = 119.0
            task = asyncio.create_task(self.c.send_command(1, "GuardOff"))
            await asyncio.sleep(0)
            await self.c._handle_record({"type": 3, "invocationId": self.s.sent[-1]["invocationId"],
                                         "result": {}})
            self.assertTrue(await task)
            now = 148.9
            await asyncio.sleep(.025)
            self.assertFalse(self.s.closed)
            self.assertFalse(self.aux.closed)
            now = 149.0
            await asyncio.sleep(.025)
            self.assertFalse(self.s.closed)
            self.assertTrue(self.aux.closed)
            self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOn")
            self.assertEqual([f["target"] for f in self.s.sent].count("GuardOff"), 1)
            self.assertEqual(self.connects, 1)

    async def test_unauthorized_upgrade_never_reauthenticates_or_changes_primary(self):
        async def denied(*args, **kwargs):
            raise client_module.TokenRejected("synthetic", status=401)
        self.c.http.connect = denied
        self.c.auth_token = "synthetic-token"
        await self.manual()
        self.assertEqual(self.c.auth_token, "synthetic-token")
        self.assertTrue(self.c.watch_confirmed)
        self.assertTrue(self.c._active_denied)
        self.assertFalse(self.s.closed)

    async def test_auxiliary_ack_timeout_replay_and_secondary_only_never_publish(self):
        self.watch_reply = None
        await self.manual()
        count = self.c.received_events
        self.aux.messages.put_nowait('{"type":3,"invocationId":"wrong"}\x1e')
        self.aux.messages.put_nowait(json.dumps({"type":1,"target":"EventObject","arguments":[
            {"device_id":1,"device_state":{"guard":"SafeGuardOff",
             "last_device_exchange_time":datetime.now(timezone.utc).isoformat()}}]})+'\x1e')
        await asyncio.sleep(.08)
        self.assertTrue(self.aux.closed)
        self.assertTrue(self.c.watch_confirmed)
        self.assertEqual(self.c.received_events, count)
        self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOn")
        self.assertNotIn("active_refresh_ack", [e["event"] for e in self.c.event_log.report()])

    async def test_disconnect_pending_handshake_closes_both_and_cancels_wake(self):
        self.handshake = None
        await self.manual()
        self.assertEqual(self.connects, 1)
        self.assertFalse(self.active_frames())
        await self.c._disconnect()
        self.assertTrue(self.s.closed and self.aux.closed)
        self.assertFalse(self.c._active_refreshes)

    async def test_secondary_alternate_refusals_do_not_become_ack(self):
        for result in ({"accepted":False}, {"status":"denied"}, {"success":False}):
            with self.subTest(result=result):
                self.c._active_retry_at = 0
                self.c._cache_windows.clear()
                self.c._manual_watch_invocation = None
                self.watch_reply = result
                self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
                active = self.c._active_refreshes[1].task
                await self.c._manual_watch_task
                await active
                self.assertTrue(self.c.watch_confirmed)
                self.assertFalse(self.s.closed)
                self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOn")
                self.assertNotIn("active_refresh_ack", [e["event"] for e in self.c.event_log.report()])

    async def test_primary_teardown_stops_admission_before_secondary_close_finishes(self):
        closing, release = asyncio.Event(), asyncio.Event()
        async def close():
            closing.set()
            await release.wait()
            self.aux.closed = True
        self.aux.close = close
        await self.manual()
        teardown = asyncio.create_task(self.c._disconnect())
        try:
            async with asyncio.timeout(1):
                await closing.wait()
            self.assertFalse(self.c.vehicle_refresh_supported(1))
            self.assertEqual(await self.c.async_request_vehicle_refresh(2, lambda: True), "unavailable")
            self.assertFalse(self.c.command_available(1, "GuardOff"))
        finally:
            release.set()
            await teardown

    async def test_primary_fresh_packet_must_not_hide_auxiliary_refusal_in_flight(self):
        normal_send = self.aux.send
        async def send(value):
            await normal_send(value)
            if '"WatchDevice"' in value:
                # The two connections are independent. Fresh primary data can
                # arrive as the wake send finishes, before its own completion.
                self.event(1, guard="SafeGuardOff", ignition_switch="EngineOff", last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        self.aux.send = send
        self.watch_reply = {"statusCode":403}
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        self.assertFalse(self.s.sent)  # Primary status arrived independently of the refusal.
        await asyncio.sleep(.075)
        self.assertTrue(self.c._active_denied)
        self.assertFalse(self.s.closed)
        self.assertEqual(self.c.device_states[1]["guard"], "SafeGuardOff")

    async def test_late_command_does_not_cancel_an_already_active_manual_wake_early(self):
        # The accepted action resets the same auxiliary's idle deadline.
        # Target telemetry never interrupts that explicit window.
        with patch.object(client_module, "ACTIVE_REFRESH_SECONDS", 1.0):
            await self.manual()
            command = asyncio.create_task(self.c.send_command(1, "GuardOff"))
            await asyncio.sleep(0)
            await self.c._handle_record({"type":3, "invocationId":self.s.sent[-1]["invocationId"],"result":True})
            self.assertTrue(await command)
            await asyncio.sleep(.32)
            self.assertFalse(self.aux.closed)
            self.assertFalse(self.s.closed)
            self.event(1, guard="SafeGuardOff", last_device_exchange_time=datetime.now(timezone.utc).isoformat())
            await asyncio.sleep(.32)
            self.assertFalse(self.aux.closed)
            await asyncio.sleep(.45)
            self.assertTrue(self.aux.closed)
