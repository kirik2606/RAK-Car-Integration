"""Remote-start evidence stays separate; offline synthetic data only."""
import asyncio
from datetime import datetime, timezone
from time import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import test_providers as fixtures

model = fixtures.model
clients = fixtures.clients


class RemoteStartProjection(unittest.TestCase):
    def test_starline_distinguishes_ignition_engine_neutral_and_session(self):
        state = model.starline_status({
            "run": "1", "ign": True, "r_start": "0", "neutral": "1",
        })
        self.assertEqual(state, {
            "ignition_switch": "EngineOn", "engine_running": True,
            "remote_start": False, "program_neutral": True,
        })
        self.assertEqual(model.starline_status({"ign": True}), {"engine_running": True})
        self.assertEqual(model.starline_status({"run": False, "ign": False, "r_start": True,
                                               "neutral": 2}), {
            "ignition_switch": "EngineOff", "engine_running": False, "remote_start": True,
        })

    def test_starline_seconds_use_cloud_counter_not_state_timestamp(self):
        def detail(seconds, ts=1700000000, active=True):
            return {"data": {"device_id": 42, "state": {
                "r_start": active, "r_start_timer": seconds, "ts": ts}}}

        first = model.starline_timer_sample(detail(520), 42, 1700000010)
        tick = model.starline_timer_sample(detail(496), 42, 1700000034)
        self.assertEqual(first, (1700000000, 520))
        self.assertEqual(tick, (1700000000, 496))
        self.assertTrue(model.starline_new_timer_sample(first, tick))
        self.assertFalse(model.starline_new_timer_sample(tick, tick))
        self.assertFalse(model.starline_new_timer_sample(tick, first))
        self.assertFalse(model.starline_new_timer_sample(tick, (1699999999, 400)))
        self.assertIsNone(model.starline_timer_sample(detail(520), 43, 1700000010))
        for bad in (True, 1.5, "52", -1, 99999):
            self.assertIsNone(model.starline_timer_sample(detail(bad), 42, 1700000010))
        self.assertIsNone(model.starline_timer_sample(detail(520, active=False), 42, 1700000010))
        self.assertIsNone(model.starline_timer_sample(detail(520), 42, 1700010000))
        self.assertEqual(model.starline_timer_sample(detail(496), 42, 1700000700, previous=first), tick)

    def test_zont_deadline_only_in_engine_autostart(self):
        base = {"available": True, "state": "enabled",
                "current_mode": {"engine": True, "webasto": False}, "until": 1700000600}
        self.assertEqual(model.zont_state({"io": {"auto-ignition": base}}, True)["remote_start_until"],
                         datetime(2023, 11, 14, 22, 23, 20, tzinfo=timezone.utc))
        for patch_ in ({"state": "disabled"}, {"current_mode": {"engine": False, "webasto": True}},
                       {"available": False}, {"until": "1700000600"}):
            self.assertNotIn("remote_start_until",
                             model.zont_state({"io": {"auto-ignition": {**base, **patch_}}}, True))
        gone = model.zont_state({"io": {"auto-ignition": {"state": "enabling", "available": True,
                                                        "current_mode": {"engine": True}}}}, True)
        self.assertIsNone(gone.get("remote_start"))
        self.assertEqual(gone.get("remote_start_phase"), "starting")
        self.assertNotIn("remote_start_readiness", model.zont_state(
            {"io": {"auto-ignition": base}}, True))

    def test_zont_phase_requires_positive_engine_target_for_starting(self):
        def row(code, target=None, **extra):
            return model.zont_state({"io": {"auto-ignition": {
                "available": True, "state": code, "current_mode": {"engine": target},
                "until": 1700000600, **extra}}}, True)

        for code in ("enabling", "webasto", "webasto-confirmed"):
            starting = row(code, True)
            self.assertEqual(starting.get("remote_start_phase"), "starting")
            self.assertIsNone(starting.get("remote_start"))
            self.assertNotIn("remote_start_until", starting)
            self.assertNotIn("remote_start_phase", row(code))
        self.assertEqual(row("enabled", True).get("remote_start_phase"), "on")
        self.assertEqual(row("disabled").get("remote_start_phase"), "off")
        self.assertEqual(row("webasto", False).get("remote_start_phase"), "off")
        self.assertNotIn("remote_start_phase", row("enabling", False))
        self.assertNotIn("remote_start_phase", row("enabling", True, available="true"))

    def test_zont_block_is_only_from_explicit_provider_evidence(self):
        def row(auto):
            return model.zont_state({"io": {"engine-state": False, "auto-ignition": auto}}, True)

        self.assertEqual(row({"available": False}).get("remote_start_reason"), "provider_disabled")
        self.assertEqual(row({"configuration": {"engine": False}}).get("remote_start_reason"),
                         "engine_start_not_configured")
        self.assertEqual(row({"available": False}).get("remote_start_readiness"), "blocked")
        for missing in ({}, {"available": True}, {"available": 0}, {"configuration": {"engine": "false"}}):
            self.assertNotIn("remote_start_readiness", row(missing))
            self.assertNotIn("remote_start_reason", row(missing))

    def test_pandora_timer_needs_genuine_field_time(self):
        flags = SimpleNamespace(AUTOSTART_ACTIVE=16, ENGINE_RUNNING=4, IGNITION=8,
            LOCKED=1, ALARM=2, DOOR_DRIVER_OPEN=0, DOOR_PASSENGER_OPEN=0,
            DOOR_BACK_LEFT_OPEN=0, DOOR_BACK_RIGHT_OPEN=0, HOOD_OPEN=0, TRUNK_OPEN=0)
        state = SimpleNamespace(latitude=None, longitude=None, fuel=None, is_online=True,
                                bit_state=28, engine_remains=7,
                                last_updated={"engine_remains": 1700000000})
        device = SimpleNamespace(state=state)
        self.assertEqual(model.pandora_state(device, flags)["remote_start_remaining_minutes"], 7)
        state.last_updated = {}
        self.assertNotIn("remote_start_remaining_minutes", model.pandora_state(device, flags))
        state.last_updated = {"engine_remains": 1700000000}
        state.bit_state = 12  # manual engine run is not an autostart session
        self.assertNotIn("remote_start_remaining_minutes", model.pandora_state(device, flags))

    def test_pandora_http_strips_ineligible_counter_but_preserves_data(self):
        unstamped = {"state": 1700000000, "engine_remains": 7,
                     "can": {"engine_remains": 8, "odometer": 33},
                     "heater": {"engine_remains": 9}}
        clean = clients.pandora_timed_data(unstamped)
        self.assertNotIn("engine_remains", clean)
        self.assertEqual(clean["can"], {"odometer": 33})
        self.assertEqual(clean["heater"], {})
        self.assertEqual(unstamped["can"]["engine_remains"], 8)
        valid = {**unstamped, "state_utc": 1700000000}
        self.assertEqual(clients.pandora_timed_data(valid), valid)

    def test_pandora_never_attaches_prior_session_timer_to_restart(self):
        recorded = []
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "42"},
                                        lambda *args: recorded.append(args))
        def put(status, bits_at, minutes=None, mins_at=None):
            data = {"connection_state": "Connected", "remote_start": status}
            if minutes is not None:
                data["remote_start_remaining_minutes"] = minutes
            state = SimpleNamespace(last_updated={"bit_state": bits_at, "engine_remains": mins_at})
            device = SimpleNamespace(state=state)
            key, record = client.record("17", "Test", "Synthetic", data, set(), device)
            client._publish_one(key, record)
            return key
        put(False, 1000)
        key = put(True, 1040, 7, 1010)
        self.assertNotIn("remote_start_remaining_minutes", client.device_states[key])
        self.assertNotIn("remote_start_remaining_minutes", client.field_measured_at[key])
        put(True, 1050, 7, 1010)
        self.assertNotIn("remote_start_remaining_minutes", client.device_states[key])
        put(True, 1050, 6, 1055)
        first = client.field_observed_monotonic[key]["remote_start_remaining_minutes"]
        put(True, 1050, 6, 1055)
        self.assertEqual(client.field_observed_monotonic[key]["remote_start_remaining_minutes"], first)
        self.assertEqual(client.field_measured_at[key]["remote_start_remaining_minutes"].timestamp(), 1055)

    def test_pandora_ws_never_turns_legacy_clock_into_verified_timer_time(self):
        data = {"type": "state", "data": {"state": 1700000000, "engine_remains": 8}}
        self.assertNotIn("engine_remains", clients.pandora_v5_frame(data)["data"])
        data["data"]["state_utc"] = 1700000000
        self.assertEqual(clients.pandora_v5_frame(data)["data"]["engine_remains"], 8)


