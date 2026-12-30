"""Publish critical transitions immediately; bound slow-field coalescing."""
from __future__ import annotations

import logging
from copy import deepcopy
from datetime import timedelta
from time import monotonic

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import CONF_TECEL_REMOTE_START_MINUTES_VERIFIED, DOMAIN
from .state_model import remote_start_whole
from .provider_model import provider_presence

_LOGGER = logging.getLogger(__name__)
# Only explicitly reviewed low-rate display fields may be coalesced.
# Unknown fields, location, connection, safety and movement are immediate.
SLOW_FIELDS = frozenset({"accum_voltage", "fuel_level", "inside_temp",
                         "outside_temp", "engine_temp", "gsm_level", "balance"})
FLUSH_SECONDS = 0.75
# Local observation-age metadata only; do not expire last-known display values.
MAX_OBSERVATION_AGE = 120
AGE_CHECK_SECONDS = 5


class RakCarDataUpdateCoordinator(DataUpdateCoordinator):
    def __init__(self, hass: HomeAssistant, client, config_entry=None) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=config_entry)
        self.client = client
        self.devices = {}
        self.observed = {}
        self.observed_monotonic = {}
        self.measured = {}
        self.packet_clocks = {}
        self.presence = {}
        self._pending = {}
        self._flushes = {}
        self._age_timer = None
        self._stale = set()
        self._expired_zont_gps = set()
        self._connection_epoch = {}
        self.published_events = 0
        self.coalesced_events = 0
        self._catalog_listeners = set()
        self._catalog = []
        self._hidden_devices = set(config_entry.options.get("hidden_devices", [])) if config_entry else set()
        choices = config_entry.options.get(CONF_TECEL_REMOTE_START_MINUTES_VERIFIED, []) if config_entry else []
        self._tecel_minutes_vehicles = frozenset(str(item) for item in choices
                                                 if isinstance(item, (str, int))) if isinstance(choices, list) else frozenset()

    def tecel_minutes_verified(self, device_id):
        """Native Tecel minutes; preserve optional legacy-adapter calibration."""
        return (getattr(self.client, "command_session_independent", False) is True
                and (callable(getattr(self.client, "active_timer_minutes", None))
                     or str(device_id) in self._tecel_minutes_vehicles))

    @callback
    def async_add_catalog_listener(self, listener):
        self._catalog_listeners.add(listener)
        return lambda: self._catalog_listeners.discard(listener)

    @callback
    def handle_catalog(self, devices):
        before = {d["device_id"] for d in self._catalog}
        self._catalog = deepcopy([d for d in devices if str(d["device_id"]) not in self._hidden_devices])
        removed = before - {d["device_id"] for d in self._catalog}
        for key in removed:
            handle = self._flushes.pop(key, None)
            if handle:
                handle.cancel()
            for table in (self._pending, self.devices, self.observed, self.observed_monotonic,
                          self.measured, self.packet_clocks, self.presence, self._connection_epoch):
                table.pop(key, None)
        if removed:
            self._recompute_stale()
            self.async_set_updated_data(self.devices)
        for listener in tuple(self._catalog_listeners):
            listener()

    def device_visible(self, device_id):
        return str(device_id) not in self._hidden_devices

    @callback
    def hide_device(self, device_id):
        key = str(device_id)
        self._hidden_devices.add(key)
        self.handle_catalog(self._catalog)
        for current in list(self.devices):
            if str(current) == key:
                timer = self._flushes.pop(current, None)
                if timer:
                    timer.cancel()
                self._pending.pop(current, None)
                self.devices.pop(current, None)
                self.observed.pop(current, None)
                self.observed_monotonic.pop(current, None)
                self.measured.pop(current, None)
                self.packet_clocks.pop(current, None)
                self.presence.pop(current, None)
                self._connection_epoch.pop(current, None)
        self._recompute_stale()
        self.async_set_updated_data(self.devices)

    @property
    def catalog(self):
        return self._catalog

    def _catalog_has_vehicle(self, device_id):
        return any(type(info.get("device_id")) is type(device_id)
                   and info["device_id"] == device_id for info in self.catalog)

    @callback
    def vehicle_refresh_supported(self, device_id):
        supported = getattr(self.client, "vehicle_refresh_supported", None)
        return bool(self._catalog_has_vehicle(device_id) and callable(supported)
                    and supported(device_id) is True)

    async def async_request_vehicle_refresh(self, device_id, authorize):
        """One scoped read; never treat admission as a fresh vehicle snapshot."""
        client = self.client
        request = getattr(client, "async_request_vehicle_refresh", None)
        if not callable(request) or not callable(authorize) or not self.vehicle_refresh_supported(device_id):
            return "unavailable"

        def current_authorization():
            return (self.client is client and self._catalog_has_vehicle(device_id)
                    and authorize() is True)

        return await request(device_id, current_authorization)

    @callback
    def handle_device_update(self, device_id, snapshot) -> None:
        if str(device_id) in self._hidden_devices:
            return
        state = deepcopy(snapshot)
        state["last_update"] = dt_util.utcnow()
        timestamp = state.get("last_device_exchange_time")
        if isinstance(timestamp, str):
            try:
                parsed = dt_util.parse_datetime(timestamp)
                state["last_device_exchange_time"] = (
                    parsed if parsed is not None and parsed.tzinfo is not None else None
                )
            except (ValueError, TypeError, OverflowError):
                state["last_device_exchange_time"] = None
        previous = self.devices.get(device_id)
        observed = dict(self.client.field_observed_at.get(device_id, {}))
        received = dict(self.client.field_observed_monotonic.get(device_id, {}))
        measured = dict(getattr(self.client, "field_measured_at", {}).get(device_id, {}))
        split_clocks = getattr(self.client, "split_display_clocks", None)
        if callable(split_clocks):
            split_clocks(device_id, observed, received)
        if self.tecel_minutes_verified(device_id):
            raw_key, key = "autolaunch_remaining_time", "remote_start_remaining_minutes"
            native = getattr(self.client, "active_timer_sample", None)
            if callable(native):
                sample = native(device_id)
                ref = self.client.active_timer_reference(device_id) if sample else None
                if sample and ref:
                    # Use the accepted sample, not the latest raw/Watch replay in the entity catalog.
                    state[key], observed[key] = sample
                    received[key] = ref[1]
            else:
                remaining = remote_start_whole(state.get(raw_key), 1440)
                if remaining is not None and raw_key in observed and raw_key in received:
                    state[key] = remaining
                    if previous is not None and previous.get(key) == remaining and key in self.observed.get(device_id, {}):
                        observed[key] = self.observed[device_id][key]
                        received[key] = self.observed_monotonic[device_id][key]
                    else:
                        observed[key], received[key] = observed[raw_key], received[raw_key]
        provenance = getattr(self.client, "packet_provenance", None)
        packets = provenance(device_id) if callable(provenance) else {}
        activity_reader = getattr(self.client, "connection_activity_at", None)
        activity = activity_reader(device_id) if callable(activity_reader) else None
        presence = provider_presence(getattr(self.client, "provider", None), state.get("connection_state"),
            observed.get("connection_state"), measured=measured.get("connection_state"), activity=activity)
        self._pending[device_id] = (state, observed, received, measured, packets, presence)
        immediate = previous is None or any(
            previous.get(key) != state.get(key) or (key in previous) != (key in state)
            for key in (previous.keys() | state.keys()) - SLOW_FIELDS - {"last_update"}
        )
        if immediate:
            self._flush(device_id)
        else:
            self.coalesced_events += 1
            if device_id not in self._flushes:
                self._flushes[device_id] = self.hass.loop.call_later(
                    FLUSH_SECONDS, self._flush, device_id
                )

    @callback
    def _flush(self, device_id):
        timer = self._flushes.pop(device_id, None)
        if timer is not None:
            timer.cancel()
        pending = self._pending.pop(device_id, None)
        if pending is None:
            return
        state, observed, received, measured, packets, presence = pending
        previous = self.devices.get(device_id, {})
        if previous.get("connection_state") != state.get("connection_state"):
            self._connection_epoch[device_id] = received.get("connection_state", monotonic())
        self.devices = {**self.devices, device_id: state}
        self.observed = {**self.observed, device_id: observed}
        self.observed_monotonic = {**self.observed_monotonic, device_id: received}
        self.measured = {**self.measured, device_id: measured}
        self.packet_clocks = {**self.packet_clocks, device_id: packets}
        self.presence = {**self.presence, device_id: presence}
        self._recompute_stale()
        self.published_events += 1
        self.async_set_updated_data(self.devices)
        if self._age_timer is None and self.devices:
            self._age_timer = self.hass.loop.call_later(AGE_CHECK_SECONDS, self._check_age)

    def _recompute_stale(self):
        max_age = getattr(self.client, "max_observation_age", MAX_OBSERVATION_AGE)
        threshold = monotonic() - max_age
        measured_threshold = dt_util.utcnow() - timedelta(seconds=max_age)
        expired_measurements = {(device, key) for device, fields in self.measured.items()
                                for key, stamp in fields.items() if stamp <= measured_threshold}
        # A map pin with an expired source fix must disappear at the age tick,
        # even if the device was already offline and its quality was already stale.
        if getattr(self.client, "provider", None) == "zont":
            self._expired_zont_gps = {k for k in expired_measurements if k[1] in ("geo.lat", "geo.lon")}
        # Tecel connection_state describes an active vehicle session, not
        # the age of individual observations. Keep the original receipt time
        # and the age expiry; never upgrade it to verified physical data.
        independent = getattr(self.client, "command_session_independent", False) is True
        self._stale = expired_measurements | {
            (device, key)
            for device, fields in self.observed_monotonic.items()
            for key, received in fields.items()
            if received <= threshold or (
                not independent and key != "connection_state" and (
                    self.devices.get(device, {}).get("connection_state") != "Connected"
                    or received < self._connection_epoch.get(device, float("-inf"))
                )
            )
        }

    @callback
    def _check_age(self):
        self._age_timer = None
        old = self._stale, self._expired_zont_gps
        self._recompute_stale()
        if old != (self._stale, self._expired_zont_gps):
            self.async_set_updated_data(self.devices)
        if self.devices:
            self._age_timer = self.hass.loop.call_later(AGE_CHECK_SECONDS, self._check_age)

    def field_attributes(self, device_id, key):
        observed = self.observed.get(device_id, {}).get(key)
        quality = ("stale" if (device_id, key) in self._stale else
                   "unverified" if observed is not None else "unknown")
        measured = self.measured.get(device_id, {}).get(key)
        attributes = {"field_observed_at": observed.isoformat() if observed else None,
                      "vehicle_measured_at": measured.isoformat() if measured else None,
                      "quality": quality, "last_known": quality == "stale"}
        packet = self.packet_clocks.get(device_id, {}).get(key)
        if packet is not None:
            attributes["source_packet_at"] = packet[0].isoformat() if packet[0] else None
            attributes["field_received_at"] = packet[1].isoformat()
        if key == "connection_state":
            presence = self.presence.get(device_id)
            if presence is not None:
                attributes.update({"vehicle_presence_" + name: value for name, value in presence.items()})
        if key == "central_lock":
            source = self.devices.get(device_id, {}).get("central_lock_source", "provider")
            attributes["state_source"] = source
            attributes["assumed_state"] = source == "derived_from_guard"
        return attributes

    def field_available(self, device_id, key):
        state = self.devices.get(device_id)
        if state is None or (device_id, key) in self._expired_zont_gps:
            return False
        if key in {"last_update", "last_device_exchange_time", "serial_no"}:
            return True
        # Availability is field presence in this cloud session, not physical freshness.
        return key in self.observed_monotonic.get(device_id, {})

    @callback
    def handle_disconnect(self) -> None:
        for timer in self._flushes.values():
            timer.cancel()
        self._flushes.clear()
        self._pending.clear()
        if self._age_timer is not None:
            self._age_timer.cancel()
            self._age_timer = None
        self.devices = {}
        self.observed = {}
        self.observed_monotonic = {}
        self.measured = {}
        self.packet_clocks = {}
        self.presence = {}
        self._stale.clear()
        self._connection_epoch.clear()
        self.async_set_updated_data(self.devices)

    async def _async_update_data(self):
        return self.devices
