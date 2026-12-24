"""Synthetic full snapshots interleaved with sparse Tecel pushes. No external I/O."""
import unittest
from datetime import datetime, timedelta, timezone
from test_client import Client, FakeSocket

class FieldOrder(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.c = Client("test@example.invalid", "synthetic", lambda _, snap: self.events.append(snap))
        self.c.websocket = FakeSocket()
        self.c.watch_confirmed = self.c._session_discovered = True
        self.c.devices = [{"device_id": 1}]
        self.wall = datetime.now(timezone.utc) - timedelta(seconds=40)
    async def asyncTearDown(self):
        await self.c._disconnect()
    def f(self, offset, **data):
        if offset is not None:
            data["last_device_exchange_time"] = (self.wall + timedelta(seconds=offset)).isoformat()
        self.c.handle_event_object([{"device_id":1, "device_state":data}])
    @property
    def value(self):
        return self.events[-1]
    def test_out_of_order_without_request(self):
        self.f(1, accum_voltage=11.5, hood="Close")
        self.f(3, accum_voltage=14.5)
        self.f(2, accum_voltage=12, hood="Open", outside_temp=-5)
        self.assertEqual((self.value["accum_voltage"],self.value["hood"],self.value["outside_temp"]), (14.5, "Open", -5))
        self.assertEqual(self.value["last_device_exchange_time"],(self.wall+timedelta(seconds=3)).isoformat())
    def test_nested_and_optional_members_of_the_same_packet(self):
        self.c._cache_windows[1] = (0, None)
        self.f(1, geo_ext={"gnss_sat_used":4,"gnss_height":10}, balance={"value":0}, gear_type="Auto")
        self.f(3, geo_ext={"gnss_height":20}, accum_voltage=14)
        self.f(2, geo_ext={"gnss_height":5,"gnss_sat_used":8}, balance={"value":25}, gear_type="Manual")
        self.assertEqual(self.value["geo_ext"],{"gnss_height":20,"gnss_sat_used":8})
        self.assertEqual(self.value["balance"]["value"],25)
        self.assertEqual(self.value["gear_type"],"Manual")
        self.f(4, geo_ext={"gnss_height":30}, speed=10)
        self.assertEqual(self.value["geo_ext"],{"gnss_height":30,"gnss_sat_used":8})
    def test_newer_null_clears_just_its_own_display_field(self):
        self.c._cache_windows[1] = (0,None)
        self.f(1, outside_temp=-9, inside_temp=20)
        self.f(4, accum_voltage=12)
        self.f(3, outside_temp=None)
        self.assertIsNone(self.value["outside_temp"])
        self.assertEqual(self.value["inside_temp"],20)
        self.f(2, outside_temp=10)
        self.assertIsNone(self.value["outside_temp"])
    def test_parent_tombstones_are_ordered_per_child(self):
        self.c._cache_windows[1] = (0,None)
        self.f(1, geo_ext={"gnss_sat_used":4,"gnss_height":10})
        self.f(4, geo_ext={"gnss_height":40})
        self.f(3, geo_ext=None)
        self.assertEqual(self.value["geo_ext"].get("gnss_height"),40)
        self.assertIsNone(self.value["geo_ext"].get("gnss_sat_used"))
        self.f(2, geo_ext={"gnss_sat_used":7})
        self.assertIsNone(self.value["geo_ext"].get("gnss_sat_used"))
    def test_future_packet_does_not_replace_data_or_poison_order(self):
        self.f(0, accum_voltage=12)
        self.f(900, accum_voltage=99)
        self.assertEqual(self.value["accum_voltage"],12)
        self.f(1, accum_voltage=13)
        self.assertEqual(self.value["accum_voltage"],13)
    def test_older_descriptive_value_is_still_available_with_original_age(self):
        self.c._cache_windows[1] = (0,None)
        self.f(2, accum_voltage=14)
        self.f(-600, outside_temp=-5, autolaunch="EnabledStarted")
        self.assertEqual(self.value.get("outside_temp"),-5)
        self.assertIsNot(self.value.get("remote_start"),True)
    def test_equal_or_undated_cache_cannot_rewind_known_field(self):
        self.f(3, accum_voltage=14)
        self.f(3, accum_voltage=13, outside_temp=-7)
        self.assertEqual((self.value["accum_voltage"],self.value["outside_temp"]),(14,-7))
        self.c._cache_windows[1]=(10**15,None)
        self.f(None, accum_voltage=10, inside_temp=4)
        self.assertEqual((self.value["accum_voltage"], self.value["inside_temp"]), (14,4))

    def test_receipt_is_not_the_packet_clock_or_a_vehicle_measurement(self):
        self.f(3, accum_voltage=14)
        self.f(2, inside_temp=15)
        provenance = self.c.packet_provenance(1)
        stamp, receipt = provenance["inside_temp"]
        self.assertEqual(stamp, self.wall+timedelta(seconds=2))
        self.assertLess(stamp,receipt)
        self.f(2, inside_temp=15)
        self.assertEqual(self.c.packet_provenance(1)["inside_temp"],(stamp,receipt))
        self.f(4, inside_temp=16)
        self.assertGreater(self.c.packet_provenance(1)["inside_temp"][0],stamp)

    def test_exact_fresh_live_session_and_timer_not_masked_by_unrelated_voltage(self):
        self.f(-3, autolaunch="EnabledNormalStop", autolaunch_remaining_time=0)
        self.f(4, accum_voltage=14)
        self.f(3, autolaunch="EnabledStarted", autolaunch_remaining_time=19)
        self.assertEqual(self.c.active_timer_minutes(1),19)
        self.assertEqual(self.c.active_timer_reference(1)[0],self.wall+timedelta(seconds=3))
        self.f(2, autolaunch="EnabledNormalStop", autolaunch_remaining_time=0)
        self.assertEqual(self.c.active_timer_minutes(1),19)

    def test_stop_uses_only_current_coherent_phase_never_unrelated_or_manually_running_engine(self):
        # Provider timestamps intentionally precede receipt by ~40 seconds.
        # Runner uptime may be shorter than that; use a fixed, positive
        # monotonic epoch so this tests field ordering, not machine startup.
        from test_client import client_module
        from types import SimpleNamespace
        from unittest.mock import patch
        from time import monotonic
        origin = monotonic()
        clock = patch.object(client_module, "time", SimpleNamespace(monotonic=lambda: 1000 + monotonic() - origin))
        clock.start()
        self.addCleanup(clock.stop)
        self.f(-400, autolaunch="EnabledNormalStop", ignition_switch="EngineOffNoKey")
        self.f(7, accum_voltage=14)
        self.f(2, ignition_switch="EngineStarted")
        self.assertEqual(self.c._tecel_autostart_guard(1,"AutolaunchOff"), "remote_start_unconfirmed")
        self.f(3, autolaunch="EnabledStarted")
        self.assertEqual(self.c._tecel_autostart_guard(1,"AutolaunchOff"), "remote_start_unconfirmed")
        self.f(3, autolaunch_remaining_time=8)
        self.assertEqual(self.c.active_timer_minutes(1),8)
        self.assertIsNone(self.c._tecel_autostart_guard(1,"AutolaunchOff"))
        self.f(6, autolaunch=None)
        self.assertEqual(self.c._tecel_autostart_guard(1,"AutolaunchOff"), "remote_start_unconfirmed")
        self.assertIsNone(self.c.active_timer_minutes(1))

    def test_same_exchange_split_timer_phase_both_delivery_orders(self):
        for first,second in [({"autolaunch":"EnabledStarted"},{"autolaunch_remaining_time":18}),
                             ({"autolaunch_remaining_time":18},{"autolaunch":"EnabledStarted"})]:
            self.f(5, accum_voltage=14)
            self.f(2, **first)
            self.f(2, **second)
            self.assertEqual(self.c.active_timer_minutes(1),18)
            self.c._split.clear()
            self.c.device_states.clear()
            self.c._tecel_autostart.clear()
            self.c._active_timers.clear()

    def test_delayed_pre_read_snapshot_never_creates_proof_after_timeout(self):
        self.c._cache_windows[1]=(0,self.wall+timedelta(seconds=5))
        self.f(8, accum_voltage=14)
        self.f(3, autolaunch="EnabledStarted", autolaunch_remaining_time=18)
        self.assertIsNone(self.c.active_timer_minutes(1))

    def test_no_mixed_location_fix(self):
        from test_client import state_model
        pair = state_model.coherent_location
        t0,t1 = self.wall,self.wall+timedelta(seconds=1)
        self.assertTrue(pair({"geo.lat":t0,"geo.lon":t0},{},{}))
        self.assertFalse(pair({"geo.lat":t0,"geo.lon":t1},{},{}))
        self.assertFalse(pair({"geo.lat":t0,"geo.lon":t0},{"geo.lat":t0},{}))
        self.assertFalse(pair({"geo.lat":t0,"geo.lon":t0},{"geo.lat":t0,"geo.lon":t1},{}))
        self.assertTrue(pair({"geo.lat":t0,"geo.lon":t1},{},{"geo.lat":(t0,t0),"geo.lon":(t0,t1)}))
        self.assertFalse(pair({"geo.lat":t0,"geo.lon":t0},{},{"geo.lat":(t0,t0),"geo.lon":(None,t0)}))

    def test_bad_explicit_clock_is_not_a_new_undated_live_measurement(self):
        self.f(1, accum_voltage=12)
        self.c.handle_event_object([{"device_id":1,"device_state":{
            "last_device_exchange_time":"not-a-time", "accum_voltage":99}}])
        self.assertEqual(self.value["accum_voltage"],12)
        self.f(2, accum_voltage=13)
        self.assertEqual(self.value["accum_voltage"],13)

    async def test_subscription_ack_republishes_merged_display(self):
        self.c.watch_confirmed=False
        self.f(1, hood="Close")
        self.f(4, accum_voltage=14)
        self.f(3, hood="Open")
        self.assertFalse(self.events)
        self.c.watch_invocation_id="watch-ack"
        await self.c._handle_record({"type":3,"invocationId":"watch-ack","result":True})
        self.assertEqual(self.value["hood"],"Open")

    async def test_removed_car_never_reappears_from_old_snapshot_or_timer(self):
        self.f(4, autolaunch="EnabledStarted", autolaunch_remaining_time=17)
        self.c.get_devices_invocation_id="catalog"
        await self.c._handle_record({"type":3,"invocationId":"catalog","result":{
            "data":{"devices":[{"device_id":2}]}}})
        self.assertNotIn(1,self.c.device_states)
        self.assertEqual(self.c.packet_provenance(1),{})
        self.assertIsNone(self.c.active_timer_sample(1))
        count=len(self.events)
        self.f(6, hood="Open")
        await self.c._handle_record({"type":3,"invocationId":self.c.watch_invocation_id,"result":True})
        self.assertEqual(len(self.events),count)

    def test_same_stamp_explicit_interlock_is_not_silently_removed(self):
        self.f(2, hood="Close")
        self.f(2, hood="Open")
        self.assertIn("hood_open",self.c._manual_start_safety[1].values())

    def test_malformed_numeric_and_container_cannot_poison_other_order(self):
        self.f(1, accum_voltage=11.2, geo_ext={"gnss_height":10}, inside_temp=8)
        self.f(5, accum_voltage={"bogus": 14}, geo_ext="nonsense", inside_temp=21)
        self.f(3, accum_voltage=14.2, geo_ext={"gnss_height":20}, inside_temp=0)
        self.assertEqual(self.value["accum_voltage"],14.2)
        self.assertEqual(self.value["geo_ext"]["gnss_height"],20)
        self.assertEqual(self.value["inside_temp"],21)

    def test_impossible_live_field_has_no_clock_and_cannot_exclude_late_valid_field(self):
        self.f(1, ignition_switch="EngineOffNoKey", geo={"lat":52}, fuel_percent=45,
               autolaunch_remaining_time=8, rpm=600, ev_battery_level_percent=20)
        self.f(4, ignition_switch={"value":"not-an-enum"}, geo={"lat":152}, fuel_percent=105,
               autolaunch_remaining_time=-2, rpm=-999, ev_battery_level_percent=101, outside_temp=-4)
        self.f(3, ignition_switch="EngineStarted", geo={"lat":53}, fuel_percent=46,
               autolaunch_remaining_time=9, rpm=800, ev_battery_level_percent=0, inside_temp=11)
        expected = {"ignition_switch":"EngineStarted", "engine_running":True, "fuel_percent":46,
                    "autolaunch_remaining_time":9, "rpm":800, "ev_battery_level_percent":0,
                    "outside_temp":-4, "inside_temp":11}
        for path, value in expected.items():
            self.assertEqual(self.value.get(path), value, path)
        self.assertEqual(self.value["geo"]["lat"],53)
        meta=self.c.packet_provenance(1)
        for key in ("rpm", "geo.lat","ev_battery_level_percent","autolaunch_remaining_time"):
            self.assertEqual(meta[key][0],self.wall+timedelta(seconds=3),key)

    def test_explicit_unknown_vs_corrupt_or_missing_field(self):
        self.f(1, ignition_switch="EngineStarted", autolaunch="EnabledStarted", fuel_percent=46)
        self.f(5, outside_temp=12)
        self.f(4, ignition_switch="Unknown", autolaunch=None, fuel_percent=None)
        self.f(3, ignition_switch="EngineStarted", autolaunch="EnabledStarted", fuel_percent=47)
        self.assertEqual(self.value["ignition_switch"],"Unknown")
        self.assertIsNone(self.value["engine_running"])
        self.assertIsNone(self.value["remote_start"])
        self.assertIsNone(self.value["fuel_percent"])
        self.assertEqual(self.value["outside_temp"],12)

    def test_sim_reinsertion_cannot_resurrect_late_old_balance(self):
        self.f(1, is_dual_sim=True, sim_2_is_plugged=True, balance_sim2={"value":8})
        self.f(5, accum_voltage=12)
        self.f(2, balance_sim2={"value":9})
        self.assertEqual(self.value["balance_sim2"]["value"],9)
        self.f(3, sim_2_is_plugged=False)
        self.assertNotIn("balance_sim2",self.value)
        self.f(6, sim_2_is_plugged=True)
        self.assertNotIn("balance_sim2",self.value)
        self.f(2, balance_sim2={"value":42})
        self.assertNotIn("balance_sim2",self.value)
        self.f(7, balance_sim2={"value":10})
        self.assertEqual(self.value["balance_sim2"]["value"],10)

    def test_initial_watch_duplicate_retains_actual_receipt_for_flat_and_nested(self):
        import time
        self.c._initial_watch_not_before = time.monotonic()+15
        self.f(None, inside_temp=15, geo_ext={"gnss_sat_used":4})
        before=self.c.field_observed_at[1].copy()
        clocks=self.c.packet_provenance(1)
        self.f(None, inside_temp=15, geo_ext={"gnss_sat_used":4})
        self.assertEqual(self.c.field_observed_at[1],before)
        self.assertEqual(self.c.packet_provenance(1),clocks)

    def test_undated_parent_null_hoists_only_eligible_children(self):
        import time
        self.f(1, geo_ext={"gnss_height":10})
        self.f(None, geo_ext={"gnss_sat_used":4})
        self.c._initial_watch_not_before=time.monotonic()+15
        self.f(None, geo_ext=None)
        self.assertEqual(self.value["geo_ext"].get("gnss_height"),10)
        self.assertIsNone(self.value["geo_ext"].get("gnss_sat_used"))

    async def test_authoritative_removal_ends_the_old_identity_generation(self):
        self.f(2, hood="Open", autolaunch="EnabledStarted", autolaunch_remaining_time=17)
        from test_client import state_model
        self.c._retained_start_attempts[1] = state_model.TecelRetainedAttempt(self.wall)
        self.c._manual_start_generation[1] = "old generation"
        self.c._manual_start_retry_at[1] = 100.0
        self.c._extend_veto.add(1)
        self.c.get_devices_invocation_id="catalog-without-one"
        await self.c._handle_record({"type":3,"invocationId":"catalog-without-one","result":{"data":{"devices":[]}}})
        for t in (self.c._retained_start_attempts,self.c._manual_start_safety,self.c._manual_start_watermark,
                  self.c._manual_start_generation,self.c._manual_start_retry_at,self.c._active_timers,
                  self.c._pending_timers, self.c._extend_veto,self.c._timer_phase_veto):
            self.assertNotIn(1,t)
        self.c.get_devices_invocation_id="catalog-one-back"
        await self.c._handle_record({"type":3,"invocationId":"catalog-one-back","result":{"data":{"devices":[{"device_id":1}]}}})
        self.assertIsNone(self.c.active_timer_reference(1))
        self.assertEqual(self.c.packet_provenance(1),{})

    def test_old_independent_readings_are_visible_as_history_not_session_authority(self):
        self.f(3, accum_voltage=14)
        self.f(-300, rpm=800, speed=0, hood="Open", ignition_switch="EngineStarted",
               autolaunch="EnabledStarted", autolaunch_remaining_time=17)
        self.assertEqual(self.value.get("rpm"),800)
        self.assertIs(self.value.get("engine_running"),True)
        self.assertEqual(self.value.get("hood"),"Open")
        self.assertEqual(self.value.get("autolaunch_remaining_time"),17)
        self.assertIsNot(self.value.get("remote_start"),True)
        self.assertIsNone(self.c.active_timer_reference(1))
        self.assertFalse(self.c.additional_command_ready(1,"AutolaunchExtend"))
        obs, age = {}, {}
        self.c.split_display_clocks(1, obs, age)
        self.assertEqual(obs["rpm"], self.wall-timedelta(seconds=300))

    async def test_complete_and_partial_updates_converge_for_every_arrival_order(self):
        from itertools import permutations
        frames = [(1,dict(accum_voltage=11,inside_temp=10,geo_ext={"gnss_height":3})),
                  (3,dict(accum_voltage=14)), (4,dict(inside_temp=None)),
                  (2,dict(geo_ext={"gnss_sat_used":7})), (5,dict(gear_type="Manual"))]
        for order in permutations(frames):
            self.c.device_states.clear()
            self.c._split.clear()
            for at,data in order:
                self.f(at,**data)
            self.assertEqual(tuple(self.value.get(k) for k in ("accum_voltage","inside_temp","gear_type")),
                             (14,None,"Manual"),order)
            self.assertEqual(self.value["geo_ext"],{"gnss_height":3,"gnss_sat_used":7},order)
            self.assertEqual(self.c.packet_provenance(1)["accum_voltage"][0],self.wall+timedelta(seconds=3),order)
        self.assertFalse(self.c.websocket.sent)
