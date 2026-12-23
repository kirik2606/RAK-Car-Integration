"""Tecel remote-start phase, through the actual provider event and dispatch path."""
import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_client import Client, FakeSocket, client_module


class TecelAutostartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Simulate a recently booted runner. Age observations by advancing only
        # the client's clock; do not make real receipt timestamps negative or
        # replace the asyncio loop's monotonic clock.
        self.monotonic_now = 20.0
        self.enterContext(patch.object(client_module, "time", SimpleNamespace(
            monotonic=lambda: self.monotonic_now, time=time.time)))
        self.events = []
        self.client = Client("test@example.invalid", "synthetic",
                             lambda d, s: self.events.append((d, s)), allow_commands=True)
        self.socket = self.client.websocket = FakeSocket()
        self.client.devices = [{"device_id": d, "possible_commands": [
            "AutolaunchOn", "AutolaunchOff", "AutolaunchProlongate"]} for d in (42, 43)]
        self.client._session_discovered = self.client.watch_confirmed = True

    async def asyncTearDown(self):
        await self.client._disconnect()

    def patch(self, device=42, **patch):
        self.monotonic_now += 0.001  # Distinct received order for consecutive provider frames.
        self.client.handle_event_object([{"device_id": device, "device_state": patch}])

    def phase(self, device=42):
        state = self.client.device_states[device]
        return state.get("remote_start_phase"), state.get("remote_start")

    def test_confirmed_phases_are_separate_from_running_engine(self):
        for raw, phase, session, engine in (
            ("EnabledNormalStop", "off", False, "EngineOff"),
            ("EnabledStarting", "starting", None, "EngineOff"),
            ("EnabledStarted", "on", True, "EngineStarted"),
        ):
            with self.subTest(raw=raw):
                self.patch(autolaunch=raw, ignition_switch=engine)
                self.assertEqual(self.phase(), (phase, session))
                self.assertEqual(self.client.device_states[42]["autolaunch"], raw)
                wall = self.client.field_observed_at[42]
                self.assertEqual(wall["remote_start"], wall["remote_start_phase"])
                self.assertIs(self.client.device_states[42]["engine_running"], engine=="EngineStarted")
        self.patch(autolaunch="EnabledFutureStarted", ignition_switch="EngineStarted",
                   remote_start=True, remote_start_phase="on")
        self.assertEqual(self.phase(), (None,None))

    async def test_old_app_and_native_routes_never_repeat_start_during_starting(self):
        self.patch(autolaunch="EnabledStarting", ignition_switch="EngineOff", rpm=0)
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOn"))
        self.assertFalse(self.client.command_available(42, "AutolaunchOn"))
        self.assertFalse(await self.client.send_command(42, "AutolaunchOn", timeout=.001, manual=True))
        self.assertFalse(await self.client.send_command(42, "AutolaunchOn", timeout=.001))
        self.assertEqual(self.socket.sent, [])
        self.patch(43, autolaunch="EnabledNormalStop", ignition_switch="EngineOff", rpm=0)
        self.assertTrue(self.client.manual_command_available(43, "AutolaunchOn"))

    def test_stop_requires_fresh_explicit_active_and_source_access(self):
        self.patch(ignition_switch="EngineStarted", rpm=1200)
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOff"))
        self.patch(autolaunch="EnabledStarted")
        self.assertTrue(self.client.manual_command_available(42, "AutolaunchOff"))
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOn"))
        self.client.devices[0]["permissions"] = {"Control": False}
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOff"))
        self.client.devices[0].pop("permissions")
        self.monotonic_now += 121.0
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOff"))

    def test_older_provider_clock_and_unstamped_repeat_do_not_renew_phase(self):
        now = datetime.now(timezone.utc)
        self.patch(autolaunch="EnabledStarted", last_device_exchange_time=now.isoformat())
        first = self.client.field_observed_monotonic[42].get("remote_start_phase")
        self.assertIsNotNone(first, "accepted native phase must have its own observation clock")
        self.patch(autolaunch="EnabledStarted")
        self.assertEqual(self.client.field_observed_monotonic[42]["remote_start_phase"], first)
        self.patch(autolaunch="EnabledNormalStop",
                   last_device_exchange_time=(now-timedelta(seconds=1)).isoformat())
        self.assertEqual(self.phase(), ("on", True))
        self.assertEqual(self.client.field_observed_monotonic[42]["remote_start_phase"], first)
        self.patch(last_device_exchange_time=now.isoformat(), accum_voltage=12.4)
        self.assertEqual(self.client.field_observed_monotonic[42]["remote_start_phase"], first)

    async def test_reconnect_discards_previous_phase_and_rejects_old_stamped_snapshot(self):
        self.patch(autolaunch="EnabledStarted")
        self.assertTrue(self.client.manual_command_available(42, "AutolaunchOff"))
        await self.client._disconnect()
        self.client.websocket = FakeSocket()
        self.client._session_discovered = self.client.watch_confirmed = True
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOff"))
        self.patch(autolaunch="EnabledStarted", ignition_switch="EngineOff",
                   last_device_exchange_time=(datetime.now(timezone.utc)-timedelta(minutes=3)).isoformat())
        self.assertEqual(self.phase(), (None,None))
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOff"))
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOn"))

    def test_legacy_or_observed_inactive_preserves_start_only_with_independent_off_evidence(self):
        self.patch(ignition_switch="EngineOff", connection_state="Disconnected")
        self.assertTrue(self.client.manual_command_available(42, "AutolaunchOn"))
        self.patch(autolaunch="EnabledNormalStop")
        self.assertTrue(self.client.manual_command_available(42, "AutolaunchOn"))
        # Explicit engine stopped and positive RPM observed simultaneously is contradictory.
        self.patch(ignition_switch="EngineOff", rpm=1200)
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOn"))
        self.patch(ignition_switch="EngineOff", rpm=0)
        self.assertTrue(self.client.manual_command_available(42, "AutolaunchOn"))
        self.patch(autolaunch="OtherMode")
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOn"))

    def retained_off(self, device=42):
        self.patch(device, ignition_switch="EngineOffNoKey", rpm=0,
                   autolaunch="EnabledNormalStop", autolaunch_ready="On",
                   connection_state="Disconnected", last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        self.monotonic_now += 540.0

    async def test_retained_native_button_one_shot_not_repeat_after_identical_replay(self):
        self.retained_off()
        client = self.client
        self.assertFalse(client.command_available(42, "AutolaunchOn"))
        self.assertFalse(client.manual_command_available(42, "AutolaunchOn"))
        self.assertTrue(client.retained_manual_start_ready(42))
        self.assertFalse(client.command_available(42, "AutolaunchOff"))
        generation = client.retained_manual_start_proof(42)
        attempt = asyncio.create_task(client.send_retained_manual_start(42, generation))
        await asyncio.sleep(0)
        data = self.socket.sent[0]
        self.assertEqual((data["target"], data["arguments"]), ("AutolaunchOn", [{"device_id": 42}]))
        await client._handle_record({"type": 3, "invocationId": data["invocationId"], "result": False})
        self.assertFalse(await attempt)
        # Repeated values (even with new local timestamps) cannot revive the choice.
        self.patch(ignition_switch="EngineOffNoKey", rpm=0, autolaunch="EnabledNormalStop", autolaunch_ready="On")
        self.assertFalse(client.command_available(42, "AutolaunchOn"))
        self.assertFalse(await client.send_manual_command(42, "AutolaunchOn"))
        self.assertEqual(len(self.socket.sent), 1)
        await client._disconnect()
        client.websocket = FakeSocket()
        client._session_discovered = client.watch_confirmed = True
        self.retained_off()
        self.assertFalse(client.command_available(42, "AutolaunchOn"))
        self.assertEqual(client.websocket.sent, [])
        # New, provider-stamped physical transition in this same binding.
        self.patch(ignition_switch="EngineStarted", rpm=900)
        stamp = datetime.now(timezone.utc).isoformat()
        self.patch(ignition_switch="EngineOffNoKey", rpm=0, autolaunch="EnabledNormalStop", last_device_exchange_time=stamp)
        self.assertTrue(client.command_available(42, "AutolaunchOn"))
        await client._disconnect()
        client.websocket = FakeSocket()
        client._session_discovered = client.watch_confirmed = True
        self.patch(ignition_switch="EngineOffNoKey", rpm=0, autolaunch="EnabledNormalStop", autolaunch_ready="On")
        self.assertFalse(client.command_available(42, "AutolaunchOn"))
        self.assertEqual(client.websocket.sent, [])

    def test_cold_partial_frames_cannot_establish_retained_start(self):
        for part in ({"autolaunch": "EnabledNormalStop"}, {"ignition_switch": "EngineOffNoKey"},
                     {"rpm": 0, "autolaunch_ready": "On"}):
            self.patch(**part)
        self.monotonic_now += 540.0
        self.assertFalse(self.client.retained_manual_start_ready(42))
        self.retained_off()
        # The coherent stamped packet supplies valid distinct authority.
        self.assertTrue(self.client.retained_manual_start_ready(42))

    async def test_retained_generation_cannot_be_substituted_after_veto(self):
        self.retained_off()
        client = self.client
        original = client.retained_manual_start_proof(42)
        self.assertIsNotNone(original)
        self.patch(autolaunch_ready="Off")
        self.assertIsNone(client.retained_manual_start_proof(42))
        self.retained_off()
        renewed = client.retained_manual_start_proof(42)
        self.assertIsNotNone(renewed)
        self.assertNotEqual(original, renewed)
        self.assertFalse(await client.send_retained_manual_start(42, original))
        self.assertEqual(self.socket.sent, [])

    def test_retained_native_button_uses_explicit_readiness_capability_and_vetoes(self):
        client = self.client
        self.retained_off()
        self.assertTrue(client.retained_manual_start_ready(42))
        old = client.device_states[42].copy()
        for change in ({"autolaunch_ready": "Off"}, {"autolaunch_ready": None},
                       {"engine_running": None}, {"engine_running": True}, {"rpm": 600},
                       {"hood": "Open"}, {"hood": None}, {"program_neutral": False}, {"program_neutral": None},
                       {"connection_state": "ConnectFailed"}, {"connection_state": "WaitingForConnect"},
                       {"speed": "Unknown"}, {"autolaunch_not_ready_code": "NotReady"},
                       {"ignition_switch": "EngineOn"}, {"speed": 17},
                       {"autolaunch": "EnabledStarting"}, {"remote_start": True}):
            with self.subTest(change=change):
                client.device_states[42] = {**old, **change}
                self.assertFalse(client.retained_manual_start_ready(42))
        client.device_states[42] = old
        original = client.devices[0]["possible_commands"]
        client.devices[0]["possible_commands"] = {"unrecognized": "object"}
        self.assertFalse(client.retained_manual_start_ready(42))
        client.devices[0]["possible_commands"] = original
        client.devices[0]["permissions"] = {"Control": False}
        self.assertFalse(client.retained_manual_start_ready(42))
        client.devices[0].pop("permissions")
        client.watch_confirmed = False
        self.assertFalse(client.retained_manual_start_ready(42))
        self.assertEqual(self.socket.sent, [])

    def test_timer_from_previous_session_stays_raw_and_is_not_current(self):
        self.patch(autolaunch="EnabledStarted", autolaunch_remaining_time=20)
        self.assertTrue(self.client.tecel_timer_current(42))
        self.patch(autolaunch="EnabledNormalStop")
        self.assertFalse(self.client.tecel_timer_current(42))
        self.patch(autolaunch="EnabledStarting")
        self.patch(autolaunch="EnabledStarted")
        self.assertFalse(self.client.tecel_timer_current(42))
        self.assertEqual(self.client.device_states[42]["autolaunch_remaining_time"], 20)
        self.patch(autolaunch_remaining_time=19)
        self.assertTrue(self.client.tecel_timer_current(42))

    async def test_exact_remote_timer_and_one_guarded_extension(self):
        # Actual EventObject shape from a synthetic subscribed device; fake socket only.
        self.client.devices[0]["permissions"] = {"Control": True}
        self.patch(autolaunch="EnabledStarted", autolaunch_remaining_time=19.0)
        self.assertEqual(self.client.active_timer_minutes(42), 19)
        self.monotonic_now += 60
        self.patch(autolaunch_remaining_time=18.0)
        self.assertEqual(self.client.active_timer_minutes(42), 18)
        self.assertIsNone(self.client.active_timer_minutes(43))
        self.assertFalse(await self.client.send_gateway_extension(43, lambda: True))
        self.assertFalse(await self.client.send_gateway_extension(42, lambda: False))
        self.patch(autolaunch_remaining_time=1)
        self.assertEqual(self.client.active_timer_minutes(42), 1)
        send = asyncio.create_task(self.client.send_gateway_extension(42, lambda: True))
        await asyncio.sleep(0)
        self.assertEqual([x["target"] for x in self.socket.sent], ["AutolaunchProlongate"])
        frame = self.socket.sent[0]
        self.assertEqual(frame["arguments"], [{"device_id": 42}])
        self.assertFalse(await self.client.send_gateway_extension(42, lambda: True))
        await self.client._handle_record({"type": 3, "invocationId": frame["invocationId"],
                                          "result": {"success": False}})
        self.assertFalse(await send)
        self.assertEqual(len(self.socket.sent), 1)
        self.patch(autolaunch="EnabledNormalStop")
        self.assertIsNone(self.client.active_timer_minutes(42))
        self.assertFalse(await self.client.send_gateway_extension(42, lambda: True))

    def test_progressing_minutes_survive_quiet_phase_without_refreshing_its_clock(self):
        self.patch(autolaunch="EnabledStarted", autolaunch_remaining_time=19)
        stamp = self.client.field_observed_monotonic[42]["remote_start_phase"]
        for number in (18, 17, 16, 15):
            self.monotonic_now += 60
            self.patch(autolaunch_remaining_time=number)
            self.assertEqual(self.client.active_timer_minutes(42), number)
        self.assertEqual(self.client.field_observed_monotonic[42]["remote_start_phase"], stamp)
        self.assertFalse(self.client.manual_command_available(42, "AutolaunchOff"))
        self.monotonic_now += 15*60+1
        self.patch(autolaunch_remaining_time=14)
        self.assertIsNone(self.client.active_timer_minutes(42))

    async def test_acl_only_revocation_and_reverse_order_same_exchange(self):
        stamp = datetime.now(timezone.utc).isoformat()
        self.patch(autolaunch_remaining_time=19.0, last_device_exchange_time=stamp)
        self.assertIsNone(self.client.active_timer_minutes(42))
        self.patch(autolaunch="EnabledStarted", last_device_exchange_time=stamp)
        self.assertEqual(self.client.active_timer_minutes(42), 19)
        self.client.handle_event_object([{"device_id": 42,"permissions":{"Control":False}}])
        self.assertFalse(self.client.command_available(42,"AutolaunchExtend"))
        self.assertFalse(await self.client.send_gateway_extension(42,lambda:True))
        self.assertEqual(self.socket.sent, [])
        self.assertEqual(self.client.active_timer_minutes(42), 19)

    async def test_reissued_watch_cannot_seed_or_replace_a_timer(self):
        for kind in ("manual","post"):
            with self.subTest(watch=kind):
                c=self.client
                self.monotonic_now+=30
                self.patch(autolaunch="EnabledNormalStop")
                self.patch(autolaunch="EnabledStarted")
                if kind=="manual":
                    self.assertEqual(await c.async_request_vehicle_refresh(42,lambda:True),"accepted")
                    await c._manual_watch_task
                else:
                    async def no_wait(_): pass
                    c._command_refresh_targets[42]=("GuardOn",self.monotonic_now)
                    with patch.object(client_module.asyncio,"sleep",no_wait):
                        await c._refresh_after_command(self.socket)
                last=self.socket.sent[-1]
                self.assertEqual(last["target"],"RequestCachedState")
                await c._handle_record({"type":3,"invocationId":last["invocationId"],"result":True})
                self.patch(autolaunch_remaining_time=19)
                self.assertIsNone(c.active_timer_minutes(42))
                self.assertFalse(c.additional_command_ready(42,"AutolaunchExtend"))
                self.monotonic_now+=11
                self.patch(autolaunch_remaining_time=18)
                self.assertEqual(c.active_timer_minutes(42),18)

    async def test_watch_echo_does_not_replace_already_accepted_receipt_or_reopen_off(self):
        c=self.client
        self.patch(autolaunch="EnabledStarted",autolaunch_remaining_time=19)
        stamp=c.active_timer_sample(42)
        self.assertEqual(await c.async_request_vehicle_refresh(42,lambda:True),"accepted")
        await c._manual_watch_task
        ack=self.socket.sent[-1]
        await c._handle_record({"type":3,"invocationId":ack["invocationId"],"result":True})
        for v in (18, 30, None, 19):
            self.patch(autolaunch_remaining_time=v)
            self.assertEqual(c.active_timer_sample(42),stamp)
        self.monotonic_now+=180
        self.patch(autolaunch_remaining_time=20)
        self.assertEqual(c.active_timer_minutes(42),20)
        self.patch(autolaunch="EnabledNormalStop")
        self.assertEqual(await c.async_request_vehicle_refresh(42,lambda:True),"accepted")
        await c._manual_watch_task
        await c._handle_record({"type":3,"invocationId":self.socket.sent[-1]["invocationId"],"result":True})
        self.patch(autolaunch="EnabledStarted",autolaunch_remaining_time=19)
        self.monotonic_now+=11
        self.patch(autolaunch_remaining_time=18)
        self.assertIsNone(c.active_timer_sample(42))

    def test_age_of_stamped_and_reverse_stamped_timer_includes_source_delay(self):
        old=(datetime.now(timezone.utc)-timedelta(seconds=70)).isoformat()
        self.patch(autolaunch="EnabledStarted", autolaunch_remaining_time=1,last_device_exchange_time=old)
        self.assertIsNone(self.client.active_timer_minutes(42))
        self.patch(43,autolaunch_remaining_time=1,last_device_exchange_time=old)
        self.patch(43,autolaunch="EnabledStarted",last_device_exchange_time=old)
        self.assertIsNone(self.client.active_timer_minutes(43))

    async def test_extension_cannot_borrow_a_previous_session_timer_or_a_grant(self):
        self.patch(autolaunch="EnabledStarted", autolaunch_remaining_time=19.0)
        self.client.devices[0]["possible_commands"] = {"autolaunchProlongate": False}
        self.assertFalse(await self.client.send_gateway_extension(42, lambda: True))
        self.client.devices[0]["possible_commands"] = {"autolaunchProlongate": True}
        self.client.devices[0]["permissions"] = {"Control": False}
        self.assertFalse(await self.client.send_gateway_extension(42, lambda: True))
        self.client.devices[0]["permissions"] = {"Control": True}
        self.patch(autolaunch="EnabledNormalStop")
        self.patch(autolaunch="EnabledStarted")
        self.assertIsNone(self.client.active_timer_minutes(42))
        for bad in (None, 0, False, "18", 1.5, 1441):
            self.patch(autolaunch_remaining_time=bad)
            self.assertIsNone(self.client.active_timer_minutes(42))
            self.assertFalse(await self.client.send_gateway_extension(42, lambda: True))
        self.assertEqual(self.socket.sent, [])

    def test_preexisting_native_extension_is_dedicated_and_capability_gated(self):
        self.assertTrue(self.client.command_available(42, "AutolaunchExtend"))
        self.client.devices[0]["possible_commands"].remove("AutolaunchProlongate")
        self.assertFalse(self.client.command_available(42, "AutolaunchExtend"))
