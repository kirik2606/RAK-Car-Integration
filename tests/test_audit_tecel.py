"""Regression cases for the 24 December audit; synthetic socket only."""
import asyncio
from datetime import datetime, timezone, timedelta
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from test_client import Client, FakeSocket, client_module as M

class TecelAudit(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now=100.
        self.t=datetime.now(timezone.utc)-timedelta(seconds=30)
        self.c=Client("fixture@example.invalid","test",lambda *_:None,allow_commands=True)
        self.ws=self.c.websocket=FakeSocket()
        self.c.devices=[{"device_id":i,"permissions":{"Control":True},"possible_commands":["GuardOn","GuardOff"]} for i in (1,2)]
        self.c.watch_confirmed=self.c._session_discovered=True
        self.clock=patch.object(M,"time",type("Clock",(),{"monotonic":lambda _: self.now})())
        self.clock.start()
    async def asyncTearDown(self):
        await self.c._disconnect()
        self.clock.stop()
    async def command(self,key,ack):
        job=asyncio.create_task(self.c.send_manual_command(1,key))
        await asyncio.sleep(0)
        await self.c._handle_record({"type":3,"invocationId":self.ws.sent[-1]["invocationId"],"result":{"success":ack}})
        return await job
    def frame(self,id,sec,**values):
        self.c.handle_event_object([{"device_id":id,"device_state":{"last_device_exchange_time":(self.t+timedelta(seconds=sec)).isoformat(),**values}}])
    async def test_c20_source_of_normalized_fields(self):
        self.frame(1,0,autolaunch="EnabledStarted", ignition_switch="EngineStarted")
        self.frame(1,2,accum_voltage=14)
        p=self.c.packet_provenance(1)
        for key in ("engine_running","remote_start","remote_start_phase"):
            self.assertEqual(p.get(key,(None,))[0],self.t,key)
        self.assertEqual(p["accum_voltage"][0],self.t+timedelta(seconds=2))
    async def test_c07_event_control_denied_not_restored_by_event(self):
        for value in (False,True):
            self.c.handle_event_object([{"device_id":1,"permissions":{"Control":value}}])
        self.assertFalse(self.c.command_available(1,"GuardOn"))
        self.assertTrue(self.c.command_available(2,"GuardOn"))
    async def test_c09_stopped_client_refuses_admission_before_disconnect(self):
        self.c.stop()
        self.assertFalse(self.c.command_available(1,"GuardOn"))
        self.assertEqual(await self.c.async_request_vehicle_refresh(1,lambda:True),"unavailable")
    async def test_c08_rate_limit_other_vehicle_cache(self):
        self.assertEqual(await self.c.async_request_vehicle_refresh(1,lambda:True),"accepted")
        await self.c._manual_watch_task
        await self.c._handle_record({"type":3,"invocationId":self.ws.sent[-1]["invocationId"],"result":{"statusCode":429}})
        self.now+=12
        self.assertEqual(await self.c.async_request_vehicle_refresh(2,lambda:True),"deferred")
        self.assertEqual(len(self.ws.sent),1)
    async def test_c01_rejected_successor_preserves_prior_read_only_attempt(self):
        self.assertTrue(await self.command("GuardOn",True))
        p=self.c._post[1]
        self.assertFalse(await self.command("GuardOff",False))
        self.assertIs(self.c._post.get(1),p)
        self.now+=5
        await self.c._read_post(1,p)
        self.assertEqual([x["target"] for x in self.ws.sent],["GuardOn","GuardOff","RequestCachedState"])
    async def test_c06_full_cache_slots_preserve_deadline_and_actuator_count(self):
        await self.command("GuardOn",True)
        p=self.c._post[1]
        self.c._command_pending_cache.update({f"other-{i}":(object(),2) for i in range(4)})
        self.now+=5
        await self.c._read_post(1,p)
        self.assertIs(self.c._post.get(1),p)
        self.assertEqual(p.count,0)
        self.c._command_pending_cache.pop("other-0")
        self.now+=1
        await self.c._read_post(1,p)
        self.assertEqual([x["target"] for x in self.ws.sent],["GuardOn","RequestCachedState"])
        self.assertEqual(p.started,100)
    async def test_c03_old_voltage_order_same_effective_age(self):
        self.frame(1,-600,accum_voltage=12)
        self.frame(1,0,inside_temp=10)
        self.frame(2,0,inside_temp=10)
        self.frame(2,-600,accum_voltage=12)
        stamps=[]
        for i in (1,2):
            o=dict(self.c.field_observed_at[i]);r=dict(self.c.field_observed_monotonic[i])
            self.c.split_display_clocks(i,o,r)
            stamps.append((o['accum_voltage'],r['accum_voltage']))
        self.assertEqual(stamps[0][0],stamps[1][0])
        self.assertLess(abs(stamps[0][1]-stamps[1][1]),.1)
    async def test_c13_denied_query_only_bound_car(self):
        self.assertEqual(await self.c.async_request_vehicle_refresh(1,lambda:True),"accepted")
        await self.c._manual_watch_task
        await self.c._handle_record({"type":3,"invocationId":self.ws.sent[-1]["invocationId"],"result":{"statusCode":403}})
        self.now+=15
        self.assertEqual(await self.c.async_request_vehicle_refresh(1,lambda:True),"unavailable")
        self.assertTrue(self.c.command_available(1,"GuardOn"))
        self.assertEqual(await self.c.async_request_vehicle_refresh(2,lambda:True),"accepted")
        await self.c._manual_watch_task
    async def test_c08_read_retry_after_900_survives_retired_attempt(self):
        await self.command("GuardOn",True); plan=self.c._post[1]
        self.now+=5; await self.c._read_post(1,plan); inv=self.ws.sent[-1]["invocationId"]
        self.c._cancel_post(1,plan)
        await self.c._handle_record({"type":3,"invocationId":inv,"result":{"statusCode":429,"retry_after":900}})
        self.now+=305
        self.assertEqual(await self.c.async_request_vehicle_refresh(2,lambda:True),"deferred")
        self.assertTrue(self.c.command_available(2,"GuardOn"))
    async def test_c14_equal_source_contradiction_not_physical_proof(self):
        from test_client import state_model as S
        for obs in ({"rpm":2,"engine_running":1},{"rpm":1,"engine_running":2}):
            packets={"rpm":(self.t,self.t),"engine_running":(self.t,self.t)}
            selected,value=S.tecel_engine_observation({"engine_running":True,"rpm":0},obs,packets)
            self.assertIsNone(value)
        newer=self.t+timedelta(seconds=1)
        self.assertEqual(S.tecel_engine_observation({"engine_running":True,"rpm":0},{"rpm":1,"engine_running":2},{"rpm":(newer,newer),"engine_running":(self.t,self.t)}),("rpm",False))
    async def test_x02_explicit_negative_not_ack_or_rearm(self):
        for result in ({"status":"denied"},{"statusCode":403},{"status":429},{"accepted":False}):
            outcome=M.completion_outcome(result,None)
            self.assertFalse(outcome["acknowledged"]); self.assertFalse(outcome["success"])
            self.assertFalse(outcome["typed_rejection"])
        self.assertTrue(M.completion_outcome(None,None)["acknowledged"])
    async def test_c03_fields_age_through_threshold_equally(self):
        for i in [1,2]:
            if i==1: self.frame(i,-60,accum_voltage=12)
            self.frame(i,0,inside_temp=10)
            if i==2: self.frame(i,-60,accum_voltage=12)
        effective=[]
        for i in (1,2):
            o=dict(self.c.field_observed_at[i]);r=dict(self.c.field_observed_monotonic[i])
            self.c.split_display_clocks(i,o,r); effective.append(r["accum_voltage"])
        self.assertAlmostEqual(effective[0],effective[1],delta=.05)

    async def test_c07_scope_explicit_negative_not_omission_or_grant(self):
        for value in (False,True):
            self.c.handle_event_object([{"device_id":1,"possible_commands":{"guardOff":value}}])
        self.assertFalse(self.c.command_available(1,"GuardOff"))
        self.assertTrue(self.c.command_available(1,"GuardOn"))
        self.assertTrue(self.c.command_available(2,"GuardOff"))

    async def test_c07_authenticated_rediscovery_needs_explicit_positive_to_regrant(self):
        async def rediscover(caps, permissions):
            self.c.get_devices_invocation_id="rediscover"
            await self.c._handle_record({"type":3,"invocationId":"rediscover","result":{"data":{"devices":[
                {"device_id":1,"permissions":permissions,"possible_commands":caps}, self.c.devices[1]]}}})
            await self.c._handle_record({"type":3,"invocationId":self.c.watch_invocation_id,"result":True})
        self.c.handle_event_object([{"device_id":1,"possible_commands":{"guardOff":False}}])
        await rediscover({"guardOn":True},{"Control":True})
        self.assertFalse(self.c.command_available(1,"GuardOff"))
        self.assertTrue(self.c.command_available(1,"GuardOn"))
        await rediscover({"guardOn":True,"guardOff":True},{"Control":True})
        self.assertTrue(self.c.command_available(1,"GuardOff"))
        self.c.handle_event_object([{"device_id":1,"permissions":{"Control":False}}])
        await rediscover({"guardOff":True},{})
        self.assertFalse(self.c.command_available(1,"GuardOff"))
        self.assertTrue(self.c.command_available(2,"GuardOff"))
        await rediscover({"guardOff":True},{"Control":True})
        self.assertTrue(self.c.command_available(1,"GuardOff"))

    async def test_x02_initial_cache_and_active_explicit_refusal_not_ack(self):
        async def receive(inv, result):
            await self.c._handle_record({'type':3,'invocationId':inv,'result':result})
        for neg in ({'accepted':False},{'status':'denied'}):
            with self.subTest(negative=neg):
                self.c.watch_confirmed=False
                self.c.watch_invocation_id='start-watch'
                with self.assertRaises(M.ProtocolError): await receive('start-watch',neg)
                self.assertFalse(self.c.watch_confirmed); self.assertFalse(self.c.devices_ready.is_set())
                self.c.watch_confirmed=True
                self.c._manual_watch_invocation='manual-read'; self.c._manual_cache_device=1
                await receive('manual-read',neg)
                self.assertTrue(self.c._manual_cache_failed)
                self.c._active_invocation='active-watch'; self.c._active_refresh_rejected=False
                await receive('active-watch',neg)
                self.assertTrue(self.c._active_refresh_rejected); self.assertTrue(self.c.watch_confirmed)
                self.assertFalse(self.c._planned_rotation.is_set())
                self.assertNotIn('active_refresh_ack',[e['event'] for e in self.c.event_log.report()])
        self.c.watch_confirmed=False; self.c.watch_invocation_id='new-watch'
        await receive('new-watch',{'accepted':True}); self.assertTrue(self.c.watch_confirmed)

    async def test_x02_initial_watch_throttle_honors_operation_retry_after(self):
        self.c.watch_confirmed=False; self.c.watch_invocation_id='startup-throttled'
        with self.assertRaises(M.CloudError) as err:
            await self.c._handle_record({'type':3,'invocationId':'startup-throttled',
                                         'result':{'statusCode':429,'retryAfter':900}})
        self.assertEqual(err.exception.retry_after,900); self.assertFalse(self.c.watch_confirmed)
        self.assertFalse(self.c.access_denied)
