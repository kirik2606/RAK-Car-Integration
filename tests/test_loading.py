"""Offline regressions for core and optional-provider data loading."""
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_providers as fixtures

clients = fixtures.clients


class OptionalHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_zont_optional_retry_after_preserves_core_data_and_blocks_commands(self):
        for status in (429, 503):
            with self.subTest(status=status):
                updates = {}
                client = clients.ZontClient(None, {"provider": "zont", "_account": "42",
                                                     "email": "42", "client_email": "synthetic", "token": "synthetic"},
                                            lambda key, state: updates.update({key: state}))
                client.http = SimpleNamespace(request=AsyncMock(side_effect=[
                    ({"ok": True, "devices": [{"id": 12, "online": True,
                                              "device_info": {"model": "ZTC-700"}}]}, {}),
                    ({"ok": True, "devices": [{"id": 12, "io": {
                        "engine-state": True, "guard-state": "enabled"}}]}, {}),
                    clients.CloudError("Cloud temporarily unavailable", 900, status=status),
                ]))
                with patch.object(clients, "monotonic", return_value=200):
                    await client.authenticate()
                    client.publish(client.initial_records)
                    key = client.device_key(12)
                    self.assertIs(updates[key]["engine_running"], True)
                    self.assertEqual(updates[key]["guard"], "SafeGuardOn")
                    self.assertNotIn("accum_voltage", updates[key])
                    self.assertEqual(client.command_availability_reason(key, "GuardOff"), "rate_limited")
                    self.assertFalse(await client.send_command(key, "GuardOff"))
                    self.assertEqual(client.http.request.await_count, 3)
                with patch.object(clients, "monotonic", return_value=1099):
                    self.assertEqual(client.command_availability_reason(key, "GuardOff"), "rate_limited")

    async def test_normal_poll_waits_for_optional_provider_cooldown(self):
        client = clients.ZontClient(None, {"provider": "zont", "_account": "42"}, lambda *_: None)
        client._provider_not_before = 1100
        client.refresh = AsyncMock()
        async def cancel_after_wait(_delay):
            client._running = False
        with patch.object(clients, "monotonic", return_value=200), \
                patch.object(clients.asyncio, "sleep", AsyncMock(side_effect=cancel_after_wait)) as sleep:
            await client.run()
        sleep.assert_awaited_once_with(900)
        client.refresh.assert_not_awaited()


class PandoraPushTests(unittest.TestCase):
    def test_equal_valued_voltage_renews_only_for_a_new_reported_field_clock(self):
        updates = {}
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "42"},
                                      lambda key, state: updates.update({key: state}))
        client._running = True
        device = SimpleNamespace(state=SimpleNamespace(last_updated={}))
        key = client.device_key(12)

        def push(receipt, vehicle_stamp, changes, speed=0):
            device.state.last_updated = {"voltage": vehicle_stamp, "speed": vehicle_stamp}
            fields = {"connection_state": "Connected", "accum_voltage": 12.4, "speed": speed}
            client._record = lambda d: client.record(12, "Synthetic", "Test", fields, set(), d)
            with patch.object(clients, "monotonic", return_value=receipt):
                client._state_changed(device, device.state, changes)

        push(100, 1700000000, {"voltage": 12.4, "speed": 0})
        push(105, 1700000005, {"voltage": 12.4})
        self.assertEqual(updates[key]["accum_voltage"], 12.4)
        self.assertEqual(client.field_observed_monotonic[key]["accum_voltage"], 105)
        self.assertEqual(client.field_measured_at[key]["accum_voltage"],
                         datetime(2023, 11, 14, 22, 13, 25, tzinfo=timezone.utc))
        for stamp in (1700000005, None, 1700000004, 1700000005):
            push(115, stamp, {"voltage": 12.4})
            self.assertEqual(client.field_observed_monotonic[key]["accum_voltage"], 105)
            self.assertEqual(client.field_measured_at[key]["accum_voltage"].timestamp(), 1700000005)
        push(120, 1700000010, {"speed": 8}, speed=8)
        self.assertEqual(client.field_observed_monotonic[key]["accum_voltage"], 105)
        self.assertEqual(client.field_measured_at[key]["accum_voltage"].timestamp(), 1700000005)
        self.assertEqual(client.field_measured_at[key]["speed"].timestamp(), 1700000010)
