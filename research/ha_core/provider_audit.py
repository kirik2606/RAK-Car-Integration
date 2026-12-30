"""Offline v2.0.16 audit: exercise the native pinned SDK before HA projection."""
import asyncio
import unittest
from time import time
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from pandora_cas.account import PandoraOnlineAccount
from pandora_cas.device import PandoraOnlineDevice
from custom_components.rak_car import provider_clients as C

class Account(C.PandoraStateMergeAccountMixin, PandoraOnlineAccount):
    pass

class NativeAudit(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.account=Account(session=None)
        self.d=PandoraOnlineDevice(self.account,{"id":12})
        self.t=int(time())-40
    def ws(self,offset,**values):
        self.account._process_ws_state(self.d,{"state_utc":self.t+offset,**values})

    def test_bad_fuel_voltage_avoid_value_and_clock_poison(self):
        self.ws(0,fuel=50,voltage=13.8)
        self.ws(20,fuel=105,voltage="bogus",cabin_temp=22)
        self.assertEqual(self.d.state.fuel,50); self.assertEqual(self.d.state.voltage,13.8)
        self.assertEqual(self.d.state.interior_temperature,22)
        self.assertEqual(self.d.state.last_updated["fuel"],self.t)
        self.ws(10,fuel=51,voltage=14)
        self.assertEqual((self.d.state.fuel,self.d.state.voltage),(51,14))
        self.ws(22,fuel=None)
        self.assertIsNone(self.d.state.fuel); self.assertEqual(self.d.state.voltage,14)
    def test_online_independent_source_and_missing_is_not_offline(self):
        self.ws(5,online_utc=self.t+20,online_mode=0)
        self.ws(15,online_utc=self.t+10,online_mode=1,voltage=14.1)
        self.assertIs(self.d.state.is_online,False)
        self.assertEqual(self.d.state.last_updated["is_online"],self.t+20)
        self.assertEqual(self.d.state.voltage,14.1)
        self.ws(30,online_mode=1); self.assertIs(self.d.state.is_online,False)
        self.ws(30,online_utc=self.t+20,online_mode=1); self.assertIs(self.d.state.is_online,False)
        self.ws(31,online_utc=self.t+31,online_mode=1); self.assertIs(self.d.state.is_online,True)
    async def test_revocation_interrupts_blocked_listener(self):
        with patch.object(C,"async_get_clientsession",return_value=None):
            c=C.PandoraClient(None,{"_account":"qa","provider":"pandora"},lambda *_:None)
        entered=asyncio.Event(); closed=asyncio.Event()
        async def listen(**options):
            entered.set()
            try: await asyncio.Event().wait()
            finally: closed.set()
        c.account=SimpleNamespace(async_listen_for_updates=listen,devices={})
        c._alive=AsyncMock()
        task=asyncio.create_task(c.run())
        try:
            await asyncio.wait_for(entered.wait(),1)
            c._running=False; c._lost()  # exact command 403 lifecycle below native API
            await asyncio.wait_for(asyncio.shield(task), .4)
            self.assertTrue(closed.is_set())
        finally:
            task.cancel(); await asyncio.gather(task,return_exceptions=True)

if __name__=="__main__":
    unittest.main()
