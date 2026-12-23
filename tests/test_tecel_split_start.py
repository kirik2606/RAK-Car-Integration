"""Partial EventObject observations exercise the real manual-only Tecel send path."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
import test_tecel_autostart as fixture


class SplitStartTests(IsolatedAsyncioTestCase):
    asyncSetUp = fixture.TecelAutostartTests.asyncSetUp
    asyncTearDown = fixture.TecelAutostartTests.asyncTearDown
    patch = fixture.TecelAutostartTests.patch

    def anchor(self, seconds=-1, device=42):
        stamp = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
        self.patch(device, autolaunch="EnabledNormalStop", last_device_exchange_time=stamp)
        return stamp

    def finish(self, device=42, **extra):
        self.patch(device, ignition_switch="EngineOffNoKey", rpm=0, autolaunch_ready="On", **extra)

    def sleep_vehicle(self):
        self.monotonic_now += 900
        self.patch(connected=True, last_device_exchange_time=datetime.now(timezone.utc).isoformat())

    def parked_settings(self):
        self.client.devices[0].update(permissions={"Control": True}, possible_commands={
            "autolaunchOnSettings": True, "autolaunchOffSettings": True, "autolaunchProlongate": True})

    async def test_real_partial_settings_only_single_request_no_watch_or_freshening(self):
        self.parked_settings()
        self.anchor()
        phase_time = self.client.field_observed_monotonic[42]["remote_start_phase"]
        self.finish()
        stop_time = self.client.field_observed_monotonic[42]["rpm"]
        self.sleep_vehicle()
        self.assertEqual(self.client.field_observed_monotonic[42]["remote_start_phase"], phase_time)
        self.assertEqual(self.client.field_observed_monotonic[42]["rpm"], stop_time)
        self.assertNotEqual(stop_time, phase_time)
        self.assertFalse(self.client.command_available(42, "AutolaunchOn"))
        proof = self.client.retained_manual_start_proof(42)
        self.assertIsNotNone(proof)
        task = asyncio.create_task(self.client.send_retained_manual_start(42, proof))
        await asyncio.sleep(0)
        self.assertEqual([x["target"] for x in self.socket.sent], ["AutolaunchOn"])
        await self.client._handle_record({"type":3, "invocationId":self.socket.sent[0]["invocationId"],"result":False})
        self.assertFalse(await task)
        self.assertFalse(await self.client.send_retained_manual_start(42, proof))
        self.assertEqual(len(self.socket.sent), 1)

    def test_explicit_action_list_also_accepts_bounded_split(self):
        stamp = self.anchor()
        self.finish(last_device_exchange_time=stamp)
        self.sleep_vehicle()
        self.assertTrue(self.client.retained_manual_start_ready(42))

    async def test_expired_or_divergent_or_malformed_stamp_cannot_combine(self):
        for kind in ("expired","new","old","bad","null","other-device","no-anchor","future","replay","veto"):
            with self.subTest(kind=kind):
                client = self.client
                stamp = (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
                self.patch(autolaunch_ready="Off")
                if kind=="no-anchor":
                    self.patch(last_device_exchange_time=stamp, accum_voltage=12.4)
                    self.patch(autolaunch="EnabledNormalStop")
                else:
                    self.anchor(seconds=8 if kind=="future" else -2)
                if kind=="expired":
                    self.monotonic_now += 5.0
                if kind=="replay":
                    client._cache_windows[42] = (self.monotonic_now+3, datetime.now(timezone.utc))
                if kind=="veto":
                    self.patch(hood="Open")
                    self.patch(hood="Close")
                extra = {"new":stamp,"old":(datetime.now(timezone.utc)-timedelta(seconds=30)).isoformat(),
                         "bad":"not-a-time","null":None}
                self.finish(device=43 if kind=="other-device" else 42,
                            **({"last_device_exchange_time":extra[kind]} if kind in extra else {}))
                self.sleep_vehicle()
                self.assertFalse(client.retained_manual_start_ready(42))
                # Start each independent trace with a distinct authenticated generation.
                await client._disconnect()
                self.socket = client.websocket = fixture.FakeSocket()
                client._session_discovered = client.watch_confirmed = True

    async def test_disconnect_splits_generations(self):
        self.anchor()
        await self.client._disconnect()
        self.socket = self.client.websocket = fixture.FakeSocket()
        self.client._session_discovered = self.client.watch_confirmed = True
        self.finish()
        self.sleep_vehicle()
        self.assertIsNone(self.client.retained_manual_start_proof(42))

    def test_unrelated_stamped_ping_cannot_seed_or_renew_a_group(self):
        stamp = self.anchor(seconds=-2)
        self.monotonic_now += 4
        self.patch(connected=True, last_device_exchange_time=stamp)
        self.monotonic_now += 1
        self.finish()
        self.sleep_vehicle()
        self.assertIsNone(self.client.retained_manual_start_proof(42))
        newer = datetime.now(timezone.utc).isoformat()
        self.patch(connected=True, last_device_exchange_time=newer)
        self.patch(autolaunch="EnabledNormalStop", last_device_exchange_time=newer)
        self.finish(last_device_exchange_time=newer)
        self.sleep_vehicle()
        self.assertIsNone(self.client.retained_manual_start_proof(42))

    def test_strict_bound_includes_just_below_five_seconds(self):
        self.anchor()
        self.monotonic_now += 4.998
        self.finish()  # fixture delivers at +4.999 s
        self.sleep_vehicle()
        self.assertIsNotNone(self.client.retained_manual_start_proof(42))

    async def test_manual_watch_ack_and_post_ack_replay_do_not_create_split_proof(self):
        self.anchor()
        self.assertEqual(await self.client.async_request_vehicle_refresh(42, lambda: True), "accepted")
        await self.client._manual_watch_task
        request = self.socket.sent[0]
        self.assertEqual(request["target"], "RequestCachedState")
        await self.client._handle_record({"type":3, "invocationId":request["invocationId"],"result":True})
        self.finish()
        self.sleep_vehicle()
        self.assertIsNone(self.client.retained_manual_start_proof(42))
        self.assertEqual(len(self.socket.sent), 1)

    async def test_post_command_economy_renewal_is_not_provider_proof(self):
        self.anchor()
        self.client._command_refresh_targets[42] = ("GuardOn", self.monotonic_now)
        async def no_wait(_):
            return
        with patch.object(fixture.client_module.asyncio, "sleep", no_wait):
            await self.client._refresh_after_command(self.socket)
        self.assertEqual([frame["target"] for frame in self.socket.sent], ["RequestCachedState"])
        last = self.socket.sent[-1]
        await self.client._handle_record({"type":3, "invocationId":last["invocationId"], "result":True})
        self.finish()
        self.sleep_vehicle()
        self.assertIsNone(self.client.retained_manual_start_proof(42))

    def test_explicit_recovery_requires_new_positive_exchange(self):
        self.parked_settings()
        self.anchor(seconds=-4)
        self.finish(connection_state="ConnectFailed", connected=True)
        self.patch(connection_state="Connected")
        self.monotonic_now += 121
        self.assertIsNone(self.client.retained_manual_start_proof(42))
        self.anchor(seconds=-2)
        self.finish()
        self.sleep_vehicle()
        self.assertIsNotNone(self.client.retained_manual_start_proof(42))

    def test_connect_failed_cannot_be_overridden_by_connected_or_heartbeat(self):
        self.parked_settings()
        self.anchor()
        self.finish(connection_state="ConnectFailed", connected=True)
        self.sleep_vehicle()
        self.assertFalse(self.client.retained_manual_start_ready(42))
        self.assertEqual(self.client.retained_start_diagnostic(42), "provider_connection_failed")

    def test_provider_event_cannot_override_discovery_with_new_rights_or_hide_its_deny(self):
        self.parked_settings()
        self.anchor()
        self.finish()
        self.sleep_vehicle()
        self.assertIsNotNone(self.client.retained_manual_start_proof(42))
        # A later per-device command denial cannot be overridden by cached discovery.
        self.patch(possible_commands={"autolaunchOn":False})
        self.assertIsNone(self.client.retained_manual_start_proof(42))
        self.assertEqual(self.client.retained_start_diagnostic(42), "provider_action_denied")
        self.patch(permissions={"Control":False})
        self.assertEqual(self.client.retained_start_diagnostic(42), "control_denied")

    def test_settings_never_override_explicit_denial_or_unknown_control(self):
        self.parked_settings()
        self.anchor()
        self.finish()
        self.sleep_vehicle()
        d = self.client.devices[0]
        caps = d["possible_commands"]
        for permissions, capability in ((None,caps), ({"Control":False},caps), ({"Control":"true"},caps),
                ({"Control":True},{**caps,"autolaunchOn":False}),
                ({"Control":True},{**caps,"AutolaunchOn":None}), ({"Control":True},["GuardOff"]),
                ({"Control":True},{"unknown":True}),
                ({"Control":True},{"autolaunchOnSettings":None,"autolaunchOffSettings":True})):
            with self.subTest(permissions=permissions,capability=capability):
                d.update(permissions=permissions,possible_commands=capability)
                self.assertIsNone(self.client.retained_manual_start_proof(42))
