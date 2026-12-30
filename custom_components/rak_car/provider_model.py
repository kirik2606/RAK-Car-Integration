"""Shared vehicle projection for independent cloud providers.

Only explicit, documented values are projected. A missing value is not false.
RAK sensor keys are retained; provider-specific IDs cannot collide.
"""
from datetime import datetime, timezone
from math import isfinite

PROVIDERS = {"prizrak": "Призрак (TEC)", "pandora": "Pandora / PanDECT",
             "starline": "StarLine", "zont": "ZONT"}
COMMANDS = frozenset({"GuardOn", "GuardOff", "AutolaunchOn", "AutolaunchOff",
                      "AutolaunchExtend", "TrunkOpen", "SearchOn", "SearchOff",
                      "HeaterOn", "HeaterOff", "SirenOn", "SirenOff", "AutolaunchCombined", "VideoRecorderOn", "VideoRecorderOff"})


def num(value):
    if type(value) not in (int, float):
        return None
    try:
        return value if isfinite(value) else None
    except OverflowError:
        return None


def put(out, key, value):
    if value is not None:
        out[key] = value


def boolean(value, on, off):
    return on if value is True else off if value is False else None


def provider_presence(provider, state, observed, *, measured=None, activity=None):
    """Explicit vehicle status, never transport or a synthesized heartbeat.

    Pandora's status clock is source-provided. StarLine activity is only an
    ordering proxy; ZONT has only the receipt of a typed catalog status.
    """
    def valid(value):
        return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None
    if provider not in {"pandora", "starline", "zont"} or state not in {"Connected", "Disconnected"} or not valid(observed):
        return None
    if provider == "pandora":
        if not valid(measured) or measured > observed:
            return None
        stamp = measured
    elif provider == "starline":
        if not valid(activity) or activity > observed:
            return None
        stamp = observed
    else:
        stamp = observed
    result = {"online": state == "Connected", "observed_at": stamp.astimezone(timezone.utc).isoformat(),
              "basis": f"{provider}_status"}
    if provider == "starline":
        result["activity_at"] = activity.astimezone(timezone.utc).isoformat()
    return result


def coordinates(out, lat, lon):
    lat, lon = num(lat), num(lon)
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        out["geo"] = {"lat": lat, "lon": lon}


def with_lock_fallback(snapshot, native_lock=False):
    """Expose an explicitly derived display state, never a physical lock reading."""
    out = dict(snapshot)
    if out.get("central_lock_source") == "derived_from_guard":
        # Re-project the current guard on a repeated or unrelated partial
        # update. A previous display fallback is never native lock telemetry.
        out.pop("central_lock", None)
        out.pop("central_lock_source", None)
    if "central_lock" in out:
        if out["central_lock"] in ("Open", "Close"):
            out["central_lock_source"] = "provider"
        return out
    if native_lock:
        return out
    guard = out.get("guard")
    if guard in ("SafeGuardOn", "SafeGuardOff"):
        out["central_lock"] = "Close" if guard == "SafeGuardOn" else "Open"
        out["central_lock_source"] = "derived_from_guard"
    return out


def starline_boolean(value):
    """Accept the documented boolean and legacy 0/1 strings, not int enums."""
    if type(value) is bool:
        return value
    if isinstance(value, str) and value in ("0", "1"):
        return value == "1"
    return None


def starline_status(car):
    """Do not substitute physical ignition, engine or session evidence."""
    if not isinstance(car, dict):
        return {}
    out = {}
    put(out, "ignition_switch", boolean(starline_boolean(car.get("run")), "EngineOn", "EngineOff"))
    for wire, field in (("ign", "engine_running"), ("r_start", "remote_start"), ("neutral", "program_neutral")):
        put(out, field, starline_boolean(car.get(wire)))
    return out


