"""Public Tecel telemetry can arrive in separate, differently ordered packets."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from test_client import Client, FakeSocket, client_module


class SplitTelemetry(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = 100.0
        self.time = patch.object(client_module, "time", type("Clock", (), {
            "monotonic": lambda _: self.clock})())
        self.time.start()
        self.wall = datetime.now(timezone.utc) - timedelta(seconds=30)
        self.published = []
        self.c = Client("test@example.invalid", "synthetic",
                        lambda _, state: self.published.append(state.copy()), allow_commands=True)
        self.ws = self.c.websocket = FakeSocket()
        self.c.devices = [{"device_id": 1, "possible_commands": ["AutolaunchOn", "AutolaunchOff",
                                                                  "AutolaunchProlongate"]}]
        self.c._session_discovered = self.c.watch_confirmed = True

    async def asyncTearDown(self):
        await self.c._disconnect()
        self.time.stop()

    def frame(self, at, **fields):
        self.c.handle_event_object([{"device_id": 1, "device_state": {
            "last_device_exchange_time": (self.wall + timedelta(seconds=at)).isoformat(), **fields}}])

    async def cache(self):
        self.assertEqual(await self.c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await self.c._manual_watch_task
        self.clock += 22   # beyond both the replay and command waiting periods

    def begin(self, name):
        p = self.c._begin_post(1, name, self.clock)
        p.accepted, p.wall = True, self.wall
        return p

    async def visit(self, plan, n):
        self.clock = n
        if plan.handle:
            plan.handle.cancel()
        await self.c._read_post(1, plan)

    async def test_unrelated_newer_voltage_must_not_hide_newer_engine(self):
        self.frame(-4, ignition_switch="EngineOff")
        await self.cache()
        self.frame(4, accum_voltage=14)
        self.frame(3, accum_voltage=10, ignition_switch="EngineStarted", autolaunch="EnabledStarted")
        self.assertEqual(self.published[-1]["accum_voltage"], 14)
        self.assertIs(self.published[-1].get("engine_running"), True)
        self.assertIs(self.published[-1].get("remote_start"), True)
        self.assertEqual(self.published[-1]["last_device_exchange_time"],
                         (self.wall + timedelta(seconds=4)).isoformat())
        count = len(self.published)
        self.frame(3, ignition_switch="EngineOff", autolaunch="EnabledNormalStop")
        self.frame(1, ignition_switch="EngineOff")
        self.assertEqual(len(self.published), count)
        self.frame(5, fuel_level=15)
        self.assertIs(self.published[-1].get("engine_running"), True)

    async def test_old_telemetry_never_establishes_a_session_or_extends_it(self):
        await self.cache()
        self.frame(12, accum_voltage=12)
        self.frame(-600, autolaunch="EnabledStarted", ignition_switch="EngineStarted",
                   autolaunch_remaining_time=17)
        self.assertIsNot(self.published[-1].get("remote_start"), True)
        self.assertIsNone(self.c.active_timer_sample(1))
        self.assertFalse(self.c.additional_command_ready(1, "AutolaunchExtend"))
        self.frame(4, autolaunch_remaining_time=17)
        self.assertIsNone(self.c.active_timer_sample(1))
        self.assertFalse(self.c.additional_command_ready(1, "AutolaunchExtend"))

    async def test_split_phase_does_not_skip_second_read_when_known_timer_is_missing(self):
        self.frame(-3, ignition_switch="EngineOff", autolaunch="EnabledNormalStop",
                   autolaunch_remaining_time=0)
        plan = self.begin("AutolaunchOn")
        self.clock = 103
        self.frame(3, autolaunch="EnabledStarted")
        await self.visit(plan, 105)
        self.frame(7, ignition_switch="EngineStarted")
        await self.visit(plan, 115)
        self.assertEqual([x["target"] for x in self.ws.sent], ["RequestCachedState"] * 2)

    async def test_devices_without_known_timer_can_finish_on_split_phase_and_engine(self):
        self.frame(-3, ignition_switch="EngineOff", autolaunch="EnabledNormalStop")
        plan = self.begin("AutolaunchOn")
        self.clock = 103
        self.frame(3, autolaunch="EnabledStarted")
        await self.visit(plan, 105)
        self.frame(7, ignition_switch="EngineStarted")
        await self.visit(plan, 115)
        self.assertEqual([x["target"] for x in self.ws.sent], ["RequestCachedState"])

    async def test_stop_phase_alone_does_not_prove_stopped_engine(self):
        self.frame(-3, ignition_switch="EngineStarted", autolaunch="EnabledStarted")
        plan = self.begin("AutolaunchOff")
        self.clock = 103
        self.frame(3, autolaunch="EnabledNormalStop")
        await self.visit(plan, 105)
        self.frame(7, ignition_switch="EngineOff")
        await self.visit(plan, 115)
        self.assertEqual([x["target"] for x in self.ws.sent], ["RequestCachedState"])

    async def test_old_off_packet_cannot_leave_live_extension_visible(self):
        self.frame(-4, ignition_switch="EngineStarted", autolaunch="EnabledStarted",
                   autolaunch_remaining_time=17)
        self.assertIsNotNone(self.c.active_timer_sample(1))
        await self.cache()
        self.frame(4, accum_voltage=14)
        self.frame(3, autolaunch="EnabledNormalStop")
        self.assertIs(self.published[-1].get("remote_start"), False)
        self.assertIsNone(self.c.active_timer_sample(1))

    async def test_late_field_age_duplicates_and_foreign_events(self):
        await self.cache()
        self.frame(4, accum_voltage=14)
        self.frame(3, ignition_switch="EngineStarted", autolaunch_remaining_time=17)
        obs, age = {}, {}
        self.c.split_display_clocks(1, obs, age)
        self.assertEqual(obs["engine_running"], self.wall + timedelta(seconds=3))
        self.assertLess(age["engine_running"], self.clock - 20)
        self.assertIsNone(self.c.active_timer_sample(1))
        self.assertFalse(self.c.additional_command_ready(1, "AutolaunchExtend"))
        self.clock += 30
        self.frame(3, ignition_switch="EngineStarted")
        obs2, age2 = {}, {}
        self.c.split_display_clocks(1, obs2, age2)
        self.assertEqual((obs, age), (obs2, age2))
        n = len(self.published)
        self.c.handle_event_object([{"device_id": 999, "device_state": {
            "last_device_exchange_time": self.wall.isoformat(), "ignition_switch":"EngineOff"}}])
        self.assertEqual(len(self.published), n)
        self.assertFalse(self.c.command_available(1, "AutolaunchOn"))

    async def test_cannot_cancel_on_old_phase(self):
        self.frame(-5, ignition_switch="EngineOff", autolaunch="EnabledNormalStop")
        p = self.begin("AutolaunchOn")
        self.frame(-3, autolaunch="EnabledStarted")
        self.frame(3, ignition_switch="EngineStarted")
        await self.visit(p, 105)
        await self.visit(p, 115)
        self.assertEqual([x["target"] for x in self.ws.sent], ["RequestCachedState"] * 2)

    async def test_unstamped_cache_does_not_replace_late_ignition_but_live_does(self):
        self.frame(-4, ignition_switch="EngineOff", autolaunch="EnabledNormalStop")
        await self.cache()
        self.frame(4, accum_voltage=14)
        self.frame(3, ignition_switch="EngineStarted", autolaunch="EnabledStarted")
        self.c._cache_windows[1] = (self.clock+10, self.wall)
        self.c.handle_event_object([{"device_id":1,"device_state":{
            "ignition_switch":"EngineOff","autolaunch":"EnabledNormalStop"}}])
        self.assertIs(self.published[-1]["engine_running"], True)
        self.assertIs(self.published[-1]["remote_start"], True)
        self.assertFalse(self.c.command_available(1,"AutolaunchOn"))
        self.clock+=11
        self.c.handle_event_object([{"device_id":1,"device_state":{
            "ignition_switch":"EngineOff","autolaunch":"EnabledNormalStop"}}])
        self.assertIs(self.published[-1]["engine_running"], False)
        self.assertIs(self.published[-1]["remote_start"], False)

    async def test_newer_unknown_value_does_not_create_split_permission_or_veto(self):
        self.frame(-4, ignition_switch="EngineOff")
        await self.cache()
        self.frame(4, accum_voltage=14)
        self.frame(3, ignition_switch="unexpected-enum", guard="arbitrary-payload")
        self.assertIs(self.published[-1]["engine_running"], False)
        self.assertNotIn("guard", self.published[-1])
        self.assertIsNone(self.c.active_timer_sample(1))

    async def test_reported_minutes_from_cache_do_not_prove_timer_for_early_stop(self):
        self.frame(-3, ignition_switch="EngineOff", autolaunch="EnabledNormalStop",
                   autolaunch_remaining_time=0)
        plan = self.begin("AutolaunchOn")
        await self.visit(plan, 105)
        # The cache can replay a packet stamped after dispatch but before the
        # active RequestCachedState. This timer must not be a new session.
        self.frame(4, ignition_switch="EngineStarted", autolaunch="EnabledStarted",
                   autolaunch_remaining_time=17)
        self.assertIsNone(self.c.active_timer_sample(1))
        await self.visit(plan, 115)
        self.assertEqual([x["target"] for x in self.ws.sent], ["RequestCachedState"] * 2)

    async def test_complete_ordered_state_and_accepted_timer_need_no_cache(self):
        self.frame(-3, ignition_switch="EngineOff", autolaunch="EnabledNormalStop",
                   autolaunch_remaining_time=0)
        plan = self.begin("AutolaunchOn")
        self.clock=103
        self.frame(3, autolaunch="EnabledStarted", ignition_switch="EngineStarted",
                   autolaunch_remaining_time=17)
        self.assertEqual(self.c.active_timer_sample(1)[0],17)
        await self.visit(plan, 105)
        await self.visit(plan, 115)
        self.assertFalse(self.ws.sent)