class PostCommandObservation(unittest.IsolatedAsyncioTestCase):
    async def test_starline_ordinary_followup_exposes_all_states_without_command(self):
        updated = []
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42"},
                                        lambda *args: updated.append(args))
        client._renew = AsyncMock()
        key, record = client.record("17", "Test", "Synthetic", {
            "connection_state": "Connected", "remote_start": False,
            "engine_running": False, "ignition_switch": "EngineOff",
        }, {"AutolaunchOn"}, "17")
        client._publish_one(key, record)
        earlier = client.field_observed_monotonic[key]["remote_start"]
        from time import monotonic
        targets = {key: {"deadline": monotonic()+10, "field": "remote_start"}}
        client._request = AsyncMock(return_value={"devices": [
            {"device_id": "17", "ts_activity": time(),
             "car_state": {"run": True, "ign": True, "r_start": True}},
            {"device_id": "19", "ts_activity": time(),
             "car_state": {"run": False, "ign": False, "r_start": False}},
        ]})
        await client._read_guard_state(targets, {key: earlier})
        client._request.assert_awaited_once_with("GET", "v2/user/42/user_info")
        self.assertIs(client.device_states[key]["remote_start"], True)
        self.assertIs(client.device_states[key]["engine_running"], True)
        self.assertEqual(client.device_states[key]["ignition_switch"], "EngineOn")
        self.assertEqual(len(client.device_states), 1)

    async def test_unrelated_or_replayed_starline_reply_cannot_reage_cached_fields(self):
        from time import monotonic
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42"},
                                        lambda *args: None)
        client._renew = AsyncMock()
        key, record = client.record("17", "Test", "Synthetic", {
            "connection_state": "Connected", "remote_start": True, "engine_running": True,
            "ignition_switch": "EngineOn", "remote_start_remaining_seconds": 520,
        }, {"AutolaunchOff"}, "17")
        client._publish_one(key, record)
        earlier = client.field_observed_monotonic[key]["remote_start"]
        timer_earlier = client.field_observed_monotonic[key]["remote_start_remaining_seconds"]
        stamp = time() - 3
        client._star_activity["17"] = {"ts_activity": stamp}
        targets = {key: {"deadline": monotonic()+10, "field": "remote_start"}}
        client._request = AsyncMock(return_value={"devices": [
            {"device_id": "17", "ts_activity": stamp,
             "car_state": {"run": True, "ign": True, "r_start": True}},
        ]})
        await client._read_guard_state(targets, {key: earlier})
        self.assertEqual(client.field_observed_monotonic[key]["remote_start"], earlier)
        self.assertEqual(client.field_observed_monotonic[key]["remote_start_remaining_seconds"], timer_earlier)
        client._request.return_value["devices"][0]["ts_activity"] = stamp - 1
        client._request.return_value["devices"][0]["car_state"]["r_start"] = False
        await client._read_guard_state(targets, {key: earlier})
        self.assertIs(client.device_states[key]["remote_start"], True)
        client._request.return_value["devices"][0]["ts_activity"] = time()
        await client._read_guard_state(targets, {key: earlier})
        self.assertIs(client.device_states[key]["remote_start"], False)
        self.assertIs(client.device_states[key]["engine_running"], True)
        self.assertNotIn("remote_start_remaining_seconds", client.device_states[key])

    async def test_zont_starting_blocks_both_start_routes_and_keeps_shared_receipt(self):
        from time import monotonic
        client = clients.ZontClient(None, {"provider": "zont", "_account": "test"},
                                    lambda *args: None)
        def row(phase, **options):
            return {"id": "17", "firmware_version": [0, 241],
                    "io": {"engine-state": False, "auto-ignition": {
                "state": phase, "available": True, "current_mode": {"engine": True},
                "configuration": {"engine": True, "webasto": True}, **options}}}
        key, record = client.record("17", "Test", "Synthetic", model.zont_state(row("disabled"), True),
                                    {"AutolaunchOn", "AutolaunchCombined"}, "17")
        client.publish({key: record})
        self.assertTrue(client.command_available(key, "AutolaunchOn"))
        self.assertTrue(client.command_available(key, "AutolaunchCombined"))

        targets = {key: {"deadline": monotonic()+10, "field": None}}
        client._request = AsyncMock(return_value={"devices": [row("enabling")]})
        await client._read_guard_state(targets, {})
        self.assertFalse(client.command_available(key, "AutolaunchOn"))
        client._send = AsyncMock()
        self.assertFalse(await client.send_command(key, "AutolaunchOn"))
        self.assertFalse(await client.send_command(key, "AutolaunchCombined"))
        client._send.assert_not_awaited()
        observed = client.field_observed_at[key]
        self.assertIsNotNone(observed.get("remote_start"))
        self.assertEqual(observed.get("remote_start"), observed.get("remote_start_phase"))
        self.assertIsNone(client.device_states[key].get("remote_start"))

        client._request.return_value = {"devices": [row("disabled", configuration={"engine": False})]}
        await client._read_guard_state(targets, {})
        self.assertEqual(client.device_states[key].get("remote_start_reason"), "engine_start_not_configured")
        self.assertFalse(client.command_available(key, "AutolaunchOn"))
        client._request.return_value = {"devices": [row("disabled")]}
        await client._read_guard_state(targets, {})
        self.assertNotIn("remote_start_readiness", client.device_states[key])
        self.assertTrue(client.command_available(key, "AutolaunchOn"))

    async def test_zont_existing_post_command_read_carries_true_deadline(self):
        from time import monotonic
        client = clients.ZontClient(None, {"provider": "zont", "_account": "test"},
                                    lambda *args: None)
        key, record = client.record("17", "Test", "Synthetic", {
            "connection_state": "Connected", "remote_start": True, "engine_running": True,
            "remote_until": 1700000300,
        }, {"AutolaunchExtend"}, "17")
        client._publish_one(key, record)
        targets = {key: {"deadline": monotonic()+10, "field": None}}
        client._request = AsyncMock(return_value={"devices": [{"id": "17", "io": {
            "engine-state": True, "auto-ignition": {"available": True, "state": "enabled",
            "current_mode": {"engine": True}, "until": 1700000600},
        }}]})
        await client._read_guard_state(targets, {})
        client._request.assert_awaited_once_with("POST", "devices", json={"load_io": True})
        self.assertEqual(client.device_states[key]["remote_until"], 1700000600)
        self.assertEqual(client.device_states[key]["remote_start_until"],
                         datetime(2023, 11, 14, 22, 23, 20, tzinfo=timezone.utc))