def starline_timer_sample(response, device_id, now, max_age=660, *, previous=None):
    """Recognize the tested integer-seconds countdown in a same-vehicle v3 reply.

    state.ts is only a packet/session ordering aid, not the timer's sample
    time: a valid countdown can advance without that clock advancing.
    """
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or str(data.get("device_id")) != str(device_id):
        return None
    state = data.get("state")
    if not isinstance(state, dict) or state.get("r_start") is not True:
        return None
    counter, stamp = state.get("r_start_timer"), num(state.get("ts"))
    if (type(counter) is not int or not 0 <= counter <= 86400 or stamp is None
            or not 0 < stamp < 4102444800 or stamp > now + 30):
        return None
    if now - stamp > max_age and not (previous is not None and stamp == previous[0] and counter < previous[1]):
        return None
    return stamp, counter


def starline_new_timer_sample(previous, candidate):
    """Cache repeats never renew the timer; an older packet cannot regress it."""
    if candidate is None:
        return False
    if previous is None:
        return True
    stamp, left = candidate
    old_stamp, old_left = previous
    return left != old_left and (stamp > old_stamp or (stamp == old_stamp and left < old_left))


def starline_command_payloads(raw, owned):
    """Only controls advertised by the selected device; never infer from car_state alone."""
    if not owned or not isinstance(raw, dict):
        return {}
    functions, controls, car = raw.get("functions"), raw.get("controls"), raw.get("car_state")
    if not isinstance(functions, list) or "state" not in functions:
        return {}
    if isinstance(controls, list):
        types = {c if isinstance(c, str) else c["type"] for c in controls if isinstance(c, str) or isinstance(c, dict) and isinstance(c.get("type"), str)}
    elif isinstance(controls, dict):
        types = {key for key, value in controls.items() if isinstance(value, dict)}
    else:
        return {}
    result = {}
    # Start has an explicitly advertised directional or toggle control;
    # neither its presence nor its wire body depends on car_state telemetry.
    if "ign" in types:
        result["AutolaunchOn"] = {"type": "ign", "ign": 1}
    elif "ign_start" in types:
        result["AutolaunchOn"] = {"type": "ign_start", "ign_start": 1}
    if not isinstance(car, dict):
        return result
    for action, toggle, directional, field, on in (
        ("GuardOn", "arm", "arm_start", "arm", True),
        ("GuardOff", "arm", "arm_stop", "arm", False),
        ("AutolaunchOff", "ign", "ign_stop", "r_start", False),
    ):
        # Advertised directional capabilities remain available for older
        # devices. The shape of ign may identify a legacy control, but its
        # value is never substituted for r_start in telemetry or decisions.
        observed = starline_boolean(car.get(field))
        if observed is None and not (field == "r_start" and starline_boolean(car.get("ign")) is not None):
            continue
        if toggle in types:
            result[action] = {"type": toggle, toggle: int(on)}
        elif directional in types:
            result[action] = {"type": directional, directional: 1}
    if "ign_start" in types and starline_boolean(car.get("r_start")) is not None:
        result["AutolaunchExtend"] = {"type": "ign_start", "ign_start": 1}
    for action, field in (("TrunkOpen", "disarm_trunk"), ("SearchOn", "poke")):
        if field in types:
            result[action] = {"type": field, field: 1}
    for action, field, on in (("HeaterOn", "webasto_on", True), ("HeaterOff", "webasto_off", False)):
        if "webasto" in types:
            result[action] = {"type": "webasto", "webasto": int(on)}
        elif field in types:
            result[action] = {"type": field, field: 1}
    if "dvr" in types:
        result["VideoRecorderOn"] = {"type": "dvr", "dvr": 1}
        result["VideoRecorderOff"] = {"type": "dvr", "dvr": 0}
    return result


def starline_obd_v3(response, device_id, now):
    """Project only documented CAN fields with a real source timestamp."""
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or str(data.get("device_id")) != str(device_id):
        return None
    obd = data.get("obd")
    if not isinstance(obd, dict):
        return None
    stamp = num(obd.get("ts"))
    if stamp is None or not 0 < stamp < 4102444800 or stamp > now + 30:
        return None
    result = {}
    for raw, field, maximum in (("fuel_litres", "fuel_level", None),
                                 ("fuel_percent", "fuel_percent", 100),
                                 ("mileage", "route", None)):
        value = num(obd.get(raw))
        if value is not None and value >= 0 and (maximum is None or value <= maximum):
            result[field] = value
    return result, stamp


