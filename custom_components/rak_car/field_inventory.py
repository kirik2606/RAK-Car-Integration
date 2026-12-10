"""Bounded structural inventory of ordinary cloud responses; no raw values."""
import re

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,47}\Z")
_DIGITS = re.compile(r"\d{4,}")
_OPAQUE = frozenset({"custom_fields", "registrations", "users", "accounts", "contacts",
                     "tokens", "credentials", "headers", "authorization", "password",
                     "token", "session_id", "access_token", "device_ids"})
_SOURCES = frozenset({"event", "discovery_result", "watch_result", "command_result"})
_MAX_PATHS = 2048
_MAX_DEPTH = 8
_MAX_ITEMS = 32
_MAX_NODES = 4096


def kind(value):
    return {str: "string", bool: "boolean", int: "integer", float: "number",
            list: "array", dict: "object", type(None): "null"}.get(type(value), "other")


class FieldInventory:
    def __init__(self):
        self.paths = {}
        self.truncated = False
        self.observations = {source: 0 for source in sorted(_SOURCES)}

    def observe(self, source, value):
        if source not in _SOURCES:
            return
        self.observations[source] += 1
        visited = 0

        def walk(path, item, depth, opaque=False):
            nonlocal visited
            visited += 1
            if visited > _MAX_NODES:
                self.truncated = True
                return
            if path not in self.paths:
                if len(self.paths) >= _MAX_PATHS:
                    self.truncated = True
                    return
                self.paths[path] = {"types": set(), "seen": 0}
            entry = self.paths[path]
            entry["types"].add(kind(item))
            entry["seen"] += 1
            if opaque:
                entry["opaque"] = True
                return
            if depth >= _MAX_DEPTH:
                if isinstance(item, (dict, list)) and item:
                    self.truncated = True
                return
            if isinstance(item, dict):
                for index, (key, child) in enumerate(item.items()):
                    if index >= _MAX_ITEMS * 16 or visited >= _MAX_NODES:
                        self.truncated = True
                        break
                    safe = isinstance(key, str) and _KEY.fullmatch(key) and not _DIGITS.search(key)
                    label = key if safe else "<redacted_key>"
                    walk(path + "." + label, child, depth + 1,
                         not safe or label.lower() in _OPAQUE)
            elif isinstance(item, list):
                if len(item) > _MAX_ITEMS:
                    self.truncated = True
                for child in item[:_MAX_ITEMS]:
                    walk(path + "[]", child, depth + 1)

        walk(source, value, 0)

    def report(self):
        return {
            "observations": dict(self.observations),
            "truncated": self.truncated,
            "paths": {path: {**entry, "types": sorted(entry["types"])}
                      for path, entry in sorted(self.paths.items())},
        }
