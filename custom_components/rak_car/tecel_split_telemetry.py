"""Projection of limited, causally ordered Tecel status fragments; never command evidence."""
from .optional_telemetry import OPTIONAL_TELEMETRY
from .event_log import STATE_VALUES
from .schema_evidence import ENUM_FIELDS, NUMERIC_FIELDS
from .state_model import (MERGE_OBJECTS, TECEL_PHASE_AGE, tecel_engine_running,
                          remote_start_whole, number_value, optional_value, binary_value,
                          tecel_manual_start_veto_updates)

# Only read-side protocol fields. Never project rights, account metadata,
# unknown JSON, entity identities or provider-supplied normalized command proof.
KINDS = {item[1]: item[2] for item in OPTIONAL_TELEMETRY.values()}
NUMERIC = NUMERIC_FIELDS | {"fuel_percent", "gsm_level_sim2", "balance_sim2.value"}
TEXT = {"sim_1_vendor", "sim_2_vendor", "balance.currency", "balance_sim2.currency",
        "driver_seat_heating_state", "front_pass_seat_heating_state",
        "rear_left_seat_heating_state", "rear_right_seat_heating_state",
        "front_window_heating_state", "rear_window_heating_state",
        "mirror_heating_state", "wheel_heating_state"}
BOOL = {"doors", "siren", "program_neutral", "connected", "sim_2_is_plugged", "is_dual_sim"}
FIELDS = frozenset(KINDS) | ENUM_FIELDS | NUMERIC | TEXT | BOOL
PHASE = {"EnabledStarted": "on", "EnabledNormalStop": "off", "EnabledStarting": "starting"}
SESSION = {"autolaunch", "autolaunch_remaining_time", "autolaunch_ready", "connection_state",
           "connected", "ignition_switch", "rpm", "speed", "hood", "program_neutral"}


# Only explicit unset markers, never arbitrary strings/numbers, invalidate a
# field. Bad payloads are not observations and must not advance its watermark.
_UNSET = {"unknown", "none", "null", "unavailable", "unrecognized",
          "unsupported", "notsupported", "notavailable", "notinstalled"}
_LIMITS = {"geo.lat": (-90, 90), "geo.lon": (-180, 180), "fuel_percent": (0, 100),
           "speed": (0,None), "rpm": (0,None), "accum_voltage": (0,None),
           "fuel_level": (0,None), "geo_ext.gnss_speed": (0,None), "gsm_level": (0,10),
           "route": (0,None), "geo_ext.gnss_sat_used": (0,None), "geo_ext.gnss_azimuth": (0,360)}


def known_value(key, value):
    if value is None:
        return True  # Explicit tombstone; omission is handled by the iterator.
    if isinstance(value, str) and value.lower() in _UNSET:
        return True
    if key == "autolaunch_not_ready_code" and value == "":
        return True  # Explicit empty diagnostic clears this code; not unknown readiness.
    if key == "autolaunch":
        # Preserve provider-specific raw enum tokens; only PHASE may prove a session.
        return (type(value) is str and 0 < len(value) <= 80 and value.isascii()
                and value.replace("_","").isalnum())
    if key == "guard":
        return isinstance(value, str) and value in STATE_VALUES["guard"]
    if key == "autolaunch_remaining_time":
        return remote_start_whole(value, 1440) is not None
    if key == "autolaunch_ready" and type(value) is bool:
        return True
    if key in BOOL:
        return type(value) is bool
    if key in ENUM_FIELDS:
        if key == "ignition_switch":
            # ACC and other structured provider tokens are reportable; only the
            # engine decoder may interpret them as physical engine ON/OFF.
            return type(value) is str and 0 < len(value) <= 80 and value.isascii() and value.isalnum()
        if key == "alarm":
            return value in ("On", "Off")
        if key == "geo.gps_state":
            return type(value) is str and 0 < len(value) <= 80 and value.isascii() and value.isalnum()
        return binary_value(key, value) is not None
    if key in KINDS:
        return optional_value(value, KINDS[key]) is not None
    if key in TEXT:
        return optional_value(value, "text") is not None
    if key in NUMERIC:
        return number_value(value, *_LIMITS.get(key, ())) is not None
    return False


def members(patch):
    for key, value in patch.items():
        if key in MERGE_OBJECTS:
            if isinstance(value, dict):
                for sub, field in value.items():
                    path = f"{key}.{sub}"
                    if path in FIELDS:
                        yield path, field
            elif value is None:
                for path in FIELDS:
                    if path.startswith(key + "."):
                        yield path, None
        elif key in FIELDS:
            yield key, value


def put(mapping, path, value):
    key, dot, sub = path.partition(".")
    if dot:
        current = mapping.get(key)
        mapping[key] = {**(current if isinstance(current, dict) else {}), sub: value}
    else:
        mapping[key] = value


