"""Actual HA refresh button through production dual-socket supervisor.
Synthetic Tecel models old cloud cache until a non-economical subscription.
No provider credentials, network or actual commands.
"""
import asyncio
from datetime import datetime, timezone, timedelta
import json
import tempfile
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from custom_components.rak_car import client as transport
from custom_components.rak_car.button import RakCarRefreshButton, RakCarButton
from custom_components.rak_car.coordinator import RakCarDataUpdateCoordinator
from custom_components.rak_car.sensor import RakCarSensor


async def run(late_command=False):
    old = (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat()
    catalog = [{"device_id": n, "permissions": {"Control": True},
                "possible_commands": ["GuardOn", "GuardOff"]} for n in (1, 2)]
    sockets = []
    order = []

    class Peer:
        def __init__(self):
            self.frames = asyncio.Queue()
            self.closed = False
            self.sent = []
            self.mode = None
        def emit(self, frame):
            self.frames.put_nowait(json.dumps(frame) + "\x1e")
        def event(self, device_id, **state):
            self.emit({"type": 1, "target": "EventObject",
                       "arguments": [{"device_id": device_id, "device_state": state}]})
        def ack(self, frame, result=None):
            self.emit({"type": 3, "invocationId": frame["invocationId"], "result": result})
        async def send(self, raw):
            frame = json.loads(raw.rstrip("\x1e"))
            if "protocol" in frame:
                self.emit({})
                return
            target = frame.get("target")
            if target is None:
                return
            self.sent.append(frame)
            if target == "GetDevices":
                self.ack(frame, {"data": {"devices": catalog}})
            elif target == "WatchDevice":
                mode = frame["arguments"][0]["keep_offline"]
                order.append(("watch", sockets.index(self) + 1, mode))
                if self.mode is None:
                    self.mode = mode  # Provider latches mode at first watch on a connection.
                    if mode:
                        for n in (1, 2):
                            self.event(n, last_device_exchange_time=old, guard="SafeGuardOn", accum_voltage=12.1)
                    else:
                        assert frame["arguments"] == [{"device_ids": [1], "keep_offline": False}]
                        # An auxiliary frame must never paint the car.
                        self.event(2, last_device_exchange_time=datetime.now(timezone.utc).isoformat(),
                                   guard="SafeGuardOff")
                        if not late_command:
                            sockets[0].event(1, last_device_exchange_time=datetime.now(timezone.utc).isoformat(),
                                             guard="SafeGuardOff", ignition_switch="EngineOff")
                self.ack(frame)
            elif target == "RequestCachedState":
                post = [f for f in self.sent if f["target"] == "GuardOff"]
                reads = [f for f in self.sent if f["target"] == "RequestCachedState"]
                if late_command and post and len(reads) == 3:
                    self.event(1, last_device_exchange_time=datetime.now(timezone.utc).isoformat(),
                               guard="SafeGuardOff")
                else:
                    self.event(1, last_device_exchange_time=old, guard="SafeGuardOn", accum_voltage=12.1)
                self.ack(frame)
            elif target == "GuardOff" and late_command:
                assert frame["arguments"] == [{"device_id": 1}]
                self.ack(frame, {})
            else:
                raise AssertionError(f"Unexpected actuator or provider call: {target}")
        async def recv(self):
            return await self.frames.get()
        def __aiter__(self):
            return self
        async def __anext__(self):
            return await self.recv()
        async def close(self):
            self.closed = True
            order.append(("closed", sockets.index(self) + 1))

    async def until(predicate, timeout=4):
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(.01)

    with tempfile.TemporaryDirectory() as tmp:
        hass = HomeAssistant(tmp)
        c = transport.RakCarClient("synthetic@example.invalid", "synthetic", lambda *_: None,
                                   allow_commands=late_command)
        coord = RakCarDataUpdateCoordinator(hass, c)
        c._state_callback = coord.handle_device_update
        c._catalog_callback = coord.handle_catalog
        c._disconnect_callback = coord.handle_disconnect
        c.reconnect_delay = .01
        c.check_auth_validity = lambda: True
        async def negotiate(*args, **kwargs):
            return {"connectionToken": f"synthetic-{len(sockets)+1}"}, {}
        async def connect(*args, **kwargs):
            assert len(sockets) < 2, "Unrequested reconnect"
            peer = Peer()
            sockets.append(peer)
            return peer
        c.http.request = negotiate
        c.http.connect = connect
        sensor = RakCarSensor(coord, 1, "Fixture", "Test", "battery_voltage", "Battery",
                              "V", SensorDeviceClass.VOLTAGE, None, "accum_voltage",
                              SensorStateClass.MEASUREMENT)
        button = RakCarRefreshButton(coord, 1, "Fixture", "Test")
        with patch.multiple(transport, ACTIVE_REFRESH_SECONDS=20 if late_command else 1.0, ACTIVE_REFRESH_CHECK=.01,
                            MANUAL_WATCH_SETUP_WAIT=.25, MANUAL_WATCH_DATA_WAIT=.25):
            worker = asyncio.create_task(c.run())
            try:
                await until(lambda: c.watch_confirmed and 1 in coord.devices)
                original = sensor.extra_state_attributes.copy()
                assert coord.devices[1]["guard"] == "SafeGuardOn" and button.available
                # Simulate the long-established subscription from the report,
                # not a freshly admitted GetDevices subscription.
                c._initial_watch_not_before = 0
                await button.async_press()
                await until(lambda: any(w[0] == "watch" and w[-1] is False for w in order))
                assert order[:2] == [("watch", 1, True), ("watch", 2, False)], order
                if late_command:
                    await asyncio.sleep(18)
                    control = RakCarButton(coord, 1, "Fixture", "Test", "guard_off",
                                           "Disarm", "GuardOff", "mdi:lock-open")
                    assert control.available, c.command_availability_reason(1, "GuardOff")
                    await control.async_press()
                    assert coord.devices[1]["guard"] == "SafeGuardOn"
                    await asyncio.sleep(3)  # past original active expiry, before +5 cache
                    assert len(sockets) == 2 and not sockets[0].closed and not sockets[1].closed and c.watch_confirmed
                await until(lambda: coord.devices.get(1, {}).get("guard") == "SafeGuardOff", timeout=22 if late_command else 4)
                assert not sockets[1].closed, "a genuine target update must not end the active window"
                await until(lambda: sockets[1].closed, timeout=8 if late_command else 4)
                assert order == [("watch", 1, True), ("watch", 2, False), ("closed", 2)], order
                assert not sockets[0].closed and c.watch_confirmed
                assert coord.devices[1]["guard"] == "SafeGuardOff", coord.devices[1]
                assert coord.devices[2]["guard"] == "SafeGuardOn"
                assert sensor.native_value == 12.1
                assert sensor.extra_state_attributes["field_observed_at"] == original["field_observed_at"]
                assert sensor.extra_state_attributes["source_packet_at"] == original["source_packet_at"]
                assert button.available
                expected = ["GetDevices", "WatchDevice"]
                if late_command:
                    expected += ["RequestCachedState", "GuardOff", "RequestCachedState", "RequestCachedState"]
                assert [f["target"] for f in sockets[1].sent] == ["WatchDevice"]
                assert [f["target"] for f in sockets[0].sent] == expected
                print("PASS: late native command -> both reads -> target state -> passive socket preserved" if late_command else
                      "PASS: native HA button -> dedicated active socket without redundant cache -> primary updates -> only auxiliary closes")
            finally:
                c.stop()
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
                coord.handle_disconnect()


if __name__ == "__main__":
    asyncio.run(run())
    asyncio.run(run(late_command=True))
