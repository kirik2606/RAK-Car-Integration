"""Independent provider transports publishing the existing RAK entity contract.

The provider's response is authoritative for capabilities. Never replay a
vehicle command, including after a timeout or reconnection.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import logging
from math import isfinite
import re
from random import uniform
from time import monotonic, time

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .state_model import merge_state
from .http_transport import AccessDenied, CloudError, CloudHTTP, InvalidCredentials, TokenRejected, retry_delay
from .provider_auth import STAR_API, ZONT_API, StarlineAuth, star_code
from .provider_model import (
    COMMANDS, PROVIDERS, extension_allowed, latest_zont_gps, latest_zont_voltage_sample, pandora_state,
    starline_activity, starline_activity_fresh, starline_boolean, starline_command_payloads,
    starline_new_timer_sample, starline_obd_v3, starline_state, starline_status,
    starline_timer_sample, with_lock_fallback, zont_command, zont_heater_allowed, zont_start_blocked, zont_state,
    ZONT_TEMPERATURES, zont_temperature_assignments, zont_temperature_readings,
)

_LOGGER = logging.getLogger(__name__)


def leaves(snapshot, prefix=""):
    """Return observed, non-null scalar paths, not entire nested objects."""
    result = {}
    for key, value in snapshot.items():
        path = prefix + key
        if isinstance(value, dict):
            result.update(leaves(value, path + "."))
        elif value is not None:
            result[path] = value
    return result


class _VehicleReadScopeExpired(Exception):
    """A later I/O step no longer has the requester's original read grant."""


