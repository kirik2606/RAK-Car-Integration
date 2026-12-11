# Наблюдённые пути API — rc.4

Архив структурной диагностики от 10 декабря 2026 г. (один автомобиль, одна сессия, 34 EventObject, один discovery и один watch, без команд). 482 уникальных пути, в том числе 415 путей с префиксом event.device_state. Инвентарь не был усечён по счётчику, но чувствительные разделы намеренно свёрнуты; это не полный контракт. Значений, идентификаторов, координат, токенов, исходного JSON здесь нет. Имена путей — схема, не содержимое полей. Частота — число наблюдений пути, включая родительские объекты и элементы массивов; не частота измерений. Типы не подтверждают семантику и наличие оборудования.

Сопоставление с rc.6: «датчик» означает точное совпадение исходного пути с определениями sensor/binary_sensor, включая опциональные кандидаты, а не наличие созданной сущности у владельца. Остальное — пока исследуемые поля, метаданные или служебные структуры; не обязательно новые датчики. Не выводить методы управления из имён полей. Подробнее: [исследование](PROTOCOL_RESEARCH.md), [справочник](SENSORS.md).

| Путь | Типы JSON | Наблюдений | Примечание |
|---|---|---:|---|
| `discovery_result` | object | 1 | — |
| `discovery_result.data` | object | 1 | — |
| `discovery_result.data.custom_fields` | array | 1 | Скрытая структура |
| `discovery_result.data.devices` | array | 1 | — |
| `discovery_result.data.devices[]` | object | 1 | — |
| `discovery_result.data.devices[].access_time_limit` | null | 1 | — |
| `discovery_result.data.devices[].color` | string | 1 | — |
| `discovery_result.data.devices[].custom_fields` | object | 1 | Скрытая структура |
| `discovery_result.data.devices[].device_id` | integer | 1 | — |
| `discovery_result.data.devices[].device_type` | string | 1 | — |
| `discovery_result.data.devices[].image_id` | string | 1 | — |
| `discovery_result.data.devices[].model` | string | 1 | — |
| `discovery_result.data.devices[].name` | string | 1 | — |
| `discovery_result.data.devices[].permissions` | object | 1 | — |
| `discovery_result.data.devices[].permissions.Configuration` | boolean | 1 | — |
| `discovery_result.data.devices[].permissions.Control` | boolean | 1 | — |
| `discovery_result.data.devices[].permissions.TracksAndEvents` | boolean | 1 | — |
| `discovery_result.data.devices[].permissions.UserAccessControl` | boolean | 1 | — |
| `discovery_result.data.devices[].phone` | string | 1 | — |
| `discovery_result.data.devices[].possible_commands` | object | 1 | — |
| `discovery_result.data.devices[].possible_commands.allSensorsOnOffTillGuard` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.autolaunchOffSettings` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.autolaunchOnSettings` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.autolaunchProlongate` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.changeAccessCode` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.changeDateTimeSettings` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.comfortClimaticAvailable` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.dualSim` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.extendedAutolaunchStartConditions` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.fuelTankSizeSettings` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.gpsSource` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.notifications` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.pushSupport` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.resetMotorHour` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.roamingSettings` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.sensorSensitivitySettings` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.showTracks2` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.taskByTimer` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].possible_commands.taskEnabled` | boolean | 1 | Флаг, не RPC |
| `discovery_result.data.devices[].registration_date` | string | 1 | — |
| `discovery_result.data.devices[].serial_no` | string | 1 | — |
| `discovery_result.data.registrations` | array | 1 | Скрытая структура |
| `event` | object | 34 | — |
| `event.device_id` | integer | 34 | — |
| `event.device_state` | object | 34 | — |
| `event.device_state.CBPB_firmware_ver` | string | 1 | — |
| `event.device_state.absence_catalytic_converter` | string | 1 | — |
| `event.device_state.ac_max_state` | string | 1 | — |
| `event.device_state.accum_voltage` | number | 31 | Датчик rc.6 |
| `event.device_state.active_slot_number` | integer | 1 | Датчик rc.6 |
| `event.device_state.additional_charging_hatch_status` | string | 1 | — |
| `event.device_state.akpp` | string | 1 | — |
| `event.device_state.alarm` | string | 2 | Датчик rc.6 |
| `event.device_state.alarm_base_guard` | string | 2 | — |
| `event.device_state.alarm_btn_enable` | string | 1 | — |
| `event.device_state.alarm_reason` | string | 2 | — |
| `event.device_state.all_sensors` | string | 1 | — |
| `event.device_state.angle_sensor` | boolean | 1 | — |
| `event.device_state.antihijack` | string | 2 | — |
| `event.device_state.auth_by_pin` | boolean | 1 | — |
| `event.device_state.auth_by_puk` | boolean | 1 | — |
| `event.device_state.auth_by_rfid` | boolean | 1 | — |
| `event.device_state.auto_check_errors` | string | 1 | — |
| `event.device_state.autolaunch` | string | 31 | Датчик rc.6 |
| `event.device_state.autolaunch_fault_code` | string | 31 | Датчик rc.6 |
| `event.device_state.autolaunch_not_ready_code` | string | 2 | Датчик rc.6 |
| `event.device_state.autolaunch_operating_time` | null | 1 | Датчик rc.6 |
| `event.device_state.autolaunch_prolong_time_setting` | integer | 1 | — |
| `event.device_state.autolaunch_ready` | string | 2 | Датчик rc.6 |
| `event.device_state.autolaunch_remaining_time` | null | 1 | Датчик rc.6 |
| `event.device_state.autolaunch_start_temp_setting` | integer | 1 | — |
| `event.device_state.autolaunch_start_voltage_setting` | number | 1 | — |
| `event.device_state.autolaunch_stop_condition` | string | 1 | Датчик rc.6 |
| `event.device_state.autolaunch_stop_condition2` | string | 2 | — |
| `event.device_state.autolaunch_stop_temp_setting` | integer | 1 | — |
| `event.device_state.autolaunch_stop_time_setting` | integer | 1 | — |
| `event.device_state.autolaunch_task_by_temp_enabled` | string | 1 | — |
| `event.device_state.autolaunch_task_by_volt_enabled` | string | 1 | — |
| `event.device_state.autostarts_enable` | string | 31 | — |
| `event.device_state.aux1_sensor` | boolean | 1 | — |
| `event.device_state.aux1_sensor_warning` | boolean | 1 | — |
| `event.device_state.aux2_sensor` | boolean | 1 | — |
| `event.device_state.aux2_sensor_warning` | boolean | 1 | — |
| `event.device_state.aux_output_status_1` | string | 1 | — |
| `event.device_state.aux_output_status_2` | string | 1 | — |
| `event.device_state.aux_output_status_3` | string | 1 | — |
| `event.device_state.aux_output_status_4` | string | 1 | — |
| `event.device_state.aux_zone_status_1` | string | 1 | — |
| `event.device_state.aux_zone_status_2` | string | 1 | — |
| `event.device_state.aux_zone_status_3` | string | 1 | — |
| `event.device_state.aux_zone_status_4` | string | 1 | — |
| `event.device_state.avr_fuel_cons` | null | 1 | Датчик rc.6 |
| `event.device_state.backup_battery_voltage` | integer | 1 | Датчик rc.6 |
| `event.device_state.balance` | object | 1 | — |
| `event.device_state.balance.currency` | string | 1 | — |
| `event.device_state.balance.currency_symbol` | string | 1 | — |
| `event.device_state.balance.value` | number | 1 | Датчик rc.6 |
| `event.device_state.balance_request_period_hours_sim1` | integer | 1 | — |
| `event.device_state.balance_request_period_hours_sim2` | integer | 1 | — |
| `event.device_state.balance_sim2` | object | 1 | — |
| `event.device_state.balance_sim2.currency` | string | 1 | — |
| `event.device_state.balance_sim2.currency_symbol` | string | 1 | — |
| `event.device_state.balance_sim2.value` | integer | 1 | Датчик rc.6 |
| `event.device_state.brake` | string | 1 | Датчик rc.6 |
| `event.device_state.car_data` | object | 1 | — |
| `event.device_state.car_data.car_group` | integer | 1 | — |
| `event.device_state.car_data.car_subgroup` | integer | 1 | — |
| `event.device_state.car_data.cd_settings` | integer | 1 | — |
| `event.device_state.car_data.immo_bypass_synchronized_alg` | integer | 1 | — |
| `event.device_state.car_data.tecprog_param` | integer | 1 | — |
| `event.device_state.car_data.vin` | string | 1 | — |
| `event.device_state.car_speed_affected` | string | 31 | — |
| `event.device_state.card_number` | string | 1 | — |
| `event.device_state.cat_measurement_counter` | null | 1 | — |
| `event.device_state.cat_oxygen_stored` | null | 1 | — |
| `event.device_state.central_lock` | string | 2 | Датчик rc.6 |
| `event.device_state.channel1` | string | 31 | — |
| `event.device_state.channel2` | string | 31 | — |
| `event.device_state.check_control_enabled` | string | 1 | — |
| `event.device_state.climatic_auto_state` | string | 1 | — |
| `event.device_state.climatic_temp` | null | 1 | Датчик rc.6 |
| `event.device_state.climatic_temp_state` | string | 1 | — |
| `event.device_state.comfort_window_enable` | string | 1 | — |
| `event.device_state.comfortable_climate_general_state` | string | 1 | Датчик rc.6 |
| `event.device_state.conditioner_state` | string | 1 | Датчик rc.6 |
| `event.device_state.connected` | boolean | 34 | — |
| `event.device_state.connection_state` | string | 3 | Датчик rc.6 |
| `event.device_state.cool_setting_gradation` | string | 1 | — |
| `event.device_state.coordinates_source` | string | 2 | — |
| `event.device_state.current_firmware_update_state` | integer | 1 | — |
| `event.device_state.datetime` | object | 3 | — |
| `event.device_state.datetime.DT_flag` | string | 3 | — |
| `event.device_state.datetime.datetime` | string | 3 | — |
| `event.device_state.datetime.gps_sync` | boolean | 3 | — |
| `event.device_state.defroster_state` | string | 1 | — |
| `event.device_state.disable_modem_settings_cur_state` | string | 1 | — |
| `event.device_state.disable_modem_settings_permit` | string | 1 | — |
| `event.device_state.disable_modem_settings_version` | string | 1 | — |
| `event.device_state.doors_digit` | string | 2 | — |
| `event.device_state.dop_battery_enable` | string | 1 | — |
| `event.device_state.driver_door` | string | 2 | Датчик rc.6 |
| `event.device_state.driver_passenger_exist` | string | 1 | — |
| `event.device_state.driver_seat_cooling` | string | 1 | — |
| `event.device_state.driver_seat_cooling_state` | string | 1 | Датчик rc.6 |
| `event.device_state.driver_seat_heating` | string | 1 | — |
| `event.device_state.driver_seat_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.driver_seatbelt` | string | 1 | — |
| `event.device_state.dvr` | string | 1 | — |
| `event.device_state.engine_block` | string | 2 | — |
| `event.device_state.engine_block_reason` | string | 1 | — |
| `event.device_state.engine_criticalcoolant_alert` | string | 1 | Датчик rc.6 |
| `event.device_state.engine_criticaloil_alert` | string | 1 | Датчик rc.6 |
| `event.device_state.engine_criticaltemp_alert` | string | 1 | Датчик rc.6 |
| `event.device_state.engine_glowplug_alert` | string | 1 | — |
| `event.device_state.engine_temp` | null | 31 | Датчик rc.6 |
| `event.device_state.engine_temp_affected` | string | 31 | — |
| `event.device_state.engine_temp_raw` | integer | 31 | — |
| `event.device_state.engine_type` | string | 1 | — |
| `event.device_state.esp_status` | string | 1 | — |
| `event.device_state.ev_battery_Soh` | null | 1 | Датчик rc.6 |
| `event.device_state.ev_battery_charge_time_estimate` | null | 1 | Датчик rc.6 |
| `event.device_state.ev_battery_level_Kwhr` | null | 1 | Датчик rc.6 |
| `event.device_state.ev_battery_level_percent` | null | 1 | Датчик rc.6 |
| `event.device_state.ev_battery_temp` | integer | 1 | Датчик rc.6 |
| `event.device_state.ev_charging_status` | string | 1 | Датчик rc.6 |
| `event.device_state.ev_charging_type` | string | 1 | Датчик rc.6 |
| `event.device_state.extended_auto_launch_task` | string | 2 | — |
| `event.device_state.extended_autolaunch_off_resize` | string | 2 | — |
| `event.device_state.extra_heating` | string | 1 | — |
| `event.device_state.extra_heating_state` | string | 1 | — |
| `event.device_state.extra_sens_1_public_order` | string | 1 | — |
| `event.device_state.extra_sens_1_temp_off` | string | 1 | — |
| `event.device_state.extra_sens_1_trig_enable` | string | 1 | — |
| `event.device_state.extra_sens_1_warn_enable` | string | 1 | — |
| `event.device_state.extra_sens_2_public_order` | string | 1 | — |
| `event.device_state.extra_sens_2_temp_off` | string | 1 | — |
| `event.device_state.extra_sens_2_trig_enable` | string | 1 | — |
| `event.device_state.extra_sens_2_warn_enable` | string | 1 | — |
| `event.device_state.factory_autostart` | string | 1 | — |
| `event.device_state.fan` | string | 1 | — |
| `event.device_state.fan_memory` | string | 1 | — |
| `event.device_state.fan_power` | string | 1 | Датчик rc.6 |
| `event.device_state.fan_prolong_minutes` | integer | 1 | — |
| `event.device_state.fan_start_code` | string | 1 | — |
| `event.device_state.fan_start_delay_minutes` | null | 1 | — |
| `event.device_state.fan_start_minutes` | null | 1 | — |
| `event.device_state.fan_start_temp` | null | 1 | — |
| `event.device_state.fan_stop_cond` | string | 1 | — |
| `event.device_state.fan_stop_minutes` | null | 1 | — |
| `event.device_state.fan_stop_seconds` | integer | 1 | — |
| `event.device_state.fan_stop_settings_minutes` | null | 1 | — |
| `event.device_state.firmware_update_progress` | null | 1 | — |
| `event.device_state.front_foglight` | string | 1 | — |
| `event.device_state.front_pass_door` | string | 2 | Датчик rc.6 |
| `event.device_state.front_pass_seat_cooling` | string | 1 | — |
| `event.device_state.front_pass_seat_cooling_state` | string | 1 | Датчик rc.6 |
| `event.device_state.front_pass_seat_heating` | string | 1 | — |
| `event.device_state.front_pass_seat_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.front_window_heating` | string | 1 | — |
| `event.device_state.front_window_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.fuel_level` | integer | 31 | Датчик rc.6 |
| `event.device_state.fuel_level_affected` | string | 31 | — |
| `event.device_state.fuel_level_dim` | string | 31 | Датчик rc.6 |
| `event.device_state.fueltank_mode` | string | 1 | — |
| `event.device_state.fueltank_size` | integer | 1 | Датчик rc.6 |
| `event.device_state.full_headlight` | string | 1 | Датчик rc.6 |
| `event.device_state.fw_hashes` | object | 1 | — |
| `event.device_state.fw_hashes.bluetooth_flash_count` | integer | 1 | — |
| `event.device_state.fw_hashes.bluetooth_hash` | integer | 1 | — |
| `event.device_state.fw_hashes.cd_flash_count` | integer | 1 | — |
| `event.device_state.fw_hashes.cd_hash` | integer | 1 | — |
| `event.device_state.fw_hashes.config_flash_count` | integer | 1 | — |
| `event.device_state.fw_hashes.config_hash` | integer | 1 | — |
| `event.device_state.fw_hashes.gmpo_flash_count` | integer | 1 | — |
| `event.device_state.fw_hashes.gmpo_hash` | integer | 1 | — |
| `event.device_state.fw_hashes.gprs_interface_version` | integer | 1 | — |
| `event.device_state.fw_hashes.gps_flash_count` | integer | 1 | — |
| `event.device_state.fw_hashes.gps_version` | string | 1 | — |
| `event.device_state.fw_hashes.overlay_db_hash` | integer | 1 | — |
| `event.device_state.fw_hashes.voice_flash_count` | integer | 1 | — |
| `event.device_state.fw_hashes.voice_hash` | integer | 1 | — |
| `event.device_state.gear_in_park_mode` | string | 2 | Датчик rc.6 |
| `event.device_state.gear_type` | string | 2 | Датчик rc.6 |
| `event.device_state.general_auth_state` | string | 1 | — |
| `event.device_state.general_battery` | string | 31 | — |
| `event.device_state.geo` | object | 1 | — |
| `event.device_state.geo.gps_state` | string | 1 | Датчик rc.6 |
| `event.device_state.geo.lat` | number | 1 | Датчик rc.6 |
| `event.device_state.geo.lon` | number | 1 | Датчик rc.6 |
| `event.device_state.geo_coord_source` | string | 1 | — |
| `event.device_state.geo_ext` | object | 1 | — |
| `event.device_state.geo_ext.gnss_azimuth` | integer | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_dop_h` | number | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_dop_p` | number | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_dop_v` | number | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_height` | integer | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_sat_glonass` | integer | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_sat_gps` | integer | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_sat_used` | integer | 1 | Датчик rc.6 |
| `event.device_state.geo_ext.gnss_speed` | null | 1 | Датчик rc.6 |
| `event.device_state.glass_washer_level` | string | 1 | Датчик rc.6 |
| `event.device_state.gps_date_autocorrect` | boolean | 1 | — |
| `event.device_state.gps_enable` | string | 2 | — |
| `event.device_state.gsm_block` | string | 2 | — |
| `event.device_state.gsm_connect_state_symbol` | string | 1 | — |
| `event.device_state.gsm_connect_state_symbol_sim1` | string | 1 | — |
| `event.device_state.gsm_connect_state_symbol_sim2` | string | 1 | — |
| `event.device_state.gsm_level` | integer | 1 | Датчик rc.6 |
| `event.device_state.gsm_level_sim1` | null | 1 | Датчик rc.6 |
| `event.device_state.gsm_level_sim1_raw` | integer | 1 | — |
| `event.device_state.gsm_level_sim2` | integer | 1 | Датчик rc.6 |
| `event.device_state.gsm_level_sim2_raw` | integer | 1 | — |
| `event.device_state.guard` | string | 2 | Датчик rc.6 |
| `event.device_state.guard_silent_permit` | string | 2 | — |
| `event.device_state.has_can_gps_coords` | boolean | 1 | — |
| `event.device_state.heat_power` | string | 1 | — |
| `event.device_state.heat_setting_gradation` | string | 1 | — |
| `event.device_state.heater` | string | 31 | Датчик rc.6 |
| `event.device_state.heater_delay_enable` | string | 31 | — |
| `event.device_state.heater_fault_code` | string | 31 | Датчик rc.6 |
| `event.device_state.heater_heat_mode` | string | 2 | — |
| `event.device_state.heater_in_preheat_mode_is_active` | string | 31 | — |
| `event.device_state.heater_manual_app_mode` | string | 1 | — |
| `event.device_state.heater_memory` | string | 1 | — |
| `event.device_state.heater_operating_time` | null | 1 | Датчик rc.6 |
| `event.device_state.heater_prolong_time_setting` | integer | 1 | — |
| `event.device_state.heater_remaining_time` | null | 1 | Датчик rc.6 |
| `event.device_state.heater_remaining_time_raw` | integer | 1 | — |
| `event.device_state.heater_start_code` | string | 31 | — |
| `event.device_state.heater_stop_alert_enable` | string | 31 | — |
| `event.device_state.heater_stop_condition` | string | 1 | — |
| `event.device_state.heater_stop_temp_setting` | integer | 1 | — |
| `event.device_state.heater_stop_time_setting` | integer | 1 | — |
| `event.device_state.hood` | string | 2 | Датчик rc.6 |
| `event.device_state.icc_1` | string | 1 | — |
| `event.device_state.icc_2` | string | 1 | — |
| `event.device_state.ignition_switch` | string | 2 | Датчик rc.6 |
| `event.device_state.imei` | string | 1 | — |
| `event.device_state.imei2` | string | 1 | — |
| `event.device_state.immobilizer` | string | 2 | — |
| `event.device_state.imsi_1` | string | 1 | — |
| `event.device_state.imsi_2` | string | 1 | — |
| `event.device_state.inside_temp` | integer | 31 | Датчик rc.6 |
| `event.device_state.inside_temp_affected` | string | 31 | — |
| `event.device_state.inside_temp_raw` | integer | 31 | — |
| `event.device_state.is_default_access_code` | boolean | 1 | — |
| `event.device_state.is_dual_sim` | boolean | 1 | — |
| `event.device_state.is_gsm_code` | boolean | 1 | — |
| `event.device_state.language` | string | 1 | — |
| `event.device_state.last_device_exchange_time` | string | 34 | Датчик rc.6 |
| `event.device_state.lbs_manual_coord_enabled` | string | 1 | — |
| `event.device_state.lbs_mode` | string | 1 | — |
| `event.device_state.left_indicator` | string | 1 | — |
| `event.device_state.loader_firmware_class` | string | 1 | — |
| `event.device_state.loader_firmware_type` | string | 1 | — |
| `event.device_state.loader_firmware_ver` | string | 1 | — |
| `event.device_state.lower_headlight` | string | 1 | Датчик rc.6 |
| `event.device_state.main_power_supply_off` | boolean | 1 | — |
| `event.device_state.market_version` | integer | 1 | — |
| `event.device_state.market_version_string` | string | 1 | — |
| `event.device_state.mirror_heating` | string | 1 | — |
| `event.device_state.mirror_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.modem_wakeup_trigger` | array | 1 | — |
| `event.device_state.modem_wakeup_trigger[]` | string | 1 | — |
| `event.device_state.motohour` | number | 1 | Датчик rc.6 |
| `event.device_state.normal_charging_hatch_status` | string | 1 | — |
| `event.device_state.operator_name` | string | 1 | — |
| `event.device_state.operator_name_sim1` | string | 1 | — |
| `event.device_state.operator_name_sim2` | string | 1 | — |
| `event.device_state.outside_temp` | null | 2 | Датчик rc.6 |
| `event.device_state.outside_temp_enable` | string | 2 | — |
| `event.device_state.outside_temp_raw` | integer | 2 | — |
| `event.device_state.overspeed_control_enable` | string | 1 | — |
| `event.device_state.parking_brake` | string | 2 | Датчик rc.6 |
| `event.device_state.parking_lights` | string | 1 | Датчик rc.6 |
| `event.device_state.parking_search` | string | 2 | — |
| `event.device_state.pass_cardserial_en` | string | 1 | — |
| `event.device_state.payed_actions_period_days_sim_1` | integer | 1 | — |
| `event.device_state.payed_actions_period_days_sim_2` | integer | 1 | — |
| `event.device_state.phone_numbers` | object | 1 | — |
| `event.device_state.phone_numbers.sim_1` | string | 1 | — |
| `event.device_state.phone_numbers.sim_2` | string | 1 | — |
| `event.device_state.preheat_engine_delay_is_active` | string | 1 | — |
| `event.device_state.preheat_engine_delay_remaining_time` | null | 1 | Датчик rc.6 |
| `event.device_state.preheat_engine_delay_setting` | integer | 1 | — |
| `event.device_state.preheat_stop_temp_setting` | integer | 1 | — |
| `event.device_state.preheat_stop_time_setting` | integer | 1 | — |
| `event.device_state.prizrak_button_id` | null | 1 | — |
| `event.device_state.puk_required_on_valet` | boolean | 3 | — |
| `event.device_state.puk_required_on_valet2` | boolean | 3 | — |
| `event.device_state.puk_required_on_valet_distance` | boolean | 3 | — |
| `event.device_state.push_profile_1` | string | 1 | — |
| `event.device_state.push_profile_2` | string | 1 | — |
| `event.device_state.push_profile_3` | string | 1 | — |
| `event.device_state.push_support` | string | 1 | — |
| `event.device_state.radiochip_enable` | string | 2 | — |
| `event.device_state.ready_status` | string | 1 | — |
| `event.device_state.rear_foglight` | string | 1 | — |
| `event.device_state.rear_left_door` | string | 2 | Датчик rc.6 |
| `event.device_state.rear_left_seat_cooling` | string | 1 | — |
| `event.device_state.rear_left_seat_cooling_state` | string | 1 | Датчик rc.6 |
| `event.device_state.rear_left_seat_heating` | string | 1 | — |
| `event.device_state.rear_left_seat_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.rear_right_door` | string | 2 | Датчик rc.6 |
| `event.device_state.rear_right_seat_cooling` | string | 1 | — |
| `event.device_state.rear_right_seat_cooling_state` | string | 1 | Датчик rc.6 |
| `event.device_state.rear_right_seat_heating` | string | 1 | — |
| `event.device_state.rear_right_seat_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.rear_window_heating` | string | 1 | — |
| `event.device_state.rear_window_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.recycling_state` | string | 1 | — |
| `event.device_state.regular_security_alarm` | string | 1 | — |
| `event.device_state.relay` | string | 2 | — |
| `event.device_state.remaining_heater_working_time` | integer | 1 | — |
| `event.device_state.remaining_range` | null | 1 | Датчик rc.6 |
| `event.device_state.rfid_battery_percentage` | null | 1 | Датчик rc.6 |
| `event.device_state.right_indicator` | string | 1 | — |
| `event.device_state.roaming_critical_sms` | boolean | 1 | — |
| `event.device_state.roaming_critical_voice` | boolean | 1 | — |
| `event.device_state.roaming_info_sms` | boolean | 1 | — |
| `event.device_state.roaming_info_voice` | boolean | 1 | — |
| `event.device_state.roaming_internet` | boolean | 1 | — |
| `event.device_state.roaming_internet_sim2` | boolean | 1 | — |
| `event.device_state.route` | integer | 1 | Датчик rc.6 |
| `event.device_state.rpm` | integer | 1 | Датчик rc.6 |
| `event.device_state.safe` | string | 1 | — |
| `event.device_state.seasonal_comfort` | string | 1 | — |
| `event.device_state.seasonal_comfort_setting` | string | 1 | — |
| `event.device_state.seasonal_comfort_turn_mode` | string | 1 | — |
| `event.device_state.serial_no` | string | 34 | Датчик rc.6 |
| `event.device_state.servicemode_PUK_enable` | string | 1 | — |
| `event.device_state.sh_sens_public_order` | string | 1 | — |
| `event.device_state.sh_sens_temp_off` | string | 1 | — |
| `event.device_state.sh_sens_trig_enable` | string | 1 | — |
| `event.device_state.sh_sens_trig_sensitivity` | integer | 1 | — |
| `event.device_state.sh_sens_warn_enable` | string | 1 | — |
| `event.device_state.sh_sens_warn_sensitivity` | integer | 1 | — |
| `event.device_state.shock_sensor` | boolean | 1 | — |
| `event.device_state.shock_sensor_warning` | boolean | 1 | — |
| `event.device_state.sim1_balance_request_allowed` | string | 1 | — |
| `event.device_state.sim2_balance_request_allowed` | string | 1 | — |
| `event.device_state.sim_1_is_plugged` | boolean | 1 | — |
| `event.device_state.sim_1_read_only` | boolean | 1 | — |
| `event.device_state.sim_1_tec` | boolean | 1 | — |
| `event.device_state.sim_1_vendor` | string | 1 | Датчик rc.6 |
| `event.device_state.sim_2_is_plugged` | boolean | 1 | — |
| `event.device_state.sim_2_read_only` | boolean | 1 | — |
| `event.device_state.sim_2_tec` | null | 1 | — |
| `event.device_state.sim_2_vendor` | string | 1 | Датчик rc.6 |
| `event.device_state.sim_work_mode` | string | 1 | — |
| `event.device_state.siren_enabled` | string | 2 | — |
| `event.device_state.socket_0_state` | string | 1 | — |
| `event.device_state.socket_1_state` | string | 1 | — |
| `event.device_state.speed` | integer | 1 | Датчик rc.6 |
| `event.device_state.speed_status` | string | 1 | — |
| `event.device_state.stopengine_temp_enable` | string | 2 | — |
| `event.device_state.suggestion_save_current_config` | string | 1 | — |
| `event.device_state.system_mode` | string | 1 | — |
| `event.device_state.tec_prog_connection_channel` | integer | 1 | — |
| `event.device_state.telematics_mode` | boolean | 1 | — |
| `event.device_state.temp_has_been_set_flag` | string | 1 | — |
| `event.device_state.tilt_sens_public_order` | string | 1 | — |
| `event.device_state.tilt_sens_temp_off` | string | 1 | — |
| `event.device_state.tilt_sens_trig_enable` | string | 1 | — |
| `event.device_state.tilt_sens_trig_sensitivity` | integer | 1 | — |
| `event.device_state.tp_gsm_mode` | integer | 1 | — |
| `event.device_state.tracks_mode` | string | 1 | — |
| `event.device_state.trunk` | string | 2 | Датчик rc.6 |
| `event.device_state.trunk_close_permit` | string | 2 | — |
| `event.device_state.trunk_lock` | string | 2 | — |
| `event.device_state.trunk_open_permit` | string | 2 | — |
| `event.device_state.unit_config_mode` | string | 1 | — |
| `event.device_state.units_enable` | string | 1 | — |
| `event.device_state.unlimited_autolaunch_available` | string | 2 | — |
| `event.device_state.user1_phone` | string | 1 | — |
| `event.device_state.user1_profile` | string | 1 | — |
| `event.device_state.user1_vacation_notify` | boolean | 1 | — |
| `event.device_state.user2_phone` | string | 1 | — |
| `event.device_state.user2_profile` | string | 1 | — |
| `event.device_state.user2_vacation_notify` | boolean | 1 | — |
| `event.device_state.user3_phone` | string | 1 | — |
| `event.device_state.user3_profile` | string | 1 | — |
| `event.device_state.user3_vacation_notify` | boolean | 1 | — |
| `event.device_state.valet` | string | 2 | — |
| `event.device_state.valet_on_distance` | integer | 2 | — |
| `event.device_state.verification_mode` | string | 2 | — |
| `event.device_state.version_app` | object | 1 | — |
| `event.device_state.version_app.Candriver_firmware_class` | string | 1 | — |
| `event.device_state.version_app.Candriver_firmware_type` | string | 1 | — |
| `event.device_state.version_app.Candriver_firmware_ver` | string | 1 | — |
| `event.device_state.version_app.PPO_firmware_class` | string | 1 | — |
| `event.device_state.version_app.PPO_firmware_type` | string | 1 | — |
| `event.device_state.version_app.PPO_firmware_ver` | string | 1 | — |
| `event.device_state.version_gsm` | object | 1 | — |
| `event.device_state.version_gsm.GMPO_Rev` | integer | 1 | — |
| `event.device_state.version_gsm.GSM_firmware_rev` | integer | 1 | — |
| `event.device_state.version_gsm.GSM_firmware_ver` | string | 1 | — |
| `event.device_state.version_gsm.VoiceFile_ver` | string | 1 | — |
| `event.device_state.version_remote` | object | 1 | — |
| `event.device_state.version_remote.Sh_sens_firmware_class` | null | 1 | — |
| `event.device_state.version_remote.Sh_sens_firmware_type` | null | 1 | — |
| `event.device_state.version_remote.Sh_sens_firmware_ver` | null | 1 | — |
| `event.device_state.version_rfid` | object | 1 | — |
| `event.device_state.version_rfid.Label_firmware_class` | string | 1 | — |
| `event.device_state.version_rfid.Label_firmware_type` | string | 1 | — |
| `event.device_state.version_rfid.Label_firmware_ver` | string | 1 | — |
| `event.device_state.version_rfid.pLine_firmware_class` | null | 1 | — |
| `event.device_state.version_rfid.pLine_firmware_type` | null | 1 | — |
| `event.device_state.version_rfid.pLine_firmware_ver` | null | 1 | — |
| `event.device_state.vol_sens_public_order` | string | 1 | — |
| `event.device_state.vol_sens_temp_off` | string | 1 | — |
| `event.device_state.vol_sens_trig_enable` | string | 1 | — |
| `event.device_state.vol_sens_trig_sensitivity` | integer | 1 | — |
| `event.device_state.vol_sens_warn_enable` | string | 1 | — |
| `event.device_state.vol_sens_warn_sensitivity` | integer | 1 | — |
| `event.device_state.warning_light` | string | 1 | — |
| `event.device_state.wheel_heating` | string | 1 | — |
| `event.device_state.wheel_heating_state` | string | 1 | Датчик rc.6 |
| `event.device_state.wiper` | string | 1 | — |
| `event.device_state.wiper_status` | string | 1 | Датчик rc.6 |
| `event.msg` | string | 33 | — |
| `event.possible_commands` | object | 1 | — |
| `event.possible_commands.allSensorsOnOffTillGuard` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.autolaunchOffSettings` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.autolaunchOnSettings` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.autolaunchProlongate` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.changeAccessCode` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.changeDateTimeSettings` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.comfortClimaticAvailable` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.dualSim` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.extendedAutolaunchStartConditions` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.fuelTankSizeSettings` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.gpsSource` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.notifications` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.pushSupport` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.resetMotorHour` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.roamingSettings` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.sensorSensitivitySettings` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.showTracks2` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.taskByTimer` | boolean | 1 | Флаг, не RPC |
| `event.possible_commands.taskEnabled` | boolean | 1 | Флаг, не RPC |
| `watch_result` | object | 1 | — |
