"""Conservative helpers for state projection without HA dependencies."""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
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


def coherent_location(observed, measured, packets):
    """Two published coordinates must describe one fix, not just one vehicle."""
    paths = ("geo.lat", "geo.lon")
    times = tuple(measured.get(k) for k in paths)
    if any(t is not None for t in times) and (times[0] is None or times[0] != times[1]):
        return False
    source = tuple(packets.get(k, (None, None))[0] for k in paths)
    if any(t is not None for t in source):
        return source[0] is not None and source[0] == source[1]
    if times[0] is not None:
        return True
    receipt = tuple(observed.get(k) for k in paths)
    return receipt[0] is not None and receipt[0] == receipt[1]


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


def tecel_engine_measurement_conflict(state, packets):
    """Report only a contradiction between known measurements of the same packet."""
    explicit = binary_value("engine_running", state.get("engine_running"))
    rpm = number_value(state.get("rpm"), minimum=0)
    engine_packet = packets.get("engine_running", (None,))[0]
    rpm_packet = packets.get("rpm", (None,))[0]
    return (explicit is not None and rpm is not None and engine_packet is not None
            and rpm_packet == engine_packet and (rpm > 0) != explicit)


def tecel_engine_observation(state, observed, packets=None):
    """Choose an actual running-state observation and its original field."""
    explicit = binary_value("engine_running", state.get("engine_running"))
    rpm = number_value(state.get("rpm"), minimum=0)
    engine_at = observed.get("engine_running")
    rpm_at = observed.get("rpm")
    if packets and rpm is not None and explicit is not None:
        engine_packet = packets.get("engine_running", (None,))[0]
        rpm_packet = packets.get("rpm", (None,))[0]
        if engine_packet is not None and rpm_packet is not None:
            if tecel_engine_measurement_conflict(state, packets):
                # The provider has not distinguished the physical evidence;
                # a button ACK, or which sibling arrived last, cannot settle it.
                return "engine_running", None
            if rpm_packet > engine_packet:
                return "rpm", rpm > 0
            return "engine_running", explicit
    if rpm is not None and rpm_at is not None and (
        engine_at is None or rpm_at > engine_at or (rpm_at == engine_at and explicit is None)
    ):
        return "rpm", rpm > 0
    return "engine_running", explicit


TECEL_PHASE_AGE = 120
_TECEL_PHASES = {
    "EnabledNormalStop": "off",
    "EnabledStarting": "starting",
    "EnabledStarted": "on",
}


def tecel_exchange(value):
    """Use a packet clock only to veto/order observations, never as measurement time."""
    if type(value) is not str or len(value) > 64:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


@dataclass
class TecelAutostartObservation:
    """One exact vehicle and live Tecel subscription. A raw state alone is not permission."""

    phase: str | None = None
    exchange: datetime | None = None
    received: float = 0.0
    active_since: float = 0.0

    def observe(self, raw, exchange, now, received):
        if not self.ordered(exchange, now):
            return False
        candidate = _TECEL_PHASES.get(raw) if type(raw) is str else None
        if self.received and candidate == self.phase and (
                exchange is None or self.exchange is not None and exchange <= self.exchange):
            return False  # An unstamped replay cannot renew the validity window.
        if candidate in ("starting", "on"):
            if self.phase not in ("starting", "on") or received-self.received >= TECEL_PHASE_AGE:
                self.active_since = received
        else:
            self.active_since = 0.0
        self.phase, self.received = candidate, received
        if exchange is not None:
            self.exchange = exchange
        return True

    def ordered(self, exchange, now):
        if exchange is None:
            return True
        return (-30 <= (now-exchange).total_seconds() < TECEL_PHASE_AGE
                and (self.exchange is None or self.exchange <= exchange))


def tecel_stopped_for_start(state, received, now):
    """Require independent recent stopped-engine evidence, not ignition-on or a session ACK."""
    explicit = binary_value("engine_running", state.get("engine_running"))
    rpm = number_value(state.get("rpm"), minimum=0)
    engine_at, rpm_at = (received.get(key, 0) for key in ("engine_running", "rpm"))
    known_engine = explicit if 0 < engine_at <= now and now-engine_at < TECEL_PHASE_AGE else None
    known_rpm = rpm > 0 if rpm is not None and 0 < rpm_at <= now and now-rpm_at < TECEL_PHASE_AGE else None
    if known_engine is None:
        return known_rpm is False
    if known_rpm is None or known_engine == known_rpm:
        return known_engine is False
    if engine_at == rpm_at:
        return False
    return (known_engine if engine_at > rpm_at else known_rpm) is False


@dataclass
class TecelRetainedAttempt:
    """One retained dispatch; a subsequent stamped cycle may release it."""
    at: datetime
    phase_on_at: datetime | None = None
    physical_on_at: datetime | None = None
    fresh_off_at: float = 0
    provider_first: bool = False
    human_retry_at: float = 0.0  # monotonic; never releases the ordinary/automation lane


