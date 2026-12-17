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


def capability_status(value, command):
    if command not in COMMANDS:
        return "unsupported_command"
    command = EXTRA_TARGETS.get(command, command)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "allowed" if command in value else "not_listed"
    if isinstance(value, dict):
        if command in value:
            permission = value[command]
            if permission is True:
                return "allowed"
            if permission is False:
                return "denied"
            if isinstance(permission, dict):
                flags = [permission[k] for k in ("enabled", "allowed", "available", "supported")
                         if k in permission and type(permission[k]) is bool]
                if False in flags:
                    return "denied"
                if True in flags:
                    return "allowed"
        return "server_authorization_required"
    return "server_authorization_required" if value is not None else "capabilities_absent"
