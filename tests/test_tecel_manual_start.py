"""Tecel fixed, explicitly prepared manual Start. No provider traffic."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase

import test_tecel_autostart as fixture


class ManualStartTests(IsolatedAsyncioTestCase):
    asyncSetUp = fixture.TecelAutostartTests.asyncSetUp
    asyncTearDown = fixture.TecelAutostartTests.asyncTearDown
    patch = fixture.TecelAutostartTests.patch

    def settings(self):
        for device in self.client.devices:
            device.update(permissions={"Control": True}, possible_commands={
                "autolaunchOnSettings": False, "autolaunchOffSettings": True,
                "autolaunchProlongate": True})

    async def dispatch(self, proof, *, response, error=None):
        task = asyncio.create_task(self.client.send_manual_tecel_start(42, proof))
        await asyncio.sleep(0)
        frame = self.socket.sent[-1]
        self.assertEqual(frame["target"], "AutolaunchOn")
        self.assertEqual(frame["arguments"], [{"device_id": 42}])
        await self.client._handle_record({"type": 3, "invocationId": frame["invocationId"],
                                          "result": response, "error": error})
        return await task

    async def test_real_authenticated_capacity_survives_old_rpm_and_connect_failed(self):
        self.settings()
        self.patch(autolaunch="EnabledNormalStop",
                   last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        self.patch(autolaunch_ready="On", ignition_switch="EngineOffNoKey", rpm=0,
                   connection_state="ConnectFailed", connected=True)
        self.monotonic_now += 900
        original = self.client.field_observed_monotonic[42].copy()
        self.assertFalse(self.client.command_available(42, "AutolaunchOn"))
        self.assertFalse(self.client.retained_manual_start_ready(42))
        proof = self.client.manual_tecel_start_generation(42)
        self.assertIsNotNone(proof)
        self.assertTrue(await self.dispatch(proof, response=True))
        self.assertEqual(self.client.field_observed_monotonic[42], original)
        self.assertFalse(await self.client.send_manual_tecel_start(42, proof))
        self.assertEqual(len(self.socket.sent), 1)
        self.assertFalse(self.client.command_available(42, "AutolaunchOff"))

    def test_absence_partial_and_malformed_are_not_denial(self):
        self.settings()
        proof = self.client.manual_tecel_start_generation(42)
        self.assertIsNotNone(proof)
        self.patch(autolaunch="Other", rpm="invalid")
        self.patch(ignition_switch=None, speed=True, hood={"status":"Open"}, autolaunch_ready="Unknown",
                   program_neutral=None, last_device_exchange_time="junk")
        self.assertEqual(self.client.manual_tecel_start_generation(42), proof)
        self.assertFalse(self.client.command_available(42, "AutolaunchOn"))

    async def test_discards_cross_device_cross_session_and_prepared_before_veto(self):
        self.settings()
        generation = self.client.manual_tecel_start_generation(42)
        self.assertFalse(await self.client.send_manual_tecel_start(43, generation))
        self.patch(ignition_switch="EngineStarted")
        self.monotonic_now += 950
        self.patch(ignition_switch="Malformed", connected=True)
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.assertFalse(await self.client.send_manual_tecel_start(42, generation))
        self.patch(ignition_switch="EngineOffNoKey")
        second = self.client.manual_tecel_start_generation(42)
        self.assertNotEqual(second, generation)
        self.assertFalse(await self.client.send_manual_tecel_start(42, generation))
        await self.client._disconnect()
        self.socket = self.client.websocket = fixture.FakeSocket()
        self.client._session_discovered = self.client.watch_confirmed = True
        self.assertFalse(await self.client.send_manual_tecel_start(42, second))
        self.assertEqual(self.socket.sent, [])

    async def test_all_explicit_provider_telemetry_vetoes_survive_age_and_garbage(self):
        self.settings()
        for key, block, clear in (("rpm", 755, 0), ("speed", 12, 0), ("hood", "Open", "Close"),
                ("program_neutral", False, True), ("autolaunch_ready", "Off", "On"),
                ("autolaunch", "EnabledStarted", "EnabledNormalStop"),
                ("autolaunch", "EnabledStarting", "EnabledNormalStop")):
            with self.subTest(key=key,block=block):
                self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
                self.patch(**{key:block})
                self.assertIsNone(self.client.manual_tecel_start_generation(42))
                self.monotonic_now += 900
                self.patch(**{key:None}, connected=True)
                self.assertIsNone(self.client.manual_tecel_start_generation(42))
                self.patch(**{key:clear})
                self.assertIsNotNone(self.client.manual_tecel_start_generation(42))

    async def test_manual_start_keeps_explicit_permissions_and_lifecycle_checks(self):
        self.settings()
        d = self.client.devices[0]
        caps = d["possible_commands"]
        for permissions, capability in ((None,caps), ({"Control":False},caps),
                ({"Control":True},{**caps,"AutolaunchOn":False}),
                ({"Control":True},["GuardOff"]), ({"Control":True},{"unknown":True})):
            with self.subTest(permissions=permissions,capability=capability):
                d.update(permissions=permissions,possible_commands=capability)
                self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.settings()
        gen = self.client.manual_tecel_start_generation(42)
        self.client.watch_confirmed = False
        self.assertFalse(await self.client.send_manual_tecel_start(42, gen))
        self.client.watch_confirmed = True
        self.client.access_denied = True
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.assertEqual(self.socket.sent, [])

    async def test_revoked_gateway_callback_sends_nothing_and_does_not_consume(self):
        self.settings()
        generation = self.client.manual_tecel_start_generation(42)
        self.assertIsNotNone(generation)
        self.assertFalse(await self.client.send_manual_tecel_start(42, generation, lambda: False))
        self.assertFalse(await self.client.send_manual_tecel_start(42, generation, lambda: "yes"))
        self.assertEqual(self.socket.sent, [])
        self.assertEqual(self.client.manual_tecel_start_generation(42), generation)

    async def test_veto_survives_same_stamp_older_replay_and_unknown_reconnect(self):
        self.settings()
        dt = datetime.now(timezone.utc) - timedelta(seconds=3)
        self.patch(hood="Open", last_device_exchange_time=dt.isoformat())
        self.patch(hood="Close", last_device_exchange_time=dt.isoformat())
        self.patch(hood="Close", last_device_exchange_time=(dt-timedelta(seconds=1)).isoformat())
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        await self.client._disconnect()
        self.socket = self.client.websocket = fixture.FakeSocket()
        self.client._session_discovered = self.client.watch_confirmed = True
        self.client._initial_watch_not_before = self.monotonic_now + 10
        self.patch(hood="Close")
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.monotonic_now += 11
        self.patch(hood="Close", last_device_exchange_time=(dt+timedelta(seconds=1)).isoformat())
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))

    async def test_terminal_typed_rejection_can_be_reconsidered_only_by_new_generation(self):
        self.settings()
        first = self.client.manual_tecel_start_generation(42)
        self.assertFalse(await self.dispatch(first, response=False))
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.monotonic_now += 30
        second = self.client.manual_tecel_start_generation(42)
        self.assertIsNotNone(second)
        self.assertNotEqual(second, first)
        self.assertFalse(await self.client.send_manual_tecel_start(42, first))
        self.assertEqual(len(self.socket.sent), 1)
        self.assertFalse(await self.dispatch(second, response={"error":"timeout"}))
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.monotonic_now += 300
        # Unknown outcome is never automatically repeated. A separately
        # confirmed new intent after the wait window receives a different UUID.
        third = self.client.manual_tecel_start_generation(42)
        self.assertIsNotNone(third)
        self.assertNotEqual(second, third)
        self.assertFalse(await self.client.send_manual_tecel_start(42,second))
        self.assertEqual(len(self.socket.sent), 2)
