"""Real HA config flow and external client lifecycle; no cloud traffic.

Uses synthetic accounts, synthetic protocol results and actual HA registry.
The real provider API and Python library availability are tested separately.
"""
import asyncio
from unittest.mock import AsyncMock, patch

from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, device_registry as dr

from custom_components import rak_car
from custom_components.rak_car import config_flow, provider_clients
from custom_components.rak_car.provider_clients import ExternalClient


class FakeExternal(ExternalClient):
    async def _authenticate(self):
        self.data["_account"] = "42" if self.provider == "starline" else "synthetic-account"

    async def refresh(self):
        key, record = self.record(
            "123", "Synthetic car", "Test",
            {"connection_state": "Connected", "inside_temp": 0,
             "accum_voltage": 12.5, "guard": "SafeGuardOff",
             "fuel_percent": 60, "geo": {"lat": 51.0, "lon": 4.0}},
            {"GuardOn"}, "123",
        )
        return {key: record}

    async def _send(self, source, command):
        raise AssertionError("This test must never send vehicle commands")


class FakeStarAuth:
    def __init__(self, _session):
        self.calls = 0

    async def application(self, app_id, app_secret):
        assert (app_id, app_secret) == ("fake-app", "fake-secret")
        return "fake-app-token"

    async def login(self, app_token, username, password, sms, captcha_sid, captcha_code):
        assert (app_token, username, password) == ("fake-app-token", "synthetic", "fake-password")
        self.calls += 1
        if self.calls == 1:
            assert sms is None and captcha_code is None
            return "captcha", ("challenge", "https://id.starline.ru/apiV3/captcha/challenge")
        if self.calls == 2:
            assert sms is None and captcha_code == "test-code"
            return "mfa", None
        assert sms == "123456" and captcha_sid == "challenge"
        return "complete", "fake-slid"

    async def exchange(self, slid):
        assert slid == "fake-slid"
        return {"slid": slid, "slnet": "fake-slnet", "user_id": "42", "expires": 9999999999}


