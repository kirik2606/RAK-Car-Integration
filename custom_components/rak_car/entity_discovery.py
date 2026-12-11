"""Register entities for newly discovered devices without polling the provider."""
from homeassistant.core import callback


@callback
def register_device_entities(entry, coordinator, async_add_entities, factory):
    seen = set()

    @callback
    def discover():
        entities = []
        for info in coordinator.catalog:
            device_id = info["device_id"]
            if device_id in seen:
                continue
            entities.extend(factory(info))
            seen.add(device_id)
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_catalog_listener(discover))
    discover()
