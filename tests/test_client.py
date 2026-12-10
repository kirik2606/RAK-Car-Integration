"""Synthetic session/command regressions; no external service or HA imports."""
import asyncio
import importlib
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "rak_car"

# Load the client without importing HA entry setup or installing network libs.
pkg = types.ModuleType("test_rak_car")
pkg.__path__ = [str(ROOT)]
ws = types.ModuleType("websockets")
ws.exceptions = types.SimpleNamespace(ConnectionClosed=type("ConnectionClosed", (Exception,), {}))
ws.WebSocketClientProtocol = object
req = types.ModuleType("requests")
with patch.dict(sys.modules, {"test_rak_car": pkg, "websockets": ws, "requests": req}):
    client_module = importlib.import_module("test_rak_car.client")

Client = client_module.RakCarClient


class FakeSocket:
    def __init__(self):
        self.sent = []
        self.closed = False
        self.messages = asyncio.Queue()

    async def send(self, value):
        self.sent.append(json.loads(value.rstrip("\x1e")))

    async def recv(self):
        return await self.messages.get()

    async def close(self):
        self.closed = True


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.disconnects = []
        self.c = Client("test@example.invalid", "synthetic",
                        lambda device, snapshot: self.events.append((device, snapshot)),
                        lambda: self.disconnects.append(True))
        self.ws = self.c.websocket = FakeSocket()
        self.c.devices = [{"device_id": 1}]
        self.c._session_discovered = True

    async def asyncTearDown(self):
        await self.c._disconnect()

    async def test_old_session_and_unknown_device_are_ignored(self):
        self.c._session_discovered = False
        self.c.handle_event_object([{"device_id": 1, "device_state": {"speed": 0}}])
        self.assertEqual(self.events, [])
        self.c._session_discovered = True
        self.c.handle_event_object([{"device_id": 2, "device_state": {"speed": 0}}])
        self.assertEqual(self.events, [])

    async def test_each_transition_has_separate_snapshot(self):
        for speed in (0, 25, 0):
            self.c.handle_event_object([{"device_id": 1, "device_state": {"speed": speed}}])
        self.assertEqual([data["speed"] for _, data in self.events], [0, 25, 0])

    async def test_handshake_keeps_post_handshake_records(self):
        self.ws.messages.put_nowait('{}\x1e{"type":6}\x1e')
        self.assertTrue(await self.c.receive_handshake_response())
        self.assertEqual(self.c._early_records, [{"type": 6}])

    async def test_command_single_attempt_and_disconnect(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        attempt = asyncio.create_task(self.c.send_command(1, "GuardOn"))
        await asyncio.sleep(0)
        self.assertEqual(len(self.ws.sent), 1)
        self.assertFalse(await self.c.send_command(1, "GuardOff"))
        self.assertFalse(await self.c.send_command(1, "Unexpected"))
        await self.c._disconnect()
        self.assertFalse(await attempt)
        self.assertEqual(len(self.ws.sent), 1)
        self.assertTrue(self.ws.closed)
        self.assertEqual(self.c.device_states, {})
        self.assertEqual(self.c.pending_invocations, {})
        self.assertFalse(self.c.command_available(1, "GuardOn"))

    async def test_completion_with_explicit_error_not_success(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        attempt = asyncio.create_task(self.c.send_command(1, "GuardOn"))
        await asyncio.sleep(0)
        invocation_id = self.ws.sent[-1]["invocationId"]
        await self.c._handle_record({"type": 3, "invocationId": invocation_id,
                                     "result": {"success": False}})
        self.assertFalse(await attempt)
        self.assertEqual(len(self.ws.sent), 1)

    async def test_discovery_validates_before_watch(self):
        self.c._session_discovered = False
        self.c.get_devices_invocation_id = "1"
        await self.c._handle_record({"type": 3, "invocationId": "1",
                                     "result": {"data": {"devices": [{"device_id": 1}]}}})
        self.assertTrue(self.c.devices_ready.is_set())
        self.assertEqual(self.ws.sent[-1]["target"], "WatchDevice")


if __name__ == "__main__":
    unittest.main()