def starline_activity(raw):
    """Provider activity time is not a per-sensor measurement timestamp."""
    value = raw.get("ts_activity")
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 16:
        value = int(value)
    value = num(value)
    return value if value is not None and 0 < value < 4102444800 else None


def starline_activity_fresh(raw, now, max_age=660):
    value = starline_activity(raw)
    return value is not None and -30 <= now - value <= max_age


def starline_state(device):
    out = {}
    car = device.car_state if isinstance(device.car_state, dict) else {}
    for key, attr in {"accum_voltage": "battery_level", "inside_temp": "temp_inner",
                      "engine_temp": "temp_engine"}.items():
        value = num(getattr(device, attr, None))
        if value is not None and (key != "accum_voltage" or value >= 0):
            out[key] = value
    put(out, "connection_state", boolean(device.online, "Connected", "Disconnected"))
    put(out, "guard", boolean(starline_boolean(car.get("arm")), "SafeGuardOn", "SafeGuardOff"))
    out.update(starline_status(car))
    for key in ("hood", "trunk"):
        put(out, key, boolean(car.get(key), "Open", "Close"))
    put(out, "doors", car.get("door") if type(car.get("door")) is bool else None)
    put(out, "alarm", boolean(car.get("alarm"), "On", "Off"))
    put(out, "parking_brake", boolean(car.get("hbrake"), "On", "Off"))
    if device.position:
        coordinates(out, device.position.get("x"), device.position.get("y"))
        if "sat_qty" in device.position:
            sat = num(device.position.get("sat_qty"))
            if sat is not None and sat >= 0:
                out["geo_ext"] = {"gnss_sat_used": sat}
    if isinstance(device.mileage, dict):
        mileage = num(device.mileage.get("val"))
        if mileage is not None and mileage >= 0:
            out["route"] = mileage
    if device.balance:
        put(out, "balance", {key: device.balance[key] for key in ("value", "currency")
                             if key in device.balance})
    gsm = num(device.gsm_level_percent) if device.online else None
    if gsm is not None and 0 <= gsm <= 100:
        out["gsm_level"] = gsm / 10
    # Fuel units vary. Do not treat percent as liters.
    if device.fuel:
        fuel = num(device.fuel.get("val"))
        if device.fuel.get("type") == "percents" and fuel is not None and 0 <= fuel <= 100:
            out["fuel_percent"] = fuel
        elif device.fuel.get("type") in ("litres", "liters") and fuel is not None and fuel >= 0:
            out["fuel_level"] = fuel
    return out


def pandora_state(device, flags):
    out = {}
    state = device.state
    if state is None:
        return out
    for key, attr in {"accum_voltage": "voltage", "inside_temp": "interior_temperature",
                      "outside_temp": "exterior_temperature", "engine_temp": "engine_temperature",
                      "rpm": "engine_rpm", "speed": "speed", "route": "mileage"}.items():
        put(out, key, num(getattr(state, attr, None)))
    # Latitude and longitude are separate measured SDK attributes.
    # Presentation of a coherent map fix is a downstream concern.
    axes = {}
    for key, raw, bound in (("lat", state.latitude, 90), ("lon", state.longitude, 180)):
        value = num(raw)
        if value is not None and -bound <= value <= bound:
            axes[key] = value
    if axes:
        out["geo"] = axes
    fuel = num(state.fuel)
    if fuel is not None and 0 <= fuel <= 100:
        out["fuel_percent"] = fuel
    put(out, "connection_state", boolean(state.is_online, "Connected", "Disconnected"))
    bits = state.bit_state
    if bits is not None:
        for key, flag in {"driver_door": "DOOR_DRIVER_OPEN", "front_pass_door": "DOOR_PASSENGER_OPEN",
                          "rear_left_door": "DOOR_BACK_LEFT_OPEN", "rear_right_door": "DOOR_BACK_RIGHT_OPEN",
                          "hood": "HOOD_OPEN", "trunk": "TRUNK_OPEN"}.items():
            out[key] = boolean(bool(bits & getattr(flags, flag)), "Open", "Close")
        out["guard"] = boolean(bool(bits & flags.LOCKED), "SafeGuardOn", "SafeGuardOff")
        out["alarm"] = boolean(bool(bits & flags.ALARM), "On", "Off")
        out["ignition_switch"] = boolean(bool(bits & flags.IGNITION), "EngineOn", "EngineOff")
        out["engine_running"] = bool(bits & flags.ENGINE_RUNNING)
        remote_flag = getattr(flags, "AUTOSTART_ACTIVE", None)
        if remote_flag is not None:
            out["remote_start"] = bool(bits & remote_flag)
    remaining = getattr(state, "engine_remains", None)
    updated = (getattr(state, "last_updated", {}) or {}).get("engine_remains")
    if (out.get("remote_start") is True and type(remaining) is int and 0 <= remaining <= 1440
            and type(updated) in (int, float) and 0 < updated < 4102444800):
        out["remote_start_remaining_minutes"] = remaining
    return out