def tecel_manual_start_veto_updates(patch):
    """Recognized contrary evidence only. Missing/malformed fields change nothing."""
    facts = {}
    phase = patch.get("remote_start_phase")
    if phase in ("on", "starting", "off"):
        facts["phase"] = "remote_start_not_inactive" if phase != "off" else None
    if type(patch.get("engine_running")) is bool:
        facts["engine"] = "engine_running" if patch["engine_running"] else None
    for field in ("rpm", "speed"):
        value = number_value(patch.get(field), minimum=0)
        if value is not None:
            facts[field] = ("engine_running" if field == "rpm" else "vehicle_moving") if value > 0 else None
    hood = binary_value("hood", patch.get("hood"))
    if hood is not None:
        facts["hood"] = "hood_open" if hood else None
    if type(patch.get("program_neutral")) is bool:
        facts["neutral"] = None if patch["program_neutral"] else "program_neutral_not_set"
    readiness = patch.get("autolaunch_ready")
    if readiness in ("On", "Off") or type(readiness) is bool:
        facts["readiness"] = "remote_start_not_ready" if readiness == "Off" or readiness is False else None
    code = patch.get("autolaunch_not_ready_code")
    if code == "NotReady" or code == "":
        facts["reason"] = "remote_start_not_ready" if code else None
    return facts


def tecel_retained_stopped_for_start(state, received, now):
    """Last-known stopped evidence, not a fresh measurement or readiness grant."""
    explicit = binary_value("engine_running", state.get("engine_running"))
    rpm = number_value(state.get("rpm"), minimum=0)
    has_engine = "engine_running" in state or "engine_running" in received
    has_rpm = "rpm" in state or "rpm" in received
    if not (has_engine or has_rpm):
        return False
    if has_engine and (explicit is not False or not 0 < received.get("engine_running", 0) <= now):
        return False  # A present unknown or contradiction is not an omitted field.
    if has_rpm and (rpm != 0 or not 0 < received.get("rpm", 0) <= now):
        return False
    return tecel_retained_interlocks_ok(state)


def tecel_retained_interlocks_ok(state):
    """Check optional provider vetoes without inventing omitted engine evidence."""
    if "ignition_switch" in state and tecel_engine_running(state["ignition_switch"]) is not False:
        return False
    if "hood" in state and binary_value("hood", state["hood"]) is not False:
        return False
    if "program_neutral" in state and state["program_neutral"] is not True:
        return False
    if "connection_state" in state and state["connection_state"] not in ("Connected", "Disconnected"):
        return False
    if "speed" in state and number_value(state["speed"], minimum=0) != 0:
        return False
    return optional_value(state.get("autolaunch_not_ready_code"), "text") is None


# Only consecutive complementary events from one provider exchange may establish
# the manual receipt. This is not a telemetry freshness window.
TECEL_SPLIT_WINDOW = 5.0


@dataclass
class TecelRetainedGroup:
    watermark: datetime | None = None
    opened: float | None = None
    fields: frozenset = frozenset()

    def cancel(self):
        self.opened = None
        self.fields = frozenset()

    def collect(self, patch, exchange, now, clock, *, replay=False):
        stamped = "last_device_exchange_time" in patch
        usable = exchange is not None and 0 <= (now-exchange).total_seconds() < TECEL_PHASE_AGE
        previous = self.watermark
        if usable and (previous is None or exchange > previous):
            self.watermark = exchange
            self.cancel()
        regressed = exchange is not None and previous is not None and exchange < previous
        if (replay or regressed or (stamped and not usable)
                or not tecel_retained_interlocks_ok(patch)
                or ("autolaunch" in patch and patch["autolaunch"] != "EnabledNormalStop")
                or ("autolaunch_ready" in patch and patch["autolaunch_ready"] != "On")
                or ("engine_running" in patch and patch["engine_running"] is not False)
                or ("rpm" in patch and number_value(patch["rpm"], minimum=0) != 0)):
            self.cancel()
            return False
        if self.opened is not None and not 0 <= clock-self.opened < TECEL_SPLIT_WINDOW:
            self.cancel()
        fields = set()
        # Only the existing ordered native-phase parser may attest OFF. Never
        # borrow an earlier phase merely because an unrelated frame was read.
        if patch.get("remote_start_phase") == "off" and patch.get("remote_start") is False:
            fields.add("off")
        if patch.get("autolaunch_ready") == "On":
            fields.add("ready")
        if patch.get("engine_running") is False or number_value(patch.get("rpm"), minimum=0) == 0:
            fields.add("stopped")
        if not fields:
            return False
        if self.opened is None:
            if not usable or previous is not None and exchange <= previous:
                return False
            self.opened = clock
        self.fields = self.fields.union(fields)
        if self.fields != {"off", "ready", "stopped"}:
            return False
        self.cancel()
        return True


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
        return True if value in ("SafeGuardOn", "SafeGuardOnWithEngine") else False if value == "SafeGuardOff" else None
    if key == "alarm":
        return True if value == "On" else False if value == "Off" else None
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
