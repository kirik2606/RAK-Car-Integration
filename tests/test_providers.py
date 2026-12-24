"""Offline multi-provider regressions: no real accounts or vehicle commands."""
import asyncio
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
from time import monotonic, time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "rak_car"
pkg = types.ModuleType("test_rak_providers")
pkg.__path__ = [str(ROOT)]
aio = types.ModuleType("aiohttp")
aio.BasicAuth = lambda username, password: (username, password)
aio.ClientError = type("ClientError", (Exception,), {})
aio.ClientResponseError = type("ClientResponseError", (aio.ClientError,), {})
ha = types.ModuleType("homeassistant")
ha.__path__ = []
helpers = types.ModuleType("homeassistant.helpers")
helpers.__path__ = []
session = types.ModuleType("homeassistant.helpers.aiohttp_client")
session.async_get_clientsession = lambda hass: object()
with patch.dict(sys.modules, {"test_rak_providers": pkg, "aiohttp": aio,
                             "homeassistant": ha, "homeassistant.helpers": helpers,
                             "homeassistant.helpers.aiohttp_client": session}):
    model = importlib.import_module("test_rak_providers.provider_model")
    auth = importlib.import_module("test_rak_providers.provider_auth")
    clients = importlib.import_module("test_rak_providers.provider_clients")