def zont_firmware(device):
    version = device.get("firmware_version")
    return version[1] if isinstance(version, list) and len(version) >= 2 and type(version[1]) is int and version[1] >= 0 else None


ZONT_TEMPERATURES = {"cabin":"inside_temp", "engine":"engine_temp", "outside":"outside_temp"}


def zont_temperature_assignments(device):
    """None means no usable declaration, () an explicit empty mapping."""
    if "temperature_conf" not in device:
        return None
    conf = device["temperature_conf"]
    if conf is None:
        return ()
    if not isinstance(conf, dict) or "assignments" not in conf:
        return None
    slots = conf["assignments"]
    if slots is None:
        return ()
    if isinstance(slots, list) and all(x is None or isinstance(x, str) for x in slots):
        return tuple(slots)
    return None


def zont_temperature_readings(slots, io):
    out = {}
    samples = io.get("temperature")
    if not slots or not isinstance(samples, list):
        return out
    for slot, sample in zip(slots, samples):
        path = ZONT_TEMPERATURES.get(slot)
        if path is None:
            continue
        if sample is None or (isinstance(sample, dict) and
                (sample.get("state") == "disconnected" or "value" in sample and sample["value"] is None)):
            out[path] = None
        elif isinstance(sample, dict) and sample.get("state") == "ok":
            put(out, path, num(sample.get("value")))
    return out


