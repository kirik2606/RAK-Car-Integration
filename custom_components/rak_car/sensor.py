"""Sensor platform for RAK Car Integration."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, SENSOR_TYPES, SIM2_SENSOR_TYPES
from .state_model import number_value, gsm_percent, second_sim_present, optional_value, remote_start_whole
from .optional_telemetry import OPTIONAL_TELEMETRY
from .coordinator import RakCarDataUpdateCoordinator
from .entity_discovery import bind_catalog_names, provider_supports_field, register_device_entities
from .custom_sensor import async_setup_custom_sensors

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RakCar sensor based on a config entry."""
    coordinator: RakCarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities = bind_catalog_names(entry, coordinator, async_add_entities)

    def factory(device_info):
        entities = []
        device_id = device_info['device_id']

        device_name = device_info.get('name', f"RakCar {device_id}") if device_info else f"RakCar {device_id}"
        device_model = device_info.get('model', 'Unknown') if device_info else 'Unknown'

        for sensor_key, (name, unit, device_class, icon, state_key, state_class) in SENSOR_TYPES.items():
            if not provider_supports_field(coordinator, device_id, state_key):
                continue
            entities.append(
                RakCarSensor(
                    coordinator,
                    device_id,
                    device_name,
                    device_model,
                    sensor_key,
                    name,
                    unit,
                    device_class,
                    icon,
                    state_key,
                    state_class,
                )
            )

        return entities

    register_device_entities(entry, coordinator, async_add_entities, factory)

    optional_seen = set()

    @callback
    def discover_sim2():
        entities = []
        for info in coordinator.catalog:
            device_id = info["device_id"]
            if device_id in optional_seen or not second_sim_present(coordinator.devices.get(device_id, {})):
                continue
            for key, definition in SIM2_SENSOR_TYPES.items():
                entities.append(RakCarSensor(coordinator, device_id,
                    info.get("name", f"RakCar {device_id}"), info.get("model", "Unknown"),
                    key, *definition))
            optional_seen.add(device_id)
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_listener(discover_sim2))
    entry.async_on_unload(coordinator.async_add_catalog_listener(discover_sim2))
    discover_sim2()

    # Each candidate is discovered independently as usable data arrives.
    # A null or unsupported placeholder never creates a new entity.
    telemetry_seen = set()

    @callback
    def discover_telemetry():
        entities = []
        for info in coordinator.catalog:
            device_id = info["device_id"]
            state = coordinator.devices.get(device_id, {})
            for key, (name, path, kind, icon, enabled) in OPTIONAL_TELEMETRY.items():
                marker = (device_id, key)
                if marker in telemetry_seen or optional_value(get_nested_value(state, path), kind) is None:
                    continue
                if not coordinator.field_available(device_id, path):
                    continue
                entity = RakCarSensor(coordinator, device_id,
                    info.get("name", f"RakCar {device_id}"), info.get("model", "Unknown"),
                    key, name, "%" if kind == "percent" else None, None, icon, path, None)
                entity._attr_entity_registry_enabled_default = enabled
                entities.append(entity)
                telemetry_seen.add(marker)
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_listener(discover_telemetry))
    entry.async_on_unload(coordinator.async_add_catalog_listener(discover_telemetry))
    discover_telemetry()

    async_setup_custom_sensors(hass, entry, coordinator, async_add_entities)


def get_nested_value(data: dict, key: str) -> Any:
    """Get value from nested dictionary using dot notation.

    Args:
        data: Dictionary to search
        key: Key in dot notation (e.g., 'geo.lat' or 'balance.value')

    Returns:
        Value if found, None otherwise
    """
    if '.' not in key:
        return data.get(key)

    keys = key.split('.')
    value = data
    for k in keys:
        if isinstance(value, dict):
            value = value.get(k)
        else:
            return None
    return value


class RakCarSensor(CoordinatorEntity, SensorEntity):
    """Representation of a RakCar sensor."""

    def __init__(
        self,
        coordinator: RakCarDataUpdateCoordinator,
        device_id: int,
        device_name: str,
        device_model: str,
        sensor_key: str,
        name: str,
        unit: str | None,
        device_class: str | None,
        icon: str | None,
        state_key: str,
        state_class: SensorStateClass | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._device_id = device_id
        self._device_name = device_name
        self._sensor_key = sensor_key
        self._state_key = state_key

        # Entity name and ID
        self._attr_name = name  # Friendly name shown in UI
        self._attr_unique_id = f"rak_car_{device_id}_{sensor_key}"
        self.entity_id = f"sensor.rak_car_{device_id}_{sensor_key}"  # Force entity_id
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_icon = icon
        self._attr_state_class = state_class
        if sensor_key == "battery_voltage":
            self._attr_suggested_display_precision = 1
        elif sensor_key in {"latitude", "longitude"}:
            self._attr_suggested_display_precision = 6
        elif sensor_key in {"speed", "gnss_speed", "rpm"}:
            self._attr_suggested_display_precision = 0

        # Device info for grouping
        self._attr_device_info = {
            "identifiers": {(DOMAIN, str(device_id))},
            "name": device_name,
            "manufacturer": getattr(coordinator.client, "manufacturer", "Vehicle telematics"),
            "model": device_model,
            "suggested_area": "Garage",
        }

    @property
    def native_value(self) -> Any:
        """Return the state of the sensor."""
        device_state = self.coordinator.devices.get(self._device_id, {})
        value = get_nested_value(device_state, self._state_key)
        if self._state_key == "remote_start_remaining_seconds":
            return remote_start_whole(value, 86400)
        if self._state_key == "remote_start_remaining_minutes":
            return remote_start_whole(value, 1440)
        if self._sensor_key in OPTIONAL_TELEMETRY:
            return optional_value(value, OPTIONAL_TELEMETRY[self._sensor_key][2])
        if self._state_key == "gsm_level":
            return gsm_percent(value)
        if self._sensor_key in {"sim2_balance", "sim2_signal_level"}:
            return number_value(value)
        if self._sensor_key == "sim2_vendor":
            return value if isinstance(value, str) and value.strip() and value.strip().lower() not in {"unknown", "none", "null", "unavailable"} else None
        if self._attr_native_unit_of_measurement is not None or self._attr_state_class is not None:
            bounds = {
                "geo.lat": (-90, 90), "geo.lon": (-180, 180),
                "speed": (0, None), "geo_ext.gnss_speed": (0, None), "rpm": (0, None),
                "fuel_level": (0, None), "fuel_percent": (0, 100), "accum_voltage": (0, None),
                "gsm_level": (0, 100),
            }
            return number_value(value, *bounds.get(self._state_key, (None, None)))
        return value

    @property
    def extra_state_attributes(self):
        attributes = self.coordinator.field_attributes(self._device_id, self._state_key)
        if self._sensor_key in {"sim_balance", "sim2_balance"}:
            state = self.coordinator.devices.get(self._device_id, {})
            path = "balance_sim2.currency" if self._sensor_key == "sim2_balance" else "balance.currency"
            currency = get_nested_value(state, path)
            if isinstance(currency, str) and 0 < len(currency) <= 16 and currency.isprintable():
                attributes["currency"] = currency
        return attributes

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        if self._sensor_key in SIM2_SENSOR_TYPES and not second_sim_present(self.coordinator.devices.get(self._device_id, {})):
            return False
        return self.coordinator.field_available(self._device_id, self._state_key)
