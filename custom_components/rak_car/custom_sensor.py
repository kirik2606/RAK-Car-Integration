"""User-defined numeric template sensors."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import TrackTemplate, async_track_template_result
from homeassistant.helpers.template import Template

from .const import DOMAIN
from .state_model import number_value

CONF_CUSTOM_SENSORS = "custom_sensors"


def custom_prefix(entry_id):
    return f"rak_car_custom_{entry_id}_"


@callback
def async_setup_custom_sensors(hass, entry, coordinator, async_add_entities):
    """Remove obsolete registry entries and restore configured sensors."""
    definitions = entry.options.get(CONF_CUSTOM_SENSORS, {})
    prefix = custom_prefix(entry.entry_id)
    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (
            registered.platform == DOMAIN
            and registered.domain == "sensor"
            and registered.unique_id.startswith(prefix)
            and registered.unique_id[len(prefix):] not in definitions
        ):
            registry.async_remove(registered.entity_id)

    seen = set()

    @callback
    def discover():
        entities = []
        catalog = {str(info["device_id"]): info for info in coordinator.catalog}
        for sensor_id, definition in definitions.items():
            info = catalog.get(definition["device_id"])
            if sensor_id in seen or info is None:
                continue
            entities.append(RakCarCustomSensor(entry.entry_id, sensor_id, definition, info))
            seen.add(sensor_id)
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_catalog_listener(discover))
    discover()


class RakCarCustomSensor(SensorEntity):
    """A local sensor evaluated by Home Assistant's template engine."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_available = False

    def __init__(self, entry_id, sensor_id, definition, info):
        device_id = str(info["device_id"])
        self._attr_unique_id = custom_prefix(entry_id) + sensor_id
        self._attr_name = definition["name"]
        self._attr_native_unit_of_measurement = definition.get("unit") or None
        self._attr_icon = definition.get("icon") or "mdi:calculator"
        self._source = definition["template"]
        self._attr_device_info = {
            "identifiers": {(DOMAIN, device_id)},
            "name": info.get("name", f"RakCar {device_id}"),
            "manufacturer": info.get("manufacturer", "Vehicle telematics"),
            "model": info.get("model", "Unknown"),
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        template = Template(self._source, self.hass)
        tracker = async_track_template_result(
            self.hass, [TrackTemplate(template, None)], self._handle_results
        )
        self.async_on_remove(tracker.async_remove)
        tracker.async_refresh()

    @callback
    def _handle_results(self, event, updates):
        # Do not feed our own state changes back into the template.
        if event is not None and event.data.get("entity_id") == self.entity_id:
            return
        if not updates:
            return
        value = number_value(updates[0].result)
        available = value is not None
        if value == self._attr_native_value and available == self._attr_available:
            return
        self._attr_native_value = value
        self._attr_available = available
        self.async_write_ha_state()
