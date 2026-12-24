"""Direct tests for the model's rules, not for the real Tecel server."""
import unittest
from dataclasses import replace

from model import SCENARIOS, LEASE, CACHE_429_MIN, RETRY_BUDGET, World, calculate


def run(name, policy="candidate", scenario=None):
    return World(policy, scenario or name, trial=9, trace=True).run()


class ModelTests(unittest.TestCase):
    def test_all_scenarios_are_deterministic_and_close_all_aux_sockets(self):
        for name in SCENARIOS:
            for policy in ("baseline", "candidate"):
                with self.subTest(name=name, policy=policy):
                    first = run(name, policy)
                    repeat = run(name, policy)
                    self.assertEqual(first.log, repeat.log)
                    self.assertEqual(first.stats, repeat.stats)
                    self.assertEqual(first.active, 0)
                    self.assertTrue(all(v.stage == "idle" and not v.watch for v in first.vehicles))

    def test_separate_ack_measurement_and_ha_observation(self):
        world = run("early_service_packet")
        log = {message: time for time, _, message in world.log}
        self.assertLess(log["watch ACK, no measurement"], log["new target measurement"])
        self.assertLess(log["new target measurement"], log["provider cache updated"])
        self.assertLess(log["provider cache updated"], log["HA accepted primary"])
        self.assertLess(log["HA accepted primary"], log["phone sees target"])
        self.assertEqual(world.vehicles[0].close_times, [LEASE])

    def test_early_close_is_a_conditional_failure(self):
        old = run("early_service_packet", "baseline")
        new = run("early_service_packet")
        latched = replace(SCENARIOS["early_service_packet"], wake_rule="latched")
        old_latched = run("", "baseline", latched)
        self.assertIsNone(old.vehicles[0].phone_delay)
        self.assertIsNotNone(new.vehicles[0].phone_delay)
        self.assertIsNotNone(old_latched.vehicles[0].phone_delay)

    def test_renewal_uses_last_request_plus_lease(self):
        direct = run("wake_takes_35s")
        renewed = run("renew_at_20s")
        self.assertIsNone(direct.vehicles[0].phone_delay)
        self.assertGreater(renewed.vehicles[0].phone_delay, 35)
        self.assertEqual(renewed.vehicles[0].close_times, [20 + LEASE])
        self.assertEqual(renewed.stats["watch"], 1)
        self.assertEqual(renewed.stats["renew"], 1)

    def test_widgets_only_render_what_they_have_read(self):
        normal = run("scheduled_widget")
        followup = run("scheduled_widget_delayed_read")
        self.assertEqual(normal.stats["watch"], followup.stats["watch"])
        self.assertAlmostEqual(normal.stats["socket_seconds"], followup.stats["socket_seconds"])
        self.assertEqual(normal.stats["widget_coalesced"], 4)
        self.assertTrue(all(v.ha_at is not None and v.phone_delay is None for v in normal.vehicles))
        self.assertTrue(all(v.phone_delay == 30 for v in followup.vehicles))

    def test_manual_widget_reads_do_not_renew(self):
        world = run("manual_widget")
        self.assertEqual(world.stats["widget_reads"], 5)
        self.assertEqual(world.stats["renew"], 0)
        self.assertEqual(world.vehicles[0].close_times, [LEASE])

    def test_ack_loss_never_replays_commands(self):
        old = run("command_ack_lost", "baseline")
        candidate = run("command_ack_lost")
        for world in (old, candidate):
            self.assertEqual(world.stats["command_writes"], 1)
            self.assertTrue(world.vehicles[0].effect)
        self.assertIsNone(old.vehicles[0].phone_delay)
        self.assertIsNotNone(candidate.vehicles[0].phone_delay)

    def test_post_command_cache_reads_do_not_renew(self):
        counts = set()
        for trial in range(40):
            world = World("candidate", "passive_push_lost", trial).run()
            counts.add(world.stats["cache_reads"])
            self.assertEqual(world.vehicles[0].close_times[-1], LEASE)
            self.assertEqual(world.stats["command_writes"], 1)
            self.assertEqual(world.stats["renew"], 0)
        # Second read is unnecessary when first already confirms the target.
        self.assertEqual(counts, {1, 2})

    def test_no_new_measurement_when_vehicle_unreachable(self):
        world = run("vehicle_offline")
        self.assertEqual(world.stats["command_writes"], 1)
        self.assertIsNone(world.vehicles[0].phone_delay)

    def test_explicit_refusal_blocks_auxiliary_not_existing_primary(self):
        world = World("candidate", "access_denied", trial=9)
        world.at(15, world.commit, world.vehicles[0], 15)
        world.run()
        self.assertEqual(world.stats["negotiate"], 2)
        self.assertEqual(world.stats["watch"], 0)
        self.assertIsNotNone(world.vehicles[0].ha_at)
        self.assertIsNone(world.vehicles[1].ha_at)

    def test_429_wait_is_not_lease_renewal(self):
        world = run("rate_limited")
        self.assertEqual(world.stats["negotiate"], 1)
        self.assertEqual(world.stats["watch"], 0)
        self.assertGreater(world.cache_until[0], CACHE_429_MIN)
        self.assertIsNone(world.vehicles[0].phone_delay)

    def test_transport_drop_can_retry_but_not_extend_deadline(self):
        world = run("transport_drop")
        self.assertEqual(world.stats["negotiate"], 2)
        self.assertIsNotNone(world.vehicles[0].phone_delay)
        self.assertEqual(world.vehicles[0].close_times[-1], LEASE)

    def test_lost_watch_ack_has_bounded_attempts(self):
        world = run("watch_ack_lost")
        self.assertEqual(world.stats["watch"], RETRY_BUDGET)
        self.assertEqual(world.stats["lost_watch_ack"], RETRY_BUDGET)
        self.assertIsNone(world.vehicles[0].phone_delay)

    def test_primary_reconnect_cannot_replay_expired_generation(self):
        world = run("primary_generation_lost")
        self.assertEqual(world.stats["watch"], 1)
        self.assertEqual(world.vehicles[0].close_times, [2])
        self.assertIsNone(world.vehicles[0].phone_delay)
        explicit = run("primary_reconnect_explicit")
        self.assertEqual(explicit.stats["watch"], 2)
        self.assertEqual(explicit.vehicles[0].close_times[-1], 40)
        self.assertIsNotNone(explicit.vehicles[0].phone_delay)

    def test_revocation_removes_pending_wake_and_blocks_later_action(self):
        world = run("permissions_revoked")
        self.assertEqual(world.stats["watch"], 1)
        self.assertEqual(world.vehicles[0].close_times, [2])
        self.assertIsNone(world.vehicles[0].phone_delay)

    def test_delayed_old_packet_does_not_replace_new_sample(self):
        ordinary = run("refresh_held")
        delayed = run("out_of_order")
        self.assertEqual(ordinary.vehicles[0].source_stamp, delayed.vehicles[0].source_stamp)
        self.assertGreater(delayed.stats["old_or_duplicate"], ordinary.stats["old_or_duplicate"])

    def test_account_two_vehicle_policy_scopes_leases(self):
        old = run("two_cars", "baseline")
        new = run("two_cars")
        self.assertEqual(old.stats["max_parallel"], 1)
        self.assertEqual(new.stats["max_parallel"], 2)
        self.assertTrue(all(v.close_times[-1] == 48 for v in new.vehicles))

    def test_route_switch_never_paints_old_vehicle_on_new_screen(self):
        world = run("switch_A_B")
        after_switch = [key for time, key, message in world.log
                        if time >= 7 and message == "phone sees target"]
        self.assertTrue(after_switch)
        self.assertEqual(set(after_switch), {1})

    def test_peak_exposes_queue_and_timeout_pressure(self):
        row = calculate("peak_24_cars", "candidate", 10)
        self.assertGreater(row["negotiate_queue_p95"], 0)
        self.assertGreater(row["setup_timeouts"], 0)
        self.assertLessEqual(row["max_parallel_aux"], 24)
        self.assertEqual(row["command_writes"], 0)

    def test_missing_deliveries_are_reported_with_denominator(self):
        row = calculate("scheduled_widget", "candidate", 5)
        self.assertEqual(row["cases"], 10)
        self.assertGreater(row["ha_fresh_30s"], 0)
        self.assertEqual(row["phone_not_observed"], 10)
        self.assertIsNone(row["phone_p95"])


if __name__ == "__main__":
    unittest.main()
