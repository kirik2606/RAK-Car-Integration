"""Agent-only, deterministic discrete-event model of Tecel status delivery.

This is not a Tecel implementation or a benchmark of their infrastructure.
The inputs are hypothetical and the outputs characterize those inputs only.
The model never imports a network library or uses real vehicles.
"""
from __future__ import annotations

import argparse
import csv
import heapq
import itertools
import json
import math
import random
import sys
from collections import Counter
from dataclasses import dataclass, field

SEED = 24122026
BASE_GRACE = 3.0
BASE_WINDOW = 20.0
BASE_COOLDOWN = 45.0
LEASE = 30.0
SETUP_TIMEOUT = 10.0
ACK_TIMEOUT = 5.0
RETRY_BUDGET = 3
CACHE_INTERVAL = 10.0
CACHE_429_MIN = 300.0
POST_READS = (5.0, 15.0)
OLD = -8 * 3600


@dataclass(frozen=True)
class Scenario:
    action: str = "refresh"
    cars: int = 1
    workers: int = 4
    repeats: tuple[float, ...] = ()
    wake_rule: str = "held"
    fault: str = "normal"
    widget_followups: tuple[float, ...] = ()


# These are distinct deterministic experiments, not observations. Peak worker
# capacity and all distributions are stress parameters, not provider limits.
SCENARIOS = {
    "refresh_held": Scenario(),
    "refresh_latched": Scenario(wake_rule="latched"),
    "command_held": Scenario(action="command"),
    "command_latched": Scenario(action="command", wake_rule="latched"),
    "two_cars": Scenario(cars=2, workers=2, repeats=(4, 18)),
    "peak_24_cars": Scenario(action="open", cars=24, workers=2, repeats=(4, 18), fault="peak"),
    "radio_tail": Scenario(fault="slow"),
    "scheduled_widget": Scenario(action="widget", cars=2),
    "scheduled_widget_delayed_read": Scenario(action="widget", cars=2, widget_followups=(30,)),
    "manual_widget": Scenario(action="tapwidget", widget_followups=(30, 60, 90, 120)),
    "passive_push_lost": Scenario(action="command", wake_rule="latched", fault="no_push"),
    "command_ack_lost": Scenario(action="command", fault="no_cmd_ack"),
    "rate_limited": Scenario(fault="429", repeats=(10,)),
    "access_denied": Scenario(cars=2, fault="403", repeats=(10,)),
    "direct_rescue": Scenario(fault="direct"),
    "early_service_packet": Scenario(fault="early"),
    "wake_takes_35s": Scenario(fault="35"),
    "renew_at_20s": Scenario(fault="35", repeats=(20,)),
    "switch_A_B": Scenario(action="open", cars=2, fault="switch"),
    "vehicle_offline": Scenario(action="command", fault="offline"),
    "transport_drop": Scenario(fault="drop"),
    "primary_generation_lost": Scenario(fault="primary_lost"),
    "primary_reconnect_explicit": Scenario(fault="primary_lost", repeats=(10,)),
    "permissions_revoked": Scenario(fault="revoked", repeats=(10,)),
    "watch_ack_lost": Scenario(fault="lost_ack"),
    "out_of_order": Scenario(fault="old_packet"),
}


def draw(trial, vehicle, stream, attempt=0):
    # Common random numbers: both policies receive the same input delays for
    # a given trial/vehicle/stream/attempt, regardless of earlier events.
    return random.Random(SEED + trial * 10000019 + vehicle * 59999
                         + stream * 193 + attempt * 17).random()


def quantile(values, p):
    if not values:
        return None
    return round(sorted(values)[max(0, math.ceil(p * len(values)) - 1)], 3)


