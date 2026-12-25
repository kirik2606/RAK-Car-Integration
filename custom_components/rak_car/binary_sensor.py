"""Binary sensor platform for RAK Car Integration."""
from __future__ import annotations

import logging
from datetime import timezone
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, BINARY_SENSOR_TYPES
from .state_model import binary_value, nested_value, tecel_engine_observation, tecel_engine_measurement_conflict
from .coordinator import RakCarDataUpdateCoordinator
from .entity_discovery import bind_catalog_names, provider_supports_field, register_device_entities

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RakCar binary sensor based on a config entry."""
    coordinator: RakCarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities = bind_catalog_names(entry, coordinator, async_add_entities)

    def factory(device_info):
        entities = []
        device_id = device_info['device_id']

        device_name = device_info.get('name', f"RakCar {device_id}") if device_info else f"RakCar {device_id}"
        device_model = device_info.get('model', 'Unknown') if device_info else 'Unknown'

        for sensor_key, (name, device_class, state_key) in BINARY_SENSOR_TYPES.items():
            if not provider_supports_field(coordinator, device_id, state_key):
                continue
            entities.append(
                RakCarBinarySensor(
                    coordinator,
                    device_id,
                    device_name,
                    device_model,
                    sensor_key,
                    name,
                    device_class,
                    state_key
                )
            )

        return entities

    register_device_entities(entry, coordinator, async_add_entities, factory)


class RakCarBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Representation of a RakCar binary sensor."""

    def __init__(
        self,
        coordinator: RakCarDataUpdateCoordinator,
        device_id: int,
        device_name: str,
        device_model: str,
        sensor_key: str,
        name: str,
        device_class: str,
        state_key: str,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self._device_id = device_id
        self._device_name = device_name
        self._sensor_key = sensor_key
        self._state_key = state_key

        # Entity name and ID
        self._attr_name = name  # Friendly name shown in UI
        self._attr_unique_id = f"rak_car_{device_id}_{sensor_key}"
        self.entity_id = f"binary_sensor.rak_car_{device_id}_{sensor_key}"  # Force entity_id
        self._attr_device_class = device_class

        # Device info for grouping
        self._attr_device_info = {
            "identifiers": {(DOMAIN, str(device_id))},
            "name": device_name,
            "manufacturer": getattr(coordinator.client, "manufacturer", "Vehicle telematics"),
            "model": device_model,
            "suggested_area": "Garage",
        }

    def _observation(self):
        state = self.coordinator.devices.get(self._device_id, {})
        client = self.coordinator.client
        if self._state_key == "engine_running" and getattr(client, "command_session_independent", False):
            observed = self.coordinator.observed_monotonic.get(self._device_id, {})
            return tecel_engine_observation(state, observed,
                getattr(self.coordinator, "packet_clocks", {}).get(self._device_id, {}))
        return self._state_key, binary_value(self._state_key, nested_value(state, self._state_key))

    @property
    def is_on(self) -> bool | None:
        return self._observation()[1]

    @property
    def extra_state_attributes(self):
        field, _ = self._observation()
        attributes = self.coordinator.field_attributes(self._device_id, field)
        if (self._state_key == "engine_running"
                and getattr(self.coordinator.client, "command_session_independent", False)
                and tecel_engine_measurement_conflict(
                    self.coordinator.devices.get(self._device_id, {}),
                    self.coordinator.packet_clocks.get(self._device_id, {}))):
            clocks = self.coordinator.packet_clocks[self._device_id]
            stamp = clocks["engine_running"][0]
            attributes = {**attributes, "measurement_conflict": True,
                          "measurement_conflict_at": stamp.astimezone(timezone.utc).isoformat()}
            # The conflict first existed locally once both measurements arrived.
            # Do not use HA publication time as a new observation.
            if attributes.get("field_observed_at") is None:
                receipts = [v for v in (clocks["engine_running"][1], clocks["rpm"][1]) if v is not None]
                if receipts:
                    attributes["field_observed_at"] = max(receipts).isoformat()
        return attributes

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        field, _ = self._observation()
        return self.coordinator.field_available(self._device_id, field)