class ExternalClient:
    """Common catalog, observation and command lifecycle for an account."""

    interval = 300
    max_observation_age = 660
    guard_refresh_delay = 1
    guard_refresh_min_interval = 5
    guard_refresh_window = 20
    guard_refresh_attempts = 3
    guard_refresh_timeout = 4

    def __init__(self, hass, data, update, disconnect=lambda: None,
                 catalog=lambda devices: None, reauth=lambda: None, save=lambda data: None):
        self.hass = hass
        self.data = dict(data)
        self.provider = self.data["provider"]
        self.manufacturer = PROVIDERS[self.provider]
        self.session = async_get_clientsession(hass)
        self.http = CloudHTTP(self.session)
        self.update = update
        self.disconnect = disconnect
        self.catalog_callback = catalog
        self.auth_failed_callback = reauth
        self.save = save
        self.devices_ready = asyncio.Event()
        self.devices = []
        self.device_states = {}
        self.field_observed_at = {}
        self.field_observed_monotonic = {}
        self.field_measured_at = {}
        self.records = {}
        self.initial_records = {}
        self.supported = {}
        self._native_locks = set()
        self.last_seen = {}
        self.pending = set()
        self._running = False
        self._read_recoverable = False
        self._ready = False
        self._io_lock = asyncio.Lock()
        self._guard_refresh_event = asyncio.Event()
        self._guard_refresh_pending = {}
        self._guard_refresh_not_before = 0.0
        self._provider_not_before = 0.0
        self._telemetry_not_before = 0.0
        self._provider_polling = False
        self._manual_telemetry_task = None
        self._manual_telemetry_authorize = None
        self._manual_read_scopes = []
        self._read_retry_until = 0.0
        self.stage = "authentication"
        self.websocket = None  # legacy reconnect service never touches another provider
        self.command_attempts = 0
        self.command_acknowledged = 0
        self.command_unknown = 0
        self.reconnect_count = 0

    @property
    def account_id(self):
        return str(self.data["_account"])

    def device_key(self, source_id):
        # Distinguish shared vehicles on separately configured accounts.
        digest = sha256((self.account_id + ":" + str(source_id)).encode()).hexdigest()[:20]
        return self.provider + "_" + digest

    def record(self, source_id, name, model, state, commands, source):
        key = self.device_key(source_id)
        if state.get("central_lock_source") == "derived_from_guard":
            state = {name: value for name, value in state.items()
                     if name not in ("central_lock", "central_lock_source")}
        elif "central_lock" in state:
            self._native_locks.add(key)
        state = with_lock_fallback(state, key in self._native_locks)
        prior_info = self.records.get(key, ({},))[0]
        return key, ({"device_id": key, "name": str(name or prior_info.get("name") or "Vehicle"),
                      "model": str(model or prior_info.get("model") or "Unknown"), "manufacturer": self.manufacturer},
                     state, frozenset(commands) & COMMANDS, source)

    async def authenticate(self):
        self.stage = "authentication"
        try:
            async with asyncio.timeout(90):
                await self._authenticate()
                self.stage = "discovery"
                self.initial_records = await self.refresh()
                self._telemetry_not_before = monotonic() + self.interval
        except TokenRejected:
            raise InvalidCredentials("Provider authentication rejected") from None
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise CloudError("Provider unavailable") from None
        self.stage = "ready"

    def vehicle_refresh_supported(self, device_id):
        # A recently discovered but sleeping vehicle is still readable from
        # its own account. No physical online/state predicate or wake command.
        return self._running and (self._ready or self._read_recoverable) and device_id in self.records

    async def async_request_vehicle_refresh(self, device_id, authorize):
        if not self.vehicle_refresh_supported(device_id) or not callable(authorize) or authorize() is not True:
            return "unavailable"
        if self._provider_polling:
            return "reused"  # independent scheduled, authenticated account batch
        if self._manual_telemetry_task is not None:
            # One account read may serve more than one *valid* scoped
            # requester. Never rely solely on the first requester's grant.
            if len(self._manual_read_scopes) >= 16:
                return "deferred"
            self._manual_read_scopes.append((device_id, authorize))
            return "reused"
        if self._io_lock.locked() or monotonic() < max(self._provider_not_before, self._telemetry_not_before):
            return "deferred"
        self._manual_read_scopes = [(device_id, authorize)]
        self._manual_telemetry_task = asyncio.create_task(self._run_manual_telemetry(device_id, authorize))
        return "accepted"

    async def _run_manual_telemetry(self, device_id, authorize):
        try:
            async with self._io_lock:
                def scope_valid():
                    for key, check in self._manual_read_scopes:
                        if self.vehicle_refresh_supported(key) and check() is True:
                            return True
                    return False

                if (not scope_valid()
                        or monotonic() < max(self._provider_not_before, self._telemetry_not_before)):
                    return
                before = {key: dict(fields) for key, fields in self.field_measured_at.items()}
                # Refresh builds a candidate and updates provider-local source
                # clocks/caches before final scope validation. A rejected
                # candidate must not fence a later authorized observation.
                cache_names = ("_native_locks", "_star_field_activity", "_star_activity", "_star_connection_status",
                               "_star_guard_activity", "_star_exact_watermarks", "_star_field_packets",
                               "_star_future_packets", "_star_controls", "_star_control_catalog",
                               "_star_control_catalog_until", "_obd", "_obd_v3", "_star_timers",
                               "_star_timer_history", "_star_timer_stop", "_gps_watermarks", "_voltage_watermarks",
                               "_temperature_assignments",
                               "fresh_paths")
                prior_cache = {name: deepcopy(getattr(self, name)) for name in cache_names
                               if self.provider in {"starline", "zont"} and hasattr(self, name)}
                self._manual_telemetry_authorize = scope_valid
                published = False
                try:
                    async with asyncio.timeout(90):
                        records = await self.refresh()
                    self._require_manual_telemetry_scope()
                    # The normal authorized account batch still publishes to
                    # its original per-car HA identities, never to the caller.
                    self.publish(records, fresh=self._manual_telemetry_fresh(records, before))
                    published = True
                finally:
                    self._manual_telemetry_authorize = None
                    if (not published and self.provider in {"starline", "zont"}
                            and self._running and self._ready):
                        # These pollers hold the lock for all telemetry.
                        # Leave cooldowns/Retry-After intact: I/O really happened.
                        # Never restore cached data across explicit disconnect.
                        self.field_measured_at = before
                        for name, value in prior_cache.items():
                            setattr(self, name, value)
                        if "fresh_paths" not in prior_cache and hasattr(self, "fresh_paths"):
                            del self.fresh_paths
                    self._telemetry_not_before = monotonic() + self.interval
        except _VehicleReadScopeExpired:
            pass  # An already submitted HTTP request cannot be unsent.
        except (InvalidCredentials, TokenRejected):
            self._running = False
            self._lost()
            self.auth_failed_callback()
        except AccessDenied:
            self._running = False
            self._lost()
        except aiohttp.ClientResponseError as exc:
            if exc.status in (401, 403):
                self._running = False
                self._lost()
                if exc.status == 401:
                    self.auth_failed_callback()
            elif exc.status == 429 or (exc.status == 503 and (exc.headers or {}).get("Retry-After")):
                self._respect_read_cooldown(max(self.interval, retry_delay((exc.headers or {}).get("Retry-After"))))
        except CloudError as exc:
            if exc.retry_after:
                self._respect_read_cooldown(exc.retry_after)
        except Exception as exc:
            _LOGGER.debug("Manual cloud read unavailable (%s)", type(exc).__name__)
        finally:
            self._manual_telemetry_task = None
            self._manual_read_scopes.clear()

    def _require_manual_telemetry_scope(self):
        # Never inhibit scheduled or other legitimately independent I/O.
        authorize = self._manual_telemetry_authorize
        if (authorize is not None and asyncio.current_task() is self._manual_telemetry_task
                and authorize() is not True):
            raise _VehicleReadScopeExpired

    def _manual_telemetry_fresh(self, records, before):
        # A changed value is handled by normal publication. A replay of the
        # same value can renew the field only with a newer provider clock.
        return {key: {path for path, stamp in self.field_measured_at.get(key, {}).items()
                      if path not in before.get(key, {}) or stamp > before[key][path]}
                for key in records}

    async def _cancel_manual_telemetry(self):
        if self._manual_telemetry_task is not None:
            task = self._manual_telemetry_task
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._manual_telemetry_task = None

    async def _authenticate(self):
        raise NotImplementedError

    async def refresh(self):
        raise NotImplementedError

    def _publish_one(self, key, record, *, fresh=None):
        info, snapshot, commands, source = record
        previous_snapshot = self.device_states.get(key, {})
        previous = leaves(previous_snapshot)
        current = leaves(snapshot)
        if self.provider == "zont":
            # A reported transition intentionally has an unknown binary value.
            # Preserve the shared phase/binary receipt without preserving other nulls.
            if previous_snapshot.get("remote_start_phase") == "starting":
                previous["remote_start"] = None
            if snapshot.get("remote_start_phase") == "starting":
                current["remote_start"] = None
        now, wall = monotonic(), datetime.now(timezone.utc)
        observed = self.field_observed_at.setdefault(key, {})
        received = self.field_observed_monotonic.setdefault(key, {})
        # Remove fields that disappeared; never turn an absent value into off.
        for path in set(observed) - set(current):
            observed.pop(path, None)
            received.pop(path, None)
        for path, value in current.items():
            if fresh is None or path in fresh or path not in previous or previous[path] != value:
                observed[path] = wall
                received[path] = now
        self.device_states[key] = deepcopy(snapshot)
        self.records[key] = record
        self.supported.setdefault(key, set()).update(current)
        self.last_seen[key] = now
        self.update(key, snapshot)

    def publish(self, records, *, fresh=None):
        old = set(self.records)
        self._read_recoverable = False
        self._ready = True
        for key in old - set(records):
            self.records.pop(key, None)
            self.device_states.pop(key, None)
            self.field_observed_at.pop(key, None)
            self.field_observed_monotonic.pop(key, None)
            self.field_measured_at.pop(key, None)
            self.last_seen.pop(key, None)
            self.update(key, {})
        for key, record in records.items():
            self._publish_one(key, record, fresh=None if fresh is None else fresh.get(key, set()))
        catalog = [record[0] for record in records.values()]
        if catalog != self.devices:
            self.devices = catalog
            self.catalog_callback(catalog)

    def entity_signature(self, device_id):
        record = self.records.get(device_id)
        return (frozenset(self.supported.get(device_id, set())), record[2] if record else frozenset())

    def supports_field(self, device_id, path):
        return path == "last_update" or path in self.supported.get(device_id, set())

    def supports_command(self, device_id, command):
        record = self.records.get(device_id)
        return record is not None and command in record[2]

    def command_availability_reason(self, device_id, command):
        if not self.supports_command(device_id, command):
            return "unsupported"
        if not self._ready or device_id in self.pending or self._io_lock.locked():
            return "unavailable"
        if monotonic() < self._provider_not_before:
            return "rate_limited"
        return self._command_observation_reason(device_id, command)

    def _command_observation_reason(self, device_id, command):
        state = self.device_states.get(device_id, {})
        if command == "AutolaunchOn":
            # The authenticated catalog grants the native command. Absence,
            # age and vehicle connectivity telemetry do not revoke that grant.
            # Only an actual observed contradiction is a local Start veto.
            if (state.get("engine_running") is True or state.get("remote_start") is True
                    or state.get("remote_start_phase") in ("starting", "on")
                    or state.get("remote_start_readiness") == "blocked"):
                return "remote_start_not_available"
            return "available"
        if state.get("connection_state") != "Connected":
            return "vehicle_offline"
        if monotonic() - self.last_seen.get(device_id, 0) > self.max_observation_age:
            return "stale"
        return "available"

    def command_available(self, device_id, command):
        return self.command_availability_reason(device_id, command) == "available"

    def additional_command_ready(self, device_id, command):
        """Read-only readiness for a bound gateway's explicit action catalog."""
        if command not in {"AutolaunchExtend", "TrunkOpen", "SearchOn", "SearchOff", "HeaterOn", "HeaterOff",
                            "VideoRecorderOn", "VideoRecorderOff", "SirenOn", "SirenOff", "AutolaunchCombined"}:
            return False
        if not self.command_available(device_id, command):
            return False
        state = self.device_states.get(device_id, {})
        if command == "AutolaunchExtend":
            return self._gateway_extension_ready(device_id, state)
        if self.provider == "zont" and command in ("HeaterOn", "HeaterOff"):
            return zont_heater_allowed(state, command)
        return True

    def _extension_ready(self, device_id, state):
        if not extension_allowed(state, self.provider, time()):
            return False
        # A recent unrelated telemetry update must not refresh old engine evidence.
        fields = ["remote_start"]
        if self.provider in ("pandora", "zont"):
            fields.append("engine_running")
        if self.provider == "zont":
            fields.append("remote_until")
        observations = self.field_observed_monotonic.get(device_id, {})
        now = monotonic()
        return all(field in observations and
                   0 <= now - observations[field] <= self.max_observation_age
                   for field in fields)

    def _gateway_extension_ready(self, device_id, state):
        """Check provider-backed time before an Android Extend may reuse START."""
        if not self._extension_ready(device_id, state) or state.get("engine_running") is False:
            return False

        def receipt_age(path):
            observed = self.field_observed_monotonic.get(device_id, {}).get(path)
            age = monotonic() - observed if observed is not None else -1
            return age if 0 <= age <= self.max_observation_age else None

        def measurement_age(path):
            stamp = self.field_measured_at.get(device_id, {}).get(path)
            if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
                return None
            age = time() - stamp.timestamp()
            return max(0, age) if -30 <= age <= self.max_observation_age else None

        if self.provider == "starline":
            path = "remote_start_remaining_seconds"
            seconds, age = state.get(path), receipt_age(path)
            return type(seconds) is int and 0 < seconds <= 86400 and age is not None and seconds - age > 20

        if self.provider == "pandora":
            path = "remote_start_remaining_minutes"
            minutes, received, measured = state.get(path), receipt_age(path), measurement_age(path)
            if (type(minutes) is not int or not 1 <= minutes <= 1440
                    or received is None or measured is None
                    or any(measurement_age(field) is None for field in ("remote_start", "engine_running"))):
                return False
            # Whole-minute display is not a guarantee of another full minute.
            return (minutes - 1) * 60 - max(received, measured) > 10

        if self.provider == "zont":
            path = "remote_start_until"
            deadline = state.get(path)
            # ZONT uses a dedicated delay command, not START. Its provider
            # window is enforced by _extension_ready and the payload builder.
            return (receipt_age(path) is not None and isinstance(deadline, datetime)
                    and deadline.utcoffset() is not None
                    and deadline.timestamp() == state.get("remote_until")
                    and deadline.timestamp() > time())
        return False

    async def send_gateway_extension(self, device_id, authorize):
        """For the already authorized, exact bound gateway action only."""
        if not callable(authorize):
            return False
        return await self.send_command(device_id, "AutolaunchExtend", _gateway_authorize=authorize)

    async def send_command(self, device_id, command, timeout=9.0, *, _gateway_authorize=None):
        if command not in COMMANDS or not self.command_available(device_id, command):
            return False
        if _gateway_authorize is not None and (
            command != "AutolaunchExtend"
            or not self._gateway_extension_ready(device_id, self.device_states.get(device_id, {}))
        ):
            return False
        self.pending.add(device_id)
        dispatched = False
        sent_at = None
        try:
            async with self._io_lock:
                # Revalidate after acquiring the account I/O lock. Do not retry.
                record = self.records.get(device_id)
                if (not self._ready or record is None or command not in record[2]
                        or self._command_observation_reason(device_id, command) != "available"):
                    return False
                if monotonic() < self._provider_not_before:
                    return False
                def gateway_still_allowed():
                    return (_gateway_authorize() is True
                            and self._gateway_extension_ready(device_id, self.device_states.get(device_id, {})))

                # Keep the native HA button's original state gate separate.
                if command == "AutolaunchExtend":
                    if _gateway_authorize is not None:
                        if not gateway_still_allowed():
                            return False
                    elif not self._extension_ready(device_id, record[1]):
                        return False
                if self.provider == "zont":
                    if zont_start_blocked(record[1], command):
                        return False
                    if command in ("HeaterOn", "HeaterOff") and not zont_heater_allowed(record[1], command):
                        return False
                self.command_attempts += 1
                dispatched = True
                sent_at = monotonic()
                async with asyncio.timeout(timeout):
                    if _gateway_authorize is None:
                        accepted = await self._send(record[3], command)
                    else:
                        accepted = await self._send_gateway_extension_wire(record[3], gateway_still_allowed)
                if _gateway_authorize is not None and accepted is None:
                    # Post-renew admission failed before any vehicle command.
                    self.command_attempts -= 1
                    return False
                if self._running:
                    self._schedule_guard_refresh(record[3].device_id if self.provider == "pandora" else record[3], command, sent_at=sent_at)
                if accepted:
                    self.command_acknowledged += 1
                    return True
                self.command_unknown += 1
        except (InvalidCredentials, TokenRejected):
            self.command_unknown += 1
            self._running = False
            self._lost()
            self.auth_failed_callback()
        except AccessDenied:
            self.command_unknown += 1
            self._running = False
            self._lost()
        except asyncio.CancelledError:
            self.command_unknown += 1
            # The HA gateway may time out after the one provider write is in
            # flight. Keep the existing bounded observation, not the command.
            if dispatched and self._running and self._ready:
                self._schedule_guard_refresh(record[3].device_id if self.provider == "pandora" else record[3], command, sent_at=sent_at)
            raise
        except CloudError as exc:
            self.command_unknown += 1
            if exc.retry_after:
                self._respect_provider_cooldown(exc.retry_after)
            elif dispatched and self._running:
                self._schedule_guard_refresh(record[3].device_id if self.provider == "pandora" else record[3], command, sent_at=sent_at)
        except (TimeoutError, aiohttp.ClientError, OSError):
            self.command_unknown += 1
            if dispatched and self._running:
                self._schedule_guard_refresh(record[3].device_id if self.provider == "pandora" else record[3], command, sent_at=sent_at)
        except Exception:
            self.command_unknown += 1
        finally:
            self.pending.discard(device_id)
        return False

    async def _send(self, source, command):
        raise NotImplementedError

    async def _send_gateway_extension_wire(self, source, still_allowed):
        # The default send has no awaited preflight before the device request.
        return await self._send(source, "AutolaunchExtend")

    def _respect_read_cooldown(self, seconds):
        # The same account telemetry endpoint is used for manual and post-
        # command reads. A declined read is not an actuator authorization.
        self._read_retry_until = max(self._read_retry_until, monotonic() + seconds)
        self._guard_refresh_not_before = max(self._guard_refresh_not_before, self._read_retry_until)
        self._telemetry_not_before = max(self._telemetry_not_before, self._read_retry_until)

    def _respect_provider_cooldown(self, seconds):
        self._provider_not_before = max(self._provider_not_before, monotonic() + seconds)
        self._guard_refresh_not_before = max(self._guard_refresh_not_before, self._provider_not_before)
        self._guard_refresh_pending.clear()

    def _lost(self):
        self._guard_refresh_pending.clear()
        self._guard_refresh_event.set()
        self._ready = False
        self._read_recoverable = False
        self.records.clear()
        self.device_states.clear()
        self.field_observed_at.clear()
        self.field_observed_monotonic.clear()
        self.field_measured_at.clear()
        self.last_seen.clear()
        self.disconnect()

    def _schedule_guard_refresh(self, source_id, command, *, sent_at=None):
        now = monotonic() if sent_at is None else sent_at
        field, expected = ("guard", "SafeGuardOn" if command == "GuardOn" else "SafeGuardOff") if command in ("GuardOn", "GuardOff") else (
            ("remote_start" if self.provider == "starline" else "engine_running", command == "AutolaunchOn")
            if command in ("AutolaunchOn", "AutolaunchOff") else (None, None))
        self._guard_refresh_pending[self.device_key(source_id)] = {
            "field": field, "expected": expected, "sent": now, "deadline": now + self.guard_refresh_window,
            "next": now + self.guard_refresh_delay, "attempts": 0,
        }
        self._guard_refresh_event.set()

    def _guard_confirmed(self, key, pending):
        field = pending.get("field", "guard")
        if field is None:
            return pending["attempts"] > 0
        return (self.device_states.get(key, {}).get(field) == pending["expected"]
                and self.field_observed_monotonic.get(key, {}).get(field, -1) >= pending["sent"])

    async def _guard_refresh_loop(self):
        """Read cloud state within 20s; never replay a vehicle command.

        One account-wide request at a time, nominally at +1/+6/+11s.
        Always attempt the first read even if WS has already confirmed the
        transition. Stop after a fresh matching observation, 3 reads, the
        absolute deadline, disconnect or provider access/rate-limit refusal.
        """
        while self._running:
            self._guard_refresh_event.clear()
            now = monotonic()
            for key, pending in list(self._guard_refresh_pending.items()):
                if (now >= pending["deadline"] or pending["attempts"] >= self.guard_refresh_attempts
                        or (pending["attempts"] and self._guard_confirmed(key, pending))):
                    self._guard_refresh_pending.pop(key, None)
            if not self._guard_refresh_pending:
                await self._guard_refresh_event.wait()
                continue
            next_at = max(self._guard_refresh_not_before,
                          min(p["next"] for p in self._guard_refresh_pending.values()))
            wake_at = min(next_at, min(p["deadline"] for p in self._guard_refresh_pending.values()))
            if wake_at > now:
                try:
                    await asyncio.wait_for(self._guard_refresh_event.wait(), wake_at - now)
                except TimeoutError:
                    pass
                continue
            try:
                # The deadline also bounds waiting for the account I/O lock.
                async with asyncio.timeout(max(0, min(p["deadline"] for p in
                            self._guard_refresh_pending.values()) - now)):
                    async with self._io_lock:
                        if not self._running or not self._ready:
                            self._guard_refresh_pending.clear()
                            continue
                        now = monotonic()
                        if now < self._guard_refresh_not_before:
                            continue
                        targets = {key: p for key, p in self._guard_refresh_pending.items()
                                   if p["next"] <= now < p["deadline"]
                                   and p["attempts"] < self.guard_refresh_attempts
                                   and not (p["attempts"] and self._guard_confirmed(key, p))}
                        if not targets:
                            continue
                        before = {key: self.field_observed_monotonic.get(key, {}).get(p.get("field", "guard"))
                                  for key, p in targets.items()}
                        self._guard_refresh_not_before = now + self.guard_refresh_min_interval
                        for pending in targets.values():
                            pending["attempts"] += 1
                            pending["next"] = now + self.guard_refresh_min_interval
                        timeout = min(self.guard_refresh_timeout,
                                      min(p["deadline"] for p in targets.values()) - now)
                        async with asyncio.timeout(timeout):
                            await self._read_guard_state(targets, before)
            except (InvalidCredentials, TokenRejected):
                self._running = False
                self._lost()
                self.auth_failed_callback()
                return
            except AccessDenied:
                self._running = False
                self._lost()
                return
            except aiohttp.ClientResponseError as exc:
                if exc.status in (401, 403):
                    self._running = False
                    self._lost()
                    if exc.status == 401:
                        self.auth_failed_callback()
                    return
                if exc.status == 429:
                    self._guard_refresh_pending.clear()
                    self._respect_read_cooldown(max(
                        self.interval, retry_delay((exc.headers or {}).get("Retry-After"))))
            except CloudError as exc:
                if exc.retry_after:
                    self._guard_refresh_pending.clear()
                    self._respect_read_cooldown(exc.retry_after)
                continue
            except (TimeoutError, aiohttp.ClientError, OSError):
                continue
            except Exception:
                # Unexpected protocol shape: do not keep querying.
                self._guard_refresh_pending.clear()
                _LOGGER.warning("Provider guard state reconciliation unavailable")

    def _can_use_sibling_measurements(self, key, targets):
        """Use an ordinary already-returned row only, never expand a request or target."""
        return (self._running and self._ready and self._manual_telemetry_authorize is None
                and key in self.records and key not in self.pending
                and key not in self._guard_refresh_pending
                and any(k in self.records and monotonic() < p["deadline"] for k, p in targets.items()))

    def _apply_guard_read(self, key, guard, before):
        if (guard not in ("SafeGuardOn", "SafeGuardOff")
                or self.field_observed_monotonic.get(key, {}).get("guard") != before[key]
                or key not in self.records):
            return False
        info, old, commands, source = self.records[key]
        snapshot = dict(old)
        snapshot["guard"] = guard
        if key not in self._native_locks:
            snapshot.pop("central_lock", None)
            snapshot.pop("central_lock_source", None)
            snapshot = with_lock_fallback(snapshot)
        fresh = {"guard"}
        if snapshot.get("central_lock_source") == "derived_from_guard":
            fresh.add("central_lock")
        self._publish_one(key, (info, snapshot, commands, source), fresh=fresh)
        return True

    def _apply_command_read(self, key, values, fields, before, pending, *, clear=(), fresh_paths=None):
        field = pending.get("field")
        if key not in self.records or (field is not None and
                self.field_observed_monotonic.get(key, {}).get(field) != before[key]):
            return
        info, old, commands, source = self.records[key]
        updated = {name: values[name] for name in fields if name in values}
        removed = set(clear) & old.keys() - updated.keys()
        if updated or removed:
            snapshot = {name: value for name, value in old.items() if name not in removed}
            snapshot.update(updated)
            fresh = set(updated) if fresh_paths is None else set(updated) & fresh_paths
            self._publish_one(key, (info, snapshot, commands, source), fresh=fresh)

    async def _read_guard_state(self, targets, before):
        """Provider-specific account-wide read; no physical update request."""
        return

    async def run(self):
        self._running = True
        refresh_task = asyncio.create_task(self._guard_refresh_loop())
        try:
            self.publish(self.initial_records, fresh=getattr(self, "fresh_paths", None))
            self.initial_records = {}
            self.devices_ready.set()
            delay = self.interval
            failures = 0
            while self._running:
                next_at = max(self._provider_not_before, self._telemetry_not_before)
                await asyncio.sleep(max(delay, next_at - monotonic()))
                if not self._running:
                    break
                try:
                    if self._manual_telemetry_task is not None:
                        await asyncio.shield(self._manual_telemetry_task)
                        delay = 0
                        continue
                    async with self._io_lock:
                        if (self._manual_telemetry_task is not None
                                or monotonic() < max(self._provider_not_before, self._telemetry_not_before)):
                            delay = 0
                            continue
                        self._provider_polling = True
                        try:
                            async with asyncio.timeout(90):
                                records = await self.refresh()
                        finally:
                            self._provider_polling = False
                            self._telemetry_not_before = monotonic() + self.interval
                    self.publish(records, fresh=getattr(self, "fresh_paths", None))
                    delay = self.interval
                    failures = 0
                except (InvalidCredentials, TokenRejected):
                    self.auth_failed_callback()
                    break
                except AccessDenied:
                    _LOGGER.warning("Provider refused access; automatic requests stopped")
                    break
                except Exception as exc:
                    transient = isinstance(exc, (TimeoutError, OSError, aiohttp.ClientError)) or (
                        isinstance(exc, CloudError) and (exc.status in {429, 502, 503, 504}
                        or str(exc) == "Cloud HTTP transport failed"))
                    if transient:
                        # Keep last-known display and its original field ages,
                        # never publish or authorize a command from this failure.
                        self._ready = False
                        self._read_recoverable = True
                        self.catalog_callback(self.devices)
                        self._guard_refresh_pending.clear()
                        self._guard_refresh_event.set()
                    else:
                        self._lost()
                    self.reconnect_count += 1
                    failures += 1
                    delay = max(getattr(exc, "retry_after", 0) or 0,
                                min(3600, self.interval * 2 ** min(failures - 1, 5))) + uniform(0, 10)
                    _LOGGER.warning("Provider update unavailable (%s)", type(exc).__name__)
        finally:
            self._running = False
            refresh_task.cancel()
            await asyncio.gather(refresh_task, return_exceptions=True)
            await self._cancel_manual_telemetry()
            self._lost()

    def stop(self):
        self._running = False
        if self._manual_telemetry_task is not None:
            self._manual_telemetry_task.cancel()
        self._lost()


