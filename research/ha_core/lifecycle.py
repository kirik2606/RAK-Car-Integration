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
                 session=None, auth_failed_callback=None, catalog_callback=None, allow_commands=False):
        self.callback = state_callback
        self.disconnect = disconnect_callback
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
