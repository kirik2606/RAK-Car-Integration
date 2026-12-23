"""Offline regression using exact HA-pinned Pandora SDK, no HTTP or real vehicle."""
from types import SimpleNamespace
from time import time
from pandora_cas.account import PandoraOnlineAccount
from pandora_cas.device import PandoraOnlineDevice
from custom_components.rak_car.provider_clients import PandoraStateMergeAccountMixin

class Account(PandoraStateMergeAccountMixin, PandoraOnlineAccount):
    pass

a=Account(session=None)
d=PandoraOnlineDevice(a, {'id':12})
t=int(time())
a._process_ws_state(d, {'state_utc':t-30,'voltage':14.4,'online_mode':1})
a._process_ws_state(d, {'state_utc':t-10,'cabin_temp':11.0})
assert d.state.last_updated['voltage']==t-30
a._process_http_state(d, {'state_utc':t-20,'voltage':14.5})
assert d.state.voltage==14.5 and d.state.interior_temperature==11.0
assert d.state.is_online is True  # no field is not an explicit offline report
a._process_http_state(d, {'state_utc':t-25,'voltage':12.1})
assert d.state.voltage==14.5
a._process_http_state(d, {'voltage':11.1})
assert d.state.voltage==14.5
a._process_ws_state(d, {'state_utc':t+3600,'voltage':10.2})
assert d.state.voltage==14.5
# Equal UTC seconds are common: a polling replay must not roll back a
# value already observed live in that second.
a._process_http_state(d, {'state_utc':t-20,'voltage':12.1})
assert d.state.voltage==14.5
# Wrong-vehicle nested identity is not evidence for the selected vehicle.
a._process_ws_state(d, {'id':13,'state_utc':t-4,'voltage':17.0})
assert d.state.voltage==14.5
a._process_ws_state(d, {'state_utc':t-5,'voltage':14.7})
assert d.state.voltage==14.7 and d.state.last_updated['voltage']==t-5
a._process_http_state(d, {'state_utc':t,'voltage':None,'online':False})
assert d.state.voltage is None and d.state.is_online is False
# Location axes carry truly independent provider clocks.
a._process_ws_state(d, {'state_utc':t-20,'x':20.0,'y':30.0})
a._process_ws_state(d, {'state_utc':t-10,'x':0.0})
assert d.state.latitude==0.0 and d.state.longitude==30.0
assert d.state.last_updated['latitude']==t-10 and d.state.last_updated['longitude']==t-20
a._process_http_state(d, {'y':35.0})
assert d.state.longitude==30.0
a._process_ws_state(d, {'state_utc':t-10,'y':31.0})
assert d.state.longitude==31.0 and d.state.last_updated['longitude']==t-10
a._process_ws_state(d, {'state_utc':t-1,'y':None})
assert d.state.longitude is None and d.state.latitude==0.0
print("PASS: real Pandora SDK 0.0.16 independent UTC clocks, missing vs null and REST/WS order")

# Actual HA coordinator, numeric entities and tracker; provider frames are
# synthetic and local. The tracker must not present a mixed-source position.
import asyncio
import tempfile
from unittest.mock import patch
from homeassistant.core import HomeAssistant
from homeassistant.components.sensor import SensorStateClass
from custom_components.rak_car.coordinator import RakCarDataUpdateCoordinator
from custom_components.rak_car.device_tracker import RakCarDeviceTracker
from custom_components.rak_car.sensor import RakCarSensor
from custom_components.rak_car.provider_clients import PandoraClient
from custom_components.rak_car.provider_model import pandora_state
from pandora_cas.enums import BitStatus

async def coordinate_projection():
    with tempfile.TemporaryDirectory() as tmp:
        hass=HomeAssistant(tmp)
        with patch("custom_components.rak_car.provider_clients.async_get_clientsession", return_value=None):
            client=PandoraClient(hass,{"provider":"pandora","_account":"fake"},lambda *a:None)
        co=RakCarDataUpdateCoordinator(hass,client)
        client.update=co.handle_device_update
        device=PandoraOnlineDevice(a, {"id":24})
        key=client.device_key(24)
        def numeric(axis):
            return RakCarSensor(co,key,"Synthetic","Test",axis,axis,"°",None,None,
                                "geo.lat" if axis=="latitude" else "geo.lon",SensorStateClass.MEASUREMENT)
        lat,lon=numeric("latitude"),numeric("longitude")
        tracker=RakCarDeviceTracker(co,key,"Synthetic","Test")
        stamp=int(time())
        def publish(frame, rest=False):
            if rest:
                _, changes=a._process_http_state(device,frame)
            else:
                _, changes=a._process_ws_state(device,frame)
            _, record=client.record(24,"Synthetic","Test",pandora_state(device,BitStatus),set(),device)
            fresh={path for path, attr in client._OBSERVATION_FIELDS.items() if attr in changes}
            client._publish_one(key,record,fresh=fresh)
            co._flush(key)
        try:
            publish({"state_utc":stamp-20,"online_mode":1,"x":20.0,"y":30.0})
            assert tracker.available and tracker.latitude==20 and tracker.longitude==30
            old_lon=lon.extra_state_attributes.copy()
            publish({"state_utc":stamp-10,"x":0.0})
            assert lat.native_value==0 and lat.available and lon.native_value==30 and lon.available
            assert lon.extra_state_attributes==old_lon
            assert not tracker.available and tracker.latitude is None and tracker.longitude is None
            publish({"y":35.0},rest=True)
            assert lon.native_value==30 and lon.extra_state_attributes==old_lon
            new_lat=lat.extra_state_attributes.copy()
            publish({"state_utc":stamp-10,"y":31.0})
            assert lat.extra_state_attributes==new_lat
            assert tracker.available and tracker.latitude==0 and tracker.longitude==31
            publish({"state_utc":stamp-5,"y":None})
            assert lat.available and lat.native_value==0 and not lon.available and lon.native_value is None
            assert not tracker.available
            # A replay of the explicit unavailable axis cannot resurrect it.
            publish({"state_utc":stamp-10,"y":31.0})
            assert not lon.available and not tracker.available
            publish({"state_utc":stamp-1,"x":0.0,"y":0.0})
            assert tracker.available and tracker.latitude==0 and tracker.longitude==0
            # Stale numeric measurements remain last-known, not a live map.
            from datetime import datetime, timezone, timedelta
            expired=datetime.now(timezone.utc)-timedelta(seconds=client.max_observation_age+1)
            co.measured[key].update({"geo.lat":expired,"geo.lon":expired})
            co._recompute_stale()
            assert lat.available and lon.available
            assert not tracker.available and tracker.latitude is None and tracker.longitude is None
            print("PASS: actual HA independent numerical axes, synchronized map recovery, zero, explicit unknown and stale")
        finally:
            co.handle_disconnect()
            await hass.async_stop(force=True)

asyncio.run(coordinate_projection())
