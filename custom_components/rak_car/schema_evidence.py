"""Bounded, redacted schema observations for owner-approved read-only validation."""
import re

ENUM_FIELDS = frozenset({
    "connection_state", "guard", "alarm", "ignition_switch", "parking_brake",
    "driver_door", "front_pass_door", "rear_left_door", "rear_right_door",
    "trunk", "hood", "central_lock", "geo.gps_state",
})
NUMERIC_FIELDS = frozenset({
    "speed", "rpm", "accum_voltage", "fuel_level", "inside_temp", "outside_temp",
    "engine_temp", "gsm_level", "route", "geo.lat", "geo.lon",
    "geo_ext.gnss_speed", "geo_ext.gnss_height", "geo_ext.gnss_sat_used",
    "geo_ext.gnss_azimuth", "balance.value",
})
COMMANDS = frozenset({"GuardOn", "GuardOff", "AutolaunchOn", "AutolaunchOff"})
# Only short enum-like tokens from the known enum fields. Review before sharing.
ENUM_TOKEN = re.compile(r"[A-Za-z][A-Za-z_]{0,31}\Z")
MAX_VARIANTS = 12


class SchemaEvidence:
    def __init__(self):
        self.enums = {}
        self.types = {}
        self.capability_shapes = set()
        self.capability_matches = set()
        self.watch_result = None

    @staticmethod
    def shape(value):
        return {str: "string", bool: "boolean", int: "integer", float: "number",
                list: "array", dict: "object", type(None): "null"}.get(type(value), "other")

    def observe_patch(self, patch):
        for path in ENUM_FIELDS | NUMERIC_FIELDS:
            key, _, sub = path.partition(".")
            if key not in patch:
                continue
            value = patch[key]
            if sub:
                if not isinstance(value, dict) or sub not in value:
                    continue
                value = value[sub]
            self.types.setdefault(path, set()).add(self.shape(value))
            if path in ENUM_FIELDS:
                candidates = self.enums.setdefault(path, set())
                if len(candidates) < MAX_VARIANTS:
                    candidates.add(value if isinstance(value, str) and ENUM_TOKEN.fullmatch(value)
                                   else "<redacted>")

    def observe_devices(self, devices):
        for device in devices:
            if "possible_commands" not in device:
                self.capability_shapes.add("absent")
                continue
            value = device["possible_commands"]
            self.capability_shapes.add(self.shape(value))
            if isinstance(value, list):
                self.capability_shapes.update("array:" + self.shape(item) for item in value)
                self.capability_matches.update(item for item in value
                                               if isinstance(item, str) and item in COMMANDS)

    def report(self):
        return {
            "enum_candidates": {k: sorted(v) for k, v in sorted(self.enums.items())},
            "field_types": {k: sorted(v) for k, v in sorted(self.types.items())},
            "capability_shapes": sorted(self.capability_shapes),
            "known_capability_matches": sorted(self.capability_matches),
            "watch_result_type": self.watch_result,
        }