class ModelTests(unittest.TestCase):
    def test_guard_lock_fallback_and_native_precedence(self):
        for guard, lock in (("SafeGuardOn", "Close"), ("SafeGuardOff", "Open")):
            out = model.with_lock_fallback({"guard": guard})
            self.assertEqual(out["central_lock"], lock)
            self.assertEqual(out["central_lock_source"], "derived_from_guard")
        self.assertNotIn("central_lock", model.with_lock_fallback({"guard": None}))
        self.assertNotIn("central_lock", model.with_lock_fallback({"guard": "SafeGuardOn"}, True))
        out = model.with_lock_fallback({"guard": "SafeGuardOn", "central_lock": "Open"})
        self.assertEqual(out["central_lock"], "Open")
        self.assertEqual(out["central_lock_source"], "provider")
        self.assertIsNone(model.with_lock_fallback({"guard": "SafeGuardOn", "central_lock": None})["central_lock"])

    def test_zont_unknown_not_false_and_temperature_assignment(self):
        raw = {"io": {"guard-state": "enabling", "engine-state": False, "hood": None,
                      "trunk": True, "ignition-state": False, "doors": False,
                      "temperature": [{"state": "ok", "value": -12},
                                      {"state": "disconnected", "value": 0}],
                      "gsm-state": {"level": 31}},
               "temperature_conf": {"assignments": ["engine", "cabin"]}}
        result = model.zont_state(raw, True)
        self.assertNotIn("guard", result)
        self.assertNotIn("hood", result)
        self.assertNotIn("inside_temp", result)
        self.assertEqual(result["engine_temp"], -12)
        self.assertIs(result["engine_running"], False)
        self.assertEqual(result["trunk"], "Open")
        self.assertEqual(result["connection_state"], "Connected")
        self.assertEqual(result["gsm_level"], 10)

    def test_starline_fuel_units_and_distinct_engine_state(self):
        device = SimpleNamespace(
            car_state={"arm": True, "run": False, "ign": True, "door": False},
            battery_level=12.4, temp_inner=0, temp_engine=30, online=True,
            position={"x": 51.0, "y": 4.0}, mileage={"val": 123},
            balance={}, gsm_level_percent=80, fuel={"val": 50, "type": "percents"})
        state = model.starline_state(device)
        self.assertEqual(state["fuel_percent"], 50)
        self.assertNotIn("fuel_level", state)
        self.assertIs(state["engine_running"], True)
        self.assertNotIn("remote_start", state)
        self.assertEqual(state["inside_temp"], 0)
        self.assertEqual(state["geo"], {"lat": 51.0, "lon": 4.0})
        device.fuel = {"val": 45, "type": "litres"}
        state = model.starline_state(device)
        self.assertEqual(state["fuel_level"], 45)
        self.assertNotIn("fuel_percent", state)
        device.online = False
        self.assertNotIn("gsm_level", model.starline_state(device))

    def test_starline_v3_can_projection_and_dvr(self):
        raw = {"data": {"device_id": 12, "obd": {"fuel_litres": 23, "fuel_percent": 45, "mileage": 12345, "ts": 1000}}}
        self.assertEqual(model.starline_obd_v3(raw, 12, 1100), ({"fuel_level": 23, "fuel_percent": 45, "route": 12345}, 1000))
        self.assertIsNone(model.starline_obd_v3(raw, 13, 1100))
        self.assertIsNone(model.starline_obd_v3(raw, 12, 900))
        raw["data"]["obd"]["fuel_percent"] = 120
        self.assertNotIn("fuel_percent", model.starline_obd_v3(raw, 12, 1100)[0])
        controls = {"functions": ["state"], "car_state": {}, "controls": ["dvr"]}
        self.assertEqual(model.starline_command_payloads(controls, True), {
            "VideoRecorderOn": {"type": "dvr", "dvr": 1},
            "VideoRecorderOff": {"type": "dvr", "dvr": 0}})
        self.assertEqual(model.starline_command_payloads(controls, False), {})

    def test_starline_controls_are_device_specific_and_directional(self):
        raw = {"functions": ["state"], "car_state": {"arm": False, "r_start": False},
               "controls": [{"type": "arm"}, {"type": "ign_start"}, {"type": "ign_stop"}]}
        commands = model.starline_command_payloads(raw, True)
        self.assertEqual(commands["GuardOff"], {"type": "arm", "arm": 0})
        self.assertEqual(commands["AutolaunchOn"], {"type": "ign_start", "ign_start": 1})
        self.assertEqual(commands["AutolaunchOff"], {"type": "ign_stop", "ign_stop": 1})
        self.assertEqual(model.starline_command_payloads(raw, False), {})
        raw["controls"] = {"arm_stop": {"title": "Synthetic"}}
        self.assertEqual(model.starline_command_payloads(raw, True), {"GuardOff": {"type": "arm_stop", "arm_stop": 1}})
        raw["controls"] = ["disarm_trunk", "poke"]
        self.assertEqual(set(model.starline_command_payloads(raw, True)), {"TrunkOpen", "SearchOn"})
        self.assertEqual(model.starline_command_payloads(raw, False), {})
        raw["controls"] = []
        self.assertEqual(model.starline_command_payloads(raw, True), {})
        self.assertTrue(model.starline_activity_fresh({"ts_activity": 1000}, 1100))
        self.assertFalse(model.starline_activity_fresh({"ts_activity": 1000}, 1800))
        self.assertFalse(model.starline_activity_fresh({}, 1100))

    def test_starline_refresh_reads_and_caches_supported_controls_library(self):
        asyncio.run(self._starline_refresh_reads_and_caches_supported_controls_library())

    async def _starline_refresh_reads_and_caches_supported_controls_library(self):
        class FakeStarlineDevice:
            def update(self, raw):
                self.name = raw.get("alias", "Synthetic")
                self.typename = raw.get("typename", "Synthetic")
                self.online = raw.get("status") == 1
                self.car_state = raw.get("car_state") or {}
                self.position = raw.get("position")
                self.mileage = raw.get("mileage")
                self.balance = raw.get("balance") or {}
                self.gsm_level_percent = raw.get("gsm_lvl")
                self.fuel = None

            def update_obd(self, _):
                return

        package = types.ModuleType("starline")
        package.StarlineDevice = FakeStarlineDevice
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42"},
                                        lambda *_: None)
        client._renew = AsyncMock()
        raw = {"device_id": 12, "alias": "Synthetic", "typename": "Test",
               "status": 1, "ts_activity": time(), "functions": ["state"],
               "car_state": {"arm": False, "r_start": False}}
        user_info = {"devices": [raw], "shared_devices": []}
        library = {"code": 200, "controls": {
            "arm": {"title": "Guard"}, "ign_start": {"title": "Start"},
            "ign_stop": {"title": "Stop"}, "disarm_trunk": {"title": "Trunk"},
            "poke": {"title": "Search"}}}
        client._request = AsyncMock(side_effect=[user_info, library, user_info])
        with patch.dict(sys.modules, {"starline": package}):
            await client.refresh()
            self.assertIn("TrunkOpen", client._star_controls["12"])
            self.assertIn("SearchOn", client._star_controls["12"])
            self.assertEqual(client._request.await_args_list[1].args,
                             ("GET", "device/12/ctrls_library"))
            await client.refresh()

        # The model catalog is cached for six hours, not re-requested on
        # every five-minute telemetry poll.
        self.assertEqual(client._request.await_count, 3)
        self.assertIn("TrunkOpen", client._star_controls["12"])

    def test_zont_heater_only_session_never_stops_engine(self):
        for state_name, engine, webasto, running, allowed in (
                ("disabled", False, False, False, "HeaterOn"),
                ("webasto", False, True, False, "HeaterOff"),
                ("webasto-confirmed", False, True, False, "HeaterOff"),
                ("enabled", True, True, True, None),
                ("webasto", True, True, False, None),
                ("webasto", False, True, True, None)):
            state = model.zont_state({"io": {"engine-state": running, "webasto": False,
                "auto-ignition": {"available": True, "state": state_name,
                    "configuration": {"engine": True, "webasto": True},
                    "current_mode": {"engine": engine, "webasto": webasto}}}}, True)
            self.assertEqual(state["zont_heater_port"], "auto-ignition")
            for action in ("HeaterOn", "HeaterOff"):
                self.assertEqual(model.zont_heater_allowed(state, action), action == allowed)
                if action == allowed:
                    self.assertEqual(model.zont_command("42", action, state=state),
                                     {"device_id": 42, "portname": "auto-ignition", "type": "auto-ignition",
                                      "value": {"state": "webasto" if action == "HeaterOn" else "disabled"}})
                else:
                    with self.assertRaises(ValueError):
                        model.zont_command("42", action, state=state)

    def test_additional_controls_are_explicit_and_no_stop_is_guessed(self):
        raw = {"functions": ["state"], "car_state": {"r_start": False},
               "controls": [{"type": k} for k in ("ign_start", "disarm_trunk", "poke", "webasto")]}
        commands = model.starline_command_payloads(raw, True)
        self.assertEqual(commands["AutolaunchExtend"], {"type": "ign_start", "ign_start": 1})
        self.assertEqual(commands["TrunkOpen"], {"type": "disarm_trunk", "disarm_trunk": 1})
        self.assertEqual(commands["SearchOn"], {"type": "poke", "poke": 1})
        self.assertEqual(commands["HeaterOff"], {"type": "webasto", "webasto": 0})
        self.assertNotIn("SearchOff", commands)
        self.assertFalse(model.extension_allowed({"remote_start": False}, "starline", 1000))
        self.assertTrue(model.extension_allowed({"remote_start": True}, "starline", 1000))
        self.assertFalse(model.extension_allowed({"remote_start": True, "engine_running": False}, "pandora", 1000))
        legacy = model.zont_state({"io": {"webasto": True}}, True)
        self.assertEqual(model.zont_command("42", "HeaterOff", state=legacy)["value"], False)
        state = {"remote_start": True, "engine_running": True, "remote_until": 1250, "zont_firmware_build": 236}
        self.assertEqual(model.zont_command("42", "AutolaunchExtend", state=state, now=1000)["value"],
                         {"state": "delay", "time": 300})
        with self.assertRaises(ValueError):
            model.zont_command("42", "AutolaunchExtend", state=state, now=1300)
        with self.assertRaises(ValueError):
            model.zont_command("42", "SearchOff")

    def test_zont_original_firmware_and_extra_controls(self):
        raw = {"firmware_version": [1, 241], "io": {"siren": False, "engine-state": False,
               "auto-ignition": {"available": True, "state": "disabled",
               "configuration": {"engine": True, "webasto": True}}}}
        state = model.zont_state(raw, True)
        self.assertTrue(state["zont_combined_supported"])
        self.assertEqual(model.zont_command("42", "AutolaunchCombined", state=state)["value"], {"state": "enabled"})
        self.assertEqual(model.zont_command("42", "SirenOn", state=state)["value"], True)
        self.assertEqual(model.zont_command("42", "SirenOff", state=state)["value"], False)
        with self.assertRaises(ValueError):
            model.zont_command("42", "SirenOn", state={})
        for firmware in (235, None):
            self.assertFalse(model.extension_allowed({"remote_start": True, "engine_running": True,
                             "remote_until": 1250, **({"zont_firmware_build": firmware} if firmware is not None else {})}, "zont", 1000))
        self.assertFalse(model.extension_allowed({"remote_start": True, "engine_running": True,
                         "remote_until": 1400, "zont_firmware_build": 236}, "zont", 1000))

    def test_pandora_bitfield_unknown_not_off(self):
        flags = SimpleNamespace(LOCKED=1, ALARM=2, ENGINE_RUNNING=4, IGNITION=8,
                                DOOR_DRIVER_OPEN=16, DOOR_PASSENGER_OPEN=32,
                                DOOR_BACK_LEFT_OPEN=64, DOOR_BACK_RIGHT_OPEN=128,
                                HOOD_OPEN=256, TRUNK_OPEN=512)
        state = SimpleNamespace(latitude=None, longitude=None, fuel=60, bit_state=None,
                                is_online=True, voltage=12.6, engine_rpm=0)
        device = SimpleNamespace(state=state)
        out = model.pandora_state(device, flags)
        self.assertNotIn("guard", out)
        self.assertNotIn("driver_door", out)
        self.assertEqual(out["fuel_percent"], 60)
        state.bit_state = flags.LOCKED | flags.ENGINE_RUNNING
        out = model.pandora_state(device, flags)
        self.assertEqual(out["guard"], "SafeGuardOn")
        self.assertIs(out["engine_running"], True)
        self.assertEqual(out["ignition_switch"], "EngineOff")

    def test_zont_voltage_history_and_source_time(self):
        now = 1735603320
        value = {"ok": True, "ztc_state": {"voltage": [[now - 120, 12.1], [-60, 12.4]]}}
        self.assertEqual(model.latest_zont_voltage(value, now), (now - 60, 12.4))
        for rows in ([[-60, 12.4]], [[now + 5, 12.4]], [[now - 661, 12.4]],
                     [[now - 60, 12.4], [-60, None]], [[now - 60, True]]):
            self.assertIsNone(model.latest_zont_voltage(
                {"ok": True, "ztc_state": {"voltage": rows}}, now))

    def test_zont_command_allowlist(self):
        self.assertEqual(model.zont_command("42", "GuardOff"),
                         {"device_id": 42, "portname": "guard-state",
                          "type": "string", "value": "disabled"})
        self.assertEqual(model.zont_command("42", "AutolaunchOn")["value"], {"state": "engine"})
        with self.assertRaises(ValueError):
            model.zont_command("42", "EngineBlock")


