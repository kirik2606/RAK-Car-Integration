"""Redacted aggregate diagnostics: never emit device or account identifiers."""
from .const import DOMAIN
from .capabilities import COMMANDS
from .state_model import nested_value, number_value, gsm_percent, second_sim_present, optional_value
from .optional_telemetry import OPTIONAL_TELEMETRY

async def async_get_config_entry_diagnostics(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    client = coordinator.client
    if getattr(client, "provider", "prizrak") != "prizrak":
        return {
            "provider": client.provider,
            "discovered_device_count": len(client.devices),
            "cloud_ready": client._ready,
            "reconnects": client.reconnect_count,
            "command_attempts": client.command_attempts,
            "command_acknowledged_unverified": client.command_acknowledged,
            "command_unknown": client.command_unknown,
            "physical_confirmation_available": False,
            "published_events": coordinator.published_events,
            "stale_field_count": len(coordinator._stale),
        }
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
        # Only non-identifying presence flags and numeric signal levels.
        sim = {key: current.get(key) if type(current.get(key)) is bool else None
               for key in ("is_dual_sim", "sim_1_is_plugged", "sim_2_is_plugged")}
        sim["sim2_entities_expected"] = second_sim_present(current)
        for key in ("active_slot_number", "gsm_level_sim1", "gsm_level_sim2"):
            sim[key] = number_value(current.get(key))
        for key in ("balance", "balance_sim2"):
            sim[key + "_numeric_present"] = number_value(nested_value(current, key + ".value")) is not None
        # Status only: do not expose additional provider strings or readings.
        optional = {name: {"path": path, "usable": optional_value(nested_value(current, path), kind) is not None,
                           "enabled_default": enabled, "quality": coordinator.field_attributes(device_id, path)["quality"]}
                    for name, (_, path, kind, _, enabled) in OPTIONAL_TELEMETRY.items()}
        # Raw connection observations only; connected is not yet a confirmed
        # vehicle reachability contract. No identifiers or payload are exported.
        status = current.get("connection_state")
        connection = {"connection_state": status if isinstance(status, str) and status in
                      {"Connected", "Disconnected", "WaitingForConnect", "ConnectFailed"} else None,
                      "connected": current.get("connected") if type(current.get("connected")) is bool else None}
        for key in ("connection_state", "connected", "last_device_exchange_time"):
            observed = client.field_observed_at.get(device_id, {}).get(key)
            connection[key + "_received_at"] = observed.isoformat() if observed else None
        permissions = device.get("permissions")
        control = permissions.get("Control") if isinstance(permissions, dict) else None
        readings.append({"current_readings": values, "connection_observation": connection, "sim": sim, "optional_telemetry": optional,
                         "provider_control_permission": control if type(control) is bool else None,
                         "manual_start_eligibility": client.retained_start_diagnostic(device_id),
                         "manual_tecel_start_eligibility": client.manual_tecel_start_reason(device_id),
                         "manual_commands": {cmd: client.command_availability_reason(device_id, cmd, manual=True)
                                             for cmd in sorted(COMMANDS)},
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