class SplitTelemetry:
    def __init__(self):
        self.clocks = {}
        self.values = {}
        self.provenance = {}  # path -> (packet ordering UTC or None, actual local receipt UTC)
        self.late = {}
        self.historical = set()

    def live(self, patch, stamp, now, replay):
        """Filter independently: equal packet/replayed cache must not rewind a field.

        Return only accepted values to the normal snapshot/observation path. An
        unstamped cache may fill unseen fields, but cannot supersede a dated sample.
        """
        result = dict(patch)
        for key in MERGE_OBJECTS:
            if isinstance(result.get(key), dict):
                result[key] = dict(result[key])
        for key in MERGE_OBJECTS.intersection(patch):
            if patch[key] is not None and not isinstance(patch[key], dict):
                result.pop(key, None)  # A malformed parent cannot erase valid children.
        # For a parent tombstone some children can be newer than the
        # deletion. Keep them; invalidate only the others, by path.
        omitted = set()
        cleared = {}
        for path, value in members(patch):
            before = self.clocks.get(path)
            rejected = before is not None and (
                stamp is not None and stamp <= before or
                stamp is None and replay and self.provenance.get(path, (before,))[0] is not None)
            malformed = not known_value(path, value)
            duplicate = (stamp is None and replay and path in self.provenance
                         and type(self.values[path]) is type(value) and self.values[path] == value)
            k, dot, sub = path.partition(".")
            if rejected or malformed or duplicate:
                if dot and patch.get(k) is None:
                    omitted.add(k)
                elif dot and isinstance(result.get(k), dict):
                    result[k].pop(sub, None)
                    if not result[k]:
                        result.pop(k)
                elif not dot:
                    result.pop(k, None)
                continue
            if dot and patch.get(k) is None:
                cleared.setdefault(k, {})[sub] = None
            self.values[path] = value
            if stamp is None and replay:
                # Not an ordering fence against the first dated packet.
                self.provenance[path] = (None, now)
            else:
                self.clocks[path] = stamp or now
                self.provenance[path] = (stamp, now)
            self.late.pop(path, None)
            self.historical.discard(path)
        for k in omitted:
            if k in cleared:
                result[k] = cleared[k]
            else:
                result.pop(k, None)
        return result

    def recover(self, patch, stamp, now, received):
        age = (now - stamp).total_seconds()
        if age < 0:
            return False
        changed = False
        for key, value in members(patch):
            before = self.clocks.get(key)
            if before is not None and stamp <= before:
                continue
            if not known_value(key, value):
                continue
            if key in SESSION and age >= TECEL_PHASE_AGE:
                self.historical.add(key)
            else:
                self.historical.discard(key)
            self.clocks[key] = stamp
            self.values[key] = value
            self.provenance[key] = (stamp, now)
            self.late[key] = (value, stamp, received - age)
            changed = True
        return changed

    def remove_sim2(self, stamp):
        for path in FIELDS:
            if path in ("sim_2_vendor", "gsm_level_sim2") or path.startswith("balance_sim2."):
                self.late.pop(path, None)
                self.values.pop(path, None)
                self.provenance.pop(path, None)
                self.clocks[path] = max(stamp, self.clocks.get(path, stamp))

    def display_fields(self):
        for key, (value, stamp, effective) in self.late.items():
            yield key, value, stamp, effective
            if key == "ignition_switch":
                yield "engine_running", tecel_engine_running(value), stamp, effective
            if key == "autolaunch":
                phase = None if key in self.historical else PHASE.get(value)
                yield "remote_start_phase", phase, stamp, effective
                yield "remote_start", {"on": True, "off": False}.get(phase), stamp, effective

    def projection(self, snapshot):
        if not self.late:
            return snapshot
        result = dict(snapshot)
        for path, value, _, _ in self.display_fields():
            put(result, path, value)
        if result.get("sim_2_is_plugged") is False or result.get("is_dual_sim") is False:
            for k in ("sim_2_vendor", "balance_sim2", "gsm_level_sim2"):
                result.pop(k, None)
        return result

    def contradiction(self, command):
        """Only explicit contrary evidence may add a veto. Late reports cannot grant."""
        def value(key):
            return None if key in self.historical else self.late.get(key, (None,))[0]
        phase = value("autolaunch")
        if command == "AutolaunchOn":
            for veto in tecel_manual_start_veto_updates(
                    {k: v[0] for k, v in self.late.items() if k not in self.historical and k in {"hood", "program_neutral", "autolaunch_ready", "autolaunch_not_ready_code"}}).values():
                if veto:
                    return veto
            if phase in ("EnabledStarted", "EnabledStarting"):
                return "remote_start_not_inactive"
            if tecel_engine_running(value("ignition_switch")) is True or (number_value(value("rpm"), minimum=0) or 0) > 0:
                return "engine_running"
            if (number_value(value("speed"), minimum=0) or 0) > 0:
                return "vehicle_moving"
        if command in ("AutolaunchOff", "AutolaunchExtend") and phase == "EnabledNormalStop":
            return "remote_start_unconfirmed"
        if command == "AutolaunchExtend" and remote_start_whole(value("autolaunch_remaining_time"), 1440) == 0:
            return "remote_start_unconfirmed"
        return None
