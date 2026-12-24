"""Original command API, with explicit provider denials respected.

The previous client offered the four fixed commands and delegated execution
authorization to the server. An unrecognized capability object is not proof
of permission or denial. Use the same normal command endpoint without
inventing client-side permissions; do not retry or bypass an explicit refusal.
"""
PRIMARY_COMMANDS = frozenset({"GuardOn", "GuardOff", "AutolaunchOn", "AutolaunchOff"})
EXTRA_TARGETS = {
    "AutolaunchExtend": "AutolaunchProlongate",
    "TrunkOpen": "TrunkOpen",
    "TrunkClose": "TrunkClose",
    "SearchOn": "ParkingSearchOn",
    "SearchOff": "ParkingSearchOff",
    "HeaterOn": "HeaterOn",
    "HeaterOff": "HeaterOff",
    "HeaterProlongate": "HeaterProlongate",
    "PreHeatOn": "PreHeatOn",
    "PreHeatOff": "PreHeatOff",
    "FanOn": "FanOn",
    "FanOff": "FanOff",
    "VideoRecorderOn": "VideoRecorderOn",
    "VideoRecorderOff": "VideoRecorderOff",
    "SeasonalComfortOn": "SeasonalComfortOn",
    "SeasonalComfortOff": "SeasonalComfortOff",
    "AlarmOn": "AlarmOn",
    "AlarmOff": "AlarmOff"
}
COMMANDS = PRIMARY_COMMANDS | frozenset(EXTRA_TARGETS)


# Serialized optional capability fields from Prizrak 2.0 4.50.
CAPABILITY_FIELDS = {
    "TrunkOpen": "trunkOpen",
    "TrunkClose": "trunkClose",
    "AutolaunchProlongate": "autolaunchProlongate",
    "HeaterProlongate": "heaterProlongate",
}
PARKING_SEARCH = frozenset({"ParkingSearchOn", "ParkingSearchOff"})


def capability_status(value, command, *, explicit=False):
    if command not in COMMANDS:
        return "unsupported_command"
    command = EXTRA_TARGETS.get(command, command)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "allowed" if command in value else "not_listed"
    if isinstance(value, dict):
        allowed = False
        for name in {command, CAPABILITY_FIELDS.get(command, command[0].lower() + command[1:])}:
            permission = value.get(name)
            if permission is False:
                return "denied"
            if permission is True:
                allowed = True
            if isinstance(permission, dict):
                flags = [permission[k] for k in ("enabled", "allowed", "available", "supported")
                         if k in permission and type(permission[k]) is bool]
                if False in flags:
                    return "denied"
                if True in flags:
                    allowed = True
        if allowed:
            return "allowed"
        # Native parking search does not require an optional hardware flag.
        # Account permission and ordinary server authorization still apply.
        if command in PARKING_SEARCH and not explicit:
            return "allowed"
        return "server_authorization_required"
    return "server_authorization_required" if value is not None else "capabilities_absent"


def retained_primary_start_policy(device, reason):
    """Fixed manual Start only. Settings are schema, never an action permission."""
    if reason == "allowed":
        return True
    permissions, caps = device.get("permissions"), device.get("possible_commands")
    return (reason == "server_authorization_required"
            and isinstance(permissions, dict) and permissions.get("Control") is True
            and isinstance(caps, dict)
            and all(type(caps.get(k)) is bool for k in ("autolaunchOnSettings", "autolaunchOffSettings"))
            and "autolaunchOn" not in caps and "AutolaunchOn" not in caps)


def retained_start_event_veto(record):
    """Negative evidence only: telemetry never grants command rights."""
    rights = record.get("permissions")
    if isinstance(rights, dict) and "Control" in rights and rights["Control"] is not True:
        return "control_denied" if rights["Control"] is False else "retained_control_unconfirmed"
    if "possible_commands" not in record:
        return None
    caps = record["possible_commands"]
    reason = capability_status(caps, "AutolaunchOn")
    if reason in {"denied", "not_listed"}:
        return "provider_action_denied"
    if caps is None or (isinstance(caps, dict) and reason != "allowed"
                        and ("AutolaunchOn" in caps or "autolaunchOn" in caps)):
        return "retained_capability_unconfirmed"
    return None
