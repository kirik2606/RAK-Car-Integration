"""Bounded in-memory event journal with fixed, non-sensitive vocabulary."""
from collections import deque
from datetime import datetime, timezone
from math import isfinite

EVENTS = frozenset({
    "auth_started", "auth_ok", "auth_error", "version_ok", "check_login_ok",
    "negotiate_ok", "socket_connected", "handshake_ok", "discovery_sent",
    "discovery_ok", "watch_sent", "watch_ok", "first_telemetry",
    "vehicle_connection_changed", "session_closed", "session_error",
    "reconnect_scheduled", "access_denied", "reauth_required",
    "command_not_sent", "command_sent", "command_accepted", "command_rejected",
    "manual_watch_rejected", "manual_watch_ack", "manual_watch_push_received", "command_refresh_rejected", "command_refresh_ack",
    "command_refresh_sent", "active_refresh_sent", "active_refresh_ack",
    "active_refresh_rejected", "active_refresh_uncertain", "active_refresh_renewed", "active_refresh_retry", "active_refresh_closed", "active_refresh_expired", "provider_command_completed", "provider_command_event",
    "command_unknown", "command_acknowledged", "state_transition", "http_status", "cooldown", "setup_failed",
})
STAGES = frozenset({"version", "check_login", "authorization", "negotiate",
                    "websocket", "handshake", "discovery", "watch", "receive",
                    "setup", "idle"})
COMMANDS = frozenset({"GuardOn", "GuardOff", "AutolaunchOn", "AutolaunchOff"})
KINDS = frozenset({"CloudError", "TokenRejected", "InvalidCredentials", "AccessDenied",
                   "ProtocolError", "TimeoutError", "ConnectionClosed", "ConnectionClosedError",
                   "ConnectionClosedOK", "OSError", "CancelledError", "other"})
RESULTS = frozenset({"null", "boolean", "object", "string", "array", "integer", "number", "other"})
COMMAND_REASONS = frozenset({"disabled", "unsupported_command", "subscription_unavailable", "busy", "vehicle_not_connected", "device_not_discovered", "control_denied", "not_listed", "denied", "capabilities_absent"})

STATE_VALUES = {
    "guard": {"SafeGuardOff", "SafeGuardOn", "SafeGuardOnWithEngine"},
    "central_lock": {"Open", "Close"},
    "ignition_switch": {"EngineOffKeyOnAcc", "EngineOffKeyOnIgnition",
                        "EngineOffNoKey", "EngineOff", "EngineStarted", "EngineStarting"},
    "connection_state": {"ConnectFailed", "Connected", "Disconnected", "WaitingForConnect"},
    "connected": {"true", "false"},
}

class EventLog:
    def __init__(self):
        self._events = deque(maxlen=400)

    def add(self, event, *, stage=None, command=None, error_kind=None, status=None,
            elapsed_ms=None, delay_seconds=None, count=None, result_type=None, field=None, state=None, reason=None):
        if event not in EVENTS:
            return
        item = {"at_utc": datetime.now(timezone.utc).isoformat(), "event": event}
        for key, value, allowed in (("stage", stage, STAGES), ("command", command, COMMANDS),
                                    ("error_kind", error_kind, KINDS), ("result_type", result_type, RESULTS)):
            if isinstance(value, str) and value in allowed:
                item[key] = value
        for key, value in (("status", status), ("elapsed_ms", elapsed_ms),
                           ("delay_seconds", delay_seconds), ("count", count)):
            if type(value) in (int, float) and isfinite(value) and 0 <= value <= 1e9:
                item[key] = round(value, 3)
        if event == "command_not_sent" and isinstance(reason, str) and reason in COMMAND_REASONS:
            item["reason"] = reason
        if event == "state_transition" and isinstance(field, str) and field in STATE_VALUES:
            item["field"] = field
            item["state"] = state if isinstance(state, str) and state in STATE_VALUES[field] else "<unknown>"
        self._events.append(item)

    def report(self):
        return [dict(item) for item in self._events]
