"""Gateway-only Extend must still be a live, verified session."""
from datetime import datetime, timezone
import unittest
from unittest.mock import AsyncMock, patch

import test_providers as fixtures

clients = fixtures.clients
EXTEND = "AutolaunchExtend"


class GatewayExtendTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, provider, extra):
        client = clients.ExternalClient(None, {"provider": provider, "_account": "42"},
                                        lambda *args: None)
        if provider == "pandora":
            client.max_observation_age = clients.PandoraClient.max_observation_age
        client._send = AsyncMock(return_value=True)
        state = {"connection_state": "Connected", "remote_start": True, "engine_running": True, **extra}
        key, record = client.record("12", "Synthetic", "Test", state, {EXTEND}, "12")
        client.publish({key: record})
        return client, key

    async def test_native_button_still_works_without_timer_but_gateway_extend_does_not(self):
        client, key = self.make_client("pandora", {})
        self.assertTrue(client.command_available(key, EXTEND))
        self.assertFalse(client.additional_command_ready(key, EXTEND))
        self.assertFalse(await client.send_gateway_extension(key, lambda: True))
        client._send.assert_not_awaited()
        self.assertTrue(await client.send_command(key, EXTEND))
        client._send.assert_awaited_once_with("12", EXTEND)

    def test_starline_seconds_must_be_real_typed_unexpired_and_session_active(self):
        path = "remote_start_remaining_seconds"
        with patch.object(clients, "monotonic", return_value=200):
            client, key = self.make_client("starline", {path: 60})
            self.assertTrue(client.additional_command_ready(key, EXTEND))
            for bad in (0, "60", 60.0, True, 90000):
                with self.subTest(bad=bad):
                    client.device_states[key][path] = bad
                    self.assertFalse(client.additional_command_ready(key, EXTEND))
            client.device_states[key][path] = 60
            client.field_observed_monotonic[key][path] = 170
            self.assertTrue(client.additional_command_ready(key, EXTEND))
            client.field_observed_monotonic[key][path] = 155
            self.assertFalse(client.additional_command_ready(key, EXTEND))
            client.field_observed_monotonic[key][path] = 199
            client.device_states[key]["remote_start"] = False
            self.assertFalse(client.additional_command_ready(key, EXTEND))

    def test_pandora_minute_estimate_uses_older_of_receipt_and_provider_clock(self):
        path, wall = "remote_start_remaining_minutes", 1700000000
        with patch.object(clients, "monotonic", return_value=200), patch.object(clients, "time", return_value=wall):
            client, key = self.make_client("pandora", {path: 2})
            self.assertFalse(client.additional_command_ready(key, EXTEND))  # no vehicle measurement
            client.field_measured_at[key] = {
                path: datetime.fromtimestamp(wall-15, timezone.utc),
                "remote_start": datetime.fromtimestamp(wall-4, timezone.utc),
                "engine_running": datetime.fromtimestamp(wall-4, timezone.utc),
            }
            self.assertTrue(client.additional_command_ready(key, EXTEND))
            client.field_measured_at[key][path] = datetime.fromtimestamp(wall-55, timezone.utc)
            self.assertFalse(client.additional_command_ready(key, EXTEND))
            client.field_measured_at[key][path] = datetime.fromtimestamp(wall, timezone.utc)
            client.field_measured_at[key]["engine_running"] = datetime.fromtimestamp(wall-181, timezone.utc)
            self.assertFalse(client.additional_command_ready(key, EXTEND))
            client.field_measured_at[key]["engine_running"] = datetime.fromtimestamp(wall, timezone.utc)
            client.device_states[key][path] = 1  # lower bound of whole-minute estimate is zero
            self.assertFalse(client.additional_command_ready(key, EXTEND))

    def test_zont_requires_consistent_positive_exact_deadline(self):
        path, wall = "remote_start_until", 1700000000
        with patch.object(clients, "monotonic", return_value=200), patch.object(clients, "time", return_value=wall):
            client, key = self.make_client("zont", {"remote_until": wall+20, "zont_firmware_build": 300})
            self.assertFalse(client.additional_command_ready(key, EXTEND))
            snapshot = {**client.device_states[key], path: datetime.fromtimestamp(wall+20, timezone.utc)}
            client.publish({key: client.record("12", "Synthetic", "Test", snapshot, {EXTEND}, "12")[1]})
            self.assertTrue(client.additional_command_ready(key, EXTEND))
            client.device_states[key][path] = datetime.fromtimestamp(wall-1, timezone.utc)
            self.assertFalse(client.additional_command_ready(key, EXTEND))

    async def test_gateway_extension_revalidates_under_lock_and_only_dispatches_once(self):
        now = 200
        class Lock:
            def locked(self):
                return False
            async def __aenter__(self):
                nonlocal now
                now += 20
            async def __aexit__(self, *exc):
                return False
        path = "remote_start_remaining_seconds"
        with patch.object(clients, "monotonic", side_effect=lambda: now):
            client, key = self.make_client("starline", {path: 30})
            client._io_lock = Lock()
            self.assertTrue(client.additional_command_ready(key, EXTEND))
            self.assertFalse(await client.send_gateway_extension(key, lambda: True))
            client._send.assert_not_awaited()
            refreshed = {**client.device_states[key], path: 200}
            client.publish({key: client.record("12", "Synthetic", "Test", refreshed, {EXTEND}, "12")[1]})
            self.assertFalse(await client.send_gateway_extension(key, lambda: False))
            self.assertFalse(await client.send_gateway_extension(key, None))
            client._send.assert_not_awaited()
            self.assertTrue(await client.send_gateway_extension(key, lambda: True))
            client._send.assert_awaited_once_with("12", EXTEND)

    async def test_wrong_device_or_provider_timeout_never_replays_start(self):
        path = "remote_start_remaining_seconds"
        client, key = self.make_client("starline", {path: 60})
        self.assertFalse(await client.send_gateway_extension("starline_wrong", lambda: True))
        client._send.assert_not_awaited()
        client._send.side_effect = TimeoutError
        self.assertFalse(await client.send_gateway_extension(key, lambda: client._io_lock.locked()))
        client._send.assert_awaited_once_with("12", EXTEND)

    async def test_starline_renewal_cannot_send_after_gateway_authorization_changes(self):
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42"},
                                        lambda *args: None)
        key, record = client.record("12", "Synthetic", "Test",
            {"connection_state": "Connected", "remote_start": True, "engine_running": True,
             "remote_start_remaining_seconds": 60}, {EXTEND}, "12")
        client.publish({key: record})
        client._star_controls["12"] = {EXTEND: {"type": "ign_start", "ign_start": 1}}
        client._star_activity["12"] = {"ts_activity": clients.time()}
        authorized = True
        async def token_renewal():
            nonlocal authorized
            authorized = False
        client._renew = AsyncMock(side_effect=token_renewal)
        client._request = AsyncMock(return_value={})
        self.assertTrue(client.additional_command_ready(key, EXTEND))
        self.assertFalse(await client.send_gateway_extension(key, lambda: authorized))
        client._renew.assert_awaited_once()
        client._request.assert_not_awaited()
