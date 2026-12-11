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
from .capabilities import COMMANDS, capability_status
from .field_inventory import FieldInventory
# Only short enum-like tokens from the known enum fields. Review before sharing.
ENUM_TOKEN = re.compile(r"[A-Za-z][A-Za-z_]{0,31}\Z")
MAX_VARIANTS = 12


class SchemaEvidence:
    def __init__(self):
        self.inventory = FieldInventory()
        self.enums = {}
        self.types = {}
        self.capability_shapes = set()
        self.capability_matches = set()
        self.watch_result = None
        self.capability_object_fields = {}
        self.capability_statuses = {}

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
            for command in sorted(COMMANDS):
                status = capability_status(value, command)
                self.capability_statuses.setdefault(command, set()).add(status)
                if status == "allowed":
                    self.capability_matches.add(command)
            if isinstance(value, dict):
                for key, item in list(value.items())[:32]:
                    # Only known command labels and field names, otherwise shape.
                    safe_key = key if key in COMMANDS or key in {
                        "enabled", "allowed", "available", "supported", "name", "command", "id",
                        "guard_on", "guard_off", "autolaunch_on", "autolaunch_off"
                    } else "<other_key>"
                    variants = self.capability_object_fields.setdefault(safe_key, set())
                    variants.add(self.shape(item))
                    if key in COMMANDS and type(item) is bool:
                        variants.add("explicit_true" if item else "explicit_false")
                    if isinstance(item, dict):
                        for flag in ("enabled", "allowed", "available", "supported", "name", "command", "id"):
                            if flag in item:
                                v = item[flag]
                                variants.add(flag + ":" + self.shape(v))
                                if type(v) is bool:
                                    variants.add(flag + ":" + ("true" if v else "false"))
                                if isinstance(v, str) and v in COMMANDS:
                                    variants.add(flag + ":" + v)
            if isinstance(value, list):
                self.capability_shapes.update("array:" + self.shape(item) for item in value)
                self.capability_matches.update(item for item in value
                                               if isinstance(item, str) and item in COMMANDS)

    def report(self):
        return {
            "field_inventory": self.inventory.report(),
            "enum_candidates": {k: sorted(v) for k, v in sorted(self.enums.items())},
            "field_types": {k: sorted(v) for k, v in sorted(self.types.items())},
            "capability_shapes": sorted(self.capability_shapes),
            "known_capability_matches": sorted(self.capability_matches),
            "watch_result_type": self.watch_result,
            "capability_object_fields": {k: sorted(v) for k, v in sorted(self.capability_object_fields.items())},
            "capability_statuses": {k: sorted(v) for k, v in sorted(self.capability_statuses.items())},
        }
