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
from custom_components.rak_car.const import CONF_TECEL_REMOTE_START_MINUTES_VERIFIED
from custom_components.rak_car.coordinator import RakCarDataUpdateCoordinator
from custom_components.rak_car.sensor import RakCarSensor
from custom_components.rak_car.binary_sensor import RakCarBinarySensor
from custom_components.rak_car.device_tracker import RakCarDeviceTracker
from custom_components.rak_car.button import RakCarButton, RakCarRefreshButton
from homeassistant.exceptions import HomeAssistantError
from unittest.mock import AsyncMock
from custom_components.rak_car.config_flow import ConfigFlow
from custom_components.rak_car.client import RakCarClient
from custom_components.rak_car.provider_clients import ZontClient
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
        assert transport["target"] == "WatchDevice" and transport["arguments"] == [{"device_ids": [1], "keep_offline": True}]
        assert sensor.extra_state_attributes["field_observed_at"] == old_receipt
        await client._handle_record({"type": 3, "invocationId": transport["invocationId"], "result": True})
        try:
            await refresh_button.async_press()
        except HomeAssistantError as error:
            assert error.translation_key == "vehicle_refresh_deferred"
        else:
            raise AssertionError("Native button did not report deferred")
        client._manual_watch_replay_until = 0  # Below: independent fixture events.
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
        older_measurement = now - timedelta(seconds=115)
        client.field_measured_at[1]["accum_voltage"] = older_measurement
        coordinator.handle_device_update(1, voltage_state)
        coordinator._flush(1)
        assert voltage.extra_state_attributes["quality"] == "unverified"
        before_age_event = len(seen)
        with patch("custom_components.rak_car.coordinator.dt_util.utcnow",
                   return_value=now + timedelta(seconds=6)):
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
        # No field shape/size or unit is guessed for unconfirmed cars.
        opt_entry = ConfigEntry(
            data={}, options={CONF_TECEL_REMOTE_START_MINUTES_VERIFIED: ["1"]},
            discovery_keys=MappingProxyType({}), domain="rak_car", minor_version=1,
            source="user", subentries_data=None, title="Synthetic calibration",
            unique_id=None, version=1,
        )
        calibrated = RakCarDataUpdateCoordinator(hass, client, opt_entry)
        src = "autolaunch_remaining_time"
        dst = "remote_start_remaining_minutes"
        for car in (1, 2):
            client.field_observed_at[car] = {src: now}
            client.field_observed_monotonic[car] = {src: monotonic()}
            calibrated.handle_device_update(car, {"connection_state": "Connected", src: 20})
        assert calibrated.devices[1][dst] == 20
        assert dst not in calibrated.devices[2]
        timer = RakCarSensor(calibrated, 1, "Synthetic", "Test", dst, "Timer", "min",
                             None, None, dst, None)
        assert timer.native_value == 20 and timer.native_unit_of_measurement == "min"
        assert timer.extra_state_attributes["field_observed_at"] == now.isoformat()
        assert timer.extra_state_attributes["vehicle_measured_at"] is None
        client.field_observed_at[1][src] = now + timedelta(seconds=1)
        client.field_observed_monotonic[1][src] += 1
        calibrated.handle_device_update(1, {"connection_state": "Connected", src: 20})
        calibrated._flush(1)
        assert timer.extra_state_attributes["field_observed_at"] == now.isoformat()
        calibrated.handle_device_update(1, {"connection_state": "Connected", src: 19})
        assert timer.native_value == 19
        assert timer.extra_state_attributes["field_observed_at"] == (now + timedelta(seconds=1)).isoformat()
        calibrated.handle_device_update(1, {"connection_state": "Connected", src: None})
        assert timer.native_value is None and not timer.available
        client.field_observed_at[1]["remote_start"] = now
        client.field_observed_monotonic[1]["remote_start"] = monotonic()
        calibrated.handle_device_update(1, {"connection_state": "Connected", "remote_start": False})
        launch = RakCarBinarySensor(calibrated, 1, "Synthetic", "Test", "remote_start",
                                    "Remote Start", None, "remote_start")
        assert launch.available and launch.is_on is False
        calibrated.handle_device_update(1, {"connection_state": "Connected", "remote_start": True})
        assert launch.is_on is True
        calibrated.handle_disconnect()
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
        phase_co.handle_disconnect()
        assert not mode.available and not session.available
        print("PASS: verified Tecel timer display only, field clocks and all three remote start phases")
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
        assert hasattr(connect, "process_redirect")
        print("PASS: real HA imports, coordinator transitions, units, unknown, tracker, disconnect, diagnostics")


asyncio.run(run())
