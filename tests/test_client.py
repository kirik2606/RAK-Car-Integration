"""Synthetic session/command regressions; no external service or HA imports."""
import asyncio
import importlib
import json
from pathlib import Path
import sys
import types
import unittest
from datetime import datetime, timezone
from time import monotonic
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "rak_car"

# Load the client without importing HA entry setup or installing network libs.
pkg = types.ModuleType("test_rak_car")
pkg.__path__ = [str(ROOT)]
ws = types.ModuleType("websockets")
wse = types.ModuleType("websockets.exceptions")
wse.ConnectionClosed = type("ConnectionClosed", (Exception,), {})
aio = types.ModuleType("aiohttp")
with patch.dict(sys.modules, {"test_rak_car": pkg, "websockets": ws, "websockets.exceptions": wse, "aiohttp": aio}):
    client_module = importlib.import_module("test_rak_car.client")
    transport_module = importlib.import_module("test_rak_car.http_transport")
    state_model = importlib.import_module("test_rak_car.state_model")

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
                        lambda: self.disconnects.append(True), allow_commands=True)
        self.ws = self.c.websocket = FakeSocket()
        self.c.devices = [{"device_id": 1, "possible_commands": ["GuardOn", "GuardOff"]}]
        self.c._session_discovered = True
        self.c.watch_confirmed = True

    async def asyncTearDown(self):
        await self.c._disconnect()

    async def test_assigned_tecel_hub_and_client_metadata(self):
        metadata = {"AppName": "RAK Car Integration", "AppVersion": "2.0.1-rc.1",
                    "UniqueId": "0123456789abcdef0123456789abcdef", "OsVersion": "Linux synthetic"}
        client = Client("test@example.invalid", "synthetic", lambda *_: None,
                        client_data=metadata)
        client.auth_token = "synthetic"
        self.assertEqual(client.passport_base, "https://services.tecel.ru/prod/passport")
        self.assertEqual(client.passport_url, client.passport_base + "/api")
        self.assertEqual(client.hub_url, "https://services.tecel.ru/prod/das/Control")
        self.assertEqual(client.ws_url, "wss://services.tecel.ru/prod/das/Control")
        payload = client._create_auth_payload()
        self.assertEqual(payload["Type"], 23752416)
        self.assertEqual(payload["ClientData"], metadata)
        self.assertEqual(json.loads(client._get_headers()["authorization"][7:]), payload)
        self.assertEqual(client._get_headers()["user-agent"], "RAK-Car-Integration/2.0.1-rc.1")
        self.assertNotIn("Monitoring Web", json.dumps(payload))
        self.assertNotIn("AppHost", payload["ClientData"])

    async def test_native_websocket_upgrade_uses_control_hub(self):
        client = self.c
        client.auth_token = "synthetic-token"
        calls = []
        async def negotiate(method, url, **kwargs):
            calls.append((method, url, kwargs["headers"]))
            return {"connectionToken": "synthetic-connection"}, {}
        async def connect(url, origin, *, headers):
            calls.append(("websocket", url, headers))
            self.assertEqual(origin, "https://services.tecel.ru")
            return self.ws
        client.http.request = negotiate
        client.http.connect = connect
        self.assertTrue(await client.connect_websocket())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], "https://services.tecel.ru/prod/das/Control/negotiate?negotiateVersion=1")
        self.assertEqual(calls[1][1], "wss://services.tecel.ru/prod/das/Control?id=synthetic-connection")
        self.assertEqual(calls[0][2], calls[1][2])
        self.assertEqual(json.loads(calls[0][2]["authorization"][7:])["Type"], 23752416)
        self.assertNotIn("synthetic-token", calls[1][1])

    async def test_upgrade_refusal_does_not_change_transport_or_identity(self):
        client = self.c
        client.auth_token = "synthetic-token"
        calls = []
        async def denied(url, origin, *, headers):
            calls.append((url, headers))
            raise transport_module.AccessDenied("Cloud refused access", status=403)
        async def negotiate(*args, **kwargs):
            return {"connectionToken": "synthetic-connection"}, {}
        client.http.request = negotiate
        client.http.connect = denied
        with self.assertRaises(transport_module.AccessDenied):
            await client.connect_websocket()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], client.ws_url + "?id=synthetic-connection")
        self.assertEqual(client.auth_token, "synthetic-token")

    async def test_safe_cloud_error_detail(self):
        module = transport_module
        with self.assertRaises(module.CloudError) as error:
            module.check_status(404, {})
        self.assertEqual(error.exception.safe_detail(), "Unexpected cloud HTTP status; HTTP 404")
        self.assertEqual(module.CloudError("secret-token private response").safe_detail(),
                         "Cloud error detail omitted")
        with self.assertRaises(module.AccessDenied) as denied:
            module.check_status(403, {})
        self.assertEqual(denied.exception.status, 403)

    async def test_manual_attempt_after_session_close_is_single_attempt(self):
        self.c.device_states = {1: {"connection_state": "Disconnected"}}
        self.assertTrue(self.c.command_available(1, "GuardOn"))
        self.assertTrue(self.c.manual_command_available(1, "GuardOn"))
        attempt = asyncio.create_task(self.c.send_manual_command(1, "GuardOn"))
        await asyncio.sleep(0)
        self.assertEqual(len(self.ws.sent), 1)
        self.assertFalse(await self.c.send_manual_command(1, "GuardOff"))
        invocation = self.ws.sent[-1]["invocationId"]
        self.c.pending_invocations[invocation].set_result({"acknowledged": True})
        self.assertTrue(await attempt)
        self.assertEqual(len(self.ws.sent), 1)
        self.c.device_states[1]["connection_state"] = "ConnectFailed"
        self.assertTrue(self.c.manual_command_available(1, "GuardOn"))
        self.c.device_states[1]["connection_state"] = "Disconnected"
        self.c.devices[0]["possible_commands"] = {"GuardOn": False}
        self.assertFalse(self.c.manual_command_available(1, "GuardOn"))
        self.c.devices[0]["possible_commands"] = ["GuardOn"]
        self.c.access_denied = True
        self.assertFalse(self.c.manual_command_available(1, "GuardOn"))

    async def test_explicit_control_permission_denial_and_reason(self):
        self.c.device_states = {1: {"connection_state": "Disconnected", "connected": True}}
        self.c.devices[0]["permissions"] = {"Control": False}
        self.assertFalse(self.c.manual_command_available(1, "GuardOn"))
        self.assertFalse(await self.c.send_manual_command(1, "GuardOn"))
        self.assertEqual(self.ws.sent, [])
        self.assertEqual(self.c.event_log.report()[-1]["reason"], "control_denied")
        self.c.devices[0]["permissions"]["Control"] = True
        self.assertTrue(self.c.manual_command_available(1, "GuardOn"))
        self.assertTrue(self.c.command_available(1, "GuardOn"))
        for state in ("ConnectFailed", "WaitingForConnect", "Disconnected", None, "unknown"):
            self.c.device_states[1]["connection_state"] = state
            self.assertTrue(self.c.manual_command_available(1, "GuardOn"))
            self.assertTrue(self.c.command_available(1, "GuardOn"))
        self.assertFalse(self.c.manual_command_available(2, "GuardOn"))
        self.c.watch_confirmed = False
        self.assertFalse(self.c.manual_command_available(1, "GuardOn"))

    async def test_ordinary_and_explicit_command_without_vehicle_session_state(self):
        for state in ("ConnectFailed", "WaitingForConnect", "Disconnected", None):
            self.c.device_states = {1: {"connection_state": state}}
            attempt = asyncio.create_task(self.c.send_command(1, "GuardOn"))
            await asyncio.sleep(0)
            invocation = self.ws.sent[-1]["invocationId"]
            self.c.pending_invocations[invocation].set_result({"acknowledged": True})
            self.assertTrue(await attempt)
        self.assertEqual(len(self.ws.sent), 4)
        self.assertTrue(self.c.command_available(1, "GuardOn"))

    async def test_connection_diagnostics_only_log_changes(self):
        for value in (True, True, False, "private-value"):
            self.c.handle_event_object([{"device_id": 1, "device_state": {"connected": value}}])
        states = [item["state"] for item in self.c.event_log.report()
                  if item.get("field") == "connected"]
        self.assertEqual(states, ["true", "false", "<unknown>"])

    async def test_provider_notices_do_not_resolve_an_attempt_or_fake_state(self):
        waiter = asyncio.get_running_loop().create_future()
        self.c.pending_invocations["example"] = waiter
        for device in (99, 1):
            self.c.handle_event_object([{"device_id": device, "command_state": {"command": "GuardOn", "text": "PRIVATE"},
                                         "command_completion": {"command": "GuardOn", "result": "completed"}}])
        self.assertFalse(waiter.done())
        self.assertEqual(self.events, [])
        self.assertEqual(self.c.device_states, {})
        safe = self.c.event_log.report()
        self.assertEqual([e["event"] for e in safe], ["provider_command_completed", "provider_command_event"])
        self.assertNotIn("PRIVATE", str(safe))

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
        self.c.field_observed_at = {1: {"connection_state": datetime.now(timezone.utc)}}
        self.c.field_observed_monotonic = {1: {"connection_state": monotonic()}}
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

    async def test_post_command_read_is_only_for_selected_car_and_never_replays_command(self):
        self.c.devices.append({"device_id": 2})
        self.c._command_refresh_targets[1] = ("GuardOn", monotonic())
        async def no_wait(_):
            return
        with patch.object(client_module.asyncio, "sleep", no_wait):
            await self.c._refresh_after_command(self.ws)
        # An omitted keep_offline is not explicitly an economical subscription;
        # never rely on a later Watch call to reverse an earlier active mode.
        self.assertEqual([(frame["target"], frame["arguments"]) for frame in self.ws.sent],
                         [("RequestCachedState", [{"device_id": 1}])])
        await self.c._handle_record({"type": 3, "invocationId": self.ws.sent[0]["invocationId"],
                                     "result": {"success": False}})
        self.assertTrue(self.c.watch_confirmed)
        self.assertEqual(self.events, [])

    async def test_post_command_watch_keeps_observing_two_cars_without_late_restore(self):
        self.c.devices.append({"device_id": 2})
        self.c._command_refresh_targets[1] = ("GuardOn", monotonic())
        self.c._command_refresh_targets[2] = ("GuardOff", monotonic())
        async def advance(_):
            if self.ws.sent:  # Existing receive path remains live during the 20s window.
                for device, speed in ((1, 0), (2, 20)):
                    self.c.handle_event_object([{"device_id": device, "device_state": {"speed": speed}}])
        with patch.object(client_module.asyncio, "sleep", advance):
            await self.c._refresh_after_command(self.ws)
        self.assertEqual([(id_, state["speed"]) for id_, state in self.events], [(1, 0), (2, 20)])
        self.assertEqual([(frame["target"], frame["arguments"]) for frame in self.ws.sent],
                         [("RequestCachedState", [{"device_id": d}]) for d in (1, 2)])

    async def test_tecel_engine_event_is_independent_of_old_rpm(self):
        self.c.handle_event_object([{"device_id": 1, "device_state": {"rpm": 0, "ignition_switch": "EngineOffNoKey"}}])
        old_rpm = self.c.field_observed_monotonic[1]["rpm"]
        self.c.handle_event_object([{"device_id": 1, "device_state": {"ignition_switch": "EngineStarted"}}])
        self.assertIs(self.events[-1][1]["engine_running"], True)
        self.assertEqual(self.events[-1][1]["rpm"], 0)
        self.assertEqual(self.c.field_observed_monotonic[1]["rpm"], old_rpm)
        self.c.handle_event_object([{"device_id": 1, "device_state": {"ignition_switch": "ACC"}}])
        self.assertIsNone(self.events[-1][1]["engine_running"])
        self.c.handle_event_object([{"device_id": 1, "device_state": {"ignition_switch": "EngineOffNoKey"}}])
        self.assertIs(self.events[-1][1]["engine_running"], False)

    async def test_extra_actions_require_explicit_native_capability(self):
        self.c.devices[0]["possible_commands"] = ["AutolaunchProlongate", "ParkingSearchOn"]
        self.assertTrue(self.c.supports_command(1, "AutolaunchExtend"))
        self.assertTrue(self.c.additional_command_ready(1, "SearchOn"))
        self.assertFalse(self.c.command_available(1, "TrunkClose"))
        attempt = asyncio.create_task(self.c.send_command(1, "SearchOn"))
        await asyncio.sleep(0)
        self.assertEqual(self.ws.sent[-1]["target"], "ParkingSearchOn")
        self.assertEqual(self.ws.sent[-1]["arguments"], [{"device_id": 1}])
        await self.c._handle_record({"type": 3, "invocationId": self.ws.sent[-1]["invocationId"]})
        self.assertTrue(await attempt)
        self.c.devices[0]["possible_commands"] = {"trunkOpen": True, "trunkClose": False,
                                                   "autolaunchProlongate": True}
        self.assertTrue(self.c.command_available(1, "SearchOn"))
        self.assertTrue(self.c.command_available(1, "SearchOff"))
        self.assertTrue(self.c.command_available(1, "TrunkOpen"))
        self.assertFalse(self.c.command_available(1, "TrunkClose"))
        self.assertTrue(self.c.command_available(1, "AutolaunchExtend"))
        self.c.devices[0]["possible_commands"]["parkingSearchOn"] = False
        self.assertFalse(self.c.command_available(1, "SearchOn"))
        self.c.devices[0]["possible_commands"]["TrunkOpen"] = False
        self.assertFalse(self.c.command_available(1, "TrunkOpen"))
        self.c.devices[0]["permissions"] = {"Control": False}
        self.assertFalse(self.c.supports_command(1, "SearchOff"))
        self.assertFalse(self.c.command_available(1, "SearchOff"))

    async def test_completion_with_explicit_error_not_success(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        self.c.field_observed_at = {1: {"connection_state": datetime.now(timezone.utc)}}
        self.c.field_observed_monotonic = {1: {"connection_state": monotonic()}}
        attempt = asyncio.create_task(self.c.send_command(1, "GuardOn"))
        await asyncio.sleep(0)
        invocation_id = self.ws.sent[-1]["invocationId"]
        await self.c._handle_record({"type": 3, "invocationId": invocation_id,
                                     "result": {"success": False}})
        self.assertFalse(await attempt)
        self.assertEqual(len(self.ws.sent), 1)

    async def test_discovery_uses_stable_ids_and_low_energy_watch_mode(self):
        self.c._session_discovered = False
        self.c.watch_confirmed = False
        self.c.get_devices_invocation_id = "1"
        # Duplicate display names must remain distinct; device_id is the identity.
        devices = [{"device_id": 101, "name": "Same name"},
                   {"device_id": 202, "name": "Same name"}]
        await self.c._handle_record({"type": 3, "invocationId": "1",
                                     "result": {"data": {"devices": devices}}})
        self.assertFalse(self.c.devices_ready.is_set())
        request = self.ws.sent[-1]
        self.assertEqual(request["target"], "WatchDevice")
        self.assertEqual(request["arguments"], [{
            "device_ids": [101, 202],
            "keep_offline": True,
        }])
        await self.c._handle_record({"type": 3, "invocationId": self.c.watch_invocation_id})
        self.assertTrue(self.c.devices_ready.is_set())
        self.assertTrue(self.c.watch_confirmed)

    async def test_bare_completion_is_acknowledged_not_command_acceptance(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        self.c.field_observed_at = {1: {"connection_state": datetime.now(timezone.utc)}}
        self.c.field_observed_monotonic = {1: {"connection_state": monotonic()}}
        attempt = asyncio.create_task(self.c.send_command(1, "GuardOn"))
        await asyncio.sleep(0)
        invocation_id = self.ws.sent[-1]["invocationId"]
        await self.c._handle_record({"type": 3, "invocationId": invocation_id})
        self.assertTrue(await attempt)
        self.assertEqual(self.c.command_acknowledged, 1)
        self.assertEqual(self.c.command_completed, 0)
        self.assertEqual(self.c.command_unknown, 0)
        self.assertEqual(len(self.ws.sent), 1)

    async def test_object_completion_restores_original_button_contract(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        attempt = asyncio.create_task(self.c.send_command(1, "GuardOff"))
        await asyncio.sleep(0)
        await self.c._handle_record({"type": 3, "invocationId": self.ws.sent[-1]["invocationId"],
                                     "result": {"code": 0, "data": {"private": "token@private.invalid"}}})
        self.assertTrue(await attempt)
        self.assertEqual(self.c.command_acknowledged, 1)
        self.assertEqual(self.c.command_completed, 0)
        report = self.c.command_response_shapes["GuardOff"]
        self.assertEqual(report["fields"]["code"]["value"], 0)
        self.assertNotIn("token@", repr(report))
        self.assertNotIn("private", repr(report))
        self.assertEqual(len(self.ws.sent), 1)

    async def test_explicit_acceptance_is_not_physical_confirmation(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        self.c.field_observed_at = {1: {"connection_state": datetime.now(timezone.utc)}}
        self.c.field_observed_monotonic = {1: {"connection_state": monotonic()}}
        attempt = asyncio.create_task(self.c.send_command(1, "GuardOn"))
        await asyncio.sleep(0)
        invocation_id = self.ws.sent[-1]["invocationId"]
        await self.c._handle_record({"type": 3, "invocationId": invocation_id, "result": {"success": True}})
        self.assertTrue(await attempt)
        self.assertEqual(self.c.command_completed, 1)
        self.assertEqual(len(self.events), 0)

    async def test_provider_http_policy(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("policy_http", ROOT / "http_transport.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"aiohttp": aio}):
            spec.loader.exec_module(module)
        with self.assertRaises(module.AccessDenied):
            module.check_status(403, {})
        with self.assertRaises(module.TokenRejected):
            module.check_status(401, {})
        with self.assertRaises(module.CloudError) as error:
            module.check_status(429, {"Retry-After": "180"})
        self.assertEqual(error.exception.retry_after, 180)
        with self.assertRaises(module.CloudError) as error:
            module.check_status(429, {})
        self.assertEqual(error.exception.retry_after, 60)
        with self.assertRaises(module.CloudError):
            module.require_cooldown_complete()

    async def test_provider_retry_after_does_not_block_independent_cloud(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("isolated_policy_http", ROOT / "http_transport.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"aiohttp": aio}):
            spec.loader.exec_module(module)

        class Response:
            def __init__(self, status=200, **headers):
                self.status, self.headers, self.content = status, headers, self

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            async def iter_chunked(self, _):
                yield b'{"ok":true}'

        calls = []

        def request(method, url, **kwargs):
            calls.append(url)
            return Response(429, **{"Retry-After": "180"}) if len(calls) == 1 else Response()

        session = types.SimpleNamespace(request=request)
        with patch.object(aio, "ClientTimeout", create=True), patch.object(aio, "ClientError", OSError, create=True):
            with self.assertRaises(module.CloudError) as refused:
                await module.CloudHTTP(session).request("GET", "https://id.starline.ru/synthetic")
            self.assertEqual(refused.exception.retry_after, 180)
            with self.assertRaises(module.CloudError) as same_provider:
                await module.CloudHTTP(session).request("GET", "https://developer.starline.ru/synthetic")
            self.assertGreater(same_provider.exception.retry_after, 179)
            data, _ = await module.CloudHTTP(session).request("GET", "https://services.tecel.ru/synthetic")
            self.assertEqual(data, {"ok": True})
        self.assertEqual(len(calls), 2)

    async def test_read_only_blocks_even_supported_command(self):
        self.c.allow_commands = False
        self.c.device_states = {1: {"connection_state": "Connected"}}
        self.c.field_observed_monotonic = {1: {"connection_state": monotonic()}}
        self.assertFalse(await self.c.send_command(1, "GuardOn"))
        self.assertEqual(self.ws.sent, [])

    async def test_schema_evidence_never_records_identifiers_or_numeric_values(self):
        self.c.handle_event_object([{"device_id": 1, "device_state": {
            "connection_state": "Connected", "guard": "SafeGuardOff",
            "speed": 123.456, "geo": {"lat": 51.123456}, "serial_no": "sensitive123",
            "alarm": "secret@example.invalid"}}])
        report = self.c.schema_evidence.report()
        self.assertEqual(report["enum_candidates"]["alarm"], ["<redacted>"])
        self.assertEqual(report["field_types"]["speed"], ["number"])
        for secret in ("123.456", "51.123456", "sensitive123", "secret@example"):
            self.assertNotIn(secret, repr(report))

    async def test_downloadable_event_journal_is_bounded_and_redacted(self):
        self.c.event_log.add("command_sent", command="GuardOn", stage="receive")
        self.c.event_log.add("command_sent", command="private@example.invalid",
                             stage="secret-token", error_kind="secret-token")
        self.c.event_log.add("private@example.invalid")
        report = self.c.event_log.report()
        self.assertEqual(len(report), 2)
        self.assertEqual(report[0]["command"], "GuardOn")
        self.assertNotIn("private@", repr(report))
        self.assertNotIn("secret-token", repr(report))
        for _ in range(500):
            self.c.event_log.add("session_closed")
        self.assertEqual(len(self.c.event_log.report()), 400)

    async def test_object_capabilities_use_normal_fixed_command_path(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        self.c.devices = [{"device_id": 1, "possible_commands": {"opaque": {}}}]
        self.assertEqual(self.c.command_availability_reason(1, "GuardOn"), "server_authorization_required")
        attempt = asyncio.create_task(self.c.send_command(1, "GuardOn"))
        await asyncio.sleep(0)
        self.assertEqual(len(self.ws.sent), 1)
        self.assertEqual(self.ws.sent[0]["target"], "GuardOn")
        await self.c._handle_record({"type": 3, "invocationId": self.ws.sent[0]["invocationId"], "error": "denied"})
        self.assertFalse(await attempt)
        self.assertEqual(len(self.ws.sent), 1)
        self.c.devices = [{"device_id": 1, "possible_commands": {"GuardOn": False}}]
        self.assertFalse(self.c.command_available(1, "GuardOn"))
        self.assertFalse(await self.c.send_command(1, "GuardOn"))
        self.assertEqual(len(self.ws.sent), 1)

    async def test_unverified_capabilities_block_command(self):
        self.c.device_states = {1: {"connection_state": "Connected"}}
        self.c.field_observed_at = {1: {"connection_state": datetime.now(timezone.utc)}}
        self.c.field_observed_monotonic = {1: {"connection_state": monotonic()}}
        self.c.devices = [{"device_id": 1}]
        self.assertFalse(await self.c.send_command(1, "GuardOn"))
        self.assertEqual(self.ws.sent, [])

    async def test_vehicle_disconnected_retains_previous_fields_without_refreshing_receipt(self):
        self.c.handle_event_object([{"device_id": 1, "device_state": {"connection_state": "Connected", "speed": 0}}])
        observed = self.c.field_observed_at[1]["speed"]
        received = self.c.field_observed_monotonic[1]["speed"]
        self.c.handle_event_object([{"device_id": 1, "device_state": {"connection_state": "Disconnected"}}])
        self.assertEqual(self.c.device_states[1]["speed"], 0)
        self.assertEqual(self.c.field_observed_at[1]["speed"], observed)
        self.assertEqual(self.c.field_observed_monotonic[1]["speed"], received)
        self.assertTrue(self.c.command_available(1, "GuardOn"))
        await self.c._disconnect()
        self.assertEqual(self.c.device_states, {})

    async def test_removed_sim2_does_not_restore_old_balance(self):
        self.c.handle_event_object([{"device_id": 1, "device_state": {
            "is_dual_sim": True, "sim_2_is_plugged": True, "balance_sim2": {"value": 12}}}])
        self.assertEqual(self.c.device_states[1]["balance_sim2"]["value"], 12)
        self.c.handle_event_object([{"device_id": 1, "device_state": {
            "sim_2_is_plugged": False, "balance_sim2": {"value": 0}}}])
        self.assertNotIn("balance_sim2", self.c.device_states[1])
        self.assertNotIn("balance_sim2.value", self.c.field_observed_at[1])
        self.c.handle_event_object([{"device_id": 1, "device_state": {"sim_2_is_plugged": True}}])
        self.assertNotIn("balance_sim2", self.c.device_states[1])

    async def test_field_inventory_unknown_paths_without_values(self):
        self.c.handle_event_object([{"device_id": 1, "device_state": {
            "sim_2_vendor": "secret-provider-name",
            "balance2": {"value": 987.654, "currency": "secret-currency"},
            "private@example.invalid": {"other": "secret-token"},
            "custom_fields": {"private_name": "secret-token"},
            "geo": {"lat": 51.123456}, "serial_no": "sensitive123",
        }}])
        report = self.c.schema_evidence.inventory.report()
        paths = report["paths"]
        self.assertEqual(paths["event.device_state.sim_2_vendor"]["types"], ["string"])
        self.assertEqual(paths["event.device_state.balance2.value"]["types"], ["number"])
        self.assertTrue(paths["event.device_state.custom_fields"]["opaque"])
        for secret in ("secret-provider-name", "987.654", "secret-currency", "private@example",
                       "secret-token", "private_name", "51.123456", "sensitive123"):
            self.assertNotIn(secret, repr(report))


class TecelEngineObservationTests(unittest.TestCase):
    def test_selects_valid_rpm_for_ambiguous_same_packet(self):
        tecel_engine_observation = state_model.tecel_engine_observation

        state = {"engine_running": None, "rpm": 850}
        self.assertEqual(tecel_engine_observation(state, {"engine_running": 4, "rpm": 4}), ("rpm", True))
        self.assertEqual(tecel_engine_observation(state, {"engine_running": 5, "rpm": 4}), ("engine_running", None))
        self.assertEqual(tecel_engine_observation(state, {"engine_running": 4, "rpm": 5}), ("rpm", True))
        state.update(engine_running=True, rpm=0)
        self.assertEqual(tecel_engine_observation(state, {"engine_running": 6, "rpm": 5}), ("engine_running", True))
        self.assertEqual(tecel_engine_observation(state, {"engine_running": 6, "rpm": 6}), ("engine_running", True))
        self.assertEqual(tecel_engine_observation(state, {"engine_running": 6, "rpm": 7}), ("rpm", False))


if __name__ == "__main__":
    unittest.main()
