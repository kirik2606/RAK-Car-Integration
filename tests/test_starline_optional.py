"""Optional StarLine reads must not erase the successful account snapshot."""
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_providers as fixtures

clients = fixtures.clients


class Device:
    name = typename = "Synthetic"
    position = mileage = balance = fuel = gsm_level_percent = None

    def update(self, row):
        self.online = row["status"] == 1
        self.car_state = row["car_state"]
        self.battery_level = row["synthetic_voltage"]


class StarlineOptionalRead(unittest.IsolatedAsyncioTestCase):
    def make_client(self):
        updates = {}
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42"},
                                        lambda key, state: updates.update({key: state}))
        client._authenticate = AsyncMock()
        client._renew = AsyncMock()
        return client, updates

    def account(self, obd):
        return {"devices": [{"device_id": i, "status": 1, "ts_activity": 1700000000,
                             "functions": ["state", "obd_params"] if obd else ["state"],
                             "controls": ["arm"], "car_state": {"arm": i == 12, "ign": i == 12},
                             "synthetic_voltage": voltage}
                            for i, voltage in ((12, 14.3), (13, 12.1), (14, 12.5))],
                "shared_devices": []}

    async def test_optional_throttle_keeps_core_for_all_cars_and_emits_no_more_io(self):
        for obd in (True, False):
            for status in (429, 503):
                with self.subTest(obd=obd, status=status):
                    client, updates = self.make_client()
                    account = self.account(obd)
                    # In catalog case car 12 already advertised valid controls before car 13 fails.
                    calls = [account] if obd else [account, {"controls": ["arm"]}]
                    calls.append(clients.CloudError("Cloud temporarily unavailable", 900, status=status))
                    client._request = AsyncMock(side_effect=calls)
                    with patch.dict(sys.modules, {"starline": SimpleNamespace(StarlineDevice=Device)}), \
                            patch.object(clients, "time", return_value=1700000000), \
                            patch.object(clients, "monotonic", return_value=200):
                        try:
                            await client.authenticate()
                        except clients.CloudError:
                            self.fail("optional Retry-After discarded the completed account read")
                        client.publish(client.initial_records, fresh=client.fresh_paths)
                        self.assertEqual(client._request.await_count, len(calls))
                        self.assertEqual(updates[client.device_key(12)]["accum_voltage"], 14.3)
                        self.assertIs(updates[client.device_key(12)]["engine_running"], True)
                        self.assertEqual(updates[client.device_key(13)]["accum_voltage"], 12.1)
                        self.assertEqual(updates[client.device_key(14)]["accum_voltage"], 12.5)
                        self.assertGreaterEqual(client._provider_not_before, 1100)
                        self.assertEqual(client._guard_refresh_pending, {})
                        for record in client.records.values():
                            self.assertFalse(record[2], "incomplete catalog cannot enable commands")
                        self.assertFalse(any(client._star_controls.values()))
                        client._running = True
                        self.assertEqual(await client.async_request_vehicle_refresh(
                            client.device_key(12), lambda: True), "deferred")
                        self.assertEqual(client._request.await_count, len(calls))
                    # An ordinary successful poll can restore the catalog, with no command send.
                    with patch.dict(sys.modules, {"starline": SimpleNamespace(StarlineDevice=Device)}), \
                            patch.object(clients, "time", return_value=1700000000), \
                            patch.object(clients, "monotonic", return_value=1101):
                        client._request = AsyncMock(side_effect=[self.account(False)] + [{"controls": ["arm"]}] * 3)
                        client.publish(await client.refresh(), fresh=client.fresh_paths)
                        self.assertTrue(client.supports_command(client.device_key(12), "GuardOff"))
                        self.assertTrue(all(call.args[0] == "GET" for call in client._request.await_args_list))

    async def test_primary_throttle_or_optional_credentials_refusal_remain_fatal(self):
        for calls in ([clients.CloudError("Cloud temporarily unavailable", 900, status=429)],
                      [self.account(True), clients.AccessDenied("Cloud refused access", status=403)],
                      [self.account(True), clients.TokenRejected("Cloud rejected authentication", status=401)]):
            client, updates = self.make_client()
            client._request = AsyncMock(side_effect=calls)
            with patch.dict(sys.modules, {"starline": SimpleNamespace(StarlineDevice=Device)}):
                with self.assertRaises(clients.CloudError):
                    await client.authenticate()
            self.assertFalse(updates)
            self.assertFalse(client.records)
            self.assertEqual(client._request.await_count, len(calls))
