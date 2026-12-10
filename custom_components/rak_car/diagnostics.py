"""Redacted aggregate diagnostics: never emit device or account identifiers."""
from .const import DOMAIN
from .capabilities import COMMANDS
from .state_model import nested_value, number_value, gsm_percent

async def async_get_config_entry_diagnostics(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    client = coordinator.client
    # Limited owner-requested readings for troubleshooting, no coordinates or IDs.
    readings = []
    for device in client.devices:
        device_id = device["device_id"]
        current = client.device_states.get(device_id, {})
        values = {}
        for path in ("accum_voltage", "speed", "geo_ext.gnss_speed", "rpm", "gsm_level"):
            observed = client.field_observed_at.get(device_id, {}).get(path)
            values[path] = {
                "cloud_value": number_value(nested_value(current, path)),
                "published_value": (gsm_percent if path == "gsm_level" else number_value)(nested_value(coordinator.devices.get(device_id, {}), path)),
                "received_at": observed.isoformat() if observed else None,
                "available": coordinator.field_available(device_id, path),
                "quality": coordinator.field_attributes(device_id, path)["quality"],
            }
        readings.append({"current_readings": values,
                         "commands": {cmd: client.command_availability_reason(device_id, cmd)
                                      for cmd in sorted(COMMANDS)}})
    return {
        "transport_connected": client.websocket is not None,
        "subscription_confirmed": client.watch_confirmed,
        "discovered_device_count": len(client.devices),
        "received_events": client.received_events,
        "reconnects": client.reconnect_count,
        "command_attempts": client.command_attempts,
        "command_completions": client.command_completed,
        "command_acknowledged_unverified": client.command_acknowledged,
        "command_response_shapes": client.command_response_shapes,
        "command_unknown": client.command_unknown,
        "command_rejected": client.command_rejected,
        "cloud_access_denied": client.access_denied,
        "last_ack_seconds": client.last_ack_seconds,
        "physical_confirmation_available": False,
        "read_only_validation": not client.allow_commands,
        "published_events": coordinator.published_events,
        "coalesced_events": coordinator.coalesced_events,
        "stale_field_count": len(coordinator._stale),
        "schema_evidence": client.schema_evidence.report(),
        "event_journal": client.event_log.report(),
        "event_journal_limit": 400,
        "vehicle_checks": readings,
    }