class StarlineClient(ExternalClient):
    """StarLine Open API, conservative account-wide cloud polling."""

    _STATUS_FIELDS = frozenset({"ignition_switch", "engine_running", "remote_start", "program_neutral"})
    _TIMER_FIELD = "remote_start_remaining_seconds"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._obd = {}
        self._obd_v3 = {}
        self._star_timers = {}
        self._star_timer_history = {}
        self._star_timer_stop = {}  # Only an accepted stop fences samples from its previous episode.
        self._obd_index = 0
        self._next_obd = 0.0
        self._star_controls = {}
        # The controls library is model/device-specific and stable for hours.
        # Cache it instead of spending one API request on every telemetry poll.
        self._star_control_catalog = {}
        self._star_control_catalog_until = {}
        self._star_activity = {}
        self._star_guard_activity = {}
        self._star_field_activity = {}
        self._star_connection_status = {}  # Only explicit account catalog status, independent of IO clocks.
        # Separate exact state-packet clocks from account activity. The
        # latter orders display values but cannot establish command proof.
        self._star_exact_watermarks = {}
        self._star_field_packets = {}
        self._star_future_packets = {}

    async def _authenticate(self):
        session = self.data["starline_session"]
        self.data["_account"] = str(session["user_id"])
        if not self.account_id.isdigit():
            raise CloudError("Invalid StarLine account ID")
        await self._renew()

    async def _renew(self):
        self._require_manual_telemetry_scope()
        session = self.data["starline_session"]
        if time() + self.interval < session["expires"]:
            return
        updated = await StarlineAuth(self.session).exchange(session["slid"])
        if updated["user_id"] != self.account_id:
            raise InvalidCredentials("StarLine account changed")
        self.data["starline_session"] = updated
        self.save(dict(self.data))

    async def _request(self, method, path, **kwargs):
        self._require_manual_telemetry_scope()
        result, _ = await self.http.request(
            method, STAR_API + path,
            headers={"Cookie": "slnet=" + self.data["starline_session"]["slnet"]},
            **kwargs,
        )
        star_code(result)
        return result

    async def _controls_for(self, device_id, fallback):
        now = monotonic()
        expires = self._star_control_catalog_until.get(device_id, 0.0)
        if now < expires and device_id in self._star_control_catalog:
            cached = self._star_control_catalog[device_id]
            return fallback if cached is None else cached

        try:
            # Official Open API: this endpoint lists every control supported
            # by this device model; user_info.controls is only the configured
            # remote-button list and may omit otherwise supported actions.
            response = await self._request("GET", "device/" + device_id + "/ctrls_library")
            controls = response.get("controls")
            if isinstance(controls, (dict, list)):
                self._star_control_catalog[device_id] = controls
                self._star_control_catalog_until[device_id] = now + 21600
                return controls
        except (InvalidCredentials, TokenRejected):
            raise
        except AccessDenied:
            # Shared/limited accounts may not be allowed to read the catalog.
            pass
        except CloudError as exc:
            if exc.retry_after:
                raise
            # A catalog failure must not take down otherwise valid telemetry.
            pass

        self._star_control_catalog[device_id] = None
        self._star_control_catalog_until[device_id] = now + 3600
        return fallback

    def _manual_telemetry_fresh(self, records, before):
        result = super()._manual_telemetry_fresh(records, before)
        for key, record in records.items():
            packets = self._star_field_packets.get(str(record[3]), {})
            result[key].update(path for path in getattr(self, "fresh_paths", {}).get(key, ())
                               if packets.get(path) is not None or (path == "connection_state"
                                   and str(record[3]) in self._star_connection_status))
        return result

    def _record_timer_stop(self, raw_id, stamp):
        previous = self._star_timer_history.get(raw_id)
        self._star_timer_stop[raw_id] = max(self._star_timer_stop.get(raw_id, 0),
                                             stamp or 0, previous[0] if previous else 0)
        self._star_timers.pop(raw_id, None)

    def _star_merge(self, raw_id, raw, values):
        """Apply each reported field independently; activity is ordering, not measurement."""
        key = self.device_key(raw_id)
        old = self.device_states.get(key, {})
        stamp = starline_activity(raw)
        clocks = self._star_field_activity.setdefault(raw_id, {})
        valid = starline_activity_fresh(raw, time(), self.max_observation_age)
        car = raw.get("car_state")
        car = car if isinstance(car, dict) else {}
        explicit = {"run": "ignition_switch", "ign": "engine_running", "r_start": "remote_start",
                    "neutral": "program_neutral", "arm": "guard", "hood": "hood",
                    "trunk": "trunk", "door": "doors", "alarm": "alarm",
                    "hbrake": "parking_brake"}
        by_field = {field: wire for wire, field in explicit.items()}
        exact_clock = starline_activity({"ts_activity": car.get("ts")})
        exact_watermarks = self._star_exact_watermarks.setdefault(raw_id,{})
        packets = self._star_field_packets.setdefault(raw_id,{})
        future = self._star_future_packets.setdefault(raw_id,{})
        receipt = time()
        patch = dict(values)
        if "car_state" in raw and raw["car_state"] is None:
            for field in explicit.values():
                patch[field] = None
        for wire, field in explicit.items():
            if wire in car and car[wire] is None and field not in patch:
                patch[field] = None
        for wire, field in (("battery", "accum_voltage"), ("ctemp", "inside_temp"),
                            ("etemp", "engine_temp"), ("gsm_lvl", "gsm_level")):
            if wire in raw and raw[wire] is None:
                patch[field] = None
        mileage = raw.get("mileage")
        if "mileage" in raw and (mileage is None or (
            isinstance(mileage, dict) and "val" in mileage and mileage["val"] is None
        )):
            patch["route"] = None
        if "ctemp" not in raw and "mayak_temp" in raw and raw["mayak_temp"] is None:
            patch["inside_temp"] = None
        if "connection_state" in patch:
            # Decode only the catalog's documented 0/1 status (not a
            # truthy string, float, or SDK default for absent status).
            status = raw.get("status")
            if type(status) in (str, int) and status in (0, 1, "0", "1"):
                patch["connection_state"] = "Connected" if status in (1, "1") else "Disconnected"
            else:
                patch.pop("connection_state", None)
        if "status" in raw and raw["status"] is None:
            patch["connection_state"] = None
        if "position" in raw and raw["position"] is None:
            patch.update(geo=None, geo_ext=None)
        if "balance" in raw:
            active = (raw["balance"].get("active") if isinstance(raw["balance"], dict) else None)
            if raw["balance"] is None or (isinstance(raw["balance"], dict)
                                          and "active" in raw["balance"] and active is None):
                patch["balance"] = None
        # Independently supplied balance/cell attributes have separate clocks;
        # GPS coordinates are a single coherent fix.
        for group in ("balance", "geo_ext"):
            if isinstance(patch.get(group), dict):
                parts = patch.pop(group)
                for sub, value in parts.items():
                    patch[group+"."+sub] = value
        accepted = {}
        fresh = set()
        old_parts = leaves(old)
        for field, value in patch.items():
            if field == "connection_state":
                # Explicit status is separate from all physical measurements.
                # The account activity proxy orders it; an old/equal cached
                # online row cannot undo a newer offline report.
                previous, previous_value = self._star_connection_status.get(raw_id, (None, None))
                dated = stamp is not None and stamp <= receipt
                if value is not None and previous is not None and (
                        not dated or stamp < previous or (stamp == previous and (
                            field not in old or (previous_value == "Disconnected" and value == "Connected")))):
                    continue
                accepted[field] = value
                if dated and value in ("Connected", "Disconnected"):
                    self._star_connection_status[raw_id] = (stamp, value)
                if field not in old or old[field] != value or (dated and (previous is None or stamp > previous)):
                    fresh.add(field)
                continue
            # A malformed or future clock must never fence a valid later reading.
            previous = clocks.get(field)
            if "." in field:
                previous = max(previous or 0, clocks.get(field.split(".", 1)[0], 0)) or None
            elif field in ("balance", "geo_ext") and value is None:
                previous = max([previous or 0] + [stamp for path, stamp in clocks.items()
                                                 if path.startswith(field+".")]) or None
            if field == "guard":
                previous = max(previous or 0, self._star_guard_activity.get(raw_id, 0)) or None
            # Only the actual reported car_state field owns state.ts.
            # Unrelated temperature/activity cannot replace this clock.
            packet_stamp = exact_clock if by_field.get(field) in car else None
            last_exact = exact_watermarks.get(field)
            bad = future.setdefault(field, set())
            bad.intersection_update({value for value in bad
                                     if value >= receipt - self.max_observation_age})
            if packet_stamp is not None and packet_stamp > receipt:
                # Quarantine first-received impossible future stamps. A
                # later replay is still not proof; do not make those
                # stamps an ordering watermark for valid earlier samples.
                bad.add(packet_stamp)
                continue
            if packet_stamp is not None and packet_stamp in bad:
                continue
            exact_valid = packet_stamp is not None and packet_stamp <= receipt
            exact_recent = exact_valid and receipt - packet_stamp <= self.max_observation_age
            if packet_stamp is not None and last_exact is not None and packet_stamp <= last_exact:
                # The exact per-field packet already won. An account clock
                # change or another field in the same second cannot rewrite it.
                continue
            if not valid and not exact_recent:
                if field in self._STATUS_FIELDS or previous is not None or (stamp is not None and stamp > receipt + 30):
                    continue
            if (previous is not None and (stamp is None or stamp < previous)
                    and not (exact_valid and (last_exact is None or packet_stamp > last_exact))):
                continue
            accepted[field] = value
            if valid:
                clocks[field] = max(clocks.get(field,0), stamp)
            advanced = (exact_valid and
                        (last_exact is not None and packet_stamp > last_exact
                         or last_exact is None and (previous is None or packet_stamp > previous)))
            if exact_valid:
                exact_watermarks[field] = packet_stamp
            compared = old_parts if "." in field else old
            # New account activity alone is not a new dated observation;
            # never renew an unchanged exact state packet's receipt.
            activity_advanced = (not exact_valid and last_exact is None and valid
                                 and (previous is None or stamp > previous))
            changed = field not in compared or value != compared.get(field) or advanced or activity_advanced
            if changed:
                fresh.update(leaves({field: value}))
                if by_field.get(field) in car:
                    packets[field] = packet_stamp if exact_valid else None
                elif field in by_field:
                    packets[field] = None
            elif exact_valid and field not in packets:
                # Learning a clock on an identical cache replay does not
                # invent a new receipt.
                packets[field] = packet_stamp
            elif (not exact_valid and by_field.get(field) in car and valid
                  and previous is not None and stamp > previous):
                # Newly reported undated value may be useful for display,
                # but cannot transfer an earlier field's proof clock.
                packets[field] = None
        expanded = {}
        for path, value in accepted.items():
            if "." in path:
                group, sub = path.split(".", 1)
                expanded.setdefault(group, {})[sub] = value
            else:
                expanded[path] = value
        state = merge_state(old, expanded)
        for field, value in expanded.items():
            if value is None:
                state.pop(field, None)
        if accepted.get("remote_start") is False:
            # This state made it through per-field ordering. Prefer its own
            # packet time; account activity is not a measurement timestamp.
            self._record_timer_stop(raw_id, packets.get("remote_start"))
        if "guard" in accepted and key not in self._native_locks:
            state.pop("central_lock", None)
            state.pop("central_lock_source", None)
        return state, fresh

    async def refresh(self):
        from starline import StarlineDevice

        await self._renew()
        result = await self._request("GET", "v2/user/" + self.account_id + "/user_info")
        owned = result.get("devices")
        shared = result.get("shared_devices")
        if not isinstance(owned, list) or not isinstance(shared, list):
            raise CloudError("Invalid StarLine device list")
        # No more than one additional OBD request per ten minutes for the
        # whole account. Rotate across cars; do not multiply requests per car.
        all_devices = [(raw, True) for raw in owned] + [(raw, False) for raw in shared]
        candidates = [raw for raw, _ in all_devices
                      if isinstance(raw, dict) and str(raw.get("device_id", "")).isdigit()
                      and isinstance(raw.get("functions"), list) and "obd_params" in raw["functions"]]
        fresh_obd = fresh_timer = None
        optional_deferred = False
        if candidates and monotonic() >= self._next_obd:
            raw = candidates[self._obd_index % len(candidates)]
            self._obd_index += 1
            self._next_obd = monotonic() + 600
            raw_id = str(raw["device_id"])
            try:
                detail = await self._request("GET", "v3/device/" + raw_id + "/data")
                now = time()
                timer = starline_timer_sample(detail, raw_id, now, self.max_observation_age,
                                             previous=self._star_timer_history.get(raw_id))
                if timer is not None and timer[0] <= self._star_timer_stop.get(raw_id, 0):
                    timer = None
                history_sample = self._star_timer_history.get(raw_id)
                new_session = (self.device_states.get(self.device_key(raw_id), {}).get("remote_start") is False
                               and timer is not None and history_sample is not None
                               and timer[0] > history_sample[0])
                if starline_new_timer_sample(history_sample, timer) or new_session:
                    self._star_timer_history[raw_id] = self._star_timers[raw_id] = timer
                    fresh_timer = raw_id
                elif (isinstance(detail.get("data"), dict)
                      and str(detail["data"].get("device_id")) == raw_id
                      and isinstance(detail["data"].get("state"), dict)
                      and detail["data"]["state"].get("r_start") is False
                      and type(detail["data"]["state"].get("ts")) in (int, float)
                      and 0 <= now - detail["data"]["state"]["ts"] <= self.max_observation_age
                      and (raw_id not in self._star_timer_history
                           or detail["data"]["state"]["ts"] >= self._star_timer_history[raw_id][0])):
                    self._record_timer_stop(raw_id, detail["data"]["state"]["ts"])
                projected = starline_obd_v3(detail, raw_id, now)
                if projected is not None:
                    values, stamp = projected
                    samples = self._obd_v3.setdefault(raw_id, {})
                    obd_wire = detail["data"]["obd"]
                    for wire, path in (("fuel_litres","fuel_level"), ("fuel_percent","fuel_percent"),
                                       ("mileage","route")):
                        if wire in obd_wire and obd_wire[wire] is None:
                            values[path] = None
                    for path, value in values.items():
                        if path not in samples or stamp > samples[path][1]:
                            samples[path] = (value, stamp)
                    fresh_obd = raw_id
                else:
                    obd = await self._request("GET", "v1/device/" + raw_id + "/obd_params")
                    if isinstance(obd.get("obd_params"), dict):
                        self._obd[raw_id] = obd["obd_params"]
                        fresh_obd = raw_id
            except (InvalidCredentials, TokenRejected, AccessDenied):
                raise
            except CloudError as exc:
                if exc.retry_after:
                    self._respect_provider_cooldown(exc.retry_after)
                    optional_deferred = True
                # A failed optional read is not a report that previous readings vanished.
                # Preserve their original receipt and source clocks.
        records, fresh_paths, payloads, activity = {}, {}, {}, {}
        measured = {}
        seen = set()
        for raw, is_owned in all_devices:
            if not isinstance(raw, dict) or not str(raw.get("device_id", "")).isdigit():
                continue
            raw_id = str(raw["device_id"])
            if raw_id in seen:
                continue
            seen.add(raw_id)
            status_valid = raw.get("status") in (0, 1, "0", "1")
            key = self.device_key(raw_id)
            device = StarlineDevice()
            device.update({**raw, "status": raw.get("status") if status_valid else 0,
                           "balance": raw.get("balance") or {},
                           "functions": raw.get("functions") or [],
                           "car_state": raw.get("car_state") or {}})
            # Primary telemetry and optional cached OBD have different clocks.
            primary = starline_state(device)
            if not status_valid:
                primary.pop("connection_state", None)
                if "gsm_lvl" in raw:
                    # An unknown connection does not authorize a new online
                    # GSM projection. Keep the prior reading unless explicit null.
                    primary.pop("gsm_level", None)
            legacy_projection = {}
            if raw_id in self._obd:
                device.update_obd(self._obd[raw_id])
                legacy_projection = starline_state(device)
            key = self.device_key(raw_id)
            source_activity = {"ts_activity": raw.get("ts_activity")}
            old_activity = self._star_activity.get(raw_id, {})
            old_stamp, new_stamp = starline_activity(old_activity), starline_activity(source_activity)
            source_valid = starline_activity_fresh(source_activity, time(), self.max_observation_age)
            state, new_paths = self._star_merge(raw_id, raw, primary)
            if state.get("remote_start") is not True:
                self._star_timers.pop(raw_id, None)
            timer = self._star_timers.get(raw_id)
            if timer is not None:
                state[self._TIMER_FIELD] = timer[1]
                if fresh_timer == raw_id:
                    new_paths.add(self._TIMER_FIELD)
            else:
                state.pop(self._TIMER_FIELD, None)
            previous_measurements = self.field_measured_at.get(key, {})
            measurements = {}
            projection = self._obd_v3.get(raw_id, {})
            for path, (value, stamp) in projection.items():
                sample = datetime.fromtimestamp(stamp, timezone.utc)
                old_sample = previous_measurements.get(path)
                if old_sample is not None and sample < old_sample:
                    state[path] = self.device_states[key][path]
                    measurements[path] = old_sample
                    new_paths.discard(path)
                    continue
                if value is None:
                    state.pop(path, None)
                    continue
                state[path] = value
                measurements[path] = sample
                if old_sample is None or sample > old_sample:
                    new_paths.add(path)
                else:
                    new_paths.discard(path)
            command_source = raw
            functions = raw.get("functions")
            if not optional_deferred and is_owned and isinstance(functions, list) and "state" in functions:
                try:
                    controls = await self._controls_for(raw_id, raw.get("controls"))
                except (InvalidCredentials, TokenRejected, AccessDenied):
                    raise
                except CloudError as exc:
                    if not exc.retry_after:
                        raise
                    self._respect_provider_cooldown(exc.retry_after)
                    optional_deferred = True
                else:
                    command_source = {**raw, "controls": controls}
            commands = starline_command_payloads(command_source, is_owned)
            payloads[raw_id] = commands
            activity[raw_id] = (source_activity if source_valid and
                                (old_stamp is None or new_stamp >= old_stamp) else old_activity)
            if raw_id in self._obd:
                cached = self._obd[raw_id]
                for field, raw_field in (("fuel_level", "fuel"), ("fuel_percent", "fuel"), ("route", "mileage")):
                    sample = cached.get(raw_field)
                    ts = sample.get("ts") if isinstance(sample, dict) else None
                    if field in legacy_projection and field not in projection and type(ts) in (float, int) and 0 < ts < 4102444800 and ts <= time() + 30:
                        sample_at = datetime.fromtimestamp(ts, timezone.utc)
                        previous = previous_measurements.get(field)
                        if previous is not None and sample_at <= previous:
                            if field in self.device_states.get(key, {}):
                                state[field] = self.device_states[key][field]
                                measurements[field] = previous
                                new_paths.discard(field)
                        else:
                            state[field] = legacy_projection[field]
                            measurements[field] = sample_at
                            new_paths.add(field)
            measured[key] = {field: stamp for field, stamp in previous_measurements.items()
                             if field in state and field not in new_paths}
            measured[key].update(measurements)
            if state.get("central_lock_source") == "derived_from_guard" and "guard" in new_paths:
                new_paths.add("central_lock")
            if "guard" in new_paths:
                new_paths.add("central_lock")
            key, record = self.record(raw_id, device.name, device.typename, state, commands, raw_id)
            records[key] = record
            fresh_paths[key] = new_paths
        # Removed vehicles cannot inherit a countdown from an older catalog.
        for raw_id in self._star_timers.keys() - activity.keys():
            self._star_timers.pop(raw_id, None)
        for raw_id in self._star_timer_history.keys() - activity.keys():
            self._star_timer_history.pop(raw_id, None)
        for table in (self._star_timer_stop,self._star_field_activity,self._star_exact_watermarks,
                      self._star_field_packets,self._star_future_packets,self._star_connection_status):
            for removed in table.keys()-activity.keys():
                table.pop(removed)
        if optional_deferred:
            # Partial catalog: publish telemetry only for this batch. Restore
            # commands only on a successful later read, never on a timer.
            records = {key: (info, state, frozenset(), source)
                       for key, (info, state, _commands, source) in records.items()}
            payloads = {}
        self.field_measured_at = measured
        self._star_controls = payloads
        self._star_activity = activity
        self._star_guard_activity = {key: stamp for key, stamp in self._star_guard_activity.items()
                                     if key in activity}
        self.fresh_paths = fresh_paths
        return records

    def _schedule_guard_refresh(self, source_id, command, *, sent_at=None):
        super()._schedule_guard_refresh(source_id, command, sent_at=sent_at)
        pending = self._guard_refresh_pending[self.device_key(source_id)]
        pending["sent_wall"] = time() - max(0, monotonic()-pending["sent"])
        pending["source_baseline"] = self._star_field_packets.get(str(source_id),{}).get(pending["field"])

    def _guard_confirmed(self, key, pending):
        if not super()._guard_confirmed(key,pending):
            return False
        field = pending.get("field")
        if field is None:
            return True
        record = self.records.get(key)
        packet = self._star_field_packets.get(str(record[3]),{}).get(field) if record is not None else None
        sent = pending.get("sent_wall")
        baseline = pending.get("source_baseline")
        return (packet is not None and sent is not None and packet > sent
                and (baseline is None or packet > baseline))

    def connection_activity_at(self, device_id):
        record = self.records.get(device_id)
        stamp, status = self._star_connection_status.get(str(record[3]), (None, None)) if record else (None, None)
        state = self.device_states.get(device_id, {}).get("connection_state")
        return datetime.fromtimestamp(stamp, timezone.utc) if stamp is not None and state == status else None

    def packet_provenance(self, device_id):
        """Additive ordering evidence, not physical measurement or completion."""
        record = self.records.get(device_id)
        if record is None:
            return {}
        clocks = self._star_field_packets.get(str(record[3]),{})
        received = self.field_observed_at.get(device_id,{})
        state = self.device_states.get(device_id,{})
        result = {}
        for path, receipt in received.items():
            source_path = ("guard" if path=="central_lock"
                           and state.get("central_lock_source")=="derived_from_guard" else path)
            stamp = clocks.get(source_path)
            result[path] = (datetime.fromtimestamp(stamp,timezone.utc) if stamp is not None else None,
                            receipt)
        return result

    def split_display_clocks(self, device_id, observed, received):
        # Bound UI age by an accepted exact source-packet time if known;
        # packet_provenance still contains the original receipt separately.
        for path,(stamp,actual) in self.packet_provenance(device_id).items():
            if stamp is not None and path in received and stamp < actual:
                observed[path] = stamp
                # Preserve actual receipt for the coordinator's connection-
                # epoch checks. Source age is separate packet provenance.

    def command_availability_reason(self, device_id, command):
        reason = super().command_availability_reason(device_id, command)
        record = self.records.get(device_id)
        if command != "AutolaunchOn" and reason == "available" and (record is None or not starline_activity_fresh(self._star_activity.get(record[3], {}), time())):
            return "stale"
        return reason

    def _star_sibling_measurements(self, key, raw):
        info, old, commands, source = self.records[key]
        if str(source) != str(raw.get("device_id")):
            return
        # A partial read is not a new account catalog, grant, or confirmation.
        # Only explicitly delivered ordinary fields enter the sibling's own clock fold.
        car = raw.get("car_state")
        car = {k:v for k,v in car.items() if k in ("ign", "ts")} if isinstance(car,dict) else {}
        patch = {k:v for k,v in raw.items() if k in ("battery","ctemp","etemp","ts_activity")}
        patch["car_state"] = car
        values = starline_status(car)
        for wire, field in (("battery","accum_voltage"),("ctemp","inside_temp"),("etemp","engine_temp")):
            value = raw.get(wire)
            if type(value) in (float,int) and float("-inf") < value < float("inf") and (wire != "battery" or value >= 0):
                values[field] = value
        snapshot, fresh = self._star_merge(str(source), patch, values)
        if fresh or snapshot != old:
            self._publish_one(key, (info, snapshot, commands, source), fresh=fresh)

    async def _read_guard_state(self, targets, before):
        # Account cloud state only; no extra OBD or vehicle requests.
        await self._renew()
        result = await self._request("GET", "v2/user/" + self.account_id + "/user_info")
        for raw in result.get("devices") or []:
            if not isinstance(raw, dict):
                continue
            key = self.device_key(raw.get("device_id"))
            if key not in targets:
                if self._can_use_sibling_measurements(key, targets):
                    self._star_sibling_measurements(key, raw)
                continue
            if monotonic() >= targets[key]["deadline"] or key not in self.records:
                continue
            activity_valid = starline_activity_fresh(raw, time())
            exact_car = raw.get("car_state")
            exact_stamp = (starline_activity({"ts_activity":exact_car.get("ts")})
                           if isinstance(exact_car,dict) else None)
            exact_valid = exact_stamp is not None and 0 <= time()-exact_stamp <= self.max_observation_age
            if not activity_valid and not exact_valid:
                continue
            raw_id = str(raw["device_id"])
            info, old, commands, source = self.records[key]
            if str(source) != raw_id:
                continue
            stamp = starline_activity(raw)
            old_stamp = starline_activity(self._star_activity.get(raw_id, {}))
            clocks = self._star_field_activity.setdefault(raw_id, {})
            if not clocks and old_stamp is not None:
                for existing in old:
                    clocks.setdefault(existing, old_stamp)
            car = raw.get("car_state")
            car = car if isinstance(car, dict) else {}
            values = starline_status(car)
            # A cloud row may carry a new account voltage without online
            # status or car_state. Only accept explicitly supplied numeric data.
            for wire, name in (("battery", "accum_voltage"), ("ctemp", "inside_temp"),
                               ("etemp", "engine_temp")):
                value = raw.get(wire)
                if type(value) in (float, int) and float("-inf") < value < float("inf"):
                    if wire != "battery" or value >= 0:
                        values[name] = value
            arm = starline_boolean(car.get("arm"))
            if arm is not None:
                values["guard"] = "SafeGuardOn" if arm else "SafeGuardOff"
            for path, wire in (("trunk","trunk"), ("hood","hood"), ("doors","door"),
                               ("alarm","alarm"), ("parking_brake","hbrake")):
                value = starline_boolean(car.get(wire))
                if value is not None:
                    values[path] = value if path == "doors" else (
                        ("Open" if value else "Close") if path in ("trunk","hood") else ("On" if value else "Off"))
            # A normal user_info row also has additional telemetry. Model it
            # through the same projector, not through a target-specific slice.
            if activity_valid and raw.get("status") in (0, 1, "0", "1"):
                from starline import StarlineDevice
                device = StarlineDevice()
                device.update({**raw, "balance": raw.get("balance") or {},
                               "functions": raw.get("functions") or [], "car_state": car})
                values = {**starline_state(device), **values}
            field = targets[key].get("field", "guard")
            if field is not None and self.field_observed_monotonic.get(key, {}).get(field) != before[key]:
                values.pop(field, None)
                # Absence here means skip this target, not an explicit unknown.
                wire = {"guard":"arm", "engine_running":"ign", "remote_start":"r_start"}.get(field)
                if wire is not None:
                    car = {k:v for k,v in car.items() if k != wire}
            state, fresh = self._star_merge(raw_id, {**raw, "car_state": car}, values)
            if state.get("remote_start") is False:
                state.pop(self._TIMER_FIELD, None)
                self._star_timers.pop(raw_id, None)
            state = with_lock_fallback(state, key in self._native_locks)
            if "guard" in fresh and state.get("central_lock_source") == "derived_from_guard":
                fresh.add("central_lock")
            self._publish_one(key, (info, state, commands, source), fresh=fresh)
            # Guard-only requests cannot renew the account/permission clock.
            if activity_valid and field == "guard" and "guard" in fresh:
                self._star_guard_activity[raw_id] = stamp
            elif activity_valid and field != "guard" and (old_stamp is None or stamp >= old_stamp):
                self._star_activity[raw_id] = {"ts_activity": stamp}

    def _lost(self):
        self._obd.clear()
        self._obd_v3.clear()
        self._star_timers.clear()
        self._star_timer_history.clear()
        self._star_timer_stop.clear()
        self._star_controls.clear()
        self._star_activity.clear()
        self._star_guard_activity.clear()
        self._star_field_activity.clear()
        self._star_connection_status.clear()
        self._star_exact_watermarks.clear()
        self._star_field_packets.clear()
        self._star_future_packets.clear()
        super()._lost()

    async def send_command(self, device_id, command, timeout=20.0, *, _gateway_authorize=None):
        return await super().send_command(device_id, command, timeout=timeout,
                                          _gateway_authorize=_gateway_authorize)

    @staticmethod
    def _async_command_id(response, source, payload, expected=None):
        command_id = response.get("cmd_id")
        if (str(response.get("device_id")) != str(source)
                or response.get("type") != payload["type"]
                or type(response.get("value")) not in (int, float)
                or response.get("value") != payload["value"]
                or not isinstance(command_id, str)
                or re.fullmatch(r"[A-Za-z0-9]{32}", command_id) is None
                or expected is not None and command_id != expected):
            raise CloudError("StarLine command identity mismatch")
        return command_id

    async def _send_gateway_extension_wire(self, source, still_allowed):
        return await self._send(source, "AutolaunchExtend", _still_allowed=still_allowed)

    async def _send(self, source, command, *, _still_allowed=None):
        payload = self._star_controls.get(source, {}).get(command)
        if payload is None or (command != "AutolaunchOn"
                               and not starline_activity_fresh(self._star_activity.get(source, {}), time())):
            return False
        await self._renew()
        if _still_allowed is not None and _still_allowed() is not True:
            return None  # The locked gateway check declined; no device write occurred.
        if command == "AutolaunchOn":
            key = self.device_key(source)
            if (not self._ready or not self.supports_command(key, command)
                    or self._command_observation_reason(key, command) != "available"
                    or monotonic() < self._provider_not_before):
                return False
            payload = self._star_controls.get(source, {}).get(command)
            if payload is None:
                return False
        elif not starline_activity_fresh(self._star_activity.get(source, {}), time()):
            return False
        payload = {"type": payload["type"], "value": payload[payload["type"]]}
        path = "v2/device/" + source + "/async"
        deadline = monotonic() + 15
        response = await self._request("POST", path, json=payload)
        command_id = self._async_command_id(response, source, payload)
        started, server_now = response.get("time_start"), response.get("now")
        if (type(started) not in (int, float) or type(server_now) not in (int, float)
                or started <= 0 or server_now <= 0 or abs(server_now - started) > 2):
            return False  # never adopt a previously running command
        for attempt in range(4):
            status = response.get("status")
            if status == 2:
                return True  # device execution result, not a fabricated sensor value
            if (status != 1 or attempt == 3 or monotonic() + 2.5 >= deadline
                    or monotonic() < self._provider_not_before):
                return False
            await asyncio.sleep(2.5)
            if monotonic() >= deadline:
                return False
            response = await self._request("GET", path + "/" + command_id)
            self._async_command_id(response, source, payload, command_id)
        return False


