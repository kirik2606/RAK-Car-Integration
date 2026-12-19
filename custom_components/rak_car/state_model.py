"""Conservative helpers for state projection without HA dependencies."""
from copy import deepcopy
from math import isfinite


# Candidate nested patch semantics, to be verified against redacted fixtures.
MERGE_OBJECTS = frozenset({"geo", "geo_ext", "balance", "balance_sim2"})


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


# Retain the original integration's display semantics for known nonempty
# states. Missing/unknown data remains unknown, not a false safety signal.
_DOORS = {"driver_door", "front_pass_door", "rear_left_door", "rear_right_door",
          "trunk", "hood", "central_lock"}
_UNKNOWN = {"", "unknown", "none", "null", "unavailable", "unrecognized"}

def tecel_engine_running(value):
    """Explicit observed ignition enum, not generic ignition-on or synthetic RPM."""
    if value == "EngineStarted":
        return True
    if value in ("EngineOffNoKey", "EngineOff"):
        return False
    return None


def tecel_engine_observation(state, observed):
    """Choose an actual running-state observation and its original field."""
    explicit = binary_value("engine_running", state.get("engine_running"))
    rpm = number_value(state.get("rpm"), minimum=0)
    engine_at = observed.get("engine_running")
    rpm_at = observed.get("rpm")
    if rpm is not None and rpm_at is not None and (
        engine_at is None or rpm_at > engine_at or (rpm_at == engine_at and explicit is None)
    ):
        return "rpm", rpm > 0
    return "engine_running", explicit


def binary_value(key, value):
    if key in {"engine_running", "doors", "siren", "remote_start", "program_neutral"}:
        return value if type(value) is bool else None
    if not isinstance(value, str) or value.strip().lower() in _UNKNOWN:
        return None
    if key in _DOORS:
        return True if value == "Open" else False if value == "Close" else None
    if key == "connection_state":
        return True if value == "Connected" else False if value in {"Disconnected", "ConnectFailed", "WaitingForConnect"} else None
    if key == "guard":
        return value != "SafeGuardOff"
    if key == "alarm":
        return value != "Off"
    if key == "ignition_switch":
        if value in ("EngineOn", "EngineStarted"):
            return True
        return False if value in ("EngineOffNoKey", "EngineOff") else None
    if key == "geo.gps_state":
        return value == "Actual"
    if key == "parking_brake":
        return True if value == "On" else False if value == "Off" else None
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


def remote_start_whole(value, maximum):
    """Provider counter display only; reject coercion, bool and fractional values."""
    if type(value) not in (int, float):
        return None
    numeric = number_value(value, 0, maximum)
    return int(numeric) if numeric is not None and numeric.is_integer() else None


def gsm_percent(value):
    """Owner-confirmed display scaling: provider level 0..10 to percent."""
    level = number_value(value, 0, 10)
    return None if level is None else level * 10


def second_sim_present(state):
    """Require actual boolean evidence of dual-SIM hardware and a plugged SIM2."""
    return state.get("is_dual_sim") is True and state.get("sim_2_is_plugged") is True


def optional_value(value, kind):
    """Preserve provider states and reject absent, malformed or unsupported readings."""
    if kind == "text":
        if not isinstance(value, str) or not value.strip() or len(value) > 80 or not value.isprintable():
            return None
        value = value.strip()
        token = "".join(c for c in value.lower() if c.isalnum())
        if token in {"", "unknown", "none", "null", "unavailable", "unrecognized",
                     "unsupported", "notsupported", "notavailable", "notinstalled",
                     "undefined", "invalid", "nodata", "notpresent", "notapplicable",
                     "notspecified", "notdefined", "notused", "notexist", "na"}:
            return None
        return value
    if kind in {"number", "nonnegative", "percent"}:
        # These fields were observed as JSON numeric types; do not coerce strings.
        if type(value) not in (int, float):
            return None
        return number_value(value, 0 if kind != "number" else None, 100 if kind == "percent" else None)
    return None