async def run():
    hass = HomeAssistant("/config")
    loader.async_setup(hass)
    hass.config.skip_pip = True
    assert await async_from_config_dict({}, hass) is hass
    await hass.async_start()
    manager = hass.config_entries.flow

    async def start(provider):
        flow = await manager.async_init("rak_car", context={"source": "user"})
        assert flow["step_id"] == "user", flow
        return await manager.async_configure(flow["flow_id"], {"provider": provider})

    async def advance(flow, data, step=None):
        result = await manager.async_configure(flow["flow_id"], data)
        if step is not None:
            assert result["step_id"] == step, result
        return result

    try:
        with (
            patch.object(rak_car, "make_external_client", side_effect=FakeExternal),
            patch.object(config_flow, "make_external_client", side_effect=FakeExternal),
            patch.object(config_flow, "StarlineAuth", FakeStarAuth),
            patch.object(config_flow, "load_provider_config", return_value={
                "ZONT_CLIENT_EMAIL": "dev@example.invalid"}),
            patch.object(config_flow, "async_get_clientsession", return_value=None),
            patch.object(provider_clients, "async_get_clientsession", return_value=None),
            patch.object(config_flow, "zont_token", new=AsyncMock(return_value="fake-zont-token")),
        ):
            # Check the legacy provider form without making an account request.
            flow = await start("prizrak")
            assert flow["step_id"] == "prizrak", flow
            manager.async_abort(flow["flow_id"])

            flow = await start("pandora")
            assert flow["step_id"] == "pandora", flow
            result = await advance(flow, {"email": "synthetic", "password": "fake-password"})
            assert result["type"] == "create_entry", result

            flow = await start("starline")
            assert flow["step_id"] == "starline", flow
            assert {key.schema for key in flow["data_schema"].schema} == {"app_id", "app_secret"}
            flow = await advance(flow, {"app_id": "fake-app", "app_secret": "fake-secret"}, "starline_login")
            assert {key.schema for key in flow["data_schema"].schema} == {"email", "password"}
            flow = await advance(flow, {"email": "synthetic", "password": "fake-password"}, "starline_captcha")
            assert flow["description_placeholders"]["captcha_url"].startswith("https://id.starline.ru/")
            flow = await advance(flow, {"captcha_code": "test-code"}, "starline_mfa")
            result = await advance(flow, {"sms_code": "123456"})
            assert result["type"] == "create_entry", result

            flow = await start("zont")
            assert flow["step_id"] == "zont", flow
            assert {key.schema for key in flow["data_schema"].schema} == {"email", "password"}
            result = await advance(flow, {"email": "synthetic", "password": "fake-password"})
            assert result["type"] == "create_entry", result
            config_flow.zont_token.assert_awaited_once_with(None, "synthetic", "fake-password", "dev@example.invalid")
            with patch.object(config_flow, "load_provider_config", return_value={}):
                personal = await start("starline")
                assert personal["step_id"] == "starline", personal
                manager.async_abort(personal["flow_id"])
                missing = await start("zont")
                assert missing["type"] == "abort" and missing["reason"] == "provider_config_missing"

            await hass.async_block_till_done()
            entries = hass.config_entries.async_entries("rak_car")
            assert len(entries) == 3, entries
            registry = er.async_get(hass)
            keys = set()
            for entry in entries:
                assert entry.state is ConfigEntryState.LOADED, (entry.state, entry.reason)
                provider = entry.data["provider"]
                if provider in ("starline", "zont"):
                    assert "password" not in entry.data
                if provider == "starline":
                    assert not {"app_secret", "captcha_code", "sms_code"} & entry.data.keys()
                coordinator = hass.data["rak_car"][entry.entry_id]
                key = coordinator.catalog[0]["device_id"]
                assert key.startswith(provider + "_")
                keys.add(key)
                for suffix, value in (("battery_voltage", 12.5), ("temperature", 0), ("fuel_percent", 60)):
                    entity = registry.async_get_entity_id("sensor", "rak_car", f"rak_car_{key}_{suffix}")
                    assert entity, (provider, suffix)
                    assert float(hass.states.get(entity).state) == value
                assert not registry.async_get_entity_id("sensor", "rak_car", f"rak_car_{key}_fuel_level")
                assert registry.async_get_entity_id("button", "rak_car", f"rak_car_{key}_guard_on")
                assert not registry.async_get_entity_id("button", "rak_car", f"rak_car_{key}_guard_off")
                assert registry.async_get_entity_id("device_tracker", "rak_car", f"rak_car_{key}_tracker")
            assert len(keys) == 3
            removed = next(entry for entry in entries if entry.data["provider"] == "pandora")
            coordinator = hass.data["rak_car"][removed.entry_id]
            key = coordinator.catalog[0]["device_id"]
            device_registry = dr.async_get(hass)
            device = device_registry.async_get_device_by_identifier(("rak_car", key), removed.entry_id)
            assert device is not None
            assert await rak_car.async_remove_config_entry_device(hass, removed, device)
            device_registry.async_remove_device(device.id)
            assert key in removed.options["hidden_devices"]
            assert not coordinator.catalog
            coordinator.client.publish(await coordinator.client.refresh())
            await hass.async_block_till_done()
            assert not coordinator.catalog
            assert device_registry.async_get_device_by_identifier(("rak_car", key), removed.entry_id) is None
            assert await hass.config_entries.async_reload(removed.entry_id)
            await hass.async_block_till_done()
            assert not hass.data["rak_car"][removed.entry_id].catalog
            assert all(hass.data["rak_car"][e.entry_id].catalog for e in entries if e is not removed)
            for entry in entries:
                assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
            assert not hass.data["rak_car"]
            print("PASS: real HA forms, CAPTCHA/SMS, token creation, isolated provider IDs, capabilities, unload")
    finally:
        await hass.async_stop(force=True)


asyncio.run(run())