class FakeHTTP:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.replies.pop(0), {}


class AuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_starline_challenges_and_explicit_confirmation(self):
        api = auth.StarlineAuth(None)
        api.http = FakeHTTP([
            {"state": 0, "desc": {"captchaSid": "challenge",
                                 "captchaImg": "http://id.starline.ru/apiV3/captcha/challenge"}},
            {"state": 2, "desc": {"message": "Need confirmation"}},
            {"state": 1, "desc": {"user_token": "synthetic-token"}},
        ])
        result = await api.login("synthetic-app-token", "user", "password")
        self.assertEqual(result, ("captcha", ("challenge",
                         "https://id.starline.ru/apiV3/captcha/challenge")))
        result = await api.login("synthetic-app-token", "user", "password",
                                 captcha_sid="challenge", captcha_code="abc")
        self.assertEqual(result[0], "mfa")
        result = await api.login("synthetic-app-token", "user", "password",
                                 sms="1234", captcha_sid="challenge", captcha_code="abc")
        self.assertEqual(result, ("complete", "synthetic-token"))
        self.assertEqual(len(api.http.calls), 3)
        for method, url, kwargs in api.http.calls:
            self.assertEqual((method, url), ("POST", auth.STAR_ID + "user/login"))
            self.assertEqual(kwargs["headers"], {"token": "synthetic-app-token"})
            self.assertNotIn("params", kwargs)
        self.assertNotIn("smsCode", api.http.calls[0][2]["data"])
        self.assertEqual(api.http.calls[1][2]["data"]["captchaCode"], "abc")
        self.assertEqual(api.http.calls[2][2]["data"]["smsCode"], "1234")
        self.assertNotEqual(api.http.calls[0][2]["data"]["pass"], "password")

    async def test_untrusted_captcha_rejected(self):
        for url in ("https://example.invalid/captcha", "https://id.starline.ru.evil.invalid/apiV3/captcha/x",
                    "https://id.starline.ru@evil.invalid/apiV3/captcha/x"):
            with self.assertRaises(auth.CloudError):
                auth.captcha_link(url)

    async def test_starline_application_two_steps(self):
        api = auth.StarlineAuth(None)
        api.http = FakeHTTP([{"state": 1, "desc": {"code": "challenge"}},
                             {"state": 1, "desc": {"token": "synthetic"}}])
        self.assertEqual(await api.application("app", "secret"), "synthetic")
        self.assertEqual(len(api.http.calls), 2)
        self.assertEqual([call[:2] for call in api.http.calls], [("GET", auth.STAR_ID + "application/getCode"), ("GET", auth.STAR_ID + "application/getToken")])
        self.assertNotEqual(api.http.calls[0][2]["params"]["secret"], "secret")
        self.assertNotEqual(api.http.calls[0][2]["params"]["secret"],
                            api.http.calls[1][2]["params"]["secret"])


