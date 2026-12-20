"""Reconciliation accepts a changed guard or new source clock, not a cache replay."""
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import test_providers as fixtures

clients = fixtures.clients


class StarlineGuardClock(IsolatedAsyncioTestCase):
    async def test_guard_replay_cannot_confirm_but_a_new_activity_can(self):
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42"}, lambda *_: None)
        key, record = client.record("12", "Synthetic", "Test",
            {"guard": "SafeGuardOn", "connection_state": "Connected"}, set(), "12")
        client._renew = AsyncMock()
        client._request = AsyncMock()
        client._star_activity["12"] = {"ts_activity": 1700000000}
        with patch.object(clients, "monotonic", return_value=100):
            client.publish({key: record})

        async def read(receipt, activity, arm, sent, expected, should_confirm, receipt_after):
            client._request.return_value = {"devices": [{"device_id": "12", "ts_activity": activity,
                                                         "car_state": {"arm": arm}}]}
            before = {key: client.field_observed_monotonic[key]["guard"]}
            pending = {"field": "guard", "expected": expected, "sent": sent,
                       "deadline": receipt + 10, "attempts": 1}
            with patch.object(clients, "monotonic", return_value=receipt), \
                    patch.object(clients, "time", return_value=1700000010):
                await client._read_guard_state({key: pending}, before)
            clocks = client.field_observed_monotonic[key]
            self.assertEqual(clocks["guard"], receipt_after)
            self.assertEqual(clocks["central_lock"], receipt_after)
            self.assertEqual(client._guard_confirmed(key, pending), should_confirm)
            self.assertEqual(client._request.await_args.args, ("GET", "v2/user/42/user_info"))

        await read(120, 1700000000, True, 110, "SafeGuardOn", False, 100)
        await read(125, 1700000005, True, 110, "SafeGuardOn", True, 125)
        await read(130, 1700000005, True, 128, "SafeGuardOn", False, 125)
        await read(131, 1700000004, False, 128, "SafeGuardOff", False, 125)
        # Second-level clock can hold two distinct source values; preserve a real transition.
        await read(133, 1700000005, False, 128, "SafeGuardOff", True, 133)
        self.assertEqual(client.device_states[key]["guard"], "SafeGuardOff")
        self.assertEqual(client.device_states[key]["central_lock"], "Open")
        self.assertEqual(client._star_activity["12"]["ts_activity"], 1700000000,
                         "a guard-only read must not refresh permissions or other fields")
        self.assertEqual(client.command_attempts, 0)
