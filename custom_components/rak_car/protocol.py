"""Bounded SignalR JSON record parser, independent of HA and transport."""
import json


class ProtocolError(ValueError):
    """Malformed or oversized protocol stream."""


class RecordParser:
    """Preserve records across chunks, including handshake plus data."""

    def __init__(self, limit=1024 * 1024):
        self._buffer = ""
        self._limit = limit

    def feed(self, message):
        if isinstance(message, bytes):
            try:
                message = message.decode("utf-8")
            except UnicodeError as exc:
                raise ProtocolError("Invalid UTF-8") from exc
        if not isinstance(message, str):
            raise ProtocolError("Invalid message type")
        if len(self._buffer) + len(message) > self._limit:
            raise ProtocolError("Record buffer limit")
        parts = (self._buffer + message).split("\x1e")
        self._buffer = parts.pop()
        records = []
        for part in parts:
            if not part:
                continue
            try:
                value = json.loads(part)
            except (ValueError, RecursionError) as exc:
                raise ProtocolError("Invalid JSON record") from exc
            if not isinstance(value, dict):
                raise ProtocolError("Expected object")
            records.append(value)
        return records
