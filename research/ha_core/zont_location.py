"""Offline selected ZONT GNSS -> native HA tracker + sensors. No provider traffic."""
import asyncio
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.components.device_tracker import SourceType
from custom_components.rak_car.const import SENSOR_TYPES
from custom_components.rak_car.coordinator import RakCarDataUpdateCoordinator
from custom_components.rak_car.device_tracker import RakCarDeviceTracker
from custom_components.rak_car.entity_discovery import provider_supports_field
from custom_components.rak_car.provider_clients import ZontClient
from custom_components.rak_car.sensor import RakCarSensor


async def run():
    hass = HomeAssistant("/tmp")
    with patch("custom_components.rak_car.provider_clients.async_get_clientsession", return_value=None):
        client = ZontClient(hass, {"provider": "zont", "_account": "fake"}, lambda *_: None)
    cc = RakCarDataUpdateCoordinator(hass, client)
    client.update, client.catalog_callback = cc.handle_device_update, cc.handle_catalog
    client.location_device_visible = cc.device_visible
    client._provider_polling = True
    key, stamp = client.device_key("17"), int(time.time()) - 31
    async def poll():
        client._request = AsyncMock(side_effect=[
            {"devices": [{"id": 17, "online": True}]},
            {"devices": [{"id": 17, "devtype": "ZTC-Synthetic", "io": {}}]},
            {"responses": [{"device_id": 17, "ok": True}, {"device_id": 17, "ok": True,
                             "gps": [[stamp, 122.0, -31.0, 0, 0]]}]}])
        client.publish(await client.refresh())
        cc._flush(key)
    try:
        await poll()
        t = RakCarDeviceTracker(cc, key, "Synthetic", "Test")
        sensors = [RakCarSensor(cc, key, "Synthetic", "Test", k, *SENSOR_TYPES[k]) for k in ("latitude", "longitude")]
        assert all(provider_supports_field(cc, key, path) for path in ("geo.lat", "geo.lon"))
        assert t.available and t.source_type == SourceType.GPS and (t.latitude, t.longitude) == (-31.0, 122.0)
        assert [x.native_value for x in sensors] == [-31.0, 122.0] and all(x.available for x in sensors)
        observed = t.extra_state_attributes["field_observed_at"]
        assert all(x.extra_state_attributes["vehicle_measured_at"] == datetime.fromtimestamp(stamp, timezone.utc).isoformat()
                   for x in [t, *sensors])
        await poll()
        assert observed == t.extra_state_attributes["field_observed_at"]
        # Expire the original vehicle time even without another HTTP reply.
        with patch("custom_components.rak_car.coordinator.dt_util.utcnow",
                   return_value=datetime.fromtimestamp(stamp + client.max_observation_age, timezone.utc)):
            cc._recompute_stale()
            assert not t.available and not any(x.available for x in sensors)
        cc.hide_device(key)
        await poll()
        assert not t.available and not any(x.available for x in sensors)
        req = client._request.await_args_list[-1].kwargs["json"]["requests"]
        assert [x["data_types"] for x in req] == [["ztc_state"]]
        print("PASS: real HA entities, provider UTC, hidden device, no live connections")
    finally:
        cc.handle_disconnect()

if __name__ == "__main__":
    asyncio.run(run())
