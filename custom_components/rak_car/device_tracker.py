"""Device Tracker platform for RAK Car Integration."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .state_model import coherent_location, nested_value, number_value
from .coordinator import RakCarDataUpdateCoordinator
from .entity_discovery import bind_catalog_names, provider_supports_field, register_device_entities

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RakCar device tracker based on a config entry."""
    coordinator: RakCarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities = bind_catalog_names(entry, coordinator, async_add_entities)

    def factory(device_info):
        entities = []
        device_id = device_info['device_id']
        device_name = device_info.get('name', f"RakCar {device_id}")
        device_model = device_info.get('model', 'Unknown')

        if not (provider_supports_field(coordinator, device_id, "geo.lat")
                and provider_supports_field(coordinator, device_id, "geo.lon")):
            return entities
        entities.append(
            RakCarDeviceTracker(
                coordinator,
                device_id,
                device_name,
                device_model,
            )
        )

        return entities

    register_device_entities(entry, coordinator, async_add_entities, factory)


class RakCarDeviceTracker(CoordinatorEntity, TrackerEntity):
    """Representation of a RakCar GPS tracker."""

    def __init__(
        self,
        coordinator: RakCarDataUpdateCoordinator,
        device_id: int,
        device_name: str,
        device_model: str,
    ) -> None:
        """Initialize the device tracker."""
        super().__init__(coordinator)
        self._device_id = device_id
        self._device_name = device_name

        # Entity name and ID
        self._attr_name = device_name
        self._attr_unique_id = f"rak_car_{device_id}_tracker"
        self.entity_id = f"device_tracker.rak_car_{device_id}"
        self._attr_icon = "mdi:car"

        # Device info for grouping
        self._attr_device_info = {
            "identifiers": {(DOMAIN, str(device_id))},
            "name": device_name,
            "manufacturer": getattr(coordinator.client, "manufacturer", "Vehicle telematics"),
            "model": device_model,
            "suggested_area": "Garage",
        }

    def _coherent_position(self) -> bool:
        if getattr(self.coordinator.client, "provider", None) != "pandora":
            return True
        # Numeric sensors still expose every independently accepted axis.
        # Do not create a position from two different provider fix times,
        # unknown measurement clocks, or expired observations.
        lat = self.coordinator.field_attributes(self._device_id, "geo.lat")
        lon = self.coordinator.field_attributes(self._device_id, "geo.lon")
        return (lat["vehicle_measured_at"] is not None
                and lat["vehicle_measured_at"] == lon["vehicle_measured_at"]
                and lat["quality"] not in ("stale", "unknown")
                and lon["quality"] not in ("stale", "unknown"))

    @property
    def latitude(self) -> float | None:
        if not self._coherent_position():
            return None
        state = self.coordinator.devices.get(self._device_id, {})
        return number_value(nested_value(state, "geo.lat"), -90, 90)

    @property
    def longitude(self) -> float | None:
        if not self._coherent_position():
            return None
        state = self.coordinator.devices.get(self._device_id, {})
        return number_value(nested_value(state, "geo.lon"), -180, 180)

    @property
    def source_type(self) -> SourceType:
        """Return the source type, eg gps or router, of the device."""
        return SourceType.GPS

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        # Device tracker is available if we have valid coordinates
        return (
            self.coordinator.field_available(self._device_id, "geo.lat")
            and self.coordinator.field_available(self._device_id, "geo.lon")
            and coherent_location(self.coordinator.observed.get(self._device_id, {}),
                                  self.coordinator.measured.get(self._device_id, {}),
                                  self.coordinator.packet_clocks.get(self._device_id, {}))
            and self.latitude is not None
            and self.longitude is not None
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        device_state = self.coordinator.devices.get(self._device_id, {})
        geo = device_state.get("geo")
        geo = geo if isinstance(geo, dict) else {}
        geo_ext = device_state.get("geo_ext")
        geo_ext = geo_ext if isinstance(geo_ext, dict) else {}

        attributes = self.coordinator.field_attributes(self._device_id, "geo.lat")

        # GPS quality info
        if "gps_state" in geo:
            attributes["gps_state"] = geo["gps_state"]

        # Satellite info
        if "gnss_sat_used" in geo_ext:
            attributes["satellites"] = geo_ext["gnss_sat_used"]

        # Altitude
        if "gnss_height" in geo_ext:
            attributes["altitude"] = geo_ext["gnss_height"]

        # Speed from GPS
        if "gnss_speed" in geo_ext:
            attributes["gps_speed"] = geo_ext["gnss_speed"]

        # Azimuth/heading
        if "gnss_azimuth" in geo_ext:
            attributes["azimuth"] = geo_ext["gnss_azimuth"]

        # Vehicle speed (may differ from GPS speed)
        if "speed" in device_state:
            attributes["speed"] = device_state["speed"]

        return attributes
