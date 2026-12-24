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
                                                         "car_state": {"arm": arm, "ts": activity}}]}
            before = {key: client.field_observed_monotonic[key]["guard"]}
            pending = {"field": "guard", "expected": expected, "sent": sent,
                       "sent_wall":1700000010-(receipt-sent), "deadline": receipt + 10, "attempts": 1}
            with patch.object(clients, "monotonic", return_value=receipt), \
                    patch.object(clients, "time", return_value=1700000010):
                await client._read_guard_state({key: pending}, before)
                self.assertEqual(client._guard_confirmed(key, pending), should_confirm)
            clocks = client.field_observed_monotonic[key]
            self.assertEqual(clocks["guard"], receipt_after)
            self.assertEqual(clocks["central_lock"], receipt_after)
            self.assertEqual(client._request.await_args.args, ("GET", "v2/user/42/user_info"))

        await read(120, 1700000000, True, 110, "SafeGuardOn", False, 100)
        await read(125, 1700000005, True, 110, "SafeGuardOn", True, 125)
        await read(130, 1700000005, True, 128, "SafeGuardOn", False, 125)
        await read(131, 1700000004, False, 128, "SafeGuardOff", False, 125)
        # The provider has not distinguished this contradictory sample from
        # the already accepted one. Do not reverse guard or renew proof by
        # arrival order. The next strictly newer guard sample is accepted.
        await read(133, 1700000005, False, 128, "SafeGuardOff", False, 125)
        self.assertEqual(client.device_states[key]["guard"], "SafeGuardOn")
        self.assertEqual(client.device_states[key]["central_lock"], "Close")
        await read(136, 1700000009, False, 128, "SafeGuardOff", True, 136)
        self.assertEqual(client.device_states[key]["guard"], "SafeGuardOff")
        self.assertEqual(client._star_activity["12"]["ts_activity"], 1700000000,
                         "a guard-only read must not refresh permissions or other fields")
        self.assertEqual(client.command_attempts, 0)

    async def test_old_state_and_unrelated_activity_are_not_post_send_proof(self):
        client = clients.StarlineClient(None, {"provider":"starline","_account":"42"},lambda *a:None)
        key,record=client.record("12","Synthetic","Test",{"guard":"SafeGuardOff","connection_state":"Connected"},set(),"12")
        client._renew=AsyncMock()
        t=1700000000
        with patch.object(clients,"monotonic",return_value=100),patch.object(clients,"time",return_value=t):
            client.publish({key:record})
        with patch.object(clients,"monotonic",return_value=120),patch.object(clients,"time",return_value=t+20):
            client._schedule_guard_refresh("12","GuardOn")
        pending=client._guard_refresh_pending[key]
        async def read(now,activity,car,confirm):
            before={key:client.field_observed_monotonic[key]["guard"]}
            row={"device_id":12,"car_state":car}
            if activity is not None:
                row["ts_activity"]=t+activity
            client._request=AsyncMock(return_value={"devices":[row]})
            with patch.object(clients,"monotonic",return_value=100+now),patch.object(clients,"time",return_value=t+now):
                await client._read_guard_state({key:pending},before)
                self.assertEqual(client._guard_confirmed(key,pending),confirm)
        await read(25,10,{"arm":True,"ts":t+10},False)
        self.assertEqual(client.device_states[key]["guard"],"SafeGuardOn")
        self.assertEqual(client.packet_provenance(key)["guard"][0].timestamp(),t+10)
        self.assertNotIn("guard",client.field_measured_at.get(key,{}))
        await read(32,30,{"arm":True},False)
        self.assertIsNone(client.packet_provenance(key)["guard"][0])
        await read(33,None,{"arm":True,"ts":t+30},True)
        self.assertEqual(client.packet_provenance(key)["guard"][0].timestamp(),t+30)
        self.assertEqual(client.packet_provenance(key)["central_lock"][0].timestamp(),t+30)
        original=client.packet_provenance(key)["guard"]
        observed=client.field_observed_monotonic[key]["guard"]
        # A newer account activity timestamp around an identical dated
        # cached state does not create another observation of guard.
        await read(37,36,{"arm":True,"ts":t+30},True)
        self.assertEqual(client.packet_provenance(key)["guard"],original)
        self.assertEqual(client.field_observed_monotonic[key]["guard"],observed)

    async def test_future_exact_timestamp_never_becomes_proof_on_replay(self):
        client=clients.StarlineClient(None,{"provider":"starline","_account":"42"},lambda *a:None)
        key,record=client.record("12","Synthetic","Test",{"guard":"SafeGuardOff","connection_state":"Connected"},set(),"12")
        t=1700000000
        client.guard_refresh_window=60
        client._renew=AsyncMock()
        with patch.object(clients,"monotonic",return_value=100):
            client.publish({key:record})
        with patch.object(clients,"monotonic",return_value=120),patch.object(clients,"time",return_value=t+20):
            client._schedule_guard_refresh("12","GuardOn")
        pending=client._guard_refresh_pending[key]
        for now,ts,confirm in ((25,35,False),(36,35,False),(38,37,True)):
            client._request=AsyncMock(return_value={"devices":[{"device_id":12,"ts_activity":t+now,
                     "car_state":{"arm":True,"ts":t+ts}}]})
            before={key:client.field_observed_monotonic[key]["guard"]}
            with patch.object(clients,"monotonic",return_value=100+now),patch.object(clients,"time",return_value=t+now):
                await client._read_guard_state({key:pending},before)
                self.assertEqual(client._guard_confirmed(key,pending),confirm)
                self.assertEqual(client.packet_provenance(key)["guard"][0] is not None,confirm)

    async def test_future_timestamp_does_not_fence_an_earlier_valid_packet(self):
        client=clients.StarlineClient(None,{"provider":"starline","_account":"42"},lambda *a:None)
        key,record=client.record("12","Synthetic","Test",{"guard":"SafeGuardOff","connection_state":"Connected"},set(),"12")
        client._renew=AsyncMock()
        t=1700000000
        with patch.object(clients,"monotonic",return_value=100):
            client.publish({key:record})
        with patch.object(clients,"monotonic",return_value=120),patch.object(clients,"time",return_value=t+20):
            client._schedule_guard_refresh("12","GuardOn")
        pending=client._guard_refresh_pending[key]
        for now,ts,confirmed in ((25,35,False),(28,27,True)):
            client._request=AsyncMock(return_value={"devices":[{"device_id":12,"ts_activity":t+now,
                     "car_state":{"arm":True,"ts":t+ts}}]})
            before={key:client.field_observed_monotonic[key]["guard"]}
            with patch.object(clients,"monotonic",return_value=100+now),patch.object(clients,"time",return_value=t+now):
                await client._read_guard_state({key:pending},before)
                self.assertEqual(client._guard_confirmed(key,pending),confirmed)
        self.assertEqual(client.packet_provenance(key)["guard"][0].timestamp(),t+27)
