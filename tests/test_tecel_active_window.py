"""Synthetic SignalR only: explicit user/action idle windows, never real provider calls."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_client import Client, FakeSocket, client_module


class ActiveWindow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 1000.0
        self.primary = FakeSocket()
        self.sockets = []
        self.negotiate_count = 0
        self.events = []
        self.handshakes = []
        self.watch_replies = []
        self.close_fails = False
        self.c = Client("test@example.invalid", "synthetic",
                        lambda d,s: self.events.append((d,s)), allow_commands=True)
        self.c.websocket = self.primary
        self.c.devices = [{"device_id": n, "possible_commands": ["GuardOn", "GuardOff"]} for n in (1,2)]
        self.c._session_discovered = self.c.watch_confirmed = self.c.running = True
        self.enterContext(patch.object(client_module, "time", SimpleNamespace(monotonic=lambda: self.now)))
        self.enterContext(patch.multiple(client_module, ACTIVE_REFRESH_SECONDS=30,
                                       ACTIVE_ACK_TIMEOUT=.05, ACTIVE_REFRESH_CHECK=.01,
                                       ACTIVE_RETRY_DELAY=.01, ACTIVE_SETUP_TIMEOUT=.05,
                                       MANUAL_WATCH_SETUP_WAIT=.02, MANUAL_WATCH_DATA_WAIT=.02))
        async def negotiate(*args, **kwargs):
            self.negotiate_count += 1
            return {"connectionToken":"test"}, {}
        async def connect(*args, **kwargs):
            sock = FakeSocket()
            self.sockets.append(sock)
            hs = self.handshakes.pop(0) if self.handshakes else {}
            ack = self.watch_replies.pop(0) if self.watch_replies else {}
            async def send(value):
                frame=json.loads(value.rstrip("\x1e"))
                sock.sent.append(frame)
                if "protocol" in frame and hs is not None:
                    sock.messages.put_nowait(json.dumps(hs)+"\x1e")
                elif frame.get("target")=="WatchDevice" and ack is not None:
                    sock.messages.put_nowait(json.dumps({"type":3, "invocationId":frame["invocationId"],"result":ack})+"\x1e")
            sock.send=send
            async def close():
                if self.close_fails:
                    raise OSError("synthetic close failure")
                sock.closed=True
            sock.close=close
            self.sockets[-1]=sock
            return sock
        self.c.http.request=negotiate
        self.c.http.connect=connect
        old=(datetime.now(timezone.utc)-timedelta(hours=8)).isoformat()
        for d in (1,2): self.event(d,guard="SafeGuardOn",accum_voltage=12.1,last_device_exchange_time=old)

    async def asyncTearDown(self):
        self.c.running=False
        await self.c._disconnect()

    def event(self,d,**fields):
        self.c.handle_event_object([{"device_id":d,"device_state":fields}])

    def watches(self):
        return [f for sock in self.sockets for f in sock.sent if f.get("target")=="WatchDevice"]

    async def eventually(self,predicate):
        for _ in range(40):
            if predicate(): return
            await asyncio.sleep(.005)
        self.assertTrue(predicate())

    async def manual(self,device=1,authorize=lambda:True):
        return await self.c.async_request_vehicle_refresh(device, authorize)

    async def command(self,device=1,key="GuardOff",result=True):
        task=asyncio.create_task(self.c.send_command(device,key))
        await asyncio.sleep(0)
        frame=self.primary.sent[-1]
        self.assertEqual(frame["target"],key)
        await self.c._handle_record({"type":3,"invocationId":frame["invocationId"],"result":result})
        return await task

    async def tick(self,n):
        self.now=n
        await asyncio.sleep(.04)

    async def test_real_log_sequence_connection_packet_cannot_close_wake(self):
        self.assertEqual(await self.manual(),"accepted")
        await self.eventually(lambda: len(self.watches())==1)
        self.event(1,connection_state="WaitingForConnect",
                   last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        await self.tick(1001)
        self.assertFalse(self.sockets[0].closed)
        self.event(1,guard="SafeGuardOff",last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        await self.tick(1029.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1030)
        await self.eventually(lambda: self.sockets[0].closed)
        self.assertFalse(self.primary.closed)
        self.assertEqual(len(self.watches()),1)

    async def test_repeat_at_twenty_resets_not_adds_and_no_new_socket(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1020)
        self.assertEqual(await self.manual(),"reused")
        await self.tick(1030)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1049.99)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1050)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(self.negotiate_count,1)
        self.assertEqual(len(self.watches()),1)

    async def test_command_ack_opens_immediately_no_cache_wait(self):
        self.assertTrue(await self.command())
        await self.eventually(lambda:len(self.watches())==1)
        self.assertEqual([x["target"] for x in self.primary.sent],["GuardOff"])
        self.assertEqual(self.watches()[0]["arguments"],[{"device_ids":[1],"keep_offline":False}])
        self.assertEqual(self.c.device_states[1]["guard"],"SafeGuardOn")

    async def test_command_refresh_fallback_never_renews_last_explicit_action(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1010)
        self.assertTrue(await self.command())
        plan=self.c._post[1]
        for t in (1015,1025):
            self.now=t
            self.c._cache_windows.clear()  # isolate original read cadence from initial manual read
            plan.handle.cancel()
            await self.c._read_post(1,plan)
            self.assertEqual(self.primary.sent[-1]["target"],"RequestCachedState")
            await self.c._handle_record({"type":3,"invocationId":self.primary.sent[-1]["invocationId"],"result":True})
        await self.tick(1039.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1040)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(len(self.watches()),1)
        self.assertEqual([f["target"] for f in self.primary.sent].count("GuardOff"),1)

    async def test_new_action_after_expiry_does_not_wait_45_seconds(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(await self.manual(),"accepted")
        await self.eventually(lambda:len(self.watches())==2)
        self.assertIsNot(self.sockets[0],self.sockets[1])

    async def test_two_vehicles_wake_independently_and_aux_events_never_publish(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1005)
        self.assertNotEqual(await self.manual(2),"deferred")
        await self.eventually(lambda:len(self.watches())==2)
        self.assertEqual([f["arguments"][0]["device_ids"] for f in self.watches()],[[1],[2]])
        self.sockets[0].messages.put_nowait(json.dumps({"type":1,"target":"EventObject","arguments":[
           {"device_id":2,"device_state":{"guard":"SafeGuardOff"}}]})+"\x1e")
        before=self.c.received_events
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertFalse(self.sockets[1].closed)
        self.assertEqual(self.c.received_events,before)
        self.assertEqual(self.c.device_states[2]["guard"],"SafeGuardOn")
        await self.tick(1035)
        await self.eventually(lambda:self.sockets[1].closed)

    async def test_dead_subscribed_socket_reopens_within_window(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        self.sockets[0].messages.put_nowait('{"type":7}\x1e')
        await self.eventually(lambda:len(self.watches())==2)
        self.assertTrue(self.sockets[0].closed)
        self.assertFalse(self.sockets[1].closed)
        self.assertEqual(len(self.watches()),2)
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[1].closed)
        self.assertFalse(self.primary.closed)

    async def test_expired_window_never_reconnects(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        self.now=1030
        self.sockets[0].messages.put_nowait('{"type":7}\x1e')
        await self.eventually(lambda:self.sockets[0].closed)
        await asyncio.sleep(.08)
        self.assertEqual(self.negotiate_count,1)

    async def test_handshake_failure_retries_without_renewing_deadline(self):
        self.handshakes=[{"error":"synthetic malformed handshake"},{}]
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        self.assertEqual(self.negotiate_count,2)
        self.assertTrue(self.sockets[0].closed)
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[1].closed)

    async def test_refusal_prevents_automatic_reconnect_and_repeat(self):
        self.watch_replies=[{"statusCode":403}]
        await self.manual()
        await self.eventually(lambda:self.sockets and self.sockets[0].closed)
        await self.manual()
        await self.tick(1005)
        self.assertEqual(self.negotiate_count,1)
        self.assertTrue(self.c._active_denied)
        self.assertFalse(self.primary.closed)

    async def test_uncertain_close_fences_new_sockets(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        self.close_fails=True
        self.sockets[0].messages.put_nowait('{"type":7}\x1e')
        await self.eventually(lambda:self.c._active_denied)
        await self.manual(2)
        await self.tick(1005)
        self.assertEqual(self.negotiate_count,1)
        self.assertFalse(self.primary.closed)

    async def test_primary_disconnect_cancels_active_and_requires_new_intent(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        await self.c._disconnect()
        self.assertTrue(self.sockets[0].closed and self.primary.closed)
        self.primary=self.c.websocket=FakeSocket()
        self.c._session_discovered=self.c.watch_confirmed=True
        await self.tick(1005)
        self.assertEqual(self.negotiate_count,1)
        await self.manual()
        await self.eventually(lambda:len(self.watches())==2)

    async def test_unacknowledged_subscription_is_not_reported_as_reused(self):
        self.watch_replies=[None]
        self.assertEqual(await self.manual(),"accepted")
        await self.eventually(lambda:len(self.watches())==1)
        self.assertEqual(await self.manual(),"accepted")
        self.sockets[0].messages.put_nowait('{"type":3,"invocationId":"wrong"}\x1e')
        self.assertEqual(await self.manual(),"accepted")
        self.sockets[0].messages.put_nowait('{"type":3,"invocationId":"1","result":true}\x1e')
        await self.eventually(lambda:any(e["event"]=="active_refresh_ack" for e in self.c.event_log.report()))
        self.assertEqual(await self.manual(),"reused")
        self.assertEqual(self.negotiate_count,1)
        self.assertEqual(len(self.watches()),1)

    async def test_initial_watch_replay_gate_does_not_delay_explicit_wake(self):
        self.c._initial_watch_not_before=self.now+10
        self.assertEqual(await self.manual(),"accepted")
        await self.eventually(lambda:len(self.watches())==1)
        self.assertFalse(self.primary.sent)

    async def test_closed_transport_without_type7_reconnects(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        self.sockets[0].closed=True
        await self.eventually(lambda:len(self.watches())==2)
        self.assertTrue(self.sockets[0].closed)
        self.assertFalse(self.sockets[1].closed)

    async def test_explicit_no_reconnect_close_is_not_replayed(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        self.sockets[0].messages.put_nowait('{"type":7,"allowReconnect":false}\x1e')
        await self.eventually(lambda:self.sockets[0].closed)
        await asyncio.sleep(.05)
        self.assertEqual(self.negotiate_count,1)

    async def test_rate_limit_on_watch_fences_account_and_does_not_retry(self):
        self.watch_replies=[{"statusCode":429,"retryAfter":310}]
        await self.manual()
        await self.eventually(lambda:self.sockets and self.sockets[0].closed)
        self.assertEqual(await self.manual(2),"deferred")
        await self.tick(1005)
        self.assertEqual(self.negotiate_count,1)
        self.assertGreaterEqual(self.c._cache_rate_limit_until,1310)

    async def test_revoked_scope_closes_established_active_socket(self):
        allowed=True
        await self.manual(authorize=lambda:allowed)
        await self.eventually(lambda:len(self.watches())==1)
        allowed=False
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertFalse(self.primary.closed)
        self.assertEqual(self.negotiate_count,1)

    async def test_bounded_setup_retries_and_new_action_reopens(self):
        self.handshakes=[{"error":"synthetic"}]*3
        await self.manual()
        await self.eventually(lambda:self.negotiate_count==3 and self.sockets[-1].closed)
        await asyncio.sleep(.02)
        self.assertEqual(self.negotiate_count,3)
        self.assertEqual(await self.manual(),"accepted")
        await self.eventually(lambda:len(self.watches())==1)
        self.assertEqual(self.negotiate_count,4)

    async def test_rejected_command_does_not_start_wake(self):
        self.assertFalse(await self.command(result=False))
        await asyncio.sleep(.04)
        self.assertEqual(self.negotiate_count,0)
        self.assertEqual([f["target"] for f in self.primary.sent],["GuardOff"])

    async def test_real_setup_retry_after_does_not_close_other_subscribed_vehicle(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        original=self.c.http.request
        called=False
        async def transient(*args,**kwargs):
            nonlocal called
            if not called:
                called=True
                raise client_module.CloudError("synthetic 503", retry_after=5, status=503)
            return await original(*args,**kwargs)
        self.c.http.request=transient
        self.assertEqual(await self.manual(2),"accepted")
        await self.eventually(lambda:called)
        await self.tick(1001)
        self.assertFalse(self.sockets[0].closed)
        self.assertEqual(await self.manual(),"reused")
        self.assertEqual(self.negotiate_count,1)
        await self.tick(1005)
        await self.eventually(lambda:len(self.watches())==2)
        self.assertFalse(self.sockets[0].closed)
        self.assertFalse(self.sockets[1].closed)

    async def test_stale_primary_flags_cannot_admit_wake_on_closed_transport(self):
        self.primary.closed=True
        self.assertEqual(await self.manual(),"unavailable")
        await asyncio.sleep(.035)
        self.assertFalse(self.primary.sent)
        self.assertEqual(self.negotiate_count,0)

    async def begin_command(self, timeout=9.0, device=1, key="GuardOff"):
        task=asyncio.create_task(self.c.send_command(device,key,timeout=timeout))
        await asyncio.sleep(0)
        frame=self.primary.sent[-1]
        self.assertEqual(frame["target"],key)
        return task,frame["invocationId"]

    async def finish_command(self, invocation,result):
        await self.c._handle_record({"type":3,"invocationId":invocation,"result":result})

    async def test_dispatch_with_lost_ack_still_wakes_without_replay(self):
        task,inv=await self.begin_command(.025)
        await self.eventually(lambda:len(self.watches())==1)
        self.assertFalse(await task)
        await self.tick(1029.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual([x["target"] for x in self.primary.sent],["GuardOff"])

    async def test_delayed_ack_never_moves_dispatch_deadline(self):
        task,inv=await self.begin_command()
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1008)
        await self.finish_command(inv,True)
        self.assertTrue(await task)
        await self.tick(1029.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(len(self.watches()),1)

    async def test_explicit_rejection_retracts_only_command_not_earlier_manual_window(self):
        await self.manual()
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1010)
        task,inv=await self.begin_command()
        await self.tick(1014)
        await self.finish_command(inv,False)
        self.assertFalse(await task)
        await self.tick(1029.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(len(self.watches()),1)

    async def test_rejection_does_not_cancel_later_explicit_manual_action(self):
        task,inv=await self.begin_command()
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1015)
        self.assertEqual(await self.manual(),"reused")
        await self.finish_command(inv,False)
        self.assertFalse(await task)
        await self.tick(1044.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1045)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(len(self.watches()),1)

    async def test_two_unknown_dispatches_late_negative_acks_cannot_restore_rejected_intent(self):
        first,a=await self.begin_command(.025)
        await self.eventually(lambda:len(self.watches())==1)
        self.assertFalse(await first)
        await self.tick(1010)
        second,b=await self.begin_command()
        await self.finish_command(a,False)  # retired first attempt, not the second
        self.assertFalse(self.sockets[0].closed)
        await self.finish_command(b,False)
        self.assertFalse(await second)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual([x["target"] for x in self.primary.sent],["GuardOff","GuardOff"])

    async def test_late_429_after_unknown_dispatch_preserves_provider_throttle(self):
        task,inv=await self.begin_command(.025)
        await self.eventually(lambda:len(self.watches())==1)
        self.assertFalse(await task)
        await self.finish_command(inv,{"statusCode":429,"Retry-After":310})
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(await self.manual(2),"deferred")
        self.assertGreaterEqual(self.c._cache_rate_limit_until,self.now+310)
        self.assertEqual(len(self.watches()),1)

    async def test_denied_preflight_never_wakes_or_dispatches(self):
        self.c.devices[0]["permissions"]={"Control":False}
        self.assertFalse(await self.c.send_command(1,"GuardOff"))
        await asyncio.sleep(.035)
        self.assertFalse(self.primary.sent)
        self.assertEqual(self.negotiate_count,0)

    async def test_ambiguous_rpc_error_keeps_successful_dispatch_window(self):
        task,inv=await self.begin_command()
        await self.eventually(lambda:len(self.watches())==1)
        await self.finish_command(inv,{"error":"timeout"})
        self.assertFalse(await task)
        await self.tick(1029.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1030)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual([x["target"] for x in self.primary.sent],["GuardOff"])

    async def test_old_late_rejection_does_not_cancel_newer_accepted_dispatch(self):
        first,a=await self.begin_command(.025)
        await self.eventually(lambda:len(self.watches())==1)
        self.assertFalse(await first)
        await self.tick(1010)
        second,b=await self.begin_command()
        await self.finish_command(b,True)
        self.assertTrue(await second)
        await self.finish_command(a,False)
        await self.tick(1039.9)
        self.assertFalse(self.sockets[0].closed)
        await self.tick(1040)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertEqual(len(self.watches()),1)

    async def test_rejected_command_cannot_restore_revoked_prior_manual_grant(self):
        allowed=True
        await self.manual(authorize=lambda:allowed)
        await self.eventually(lambda:len(self.watches())==1)
        await self.tick(1010)
        task,inv=await self.begin_command()
        allowed=False
        await self.finish_command(inv,False)
        self.assertFalse(await task)
        await self.eventually(lambda:self.sockets[0].closed)
        self.assertFalse(self.primary.closed)

    async def test_primary_teardown_cancels_pending_command_wake_and_receipt(self):
        task,inv=await self.begin_command()
        await self.eventually(lambda:len(self.watches())==1)
        await self.c._disconnect()
        self.assertFalse(await task)
        self.assertTrue(self.sockets[0].closed and self.primary.closed)
        self.assertFalse(self.c._command_wake_receipts)
        self.primary=self.c.websocket=FakeSocket()
        self.c._session_discovered=self.c.watch_confirmed=True
        await self.finish_command(inv,False)
        await self.tick(1010)
        self.assertEqual(self.negotiate_count,1)

    async def test_failed_primary_write_never_claims_dispatch_window(self):
        async def fail(raw):
            raise OSError("synthetic transport loss")
        self.primary.send=fail
        self.assertFalse(await self.c.send_command(1,"GuardOff"))
        await asyncio.sleep(.035)
        self.assertEqual(self.negotiate_count,0)

    async def test_late_429_is_honored_even_after_auxiliary_setup_exhausted(self):
        self.handshakes=[{"error":"synthetic"}]*3
        task,inv=await self.begin_command(.025)
        await self.eventually(lambda:self.negotiate_count==3 and self.sockets[-1].closed)
        self.assertFalse(await task)
        await asyncio.sleep(.025)
        await self.finish_command(inv,{"statusCode":429,"Retry-After":310})
        self.assertEqual(await self.manual(2),"deferred")
        self.assertGreaterEqual(self.c._cache_rate_limit_until,self.now+310)
        self.assertEqual(self.negotiate_count,3)
