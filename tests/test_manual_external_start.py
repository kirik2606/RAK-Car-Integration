"""Offline external-provider Start availability and dispatch policy."""
import asyncio
from types import SimpleNamespace
from time import monotonic, time
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from enum import IntEnum
import sys
import types

from test_providers import clients


class ManualExternalStart(IsolatedAsyncioTestCase):
    def make_client(self, provider):
        kind = {"starline": clients.StarlineClient, "pandora": clients.PandoraClient,
                "zont": clients.ZontClient}[provider]
        return kind(None, {"provider": provider, "_account": "fake"}, lambda *_: None)

    def publish(self, client, state, *, commands=("AutolaunchOn", "AutolaunchOff")):
        source = (SimpleNamespace(device_id=12, is_online=True, state=SimpleNamespace(
            state_timestamp_utc=time()-900)) if client.provider == "pandora" else "12")
        key, record = client.record("12", "Synthetic", "Test", state, set(commands), source)
        client.publish({key: record})
        client.last_seen[key] = monotonic() - client.max_observation_age - 1
        if client.provider == "starline":
            client._star_activity["12"] = {"ts_activity": time()-900}
        return key

    async def test_missing_stale_and_offline_telemetry_do_not_block_start(self):
        for provider in ("starline", "pandora", "zont"):
            for data in (
                {}, {"engine_running": False}, {"remote_start": False},
                {"connection_state": "Connected", "engine_running": False, "remote_start": False},
                {"connection_state": "Disconnected", "engine_running": False},
            ):
                with self.subTest(provider=provider, data=data):
                    client = self.make_client(provider)
                    key = self.publish(client, data)
                    client._send = AsyncMock(return_value=True)
                    self.assertTrue(client.command_available(key, "AutolaunchOn"))
                    self.assertTrue(await client.send_command(key, "AutolaunchOn"))
                    client._send.assert_awaited_once()

    async def test_authoritative_veto_unsupported_and_busy_still_block(self):
        for provider in ("starline", "pandora", "zont"):
            for veto in ({"remote_start": True}, {"engine_running": True},
                         {"remote_start_phase":"starting"}, {"remote_start_readiness":"blocked"}):
                with self.subTest(provider=provider, veto=veto):
                    client = self.make_client(provider)
                    key = self.publish(client, veto)
                    self.assertFalse(client.command_available(key, "AutolaunchOn"))
                    client._send = AsyncMock()
                    self.assertFalse(await client.send_command(key, "AutolaunchOn"))
                    client._send.assert_not_awaited()
            client = self.make_client(provider)
            key = self.publish(client, {}, commands=("AutolaunchOff",))
            self.assertFalse(client.command_available(key, "AutolaunchOn"))
            key = self.publish(client, {})
            client.pending.add(key)
            self.assertFalse(client.command_available(key, "AutolaunchOn"))
            client.pending.remove(key)
            async with client._io_lock:
                self.assertFalse(client.command_available(key, "AutolaunchOn"))
            client._provider_not_before = monotonic()+60
            self.assertFalse(client.command_available(key, "AutolaunchOn"))
            client._provider_not_before = 0
            self.assertTrue(client.command_available(key, "AutolaunchOn"))
            client.stop()
            self.assertFalse(client.command_available(key, "AutolaunchOn"))

    async def test_unknown_result_is_not_replayed_or_permanently_latched(self):
        for provider in ("starline", "pandora", "zont"):
            with self.subTest(provider=provider):
                client = self.make_client(provider)
                key = self.publish(client, {})
                client._send = AsyncMock(return_value=False)
                self.assertFalse(await client.send_command(key, "AutolaunchOn"))
                client._send.assert_awaited_once()
                self.assertTrue(client.command_available(key, "AutolaunchOn"))
                self.assertFalse(await client.send_command(key, "AutolaunchOn"))
                self.assertEqual(client._send.await_count, 2)

    async def test_starline_wire_allows_stale_start_but_preserves_identity(self):
        client = self.make_client("starline")
        key = self.publish(client, {})
        client._star_controls["12"] = {"AutolaunchOn":{"type":"ign_start","ign_start":1}}
        client._renew = AsyncMock()
        now = time()
        client._request = AsyncMock(return_value={"device_id":"12","type":"ign_start",
            "value":1, "cmd_id":"A"*32,"time_start":now,"now":now,"status":2})
        self.assertTrue(await client.send_command(key, "AutolaunchOn"))
        client._request.assert_awaited_once_with("POST", "v2/device/12/async",
            json={"type":"ign_start", "value":1})
        client._request.reset_mock()
        # A previous command may have an identical type/payload, but cannot satisfy ACK.
        client._request.return_value["time_start"] = now-10
        self.assertFalse(await client.send_command(key, "AutolaunchOn"))
        client._request.assert_awaited_once()

    async def test_pandora_wire_allows_sleeping_telemetry_without_claiming_ack(self):
        client = self.make_client("pandora")
        key = self.publish(client, {"connection_state":"Disconnected"})
        client.records[key][3].is_online = False
        module = types.ModuleType("pandora_cas.enums")
        module.CommandID = IntEnum("CommandID", dict(LOCK=1, UNLOCK=2, START_ENGINE=4, STOP_ENGINE=8,
            TRIGGER_TRUNK=35, TRIGGER_HORN=23, TURN_ON_BLOCK_HEATER=21, TURN_OFF_BLOCK_HEATER=22))
        client.account = SimpleNamespace(BASE_URL="https://synthetic.invalid", access_token="synthetic-fake")
        client.http.request = AsyncMock(return_value=({"error_text":"Rejected"}, None))
        with patch.dict(sys.modules, {"pandora_cas":types.ModuleType("pandora_cas"), "pandora_cas.enums":module}):
            self.assertFalse(await client.send_command(key, "AutolaunchOn"))
        client.http.request.assert_awaited_once_with("POST", "https://synthetic.invalid/api/devices/command",
            data={"access_token":"synthetic-fake","id":12,"command":4})

    def test_explicit_starline_start_control_without_state(self):
        for wire in ("ign", "ign_start"):
            for status in ({}, {"r_start":None}, None):
                raw = {"functions":["state"],"controls":[wire],"car_state":status}
                result = clients.starline_command_payloads(raw, True)
                self.assertEqual(result["AutolaunchOn"], {"type":wire, wire:1})
                self.assertNotIn("AutolaunchOn", clients.starline_command_payloads(raw, False))
                self.assertNotIn("AutolaunchOn", clients.starline_command_payloads(
                    {**raw, "controls":[]}, True))

    def test_explicit_pandora_start_feature_without_state(self):
        from enum import Enum, Flag, auto
        module = types.ModuleType("pandora_cas.enums")
        module.PandoraDeviceTypes = Enum("PandoraDeviceTypes", ["ALARM", "OTHER"])
        module.Features = Flag("Features", {"AUTOSTART":1, "NO_AUTORUN":2, "TRUNK":4,
            "HEATER":8, "NO_HEAT":16,"NAV12":32})
        module.BitStatus = Flag("BitStatus", {"DUMMY":1})
        client = self.make_client("pandora")
        device = SimpleNamespace(type=module.PandoraDeviceTypes.ALARM, state=None, device_id=12,
            name="Synthetic", model="Synthetic", features=module.Features.AUTOSTART)
        with patch.dict(sys.modules, {"pandora_cas":types.ModuleType("pandora_cas"),"pandora_cas.enums":module}):
            key, record = client._record(device)
            self.assertIn("AutolaunchOn", record[2])
            device.features |= module.Features.NO_AUTORUN
            self.assertNotIn("AutolaunchOn", client._record(device)[1][2])
            device.features = None
            self.assertNotIn("AutolaunchOn", client._record(device)[1][2])

    async def test_zont_omission_does_not_revoke_discovered_start_or_clear_veto(self):
        client = self.make_client("zont")
        key = client.device_key(12)

        async def refresh(io):
            client._request = AsyncMock(side_effect=[
                {"devices":[{"id":12,"device_info":{"model":"ZTC-700"},"online":True}]},
                {"devices":[{"id":12,"io":io}]},
                {"responses":[]},
            ])
            client.publish(await client.refresh(), fresh=client.fresh_paths)

        await refresh({"auto-ignition":{"available":True, "configuration":{"engine":True},
                       "state":"disabled"}, "engine-state":False})
        self.assertTrue(client.command_available(key, "AutolaunchOn"))
        await refresh({"engine-state":True, "auto-ignition":{"state":"disabled"}})
        self.assertTrue(client.supports_command(key, "AutolaunchOn"))
        self.assertFalse(client.command_available(key, "AutolaunchOn"))
        await refresh({"guard-state":"enabled", "auto-ignition":{"state":"disabled"}})
        self.assertFalse(client.command_available(key, "AutolaunchOn"))
        await refresh({"engine-state":False, "auto-ignition":{"state":"disabled"}})
        self.assertTrue(client.command_available(key, "AutolaunchOn"))

        # Full catalog without the port revokes the grant. A subsequent
        # partial object without an authority flag cannot resurrect it.
        await refresh({"engine-state":False})
        self.assertFalse(client.supports_command(key, "AutolaunchOn"))
        await refresh({"auto-ignition":{"state":"disabled"}})
        self.assertFalse(client.command_available(key, "AutolaunchOn"))

        await refresh({"auto-ignition":{"available":True, "configuration":{"engine":True},
                       "state":"disabled"}, "engine-state":False})
        self.assertTrue(client.command_available(key, "AutolaunchOn"))
        await refresh({"auto-ignition":{"available":False}})
        self.assertFalse(client.command_available(key, "AutolaunchOn"))
        await refresh({"auto-ignition":{"state":"disabled"}})
        self.assertFalse(client.command_available(key, "AutolaunchOn"))

        await refresh({"auto-ignition":{"available":True, "configuration":{"engine":True},
                       "state":"disabled"}, "engine-state":False})
        self.assertTrue(client.command_available(key, "AutolaunchOn"))
        await refresh({"auto-ignition":None})
        self.assertFalse(client.command_available(key, "AutolaunchOn"))

    async def test_start_after_stop_uses_explicit_off_and_not_command_result(self):
        for provider in ("starline", "pandora", "zont"):
            with self.subTest(provider=provider):
                client = self.make_client(provider)
                key = self.publish(client, {"connection_state":"Connected",
                               "remote_start":True, "engine_running":True})
                self.assertFalse(client.command_available(key, "AutolaunchOn"))
                client.last_seen[key] = monotonic()
                if provider == "pandora":
                    client.records[key][3].state.state_timestamp_utc = time()
                elif provider == "starline":
                    client._star_activity["12"] = {"ts_activity":time()}
                client._send = AsyncMock(return_value=True)
                self.assertTrue(await client.send_command(key, "AutolaunchOff"))
                # Cloud acceptance is not new engine/remote-start telemetry.
                self.assertFalse(client.command_available(key, "AutolaunchOn"))
                client._send.assert_awaited_once()
                self.publish(client, {"remote_start":False, "engine_running":False})
                self.assertTrue(client.command_available(key, "AutolaunchOn"))
                self.assertTrue(await client.send_command(key, "AutolaunchOn"))
                self.assertEqual([call.args[1] for call in client._send.await_args_list],
                                 ["AutolaunchOff","AutolaunchOn"])

    async def test_starline_renew_rechecks_current_catalog_and_veto(self):
        for after in ("revoke", "running", "rate_limit"):
            with self.subTest(after=after):
                client = self.make_client("starline")
                key = self.publish(client, {})
                client._star_controls["12"] = {"AutolaunchOn":{"type":"ign_start","ign_start":1}}

                async def renew():
                    if after == "revoke":
                        self.publish(client, {}, commands=())
                    elif after == "running":
                        self.publish(client, {"engine_running": True})
                    else:
                        client._provider_not_before = monotonic()+60

                client._renew = AsyncMock(side_effect=renew)
                client._request = AsyncMock()
                self.assertFalse(await client.send_command(key, "AutolaunchOn"))
                client._request.assert_not_awaited()
