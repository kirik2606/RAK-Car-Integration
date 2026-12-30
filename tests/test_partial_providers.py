"""Partial, replay and independent-field regressions: no provider traffic."""
import sys
import types
from datetime import datetime, timezone
from time import time, monotonic
import unittest
from unittest.mock import AsyncMock, patch
from test_starline_optional import Device
from test_providers import clients as C

class PartialProviders(unittest.IsolatedAsyncioTestCase):
    async def test_presence_starline_fences_old_and_equal_online_after_offline(self):
        c=C.StarlineClient(None,{'provider':'starline','_account':'fake'},lambda *a:None)
        c._renew=AsyncMock(); key=c.device_key(12); now=int(time())
        async def run(status, activity):
            c._request=AsyncMock(return_value={'devices':[{'device_id':12,'functions':[], 'status':status, 'ts_activity':activity,'synthetic_voltage':13.0}],'shared_devices':[]})
            with patch.dict(sys.modules,{'starline':types.SimpleNamespace(StarlineDevice=Device)}):
                c.publish(await c.refresh(),fresh=c.fresh_paths)
            return c.device_states[key].get('connection_state')
        self.assertEqual(await run(1,now-30),'Connected')
        self.assertEqual(await run(0,now-20),'Disconnected')
        observed=c.field_observed_at[key]['connection_state']
        self.assertEqual(await run(1,now-30),'Disconnected')
        self.assertEqual(await run(1,now-20),'Disconnected')
        self.assertEqual(await run(0,now-20),'Disconnected')
        self.assertEqual(c.field_observed_at[key]['connection_state'], observed)
        self.assertIsNone(await run(None,now-20))
        self.assertIsNone(await run(1,now-20))
        self.assertEqual(await run("1",now-10),'Connected')
        self.assertEqual(c.connection_activity_at(key).timestamp(),now-10)
        self.assertEqual(await run(0.0,now-5),'Connected')
        self.assertEqual(c.connection_activity_at(key).timestamp(),now-10)

    def test_explicit_presence_contract(self):
        from test_providers import model
        from datetime import timedelta
        now=datetime.now(timezone.utc); before=now-timedelta(seconds=10)
        false=model.provider_presence('pandora','Disconnected',now,measured=before)
        self.assertEqual(false, {'online':False,'observed_at':before.isoformat(),'basis':'pandora_status'})
        self.assertIsNone(model.provider_presence('pandora','Disconnected',now))
        self.assertIsNone(model.provider_presence('prizrak','Disconnected',now,measured=before))
        self.assertIsNone(model.provider_presence('zont','unknown',now))
        self.assertEqual(model.provider_presence('zont','Disconnected',now)['observed_at'],now.isoformat())
        self.assertIsNone(model.provider_presence('starline','Disconnected',now))
        star=model.provider_presence('starline','Disconnected',now,activity=before)
        self.assertEqual(star['activity_at'],before.isoformat())
        self.assertEqual(star['observed_at'],now.isoformat())

    async def test_starline_partial_optional_error_retains_timer_and_old_clocks(self):
        c=C.StarlineClient(None,{'provider':'starline','_account':'fake'},lambda *a:None)
        k=c.device_key(12); c._renew=AsyncMock()
        now=int(time())
        def row(at,car):
            return {'devices':[{'device_id':12,'status':1,'ts_activity':at,'functions':['obd_params'],
                                'car_state':car,'synthetic_voltage':13.0}],'shared_devices':[]}
        async def run(at,car,detail=None):
            c._request=AsyncMock(side_effect=[row(at,car)]+([detail] if detail else []))
            with patch.dict(sys.modules,{'starline':types.SimpleNamespace(StarlineDevice=Device)}), patch.object(C,'time',return_value=at):
                c.publish(await c.refresh(),fresh=c.fresh_paths)
        await run(now,{'r_start':True,'ign':True},{'data':{'device_id':12,'state':{'r_start':True,'r_start_timer':500,'ts':now},'obd':{'ts':now,'mileage':123,'fuel_percent':56}}})
        initial=dict(c.field_observed_at[k]); c._next_obd=0
        await run(now+1,{'r_start':True,'ign':True},C.CloudError("transient",12,status=429))
        self.assertEqual(c.device_states[k]['remote_start_remaining_seconds'],500)
        self.assertEqual(c.field_observed_at[k]['remote_start_remaining_seconds'],initial['remote_start_remaining_seconds'])
        self.assertEqual(c.device_states[k]['route'],123)
        await run(now+2,{'ign':True})
        self.assertIs(c.device_states[k]['remote_start'],True)
        await run(now+3,{'r_start':False})
        self.assertNotIn('remote_start_remaining_seconds',c.device_states[k])

    async def test_starline_future_activity_and_independent_fields(self):
        c=C.StarlineClient(None,{'provider':'starline','_account':'fake'},lambda *a:None)
        c._renew=AsyncMock();k=c.device_key(12);now=int(time())
        async def run(at,car):
            c._request=AsyncMock(return_value={'devices':[{'device_id':12,'status':1,'ts_activity':at,'functions':[],
                                  'car_state':car,'synthetic_voltage':13.0}],'shared_devices':[]})
            c.publish(await c.refresh(),fresh=c.fresh_paths)
        with patch.dict(sys.modules,{'starline':types.SimpleNamespace(StarlineDevice=Device)}):
            await run(now-30,{'ign':False})
            await run(now-10,{'r_start':True})
            await run(now-20,{'ign':True})
            self.assertIs(c.device_states[k]['engine_running'],True)
            await run(now+3600,{'ign':False})
            await run(now-5,{'ign':False})
            self.assertIs(c.device_states[k]['engine_running'],False)

    async def test_starline_explicit_null_and_missing_account_status_are_distinct(self):
        c=C.StarlineClient(None,{'provider':'starline','_account':'fake'},lambda *a:None)
        c._renew=AsyncMock();k=c.device_key(12);now=int(time())
        class RealShapeDevice(Device):
            def update(self, row):
                self.online = row["status"] == 1
                self.battery_level = row.get("battery")
                self.car_state = row.get("car_state") or {}
                self.balance = (row.get("balance") or {}).get("active")
        async def run(row):
            c._request=AsyncMock(return_value={'devices':[{'device_id':12,'functions':[], **row}],'shared_devices':[]})
            c.publish(await c.refresh(),fresh=c.fresh_paths)
        with patch.dict(sys.modules,{'starline':types.SimpleNamespace(StarlineDevice=RealShapeDevice)}):
            await run({'status':1,'battery':13.0,'ts_activity':now-20,'balance':{'active':{'value':100,'currency':'RUB'}}})
            receipt=c.field_observed_at[k]['connection_state']
            await run({'ts_activity':now-10,'balance':{'active':{'value':90}}})
            self.assertEqual(c.device_states[k]['accum_voltage'],13.0)
            self.assertEqual(c.device_states[k]['balance'],{'value':90,'currency':'RUB'})
            self.assertEqual(c.field_observed_at[k]['connection_state'],receipt)
            await run({'battery':None,'ts_activity':now})
            self.assertNotIn('accum_voltage',c.device_states[k])

    async def test_zont_presence_catalog_status_is_typed_not_retained_io(self):
        c=C.ZontClient(None,{'provider':'zont','_account':'fake'},lambda *a:None)
        key=c.device_key(12)
        async def run(row):
            c._request=AsyncMock(side_effect=[{'devices':[{'id':12,**row}]},
                {'devices':[{'id':12,'devtype':'ZTC-700','io':{'engine-state':False}}]}, {'responses':[]}])
            c.publish(await c.refresh(),fresh=c.fresh_paths)
        await run({'online':False})
        original=c.field_observed_at[key]['connection_state']
        self.assertEqual(c.device_states[key]['connection_state'],'Disconnected')
        await run({})
        self.assertEqual(c.field_observed_at[key]['connection_state'],original)
        await run({'online':0})
        self.assertNotIn('connection_state',c.device_states[key])
        await run({'online':True})
        self.assertEqual(c.device_states[key]['connection_state'],'Connected')

    async def test_zont_old_history_preserves_valid_gps_and_voltage(self):
        c=C.ZontClient(None,{'provider':'zont','_account':'fake'},lambda *a:None)
        k=c.device_key(12);c._provider_polling=True;c.location_device_visible=lambda k:True
        t=int(time())
        async def run(at,ts,loc,bat):
            c._request=AsyncMock(side_effect=[{'devices':[{'id':12,'online':True}]},{'devices':[{'id':12,'devtype':'ZTC-700','io':{'engine-state':True}}]}, {'responses':[{'device_id':12,'ok':True,'ztc_state':{'voltage':[[ts,bat]]}},{'device_id':12,'ok':True,'gps':[[ts,loc,10,0,0]]}]}])
            with patch.object(C,'time',return_value=at):
                c.publish(await c.refresh(), fresh=getattr(c,'fresh_paths',None))
        await run(t,t-10,32,14.4); old=dict(c.field_observed_at[k])
        await run(t+1,t-40,31,12.2)
        self.assertEqual(c.device_states[k]['geo'],{'lat':10,'lon':32})
        self.assertEqual(c.device_states[k]['accum_voltage'],14.4)
        self.assertEqual(c.field_observed_at[k]['accum_voltage'],old['accum_voltage'])
        self.assertEqual(c.field_observed_at[k]['geo.lat'],old['geo.lat'])

    async def test_zont_explicit_dated_null_is_not_missing_history(self):
        c=C.ZontClient(None,{'provider':'zont','_account':'fake'},lambda *a:None)
        k=c.device_key(12);t=int(time())
        async def run(at,rows):
            c._request=AsyncMock(side_effect=[{'devices':[{'id':12,'online':True}]},{'devices':[{'id':12,'devtype':'ZTC-700','io':{'engine-state':True}}]}, {'responses':[{'device_id':12,'ok':True,'ztc_state':rows}]}])
            with patch.object(C,'time',return_value=at):
                c.publish(await c.refresh(), fresh=c.fresh_paths)
        await run(t,{'voltage':[[t-10,14.4]]})
        await run(t+1,{})
        self.assertEqual(c.device_states[k]['accum_voltage'],14.4)
        await run(t+2,{'voltage':[[t-5,None]]})
        self.assertNotIn('accum_voltage',c.device_states[k])
        await run(t+3,{'voltage':[[t-10,14.4]]})
        self.assertNotIn('accum_voltage',c.device_states[k])
        await run(t+4,{'voltage':[[t,13.7]]})
        self.assertEqual(c.device_states[k]['accum_voltage'],13.7)

    async def test_revoked_starline_manual_read_cannot_poison_field_cache(self):
        c=C.StarlineClient(None,{'provider':'starline','_account':'fake'},lambda *a:None)
        k,r=c.record(12,'Fake','Test',{'connection_state':'Connected','engine_running':False},set(),12)
        c.publish({k:r})
        c._running=True
        allowed=True
        c._star_field_activity={'12':{'engine_running':100}}
        async def refresh():
            nonlocal allowed
            c._star_field_activity['12']['engine_running']=200
            c._star_timers['12']=(200,60)
            allowed=False
            return {}
        c.refresh=refresh
        self.assertEqual(await c.async_request_vehicle_refresh(k, lambda:allowed),'accepted')
        await c._manual_telemetry_task
        self.assertEqual(c._star_field_activity['12']['engine_running'],100)
        self.assertNotIn('12',c._star_timers)
        self.assertIs(c.device_states[k]['engine_running'],False)

    async def test_zont_post_guard_read_applies_other_fields_without_replay(self):
        c=C.ZontClient(None,{'provider':'zont','_account':'fake'},lambda *a:None)
        k,r=c.record(12,'Fake','ZTC-700',{'guard':'SafeGuardOff','engine_running':False},set(),12)
        c.publish({k:r})
        c._request=AsyncMock(return_value={'devices':[{'id':12,'io':{'guard-state':'enabled','engine-state':True}}]})
        await c._read_guard_state({k:{'field':'guard','deadline':monotonic()+15}}, {k:c.field_observed_monotonic[k]['guard']})
        self.assertIs(c.device_states[k]['engine_running'],True)
        self.assertEqual(c._request.await_count,1)

    async def test_pandora_independent_axes_preserve_sibling_clock_without_losing_valid_field(self):
        c=C.PandoraClient(None,{'provider':'pandora','_account':'fake'},lambda *a:None)
        k=c.device_key(12);t=int(time())
        def publish(lat,lon,volts,stamps,fresh=None):
            src=types.SimpleNamespace(state=types.SimpleNamespace(last_updated=stamps))
            geo={p:v for p,v in (("lat",lat),("lon",lon)) if v is not None}
            record=({}, {'geo':geo,'accum_voltage':volts},set(),src)
            c._publish_one(k,record,fresh=fresh)
        publish(20,30,14.4,{'latitude':t-5,'longitude':t-5,'voltage':t-5})
        original=dict(c.field_observed_at[k]); mono=dict(c.field_observed_monotonic[k])
        measured=dict(c.field_measured_at[k])
        publish(0,35,14.4,{'latitude':t-3,'longitude':None,'voltage':t-5})
        self.assertEqual(c.device_states[k]['geo'],{'lat':0,'lon':30})
        for axis in ('geo.lon','accum_voltage'):
            self.assertEqual(c.field_observed_at[k][axis],original[axis])
            self.assertEqual(c.field_observed_monotonic[k][axis],mono[axis])
            self.assertEqual(c.field_measured_at[k][axis],measured[axis])
        self.assertEqual(c.field_measured_at[k]['geo.lat'].timestamp(),t-3)
        receipt=c.field_observed_at[k]['geo.lat']
        publish(0,31,14.4,{'latitude':t-3,'longitude':t-3,'voltage':t-5},fresh={'geo.lon'})
        self.assertEqual(c.device_states[k]['geo'],{'lat':0,'lon':31})
        self.assertEqual(c.field_measured_at[k]['geo.lat'].timestamp(),t-3)
        self.assertEqual(c.field_measured_at[k]['geo.lon'].timestamp(),t-3)
        self.assertEqual(c.field_observed_at[k]['geo.lat'],receipt)
        self.assertEqual(c.field_observed_at[k]['accum_voltage'],original['accum_voltage'])
        publish(0,None,14.4,{'latitude':t-3,'longitude':t-1,'voltage':t-5},fresh={'geo.lon'})
        self.assertEqual(c.device_states[k]['geo'],{'lat':0})
        self.assertNotIn('geo.lon',c.field_observed_at[k])

    async def test_pandora_publication_rejects_old_field_value(self):
        c=C.PandoraClient(None,{'provider':'pandora','_account':'fake'},lambda *a:None)
        k=c.device_key(12);t=int(time())
        for stamp,voltage in ((t,14.4),(t-10,12.2)):
            src=types.SimpleNamespace(state=types.SimpleNamespace(last_updated={'voltage':stamp}))
            c._publish_one(k,({}, {'accum_voltage':voltage},set(),src),fresh={'accum_voltage'})
        self.assertEqual(c.device_states[k]['accum_voltage'],14.4)
        self.assertEqual(c.field_measured_at[k]['accum_voltage'].timestamp(),t)
