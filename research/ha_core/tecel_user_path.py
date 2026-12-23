"""Offline journey: HA connection form → two discovered vehicles → user button → actual state.

Only sign-in and the transport peer are simulated. No live account/vehicle,
credential, SMS, cloud connection, or actuator. Run with networking disabled.
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch

from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.exceptions import HomeAssistantError

from custom_components import rak_car
from custom_components.rak_car import config_flow
from custom_components.rak_car.client import RakCarClient


class MemorySocket:
    def __init__(self):
        self.frames = asyncio.Queue()
        self.sent = []

    async def send(self, message):
        frame = json.loads(message.rstrip("\x1e"))
        self.sent.append(frame)
        self.frames.put_nowait(frame)

    async def close(self):
        pass


DEVICES = [
    {"device_id": i, "name": "Same example name", "model": "Fixture",
     "permissions": {"Control": True}, "possible_commands": {
        "autolaunchOnSettings": True, "autolaunchOffSettings": True}}
    for i in [31, 32]
]


def telemetry(client, device_id, at, **fields):
    client.handle_event_object([{"device_id": device_id, "device_state": {
        "last_device_exchange_time": at.isoformat(), **fields}}])


async def pull(socket, expected):
    frame = await asyncio.wait_for(socket.frames.get(), timeout=6)
    assert frame["target"] == expected, (expected, frame)
    return frame


async def ack(client, frame, result=None):
    await client._handle_record({"type": 3, "invocationId": frame["invocationId"],
                                 "result": result})


async def peer_session(client):
    """Use the production discovery/watch parsers rather than seeding client state."""
    socket = client.websocket = MemorySocket()
    try:
        await client.get_devices()
        await ack(client, await pull(socket, "GetDevices"), {"data": {"devices": DEVICES}})
        watch = await pull(socket, "WatchDevice")
        assert watch["arguments"] == [{"device_ids": [31, 32], "keep_offline": True}]
        initial = datetime.now(timezone.utc) - timedelta(seconds=20)
        for n in (31, 32):
            telemetry(client, n, initial, connection_state="Connected",
                      autolaunch="EnabledNormalStop", ignition_switch="EngineOffNoKey", accum_voltage=12.1)
        await ack(client, watch)
        await asyncio.Event().wait()
    finally:
        await client._disconnect()


async def wait_state(hass, key, value):
    async with asyncio.timeout(6):
        while hass.states.get(key) is None or hass.states.get(key).state != value:
            await asyncio.sleep(.025)


async def run(hass):
    loader.async_setup(hass)
    hass.config.skip_pip = True
    assert await async_from_config_dict({"homeassistant": {
        "name": "Offline RAK fixture", "latitude": 51, "longitude": 4,
        "elevation": 0, "unit_system": "metric", "time_zone": "UTC", "country": "NL"}}, hass) is hass
    await hass.async_start()
    auth = AsyncMock(return_value=True)
    with (patch.object(RakCarClient, "authenticate", auth),
          patch.object(RakCarClient, "run", peer_session),
          patch.object(rak_car, "async_get_clientsession", return_value=None),
          patch.object(config_flow, "async_get_clientsession", return_value=None)):
        flow = hass.config_entries.flow
        step = await flow.async_init("rak_car", context={"source": "user"})
        assert step["step_id"] == "user", step
        step = await flow.async_configure(step["flow_id"], {"provider": "prizrak"})
        assert step["step_id"] == "prizrak", step
        step = await flow.async_configure(step["flow_id"], {"email": "example@example.invalid",
                                                            "password": "offline-only"})
        assert step["type"] == "create_entry", step
        await hass.async_block_till_done()
        entry, = hass.config_entries.async_entries("rak_car")
        try:
            assert entry.state is ConfigEntryState.LOADED and auth.await_count == 2, entry.state
            co = hass.data["rak_car"][entry.entry_id]
            assert [v["device_id"] for v in co.catalog] == [31, 32]
            client = co.client
            registry = er.async_get(hass)
            def entity(domain, i, name):
                key = registry.async_get_entity_id(domain, "rak_car", f"rak_car_{i}_{name}")
                assert key, (domain, i, name)
                return key
            start = entity("button", 31, "autolaunch_on")
            remote = entity("binary_sensor", 31, "remote_start")
            other = entity("binary_sensor", 32, "remote_start")
            await wait_state(hass, remote, "off")
            await wait_state(hass, other, "off")
            # No real sign-in; service context is a local synthetic authenticated user.
            user = await hass.auth.async_create_user("Local fixture")
            ctx = Context(user_id=user.id)
            def press(button):
                return asyncio.create_task(hass.services.async_call(
                    "button", "press", {"entity_id": button}, blocking=True, context=ctx))
            attempt = press(start)
            outbound = await pull(client.websocket, "AutolaunchOn")
            assert outbound["arguments"][0]["device_id"] == 31
            await ack(client, outbound, {"success": True})
            await attempt
            assert hass.states.get(remote).state == "off", "RPC ACK changed vehicle telemetry"
            # Physical state must come from this same vehicle, not an update to its neighbour.
            stamp = datetime.now(timezone.utc)
            telemetry(client, 32, stamp, autolaunch="EnabledStarted", ignition_switch="EngineStarted",
                      autolaunch_remaining_time=17)
            await wait_state(hass, other, "on")
            assert hass.states.get(remote).state == "off"
            telemetry(client, 31, stamp-timedelta(minutes=2), autolaunch="EnabledStarted")
            assert client.device_states[31]["autolaunch"] == "EnabledNormalStop"
            t = datetime.now(timezone.utc)
            telemetry(client, 31, t, autolaunch="EnabledStarted")
            telemetry(client, 31, t, ignition_switch="EngineStarted", autolaunch_remaining_time=18)
            await wait_state(hass, remote, "on")
            assert sum(f.get("target") == "AutolaunchOn" for f in client.websocket.sent) == 1
            # A server rejection cannot become a speculative stopped state or an automatic retry.
            stop = entity("button", 31, "autolaunch_off")
            attempt = press(stop)
            outbound = await pull(client.websocket, "AutolaunchOff")
            assert outbound["arguments"][0]["device_id"] == 31
            await ack(client, outbound, {"success": False, "status": "denied"})
            try:
                await attempt
            except HomeAssistantError:
                pass
            else:
                raise AssertionError("Rejected Stop was reported as accepted")
            assert hass.states.get(remote).state == "on"
            assert sum(f.get("target") == "AutolaunchOff" for f in client.websocket.sent) == 1
            print("PASS: real HA Tecel config flow, 2 equal-name cars, selected user Start, "
                  "ACK/foreign/old are not success, physical split session confirms, denied Stop no retry")
        finally:
            await hass.config_entries.async_unload(entry.entry_id)


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        # Discovery reads the installed package, not the develop tree.
        components = Path(tmp) / "custom_components"
        components.mkdir()
        (components / "rak_car").symlink_to(Path(rak_car.__file__).resolve().parent, target_is_directory=True)
        hass = HomeAssistant(tmp)
        try:
            # Isolated runner has no physical adapters; do not enumerate host networking.
            with patch("ifaddr.get_adapters", return_value=[]):
                await run(hass)
        finally:
            await hass.async_stop(force=True)

if __name__ == "__main__":
    asyncio.run(main())
