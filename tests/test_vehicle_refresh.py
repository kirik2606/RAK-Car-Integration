"""One finite read-only refresh shared by phone, HA and provider polling."""
import asyncio
from datetime import datetime, timezone
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_client as tecel
import test_providers as fixtures

clients = fixtures.clients


class AccountRefresh(unittest.IsolatedAsyncioTestCase):
    def make_client(self):
        updates = {}
        client = clients.ZontClient(None, {"provider": "zont", "_account": "42"},
                                    lambda key, state: updates.update({key: state}))
        key, record = client.record("12", "Synthetic", "Test",
            {"connection_state": "Disconnected", "accum_voltage": 12.4}, set(), "12")
        client.publish({key: record})
        client._running = True
        return client, key, record, updates

    async def test_two_callers_share_one_read_cached_receipt_does_not_renew(self):
        client, key, record, updates = self.make_client()
        ready, finish = asyncio.Event(), asyncio.Event()
        async def read():
            ready.set()
            await finish.wait()
            return {key: record}
        client.refresh = AsyncMock(side_effect=read)
        before = client.field_observed_monotonic[key]["accum_voltage"]
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "accepted")
        await asyncio.wait_for(ready.wait(), .3)
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "reused")
        self.assertEqual(await client.async_request_vehicle_refresh("wrong", lambda: True), "unavailable")
        finish.set()
        await client._manual_telemetry_task
        self.assertEqual(updates[key]["accum_voltage"], 12.4)
        self.assertEqual(client.field_observed_monotonic[key]["accum_voltage"], before)
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "deferred")
        client.refresh.assert_awaited_once()

    async def test_provider_poll_is_reused_and_cooldown_does_not_erase_last_known(self):
        client, key, record, updates = self.make_client()
        client.interval = .01
        ready, finish = asyncio.Event(), asyncio.Event()
        async def read():
            ready.set()
            await finish.wait()
            return {key: record}
        client.initial_records = {key: record}
        client.refresh = AsyncMock(side_effect=read)
        task = asyncio.create_task(client.run())
        try:
            await asyncio.wait_for(ready.wait(), .3)
            self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "reused")
            self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "reused")
        finally:
            finish.set()
            client.stop()
            await task
        client.refresh.assert_awaited_once()
        client, key, record, updates = self.make_client()
        client.refresh = AsyncMock(side_effect=clients.CloudError("Cloud temporarily unavailable", 900))
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "accepted")
        await client._manual_telemetry_task
        self.assertEqual(client.device_states[key]["accum_voltage"], 12.4)
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "deferred")
        client.refresh.assert_awaited_once()

    async def test_same_value_with_new_vehicle_measurement_keeps_its_new_time(self):
        client, key, record, _ = self.make_client()
        earlier = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
        later = datetime(2026, 12, 19, 10, 1, tzinfo=timezone.utc)
        client.field_measured_at[key] = {"accum_voltage": earlier}
        original_receipt = clients.monotonic() - 3
        client.field_observed_monotonic[key]["accum_voltage"] = original_receipt
        async def read():
            client.field_measured_at[key] = {"accum_voltage": later}
            return {key: record}
        client.refresh = AsyncMock(side_effect=read)
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: True), "accepted")
        await client._manual_telemetry_task
        self.assertEqual(client.field_measured_at[key]["accum_voltage"], later)
        self.assertGreater(client.field_observed_monotonic[key]["accum_voltage"], original_receipt)

    async def test_revoked_scope_stops_remaining_account_requests_and_preserves_receipt(self):
        client, key, _, _ = self.make_client()
        client.data.update({"client_email": "synthetic", "token": "synthetic"})
        allowed = True
        async def first_read(*_args, **_kwargs):
            nonlocal allowed
            allowed = False
            return {"ok": True, "devices": []}, {}
        client.http = SimpleNamespace(request=AsyncMock(side_effect=first_read))
        before = client.field_observed_monotonic[key]["accum_voltage"]
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: allowed), "accepted")
        await client._manual_telemetry_task
        client.http.request.assert_awaited_once()
        self.assertIn("widget/v3/devices", client.http.request.call_args.args[1])
        self.assertEqual(client.device_states[key]["accum_voltage"], 12.4)
        self.assertEqual(client.field_observed_monotonic[key]["accum_voltage"], before)

    async def test_starline_revoked_during_renewal_never_reads_vehicle_data(self):
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42",
                                              "starline_session": {"slnet": "synthetic"}}, lambda *_: None)
        key, record = client.record("12", "Synthetic", "Test",
            {"connection_state": "Connected", "accum_voltage": 12.4}, set(), "12")
        client.publish({key: record})
        client._running = True
        allowed = True
        async def renew():
            nonlocal allowed
            allowed = False
        client._renew = AsyncMock(side_effect=renew)
        client.http = SimpleNamespace(request=AsyncMock(return_value=({}, {})))
        starline = ModuleType("starline")
        starline.StarlineDevice = object
        with patch.dict(sys.modules, {"starline": starline}):
            self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: allowed), "accepted")
            await client._manual_telemetry_task
        client._renew.assert_awaited_once()
        client.http.request.assert_not_awaited()
        self.assertEqual(client.device_states[key]["accum_voltage"], 12.4)

    async def test_revocation_after_admission_never_calls_provider(self):
        client, key, _, _ = self.make_client()
        client.refresh = AsyncMock()
        allowed = True
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: allowed), "accepted")
        allowed = False
        await client._manual_telemetry_task
        client.refresh.assert_not_awaited()
        self.assertEqual(await client.async_request_vehicle_refresh(key, lambda: False), "unavailable")