def zont_state(device, online):
    out = {}
    io = device.get("io") or {}
    put(out, "connection_state", boolean(online, "Connected", "Disconnected"))
    guard = io.get("guard-state")
    if guard in ("enabled", "disabled"):
        out["guard"] = "SafeGuardOn" if guard == "enabled" else "SafeGuardOff"
    for key in ("hood", "trunk"):
        put(out, key, boolean(io.get(key), "Open", "Close"))
    for key, source in {"engine_running": "engine-state", "doors": "doors"}.items():
        if type(io.get(source)) is bool:
            out[key] = io[source]
    put(out, "ignition_switch", boolean(io.get("ignition-state"), "EngineOn", "EngineOff"))
    auto = io.get("auto-ignition")
    firmware = zont_firmware(device)
    if firmware is not None:
        out["zont_firmware_build"] = firmware
    if isinstance(auto, dict):
        config = auto.get("configuration")
        if auto.get("available") is False:
            out.update(remote_start_readiness="blocked", remote_start_reason="provider_disabled")
        elif isinstance(config, dict) and config.get("engine") is False:
            out.update(remote_start_readiness="blocked", remote_start_reason="engine_start_not_configured")
    if isinstance(auto, dict) and auto.get("available") is True:
        if isinstance(config, dict) and config.get("engine") is True and config.get("webasto") is True and firmware is not None and firmware >= 241:
            out["zont_combined_supported"] = True
        if isinstance(auto.get("state"), str) and type(out.get("engine_running")) is bool:
            out["zont_autostart_idle"] = auto["state"] == "disabled" and out["engine_running"] is False
        mode = auto.get("current_mode")
        phase = auto.get("state")
        if phase == "disabled":
            out["remote_start"] = False
        elif phase == "enabled" and isinstance(mode, dict) and type(mode.get("engine")) is bool:
            out["remote_start"] = mode["engine"]
        elif phase in ("webasto", "webasto-confirmed") and isinstance(mode, dict) and mode.get("engine") is False:
            out["remote_start"] = False
        if type(out.get("remote_start")) is bool:
            out["remote_start_phase"] = "on" if out["remote_start"] else "off"
        elif (phase in ("enabling", "webasto", "webasto-confirmed")
              and isinstance(mode, dict) and mode.get("engine") is True):
            out["remote_start_phase"] = "starting"
            out["remote_start"] = None  # The canonical boolean is not off.
        until = auto.get("until")
        if out.get("remote_start") is True and type(until) is int and 0 < until < 4102444800:
            out["remote_until"] = until  # existing ZONT delay command representation
            out["remote_start_until"] = datetime.fromtimestamp(until, tz=timezone.utc)
    # ZTC-5xx/7xx use the auto-ignition session; never stop a mixed
    # engine/heater session through the heater-only control.
    if isinstance(auto, dict) and auto.get("available") is True:
        config, mode = auto.get("configuration"), auto.get("current_mode")
        if isinstance(config, dict) and config.get("webasto") is True:
            out["zont_heater_port"] = "auto-ignition"
            if auto.get("state") == "disabled" and out.get("engine_running") is False:
                out["zont_heater_session"] = "idle"
            elif (auto.get("state") in ("webasto", "webasto-confirmed")
                  and isinstance(mode, dict) and mode.get("engine") is False
                  and mode.get("webasto") is True and out.get("engine_running") is False):
                out["zont_heater_session"] = "heater_only"
    elif type(io.get("webasto")) is bool:
        out["zont_heater_port"] = "webasto"
    # Siren is not necessarily a vehicle alarm; retain a distinct state.
    if type(io.get("siren")) is bool:
        out["siren"] = io["siren"]
    assignments = zont_temperature_assignments(device)
    out.update({k:v for k,v in zont_temperature_readings(assignments, io).items() if v is not None})
    gsm = io.get("gsm-state") or {}
    level = num(gsm.get("level"))
    if level is not None and 0 <= level <= 31:
        out["gsm_level"] = level * 10 / 31
    put(out, "sim_1_vendor", gsm.get("operator"))
    if io.get("balance-value") is not None:
        out["balance"] = {"value": io["balance-value"]}
    return out


def latest_zont_gps(response, now, max_age):
    """Last recent GNSS fix only, not a cell, stationary setting, event, or route."""
    if not isinstance(response, dict) or response.get("ok") is not True:
        return None
    rows = response.get("gps")
    if not isinstance(rows, list) or not 0 < len(rows) <= 4096:
        return None
    stamp = latest = None
    for row in rows:
        if not isinstance(row, list) or len(row) < 5 or type(row[0]) is not int:
            return None
        clock, lon, lat, _, source = row[:5]
        if clock > 0:
            at = clock
        elif clock < 0 and stamp is not None:
            at = stamp - clock
        else:
            return None
        if at > now or (stamp is not None and at <= stamp):
            return None
        stamp = at
        lat, lon = num(lat), num(lon)
        latest = ((stamp, lat, lon) if type(source) is int and source == 0
                  and lat is not None and -90 <= lat <= 90
                  and lon is not None and -180 <= lon <= 180 else None)
    return latest if latest and now - latest[0] < max_age else None