class ZontClient(ExternalClient):
    """Documented ZONT v1 vehicle states with v3 catalog and online status."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.location_device_visible = lambda _key: False  # Configured HA entry only.
        self._gps_watermarks = {}  # Source UTC clocks only, not a route or positions.
        self._voltage_watermarks = {}  # Includes explicit unavailable tombstones.
        self._temperature_assignments = {}  # Per bound vehicle; omission in an IO delta is not removal.

    def _lost(self):
        self._gps_watermarks.clear()
        self._voltage_watermarks.clear()
        self._temperature_assignments.clear()
        super()._lost()

    def publish(self, records, *, fresh=None):
        for watermarks in (self._gps_watermarks, self._voltage_watermarks, self._temperature_assignments):
            for key in watermarks.keys() - records.keys():
                watermarks.pop(key)
        super().publish(records, fresh=fresh)

    def _publish_one(self, key, record, *, fresh=None):
        # Even a normal HTTP poll must not make a repeated source fix look new.
        state = record[1]
        measured = self.field_measured_at.get(key, {})
        stamp = measured.get("geo.lat")
        if "geo" in state and stamp is not None:
            previous = self._gps_watermarks.get(key)
            if previous is not None and stamp <= previous:
                if stamp != previous or self.device_states.get(key, {}).get("geo") != state["geo"]:
                    state.pop("geo")
                    measured.pop("geo.lat", None)
                    measured.pop("geo.lon", None)
                elif fresh is None:
                    fresh = leaves(state).keys() - {"geo.lat", "geo.lon"}
                else:
                    fresh = set(fresh) - {"geo.lat", "geo.lon"}
            else:
                self._gps_watermarks[key] = stamp
        super()._publish_one(key, record, fresh=fresh)

    def command_availability_reason(self, device_id, command):
        reason = super().command_availability_reason(device_id, command)
        if reason != "available":
            return reason
        state = self.device_states.get(device_id, {})
        if zont_start_blocked(state, command):
            return "remote_start_not_available"
        if command == "AutolaunchCombined":
            if state.get("zont_autostart_idle") is not True or state.get("zont_combined_supported") is not True:
                return "combined_unavailable"
        return reason

    async def _authenticate(self):
        self.data["_account"] = self.data["email"].strip().casefold()

    async def _request(self, method, path, **kwargs):
        self._require_manual_telemetry_scope()
        try:
            result, _ = await self.http.request(
                method, ZONT_API + path,
                headers={"X-ZONT-Client": self.data["client_email"],
                         "X-ZONT-Token": self.data["token"]},
                **kwargs,
            )
        except AccessDenied:
            # ZONT explicitly documents 403 for revoked tokens. Stop the
            # current session and require interactive reauthentication.
            raise TokenRejected("ZONT token rejected") from None
        if path == "load_data":
            if not isinstance(result.get("responses"), list):
                raise CloudError("Invalid ZONT history response")
        elif result.get("ok") is not True:
            raise CloudError("ZONT request rejected")
        return result

    def _manual_telemetry_fresh(self, records, before):
        result = super()._manual_telemetry_fresh(records, before)
        for key in records:
            if "connection_state" in getattr(self, "fresh_paths", {}).get(key, ()):
                result[key].add("connection_state")
        return result

    def _merge_zont_io(self, key, raw, values):
        old = self.device_states.get(key, {})
        io = raw.get("io")
        io = io if isinstance(io, dict) else {}
        patch = dict(values)
        mapping = {"guard-state": "guard", "engine-state": "engine_running",
                   "ignition-state": "ignition_switch", "doors": "doors", "hood": "hood",
                   "trunk": "trunk", "siren": "siren", "balance-value": "balance"}
        clear = {field for wire, field in mapping.items() if wire in io and io[wire] is None and field not in patch}
        previous, usable = self._temperature_assignments.get(key, ((), True))
        declared = zont_temperature_assignments(raw)
        config = raw.get("temperature_conf")
        if declared is None and (isinstance(config, dict) and "assignments" in config
                                 or config is not None and not isinstance(config, dict)):
            # An explicitly malformed replacement might change channel meanings.
            # Keep the existing labels/measurements, but don't apply positional IO
            # again until a complete usable declaration restores the mapping.
            self._temperature_assignments[key] = (previous, False)
            usable = False
        elif declared is not None:
            clear.update(ZONT_TEMPERATURES[role] for i,role in enumerate(previous)
                         if role in ZONT_TEMPERATURES and (i >= len(declared) or declared[i] != role))
            previous, usable = self._temperature_assignments[key] = (declared, True)
        for path, value in zont_temperature_readings(previous if usable else (), io).items():
            if value is None:
                clear.add(path)
            else:
                patch[path] = value
        gsm = io.get("gsm-state")
        if isinstance(gsm, dict):
            for wire, field in (("operator", "sim_1_vendor"), ("level", "gsm_level")):
                if wire in gsm and gsm[wire] is None and field not in patch:
                    clear.add(field)
        auto = io.get("auto-ignition")
        if "auto-ignition" in io:
            if auto is None or (isinstance(auto, dict) and auto.get("available") is False):
                clear.update({"zont_autostart_idle", "remote_start", "remote_start_phase",
                              "remote_until", "remote_start_until", "zont_heater_session",
                              "zont_combined_supported", "zont_heater_port"})
            elif isinstance(auto, dict):
                if "remote_start_phase" in patch and patch["remote_start_phase"] != "on":
                    clear.update({"remote_until", "remote_start_until"})
                if "until" in auto and "remote_until" not in patch:
                    clear.update({"remote_until", "remote_start_until"})
                config = auto.get("configuration")
                if auto.get("available") is True and isinstance(config, dict) and config.get("engine") is True:
                    clear.update({"remote_start_readiness", "remote_start_reason"})
        state = merge_state({field: value for field, value in old.items()
                             if field not in clear and field not in {"geo", "accum_voltage"}}, patch)
        if "guard" in patch or "guard" in clear:
            if key not in self._native_locks:
                state.pop("central_lock", None)
                state.pop("central_lock_source", None)
        old_leaves = leaves(old)
        fresh = {path for path, value in leaves(patch).items()
                 if path not in old_leaves or old_leaves[path] != value}
        if "guard" in fresh:
            fresh.add("central_lock")
        return state, fresh

    async def refresh(self):
        modern = await self._request("GET", "widget/v3/devices")
        legacy = await self._request("POST", "devices", json={"load_io": True})
        if not isinstance(modern.get("devices"), list) or not isinstance(legacy.get("devices"), list):
            raise CloudError("Invalid ZONT device list")
        metadata = {str(item.get("id")): item for item in modern["devices"] if isinstance(item, dict)}
        records, fresh_paths = {}, {}
        previous_measurements = self.field_measured_at
        for raw in legacy["devices"]:
            if not isinstance(raw, dict):
                continue
            raw_id = str(raw.get("id", raw.get("device_id", "")))
            if not raw_id.isdigit():
                continue
            current = metadata.get(raw_id, {})
            info = current.get("device_info") or {}
            model = info.get("model") or raw.get("devtype")
            widget = info.get("widget_type") or raw.get("widget_type")
            prior = self.records.get(self.device_key(raw_id))
            if model is None and widget is None and prior is not None:
                model = prior[0].get("model")
            if widget != "ztc" and not (isinstance(model, str) and model.upper().startswith("ZTC-")):
                continue  # never import a home/boiler security zone as a vehicle
            key = self.device_key(raw_id)
            state, fresh = self._merge_zont_io(key, raw, zont_state(raw, current.get("online")))
            if "online" in current and type(current["online"]) is not bool:
                state.pop("connection_state", None)
            elif type(current.get("online")) is bool:
                # This is an actual typed catalog report, not a retained IO
                # snapshot or an HA publication. It is not a heartbeat.
                fresh.add("connection_state")
            fresh_paths[key] = fresh
            io = raw.get("io") or {}
            commands = set()
            if io.get("guard-state") in ("enabled", "disabled"):
                commands.update(("GuardOn", "GuardOff"))
            autostart = io.get("auto-ignition")
            if isinstance(autostart, dict) and "available" not in autostart:
                # A partial auto-ignition object does not replace the exact
                # prior grant. Missing port in this full catalog, null/false,
                # or device removal must not preserve old command authority.
                if self.supports_command(key, "AutolaunchOn"):
                    commands.add("AutolaunchOn")
            if isinstance(autostart, dict) and autostart.get("available") is True:
                commands.update(("AutolaunchOn", "AutolaunchOff"))
                if state.get("zont_firmware_build", -1) >= 236:
                    commands.add("AutolaunchExtend")
                if state.get("zont_combined_supported") is True:
                    commands.add("AutolaunchCombined")
            if type(io.get("siren")) is bool:
                commands.update(("SirenOn", "SirenOff"))
            if state.get("zont_heater_port") in ("webasto", "auto-ignition"):
                commands.update(("HeaterOn", "HeaterOff"))
            key, record = self.record(raw_id, raw.get("name") or current.get("name"), model,
                                      state, commands, raw_id)
            records[key] = record
        # Only the existing scheduled account poll can fetch location. Never
        # expand a manual refresh/config-validation request into GPS/history.
        self.field_measured_at = {}
        if records:
            now = int(time())
            requests = [{"device_id": int(record[3]), "data_types": ["ztc_state"],
                         "mintime": now - self.max_observation_age, "maxtime": now}
                        for record in records.values()]
            include_gps = self._provider_polling and self._manual_telemetry_authorize is None
            gps_slots = {}
            if include_gps:
                # One HTTP batch. A failed per-car GPS subresponse cannot mask voltage.
                for key, req in zip(records, tuple(requests)):
                    if self.location_device_visible(key) and str(req["device_id"]) in metadata:
                        gps_slots[key] = len(requests)
                        requests.append(dict(req, data_types=["gps"]))
            else:
                for key, record in records.items():
                    old = self.device_states.get(key, {}).get("geo")
                    stamp = self._gps_watermarks.get(key)
                    if self.location_device_visible(key) and record[3] in metadata and old is not None and stamp and 0 <= now - stamp.timestamp() < self.max_observation_age:
                        record[1]["geo"] = dict(old)
                        self.field_measured_at[key] = {"geo.lat": stamp, "geo.lon": stamp}
            # A missing history slot or temporary refusal does not erase the previous
            # accepted measurement. Location still requires current visibility.
            for key, record in records.items():
                old = self.device_states.get(key, {})
                measurement = previous_measurements.get(key, {})
                stamp = measurement.get("accum_voltage")
                if stamp is not None and "accum_voltage" in old:
                    record[1]["accum_voltage"] = old["accum_voltage"]
                    self.field_measured_at.setdefault(key, {})["accum_voltage"] = stamp
                stamp = measurement.get("geo.lat")
                if (self.location_device_visible(key) and record[3] in metadata
                        and "geo" in old and stamp is not None
                        and 0 <= now - stamp.timestamp() < self.max_observation_age):
                    record[1]["geo"] = dict(old["geo"])
                    self.field_measured_at.setdefault(key, {}).update({"geo.lat": stamp, "geo.lon": stamp})
            try:
                history = await self._request("POST", "load_data", json={"requests": requests})
            except (InvalidCredentials, TokenRejected, AccessDenied):
                raise
            except CloudError as exc:
                if exc.retry_after:
                    self._respect_provider_cooldown(exc.retry_after)
            else:
                responses = history["responses"]
                by_id = {}
                for item in responses:
                    if not isinstance(item, dict) or "ztc_state" not in item:
                        continue
                    sample = latest_zont_voltage_sample(item, now, self.max_observation_age)
                    raw_id = str(item.get("device_id"))
                    if sample is not None and (raw_id not in by_id or sample[0] > by_id[raw_id][0]):
                        by_id[raw_id] = sample
                for key, record in records.items():
                    measurement = by_id.get(record[3])
                    if measurement is not None:
                        stamp, voltage = measurement
                        sample = datetime.fromtimestamp(stamp, timezone.utc)
                        previous = self._voltage_watermarks.get(key) or self.field_measured_at.get(key, {}).get("accum_voltage")
                        if previous is None or sample > previous:
                            self._voltage_watermarks[key] = sample
                            if voltage is None:
                                record[1].pop("accum_voltage", None)
                                self.field_measured_at.get(key, {}).pop("accum_voltage", None)
                            else:
                                record[1]["accum_voltage"] = voltage
                                self.field_measured_at.setdefault(key, {})["accum_voltage"] = sample
                                fresh_paths[key].add("accum_voltage")
                    if key not in gps_slots or not self.location_device_visible(key) or len(responses) != len(requests):
                        continue
                    # Documented positional response AND exact selected numeric ID.
                    row = responses[gps_slots[key]]
                    if not isinstance(row, dict) or type(row.get("device_id")) is not int or row["device_id"] != int(record[3]):
                        # Cross-device identity violation: fail closed for map display.
                        record[1].pop("geo", None)
                        self.field_measured_at.get(key, {}).pop("geo.lat", None)
                        self.field_measured_at.get(key, {}).pop("geo.lon", None)
                        continue
                    fix = latest_zont_gps(row, now, self.max_observation_age)
                    if fix is not None:
                        seconds, lat, lon = fix
                        stamp = datetime.fromtimestamp(seconds, timezone.utc)
                        previous = self._gps_watermarks.get(key)
                        if previous is None or stamp > previous:
                            record[1]["geo"] = {"lat": lat, "lon": lon}
                            self.field_measured_at.setdefault(key, {}).update({"geo.lat": stamp, "geo.lon": stamp})
                            fresh_paths[key].update({"geo.lat", "geo.lon"})
        self.fresh_paths = fresh_paths
        return records

    def _zont_sibling_measurements(self, key, raw):
        info, old, commands, source = self.records[key]
        if str(raw.get("id",raw.get("device_id"))) != str(source):
            return
        io = raw.get("io")
        if not isinstance(io,dict):
            return
        ordinary = {k:v for k,v in io.items() if k in ("engine-state","temperature")}
        patch = {"io":ordinary}
        if "temperature_conf" in raw:
            patch["temperature_conf"] = raw["temperature_conf"]
        snapshot, fresh = self._merge_zont_io(key, patch, zont_state(patch, None))
        for name in ("accum_voltage", "geo"):
            if name in old:
                snapshot[name] = old[name]
        if fresh or snapshot != old:
            self._publish_one(key, (info, snapshot, commands, source), fresh=fresh)

    async def _read_guard_state(self, targets, before):
        # The existing account IO read also contains independent useful fields.
        result = await self._request("POST", "devices", json={"load_io": True})
        for raw in result.get("devices") or []:
            if not isinstance(raw, dict):
                continue
            key = self.device_key(raw.get("id", raw.get("device_id")))
            if key not in targets:
                if self._can_use_sibling_measurements(key, targets):
                    self._zont_sibling_measurements(key, raw)
                continue
            if monotonic() >= targets[key]["deadline"] or key not in self.records:
                continue
            info, old, commands, source = self.records[key]
            if str(raw.get("id", raw.get("device_id"))) != str(source):
                continue
            values = zont_state(raw, None)
            field = targets[key].get("field", "guard")
            if field is not None and self.field_observed_monotonic.get(key, {}).get(field) != before[key]:
                values.pop(field, None)
                wire = {"guard":"guard-state", "remote_start":"auto-ignition",
                        "engine_running":"engine-state"}.get(field)
                if wire is not None:
                    raw = {**raw, "io": {k:v for k,v in (raw.get("io") or {}).items() if k != wire}}
                if field == "remote_start":
                    for related in ("remote_start_phase", "remote_until", "remote_start_until",
                                    "remote_start_readiness", "remote_start_reason", "zont_autostart_idle"):
                        values.pop(related, None)
            state, fresh = self._merge_zont_io(key, raw, values)
            for path in ("accum_voltage", "geo"):
                if path in old:
                    state[path] = old[path]
            state = with_lock_fallback(state, key in self._native_locks)
            self._publish_one(key, (info, state, commands, source), fresh=fresh)
    async def _send(self, source, command):
        if command in ("AutolaunchExtend", "HeaterOn", "HeaterOff", "AutolaunchCombined", "SirenOn", "SirenOff"):
            state = self.device_states.get(self.device_key(source), {})
            payload = zont_command(source, command, state=state, now=time())
        else:
            payload = zont_command(source, command)
        await self._request("POST", "set_io_port", json=payload)
        # The manufacturer's v1 documentation explicitly says ok=true even if
        # delivery failed. Report outcome unknown, never claim acceptance.
        return False


def pandora_timed_data(data, *, allow_timer=True):
    """Do not let undated HTTP/WS deltas amend a previously dated countdown."""
    if not isinstance(data, dict):
        return data
    stamp = data.get("state_utc")
    if allow_timer and type(stamp) in (int, float) and 0 < stamp <= min(time() + 30, 4102444800):
        return data
    clean = {key: value for key, value in data.items() if key != "engine_remains"}
    for extra in ("can", "heater"):
        if isinstance(clean.get(extra), dict) and "engine_remains" in clean[extra]:
            clean[extra] = {key: value for key, value in clean[extra].items() if key != "engine_remains"}
    return clean


def pandora_v5_frame(frame):
    """Adapt observed v5 wire fields to the community library state model."""
    if not isinstance(frame, dict):
        return None
    data = frame.get("data")
    if not isinstance(data, dict):
        return frame
    kind = frame.get("type")
    if kind == "point":
        return {**frame, "data": pandora_timed_data(data, allow_timer=False)}
    if kind not in ("state", "initial-state"):
        return frame
    data = dict(pandora_timed_data(data))
    if "state_utc" not in data and type(data.get("state")) is int and 0 < data["state"] < 4102444800:
        data["state_utc"] = data["state"]
    if type(data.get("online_mode")) is int:
        data["online_mode"] = int(data["online_mode"] > 0)
    return {**frame, "data": data}


class PandoraStateMergeAccountMixin:
    """Preserve the pinned SDK's per-field clocks across attrs.evolve.

    SDK 0.0.16 initializes every last_updated entry from the newest packet
    in __attrs_post_init__, even for attributes absent from that packet.
    The transport can deliver independent REST and WS observations.
    """
    @staticmethod
    def _partial_sdk_update(device, args, *, rest=False):
        from pandora_cas.data import CurrentState
        from attr import fields

        old = device.state
        clocks = dict(old.last_updated) if old is not None else {}
        next_clocks = dict(clocks)
        accepted = dict(args)
        now = time()
        # The SDK normally derives UTC with its device offset. Validate the
        # exact candidate UTC clock before it can enter the state object.
        stamps = {}
        for prefix in ("state", "online"):
            local = prefix + "_timestamp"
            utc = local + "_utc"
            candidate = args.get(utc)
            if candidate is None and type(args.get(local)) in (int, float):
                candidate = args[local] - device.utc_offset
            valid = (type(candidate) in (int, float)
                     and 0 < candidate < 4102444800 and candidate <= now + 30)
            stamps[utc] = candidate if valid else None
            if (utc in args or local in args) and not valid:
                accepted.pop(local, None)
                accepted.pop(utc, None)

        # The pinned SDK's metadata declares the clock for every state
        # attribute. Keep independent clocks rather than a global watermark.
        for attr_field in fields(CurrentState):
            field = attr_field.alias
            if field not in args:
                continue
            # SDK leaves is_online unclocked, but the provider supplies
            # online_utc independently of the physical state timestamp.
            clock_key = ("online_timestamp_utc" if field == "is_online"
                         else attr_field.metadata.get("timestamp_source_attribute"))
            if clock_key is None:
                continue
            raw_clock = args.get(clock_key)
            candidate = stamps.get(clock_key, raw_clock)
            if (type(candidate) not in (int, float)
                    or not 0 < candidate < 4102444800 or candidate > now + 30):
                candidate = None
            bad = raw_clock is not None and candidate is None
            previous = clocks.get(field, -1)
            if (bad or (candidate is None and previous > 0)
                    or (candidate is not None and (candidate < previous or (rest and candidate == previous)
                        or (field == "is_online" and candidate == previous and args[field] in (True, 1)
                            and getattr(old, "is_online", None) is not True)))):
                accepted.pop(field, None)
                continue
            if candidate is not None:
                next_clocks[field] = candidate
            elif field not in next_clocks:
                next_clocks[field] = -1
        # SDK timestamps without validity cannot be proof of new data.
        # An impossible supplied future timestamp must not be transformed
        # into a harmless unstamped observation of any dependent field.
        for prefix in ("state", "online"):
            local, utc = prefix + "_timestamp", prefix + "_timestamp_utc"
            if (args.get(local) is not None or args.get(utc) is not None) and stamps[utc] is None:
                for attr_field in fields(CurrentState):
                    if (attr_field.metadata.get("timestamp_source_attribute") == utc
                            or (attr_field.alias == "is_online" and prefix == "online")):
                        accepted.pop(attr_field.alias, None)
                        if attr_field.alias not in clocks:
                            next_clocks.pop(attr_field.alias, None)
        # Validate before attrs converters can turn malformed values into
        # None. An explicit provider null withdraws only its own field.
        bounds = {"latitude": (-90, 90), "longitude": (-180, 180),
                  "fuel": (0, 100), "voltage": (0, float("inf"))}
        for field, (minimum, maximum) in bounds.items():
            value = accepted.get(field)
            if value is not None:
                try:
                    parsed = float(value)
                    valid = not isinstance(value, bool) and isfinite(parsed) and minimum <= parsed <= maximum
                except (ValueError, TypeError, OverflowError):
                    valid = False
                if not valid:
                    accepted.pop(field)
                    next_clocks.pop(field, None)
        if "is_online" in accepted and accepted["is_online"] is not None and (
                type(accepted["is_online"]) not in (int, bool) or accepted["is_online"] not in (0, 1)):
            accepted.pop("is_online")
            next_clocks.pop("is_online", None)
        if not accepted and old is not None:
            return old, {}
        snapshot, changes = device.update_current_state(**accepted)
        # attrs.evolve creates a new Frozen CurrentState and its post-init
        # overwrites the provided last_updated mapping. Restore the accepted
        # per-field evidence, never the global frame timestamp. Preserve
        # absent fields as unknown even when a different attribute is dated.
        corrected = {path: clocks.get(path, -1) for path in (snapshot.last_updated.keys() | clocks.keys())}
        corrected.update({path: stamp for path, stamp in next_clocks.items()
                          if path in changes})
        object.__setattr__(snapshot, "_last_updated", corrected)
        # Keep the aggregate SDK clock monotonic without substituting it for
        # independent field clocks. Older packets can still update their own fields.
        if old is not None:
            for stamp in ("state_timestamp", "state_timestamp_utc",
                          "online_timestamp", "online_timestamp_utc"):
                previous = getattr(old, stamp)
                current = getattr(snapshot, stamp)
                if previous is not None and (current is None or current < previous):
                    object.__setattr__(snapshot, stamp, previous)
        return snapshot, changes

    @staticmethod
    def _matching_device(device, data):
        if not isinstance(data, dict):
            return True
        return all(str(data[key]) == str(device.device_id)
                   for key in ("dev_id", "id") if key in data)

    def _process_http_state(self, device, data_stats=None, data_time=None):
        from pandora_cas.data import CurrentState
        if not self._matching_device(device, data_stats) or not self._matching_device(device, data_time):
            return device.state, {}
        args = {}
        if data_stats:
            args.update(CurrentState.get_http_state_args(
                pandora_timed_data(data_stats), identifier=device.device_id))
            if "online" in data_stats:
                # The REST statistics flag is not an SDK local timestamp.
                args.pop("online_timestamp", None)
                value = data_stats["online"]
                if value is None or (type(value) in (int, bool) and value in (0, 1)):
                    args["is_online"] = None if value is None else bool(value)
        if data_time:
            for raw, field in (("onlined", "online_timestamp"), ("online", "online_timestamp_utc"),
                               ("command", "command_timestamp_utc"), ("setting", "settings_timestamp_utc")):
                if raw in data_time:
                    args[field] = data_time[raw]
        return self._partial_sdk_update(device, args, rest=True)

    def _process_ws_state(self, device, data):
        from pandora_cas.data import CurrentState
        if not self._matching_device(device, data):
            return device.state, {}
        return self._partial_sdk_update(device, CurrentState.get_ws_state_args(data, identifier=device.device_id))

    def _process_ws_initial_state(self, device, data):
        return self._process_ws_state(device, data)

    def _process_ws_point(self, device, data):
        # Let the pinned SDK parse the point without letting its global
        # clock discard or overwrite independent measurements first.
        from types import SimpleNamespace
        from pandora_cas.data import CurrentState
        point, _, _ = super()._process_ws_point(SimpleNamespace(device_id=device.device_id, state=None), data)
        stamp = data.get("dtime")
        if not self._matching_device(device, data):
            return point, device.state, {}
        if type(stamp) not in (int, float) or not 0 < stamp - device.utc_offset <= time() + 30:
            return point, device.state, {}
        args = CurrentState.get_ws_point_args(data, identifier=device.device_id, state_timestamp=stamp)
        state, changes = self._partial_sdk_update(device, args)
        return point, state, changes


class PandoraClient(ExternalClient):
    """Existing Pandora Connect community API library, cloud WebSocket updates."""

    max_observation_age = 180
    guard_refresh_delay = 1
    _TIMER_FIELD = "remote_start_remaining_minutes"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._listener_task = None
        self._session_min_timer_at = {}
        self._geo_source_clocks = {}

    def publish(self, records, *, fresh=None):
        for key in self._geo_source_clocks.keys() - records.keys():
            self._geo_source_clocks.pop(key)
        super().publish(records, fresh=fresh)

    def _lost(self):
        if not self._running and self._listener_task is not None:
            self._listener_task.cancel()
        self._session_min_timer_at.clear()
        self._geo_source_clocks.clear()
        account = getattr(self, "account", None)
        if account is not None:
            for device in getattr(account, "devices", {}).values():
                # Exact pinned SDK internal storage; setting state=None via
                # its public setter is unsupported and could release a command future.
                if hasattr(device, "_current_state"):
                    device._current_state = None
        super()._lost()

    def _schedule_guard_refresh(self, source_id, command, *, sent_at=None):
        super()._schedule_guard_refresh(source_id, command, sent_at=sent_at)
        pending = self._guard_refresh_pending[self.device_key(source_id)]
        pending["sent_wall"] = time() - max(0, monotonic() - pending["sent"])
        if command == "TrunkOpen":
            pending["field"], pending["expected"] = "trunk", "Open"

    def _guard_confirmed(self, key, pending):
        if not super()._guard_confirmed(key, pending):
            return False
        field = pending.get("field")
        if field is None:
            return True  # A bounded read, not physical confirmation of a momentary action.
        measured = self.field_measured_at.get(key, {}).get(field)
        return measured is not None and measured.timestamp() >= pending["sent_wall"]

    @staticmethod
    def _state_sample_time(device):
        state = getattr(device, "state", None)
        value = getattr(state, "state_timestamp_utc", None)
        if type(value) not in (int, float) or not 0 < value < 4102444800:
            return None
        return float(value)

    _OBSERVATION_FIELDS = {"connection_state": "is_online", "guard": "bit_state", "central_lock": "bit_state",
                           "remote_start": "bit_state", "engine_running": "bit_state",
                           "remote_start_remaining_minutes": "engine_remains",
                           "rpm": "engine_rpm", "speed": "speed", "accum_voltage": "voltage",
                           "inside_temp": "interior_temperature", "outside_temp": "exterior_temperature",
                           "engine_temp": "engine_temperature", "route": "mileage", "fuel_percent": "fuel",
                           "geo.lat": "latitude", "geo.lon": "longitude",
                           "driver_door": "bit_state", "front_pass_door": "bit_state",
                           "rear_left_door": "bit_state", "rear_right_door": "bit_state",
                           "hood": "bit_state", "trunk": "bit_state", "alarm": "bit_state",
                           "ignition_switch": "bit_state"}

    def _publish_one(self, key, record, *, fresh=None):
        state = getattr(record[3], "state", None)
        normalized = leaves(record[1])
        last = getattr(state, "last_updated", {}) or {}
        previous_measurements = self.field_measured_at.get(key, {})
        previous_values = leaves(self.device_states.get(key, {}))
        measured = {}
        now = time()
        old_state = self.device_states.get(key, {})
        frozen = set()
        geo_paths = {"geo.lat", "geo.lon"}
        # Retain/reject each axis independently, including a dated explicit
        # unavailable observation. Rejecting a longitude must not discard a
        # genuinely newer latitude. The tracker checks coherent source time.
        axis_clocks = self._geo_source_clocks.setdefault(key, {})
        info, fields, commands, source = record
        fields = dict(fields)
        incoming_geo = fields.get("geo")
        geo = dict(incoming_geo) if isinstance(incoming_geo, dict) else {}
        for path, bound in (("geo.lat", 90), ("geo.lon", 180)):
            axis = path.split(".", 1)[1]
            attr = self._OBSERVATION_FIELDS[path]
            reported = fresh is None or path in fresh
            raw_stamp = last.get(attr)
            stamp = (datetime.fromtimestamp(raw_stamp, timezone.utc)
                     if type(raw_stamp) in (int, float) and 0 < raw_stamp < 4102444800
                     and raw_stamp <= now + 30 else None)
            old_stamp = axis_clocks.get(path) or previous_measurements.get(path)
            previous_present = path in previous_values
            raw_axis = geo.get(axis)
            explicit_null = raw_axis is None and getattr(state, attr, None) is None
            valid_axis = type(raw_axis) in (int, float) and -bound <= raw_axis <= bound
            reject = (not reported or not (valid_axis or explicit_null)
                      or (type(raw_stamp) in (int, float) and raw_stamp > now + 30)
                      or (old_stamp is not None and (stamp is None or stamp < old_stamp
                          or (stamp == old_stamp and not previous_present and valid_axis))))
            if reject:
                if previous_present:
                    geo[axis] = previous_values[path]
                    if path in previous_measurements:
                        measured[path] = previous_measurements[path]
                else:
                    geo.pop(axis, None)
                frozen.add(path)
                continue
            if stamp is not None:
                axis_clocks[path] = stamp
            if explicit_null:
                geo.pop(axis, None)
        if geo:
            fields["geo"] = geo
        else:
            fields.pop("geo", None)
        record = (info, fields, commands, source)
        normalized = leaves(fields)
        for path, attr in self._OBSERVATION_FIELDS.items():
            if path in frozen:
                continue
            if path not in normalized:
                continue
            if fresh is not None and path not in fresh:
                # SDK records are merged snapshots. A push for a different
                # field must not replace the clock of a cached measurement.
                if path in previous_values:
                    if previous_values[path] != normalized[path]:
                        info, fields, commands, source = record
                        top = path.split(".", 1)[0]
                        fields = {**fields, top: old_state[top]}
                        record = (info, fields, commands, source)
                        normalized = leaves(fields)
                    if path in previous_measurements:
                        measured[path] = previous_measurements[path]
                continue
            value = last.get(attr)
            stamp = (datetime.fromtimestamp(value, timezone.utc)
                     if type(value) in (int, float) and 0 < value < 4102444800 and value <= now + 30
                     else None)
            old = previous_measurements.get(path)
            clearly_future = type(value) in (int, float) and value > now + 30
            if (old is not None and (stamp is None or stamp < old)) or clearly_future:
                info, fields, commands, source = record
                previous_state = self.device_states.get(key, {})
                # Independent axes were reconciled above, before publication.
                top = path.split(".", 1)[0]
                if top in previous_state:
                    fields = {**fields, top: previous_state[top]}
                else:
                    fields = {name: item for name, item in fields.items() if name != top}
                record = (info, fields, commands, source)
                normalized = leaves(fields)
                if old is not None:
                    measured[path] = old
                continue
            if old is not None and (stamp is None or stamp <= old) and previous_values.get(path) == normalized[path]:
                measured[path] = old
            elif stamp is not None:
                measured[path] = stamp
        # Also apply this to ordinary polling/reconnect snapshots where no
        # explicit fresh mask was supplied. A same-value replay must not
        # renew receipt just because the SDK returned an accumulated state.
        candidates = set(normalized) if fresh is None else set(fresh)
        fresh = {path for path in candidates if path in measured and path not in frozen and
                 (path not in previous_measurements or measured[path] > previous_measurements[path])}
        previous = self.device_states.get(key, {})
        timer = self._TIMER_FIELD
        remote = record[1].get("remote_start")
        if remote is False:
            self._session_min_timer_at.pop(key, None)
        elif remote is True and previous.get("remote_start") is False:
            self._session_min_timer_at[key] = measured.get("remote_start") or datetime.now(timezone.utc)
        floor = self._session_min_timer_at.get(key)
        stamp = measured.get(timer)
        last_stamp = self.field_measured_at.get(key, {}).get(timer)
        if timer in record[1]:
            if stamp is None or (floor is not None and stamp < floor):
                info, fields, commands, source = record
                record = (info, {name: value for name, value in fields.items() if name != timer},
                          commands, source)
                measured.pop(timer, None)
            elif (last_stamp is not None and stamp <= last_stamp
                    and previous.get(timer) == record[1][timer]):
                fresh = (set(leaves(record[1])) if fresh is None else fresh) - {timer}
        self.field_measured_at[key] = measured
        super()._publish_one(key, record, fresh=fresh)

    def command_availability_reason(self, device_id, command):
        reason = super().command_availability_reason(device_id, command)
        if command != "AutolaunchOn" and reason == "available":
            record = self.records.get(device_id)
            stamp = self._state_sample_time(record[3]) if record is not None else None
            if stamp is None or not -30 <= time() - stamp <= self.max_observation_age:
                return "stale"
        return reason

    async def _alive(self):
        # Account-level session activation, not proof of vehicle wake.
        now = monotonic()
        if now < getattr(self, "_alive_next", 0):
            return
        self._alive_next = now + 60
        await self.account.async_check_access_token()

    async def _alive_loop(self):
        while self._running:
            await self._alive_event.wait()
            self._alive_event.clear()
            if monotonic() < getattr(self, "_alive_next", 0):
                continue
            try:
                async with self._io_lock:
                    await self._alive()
            except (InvalidCredentials, TokenRejected, AccessDenied):
                self._running = False
                self._lost()
                return
            except Exception:
                # The socket owns reconnection. Do not retry Alive in a tight loop.
                _LOGGER.debug("Pandora Alive unavailable")

    async def _wake_offline(self):
        # Only known alarm devices with an explicit offline state. Never wake on
        # periodic polling, setup validation or an unknown telemetry value.
        from pandora_cas.errors import AuthenticationError
        if not hasattr(self, "_wake_until"):
            self._wake_until = {}
        for record in list(self.records.values()):
            if not self._running or monotonic() < self._provider_not_before:
                return
            if record[1].get("connection_state") != "Disconnected":
                continue
            device = record[3]
            device_id = device.device_id
            now = monotonic()
            if now < self._wake_until.get(device_id, 0):
                continue
            self._wake_until[device_id] = now + 300
            try:
                async with asyncio.timeout(10):
                    await self.account.async_wake_up_device(device_id)
            except (AuthenticationError, InvalidCredentials, TokenRejected, AccessDenied):
                raise
            except aiohttp.ClientResponseError as exc:
                if exc.status in (401, 403, 429):
                    raise
            except Exception:
                # A wake request is best effort; never replay it or claim online.
                pass

    async def _authenticate(self):
        from pandora_cas.account import PandoraOnlineAccount
        from pandora_cas.errors import AuthenticationError

        owner = self
        class PandoraV5Account(PandoraStateMergeAccountMixin, PandoraOnlineAccount):
            def _process_http_state(self, device, data_stats=None, data_time=None):
                # Prevent a completed revoked manual response from entering
                # the SDK's shared live-state cache before final publication.
                owner._require_manual_telemetry_scope()
                return super()._process_http_state(device, data_stats, data_time)

            async def _iterate_websockets(self, effective_read_timeout=None):
                # Reuse the library's message dispatch and device state merge, not its v4 URL.
                from urllib.parse import urlencode
                url = self.BASE_URL + "/api/v5/updates/ws?" + urlencode({"access_token": self.access_token})
                socket = await owner.http.connect(url.replace("https://", "wss://", 1), self.BASE_URL)
                try:
                    while owner._running:
                        async with asyncio.timeout(effective_read_timeout or 180):
                            text = await socket.recv()
                        if not isinstance(text, str):
                            continue
                        try:
                            import json
                            frame = pandora_v5_frame(json.loads(text))
                        except (ValueError, RecursionError):
                            continue
                        if frame is not None:
                            if frame.get("type") in ("state", "initial-state"):
                                owner._alive_event.set()
                            yield frame
                finally:
                    await socket.close()

        # The upstream library logs raw requests, tokens and positions. Pass
        # a private disabled logger rather than modifying global log levels.
        logger = logging.Logger("rak_car.private_pandora")
        logger.disabled = True
        logger.propagate = False
        self.account = PandoraV5Account(
            session=self.session, username=self.data["email"],
            password=self.data["password"], access_token=self.data.get("access_token"),
            logger=logger,
        )
        try:
            await self.account.async_authenticate()
            await self.account.async_refresh_devices()
        except AuthenticationError:
            raise InvalidCredentials("Pandora authentication rejected") from None
        if self.account.user_id is None:
            raise CloudError("Pandora account identity missing")
        old_account = self.data.get("_account")
        if old_account is not None and str(old_account) != str(self.account.user_id):
            raise InvalidCredentials("Pandora account changed")
        self.data["_account"] = str(self.account.user_id)
        self.data["access_token"] = self.account.access_token

    def _record(self, device):
        from pandora_cas.enums import BitStatus, Features, PandoraDeviceTypes

        if device.type != PandoraDeviceTypes.ALARM:
            return None
        state = pandora_state(device, BitStatus)
        commands = set()
        features = device.features
        has_autostart = features is not None and Features.AUTOSTART in features and Features.NO_AUTORUN not in features
        if has_autostart:
            commands.add("AutolaunchOn")
        if device.state is not None and device.state.bit_state is not None:
            commands.update(("GuardOn", "GuardOff"))
            if has_autostart:
                commands.update(("AutolaunchOff", "AutolaunchExtend"))
            commands.add("SearchOn")  # momentary horn on alarm devices, as in upstream
            if features is not None and Features.TRUNK in features:
                commands.add("TrunkOpen")
            if features is not None and Features.HEATER in features and Features.NO_HEAT not in features and Features.NAV12 not in features:
                commands.update(("HeaterOn", "HeaterOff"))
        return self.record(device.device_id, device.name, device.model, state, commands, device)

    async def _read_updates(self):
        from pandora_cas.errors import AuthenticationError, PandoraOnlineException

        try:
            return await self.account.async_request_updates(timestamp=-1)
        except AuthenticationError:
            raise InvalidCredentials("Pandora authentication rejected") from None
        except (aiohttp.ClientResponseError, PandoraOnlineException) as exc:
            # SDK 0.0.16 wraps HTTP exceptions when the response specifies a
            # textual status. Trust the actual HTTP status/header, not text.
            http = exc if isinstance(exc, aiohttp.ClientResponseError) else exc.__cause__
            if isinstance(http, aiohttp.ClientResponseError) and (
                    http.status == 429 or (http.status == 503 and (http.headers or {}).get("Retry-After"))):
                delay = max(self.interval, retry_delay((http.headers or {}).get("Retry-After")))
                self._respect_read_cooldown(delay)
                raise CloudError("Cloud temporarily unavailable", delay, status=http.status) from None
            raise

    async def refresh(self):
        self._require_manual_telemetry_scope()
        changed, _ = await self._read_updates()
        self._http_refresh_fields = {self.device_key(device_id): {
            path for path, attr in self._OBSERVATION_FIELDS.items() if attr in attrs
        } for device_id, attrs in changed.items()}
        records = {}
        for device in self.account.devices.values():
            item = self._record(device)
            if item is not None:
                key, record = item
                records[key] = record
        return records

    def _manual_telemetry_fresh(self, records, before):
        # Pandora's SDK reports the matching field list; its merged device
        # snapshot is not in itself proof of a new source sample.
        return getattr(self, "_http_refresh_fields", {})

    def _state_changed(self, device, state, changes):
        if not self._running:
            return
        item = self._record(device)
        if item is None:
            return
        key, record = item
        # The SDK publishes an accumulated snapshot plus the exact fields
        # reported by this push. Include every supported telemetry field.
        self._ready = True
        fresh = {path for path, attr in self._OBSERVATION_FIELDS.items() if attr in (changes or {})}
        self._publish_one(key, record, fresh=fresh)
        if "guard" in fresh or "rpm" in fresh:
            self._guard_refresh_event.set()
        catalog = [entry[0] for entry in self.records.values()]
        if catalog != self.devices:
            self.devices = catalog
            self.catalog_callback(catalog)

    def _point_changed(self, device, point, state, changes):
        self._state_changed(device, state, changes)

    async def _read_guard_state(self, targets, before):
        changed, _ = await self._read_updates()
        if not self._running or not self._ready:
            return
        for device_id, changes in changed.items():
            key = self.device_key(device_id)
            pending = targets.get(key)
            if key not in self.records or (pending is not None and (
                    self._guard_refresh_pending.get(key) is not pending
                    or monotonic() >= pending["deadline"])):
                continue
            device = self.account.devices.get(device_id)
            if device is not None and str(device.device_id) == str(device_id):
                # The SDK merge protects individual fields. Do not ignore a
                # valid temperature/voltage update just because this read was
                # triggered by a command about another field.
                self._state_changed(device, device.state, changes)

    async def run(self):
        from pandora_cas.errors import AuthenticationError

        self._running = True
        self._alive_event = asyncio.Event()
        alive_task = asyncio.create_task(self._alive_loop())
        refresh_task = asyncio.create_task(self._guard_refresh_loop())
        try:
            self.publish(self.initial_records)
            self.initial_records = {}
            self.devices_ready.set()
            # A push stream can recover faster than a five-minute polling
            # period. Keep retry backoff separate from the polling providers.
            reconnect_initial_delay = 15
            delay = reconnect_initial_delay
            while self._running:
                started = monotonic()
                try:
                    async with self._io_lock:
                        await self._alive()
                    self._listener_task = asyncio.create_task(self.account.async_listen_for_updates(
                        state_callback=self._state_changed, point_callback=self._point_changed,
                        reconnect_on_device_online=True, auto_reauth=False, auto_restart=False,
                        effective_read_timeout=180.0,
                    ))
                    try:
                        await self._listener_task
                    finally:
                        self._listener_task = None
                    if not self._running:
                        break
                    raise CloudError("Pandora stream closed")
                except asyncio.CancelledError:
                    if not self._running and not asyncio.current_task().cancelling():
                        break  # revocation stopped a blocked websocket receive
                    raise
                except (AuthenticationError, InvalidCredentials, TokenRejected):
                    self.auth_failed_callback()
                    break
                except AccessDenied:
                    break
                except Exception as exc:
                    if isinstance(exc, aiohttp.ClientResponseError) and exc.status in (401, 403):
                        if exc.status == 401:
                            self.auth_failed_callback()
                        break
                    self._lost()
                    self.reconnect_count += 1
                    if monotonic() - started >= 180:
                        delay = reconnect_initial_delay
                    retry = getattr(exc, "retry_after", 0) or 0
                    if isinstance(exc, aiohttp.ClientResponseError):
                        retry = max(retry, retry_delay((exc.headers or {}).get("Retry-After")),
                                    60 if exc.status == 429 else 0)
                    await asyncio.sleep(max(delay, retry) + uniform(0, 10))
                    if not self._running:
                        break
                    delay = min(3600, delay * 2)
                    try:
                        async with self._io_lock:
                            self._provider_polling = True
                            try:
                                if monotonic() >= self._read_retry_until:
                                    async with asyncio.timeout(60):
                                        self.publish(await self.refresh())
                            finally:
                                self._provider_polling = False
                                self._telemetry_not_before = monotonic() + self.interval
                    except (AuthenticationError, InvalidCredentials, TokenRejected):
                        self.auth_failed_callback()
                        break
                    except AccessDenied:
                        break
                    except aiohttp.ClientResponseError as refresh_error:
                        if refresh_error.status == 401:
                            self.auth_failed_callback()
                            break
                        if refresh_error.status == 403:
                            break
                        if refresh_error.status in (429, 503):
                            retry = retry_delay((refresh_error.headers or {}).get("Retry-After"))
                            delay_floor = 60 if refresh_error.status == 429 else 0
                            await asyncio.sleep(max(delay_floor, retry) + uniform(0, 10))
                    except CloudError as refresh_error:
                        if refresh_error.retry_after:
                            await asyncio.sleep(refresh_error.retry_after + uniform(0, 10))
                    except Exception:
                        continue
        finally:
            self._running = False
            refresh_task.cancel()
            alive_task.cancel()
            await asyncio.gather(refresh_task, alive_task, return_exceptions=True)
            await self._cancel_manual_telemetry()
            self._guard_refresh_pending.clear()
            self._lost()

    async def _send(self, source, command):
        from pandora_cas.enums import CommandID

        mapping = {"GuardOn": CommandID.LOCK, "GuardOff": CommandID.UNLOCK,
                   "AutolaunchOn": CommandID.START_ENGINE, "AutolaunchOff": CommandID.STOP_ENGINE,
                   "AutolaunchExtend": CommandID.START_ENGINE, "TrunkOpen": CommandID.TRIGGER_TRUNK,
                   "SearchOn": CommandID.TRIGGER_HORN, "HeaterOn": CommandID.TURN_ON_BLOCK_HEATER,
                   "HeaterOff": CommandID.TURN_OFF_BLOCK_HEATER}
        if command != "AutolaunchOn" and not source.is_online:
            return False
        # Same endpoint and payload as the upstream library. Use bounded
        # transport because upstream conflates HTTP 400..403 and can obscure 429.
        result, _ = await self.http.request(
            "POST", self.account.BASE_URL + "/api/devices/command",
            data={"access_token": self.account.access_token, "id": source.device_id, "command": int(mapping[command])},
        )
        actions = result.get("action_result")
        if result.get("error_text"):
            return False
        if isinstance(actions, dict):
            return actions.get(str(source.device_id)) == "sent"
        return result.get("status") == "success"


def make_external_client(hass, data, *args, **kwargs):
    cls = {"starline": StarlineClient, "zont": ZontClient, "pandora": PandoraClient}[data["provider"]]
    return cls(hass, data, *args, **kwargs)
