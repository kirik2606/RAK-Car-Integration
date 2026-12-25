"""Discover supported entities without additional provider requests."""
from weakref import WeakValueDictionary

from homeassistant.core import callback

EXTERNAL_ONLY = frozenset({
    "fuel_percent", "doors", "siren", "program_neutral",
    "remote_start_remaining_seconds", "remote_start_remaining_minutes",
    "remote_start_until", "remote_start_readiness", "remote_start_reason",
})


def provider_supports_field(coordinator, device_id, path):
    client = coordinator.client
    check = getattr(client, "supports_field", None)
    if path == "remote_start_phase":
        return (getattr(client, "tecel_autostart_phase_supported", False) is True
                or getattr(client, "provider", None) == "zont" and callable(check) and check(device_id, path))
    if check is None:
        if path == "remote_start_remaining_minutes":
            return coordinator.tecel_minutes_verified(device_id)
        return path not in EXTERNAL_ONLY
    return check(device_id, path)


def provider_supports_command(coordinator, device_id, command):
    check = getattr(coordinator.client, "supports_command", None)
    # Legacy Tecel client has no capability-discovery adapter for new commands.
    return command in {"GuardOn", "GuardOff", "AutolaunchOn", "AutolaunchOff"} if check is None else check(device_id, command)


@callback
def register_device_entities(entry, coordinator, async_add_entities, factory):
    signature = getattr(coordinator.client, "entity_signature", None)
    seen = set()
    signatures = {}

    @callback
    def discover():
        entities = []
        for info in coordinator.catalog:
            device_id = info["device_id"]
            if signature is None:
                if device_id in seen:
                    continue
                entities.extend(factory(info))
                seen.add(device_id)
                continue
            current = signature(device_id)
            if signatures.get(device_id) == current:
                continue
            signatures[device_id] = current
            for entity in factory(info):
                if entity.unique_id not in seen:
                    seen.add(entity.unique_id)
                    entities.append(entity)
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_catalog_listener(discover))
    if signature is not None:
        entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


def bind_catalog_names(entry, coordinator, add_entities):
    """Update provider defaults in place; never recreate or rename a user's entity."""
    def labels(info):
        key = str(info["device_id"])
        return key, (info.get("name") or f"RakCar {key}", info.get("model") or "Unknown")

    if not hasattr(coordinator, "_entity_catalog_names"):
        members = WeakValueDictionary()
        previous = dict(map(labels, coordinator.catalog))

        @callback
        def renamed():
            for info in coordinator.catalog:
                key, current = labels(info)
                prior = previous.get(key)
                previous[key] = current
                if prior is None or prior == current:
                    continue
                from homeassistant.helpers import device_registry as dr, entity_registry as er
                name, model = current
                device_registry = dr.async_get(coordinator.hass)
                device = device_registry.async_get_device_by_identifier(("rak_car", key), entry.entry_id)
                if device is not None:
                    device_registry.async_update_device(device.id, name=name, model=model)
                uid = f"rak_car_{key}_tracker"
                registry = er.async_get(coordinator.hass)
                identifier = registry.async_get_entity_id("device_tracker", "rak_car", uid)
                record = registry.async_get(identifier) if identifier else None
                if record and record.config_entry_id == entry.entry_id and record.original_name != name:
                    registry.async_update_entity(identifier, original_name=name)
                for entity in list(members.values()):
                    desc = entity._attr_device_info
                    if ("rak_car", key) not in desc["identifiers"]:
                        continue
                    entity._attr_device_info = {**desc, "name": name, "model": model}
                    if entity.unique_id == uid:
                        entity._attr_name = name
                        if getattr(entity, "hass", None) is not None:
                            entity.async_write_ha_state()
        entry.async_on_unload(coordinator.async_add_catalog_listener(renamed))
        coordinator._entity_catalog_names = members
    members = coordinator._entity_catalog_names

    @callback
    def add(entities):
        for entity in entities:
            members[entity.unique_id] = entity
        add_entities(entities)
    return add
