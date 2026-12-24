"""HA Core real-runtime smoke test. Network disabled by Docker."""
import asyncio
import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from time import perf_counter, monotonic
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
import tempfile

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, Context
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from custom_components import rak_car
from custom_components.rak_car.coordinator import RakCarDataUpdateCoordinator
from custom_components.rak_car.sensor import RakCarSensor
from custom_components.rak_car.binary_sensor import RakCarBinarySensor
from custom_components.rak_car.device_tracker import RakCarDeviceTracker
from custom_components.rak_car.button import RakCarButton, RakCarRefreshButton
from homeassistant.exceptions import HomeAssistantError
from unittest.mock import AsyncMock
from custom_components.rak_car.config_flow import ConfigFlow
from custom_components.rak_car.client import RakCarClient
from custom_components.rak_car.provider_clients import PandoraClient, StarlineClient, ZontClient
from custom_components.rak_car.provider_model import zont_state
from custom_components.rak_car.http_transport import CloudHTTP
from custom_components.rak_car.diagnostics import async_get_config_entry_diagnostics
from websockets.asyncio.client import connect


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        hass = HomeAssistant(tmp)
        client = RakCarClient("synthetic@example.invalid", "synthetic", lambda *_: None)
        coordinator = RakCarDataUpdateCoordinator(hass, client)
        sensor = RakCarSensor(coordinator, 1, "Synthetic", "Test", "speed", "Speed",
                              "km/h", SensorDeviceClass.SPEED, "mdi:speedometer",
                              "speed", SensorStateClass.MEASUREMENT)
        binary = RakCarBinarySensor(coordinator, 1, "Synthetic", "Test", "guard",
                                    "Guard", None, "guard")
        tracker = RakCarDeviceTracker(coordinator, 1, "Synthetic", "Test")
        button = RakCarButton(coordinator, 1, "Synthetic", "Test", "guard_on",
                              "Guard On", "GuardOn", "mdi:shield")
        seen = []
        remove = coordinator.async_add_listener(lambda: seen.append(sensor.native_value))
        now = datetime.now(timezone.utc)
        client.field_observed_at = {1: {key: now for key in ("speed", "connection_state", "geo.lat", "geo.lon")}}
        client.field_observed_monotonic = {1: {key: monotonic() for key in client.field_observed_at[1]}}
        for value in (0, 20, 0):
            coordinator.handle_device_update(1, {"connection_state": "Connected", "speed": value,
                                                  "geo": {"lat": 51.0, "lon": 4.0}})
        assert seen == [0, 20, 0], seen
        assert sensor.available and sensor.native_unit_of_measurement == "km/h"
        voltage = RakCarSensor(coordinator, 1, "Synthetic", "Test", "battery_voltage", "Battery", "V", SensorDeviceClass.VOLTAGE, None, "accum_voltage", SensorStateClass.MEASUREMENT)
        assert voltage.suggested_display_precision == 1
        assert sensor.extra_state_attributes["field_observed_at"] == now.isoformat()
        assert binary.is_on is None
        assert tracker.available and tracker.latitude == 51.0
        assert not button.available
        with patch.object(client, "command_available", return_value=True), patch.object(
                client, "send_command", new_callable=AsyncMock, return_value=True) as send:
            assert button.available
            for context in (Context(), Context(user_id="synthetic", parent_id="parent"), Context(user_id="synthetic")):
                button.async_set_context(context)
                await button.async_press()
            assert send.await_count == 3
            send.assert_awaited_with(1, "GuardOn")
        # Exact native button, provider-first Start only for a direct HA user.
        manual = RakCarClient("manual@example.invalid", "synthetic", lambda *_: None, allow_commands=True)
        manual.devices = [{"device_id": 42, "permissions": {"Control": True}, "possible_commands": {
            "autolaunchOnSettings": True, "autolaunchOffSettings": True}}]
        manual._session_discovered = manual.watch_confirmed = True
        manual.websocket = SimpleNamespace(send=AsyncMock(), close=AsyncMock())
        manual.handle_event_object([{"device_id": 42, "device_state": {
            "connection_state": "ConnectFailed", "ignition_switch": "EngineOffNoKey", "connected": True}}])
        manual.field_observed_monotonic[42]["engine_running"] -= 300
        manual_coordinator = RakCarDataUpdateCoordinator(hass, manual)
        manual_button = RakCarButton(manual_coordinator, 42, "Synthetic", "Test", "autolaunch_on",
                                     "Start", "AutolaunchOn", "mdi:engine")
        assert manual_button.available
        assert not manual.command_available(42, "AutolaunchOn")
        for context in (Context(), Context(user_id="synthetic", parent_id="automation")):
            manual_button.async_set_context(context)
            try:
                await manual_button.async_press()
            except HomeAssistantError:
                pass
            else:
                raise AssertionError("Automation inherited the native manual lane")
        manual.websocket.send.assert_not_awaited()
        manual_button.async_set_context(Context(user_id="synthetic"))
        press = asyncio.create_task(manual_button.async_press())
        await asyncio.sleep(0)
        manual.websocket.send.assert_awaited_once()
        frame = json.loads(manual.websocket.send.call_args.args[0].rstrip("\x1e"))
        assert frame["target"] == "AutolaunchOn" and frame["arguments"] == [{"device_id": 42}]
        await manual._handle_record({"type": 3, "invocationId": frame["invocationId"], "result": True})
        await press
        # Actual HA native button, actual per-vehicle post-command scheduling, fake socket.
        async with asyncio.timeout(8):
            while manual.websocket.send.await_count < 2:
                await asyncio.sleep(.05)
        wire = [json.loads(c.args[0].rstrip("\x1e")) for c in manual.websocket.send.await_args_list]
        assert [x["target"] for x in wire] == ["AutolaunchOn","RequestCachedState"]
        assert wire[-1]["arguments"] == [{"device_id":42}]
        stamp = datetime.now(timezone.utc)
        manual.handle_event_object([{"device_id":42,"device_state":{"autolaunch":"EnabledStarted","last_device_exchange_time":stamp.isoformat()}}])
        receipt = manual.field_observed_monotonic[42]["autolaunch"]
        manual.handle_event_object([{"device_id":42,"device_state":{"autolaunch":"EnabledNormalStop","last_device_exchange_time":(stamp-timedelta(seconds=2)).isoformat()}}])
        assert manual.device_states[42]["autolaunch"] == "EnabledStarted" and manual.field_observed_monotonic[42]["autolaunch"] == receipt
        assert 42 in manual._post, "phase alone must not cancel the available second read"
        # Separate physical confirmation proves the engine started. No timer
        # had been published for this test vehicle; do not require one.
        await asyncio.sleep(.01)
        ignition_stamp = datetime.now(timezone.utc)
        manual.handle_event_object([{"device_id":42,"device_state":{"ignition_switch":"EngineStarted",
                                       "last_device_exchange_time":ignition_stamp.isoformat()}}])
        assert 42 not in manual._post, "coherent phase+engine push should cancel second read"
        assert manual.websocket.send.await_count == 2, "actuator must not be sent twice"
        await manual._disconnect()
        print("PASS: native HA Tecel Start, authentic direct user only, no preread on ConnectFailed")
        # The real native HA button uses the same exact, read-only coordinator
        # admission as the gateway. Accepted does not write or age HA state.
        coordinator.handle_catalog([{"device_id": 1, "name": "Synthetic"}])
        client._session_discovered = client.watch_confirmed = True
        client.devices = [{"device_id": 1}]
        client.websocket = SimpleNamespace(send=AsyncMock(), close=AsyncMock())
        refresh_button = RakCarRefreshButton(coordinator, 1, "Synthetic", "Test")
        assert refresh_button.translation_key == "refresh_data"
        assert refresh_button.unique_id == "rak_car_1_refresh_data"
        assert refresh_button.entity_id == "button.rak_car_1_refresh_data" and refresh_button.available
        strings = Path(rak_car.__file__).parent
        translated = json.loads((strings / "translations/ru.json").read_text())
        assert translated["entity"]["button"]["refresh_data"]["name"] == "Обновить данные"
        old_receipt = sensor.extra_state_attributes["field_observed_at"]
        await refresh_button.async_press()
        assert await coordinator.async_request_vehicle_refresh(1, lambda: True) == "reused"
        assert await coordinator.async_request_vehicle_refresh(2, lambda: True) == "unavailable"
        await client._manual_watch_task
        client.websocket.send.assert_awaited_once()
        transport = json.loads(client.websocket.send.call_args.args[0].rstrip("\x1e"))
        assert transport["target"] == "RequestCachedState" and transport["arguments"] == [{"device_id": 1}]
        assert sensor.extra_state_attributes["field_observed_at"] == old_receipt
        await client._handle_record({"type": 3, "invocationId": transport["invocationId"], "result": True})
        try:
            await refresh_button.async_press()
        except HomeAssistantError as error:
            assert error.translation_key == "vehicle_refresh_deferred"
        else:
            raise AssertionError("Native button did not report deferred")
        client._cache_windows.pop(1, None)  # Below: independent fixture events.
        print("PASS: real HA refresh button, exact target, reuse, deferred, no fabricated freshness")
        # Low-priority updates coalesce without resetting the trailing deadline.
        client.field_observed_at[1]["accum_voltage"] = now
        client.field_observed_monotonic[1]["accum_voltage"] = monotonic()
        start = perf_counter()
        coordinator.handle_device_update(1, {"connection_state": "Connected", "speed": 0,
                                              "geo": {"lat": 51.0, "lon": 4.0}, "accum_voltage": 12.1})
        coordinator.handle_device_update(1, {"connection_state": "Connected", "speed": 0,
                                              "geo": {"lat": 51.0, "lon": 4.0}, "accum_voltage": 12.2})
        assert "accum_voltage" not in coordinator.devices[1]
        await asyncio.sleep(0.85)
        assert coordinator.devices[1]["accum_voltage"] == 12.2
        print("PASS: trailing flush, elapsed ms:", round((perf_counter() - start) * 1000, 1))
        # A coalesced voltage must carry its own sample time, even while
        # another car publishes and causes entities to refresh.
        voltage_state = {**coordinator.devices[1]}
        old_measurement, new_measurement = now - timedelta(seconds=2), now - timedelta(seconds=1)
        client.field_measured_at = {1: {"accum_voltage": old_measurement}}
        coordinator.handle_device_update(1, voltage_state)
        coordinator._flush(1)
        client.field_measured_at[1]["accum_voltage"] = new_measurement
        coordinator.handle_device_update(1, {**voltage_state, "accum_voltage": 12.4})
        coordinator.handle_device_update(2, {"connection_state": "Connected"})
        assert voltage.native_value == 12.2
        assert voltage.extra_state_attributes["vehicle_measured_at"] == old_measurement.isoformat()
        coordinator._flush(1)
        assert voltage.native_value == 12.4
        assert voltage.extra_state_attributes["vehicle_measured_at"] == new_measurement.isoformat()
        # Restore the original snapshot for the age/disconnect checks below.
        client.field_measured_at[1]["accum_voltage"] = old_measurement
        coordinator.handle_device_update(1, voltage_state)
        coordinator._flush(1)
        # HA subscribers must receive measurement expiry even when the receipt
        # clock stays fresh (e.g. delayed cloud data not fresh on the vehicle).
        age_probe_now = datetime.now(timezone.utc)
        older_measurement = age_probe_now - timedelta(seconds=115)
        client.field_measured_at[1]["accum_voltage"] = older_measurement
        coordinator.handle_device_update(1, voltage_state)
        coordinator._flush(1)
        assert voltage.extra_state_attributes["quality"] == "unverified"
        before_age_event = len(seen)
        with patch("custom_components.rak_car.coordinator.dt_util.utcnow",
                   return_value=age_probe_now + timedelta(seconds=6)):
            coordinator._age_timer.cancel()
            coordinator._check_age()
            assert len(seen) == before_age_event + 1
            assert voltage.extra_state_attributes["quality"] == "stale"
        client.field_measured_at[1]["accum_voltage"] = old_measurement
        coordinator.handle_device_update(1, voltage_state)
        coordinator._flush(1)
        # An expiry is a local policy, not a cloud disconnection or source timestamp.
        coordinator.observed_monotonic[1]["speed"] = monotonic() - 121
        client.field_observed_monotonic[1]["speed"] = coordinator.observed_monotonic[1]["speed"]
        coordinator._age_timer.cancel()
        coordinator._check_age()
        assert sensor.available and sensor.native_value == 0
        assert sensor.extra_state_attributes["quality"] == "stale"
        assert sensor.extra_state_attributes["last_known"] is True
        # Keep last-known fields during a vehicle-only outage.
        client.field_observed_at[1]["connection_state"] = datetime.now(timezone.utc)
        client.field_observed_monotonic[1]["connection_state"] = monotonic()
        parked = {"connection_state": "Disconnected", "speed": 0,
                  "geo": {"lat": 51.0, "lon": 4.0}, "accum_voltage": 12.2, "gsm_level": 4}
        client.field_observed_at[1]["gsm_level"] = now
        client.field_observed_monotonic[1]["gsm_level"] = monotonic()
        coordinator.handle_device_update(1, parked)
        assert sensor.available and tracker.available and voltage.available
        assert voltage.native_value == 12.2
        assert voltage.extra_state_attributes["quality"] == "unverified"
        assert sensor.extra_state_attributes["quality"] == "stale"
        gsm = RakCarSensor(coordinator, 1, "Synthetic", "Test", "gsm_level", "GSM", "%", None, None, "gsm_level", SensorStateClass.MEASUREMENT)
        assert gsm.native_value == 40
        client.field_observed_monotonic[1]["connection_state"] = monotonic()
        coordinator.handle_device_update(1, {**parked, "connection_state": "Connected"})
        assert voltage.available and voltage.extra_state_attributes["quality"] == "unverified"
        # Other providers retain the conservative connection/epoch policy.
        with patch.object(client, "command_session_independent", False):
            coordinator._recompute_stale()
            assert voltage.extra_state_attributes["quality"] == "stale"
        coordinator._recompute_stale()
        print("PASS: parked/offline last-known values, observation age and GSM scaling")
        # Pending snapshots must never reappear after disconnect.
        coordinator.handle_device_update(1, {"connection_state": "Connected", "speed": 0,
                                              "geo": {"lat": 51.0, "lon": 4.0}, "accum_voltage": 12.3})
        coordinator.handle_disconnect()
        await asyncio.sleep(0.8)
        assert coordinator.devices == {}
        assert not sensor.available and not tracker.available
        remove()
        hass.data["rak_car"] = {"test": coordinator}
        diag = await async_get_config_entry_diagnostics(hass, SimpleNamespace(entry_id="test"))
        assert "synthetic" not in repr(diag).lower()
        assert diag["physical_confirmation_available"] is False
        # No configuration or manual unit confirmation is needed.
        opt_entry = ConfigEntry(
            data={}, options={}, discovery_keys=MappingProxyType({}), domain="rak_car", minor_version=1,
            source="user", subentries_data=None, title="Synthetic timer", unique_id=None, version=1)
        src, dst = "autolaunch_remaining_time", "remote_start_remaining_minutes"
        # Real event -> coordinator -> actual HA entities, not fabricated wire state.
        phase_client = RakCarClient("synthetic@example.invalid", "synthetic",
                                    lambda device, snapshot: phase_co.handle_device_update(device, snapshot))
        phase_co = RakCarDataUpdateCoordinator(hass, phase_client, opt_entry)
        phase_client.devices = [{"device_id": 1}]
        phase_client._session_discovered = phase_client.watch_confirmed = True
        phase_id = "remote_start_phase"
        mode = RakCarSensor(phase_co, 1, "Synthetic", "Test", phase_id, "Remote Start Phase",
                            None, None, "mdi:engine", phase_id, None)
        session = RakCarBinarySensor(phase_co, 1, "Synthetic", "Test", "remote_start",
                                     "Remote Start", None, "remote_start")
        minutes = RakCarSensor(phase_co, 1, "Synthetic", "Test", dst, "Timer", "min",
                               None, None, dst, None)
        assert mode.unique_id == "rak_car_1_remote_start_phase"
        for raw, phase, active in (
                ("EnabledNormalStop", "off", False), ("EnabledStarting", "starting", None),
                ("EnabledStarted", "on", True)):
            update = {"autolaunch": raw}
            if active is True:
                update[src] = 20
            phase_client.handle_event_object([{"device_id": 1, "device_state": update}])
            assert mode.available and mode.native_value == phase
            assert session.available and session.is_on is active
            assert mode.extra_state_attributes["field_observed_at"] == session.extra_state_attributes["field_observed_at"]
            assert mode.extra_state_attributes["vehicle_measured_at"] is None
            assert minutes.native_value == (20 if active is True else None)
        original = minutes.extra_state_attributes["field_observed_at"]
        phase_client.handle_event_object([{"device_id": 1, "device_state": {src: 20}}])
        phase_co._flush(1)
        assert minutes.extra_state_attributes["field_observed_at"] == original
        for raw in (19.0, 18.0, 1):
            phase_client.handle_event_object([{"device_id": 1, "device_state": {src: raw}}])
            phase_co._flush(1)
            assert minutes.native_unit_of_measurement == "min" and minutes.native_value == int(raw)
            assert minutes.extra_state_attributes["vehicle_measured_at"] is None
            assert minutes.extra_state_attributes["field_observed_at"] == phase_client.active_timer_sample(1)[1].isoformat()
        phase_client.handle_event_object([{"device_id": 1, "device_state": {src: None}}])
        phase_co._flush(1)
        assert minutes.native_value is None and not minutes.available
        phase_co.handle_disconnect()
        assert not mode.available and not session.available
        print("PASS: automatic Tecel whole-minute entity, per-field clocks and all three remote start phases")
        # Production client -> real HA coordinator -> real sensor paths for
        # interleaved telemetry. The expired read window is deliberately left
        # populated, exactly as after a normal manual refresh.
        late = RakCarClient("synthetic@example.invalid", "synthetic",
                            lambda device, snapshot: late_co.handle_device_update(device, snapshot),
                            allow_commands=True)
        late_co = RakCarDataUpdateCoordinator(hass, late, opt_entry)
        late.devices = [{"device_id": 88, "permissions": {"Control": True},
                         "possible_commands": {"autolaunchProlongate": True}}]
        late._session_discovered = late.watch_confirmed = True
        late.websocket = SimpleNamespace(send=AsyncMock(), close=AsyncMock())
        late_engine = RakCarBinarySensor(late_co, 88, "Synthetic", "Test", "engine_running",
                                         "Engine", BinarySensorDeviceClass.RUNNING, "engine_running")
        late_session = RakCarBinarySensor(late_co, 88, "Synthetic", "Test", "remote_start",
                                          "Remote Start", None, "remote_start")
        late_phase = RakCarSensor(late_co, 88, "Synthetic", "Test", phase_id, "Phase",
                                  None, None, "mdi:engine", phase_id, None)
        late_minutes = RakCarSensor(late_co, 88, "Synthetic", "Test", dst, "Timer",
                                    "min", None, None, dst, None)
        late_voltage = RakCarSensor(late_co, 88, "Synthetic", "Test", "battery_voltage", "Battery",
                                    "V", SensorDeviceClass.VOLTAGE, None, "accum_voltage", SensorStateClass.MEASUREMENT)
        base = datetime.now(timezone.utc) - timedelta(seconds=40)
        def late_event(offset, **fields):
            stamp = (base + timedelta(seconds=offset)).isoformat()
            late.handle_event_object([{"device_id":88,"device_state":{
                "last_device_exchange_time":stamp, **fields}}])
            late_co._flush(88)
        late_event(0, ignition_switch="EngineOff", autolaunch="EnabledNormalStop",
                   autolaunch_remaining_time=0)
        late._cache_windows[88] = (monotonic() - 21, base - timedelta(seconds=21))
        late_event(5, accum_voltage=14)
        voltage_attrs = late_voltage.extra_state_attributes
        late_event(4, ignition_switch="EngineStarted", autolaunch="EnabledStarted",
                   autolaunch_remaining_time=17, accum_voltage=10)
        assert late_engine.is_on is True and late_session.is_on is True
        assert late_phase.native_value == "on"
        assert late_voltage.native_value == 14 and late_voltage.extra_state_attributes == voltage_attrs
        assert late_phase.extra_state_attributes == late_session.extra_state_attributes
        learned = late_engine.extra_state_attributes
        assert learned["field_observed_at"] == (base + timedelta(seconds=4)).isoformat()
        assert learned["vehicle_measured_at"] is None and learned["quality"] == "unverified"
        assert late_minutes.native_value is None and not late_minutes.available
        assert not late.additional_command_ready(88, "AutolaunchExtend")
        late_event(4, ignition_switch="EngineOff", autolaunch="EnabledNormalStop")
        assert late_engine.is_on is True and late_session.is_on is True
        assert late_engine.extra_state_attributes == learned
        # A genuinely newer ordinary event can clear the display fragment.
        late_event(6, ignition_switch="EngineOff", autolaunch="EnabledNormalStop")
        assert late_engine.is_on is False and late_session.is_on is False
        assert late_minutes.native_value is None and not late_minutes.available
        assert not late.additional_command_ready(88, "AutolaunchExtend")
        # After the earlier cache window, one authoritative phase+timer exchange
        # can arrive after a different, newer voltage frame. Keep the timer and
        # real capability without issuing a command.
        late_event(36, accum_voltage=14.1)
        late_event(34, ignition_switch="EngineStarted", autolaunch="EnabledStarted",
                   autolaunch_remaining_time=17, geo={"lat":51.1,"lon":3.0})
        assert late_minutes.native_value == 17 and late_minutes.available
        assert late.additional_command_ready(88, "AutolaunchExtend")
        assert late_engine.is_on is True and late_session.is_on is True
        assert late_voltage.native_value == 14.1
        late_tracker = RakCarDeviceTracker(late_co, 88, "Synthetic", "Test")
        assert late_tracker.available
        late_event(37, geo={"lat":51.2})
        assert not late_tracker.available
        lat,lon = (late_co.field_attributes(88, "geo." + axis) for axis in ("lat", "lon"))
        assert lat["source_packet_at"] != lon["source_packet_at"]
        late_event(37, geo={"lon":4.0})
        assert late_tracker.available and late_tracker.longitude == 4.0
        assert late_co.field_attributes(88,"geo.lon")["vehicle_measured_at"] is None
        late_co.handle_catalog([{"device_id":88}])
        late_co.handle_catalog([])
        assert not late_tracker.available and not late_engine.available
        late_co.handle_disconnect()
        await late._disconnect()
        print("PASS: real HA entities preserve ordered split phase/engine and do not invent session timer")
        # The exact-runtime Docker test deliberately does not start HA networking.
        # Only the injected HTTP session is fake; the provider projection and entities are real.
        with patch("custom_components.rak_car.provider_clients.async_get_clientsession", return_value=object()):
            zont_client = ZontClient(hass, {"provider": "zont", "_account": "synthetic"},
                                     lambda device, snapshot: zont_co.handle_device_update(device, snapshot))
        zont_co = RakCarDataUpdateCoordinator(hass, zont_client)
        raw = {"io": {"engine-state": False, "auto-ignition": {
            "available": True, "state": "enabling", "current_mode": {"engine": True},
        }}}
        zont_id, row = zont_client.record("42", "Synthetic", "ZTC-500", zont_state(raw, True),
                                          {"AutolaunchOn"}, "42")
        zont_client.publish({zont_id: row})
        zont_mode = RakCarSensor(zont_co, zont_id, "Synthetic", "ZTC-500", phase_id,
                                 "Remote Start Phase", None, None, "mdi:engine", phase_id, None)
        zont_session = RakCarBinarySensor(zont_co, zont_id, "Synthetic", "ZTC-500", "remote_start",
                                         "Remote Start", None, "remote_start")
        assert zont_mode.native_value == "starting" and zont_session.available and zont_session.is_on is None
        assert zont_mode.extra_state_attributes["field_observed_at"] == zont_session.extra_state_attributes["field_observed_at"]
        assert not zont_client.command_available(zont_id, "AutolaunchOn")
        assert "remote_start_readiness" not in zont_co.devices[zont_id]
        zont_co.handle_disconnect()
        print("PASS: ZONT engine-target transition, synchronized observations and guarded Start")

        # Native entity boundary for the other three providers: actual HA button
        # and provider admission logic, synthetic state and mocked send only.
        for provider, client_type in (("starline", StarlineClient), ("pandora", PandoraClient),
                                      ("zont", ZontClient)):
            with patch("custom_components.rak_car.provider_clients.async_get_clientsession",
                       return_value=object()):
                external = client_type(hass, {"provider":provider, "_account":"synthetic"},
                                       lambda *_:None)
            co = RakCarDataUpdateCoordinator(hass, external)
            source = (SimpleNamespace(device_id=12, is_online=False, state=None)
                      if provider == "pandora" else "12")
            key, record = external.record("12", "Synthetic", "Test", {}, {"AutolaunchOn"}, source)
            external.publish({key:record})
            external.last_seen[key] = monotonic() - external.max_observation_age - 1
            start = RakCarButton(co, key, "Synthetic", "Test", "autolaunch_on",
                                 "Start", "AutolaunchOn", "mdi:engine")
            start.async_set_context(Context(user_id="synthetic"))
            external._send = AsyncMock(return_value=True)
            assert start.available, provider
            await start.async_press()
            external._send.assert_awaited_once_with(source, "AutolaunchOn")
            _, veto = external.record("12", "Synthetic", "Test", {"engine_running":True},
                                     {"AutolaunchOn"}, source)
            external.publish({key:veto})
            assert not start.available, provider
            try:
                await start.async_press()
            except HomeAssistantError:
                pass
            else:
                raise AssertionError("Running engine did not veto Start: " + provider)
            _, revoked = external.record("12", "Synthetic", "Test", {}, set(), source)
            external.publish({key:revoked})
            assert not start.available, provider
            external._send.assert_awaited_once()
        print("PASS: native HA button Start for StarLine, Pandora and ZONT, stale/missing telemetry, veto and authority")
        assert hasattr(connect, "process_redirect")
        print("PASS: real HA imports, coordinator transitions, units, unknown, tracker, disconnect, diagnostics")


asyncio.run(run())
