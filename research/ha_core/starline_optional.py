"""Offline user-visible startup check. Requires HA Core and the real StarLine SDK."""
import asyncio
import tempfile
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from custom_components.rak_car.coordinator import RakCarDataUpdateCoordinator
from custom_components.rak_car.provider_clients import StarlineClient
from custom_components.rak_car.http_transport import CloudError
from custom_components.rak_car.sensor import RakCarSensor


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        hass = HomeAssistant(tmp)
        co = RakCarDataUpdateCoordinator(hass, None)
        with patch("custom_components.rak_car.provider_clients.async_get_clientsession", return_value=object()):
            client = StarlineClient(hass, {"provider": "starline", "starline_session": {
                "user_id": "42", "slnet": "synthetic", "expires": time() + 3600}},
                co.handle_device_update, co.handle_disconnect, co.handle_catalog)
        co.client = client
        raw = {"device_id": 12, "status": 1, "battery": 14.3, "ts_activity": time(),
               "functions": ["state", "obd_params"], "controls": ["arm"],
               "car_state": {"arm": True, "ign": True}}
        client.http = SimpleNamespace(request=AsyncMock(side_effect=[
            ({"code": 200, "devices": [raw], "shared_devices": []}, {}),
            CloudError("Cloud temporarily unavailable", 900, status=429),
        ]))
        await client.authenticate()
        owner = asyncio.create_task(client.run())
        try:
            await asyncio.wait_for(client.devices_ready.wait(), timeout=1)
            key = client.device_key(12)
            voltage = RakCarSensor(co, key, "Synthetic", "Test", "battery_voltage", "Voltage",
                                   "V", None, None, "accum_voltage", None)
            assert voltage.available and voltage.native_value == 14.3
            attrs = voltage.extra_state_attributes
            assert attrs["quality"] == "unverified" and attrs["vehicle_measured_at"] is None
            assert await co.async_request_vehicle_refresh(key, lambda: True) == "deferred"
            assert not client.supports_command(key, "GuardOff")
            assert client.http.request.await_count == 2
            print("PASS: optional 429 -> real SDK -> HA voltage 14.3 V, no fabricated measurement, refresh deferred, zero commands")
        finally:
            client.stop()
            owner.cancel()
            await asyncio.gather(owner, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(run())
