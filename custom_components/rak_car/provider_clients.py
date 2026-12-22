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
import re
from random import uniform
from time import monotonic, time

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .http_transport import AccessDenied, CloudError, CloudHTTP, InvalidCredentials, TokenRejected, retry_delay
from .provider_auth import STAR_API, ZONT_API, StarlineAuth, star_code
from .provider_model import (
    COMMANDS, PROVIDERS, extension_allowed, latest_zont_gps, latest_zont_voltage, pandora_state,
    starline_activity, starline_activity_fresh, starline_boolean, starline_command_payloads,
    starline_new_timer_sample, starline_obd_v3, starline_state, starline_status,
    starline_timer_sample, with_lock_fallback, zont_command, zont_heater_allowed, zont_start_blocked, zont_state,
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
        if "central_lock" in state:
            self._native_locks.add(key)
        state = with_lock_fallback(state, key in self._native_locks)
        return key, ({"device_id": key, "name": str(name or "Vehicle"),
                      "model": str(model or "Unknown"), "manufacturer": self.manufacturer},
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
        return self._running and self._ready and device_id in self.records

    async def async_request_vehicle_refresh(self, device_id, authorize):
        if not self.vehicle_refresh_supported(device_id) or not callable(authorize) or authorize() is not True:
            return "unavailable"
        if self._provider_polling or self._manual_telemetry_task is not None:
            return "reused"
        if self._io_lock.locked() or monotonic() < max(self._provider_not_before, self._telemetry_not_before):
            return "deferred"
        self._manual_telemetry_task = asyncio.create_task(self._run_manual_telemetry(device_id, authorize))
        return "accepted"

    async def _run_manual_telemetry(self, device_id, authorize):
        try:
            async with self._io_lock:
                if (not self.vehicle_refresh_supported(device_id)
                        or monotonic() < max(self._provider_not_before, self._telemetry_not_before)
                        or authorize() is not True):
                    return
                before = {key: dict(fields) for key, fields in self.field_measured_at.items()}
                self._manual_telemetry_authorize = lambda: (
                    self.vehicle_refresh_supported(device_id) and authorize() is True
                )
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
                    if not published and self.provider in {"starline", "zont"}:
                        # These pollers hold this lock for all telemetry. Do
                        # not disturb independently received Pandora push data.
                        self.field_measured_at = before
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
        except CloudError as exc:
            if exc.retry_after:
                self._respect_provider_cooldown(exc.retry_after)
        except Exception as exc:
            _LOGGER.debug("Manual cloud read unavailable (%s)", type(exc).__name__)
        finally:
            self._manual_telemetry_task = None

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
        if self.device_states.get(device_id, {}).get("connection_state") != "Connected":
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
                        or record[1].get("connection_state") != "Connected"
                        or monotonic() - self.last_seen.get(device_id, 0) > self.max_observation_age):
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

    def _respect_provider_cooldown(self, seconds):
        self._provider_not_before = max(self._provider_not_before, monotonic() + seconds)
        self._guard_refresh_not_before = max(self._guard_refresh_not_before, self._provider_not_before)
        self._guard_refresh_pending.clear()

    def _lost(self):
        self._guard_refresh_pending.clear()
        self._guard_refresh_event.set()
        self._ready = False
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
            "field": field, "expected": expected, "sent": now, "deadline": max(now, monotonic()) + self.guard_refresh_window,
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
                    self._guard_refresh_not_before = monotonic() + max(
                        self.interval, retry_delay((exc.headers or {}).get("Retry-After")))
            except CloudError as exc:
                if exc.retry_after:
                    self._guard_refresh_pending.clear()
                    self._guard_refresh_not_before = monotonic() + exc.retry_after
                continue
            except (TimeoutError, aiohttp.ClientError, OSError):
                continue
            except Exception:
                # Unexpected protocol shape: do not keep querying.
                self._guard_refresh_pending.clear()
                _LOGGER.warning("Provider guard state reconciliation unavailable")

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
                except (InvalidCredentials, TokenRejected):
                    self.auth_failed_callback()
                    break
                except AccessDenied:
                    _LOGGER.warning("Provider refused access; automatic requests stopped")
                    break
                except Exception as exc:
                    self._lost()
                    self.reconnect_count += 1
                    delay = max(self.interval, getattr(exc, "retry_after", 0) or 0,
                                min(3600, delay * 2)) + uniform(0, 10)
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
        self._obd_index = 0
        self._next_obd = 0.0
        self._star_controls = {}
        # The controls library is model/device-specific and stable for hours.
        # Cache it instead of spending one API request on every telemetry poll.
        self._star_control_catalog = {}
        self._star_control_catalog_until = {}
        self._star_activity = {}
        self._star_guard_activity = {}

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
                if starline_new_timer_sample(self._star_timer_history.get(raw_id), timer):
                    self._star_timer_history[raw_id] = self._star_timers[raw_id] = timer
                    fresh_timer = raw_id
                elif timer is None:
                    self._star_timers.pop(raw_id, None)
                projected = starline_obd_v3(detail, raw_id, now)
                if projected is not None:
                    self._obd_v3[raw_id] = projected
                    self._obd.pop(raw_id, None)
                    fresh_obd = raw_id
                else:
                    self._obd_v3.pop(raw_id, None)
                    obd = await self._request("GET", "v1/device/" + raw_id + "/obd_params")
                    if isinstance(obd.get("obd_params"), dict):
                        self._obd[raw_id] = obd["obd_params"]
                        fresh_obd = raw_id
                    else:
                        self._obd.pop(raw_id, None)
            except (InvalidCredentials, TokenRejected, AccessDenied):
                raise
            except CloudError as exc:
                if exc.retry_after:
                    self._respect_provider_cooldown(exc.retry_after)
                    optional_deferred = True
                # Missing OBD never invalidates the completed user_info read.
                self._obd.pop(raw_id, None)
                self._obd_v3.pop(raw_id, None)
                self._star_timers.pop(raw_id, None)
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
            if raw.get("status") not in (0, 1, "0", "1"):
                continue
            device = StarlineDevice()
            device.update({**raw, "balance": raw.get("balance") or {},
                           "functions": raw.get("functions") or [],
                           "car_state": raw.get("car_state") or {}})
            if raw_id in self._obd:
                device.update_obd(self._obd[raw_id])
            state = starline_state(device)
            source_activity = {"ts_activity": raw.get("ts_activity")}
            old_activity = self._star_activity.get(raw_id, {})
            old_stamp, new_stamp = starline_activity(old_activity), starline_activity(source_activity)
            source_newer = new_stamp is not None and (old_stamp is None or new_stamp > old_stamp)
            fresh_activity = starline_activity_fresh(source_activity, time(), self.max_observation_age)
            regressed = old_stamp is not None and (new_stamp is None or new_stamp < old_stamp)
            if regressed or not fresh_activity:
                # A stale account packet cannot replace/re-age distinct facts.
                old = self.device_states.get(self.device_key(raw_id), {})
                for field in self._STATUS_FIELDS:
                    state.pop(field, None)
                    if field in old:
                        state[field] = old[field]
            if not fresh_activity or regressed or state.get("remote_start") is not True:
                self._star_timers.pop(raw_id, None)
            timer = self._star_timers.get(raw_id)
            if timer is not None:
                state[self._TIMER_FIELD] = timer[1]
            projection = self._obd_v3.get(raw_id)
            if projection is not None:
                values, stamp = projection
                state.update(values)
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
            activity[raw_id] = old_activity if regressed else source_activity
            key, record = self.record(raw_id, device.name, device.typename, state, commands, raw_id)
            records[key] = record
            if projection is not None:
                measured[key] = {field: datetime.fromtimestamp(stamp, timezone.utc) for field in values}
            elif raw_id in self._obd:
                cached = self._obd[raw_id]
                samples = {}
                for field, raw_field in (("fuel_level", "fuel"), ("fuel_percent", "fuel"), ("route", "mileage")):
                    sample = cached.get(raw_field)
                    ts = sample.get("ts") if isinstance(sample, dict) else None
                    if field in state and type(ts) in (float, int) and 0 < ts < 4102444800 and ts <= time() + 30:
                        samples[field] = datetime.fromtimestamp(ts, timezone.utc)
                measured[key] = samples
            fresh_paths[key] = set(leaves(state))
            if fresh_obd != raw_id:
                fresh_paths[key] -= {"route", "fuel_level", "fuel_percent"}
            if not (source_newer and fresh_activity):
                fresh_paths[key] -= self._STATUS_FIELDS
            if fresh_timer != raw_id:
                fresh_paths[key].discard(self._TIMER_FIELD)
        # Removed vehicles cannot inherit a countdown from an older catalog.
        for raw_id in self._star_timers.keys() - activity.keys():
            self._star_timers.pop(raw_id, None)
        for raw_id in self._star_timer_history.keys() - activity.keys():
            self._star_timer_history.pop(raw_id, None)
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

    def command_availability_reason(self, device_id, command):
        reason = super().command_availability_reason(device_id, command)
        record = self.records.get(device_id)
        if reason == "available" and (record is None or not starline_activity_fresh(self._star_activity.get(record[3], {}), time())):
            return "stale"
        return reason

    async def _read_guard_state(self, targets, before):
        # Account cloud state only; no extra OBD or vehicle requests.
        await self._renew()
        result = await self._request("GET", "v2/user/" + self.account_id + "/user_info")
        for raw in result.get("devices") or []:
            if not isinstance(raw, dict):
                continue
            key = self.device_key(raw.get("device_id"))
            if key not in targets or monotonic() >= targets[key]["deadline"]:
                continue
            if not starline_activity_fresh(raw, time()):
                continue
            if key not in self.records or str(self.records[key][3]) != str(raw.get("device_id")):
                continue
            raw_id = str(raw["device_id"])
            old_stamp = starline_activity(self._star_activity.get(raw_id, {}))
            stamp = starline_activity(raw)
            if old_stamp is not None and stamp is not None and stamp < old_stamp:
                continue
            car = raw.get("car_state")
            if not isinstance(car, dict):
                continue
            if targets[key].get("field", "guard") == "guard":
                arm = starline_boolean(car.get("arm"))
                if arm is None or stamp is None:
                    continue
                guard = "SafeGuardOn" if arm else "SafeGuardOff"
                latest = max(old_stamp or 0, self._star_guard_activity.get(raw_id, 0))
                # An identical cached account packet is not a new guard
                # observation. Do not update the clocks of any other fields.
                if stamp < latest or (stamp == latest and self.device_states[key].get("guard") == guard):
                    continue
                if self._apply_guard_read(key, guard, before):
                    self._star_guard_activity[raw_id] = stamp
            else:
                values = starline_status(car)
                for field in ("trunk", "hood"):
                    value = starline_boolean(car.get(field))
                    if value is not None:
                        values[field] = "Open" if value else "Close"
                clear = set()
                if values.get("remote_start") is False:
                    clear.add(self._TIMER_FIELD)
                    self._star_timers.pop(raw_id, None)
                # Same packet may change a status but repeated unchanged values
                # must not turn an acknowledgement into fresh observation.
                fresh = set(values) if old_stamp is None or stamp > old_stamp else set()
                self._apply_command_read(key, values, set(values), before, targets[key],
                                         clear=clear, fresh_paths=fresh)
                self._star_activity[raw_id] = {"ts_activity": stamp}

    def _lost(self):
        self._obd.clear()
        self._obd_v3.clear()
        self._star_timers.clear()
        self._star_timer_history.clear()
        self._star_controls.clear()
        self._star_activity.clear()
        self._star_guard_activity.clear()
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
        if payload is None or not starline_activity_fresh(self._star_activity.get(source, {}), time()):
            return False
        await self._renew()
        if _still_allowed is not None and _still_allowed() is not True:
            return None  # The locked gateway check declined; no device write occurred.
        if not starline_activity_fresh(self._star_activity.get(source, {}), time()):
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

    def _lost(self):
        self._gps_watermarks.clear()
        super()._lost()

    def publish(self, records, *, fresh=None):
        for key in self._gps_watermarks.keys() - records.keys():
            self._gps_watermarks.pop(key)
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

    async def refresh(self):
        modern = await self._request("GET", "widget/v3/devices")
        legacy = await self._request("POST", "devices", json={"load_io": True})
        if not isinstance(modern.get("devices"), list) or not isinstance(legacy.get("devices"), list):
            raise CloudError("Invalid ZONT device list")
        metadata = {str(item.get("id")): item for item in modern["devices"] if isinstance(item, dict)}
        records = {}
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
            if widget != "ztc" and not (isinstance(model, str) and model.upper().startswith("ZTC-")):
                continue  # never import a home/boiler security zone as a vehicle
            state = zont_state(raw, current.get("online"))
            io = raw.get("io") or {}
            commands = set()
            if io.get("guard-state") in ("enabled", "disabled"):
                commands.update(("GuardOn", "GuardOff"))
            autostart = io.get("auto-ignition")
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
            try:
                history = await self._request("POST", "load_data", json={"requests": requests})
            except (InvalidCredentials, TokenRejected, AccessDenied):
                raise
            except CloudError as exc:
                if exc.retry_after:
                    self._respect_provider_cooldown(exc.retry_after)
            else:
                responses = history["responses"]
                by_id = {str(item.get("device_id")): item for item in responses
                         if isinstance(item, dict) and "ztc_state" in item}
                for key, record in records.items():
                    measurement = latest_zont_voltage(by_id.get(record[3]), now, self.max_observation_age)
                    if measurement is not None:
                        stamp, voltage = measurement
                        record[1]["accum_voltage"] = voltage
                        self.field_measured_at.setdefault(key, {})["accum_voltage"] = datetime.fromtimestamp(stamp, timezone.utc)
                    if key not in gps_slots or not self.location_device_visible(key) or len(responses) != len(requests):
                        continue
                    # Documented positional response AND exact selected numeric ID.
                    row = responses[gps_slots[key]]
                    if not isinstance(row, dict) or type(row.get("device_id")) is not int or row["device_id"] != int(record[3]):
                        continue
                    fix = latest_zont_gps(row, now, self.max_observation_age)
                    if fix is not None:
                        seconds, lat, lon = fix
                        stamp = datetime.fromtimestamp(seconds, timezone.utc)
                        record[1]["geo"] = {"lat": lat, "lon": lon}
                        self.field_measured_at.setdefault(key, {}).update({"geo.lat": stamp, "geo.lon": stamp})
        return records

    async def _read_guard_state(self, targets, before):
        # Only the existing read-only v1 IO query, not history/catalog.
        result = await self._request("POST", "devices", json={"load_io": True})
        for raw in result.get("devices") or []:
            if not isinstance(raw, dict):
                continue
            key = self.device_key(raw.get("id", raw.get("device_id")))
            if key not in targets or monotonic() >= targets[key]["deadline"]:
                continue
            guard = (raw.get("io") or {}).get("guard-state")
            if targets[key].get("field", "guard") == "guard":
                if guard in ("enabled", "disabled"):
                    self._apply_guard_read(key, "SafeGuardOn" if guard == "enabled" else "SafeGuardOff", before)
            else:
                values = zont_state(raw, None)
                fields = {"engine_running", "ignition_switch", "trunk", "hood",
                          "zont_heater_session", "siren"}
                autostart_fields = {"remote_start", "remote_start_phase", "remote_until",
                                    "remote_start_until", "remote_start_readiness",
                                    "remote_start_reason", "zont_autostart_idle"}
                clear = autostart_fields if "auto-ignition" in (raw.get("io") or {}) else set()
                self._apply_command_read(key, values, fields | autostart_fields,
                                         before, targets[key], clear=clear)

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


class PandoraClient(ExternalClient):
    """Existing Pandora Connect community API library, cloud WebSocket updates."""

    max_observation_age = 180
    guard_refresh_delay = 1
    _TIMER_FIELD = "remote_start_remaining_minutes"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._session_min_timer_at = {}

    def _lost(self):
        self._session_min_timer_at.clear()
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

    _OBSERVATION_FIELDS = {"guard": "bit_state", "central_lock": "bit_state",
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
        for path, attr in self._OBSERVATION_FIELDS.items():
            if path not in normalized:
                continue
            if fresh is not None and path not in fresh:
                # SDK records are merged snapshots. A push for a different
                # field must not replace the clock of a cached measurement.
                if path in previous_measurements and previous_values.get(path) == normalized[path]:
                    measured[path] = previous_measurements[path]
                continue
            value = last.get(attr)
            stamp = (datetime.fromtimestamp(value, timezone.utc)
                     if type(value) in (int, float) and 0 < value < 4102444800 and value <= now + 30
                     else None)
            old = previous_measurements.get(path)
            if old is not None and (stamp is None or stamp <= old) and previous_values.get(path) == normalized[path]:
                measured[path] = old
            elif stamp is not None:
                measured[path] = stamp
        if fresh is not None:
            # A same-value replay must not renew this field's receipt. An
            # actual change is still picked up by ExternalClient._publish_one.
            fresh = {path for path in fresh if path in measured and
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
        if reason == "available":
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
        class PandoraV5Account(PandoraOnlineAccount):
            def _process_http_state(self, device, data_stats=None, data_time=None):
                return super()._process_http_state(device, pandora_timed_data(data_stats), data_time)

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
        if device.state is not None and device.state.bit_state is not None:
            commands.update(("GuardOn", "GuardOff"))
            features = device.features
            if features is not None and Features.AUTOSTART in features and Features.NO_AUTORUN not in features:
                commands.update(("AutolaunchOn", "AutolaunchOff", "AutolaunchExtend"))
            commands.add("SearchOn")  # momentary horn on alarm devices, as in upstream
            if features is not None and Features.TRUNK in features:
                commands.add("TrunkOpen")
            if features is not None and Features.HEATER in features and Features.NO_HEAT not in features and Features.NAV12 not in features:
                commands.update(("HeaterOn", "HeaterOff"))
        return self.record(device.device_id, device.name, device.model, state, commands, device)

    async def refresh(self):
        from pandora_cas.errors import AuthenticationError

        self._require_manual_telemetry_scope()
        try:
            changed, _ = await self.account.async_request_updates(timestamp=-1)
        except AuthenticationError:
            raise InvalidCredentials("Pandora authentication rejected") from None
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
        from pandora_cas.errors import AuthenticationError
        try:
            changed, _ = await self.account.async_request_updates(timestamp=-1)
        except AuthenticationError:
            raise InvalidCredentials("Pandora authentication rejected") from None
        if not self._running or not self._ready:
            return
        for device_id, changes in changed.items():
            key = self.device_key(device_id)
            pending = targets.get(key)
            if (pending is None or self._guard_refresh_pending.get(key) is not pending
                    or monotonic() >= pending["deadline"] or not ({"bit_state", "engine_rpm"} & set(changes))):
                continue
            if self.field_observed_monotonic.get(key, {}).get(pending.get("field", "guard")) != before[key]:
                continue  # prefer a newer WS observation
            device = self.account.devices.get(device_id)
            if device is not None:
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
                    await self.account.async_listen_for_updates(
                        state_callback=self._state_changed, point_callback=self._point_changed,
                        reconnect_on_device_online=True, auto_reauth=False, auto_restart=False,
                        effective_read_timeout=180.0,
                    )
                    raise CloudError("Pandora stream closed")
                except asyncio.CancelledError:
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
        if not source.is_online:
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
