"""Cross-provider request isolation and field provenance. All I/O is synthetic."""
import asyncio
import sys
import types
import unittest
from time import time, monotonic
from unittest.mock import AsyncMock, Mock, patch
from test_providers import clients as C
from test_starline_optional import Device

class AuditProviders(unittest.IsolatedAsyncioTestCase):
    def client(self, cls, provider):
        c=cls(None, {"provider":provider,"_account":"qa"}, lambda *args:None)
        c._running=True
        return c

    async def test_c15_c19_same_second_conflict_independent_fields_and_manual_receipt(self):
        c=self.client(C.StarlineClient,"starline"); k=c.device_key("12"); t=int(time())-30
        def post(stamp, activity, **car):
            state,fresh=c._star_merge("12",{"ts_activity":activity,"car_state":{"ts":stamp,**car}}, C.starline_status(car))
            _, r=c.record("12","Test","Test",state,set(),"12"); c.fresh_paths={k:fresh}
            return r
        first=post(t,t,r_start=True); c.publish({k:first},fresh=c.fresh_paths)
        old=c.field_observed_at[k]["remote_start"]
        conflict=post(t,t+1,r_start=False,ign=True); c.publish({k:conflict},fresh=c.fresh_paths)
        self.assertIs(c.device_states[k]["remote_start"],True)
        self.assertIs(c.device_states[k]["engine_running"],True)
        self.assertEqual(c.field_observed_at[k]["remote_start"],old)
        newer=post(t+5,t+6,r_start=True); c.publish({k:newer},fresh=c._manual_telemetry_fresh({k:newer},{}))
        self.assertGreater(c.field_observed_at[k]["remote_start"],old)
        now=c.field_observed_at[k]["remote_start"]
        replay=post(t+5,t+9,r_start=True); c.publish({k:replay},fresh=c._manual_telemetry_fresh({k:replay},{}))
        self.assertEqual(c.field_observed_at[k]["remote_start"],now)

    async def test_c16_malformed_preserved_null_withdrawn_omission_independent(self):
        c=self.client(C.ZontClient,"zont"); k=c.device_key(12)
        c.device_states[k]={"engine_running":True,"guard":"SafeGuardOn","inside_temp":17.0,"gsm_level":8}
        fields,fresh=c._merge_zont_io(k,{"io":{"engine-state":"garbage","guard-state":None,"gsm-state":{"level":"??"},"temperature":[{"state":"ok","value":"bad"}]},"temperature_conf":{"assignments":["cabin"]}}, {})
        self.assertIs(fields.get("engine_running"),True); self.assertNotIn("guard",fields)
        self.assertEqual(fields["inside_temp"],17.0); self.assertEqual(fields["gsm_level"],8)
        self.assertFalse(fresh)
        fields,_=c._merge_zont_io(k,{"io":{"engine-state":None}},{}); self.assertNotIn("engine_running",fields)

    async def test_c12_deadline_absolute(self):
        c=self.client(C.StarlineClient,"starline")
        with patch.object(C,"monotonic",return_value=119):
            c._schedule_guard_refresh("12","GuardOff",sent_at=100)
        self.assertEqual(c._guard_refresh_pending[c.device_key("12")]["deadline"],120)

    async def test_c02_transient_poll_retains_snapshot_without_grant_or_age_renewal(self):
        c=self.client(C.ZontClient,"zont"); k,r=c.record(12,"QA","Test",{"engine_running":True,"connection_state":"Connected"},{"GuardOn"},12)
        c.initial_records={k:r}; c.refresh=AsyncMock(side_effect=TimeoutError)
        data=[]; elapsed=[]; observed=[]
        async def tick(seconds):
            elapsed.append(seconds)
            if len(elapsed)==1: observed.append(c.field_observed_at[k]["engine_running"])
            if len(elapsed)==2:
                data.append((dict(c.device_states.get(k,{})), dict(c.field_observed_at.get(k,{})), c.command_available(k,"GuardOn")))
                c._running=False
        with patch.object(C.asyncio,"sleep",side_effect=tick),patch.object(C,"uniform",return_value=0):
            await c.run()
        self.assertEqual(data[0][0].get("engine_running"),True); self.assertEqual(data[0][1].get("engine_running"),observed[0]); self.assertFalse(data[0][2])
        self.assertLessEqual(elapsed[1],300.01)

    async def test_c05_authorization_scoped_join(self):
        c=self.client(C.ZontClient,"zont"); a,ra=c.record(1,"A","Z",{},set(),1); b,rb=c.record(2,"B","Z",{},set(),2)
        c.publish({a:ra,b:rb}); entered=asyncio.Event(); release=asyncio.Event(); allowed=[True]
        async def read():
            entered.set(); await release.wait(); c._require_manual_telemetry_scope()
            return {a:ra,b:(rb[0],{"engine_running":False},rb[2],rb[3])}
        c.refresh=AsyncMock(side_effect=read)
        self.assertEqual(await c.async_request_vehicle_refresh(a,lambda:allowed[0]),"accepted")
        await entered.wait(); self.assertEqual(await c.async_request_vehicle_refresh(b,lambda:True),"reused")
        allowed[0]=False; release.set(); await c._manual_telemetry_task
        self.assertIs(c.device_states[b].get("engine_running"),False); self.assertEqual(c.refresh.await_count,1)

    async def test_c04_pandora_account_update_keeps_sibling_identity(self):
        c=self.client(C.PandoraClient,"pandora"); a,ra=c.record(1,"A","P",{},set(),1); b,rb=c.record(2,"B","P",{},set(),2); c.publish({a:ra,b:rb})
        first=types.SimpleNamespace(device_id=1,state=1); second=types.SimpleNamespace(device_id=2,state=2)
        c.account=types.SimpleNamespace(devices={1:first,2:second},async_request_updates=AsyncMock(return_value=({1:{"bit_state":1},2:{"voltage":14.1},3:{"voltage":0}},None)))
        c._state_changed=Mock(); pending={"deadline":monotonic()+10}; c._guard_refresh_pending[a]=pending
        errors=types.SimpleNamespace(AuthenticationError=type("AuthenticationError",(Exception,),{}),
                                     PandoraOnlineException=type("PandoraOnlineException",(Exception,),{}))
        with patch.dict(sys.modules,{"pandora_cas":types.ModuleType("pandora_cas"),"pandora_cas.errors":errors}):
            await c._read_guard_state({a:pending},{a:None})
        self.assertEqual([x.args[0].device_id for x in c._state_changed.call_args_list],[1,2])

    async def test_c10_manual_sdk_retry_after_is_shared_read_only(self):
        c=self.client(C.PandoraClient,"pandora"); a,ra=c.record(1,"A","P",{},set(),1); c.publish({a:ra})
        error=C.aiohttp.ClientResponseError(); error.status=429; error.headers={"Retry-After":"900"}
        c.refresh=AsyncMock(side_effect=error)
        with patch.object(C,"monotonic",return_value=100):
            self.assertEqual(await c.async_request_vehicle_refresh(a,lambda:True),"accepted"); await c._manual_telemetry_task
        with patch.object(C,"monotonic",return_value=401):
            self.assertEqual(await c.async_request_vehicle_refresh(a,lambda:True),"deferred")
            self.assertGreaterEqual(c._guard_refresh_not_before,1000); self.assertEqual(c._provider_not_before,0)

    async def test_g07_reprojected_guard_never_becomes_native_lock(self):
        c=self.client(C.StarlineClient,"starline"); k,record=c.record("12","Test","Fixture",{"guard":"SafeGuardOn"},set(),"12")
        c.publish({k:record}); self.assertEqual(c.device_states[k]["central_lock_source"],"derived_from_guard")
        projection=C.with_lock_fallback({**c.device_states[k],"accum_voltage":14.1})
        self.assertEqual(projection["central_lock_source"],"derived_from_guard")
        self.assertNotIn("central_lock",C.with_lock_fallback({**projection,"guard":None}))
        # Independent genuine lock takes precedence over guard, even when they disagree.
        k,native=c.record("12","Test","Fixture",{"guard":"SafeGuardOn","central_lock":"Open"},set(),"12")
        self.assertEqual(native[1]["central_lock_source"],"provider"); self.assertEqual(native[1]["central_lock"],"Open")
        self.assertNotIn("central_lock",C.with_lock_fallback(projection, native_lock=True))

    async def test_x04_only_battery_newer_no_state_or_rights_added(self):
        c=self.client(C.StarlineClient,"starline")
        t=int(time())-30; k,r=c.record("12","Test","Fixture",{"guard":"SafeGuardOn","accum_voltage":12.1},set(),"12")
        c.publish({k:r}); c._star_activity["12"]={"ts_activity":t}
        c._renew=AsyncMock(); c._request=AsyncMock(return_value={"devices":[{"device_id":12,"ts_activity":t+5,"battery":13.7}]})
        old=c.field_observed_at[k]["guard"]; pending={"field":"guard","deadline":monotonic()+15}
        await c._read_guard_state({k:pending},{k:c.field_observed_monotonic[k]["guard"]})
        self.assertEqual(c.device_states[k]["accum_voltage"],13.7); self.assertEqual(c.field_observed_at[k]["guard"],old)
        self.assertEqual(c.device_states[k]["central_lock_source"],"derived_from_guard")
