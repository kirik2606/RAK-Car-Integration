"""Real HA lifecycle with a synthetic transport. Never contacts a cloud service."""
import asyncio
import logging
from types import MappingProxyType
from unittest.mock import patch
from homeassistant.bootstrap import async_from_config_dict
from homeassistant import loader
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from custom_components import rak_car

class FakeClient:
    instances = []
    def __init__(self, email, password, state_callback, disconnect_callback, *,
                 session=None, auth_failed_callback=None, catalog_callback=None, allow_commands=False,
                 client_data=None, availability_callback=None):
        self.callback = state_callback
        self.disconnect = disconnect_callback
        self.availability_callback = availability_callback
        self.catalog_callback = catalog_callback
        self.devices_ready = asyncio.Event()
        self.devices = [{"device_id": 101 if email.startswith("first") else 202,
                         "name": "Synthetic vehicle", "model": "Test"}]
        self.field_observed_at = {}
        self.field_observed_monotonic = {}
        self.websocket = None
        self.running = False
        self.stopped = False
        self.instances.append(self)

    async def authenticate(self):
        return True

    async def run(self):
        from datetime import datetime, timezone
        from time import monotonic
        self.running = True
        device = self.devices[0]["device_id"]
        self.catalog_callback(self.devices)
        self.field_observed_at = {device: {"connection_state": datetime.now(timezone.utc),
                                           "speed": datetime.now(timezone.utc)}}
        self.field_observed_monotonic = {device: {"connection_state": monotonic(), "speed": monotonic()}}
        self.callback(device, {"connection_state": "Connected", "speed": 0})
        self.devices_ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.running = False
            self.disconnect()

    def stop(self):
        self.stopped = True

    def command_available(self, *_):
        return False

def entry(email):
    return ConfigEntry(domain="rak_car", title="Synthetic", data={"email": email, "password": "fake"},
                       options={}, source="user", version=1, minor_version=1,
                       unique_id=email, discovery_keys=MappingProxyType({}), subentries_data=None)

