"""Publish received vehicle events to HA without suppressing transitions."""
from __future__ import annotations

import logging
from copy import deepcopy

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class RakCarDataUpdateCoordinator(DataUpdateCoordinator):
    def __init__(self, hass: HomeAssistant, client, config_entry=None) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=config_entry)
        self.client = client
        self.devices = {}

    @callback
    def handle_device_update(self, device_id, snapshot) -> None:
        """Called synchronously on the HA event loop for every accepted event."""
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
        self.devices = {**self.devices, device_id: state}
        self.async_set_updated_data(self.devices)

    @callback
    def handle_disconnect(self) -> None:
        """Never expose prior-generation states as available."""
        self.devices = {}
        self.async_set_updated_data(self.devices)

    async def _async_update_data(self):
        return self.devices
