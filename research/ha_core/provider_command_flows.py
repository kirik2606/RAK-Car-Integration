"""Actual HA setup/registry/button -> real provider client -> fake HTTP -> observed state.

No provider network, credentials, or car. Transport responses are fabricated.
Auth challenge/token acquisition is isolated from these command-flow assertions.
"""
import asyncio
import tempfile
from time import time
from unittest.mock import AsyncMock, patch
from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pandora_cas.account import PandoraOnlineAccount
from pandora_cas.device import PandoraOnlineDevice
from pandora_cas.enums import BitStatus, CommandID

from custom_components import rak_car
from custom_components.rak_car import config_flow, provider_clients
from custom_components.rak_car.provider_clients import PandoraStateMergeAccountMixin

class StarAuth:
    def __init__(self, _session): pass
    async def application(self, *_): return "synthetic-app"
    async def login(self, *_): return "complete", "synthetic-slid"
    async def exchange(self, slid):
        return {"slid":slid,"slnet":"synthetic-slnet","user_id":"42","expires":int(time())+86400}

class Account(PandoraStateMergeAccountMixin, PandoraOnlineAccount):
    def __init__(self, wire):
        super().__init__(session=None,access_token="synthetic-p")
        self.wire=wire
        self._devices={12:PandoraOnlineDevice(self, {"id":12,"type":"alarm","name":"Synthetic","model":"Test"})}
    async def async_request_updates(self, timestamp=None):
        state={"state_utc":self.wire.stamp,"online":True,
               "bit_state_1":int(BitStatus.LOCKED) if self.wire.armed else 0,
               "voltage":12.4}
        _, changed=self._process_http_state(self._devices[12],state)
        return {12:changed},[]
    async def async_check_access_token(self): return True
    async def async_listen_for_updates(self, **kwargs):
        # The real client subscribes; no traffic or fabricated notification.
        await asyncio.Future()

class Wire:
    def __init__(self, provider):
        self.provider=provider
        self.stamp=int(time())-8
        self.armed=False
        self.reject=False
        self.commands=[]
        self.reads=[]
    async def request(self, method, url, **kwargs):
        self.reads.append((method,url))
        if self.provider=="starline":
            if url.endswith("/user_info"):
                return {"code":200,"devices":[{"device_id":12,"status":1,"alias":"Synthetic",
                       "typename":"Test","ts_activity":self.stamp,"battery":12.4,
                       "functions":["state"],"controls":["arm"],
                       "car_state":{"arm":self.armed,"run":False,"ign":False,"r_start":False,"ts":self.stamp}}],
                       "shared_devices":[]},{}
            if url.endswith("/ctrls_library"):
                return {"code":200,"controls":["arm"]},{}
            if method=="POST" and url.endswith("/device/12/async"):
                payload=kwargs["json"]
                self.commands.append(dict(payload))
                return {"code":200,"device_id":12,"type":payload["type"],"value":payload["value"],
                        "cmd_id":"A"*32,"status":4 if self.reject else 2,"time_start":1234,"now":1234},{}
        elif self.provider=="zont":
            if url.endswith("/widget/v3/devices"):
                return {"ok":True,"devices":[{"id":12,"online":True,"device_info":{"model":"ZTC-700","widget_type":"ztc"}}]},{}
            if url.endswith("/devices"):
                return {"ok":True,"devices":[{"id":12,"devtype":"ZTC-700","name":"Synthetic",
                    "io":{"guard-state":"enabled" if self.armed else "disabled","engine-state":False}}]},{}
            if url.endswith("/load_data"):
                return {"responses":[{"device_id":12,"ok":True,"ztc_state":{"voltage":[[self.stamp,12.4]]}}]},{}
            if method=="POST" and url.endswith("/set_io_port"):
                self.commands.append(dict(kwargs["json"]))
                return {"ok":not self.reject},{}
        elif self.provider=="pandora" and method=="POST" and url.endswith("/api/devices/command"):
            self.commands.append(dict(kwargs["data"]))
            return {"action_result":{"12":"rejected" if self.reject else "sent"}},{}
        raise AssertionError(f"Unmocked {self.provider} transport endpoint {method}")

