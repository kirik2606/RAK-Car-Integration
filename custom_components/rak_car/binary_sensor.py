"""Binary sensor platform for RAK Car Integration."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, BINARY_SENSOR_TYPES
from .state_model import binary_value, nested_value
from .coordinator import RakCarDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RakCar binary sensor based on a config entry."""
    coordinator: RakCarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    # Create binary sensors for each device
    entities = []
    for device_info in coordinator.client.devices:
        device_id = device_info['device_id']

        device_name = device_info.get('name', f"RakCar {device_id}") if device_info else f"RakCar {device_id}"
        device_model = device_info.get('model', 'Unknown') if device_info else 'Unknown'

        for sensor_key, (name, device_class, state_key) in BINARY_SENSOR_TYPES.items():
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

    async_add_entities(entities)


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
            "manufacturer": "Vehicle telematics",
            "model": device_model,
            "suggested_area": "Garage",
        }

    @property
    def is_on(self) -> bool | None:
        state = self.coordinator.devices.get(self._device_id, {})
        return binary_value(self._state_key, nested_value(state, self._state_key))

    @property
    def extra_state_attributes(self):
        observed = self.coordinator.client.field_observed_at.get(self._device_id, {}).get(self._state_key)
        return {"field_observed_at": observed.isoformat() if observed else None,
                "vehicle_measured_at": None, "quality": "unverified"}

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        state = self.coordinator.devices.get(self._device_id)
        return state is not None and (self._state_key in {"connection_state", "last_update", "last_device_exchange_time"}
                                      or state.get("connection_state") == "Connected")
