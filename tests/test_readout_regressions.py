"""Offline measurements; no account or action transport."""
import sys
import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

from test_core import state
from test_providers import clients, model
from test_client import client_module
from test_starline_optional import Device

T = 1720000000

def client(cls, provider):
    return cls(None, {"provider": provider, "_account": "42"}, lambda *_: None)

class OrdinaryReadouts(unittest.IsolatedAsyncioTestCase):
    def test_bad_scalars_do_not_reserve_time(self):
        c = client(clients.StarlineClient, "starline")
        def store(i, offset, voltage, km):
            sdk = SimpleNamespace(car_state={}, online=True, battery_level=voltage,
                                  position=None, mileage={"val": km}, balance=None,
                                  gsm_level_percent=None, fuel=None)
            raw = {"battery":voltage, "mileage":{"val":km}, "ts_activity":T+offset}
            values, _ = c._star_merge(str(i), raw, model.starline_state(sdk))
            c.device_states[c.device_key(i)] = values
            return values
        with patch.object(clients, "time", return_value=T+20):
            store(1,2,12.6,100); store(2,2,0,0); store(1,6,-1,-1)
            row = store(1,4,13.1,101)
            self.assertEqual((row["accum_voltage"],row["route"]),(13.1,101))
            self.assertEqual(c.device_states[c.device_key(2)]["accum_voltage"], 0)
            store(1,9,None,None)
            row = store(1,8,12.7,105)
            self.assertNotIn("accum_voltage", row)
            self.assertNotIn("route", row)

    def test_bad_split_scalars_accept_earlier_valid_observation(self):
        split = client_module.SplitTelemetry()
        now = datetime.now(timezone.utc)
        for t, route, sat, direction in [(2,0,0,0),(6,-1,-1,361),(4,101,12,360)]:
            split.live({"route":route,"geo_ext":{"gnss_sat_used":sat,"gnss_azimuth":direction}},
                       now+timedelta(seconds=t),now+timedelta(seconds=10),False)
        self.assertEqual(tuple(split.values[k] for k in ("route","geo_ext.gnss_sat_used","geo_ext.gnss_azimuth")), (101,12,360))
        split.live({"route":None},now+timedelta(seconds=9),now+timedelta(seconds=10),False)
        split.live({"route":98},now+timedelta(seconds=7),now+timedelta(seconds=10),False)
        self.assertIsNone(split.values["route"])

    def test_history_drops_bad_values_not_good_prefix_or_delta_time(self):
        for v in (0,None,12.4):
            for bad in ("?",-1,False):
                def decode(points):
                    return model.latest_zont_voltage_sample({"ok":True,"ztc_state":{"voltage":points}},T+20)
                self.assertEqual(decode([[T,v],[-2,bad]]),(T,v))
                self.assertEqual(decode([[T,v],[-2,bad],[-3,14.4]]),(T+5,14.4))

    async def test_temperature_assignment_epochs_per_car(self):
        c = client(clients.ZontClient, "zont")
        def row(i,slots,readings):
            r={"id":i,"devtype":"ZTC-700","io":{}}
            if slots is not None: r["temperature_conf"]={"assignments":slots}
            if readings is not None: r["io"]["temperature"]=readings
            return r
        def ok(v):return {"state":"ok","value":v}
        async def sample(a,b):
            c._request=AsyncMock(side_effect=[{"devices":[{"id":i,"online":True} for i in (1,2)]},{"devices":[a,b]},{"responses":[]}])
            c.publish(await c.refresh(), fresh=c.fresh_paths)
            return c.device_states[c.device_key(1)], c.device_states[c.device_key(2)]
        await sample(row(1,["engine","cabin"],[ok(40),ok(20)]),row(2,["outside"],[ok(-3)]))
        a,b=await sample(row(1,None,[ok(43),ok(0)]),row(2,None,[ok(-2)]))
        self.assertEqual((a.get("engine_temp"),a.get("inside_temp"),b.get("outside_temp")),(43,0,-2))
        a,b=await sample(row(1,["outside","engine"],[ok(5)]),row(2,None,None))
        self.assertEqual((a.get("outside_temp"),a.get("engine_temp"),a.get("inside_temp")),(5,None,None))
        a,_=await sample(row(1,None,[{"state":"disconnected","value":0},ok(-1)]),row(2,None,None))
        self.assertEqual((a.get("outside_temp"),a.get("engine_temp")),(None,-1))
        a,b=await sample(row(1,[],[]),row(2,None,None))
        self.assertNotIn("engine_temp",a)
        self.assertEqual(b.get("outside_temp"),-2)

    def test_only_known_affirmative_enums_are_on(self):
        for name,on,off in (("guard","SafeGuardOn","SafeGuardOff"),("alarm","On","Off")):
            for marker in ("Unsupported","NotInstalled","NotAvailable","NotSupported","Unknown","FutureValue",None):
                self.assertIsNone(state.binary_value(name,marker))
            self.assertIs(state.binary_value(name,on),True)
            self.assertIs(state.binary_value(name,off),False)
        self.assertIs(state.binary_value("guard","SafeGuardOnWithEngine"),True)

    def test_same_source_conflicting_engine_readout_is_labeled(self):
        for explicit,rpm,clock,expected in [(False,625,4,True),(True,0,4,True),(None,625,4,False),(False,625,5,False),(True,625,4,False)]:
            self.assertIs(state.tecel_engine_measurement_conflict({"engine_running":explicit,"rpm":rpm},
                            {"engine_running":(4,None),"rpm":(clock,None)}),expected)

    async def test_starline_timer_must_not_cross_observed_stop(self):
        c=client(clients.StarlineClient,"starline");c._renew=AsyncMock()
        async def sample(t,active,detail=None):
            row=dict(device_id=12,status=1,synthetic_voltage=12,functions=["obd_params"],controls=[],
                     ts_activity=T+t,car_state={"r_start":active,"ts":T+t})
            pages=[{"devices":[row],"shared_devices":[]}]
            if detail:
                ts,seconds=detail
                pages.append({"data":{"device_id":12,"state":{"r_start":True,"r_start_timer":seconds,"ts":T+ts},
                                      "obd":{"mileage":1,"ts":T+ts}}})
            c._request=AsyncMock(side_effect=pages)
            with patch.dict(sys.modules,{"starline":SimpleNamespace(StarlineDevice=Device)}), patch.object(clients,"time",return_value=T+t), patch.object(clients,"monotonic",return_value=t):
                c.publish(await c.refresh(),fresh=c.fresh_paths)
            return c.device_states[c.device_key(12)].get("remote_start_remaining_seconds")
        self.assertEqual(await sample(100,True,(100,520)),520)
        self.assertIsNone(await sample(400,False))
        self.assertIsNone(await sample(700,True,(390,230)))
        self.assertIsNone(await sample(1000,False))
        self.assertEqual(await sample(1300,True,(1300,500)),500)

    async def test_account_observation_updates_only_existing_independent_sibling(self):
        for cls, provider in ((clients.StarlineClient,"starline"),(clients.ZontClient,"zont")):
            c=client(cls,provider);c._running=True
            a,b,z=(c.device_key(i) for i in (12,13,99))
            records=dict(c.record(str(i),f"car{i}","test",{"engine_running":False},set(),str(i)) for i in (12,13))
            c.publish(records)
            c._renew=AsyncMock()
            rows=([{"device_id":i,"ts_activity":T+1,"battery":13.2,"car_state":{"ign":True,"ts":T+1}}
                   for i in (12,13,99)] if provider=="starline" else
                  [{"id":i,"io":{"engine-state":True}} for i in (12,13,99)])
            c._request=AsyncMock(return_value={"devices":rows})
            with patch.object(clients,"time",return_value=T+2),patch.object(clients,"monotonic",return_value=100):
                await c._read_guard_state({a:{"field":None,"deadline":110}}, {a:None})
            self.assertIs(c.device_states[b]["engine_running"],True,provider)
            self.assertEqual(c.records[b][2],frozenset())
            self.assertNotIn(z,c.device_states)
            self.assertEqual(c._request.await_count,1)

    def test_conflict_attributes_retain_source_time_and_real_receipt(self):
        import ast
        from pathlib import Path
        f = Path(__file__).resolve().parents[1]/"custom_components/rak_car/binary_sensor.py"
        fn = next(node for node in ast.walk(ast.parse(f.read_text())) if getattr(node,"name",None)=="extra_state_attributes")
        ns = dict(vars(state), timezone=timezone)
        exec(compile(ast.Module(body=[fn],type_ignores=[]),str(f),"exec"),ns)
        sample = datetime.fromtimestamp(T, timezone.utc)
        recv = sample + timedelta(seconds=2)
        clocks = {"engine_running":(sample,recv),"rpm":(sample,recv+timedelta(seconds=1))}
        coord=SimpleNamespace(client=SimpleNamespace(command_session_independent=True),
            devices={1:{"rpm":500,"engine_running":False}},packet_clocks={1:clocks},
            field_attributes=lambda i,f:{"source_packet_at":sample.isoformat(),"field_received_at":recv.isoformat(),
                                          "field_observed_at":None})
        obj=SimpleNamespace(_state_key="engine_running",_device_id=1,coordinator=coord,_observation=lambda:("engine_running",None))
        out=ns["extra_state_attributes"].fget(obj)
        self.assertEqual(out.get("measurement_conflict_at"),sample.isoformat())
        self.assertEqual(out["field_observed_at"],(recv+timedelta(seconds=1)).isoformat())
        clocks["rpm"]=(sample+timedelta(seconds=1),recv)
        self.assertNotIn("measurement_conflict",ns["extra_state_attributes"].fget(obj))

    def test_bad_temperature_mapping_is_not_an_omitted_mapping(self):
        c=client(clients.ZontClient,"zont")
        key=c.device_key(12)
        def sample(slots, values):
            raw={"io":{"temperature":[{"state":"ok","value":v} for v in values],"engine-state":False}}
            if slots is not None:raw["temperature_conf"]={"assignments":slots}
            row, fresh=c._merge_zont_io(key,raw,model.zont_state(raw,None))
            c.device_states[key]=row
            return (row.get("engine_temp"),row.get("inside_temp"),row.get("outside_temp"))
        self.assertEqual(sample(["engine","cabin"],[65,18]),(65,18,None))
        self.assertEqual(sample(None,[64,17]),(64,17,None))
        self.assertEqual(sample(["outside",42],[3,12]),(64,17,None))
        self.assertEqual(sample(None,[4,13]),(64,17,None))
        self.assertEqual(sample(["outside","cabin"],[5,14]),(None,14,5))