async def run():
    logging.basicConfig(level=logging.INFO, force=True)
    hass = HomeAssistant("/config")
    loader.async_setup(hass)
    hass.config.skip_pip = True
    assert await async_from_config_dict({}, hass) is hass
    await hass.async_start()
    # The patch replaces the client only. HA config entries, registry and
    # platform forwarding are genuine, and container network is disabled.
    # No multicast interface exists in the isolated container. The synthetic
    # client never uses HTTP, so replace its session factory too; real HA
    # config entries, platform forwarding and registry remain exercised.
    with patch.object(rak_car, "RakCarClient", FakeClient), patch.object(
        rak_car, "async_get_clientsession", return_value=None
    ):
        one, two = entry("first@example.invalid"), entry("second@example.invalid")
        try:
            await hass.config_entries.async_add(one)
            await hass.config_entries.async_add(two)
            await hass.async_block_till_done()
            assert one.state is ConfigEntryState.LOADED, (one.state, one.reason)
            assert two.state is ConfigEntryState.LOADED, (two.state, two.reason)
            registry = er.async_get(hass)
            original = registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_speed")
            other = registry.async_get_entity_id("sensor", "rak_car", "rak_car_202_speed")
            assert original and other and original != other
            assert float(hass.states.get(original).state) == 0
            # No SIM2 entities for single-SIM or unknown capability devices.
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_sim2_balance") is None
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_202_sim2_balance") is None
            first = FakeClient.instances[0]
            tracker = registry.async_get_entity_id("device_tracker", "rak_car", "rak_car_101_tracker")
            registry.async_update_entity(tracker, name="Owner alias")
            first.devices[0].update(name="Renamed car", model="Updated model")
            first.catalog_callback(first.devices)
            await hass.async_block_till_done()
            registered = registry.async_get(tracker)
            device = dr.async_get(hass).async_get_device_by_identifier(("rak_car", "101"), one.entry_id)
            assert registered.original_name == "Renamed car" and registered.name == "Owner alias"
            assert registered.unique_id == "rak_car_101_tracker"
            assert (device.name, device.model) == ("Renamed car", "Updated model")

            from datetime import datetime, timezone
            from time import monotonic
            sim = {"is_dual_sim": True, "sim_2_is_plugged": True, "balance_sim2": {"value": -1.5, "currency": "RUB"}, "sim_2_vendor": "Synthetic", "gsm_level_sim2": 4}
            paths = ["is_dual_sim", "sim_2_is_plugged", "balance_sim2.value", "balance_sim2.currency", "sim_2_vendor", "gsm_level_sim2"]
            first.field_observed_at[101].update({k: datetime.now(timezone.utc) for k in paths})
            first.field_observed_monotonic[101].update({k: monotonic() for k in paths})
            first.callback(101, {"connection_state": "Connected", "speed": 0, **sim})
            await hass.async_block_till_done()
            sim2 = registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_sim2_balance")
            assert sim2 and float(hass.states.get(sim2).state) == -1.5
            assert hass.states.get(sim2).attributes["currency"] == "RUB"
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_202_sim2_balance") is None
            first.callback(101, {"connection_state": "Connected", "speed": 0, **sim, "sim_2_is_plugged": False})
            await hass.async_block_till_done()
            assert hass.states.get(sim2).state == "unavailable"
            print("PASS: optional SIM2 discovery, single-SIM isolation and removal")
            # No optional hardware entities without a usable reported value.
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_autolaunch_state") is None
            telemetry = {"autolaunch": "Off", "autolaunch_remaining_time": None, "motohour": 10.5,
                         "heater": "NotSupported", "geo_ext": {"gnss_sat_gps": 7, "gnss_dop_h": 1.2}}
            paths = ["autolaunch", "autolaunch_remaining_time", "motohour", "heater", "geo_ext.gnss_sat_gps", "geo_ext.gnss_dop_h"]
            first.field_observed_at[101].update({k: datetime.now(timezone.utc) for k in paths})
            first.field_observed_monotonic[101].update({k: monotonic() for k in paths})
            first.callback(101, {"connection_state": "Connected", "speed": 0, **telemetry})
            await hass.async_block_till_done()
            remote = registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_autolaunch_state")
            assert remote and hass.states.get(remote).state == "Off"
            counter = registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_motor_hours_raw")
            assert counter and float(hass.states.get(counter).state) == 10.5
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_heater_state") is None
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_autolaunch_remaining") is None
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_202_autolaunch_state") is None
            dop = registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_gps_hdop")
            assert dop and registry.async_get(dop).disabled_by is not None
            first.callback(101, {"connection_state": "Connected", "speed": 0, **telemetry, "autolaunch_remaining_time": 0})
            await hass.async_block_till_done()
            remaining = registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_autolaunch_remaining")
            assert remaining and float(hass.states.get(remaining).state) == 0
            print("PASS: optional sensor discovery, null/unsupported suppression, delayed value, disabled diagnostics and vehicle isolation")
            # Test HA's own local-brand resolver, not merely ZIP file presence.
            from homeassistant.components.brands import _read_brand_file
            from PIL import Image
            from io import BytesIO
            from pathlib import Path
            integration = await loader.async_get_integration(hass, "rak_car")
            assert integration.has_branding
            for image in ("icon.png", "logo.png", "dark_icon.png", "dark_logo.png"):
                data = _read_brand_file(Path(integration.file_path) / "brand", image)
                assert data, image
                with Image.open(BytesIO(data)) as png:
                    assert png.format == "PNG" and png.size == (256, 256), image
                    png.verify()
            print("PASS: HA local brand resolution and PNG decode")
            assert hass.states.get(original).attributes["unit_of_measurement"] == "km/h"
            assert hass.services.has_service("rak_car", "reconnect")
            assert await hass.config_entries.async_reload(one.entry_id)
            await hass.async_block_till_done()
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_speed") == original
            assert FakeClient.instances[0].stopped
            # Exercise the actual options flow and a numeric template sensor.
            hass.states.async_set("sensor.synthetic_tank_capacity", 60)
            hass.states.async_set("sensor.synthetic_fuel", 35)
            flow = await hass.config_entries.options.async_init(one.entry_id)
            assert flow["step_id"] == "init", flow
            flow = await hass.config_entries.options.async_configure(
                flow["flow_id"], {"next_step_id": "add_custom_sensor"}
            )
            assert flow["step_id"] == "add_custom_sensor", flow
            definition = {
                "device_id": "101",
                "name": "Free fuel capacity",
                "template": "{{ states('sensor.synthetic_tank_capacity') | float - states('sensor.synthetic_fuel') | float }}",
                "unit": "L",
                "icon": "mdi:gas-station",
            }
            invalid = await hass.config_entries.options.async_configure(
                flow["flow_id"], {**definition, "template": "{{ broken"}
            )
            assert invalid["errors"]["template"] == "invalid_template", invalid
            result = await hass.config_entries.options.async_configure(
                flow["flow_id"], definition
            )
            assert result["type"] == "create_entry", result
            await hass.async_block_till_done()
            sensor_id, = one.options["custom_sensors"]
            unique_id = f"rak_car_custom_{one.entry_id}_{sensor_id}"
            custom = registry.async_get_entity_id("sensor", "rak_car", unique_id)
            assert custom and float(hass.states.get(custom).state) == 25
            assert hass.states.get(custom).attributes["unit_of_measurement"] == "L"
            assert registry.async_get(custom).device_id == registry.async_get(original).device_id
            hass.states.async_set("sensor.synthetic_fuel", 40)
            await hass.async_block_till_done()
            assert float(hass.states.get(custom).state) == 20
            hass.states.async_set("sensor.synthetic_fuel", "unavailable")
            await hass.async_block_till_done()
            assert hass.states.get(custom).state == "unavailable"
            hass.states.async_set("sensor.synthetic_fuel", 45)
            await hass.async_block_till_done()
            assert float(hass.states.get(custom).state) == 15
            assert await hass.config_entries.async_reload(one.entry_id)
            await hass.async_block_till_done()
            assert registry.async_get_entity_id("sensor", "rak_car", unique_id) == custom
            assert float(hass.states.get(custom).state) == 15
            flow = await hass.config_entries.options.async_init(one.entry_id)
            flow = await hass.config_entries.options.async_configure(
                flow["flow_id"], {"next_step_id": "edit_custom_sensor"}
            )
            flow = await hass.config_entries.options.async_configure(
                flow["flow_id"], {"sensor_id": sensor_id}
            )
            result = await hass.config_entries.options.async_configure(
                flow["flow_id"], {**definition, "template": "{{ 60 - (states('sensor.synthetic_fuel') | float) + 1 }}"}
            )
            assert result["type"] == "create_entry", result
            await hass.async_block_till_done()
            assert registry.async_get_entity_id("sensor", "rak_car", unique_id) == custom
            assert float(hass.states.get(custom).state) == 16
            flow = await hass.config_entries.options.async_init(one.entry_id)
            flow = await hass.config_entries.options.async_configure(
                flow["flow_id"], {"next_step_id": "delete_custom_sensor"}
            )
            result = await hass.config_entries.options.async_configure(
                flow["flow_id"], {"sensor_id": sensor_id}
            )
            assert result["type"] == "create_entry", result
            await hass.async_block_till_done()
            assert registry.async_get_entity_id("sensor", "rak_car", unique_id) is None
            assert hass.states.get(custom) is None
            assert registry.async_get_entity_id("sensor", "rak_car", "rak_car_101_speed") == original
            print("PASS: custom sensor options, template updates, errors, persistence, edit and registry deletion")
            assert await hass.config_entries.async_unload(one.entry_id)
            await hass.async_block_till_done()
            assert hass.services.has_service("rak_car", "reconnect")
            assert float(hass.states.get(other).state) == 0
            assert await hass.config_entries.async_unload(two.entry_id)
            await hass.async_block_till_done()
            assert not hass.services.has_service("rak_car", "reconnect")
            assert all(not c.running and c.stopped for c in FakeClient.instances)
            print("PASS: real HA entry setup, two vehicles, reload, registry identity and unload")
        finally:
            await hass.async_stop(force=True)

asyncio.run(run())
