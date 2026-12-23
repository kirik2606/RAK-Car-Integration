import unittest
from test_client import client_module

class ObservationClock(unittest.TestCase):
    def setUp(self):
        mod=client_module
        self.p=mod.ReadWindow(100.)
    def test_from_send_not_ack(self):
        self.assertEqual(self.p.due(101.,0),105.)
        self.p.read_at(105.)
        self.assertEqual(self.p.due(106.,0),115.)
        self.p.read_at(115.)
        self.assertIsNone(self.p.due(116.,0))
    def test_delayed_ack_shifts_spacing_not_deadline(self):
        self.assertEqual(self.p.due(108.,0),108.)
        self.p.read_at(108.)
        self.assertEqual(self.p.due(108.,0),118.)
        self.assertIsNone(self.p.due(120.,0))
    def test_shared_manual_cooldown(self):
        self.assertEqual(self.p.due(101.,112.),112.)
        self.p.read_at(112.)
        self.assertIsNone(self.p.due(112.,0))

import asyncio
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from test_client import Client, FakeSocket

class ActualCommandEntry(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.n=100.
        self.anchor=datetime.now(timezone.utc)-timedelta(seconds=30)
        self.c=Client("fixture@example.invalid","test",lambda *_:None,allow_commands=True)
        self.s=self.c.websocket=FakeSocket()
        self.c.devices=[{"device_id":n,"possible_commands":["GuardOn","GuardOff"]} for n in (1,2)]
        self.c.watch_confirmed=self.c._session_discovered=True
        self.clock=patch.object(client_module,"time",type("Clock",(),{"monotonic":lambda _: self.n})())
        self.clock.start()
    async def asyncTearDown(self):
        await self.c._disconnect()
        self.clock.stop()
    async def command(self,id=1,key="GuardOn",at=0,ack=True):
        task=asyncio.create_task(self.c.send_manual_command(id,key))
        await asyncio.sleep(0)
        plan=self.c._post[id]
        plan.wall=self.anchor
        self.n+=at
        sent=self.s.sent[-1]
        await self.c._handle_record({"type":3,"invocationId":sent["invocationId"],"result":{"success":ack}})
        await task
        return plan
    async def tick(self,n,p,id=1):
        self.n=n
        if p.handle is not None:p.handle.cancel()
        await self.c._read_post(id,p)
    def event(self,id,**k):
        self.c.handle_event_object([{"device_id":id,"device_state":k}])
    def ts(self,delta):return (self.anchor+timedelta(seconds=delta)).isoformat()
    def frames(self):return [(f["target"],f["arguments"][0]["device_id"]) for f in self.s.sent]
    async def test_real_command_ack_and_optional_reads_only(self):
        p=await self.command()
        await self.tick(104.99,p); await self.tick(105,p)
        self.event(1,speed=12); self.event(1,guard="SafeGuardOn",last_device_exchange_time=self.ts(-1))
        await self.c._handle_record({"type":1,"target":"EventObject","arguments":[{"device_id":1,"command_completion":{"command":"GuardOn","result":"completed"}}]})
        await self.tick(114.9,p);await self.tick(115,p);await self.tick(119,p);await self.tick(121,p)
        self.assertEqual(self.frames(),[("GuardOn",1),("RequestCachedState",1),("RequestCachedState",1)])
    async def test_live_push_then_old_cache_does_not_regress_or_schedule(self):
        self.event(1,guard="SafeGuardOff",last_device_exchange_time=self.ts(-2))
        p=await self.command()
        await self.tick(105,p); self.n=107
        self.event(1,guard="SafeGuardOn",last_device_exchange_time=self.ts(7))
        receipt=self.c.field_observed_monotonic[1]["guard"]
        self.n=108;self.event(1,guard="SafeGuardOff",last_device_exchange_time=self.ts(2))
        self.event(1,guard="SafeGuardOff",speed=1)
        self.assertEqual((self.c.device_states[1]["guard"],self.c.field_observed_monotonic[1]["guard"]),("SafeGuardOn",receipt))
        await self.tick(115,p);self.assertEqual(self.frames(),[("GuardOn",1),("RequestCachedState",1)])
    async def test_push_before_first_and_denial_cancel(self):
        p=await self.command();self.n=103;self.event(1,guard="SafeGuardOn",last_device_exchange_time=self.ts(3))
        await self.tick(105,p);await self.tick(115,p);self.assertEqual(self.frames(),[("GuardOn",1)])
        q=await self.command(2,ack=False);await self.tick(119,q,2)
        self.assertEqual(self.frames(),[("GuardOn",1),("GuardOn",2)])
    async def test_late_ack_and_rate_limit_no_retry(self):
        p=await self.command(at=8);await self.tick(108,p);await self.tick(115,p)
        self.assertEqual(self.frames(),[("GuardOn",1),("RequestCachedState",1)])
        await self.c._handle_record({"type":3,"invocationId":self.s.sent[-1]["invocationId"],"result":{"statusCode":429}})
        await self.tick(118,p)
        self.assertEqual(len(self.s.sent),2)
    async def test_conflict_disconnect_and_foreign_vehicle_isolation(self):
        old=await self.command();other=await self.command(id=2);new=await self.command(key="GuardOff")
        await self.tick(105,old);await self.tick(105,other,2);await self.tick(105,new)
        self.assertEqual(self.frames(),[("GuardOn",1),("GuardOn",2),("GuardOff",1),("RequestCachedState",2),("RequestCachedState",1)])
        await self.c._disconnect()
        await self.tick(115,new);await self.tick(115,other,2);self.assertEqual(len(self.s.sent),5)