async def run():
    with tempfile.TemporaryDirectory() as tmp:
        hass=HomeAssistant(tmp)
        loader.async_setup(hass)
        hass.config.skip_pip=True
        # No discovery of host adapters: these synthetic tests require no network.
        with patch("homeassistant.components.network.network.async_load_adapters",new=AsyncMock(return_value=[])):
            assert await async_from_config_dict({}, hass) is hass
            await hass.async_start()
        manager=hass.config_entries.flow
        wires={}
        real_factory=provider_clients.make_external_client
        def factory(hass_arg,data,*args,**kwargs):
            client=real_factory(hass_arg,data,*args,**kwargs)
            wire=Wire(data["provider"])
            client.http=wire
            wires[id(client)]=wire
            # Keep the real command/window logic but drive a single post-read
            # explicitly after each assertion about ACK versus actual state.
            client.guard_refresh_delay=60
            client.guard_refresh_window=120
            if data["provider"]=="pandora":
                async def authenticate():
                    client.data["_account"]="synthetic-provider-account"
                    client.data["access_token"]="synthetic-p"
                    client.account=Account(wire)
                client._authenticate=authenticate
            return client

        async def open_flow(provider):
            first=await manager.async_init("rak_car",context={"source":"user"})
            return await manager.async_configure(first["flow_id"],{"provider":provider})
        async def enter(flow,values):
            return await manager.async_configure(flow["flow_id"],values)

        try:
            with (
                patch.object(rak_car,"make_external_client",side_effect=factory),
                patch.object(config_flow,"make_external_client",side_effect=factory),
                patch.object(config_flow,"StarlineAuth",StarAuth),
                patch.object(config_flow,"load_provider_config",return_value={"ZONT_CLIENT_EMAIL":"synthetic@example.invalid"}),
                patch.object(config_flow,"zont_token",new=AsyncMock(return_value="synthetic-z")),
                patch.object(config_flow,"async_get_clientsession",return_value=None),
                patch.object(provider_clients,"async_get_clientsession",return_value=None),
            ):
                for provider in ("starline","pandora","zont"):
                    flow=await open_flow(provider)
                    if provider=="starline":
                        flow=await enter(flow,{"app_id":"synthetic-id","app_secret":"synthetic-secret"})
                        assert flow["step_id"]=="starline_login",flow
                    result=await enter(flow,{"email":"synthetic@example.invalid","password":"synthetic"})
                    assert result["type"]=="create_entry",(provider,result)
                    await hass.async_block_till_done()
                    entry=next(e for e in hass.config_entries.async_entries("rak_car") if e.data["provider"]==provider)
                    assert entry.state is ConfigEntryState.LOADED, (provider,entry.state,entry.reason)
                    co=hass.data["rak_car"][entry.entry_id]
                    client=co.client; wire=wires[id(client)]
                    key=co.catalog[0]["device_id"]
                    registry=er.async_get(hass)
                    guard=registry.async_get_entity_id("binary_sensor","rak_car",f"rak_car_{key}_guard")
                    on=registry.async_get_entity_id("button","rak_car",f"rak_car_{key}_guard_on")
                    off=registry.async_get_entity_id("button","rak_car",f"rak_car_{key}_guard_off")
                    assert key.startswith(provider+"_") and guard and on and off, (provider,key,guard,on,off)
                    assert hass.states.get(guard).state=="off"
                    async def press(entity, should_ack):
                        try:
                            await hass.services.async_call("button","press",{"entity_id":entity},blocking=True)
                        except HomeAssistantError:
                            assert not should_ack,(provider,"unexpected rejection")
                        else:
                            assert should_ack,(provider,"unproven result reported as success")
                    await press(on, provider!="zont")
                    assert len(wire.commands)==1 and hass.states.get(guard).state=="off",provider
                    first=wire.commands[0]
                    if provider=="starline":
                        assert first=={"type":"arm","value":1}
                    elif provider=="pandora":
                        assert (first["id"],first["command"])==(12,int(CommandID.LOCK))
                    else:
                        assert first["device_id"]==12 and first["value"]=="enabled"
                    assert client.command_acknowledged==(0 if provider=="zont" else 1)
                    # ACK is not state. Only now let a separately received
                    # account observation establish the new guard status.
                    pending=client._guard_refresh_pending[key]
                    if provider=="starline":
                        # A before-dispatch packet is valid display evidence
                        # but cannot confirm the command/window.
                        wire.armed=True; wire.stamp=int(pending["sent_wall"])-1
                        before={key:client.field_observed_monotonic[key]["guard"]}
                        await client._read_guard_state({key:pending},before)
                        co._flush(key)
                        await hass.async_block_till_done()
                        assert hass.states.get(guard).state=="on"
                        assert not client._guard_confirmed(key,pending)
                        packet, receipt=client.packet_provenance(key)["guard"]
                        assert packet.timestamp()==wire.stamp and receipt>packet
                        assert "guard" not in client.field_measured_at.get(key,{})
                        if hasattr(co,"packet_clocks"):
                            attrs=hass.states.get(guard).attributes
                            assert attrs["source_packet_at"]==packet.isoformat()
                            assert attrs["field_received_at"]==receipt.isoformat()
                            assert attrs["vehicle_measured_at"] is None
                    # A second-resolution source sample must be strictly
                    # after dispatch and not in the future at receipt.
                    sent=pending.get("sent_wall",time())
                    while int(time()) <= sent:
                        await asyncio.sleep(.05)
                    wire.armed=True; wire.stamp=int(time())
                    before={key:client.field_observed_monotonic[key]["guard"]}
                    if provider=="starline":
                        # Ordinary account poll can prove the same field only
                        # with its own accepted new exact packet timestamp.
                        client.publish(await client.refresh(),fresh=client.fresh_paths)
                    else:
                        await client._read_guard_state({key:pending},before)
                    co._flush(key)
                    await hass.async_block_till_done()
                    assert client._guard_confirmed(key,pending),provider
                    assert hass.states.get(guard).state=="on",provider
                    assert len(wire.commands)==1
                    # Explicit command refusal cannot mutate any state or
                    # silently replay the actuator.
                    wire.reject=True
                    await press(off,False)
                    assert len(wire.commands)==2
                    assert hass.states.get(guard).state=="on",provider
                    if key in client._guard_refresh_pending:
                        pending=client._guard_refresh_pending[key]
                        before={key:client.field_observed_monotonic[key]["guard"]}
                        await client._read_guard_state({key:pending},before)
                        assert not client._guard_confirmed(key,pending)
                    assert len(wire.commands)==2
                    print(f"PASS: {provider} actual HA setup/discovery/buttons/wire/independent observation/rejection")
                for entry in list(hass.config_entries.async_entries("rak_car")):
                    assert await hass.config_entries.async_unload(entry.entry_id)
                await hass.async_block_till_done()
        finally:
            await hass.async_stop(force=True)

asyncio.run(run())