class StubClient(clients.ExternalClient):
    async def _send(self, source, command):
        self.sent.append((source, command))
        await self.release.wait()
        return False


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_namespaced_ids_and_no_repeat_after_unknown_outcome(self):
        events = []
        client = StubClient(None, {"provider": "zont", "_account": "owner-a"},
                            lambda key, state: events.append((key, state)))
        client.sent = []
        client.release = asyncio.Event()
        key, record = client.record("12", "Synthetic", "Test",
                                    {"connection_state": "Connected", "inside_temp": 0},
                                    {"GuardOn"}, "12")
        client.publish({key: record})
        self.assertTrue(client.command_available(key, "GuardOn"))
        self.assertFalse(client.command_available(key, "GuardOff"))
        self.assertNotEqual(key, StubClient(None, {"provider": "zont", "_account": "owner-b"},
                                            lambda *_: None).device_key("12"))
        task = asyncio.create_task(client.send_command(key, "GuardOn"))
        await asyncio.sleep(0)
        self.assertFalse(await client.send_command(key, "GuardOn"))
        client.release.set()
        self.assertFalse(await task)
        self.assertEqual(client.sent, [("12", "GuardOn")])
        self.assertEqual(client.command_unknown, 1)
        client.last_seen[key] = monotonic() - client.max_observation_age - 1
        self.assertFalse(client.command_available(key, "GuardOn"))
        client.stop()
        self.assertFalse(client.command_available(key, "GuardOn"))
        self.assertEqual(client.records, {})

    async def test_cancelled_in_flight_command_keeps_only_read_observation(self):
        client = clients.ZontClient(None, {"provider": "zont", "_account": "owner"}, lambda *_: None)
        entered, observed = asyncio.Event(), asyncio.Event()
        client._running = True
        key, record = client.record("12", "Synthetic", "Test",
            {"connection_state": "Connected", "engine_running": False}, {"AutolaunchOn"}, "12")
        client.publish({key: record})
        client.guard_refresh_delay = 0

        async def send(*_):
            entered.set()
            await asyncio.Event().wait()

        async def read(_targets, _before):
            observed.set()

        client._send = AsyncMock(side_effect=send)
        client._read_guard_state = AsyncMock(side_effect=read)
        # An account already busy before the provider call is never queued.
        async with client._io_lock:
            self.assertFalse(await client.send_command(key, "AutolaunchOn"))
        self.assertFalse(client._guard_refresh_pending)
        client._send.assert_not_awaited()

        # The gateway may time out while the cloud already has the request.
        # Let cancellation propagate; reconcile through the existing read path only.
        task = asyncio.create_task(client.send_command(key, "AutolaunchOn"))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        worker = asyncio.create_task(client._guard_refresh_loop())
        try:
            self.assertIn(key, client._guard_refresh_pending)
            await asyncio.wait_for(observed.wait(), 1)
            client._read_guard_state.assert_awaited_once()
            client._send.assert_awaited_once_with("12", "AutolaunchOn")
            self.assertFalse(client.device_states[key]["engine_running"])
        finally:
            client.stop()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_extension_button_available_but_stale_or_stopped_never_dispatches(self):
        client = StubClient(None, {"provider": "pandora", "_account": "a"},
                            lambda *_: None)
        client._send = AsyncMock(return_value=True)
        state = {"connection_state": "Connected", "remote_start": True, "engine_running": True}
        key, record = client.record("12", "Synthetic", "Test", state,
                                    {"AutolaunchExtend"}, "12")
        client.publish({key: record})
        self.assertTrue(client.command_available(key, "AutolaunchExtend"))
        self.assertFalse(client.additional_command_ready(key, "AutolaunchExtend"))
        client.field_observed_monotonic[key]["remote_start"] = monotonic() - client.max_observation_age - 1
        self.assertTrue(client.command_available(key, "AutolaunchExtend"))
        self.assertFalse(client.additional_command_ready(key, "AutolaunchExtend"))
        self.assertFalse(await client.send_command(key, "AutolaunchExtend"))
        _, stopped = client.record("12", "Synthetic", "Test",
                                   {**state, "remote_start": False, "engine_running": False},
                                   {"AutolaunchExtend"}, "12")
        client.publish({key: stopped})
        self.assertTrue(client.command_available(key, "AutolaunchExtend"))
        self.assertFalse(await client.send_command(key, "AutolaunchExtend"))
        client._send.assert_not_awaited()
        client.publish({key: record})
        self.assertTrue(await client.send_command(key, "AutolaunchExtend"))
        client._send.assert_awaited_once_with("12", "AutolaunchExtend")

    async def test_partial_observation_not_refreshed(self):
        client = StubClient(None, {"provider": "pandora", "_account": "a"},
                            lambda *_: None)
        key, first = client.record("12", "Synthetic", "Test",
                                   {"inside_temp": 10, "speed": 0}, set(), "12")
        client.publish({key: first})
        old = client.field_observed_at[key]["inside_temp"]
        _, second = client.record("12", "Synthetic", "Test",
                                  {"inside_temp": 10, "speed": 3}, set(), "12")
        client._publish_one(key, second, fresh=set())
        self.assertEqual(client.field_observed_at[key]["inside_temp"], old)
        self.assertTrue(client.supports_field(key, "speed"))
        _, third = client.record("12", "Synthetic", "Test", {"speed": 3}, set(), "12")
        client.publish({key: third})
        self.assertNotIn("inside_temp", client.field_observed_at[key])
        self.assertTrue(client.supports_field(key, "inside_temp"))


    async def test_actual_provider_command_payloads_and_no_retry(self):
        for cls, provider in ((clients.StarlineClient, "starline"), (clients.ZontClient, "zont")):
            client = cls(None, {"provider": provider, "_account": "42"}, lambda *_: None)
            client._renew = AsyncMock()
            client._request = AsyncMock(return_value={"ok": True})
            if provider == "starline":
                raw = {"functions": ["state"], "car_state": {"arm": False, "ign": False},
                       "controls": [{"type": "arm"}, {"type": "ign"}]}
                client._star_controls["12"] = model.starline_command_payloads(raw, True)
                client._star_activity["12"] = {"ts_activity": time()}
                key, record = client.record("12", "Synthetic", "Test",
                    {"connection_state": "Connected", "engine_running": False},
                    set(client._star_controls["12"]), "12")
                client.publish({key: record})
            for command in ("GuardOn", "GuardOff", "AutolaunchOn", "AutolaunchOff"):
                client._request.reset_mock()
                if provider == "starline":
                    field = "arm" if command.startswith("Guard") else "ign"
                    client._request.return_value = {"device_id": "12", "type": field, "value": int(command.endswith("On")), "cmd_id": "A"*32, "status": 2, "time_start": 1000, "now": 1000}
                accepted = await client._send("12", command)
                self.assertEqual(client._request.await_count, 1)
                args, kwargs = client._request.call_args
                if provider == "starline":
                    field = "arm" if command.startswith("Guard") else "ign"
                    self.assertEqual(args, ("POST", "v2/device/12/async"))
                    self.assertEqual(kwargs["json"], {"type": field, "value": int(command.endswith("On"))})
                    self.assertTrue(accepted)
                else:
                    self.assertEqual(args, ("POST", "set_io_port"))
                    self.assertEqual(kwargs["json"], model.zont_command("12", command))
                    self.assertFalse(accepted)

    async def test_starline_async_poll_identity_and_no_replay(self):
        client = clients.StarlineClient(None, {"provider": "starline", "_account": "42"}, lambda *_: None)
        client._renew = AsyncMock()
        client._star_controls["12"] = {"GuardOn": {"type": "arm", "arm": 1}}
        client._star_activity["12"] = {"ts_activity": time()}
        first = {"device_id": "12", "type": "arm", "value": 1, "cmd_id": "A"*32, "status": 1, "time_start": 1000, "now": 1000}
        client._request = AsyncMock(side_effect=[first, {**first, "status": 2}])
        with patch.object(clients.asyncio, "sleep", new=AsyncMock()):
            self.assertTrue(await client._send("12", "GuardOn"))
        self.assertEqual([call.args for call in client._request.await_args_list],
                         [("POST", "v2/device/12/async"), ("GET", "v2/device/12/async/" + "A"*32)])
        client._request = AsyncMock(return_value={**first, "value": 0})
        with self.assertRaises(clients.CloudError):
            await client._send("12", "GuardOn")
        self.assertEqual(client._request.await_count, 1)
        client._request = AsyncMock(return_value={**first, "status": 4})
        self.assertFalse(await client._send("12", "GuardOn"))
        self.assertEqual(client._request.await_count, 1)
        client._request = AsyncMock(return_value={**first, "time_start": 990})
        self.assertFalse(await client._send("12", "GuardOn"))
        self.assertEqual(client._request.await_count, 1)

    async def test_pandora_command_sent_is_only_cloud_ack(self):
        package = types.ModuleType("pandora_cas")
        package.__path__ = []
        enums = types.ModuleType("pandora_cas.enums")
        enums.CommandID = SimpleNamespace(LOCK=1, UNLOCK=2, START_ENGINE=4, STOP_ENGINE=8,
                                          TRIGGER_TRUNK=35, TRIGGER_HORN=23,
                                          TURN_ON_BLOCK_HEATER=21, TURN_OFF_BLOCK_HEATER=22)
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "42"}, lambda *_: None)
        client.account = SimpleNamespace(BASE_URL="https://example.invalid", access_token="synthetic")
        device = SimpleNamespace(device_id=12, is_online=True)
        client.http = FakeHTTP([{"action_result": {"12": "sent"}}, {"action_result": {"12": "rejected"}}])
        with patch.dict(sys.modules, {"pandora_cas": package, "pandora_cas.enums": enums}):
            self.assertTrue(await client._send(device, "GuardOn"))
            self.assertFalse(await client._send(device, "GuardOff"))
        self.assertEqual(len(client.http.calls), 2)
        self.assertEqual(client.http.calls[0][2]["data"], {"access_token": "synthetic", "id": 12, "command": 1})
        self.assertEqual(client.http.calls[1][2]["data"], {"access_token": "synthetic", "id": 12, "command": 2})
        for action, code in (("AutolaunchExtend", 4), ("TrunkOpen", 35),
                             ("SearchOn", 23), ("HeaterOn", 21), ("HeaterOff", 22)):
            client.http = FakeHTTP([{"action_result": {"12": "sent"}}])
            with patch.dict(sys.modules, {"pandora_cas": package, "pandora_cas.enums": enums}):
                self.assertTrue(await client._send(device, action))
            self.assertEqual(len(client.http.calls), 1)
            self.assertEqual(client.http.calls[0][2]["data"], {"access_token": "synthetic", "id": 12, "command": code})

    async def test_polling_providers_guard_read_uses_cloud_only(self):
        cases = [
            (clients.StarlineClient, {"devices": [{"device_id": 12, "ts_activity": time(), "car_state": {"arm": True}}]},
             "GET", "v2/user/42/user_info"),
            (clients.ZontClient, {"devices": [{"id": 12, "io": {"guard-state": "enabled"}}]},
             "POST", "devices"),
        ]
        for cls, response, method, path in cases:
            provider = "starline" if cls is clients.StarlineClient else "zont"
            client = cls(None, {"provider": provider, "_account": "42"}, lambda *_: None)
            client._renew = AsyncMock()
            client._request = AsyncMock(return_value=response)
            key, record = client.record("12", "Synthetic", "Test",
                {"guard": "SafeGuardOff", "inside_temp": 5}, {"GuardOn"}, "12")
            client.publish({key: record})
            before = {key: client.field_observed_monotonic[key]["guard"]}
            temp = client.field_observed_at[key]["inside_temp"]
            await client._read_guard_state({key: {"deadline": monotonic()+1}}, before)
            self.assertEqual(client.device_states[key]["guard"], "SafeGuardOn")
            self.assertEqual(client.device_states[key]["central_lock"], "Close")
            self.assertEqual(client.field_observed_at[key]["inside_temp"], temp)
            self.assertEqual(client._request.await_count, 1)
            self.assertEqual(client._request.call_args.args, (method, path))

    def test_pandora_cloud_receipt_does_not_make_old_state_current(self):
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "owner"}, lambda *_: None)
        device = SimpleNamespace(device_id=12, state=SimpleNamespace(state_timestamp_utc=time()-600,
            last_updated={"bit_state": int(time()-600)}))
        key, record = client.record(12, "Synthetic", "Test",
            {"guard": "SafeGuardOff", "connection_state": "Connected"}, {"GuardOn"}, device)
        client.publish({key: record})
        self.assertEqual(client.command_availability_reason(key, "GuardOn"), "stale")
        self.assertLess(client.field_measured_at[key]["guard"].timestamp(), time()-590)
        device.state.state_timestamp_utc = time()
        self.assertEqual(client.command_availability_reason(key, "GuardOn"), "available")
        device.state.state_timestamp_utc = None
        self.assertEqual(client.command_availability_reason(key, "GuardOn"), "stale")

    async def test_pandora_wakeup_only_explicit_offline_and_rate_limited(self):
        errors = types.ModuleType("pandora_cas.errors")
        errors.AuthenticationError = type("AuthenticationError", (Exception,), {})
        package = types.ModuleType("pandora_cas")
        package.__path__ = []
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "owner"}, lambda *_: None)
        wake = AsyncMock()
        client.account = SimpleNamespace(async_wake_up_device=wake)
        client._running = True
        client.records = {
            "offline": ({}, {"connection_state": "Disconnected"}, set(), SimpleNamespace(device_id=12)),
            "online": ({}, {"connection_state": "Connected"}, set(), SimpleNamespace(device_id=13)),
            "unknown": ({}, {}, set(), SimpleNamespace(device_id=14)),
        }
        with patch.dict(sys.modules, {"pandora_cas": package, "pandora_cas.errors": errors}):
            await client._wake_offline()
            await client._wake_offline()
        wake.assert_awaited_once_with(12)
        self.assertEqual(client.records["offline"][1]["connection_state"], "Disconnected")

    def test_pandora_v5_state_wire_format(self):
        frame = {"type": "state", "data": {"dev_id": 12, "state": 1700000000, "online_mode": 2}}
        adapted = clients.pandora_v5_frame(frame)
        self.assertEqual(adapted["data"]["state_utc"], 1700000000)
        self.assertEqual(adapted["data"]["online_mode"], 1)
        self.assertNotIn("state_utc", frame["data"])
        self.assertEqual(clients.pandora_v5_frame({"type": "command", "data": {"result": 0}})["type"], "command")

    async def test_pandora_stream_reconnects_when_vehicle_returns_online(self):
        errors = types.ModuleType("pandora_cas.errors")
        errors.AuthenticationError = type("AuthenticationError", (Exception,), {})
        package = types.ModuleType("pandora_cas")
        package.__path__ = []
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "owner"},
                                       lambda *_: None)
        captured = {}

        async def listen(**kwargs):
            captured.update(kwargs)
            raise asyncio.CancelledError

        client.account = SimpleNamespace(async_listen_for_updates=listen, async_check_access_token=AsyncMock())
        with patch.dict(sys.modules, {"pandora_cas": package, "pandora_cas.errors": errors}):
            with self.assertRaises(asyncio.CancelledError):
                await client.run()
        self.assertIs(captured["reconnect_on_device_online"], True)
        self.assertIs(captured["auto_reauth"], False)
        self.assertIs(captured["auto_restart"], False)
        self.assertEqual(captured["effective_read_timeout"], 180.0)

    async def test_pandora_transient_reconnect_and_retry_after(self):
        errors = types.ModuleType("pandora_cas.errors")
        errors.AuthenticationError = type("AuthenticationError", (Exception,), {})
        package = types.ModuleType("pandora_cas")
        package.__path__ = []
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "owner"},
                                       lambda *_: None)
        listen = AsyncMock(side_effect=[OSError("synthetic transport loss"),
            clients.CloudError("Cloud temporarily unavailable", 900, status=429), asyncio.CancelledError()])
        client.account = SimpleNamespace(async_listen_for_updates=listen, async_check_access_token=AsyncMock())
        client.refresh = AsyncMock(return_value={})
        wait = AsyncMock()
        with patch.dict(sys.modules, {"pandora_cas": package, "pandora_cas.errors": errors}), \
                patch.object(clients.asyncio, "sleep", wait), patch.object(clients, "uniform", return_value=0):
            with self.assertRaises(asyncio.CancelledError):
                await client.run()
        self.assertEqual([call.args[0] for call in wait.await_args_list], [15, 900])
        self.assertEqual(client.refresh.await_count, 2)
        self.assertEqual(listen.await_count, 3)

    async def test_engine_and_additional_refresh_targets(self):
        for provider, cls in (("starline", clients.StarlineClient), ("zont", clients.ZontClient), ("pandora", clients.PandoraClient)):
            client = cls(None, {"provider": provider, "_account": "owner"}, lambda *_: None)
            client._schedule_guard_refresh(12, "AutolaunchOn")
            key = client.device_key(12)
            pending = client._guard_refresh_pending[key]
            field = "remote_start" if provider == "starline" else "engine_running"
            self.assertEqual(pending["field"], field)
            client.device_states[key] = {field: True}
            client.field_observed_monotonic[key] = {field: pending["sent"] + 1}
            if provider == "pandora":
                self.assertFalse(client._guard_confirmed(key, pending))
                client.field_measured_at[key] = {field: datetime.fromtimestamp(pending["sent_wall"] + 1, timezone.utc)}
            elif provider == "starline":
                self.assertFalse(client._guard_confirmed(key, pending))
                source_time = int(pending["sent_wall"]) + 1
                with patch.object(clients,"time",return_value=source_time+1), patch.object(
                        clients,"monotonic",return_value=pending["sent"]+2):
                    snapshot, fresh = client._star_merge("12", {"ts_activity":source_time,
                        "car_state":{"r_start":True,"ts":source_time}}, {field:True})
                    _, record = client.record("12","Synthetic","Test",snapshot,set(),"12")
                    client._publish_one(key,record,fresh=fresh)
            self.assertTrue(client._guard_confirmed(key, pending))
            client._schedule_guard_refresh(12, "HeaterOn")
            pending = client._guard_refresh_pending[key]
            self.assertFalse(client._guard_confirmed(key, pending))
            pending["attempts"] = 1
            self.assertTrue(client._guard_confirmed(key, pending))

    async def test_pandora_guard_read_window_and_early_confirmation(self):
        errors = types.ModuleType("pandora_cas.errors")
        errors.PandoraOnlineException = type("PandoraOnlineException", (Exception,), {})
        errors.AuthenticationError = type("AuthenticationError", (Exception,), {})
        package = types.ModuleType("pandora_cas")
        package.__path__ = []
        client = clients.PandoraClient(None, {"provider": "pandora", "_account": "owner"},
                                       lambda *_: None)
        # Drive real production retry scheduling with an explicit logical
        # clock and synchronization. CPU scheduling must not consume the
        # simulated command's 20s observation window.
        clock = [100.0]
        reads = asyncio.Queue()
        key, record = client.record(12, "Synthetic", "Test",
            {"guard": "SafeGuardOff", "connection_state": "Connected"}, {"GuardOn"}, 12)
        client._running = True
        device = SimpleNamespace(device_id=12, state=None)

        async def read_then_confirm(**kwargs):
            reads.put_nowait(clock[0])
            if client.account.async_request_updates.await_count == 2:
                return {12: {"bit_state": 1}}, []
            return {}, []

        async def read_without_confirmation(**kwargs):
            reads.put_nowait(clock[0])
            return {}, []

        client.account = SimpleNamespace(devices={12: device},
            async_request_updates=AsyncMock(side_effect=read_then_confirm))

        def update(device, state, changes):
            _, new = client.record(12, "Synthetic", "Test",
                {"guard": "SafeGuardOn", "connection_state": "Connected"}, {"GuardOn"}, 12)
            client._publish_one(key, new, fresh={"guard", "central_lock"})
            pending = client._guard_refresh_pending[key]
            client.field_measured_at[key] = {"guard": datetime.fromtimestamp(pending["sent_wall"] + 1, timezone.utc)}

        async def advance_to(expected):
            clock[0] = expected
            client._guard_refresh_event.set()
            # Timeout is a watchdog for a genuinely stalled worker, not a
            # fixed delay that decides whether a retry fits in the window.
            self.assertEqual(await asyncio.wait_for(reads.get(), 10), expected)

        async def await_completion():
            async with asyncio.timeout(10):
                while client._guard_refresh_pending:
                    await asyncio.sleep(0)

        client._state_changed = update
        with patch.dict(sys.modules, {"pandora_cas": package, "pandora_cas.errors": errors}), patch.object(clients, "monotonic", side_effect=lambda: clock[0]):
            client.publish({key: record})
            worker = asyncio.create_task(client._guard_refresh_loop())
            try:
                client._schedule_guard_refresh(12, "GuardOn")
                await advance_to(101.0)
                await advance_to(106.0)
                await await_completion()
                self.assertEqual(client.account.async_request_updates.await_count, 2)
                self.assertEqual(client.device_states[key]["central_lock"], "Close")
                self.assertFalse(client._guard_refresh_pending)
                # The next command starts after the previous observation
                # window/cooldown; it receives all three permitted reads.
                clock[0] = 130.0
                client.account.async_request_updates = AsyncMock(side_effect=read_without_confirmation)
                client._schedule_guard_refresh(12, "GuardOff")
                await advance_to(131.0)
                await advance_to(136.0)
                await advance_to(141.0)
                await await_completion()
                self.assertEqual(client.account.async_request_updates.await_count, 3)
                self.assertEqual(client.device_states[key]["central_lock"], "Close")
                self.assertFalse(client._guard_refresh_pending)
                self.assertTrue(reads.empty())
            finally:
                client.stop()
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
