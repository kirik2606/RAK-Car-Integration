"""Constants for the RAK Car Integration integration."""
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

DOMAIN = "rak_car"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_TECEL_REMOTE_START_MINUTES_VERIFIED = "tecel_remote_start_minutes_vehicles"

PLATFORMS = ["sensor", "binary_sensor", "button", "device_tracker"]

# Sensor definitions: (name, unit, device_class, icon, state_key, state_class)
SENSOR_TYPES = {
    "serial_no": ("Serial Number", None, None, "mdi:identifier", "serial_no", None),
    "last_update": ("Last Update", None, SensorDeviceClass.TIMESTAMP, "mdi:clock-outline", "last_update", None),
    "last_device_exchange_time": ("Last Device Exchange", None, SensorDeviceClass.TIMESTAMP, "mdi:swap-horizontal", "last_device_exchange_time", None),

    # GPS
    "latitude": ("Latitude", "°", None, "mdi:map-marker", "geo.lat", SensorStateClass.MEASUREMENT),
    "longitude": ("Longitude", "°", None, "mdi:map-marker", "geo.lon", SensorStateClass.MEASUREMENT),
    "gnss_speed": ("GNSS Speed", "km/h", SensorDeviceClass.SPEED, "mdi:speedometer", "geo_ext.gnss_speed", SensorStateClass.MEASUREMENT),
    "altitude": ("Altitude", "m", SensorDeviceClass.DISTANCE, "mdi:altimeter", "geo_ext.gnss_height", SensorStateClass.MEASUREMENT),
    "satellites": ("Satellites", None, None, "mdi:satellite-variant", "geo_ext.gnss_sat_used", SensorStateClass.MEASUREMENT),
    "azimuth": ("Azimuth", "°", None, "mdi:compass", "geo_ext.gnss_azimuth", SensorStateClass.MEASUREMENT),

    # Telemetry
    "battery_voltage": ("Battery Voltage", "V", SensorDeviceClass.VOLTAGE, "mdi:car-battery", "accum_voltage", SensorStateClass.MEASUREMENT),
    "fuel_level": ("Fuel Level", "L", None, "mdi:gas-station", "fuel_level", SensorStateClass.MEASUREMENT),
    "fuel_percent": ("Fuel Level Percent", "%", None, "mdi:gas-station", "fuel_percent", SensorStateClass.MEASUREMENT),
    "temperature": ("Inside Temperature", "°C", SensorDeviceClass.TEMPERATURE, "mdi:thermometer", "inside_temp", SensorStateClass.MEASUREMENT),
    "outside_temperature": ("Outside Temperature", "°C", SensorDeviceClass.TEMPERATURE, "mdi:thermometer", "outside_temp", SensorStateClass.MEASUREMENT),
    "engine_temperature": ("Engine Temperature", "°C", SensorDeviceClass.TEMPERATURE, "mdi:engine", "engine_temp", SensorStateClass.MEASUREMENT),
    "speed": ("Speed", "km/h", SensorDeviceClass.SPEED, "mdi:speedometer", "speed", SensorStateClass.MEASUREMENT),
    "rpm": ("Engine RPM", "RPM", None, "mdi:engine", "rpm", SensorStateClass.MEASUREMENT),
    "odometer": ("Odometer", "km", SensorDeviceClass.DISTANCE, "mdi:counter", "route", SensorStateClass.TOTAL_INCREASING),

    # Optional remote-start telemetry, not a command-permission signal.
    "remote_start_remaining_seconds": ("Remote Start Remaining (Seconds)", "s", None, "mdi:timer-outline", "remote_start_remaining_seconds", None),
    "remote_start_remaining_minutes": ("Remote Start Remaining (Minutes, Approx.)", "min", None, "mdi:timer-outline", "remote_start_remaining_minutes", None),
    "remote_start_until": ("Remote Start Scheduled End", None, SensorDeviceClass.TIMESTAMP, "mdi:timer-outline", "remote_start_until", None),
    "remote_start_phase": ("Remote Start Phase", None, None, "mdi:engine", "remote_start_phase", None),
    "remote_start_readiness": ("Remote Start Readiness", None, None, "mdi:engine", "remote_start_readiness", None),
    "remote_start_reason": ("Remote Start Readiness Reason", None, None, "mdi:engine", "remote_start_reason", None),


    # GSM
    "gsm_level": ("GSM Signal", "%", None, "mdi:signal", "gsm_level", SensorStateClass.MEASUREMENT),
    "sim_vendor": ("SIM Operator", None, None, "mdi:sim", "sim_1_vendor", None),
    "sim_balance": ("SIM Balance", None, None, "mdi:cash", "balance.value", None),

    # Heating
    "driver_seat_heating": ("Driver Seat Heating", None, None, "mdi:car-seat-heater", "driver_seat_heating_state", None),
    "front_pass_seat_heating": ("Passenger Seat Heating", None, None, "mdi:car-seat-heater", "front_pass_seat_heating_state", None),
    "rear_left_seat_heating": ("Rear Left Seat Heating", None, None, "mdi:car-seat-heater", "rear_left_seat_heating_state", None),
    "rear_right_seat_heating": ("Rear Right Seat Heating", None, None, "mdi:car-seat-heater", "rear_right_seat_heating_state", None),
    "front_window_heating": ("Front Window Heating", None, None, "mdi:car-defrost-front", "front_window_heating_state", None),
    "rear_window_heating": ("Rear Window Heating", None, None, "mdi:car-defrost-rear", "rear_window_heating_state", None),
    "mirror_heating": ("Mirror Heating", None, None, "mdi:mirror", "mirror_heating_state", None),
    "wheel_heating": ("Wheel Heating", None, None, "mdi:steering", "wheel_heating_state", None),
}

