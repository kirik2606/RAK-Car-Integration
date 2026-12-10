"""Redacted aggregate diagnostics: never emit device or account identifiers."""
from .const import DOMAIN

async def async_get_config_entry_diagnostics(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    client = coordinator.client
    return {
        "transport_connected": client.websocket is not None,
        "subscription_confirmed": client.watch_confirmed,
        "discovered_device_count": len(client.devices),
        "received_events": client.received_events,
        "reconnects": client.reconnect_count,
        "command_attempts": client.command_attempts,
        "command_completions": client.command_completed,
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
    }
