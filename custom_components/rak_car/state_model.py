"""Conservative helpers for state projection without HA dependencies."""
from copy import deepcopy
from math import isfinite


# Candidate nested patch semantics, to be verified against redacted fixtures.
MERGE_OBJECTS = frozenset({"geo", "geo_ext", "balance"})


def merge_state(previous, patch):
    """Return a separate snapshot. Do not mutate the caller's inputs."""
    result = deepcopy(previous)
    for key, value in patch.items():
        if key in MERGE_OBJECTS and isinstance(value, dict):
            old = result.get(key)
            result[key] = {**(old if isinstance(old, dict) else {}), **deepcopy(value)}
        else:
            result[key] = deepcopy(value)
    return result


def nested_value(state, path):
    value = state
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


# Only literal values found in the baseline are used here. Positive guard,
# alarm and ignition enums need redacted evidence before adding a mapping.
_ENUMS = {
    "connection_state": ({"Connected"}, {"Disconnected"}),
    "guard": (set(), {"SafeGuardOff"}),
    "alarm": (set(), {"Off"}),
    "geo.gps_state": ({"Actual"}, set()),
    "ignition_switch": (set(), {"EngineOffNoKey", "EngineOff"}),
    "parking_brake": ({"On"}, set()),
}
_DOORS = {"driver_door", "front_pass_door", "rear_left_door", "rear_right_door",
          "trunk", "hood", "central_lock"}


def binary_value(key, value):
    """Never infer OFF from an unknown, missing or unsupported enum."""
    if not isinstance(value, str):
        return None
    on, off = _ENUMS.get(key, ({"Open"}, set()) if key in _DOORS else (set(), set()))
    if value in on:
        return True
    if value in off:
        return False
    return None


def number_value(value, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        value = float(value)
    except (ValueError, OverflowError):
        return None
    if not isfinite(value):
        return None
    if minimum is not None and value < minimum:
        return None
    if maximum is not None and value > maximum:
        return None
    return value