class TecelRefresh(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.client = tecel.Client("synthetic@example.invalid", "synthetic",
                                  lambda key, state: self.events.append((key, state)))
        self.socket = self.client.websocket = tecel.FakeSocket()
        self.client.devices = [{"device_id": 1}, {"device_id": 2}]
        self.client._session_discovered = self.client.watch_confirmed = True

    async def asyncTearDown(self):
        await self.client._disconnect()

    async def test_single_device_cached_read_preserves_push_and_never_forges_freshness(self):
        client = self.client
        event = [{"device_id": 1, "device_state": {"accum_voltage": 12.4, "geo": {"lat": 51}}}]
        client.handle_event_object(event)
        before = client.field_observed_monotonic[1].copy()
        self.assertEqual(await client.async_request_vehicle_refresh(1, lambda: True), "accepted")
        self.assertEqual(await client.async_request_vehicle_refresh(1, lambda: True), "reused")
        self.assertEqual(await client.async_request_vehicle_refresh(2, lambda: True), "deferred")
        self.assertEqual(await client.async_request_vehicle_refresh(3, lambda: True), "unavailable")
        await client._manual_watch_task
        self.assertEqual(len(self.socket.sent), 1)
        request = self.socket.sent[0]
        self.assertEqual(request["target"], "RequestCachedState")
        self.assertEqual(request["arguments"], [{"device_id": 1}])
        await client._handle_record({"type": 3, "invocationId": request["invocationId"], "result": True})
        client.handle_event_object(event)
        self.assertEqual(len(self.events), 1)
        self.assertEqual(client.field_observed_monotonic[1], before)
        client.handle_event_object([{"device_id": 1, "device_state": {"accum_voltage": 12.6}}])
        self.assertEqual(self.events[-1], (1, {"accum_voltage": 12.6, "geo": {"lat": 51}}))
        self.assertEqual(client.field_observed_monotonic[1]["geo.lat"], before["geo.lat"])
        self.assertEqual(await client.async_request_vehicle_refresh(1, lambda: True), "deferred")

    async def test_delayed_older_cache_does_not_replace_newer_state(self):
        c = self.client
        self.assertEqual(await c.async_request_vehicle_refresh(1, lambda: True), "accepted")
        await c._manual_watch_task
        c.handle_event_object([{"device_id": 1, "device_state": {"last_device_exchange_time": "2026-01-01T10:01:00Z", "guard": "SafeGuardOn"}}])
        c.handle_event_object([{"device_id": 1, "device_state": {"last_device_exchange_time": "2026-01-01T10:00:00Z", "guard": "SafeGuardOff"}}])
        self.assertEqual(c.device_states[1]["guard"], "SafeGuardOn")

    async def test_revoked_after_admission_never_reasserts_subscription(self):
        allowed = True
        self.assertEqual(await self.client.async_request_vehicle_refresh(1, lambda: allowed), "accepted")
        allowed = False
        await self.client._manual_watch_task
        self.assertFalse(self.socket.sent)

    async def test_changed_watch_membership_before_task_does_not_send(self):
        self.assertEqual(await self.client.async_request_vehicle_refresh(1, lambda: True), "accepted")
        self.client.devices = [{"device_id": 1}, {"device_id": 4}]
        await self.client._manual_watch_task
        self.assertFalse(self.socket.sent)