# Binary sensor definitions: (name, device_class, state_key)
BINARY_SENSOR_TYPES = {
    # Doors & Locks
    "doors": ("Doors", BinarySensorDeviceClass.DOOR, "doors"),
    "driver_door": ("Driver Door", BinarySensorDeviceClass.DOOR, "driver_door"),
    "front_pass_door": ("Passenger Door", BinarySensorDeviceClass.DOOR, "front_pass_door"),
    "rear_left_door": ("Rear Left Door", BinarySensorDeviceClass.DOOR, "rear_left_door"),
    "rear_right_door": ("Rear Right Door", BinarySensorDeviceClass.DOOR, "rear_right_door"),
    "trunk": ("Trunk", BinarySensorDeviceClass.DOOR, "trunk"),
    "hood": ("Hood", BinarySensorDeviceClass.DOOR, "hood"),
    "central_lock": ("Central Lock", BinarySensorDeviceClass.LOCK, "central_lock"),

    # Security & Safety
    "connection": ("Connection", BinarySensorDeviceClass.CONNECTIVITY, "connection_state"),
    "guard": ("Guard", None, "guard"),
    "alarm": ("Alarm", BinarySensorDeviceClass.SAFETY, "alarm"),

    # Engine & Systems
    "engine_running": ("Engine Running", BinarySensorDeviceClass.RUNNING, "engine_running"),
    "remote_start": ("Remote Start", None, "remote_start"),
    "program_neutral": ("Program Neutral", None, "program_neutral"),
    "siren": ("Siren", None, "siren"),
    "ignition": ("Ignition", BinarySensorDeviceClass.RUNNING, "ignition_switch"),
    "parking_brake": ("Parking Brake", BinarySensorDeviceClass.PROBLEM, "parking_brake"),

    # GPS
    "gps": ("GPS", None, "geo.gps_state"),
}

# Button definitions: (name, command, icon)
BUTTON_TYPES = {
    "guard_on": ("Guard On", "GuardOn", "mdi:shield-check"),
    "guard_off": ("Guard Off", "GuardOff", "mdi:shield-off"),
    "autolaunch_on": ("Autolaunch On", "AutolaunchOn", "mdi:engine"),
    "autolaunch_off": ("Autolaunch Off", "AutolaunchOff", "mdi:engine-off"),
    "autolaunch_extend": ("Extend Autolaunch", "AutolaunchExtend", "mdi:timer-plus-outline"),
    "trunk_open": ("Open Trunk", "TrunkOpen", "mdi:car-back"),
    "search_on": ("Find Vehicle", "SearchOn", "mdi:car-search"),
    "search_off": ("Stop Vehicle Search", "SearchOff", "mdi:car-off"),
    "heater_on": ("Preheater On", "HeaterOn", "mdi:radiator"),
    "heater_off": ("Preheater Off", "HeaterOff", "mdi:radiator-off"),
    "siren_on": ("Siren On", "SirenOn", "mdi:alarm-light"),
    "siren_off": ("Siren Off", "SirenOff", "mdi:alarm-light-off"),
    "autolaunch_combined": ("Combined Remote Start", "AutolaunchCombined", "mdi:engine"),
    "trunk_close": ("Close Trunk", "TrunkClose", "mdi:car-back"),
    "heater_extend": ("Extend Heater", "HeaterProlongate", "mdi:timer-plus-outline"),
    "preheat_on": ("Preheat On", "PreHeatOn", "mdi:radiator"),
    "preheat_off": ("Preheat Off", "PreHeatOff", "mdi:radiator-off"),
    "fan_on": ("Fan On", "FanOn", "mdi:fan"),
    "fan_off": ("Fan Off", "FanOff", "mdi:fan-off"),
    "video_on": ("Video Recorder On", "VideoRecorderOn", "mdi:video"),
    "video_off": ("Video Recorder Off", "VideoRecorderOff", "mdi:video-off"),
    "comfort_on": ("Seasonal Comfort On", "SeasonalComfortOn", "mdi:thermometer"),
    "comfort_off": ("Seasonal Comfort Off", "SeasonalComfortOff", "mdi:thermometer-off"),
    "alarm_on": ("Alarm On", "AlarmOn", "mdi:alarm-light"),
    "alarm_off": ("Alarm Off", "AlarmOff", "mdi:alarm-light-off"),
}

# Optional read-only SIM2 fields observed in owner diagnostics, not guessed.
# Per-SIM level is kept in provider units pending scale verification.
SIM2_SENSOR_TYPES = {
    "sim2_vendor": ("SIM 2 Operator", None, None, "mdi:sim", "sim_2_vendor", None),
    "sim2_balance": ("SIM 2 Balance", None, None, "mdi:cash", "balance_sim2.value", None),
    "sim2_signal_level": ("SIM 2 Signal Level", None, None, "mdi:signal", "gsm_level_sim2", None),
}
