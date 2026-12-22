"""Discover supported entities without additional provider requests."""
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
