"""Fresh manual intent, never a retry. All I/O ends in the in-memory provider socket."""
from datetime import datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase
import test_tecel_manual_start as fixture

class ReentryTests(IsolatedAsyncioTestCase):
    asyncSetUp = fixture.ManualStartTests.asyncSetUp
    asyncTearDown = fixture.ManualStartTests.asyncTearDown
    patch = fixture.ManualStartTests.patch
    settings = fixture.ManualStartTests.settings
    dispatch = fixture.ManualStartTests.dispatch

    async def test_unseen_on_missing_telemetry_needs_second_explicit_intent(self):
        self.settings()
        first = self.client.manual_tecel_start_generation(42)
        self.assertTrue(await self.dispatch(first, response=True))
        self.monotonic_now += 19.999
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.monotonic_now += .002
        second = self.client.manual_tecel_start_generation(42)
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)
        self.assertFalse(await self.client.send_manual_tecel_start(42, first))
        self.assertFalse(self.client.command_available(42, "AutolaunchOn"))  # no autonomous recovery
        self.assertFalse(await self.client.send_command(42, "AutolaunchOn"))
        self.assertIsNone(self.client.retained_manual_start_proof(42))
        self.assertEqual(len(self.socket.sent), 1)
        self.assertFalse(await self.client.send_manual_tecel_start(42, second, lambda: False))
        self.assertEqual(len(self.socket.sent), 1)
        self.assertTrue(await self.dispatch(second, response=True))
        self.assertEqual(len(self.socket.sent), 2)

    async def test_watch_reconnect_ready_timed_stop_no_second_send(self):
        self.settings()
        self.assertTrue(await self.dispatch(self.client.manual_tecel_start_generation(42), response=True))
        old_sock = self.socket
        await self.client._disconnect()
        self.socket = self.client.websocket = fixture.fixture.FakeSocket()
        self.client._session_discovered = self.client.watch_confirmed = True
        self.monotonic_now += 30
        for fields in ({"autolaunch":"EnabledNormalStop"}, {"ignition_switch":"EngineOffNoKey","rpm":0},
                       {"autolaunch_ready":"On","autolaunch_stop_condition":"ByTime"}):
            self.patch(**fields, last_device_exchange_time=datetime.now(timezone.utc).isoformat())
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
        self.assertEqual(self.socket.sent, [])
        self.assertEqual(len(old_sock.sent), 1)

    async def test_split_clock_on_other_field_cannot_keep_old_veto(self):
        self.settings()
        now = datetime.now(timezone.utc) - timedelta(seconds=2)
        def frame(n, **fields):
            self.patch(last_device_exchange_time=(now+timedelta(seconds=n)).isoformat(), **fields)
        frame(0,autolaunch="EnabledStarted", ignition_switch="EngineStarted", rpm=700)
        frame(1,connected=True)
        frame(1,autolaunch="EnabledNormalStop")
        frame(1,ignition_switch="EngineOffNoKey")
        self.assertIsNone(self.client.manual_tecel_start_generation(42)) # still running RPM
        frame(1,rpm=0)
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
        frame(1, rpm=800) # same-field, same-stamp conflict remains a veto
        frame(1, rpm=0)
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        frame(2, rpm=0)
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))

    async def test_new_intent_does_not_override_real_veto(self):
        self.settings()
        first = self.client.manual_tecel_start_generation(42)
        self.assertTrue(await self.dispatch(first, response=True))
        self.monotonic_now += 100
        self.patch(autolaunch_ready="Off")
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.assertEqual(self.client.manual_tecel_start_reason(42),"remote_start_not_ready")
        self.patch(autolaunch_ready="On", ignition_switch="EngineStarted")
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.patch(ignition_switch="EngineOffNoKey")
        self.client.devices[0]["permissions"]["Control"]=False
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.assertEqual(len(self.socket.sent), 1)

    async def test_real_post_request_cache_may_clear_older_block_but_old_replay_cannot(self):
        self.settings()
        now = datetime.now(timezone.utc)
        block = now - timedelta(seconds=8)
        self.patch(autolaunch_ready="Off", last_device_exchange_time=block.isoformat())
        self.client._cache_windows[42] = (self.monotonic_now + 10, now - timedelta(seconds=2))
        self.patch(autolaunch_ready="On") # No source clock on replay.
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        self.patch(autolaunch_ready="On", last_device_exchange_time=block.isoformat())
        self.assertIsNone(self.client.manual_tecel_start_generation(42))
        later=now-timedelta(seconds=1)
        self.patch(connected=True, last_device_exchange_time=later.isoformat())
        self.patch(autolaunch_ready="On", last_device_exchange_time=later.isoformat())
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
        self.assertEqual(self.socket.sent, [])

    async def test_expiry_requests_only_a_local_redraw(self):
        from unittest.mock import Mock, patch
        self.settings()
        seen=[]
        self.client._availability_callback=lambda: seen.append(self.client.manual_tecel_start_reason(42))
        loop=Mock()
        with patch.object(fixture.fixture.client_module.asyncio,"get_running_loop",return_value=loop):
            self.client._notify_human_availability(42,self.monotonic_now+20)
        delay,callback=loop.call_later.call_args.args
        self.assertEqual(delay,20)
        self.monotonic_now+=delay
        callback()
        self.assertEqual(seen,["manual_start_provider_authorized"])
        self.assertEqual(self.socket.sent,[])
        self.assertEqual(self.client.field_observed_at,{})

    def test_out_of_order_field_clear_not_rejected_by_unrelated_exchange(self):
        self.settings()
        now = datetime.now(timezone.utc)-timedelta(seconds=30)
        def frame(n, **fields):
            self.patch(last_device_exchange_time=(now+timedelta(seconds=n)).isoformat(), **fields)
        frame(1,hood="Open", autolaunch="EnabledStarted", ignition_switch="EngineStarted", rpm=700)
        frame(5,accum_voltage=12.4)  # unrelated newer clock
        frame(3,hood="Close", autolaunch="EnabledNormalStop", ignition_switch="EngineOffNoKey", rpm=0)
        self.assertEqual(self.client.manual_tecel_start_reason(42),"manual_start_provider_authorized")
        frame(2,hood="Open",rpm=700)
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42)) # obsolete same fields
        frame(3,hood="Open") # conflicting same stamp still denies
        self.assertEqual(self.client.manual_tecel_start_reason(42),"hood_open")
        frame(4,hood="Close")
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))

    def test_new_ready_clears_older_neutral_and_notready_but_not_physical_or_same_packet(self):
        self.settings()
        now = datetime.now(timezone.utc)-timedelta(seconds=30)
        def frame(n, **fields):
            self.patch(last_device_exchange_time=(now+timedelta(seconds=n)).isoformat(), **fields)
        frame(1,program_neutral=False,autolaunch_not_ready_code="NotReady")
        self.assertIn(self.client.manual_tecel_start_reason(42),{"program_neutral_not_set","remote_start_not_ready"})
        frame(2,autolaunch_ready="On",hood="Open",rpm=800)
        self.assertIn(self.client.manual_tecel_start_reason(42),{"hood_open","engine_running"})
        frame(3,hood="Close",rpm=0)
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
        frame(4,autolaunch_ready="On",program_neutral=False)
        self.assertEqual(self.client.manual_tecel_start_reason(42),"program_neutral_not_set")
        frame(5,autolaunch_ready="On")
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
        frame(4,autolaunch_not_ready_code="NotReady") # delayed diagnostic superseded by newer ready
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
        frame(5,autolaunch_not_ready_code="NotReady") # same stamp contradiction wins
        self.assertEqual(self.client.manual_tecel_start_reason(42),"remote_start_not_ready")
        frame(6,autolaunch_not_ready_code="")
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
        frame(7,autolaunch_ready="Off",autolaunch_not_ready_code="")
        self.assertEqual(self.client.manual_tecel_start_reason(42),"remote_start_not_ready")
        frame(8,autolaunch_ready="On")
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))

    def test_unknown_and_malformed_reason_never_clear_explicit_provider_veto(self):
        self.settings()
        self.patch(autolaunch_not_ready_code="NotReady")
        self.assertEqual(self.client.manual_tecel_start_reason(42),"remote_start_not_ready")
        for value in (None, {}, "garbage"):
            self.patch(autolaunch_not_ready_code=value)
            self.assertEqual(self.client.manual_tecel_start_reason(42),"remote_start_not_ready")
        self.patch(autolaunch_not_ready_code="")
        self.assertIsNotNone(self.client.manual_tecel_start_generation(42))