@dataclass
class Vehicle:
    key: int
    start: float
    account: int
    generation: int = 0
    primary: bool = True
    permitted: bool = True
    window: int = 0
    stage: str = "idle"
    attempt: int = 0
    attempts_since_action: int = 0
    deadline: float = 0.0
    aux_open_at: float | None = None
    watch: int = 0
    watch_acknowledged: bool = False
    cache_after: float = -1e8
    gateway_after: float = -1e8
    widget_after: float = -1e8
    source_stamp: float = OLD
    cache_stamp: float = OLD
    ha_at: float | None = None
    phone_delay: float | None = None
    effect: bool = False
    command_writes: int = 0
    last_intent: float | None = None
    close_times: list[float] = field(default_factory=list)
    first_sample_at: float | None = None


class World:
    """A virtual clock plus scoped queues, source stamps and client policies."""

    def __init__(self, policy, scenario, trial=0, trace=False):
        if policy not in ("baseline", "candidate"):
            raise ValueError(policy)
        self.new = policy == "candidate"
        self.policy = policy
        self.scenario = SCENARIOS[scenario] if isinstance(scenario, str) else scenario
        self.trial = trial
        self.log = [] if trace else None
        self.events = []
        self.sequence = itertools.count()
        self.now = 0.0
        self.jobs = [0.0] * self.scenario.workers
        self.queue_waits = []
        self.stats = Counter()
        self.until = {}
        self.cache_until = {}
        self.denied = set()
        self.active = 0
        self.selection = None
        self.vehicles = []

        fault = self.scenario.fault
        for key in range(self.scenario.cars):
            at = key * 0.02 if fault == "peak" else (key * 7.0 if fault == "switch" else 0.0)
            vehicle = Vehicle(key, at, key // 2)
            self.vehicles.append(vehicle)
            self.at(at, self.intent, vehicle, self.scenario.action)
            for offset in self.scenario.repeats:
                self.at(at + offset, self.intent, vehicle, "refresh")
            if self.scenario.action == "widget":
                # Multiple recipients requesting the same route during onUpdate.
                for offset in (0.025, 0.06):
                    self.at(at + offset, self.intent, vehicle, "widget")
            if self.scenario.action in ("widget", "tapwidget"):
                self.at(at + 0.60, self.widget_state, vehicle)
                for offset in self.scenario.widget_followups:
                    self.at(at + offset, self.widget_state, vehicle)
            if fault == "direct":
                self.at(at + 30.0, self.direct_session, vehicle)
            if fault == "primary_lost":
                self.at(at + 2.0, self.primary_down, vehicle)
                self.at(at + 5.0, self.primary_up, vehicle)
            if fault == "revoked":
                self.at(at + 2.0, self.revoke, vehicle)
            if fault == "old_packet":
                self.at(at + 28.0, self.stale_packet, vehicle)

    def rand(self, vehicle, stream, attempt=0):
        return draw(self.trial, vehicle.key, stream, attempt)

    def at(self, time, callback, *args):
        heapq.heappush(self.events, (max(time, self.now), next(self.sequence), callback, args))

    def note(self, vehicle, message):
        if self.log is not None:
            self.log.append([round(self.now, 6), vehicle.key, message])

    def run(self):
        while self.events:
            self.now, _, callback, args = heapq.heappop(self.events)
            callback(*args)
        assert self.active == 0
        for vehicle in self.vehicles:
            assert vehicle.aux_open_at is None and vehicle.stage == "idle"
            assert vehicle.command_writes == int(self.scenario.action == "command")
        return self

    def intent(self, vehicle, kind):
        self.stats["intents"] += 1
        self.note(vehicle, kind)
        if self.scenario.fault == "switch":
            self.selection = vehicle.key

        if not vehicle.primary or not vehicle.permitted:
            return

        if kind in ("widget", "tapwidget"):
            if not self.new:
                # The isolated baseline widgets only read HA state.
                return
            if kind == "widget":
                if self.now < vehicle.widget_after:
                    self.stats["widget_coalesced"] += 1
                    return
                vehicle.widget_after = self.now + LEASE

        if kind == "command":
            vehicle.command_writes += 1
            self.stats["command_writes"] += 1
            self.note(vehicle, "primary:command_write")
            # This is an abstract action count, not a physical actuator.
            # Execution and ACK have separate virtual events and distributions.
            self.at(self.now + .35 + 1.55 * self.rand(vehicle, 10), self.physical_effect, vehicle)
            if self.scenario.fault != "no_cmd_ack":
                self.at(self.now + .15 + .7 * self.rand(vehicle, 11), self.command_ack,
                        vehicle, vehicle.generation, self.now)
            if self.new:
                self.ask(vehicle)
            return

        if not self.new and self.now < vehicle.gateway_after:
            self.stats["gateway_deferred"] += 1
            return
        vehicle.gateway_after = self.now + CACHE_INTERVAL
        self.read_cache(vehicle)
        self.ask(vehicle)

    def physical_effect(self, vehicle):
        if self.scenario.fault != "offline":
            vehicle.effect = True
            self.note(vehicle, "synthetic physical change")
        # No HA update is implied by execution or an ACK.

    def command_ack(self, vehicle, generation, sent_at):
        self.note(vehicle, "command ACK, no measurement")
        for delay in POST_READS:
            self.at(sent_at + delay, self.post_read, vehicle, generation, delay == POST_READS[0])

    def post_read(self, vehicle, generation, first):
        if generation != vehicle.generation or not vehicle.primary or not vehicle.permitted:
            return
        if vehicle.ha_at is not None:
            return
        self.read_cache(vehicle)
        if first and not self.new:
            self.ask(vehicle)

    def ask(self, vehicle):
        if not self.admitted(vehicle):
            self.stats["wake_deferred"] += 1
            return
        if self.new:
            if self.until.get(vehicle.account, 0) >= self.now + LEASE:
                self.stats["rate_deferred"] += 1
                return
            # Every eligible explicit gesture renews from NOW. Cache reads,
            # provider frames and ACKs call no code path that updates this.
            vehicle.last_intent = self.now
            vehicle.deadline = self.now + LEASE
            vehicle.attempts_since_action = 0
            if vehicle.stage != "idle":
                self.stats["renew"] += 1
                self.at(vehicle.deadline, self.expire, vehicle, vehicle.window)
                return
        else:
            if any(other.account == vehicle.account and other.stage != "idle" for other in self.vehicles) \
                    or self.until.get(vehicle.account, 0) > self.now:
                self.stats["legacy_suppressed"] += 1
                return
            vehicle.deadline = self.now + BASE_GRACE + BASE_WINDOW

        vehicle.window += 1
        vehicle.attempt = vehicle.attempts_since_action = 0
        vehicle.stage = "pending"
        self.at(vehicle.deadline, self.expire, vehicle, vehicle.window)
        self.at(self.now + (0 if self.new else BASE_GRACE), self.open, vehicle, vehicle.window)

    def admitted(self, vehicle):
        return (self.read_admitted(vehicle) and vehicle.account not in self.denied
                and self.now >= self.cache_until.get(vehicle.account, 0))

    def read_admitted(self, vehicle):
        # An auxiliary subscription refusal is not automatically a refusal of
        # existing authorized primary telemetry.
        return vehicle.primary and vehicle.permitted

    def expire(self, vehicle, window):
        if window == vehicle.window and vehicle.stage != "idle" and self.now + 1e-8 >= vehicle.deadline:
            self.finish(vehicle, "idle_expiry")

    def primary_down(self, vehicle):
        vehicle.primary = False
        vehicle.generation += 1
        self.note(vehicle, "primary generation lost")
        if vehicle.stage != "idle":
            self.finish(vehicle, "primary_lost")

    def primary_up(self, vehicle):
        vehicle.primary = True
        self.note(vehicle, "primary reconnected; no implicit auxiliary replay")

    def revoke(self, vehicle):
        vehicle.permitted = False
        if vehicle.stage != "idle":
            self.finish(vehicle, "revoked")

    def close(self, vehicle):
        if vehicle.aux_open_at is not None:
            self.stats["socket_seconds"] += self.now - vehicle.aux_open_at
            self.active -= 1
            vehicle.aux_open_at = None
            vehicle.close_times.append(self.now)
        vehicle.watch = 0
        vehicle.watch_acknowledged = False

    def finish(self, vehicle, cause):
        self.note(vehicle, cause)
        self.stats[cause] += 1
        self.close(vehicle)
        vehicle.stage = "idle"
        vehicle.window += 1

    def open(self, vehicle, window):
        if window != vehicle.window or self.now >= vehicle.deadline:
            return
        if not self.admitted(vehicle):
            self.finish(vehicle, "not_admitted")
            return
        unavailable_until = self.until.get(vehicle.account, 0)
        if unavailable_until > self.now:
            if self.new:
                self.at(min(vehicle.deadline, unavailable_until), self.open, vehicle, window)
            else:
                self.finish(vehicle, "legacy_quota")
            return
        if not self.new and vehicle.ha_at is not None:
            self.finish(vehicle, "legacy_already")
            return

        vehicle.attempt += 1
        vehicle.attempts_since_action += 1
        attempt = vehicle.attempt
        self.stats["negotiate"] += 1
        vehicle.stage = "negotiating"
        if not self.new:
            self.until[vehicle.account] = self.now + BASE_COOLDOWN

        slot = min(range(len(self.jobs)), key=self.jobs.__getitem__)
        begin = max(self.now, self.jobs[slot])
        self.queue_waits.append(begin - self.now)
        service = (.28 + .5 * self.rand(vehicle, 1, attempt)) * (3.3 if self.scenario.fault == "peak" else 1)
        self.jobs[slot] = begin + service
        self.at(self.jobs[slot], self.handshake, vehicle, window, attempt)
        # Model queued work as non-cancellable on the imaginary server.
        # Stale callbacks are still fenced on the client.
        if self.new and self.jobs[slot] - self.now > SETUP_TIMEOUT:
            self.at(self.now + SETUP_TIMEOUT, self.fail, vehicle, window, attempt, "setup_timeout")

    def current(self, vehicle, window, attempt):
        return (self.admitted(vehicle) and window == vehicle.window
                and attempt == vehicle.attempt and self.now < vehicle.deadline - 1e-9
                and vehicle.stage not in ("idle", "retry"))

    def handshake(self, vehicle, window, attempt):
        if not self.current(vehicle, window, attempt):
            return
        if self.scenario.fault == "429":
            self.cache_until[vehicle.account] = self.now + max(CACHE_429_MIN, 35)
            self.until[vehicle.account] = self.cache_until[vehicle.account]
            for other in self.vehicles:
                if other.account == vehicle.account and other.stage != "idle":
                    self.finish(other, "http_429")
            return
        if self.scenario.fault == "403":
            self.denied.add(vehicle.account)
            for other in self.vehicles:
                if other.account == vehicle.account and other.stage != "idle":
                    self.finish(other, "http_403")
            return
        assert vehicle.aux_open_at is None, "overlapping socket for a vehicle"
        vehicle.aux_open_at = self.now
        self.active += 1
        self.stats["max_parallel"] = max(self.stats["max_parallel"], self.active)
        self.at(self.now + .045 + .11 * self.rand(vehicle, 2, attempt),
                self.watch_device, vehicle, window, attempt)

    def fail(self, vehicle, window, attempt, cause):
        if not self.current(vehicle, window, attempt):
            return
        self.close(vehicle)
        self.stats[cause] += 1
        if self.new and vehicle.attempts_since_action < RETRY_BUDGET:
            vehicle.stage = "retry"
            self.at(self.now + max(1, vehicle.attempts_since_action),
                    self.open, vehicle, window)
        else:
            self.finish(vehicle, "failed")

    def watch_device(self, vehicle, window, attempt):
        if not self.current(vehicle, window, attempt):
            return
        vehicle.watch = attempt
        vehicle.stage = "watch"
        self.stats["watch"] += 1
        self.note(vehicle, "server accepted WatchDevice(false)")
        self.at(self.now + .08 + .18 * self.rand(vehicle, 3, attempt),
                self.watch_completion, vehicle, window, attempt)
        self.at(self.now + ACK_TIMEOUT, self.ack_deadline, vehicle, window, attempt)
        if self.scenario.fault == "drop" and attempt == 1:
            self.at(self.now + .4, self.fail, vehicle, window, attempt, "disconnect")
        self.start_wake(vehicle, window, attempt)

    def watch_completion(self, vehicle, window, attempt):
        if not self.current(vehicle, window, attempt):
            return
        lost = self.rand(vehicle, 4, attempt) < (.08 if self.scenario.fault == "peak" else .008)
        if lost or self.scenario.fault == "lost_ack":
            self.note(vehicle, "watch ACK lost")
            return
        vehicle.watch_acknowledged = True
        vehicle.stage = "confirmed"
        self.note(vehicle, "watch ACK, no measurement")
        # Hypothesis: an accepted non-target observation can satisfy the
        # legacy read's any-new-field condition before the requested field.
        if not self.new and self.scenario.action != "command" and (
                self.rand(vehicle, 7) < .68 or self.scenario.fault in ("early", "direct")):
            self.at(self.now + .012, self.early_packet, vehicle, window, attempt)

    def ack_deadline(self, vehicle, window, attempt):
        if self.current(vehicle, window, attempt) and not vehicle.watch_acknowledged:
            self.fail(vehicle, window, attempt, "lost_watch_ack")

    def early_packet(self, vehicle, window, attempt):
        if self.current(vehicle, window, attempt):
            self.note(vehicle, "non-target fresh field")
            self.finish(vehicle, "legacy_partial_close")

    def start_wake(self, vehicle, window, attempt):
        fault = self.scenario.fault
        if fault == "offline":
            return
        if fault == "35":
            delay = 35.0
        elif fault == "early":
            delay = 8.0
        elif fault == "direct":
            delay = 6.0
        elif fault == "slow":
            delay = 14 + 46 * self.rand(vehicle, 6)
        elif fault in ("primary_lost", "revoked", "lost_ack"):
            delay = 8.0
        else:
            delay = (1.5 + 12 * self.rand(vehicle, 6) if self.rand(vehicle, 5) < .82
                     else 14 + 27 * self.rand(vehicle, 6))
        self.at(self.now + delay, self.measure, vehicle, window, attempt, False)

    def direct_session(self, vehicle):
        # A separate, explicitly initiated external session. It does not
        # mutate the primary client's keepOffline or repeat a command.
        self.note(vehicle, "synthetic direct session")
        self.at(self.now + 6, self.measure, vehicle, -1, -1, True)

    def measure(self, vehicle, window, attempt, direct):
        if not direct and self.scenario.wake_rule == "held" and (
                vehicle.window != window or vehicle.watch != attempt):
            self.stats["interrupted_wake"] += 1
            return
        if self.scenario.action == "command" and not vehicle.effect:
            return
        if vehicle.first_sample_at is None:
            vehicle.first_sample_at = self.now
        self.note(vehicle, "new target measurement")
        self.at(self.now + .18 + .5 * self.rand(vehicle, 8, attempt), self.commit, vehicle, self.now)

    def commit(self, vehicle, stamp):
        vehicle.cache_stamp = max(vehicle.cache_stamp, stamp)
        self.stats["cache_updates"] += 1
        self.note(vehicle, "provider cache updated")
        if self.scenario.fault != "no_push" and vehicle.primary:
            self.at(self.now + .06 + .55 * self.rand(vehicle, 9), self.deliver,
                    vehicle, vehicle.generation, stamp, "primary")
        if vehicle.watch:
            self.stats["aux_copies_discarded"] += 1

    def read_cache(self, vehicle):
        if (not self.read_admitted(vehicle) or self.now < vehicle.cache_after
                or self.now < self.cache_until.get(vehicle.account, 0)):
            return
        vehicle.cache_after = self.now + CACHE_INTERVAL
        self.stats["cache_reads"] += 1
        self.at(self.now + .13, self.deliver, vehicle, vehicle.generation, vehicle.cache_stamp, "cache")

    def stale_packet(self, vehicle):
        # An old snapshot delivered after the new packet is not new evidence.
        self.deliver(vehicle, vehicle.generation, vehicle.start - 10.0, "delayed_old")

    def deliver(self, vehicle, generation, stamp, route):
        if generation != vehicle.generation or not self.read_admitted(vehicle):
            self.stats["fenced_packet"] += 1
            return
        if stamp <= vehicle.source_stamp or stamp <= vehicle.start:
            self.stats["old_or_duplicate"] += 1
            return
        vehicle.source_stamp = stamp
        if vehicle.ha_at is None:
            vehicle.ha_at = self.now
        self.note(vehicle, "HA accepted " + route)
        if not self.new and self.scenario.action == "command" and vehicle.stage != "idle":
            self.finish(vehicle, "legacy_expected")
        if self.scenario.action not in ("widget", "tapwidget"):
            self.at(self.now + .08 + .32 * self.rand(vehicle, 12),
                    self.phone, vehicle, generation)

    def widget_state(self, vehicle):
        # This is a read of HA only, never provider refresh/renew.
        self.stats["widget_reads"] += 1
        if vehicle.ha_at is not None:
            self.phone(vehicle, vehicle.generation)

    def phone(self, vehicle, generation):
        if generation != vehicle.generation or not self.read_admitted(vehicle):
            return
        if self.selection is not None and vehicle.key != self.selection:
            self.stats["route_fenced"] += 1
            return
        if vehicle.phone_delay is None:
            vehicle.phone_delay = self.now - vehicle.start
            self.note(vehicle, "phone sees target")


def calculate(scenario, policy, trials):
    totals = Counter()
    waits, phone, ha = [], [], []
    cases = max_parallel = 0
    for trial in range(trials):
        world = World(policy, scenario, trial).run()
        totals.update(world.stats)
        max_parallel = max(max_parallel, world.stats["max_parallel"])
        waits.extend(world.queue_waits)
        cases += len(world.vehicles)
        for vehicle in world.vehicles:
            if vehicle.phone_delay is not None:
                phone.append(vehicle.phone_delay)
            if vehicle.ha_at is not None:
                ha.append(vehicle.ha_at - vehicle.start)
    return {
        "scenario": scenario, "policy": policy, "cases": cases,
        "requests": totals["intents"],
        "ha_fresh_30s": sum(t <= 30 for t in ha),
        "phone_fresh_20s": sum(t <= 20 for t in phone),
        "phone_fresh_30s": sum(t <= 30 for t in phone),
        "phone_fresh_60s": sum(t <= 60 for t in phone),
        "phone_not_observed": cases - len(phone),
        "phone_p50": quantile(phone, .50), "phone_p95": quantile(phone, .95),
        "phone_p99": quantile(phone, .99), "negotiate_queue_p95": quantile(waits, .95),
        "max_parallel_aux": max_parallel,
        "aux_seconds_per_case": round(totals["socket_seconds"] / cases, 2),
        "negotiate_attempts": totals["negotiate"], "watch_sends": totals["watch"],
        "cache_reads": totals["cache_reads"], "widget_reads": totals["widget_reads"],
        "command_writes": totals["command_writes"], "renewals": totals["renew"],
        "retry_after_denials": totals["http_429"], "authorization_closures": totals["http_403"],
        "early_closures": totals["legacy_partial_close"], "interrupted_wakes": totals["interrupted_wake"],
        "setup_timeouts": totals["setup_timeout"], "watch_ack_timeouts": totals["lost_watch_ack"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=300)
    parser.add_argument("--scenario", choices=SCENARIOS)
    parser.add_argument("--trace", choices=SCENARIOS)
    parser.add_argument("--trial", type=int, default=9, help="trial index for --trace")
    parser.add_argument("--format", choices=("json", "csv"), default="json")
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    policies = ("baseline", "candidate")
    if args.trace:
        print(json.dumps({policy: World(policy, args.trace, args.trial, True).run().log
                          for policy in policies}, indent=2))
        return
    scenarios = [args.scenario] if args.scenario else SCENARIOS
    rows = [calculate(scenario, policy, args.trials) for scenario in scenarios for policy in policies]
    if args.format == "csv":
        writer = csv.DictWriter(sys.stdout, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