def latest_zont_voltage_sample(response, now, max_age=660):
    """Decode the documented ztc_state.voltage Delta-time Array.

    Reject malformed or out-of-window observations instead of inventing a
    reading or labeling an older cached sample as a current measurement.
    """
    if not isinstance(response, dict) or response.get("ok") is not True:
        return None
    status = response.get("ztc_state")
    if not isinstance(status, dict):
        return None
    values = status.get("voltage")
    if not isinstance(values, list):
        return None
    stamp = None
    latest = None
    for sample in values:
        if not isinstance(sample, list) or len(sample) != 2 or type(sample[0]) is not int:
            return None
        delta, raw = sample
        if delta > 0:
            current = delta
        elif delta < 0 and stamp is not None:
            current = stamp - delta
        else:
            return None
        if stamp is not None and current < stamp:
            return None
        stamp = current
        voltage = num(raw)
        # A dated explicit null is an unavailable sample, not absent history.
        # Delta decoding still uses every valid clock. An invalid measurement
        # has no evidentiary value and cannot replace the last valid/null row.
        if (raw is None or voltage is not None and voltage >= 0) and 0 <= now - stamp <= max_age:
            latest = (stamp, voltage)
    if latest is None or not 0 <= now - latest[0] <= max_age:
        return None
    return latest


def latest_zont_voltage(response, now, max_age=660):
    """Compatibility projection: unknown voltage is not a numeric reading."""
    sample = latest_zont_voltage_sample(response, now, max_age)
    return sample if sample is not None and sample[1] is not None else None


def extension_allowed(state, provider, now):
    """For reused START and ZONT delay, refuse an inactive or unknown run."""
    if state.get("remote_start") is not True:
        return False
    if provider in ("pandora", "zont") and state.get("engine_running") is not True:
        return False
    if provider == "zont":
        until = num(state.get("remote_until"))
        return state.get("zont_firmware_build", -1) >= 236 and until is not None and 0 < until - int(now) < 300
    return True


def zont_start_blocked(state, command):
    # Narrow the prior command policy only for explicit provider evidence.
    return command in ("AutolaunchOn", "AutolaunchCombined") and (
        state.get("remote_start_readiness") == "blocked"
        or state.get("remote_start_phase") in ("starting", "on"))


def zont_heater_allowed(state, command):
    port = state.get("zont_heater_port")
    if port == "webasto":
        return True
    if port != "auto-ignition" or state.get("engine_running") is not False:
        return False
    return state.get("zont_heater_session") == ("idle" if command == "HeaterOn" else "heater_only")


def zont_command(device_id, command, *, state=None, now=None):
    if command not in COMMANDS:
        raise ValueError("Unsupported command")
    if command in ("GuardOn", "GuardOff"):
        return {"device_id": int(device_id), "portname": "guard-state",
                "type": "string", "value": "enabled" if command == "GuardOn" else "disabled"}
    if command in ("SirenOn", "SirenOff"):
        if state is None or type(state.get("siren")) is not bool:
            raise ValueError("Siren capability unavailable")
        return {"device_id": int(device_id), "portname": "siren", "type": "bool", "value": command == "SirenOn"}
    if command == "AutolaunchCombined":
        if state is None or state.get("zont_combined_supported") is not True or state.get("zont_autostart_idle") is not True:
            raise ValueError("Combined start unavailable")
        return {"device_id": int(device_id), "portname": "auto-ignition", "type": "auto-ignition", "value": {"state": "enabled"}}
    if command in ("HeaterOn", "HeaterOff"):
        if state is None or not zont_heater_allowed(state, command):
            raise ValueError("Heater-only action unavailable")
        if state["zont_heater_port"] == "auto-ignition":
            return {"device_id": int(device_id), "portname": "auto-ignition", "type": "auto-ignition",
                    "value": {"state": "webasto" if command == "HeaterOn" else "disabled"}}
        return {"device_id": int(device_id), "portname": "webasto", "type": "bool",
                "value": command == "HeaterOn"}
    if command == "AutolaunchExtend":
        if state is None or now is None or not extension_allowed(state, "zont", now):
            raise ValueError("No active remote start timer")
        return {"device_id": int(device_id), "portname": "auto-ignition", "type": "auto-ignition",
                "value": {"state": "delay", "time": 300}}
    if command not in ("AutolaunchOn", "AutolaunchOff"):
        raise ValueError("Unsupported ZONT command")
    return {"device_id": int(device_id), "portname": "auto-ignition",
            "type": "auto-ignition", "value": {"state": "engine" if command == "AutolaunchOn" else "disabled"}}
