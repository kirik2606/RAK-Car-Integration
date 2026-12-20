"""Tecel remote-start phase, through the actual provider event and dispatch path."""
import time
from datetime import datetime, timedelta, timezone
import unittest

from test_client import Client, FakeSocket


class TecelAutostartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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
        self.client.field_observed_monotonic[42]["remote_start_phase"] = time.monotonic()-121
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

    def test_preexisting_native_extension_is_dedicated_and_capability_gated(self):
        self.assertTrue(self.client.command_available(42, "AutolaunchExtend"))
        self.client.devices[0]["possible_commands"].remove("AutolaunchProlongate")
        self.assertFalse(self.client.command_available(42, "AutolaunchExtend"))
