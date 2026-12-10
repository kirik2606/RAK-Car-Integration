## RAK Car Integration 1.0.0-rc.6

Добавлено 52 кандидатов датчиков только для чтения, основанных на фактически обнаруженных полях rc.4. Из них 20 включены по умолчанию при обнаружении пригодного значения; остальные доступны в реестре сущностей, отключены по умолчанию. Сущности появляются отдельно для каждого автомобиля после получения непустого значения подходящего типа; null, известные заглушки и неподдерживаемые значения не создают новую сущность. Наличие поля и числового значения ещё не доказывает наличие оборудования: особенно для EV, климатических и отопительных параметров. Единицы неизвестных шкал не выдумываются: значения помечены Raw, а состояния остаются строками поставщика. Явно названные проценты ограничены 0–100. Не использовать непроверенные статусы как условия безопасности. В диагностике только пригодность, путь и качество новых полей, без дополнительных сырых значений.

Новые команды, switches, setters и дополнительные запросы отсутствуют. Четыре действующие команды, SIM2 rc.5, брендинг, GSM и поведение стоянки не менялись. В RAK HA ничего не изменено. Проверки офлайн с синтетическим транспортом. Реальные показания, шкалы и поддержка конкретного оборудования требуют проверки на автомобиле.

- Remote Start State — `autolaunch`
- Remote Start Readiness — `autolaunch_ready`
- Remote Start Fault Code — `autolaunch_fault_code`
- Remote Start Not Ready Code — `autolaunch_not_ready_code`
- Remote Start Remaining Time (Raw) — `autolaunch_remaining_time`
- Remote Start Operating Time (Raw) — `autolaunch_operating_time` (по умолчанию отключён)
- Remote Start Stop Condition — `autolaunch_stop_condition` (по умолчанию отключён)
- Heater State — `heater`
- Heater Fault Code — `heater_fault_code`
- Heater Remaining Time (Raw) — `heater_remaining_time`
- Heater Operating Time (Raw) — `heater_operating_time` (по умолчанию отключён)
- Preheat Delay Remaining (Raw) — `preheat_engine_delay_remaining_time` (по умолчанию отключён)
- Engine Operating Counter (Raw) — `motohour`
- Backup Battery Voltage (Raw) — `backup_battery_voltage`
- Fuel Tank Size (Raw) — `fueltank_size`
- Fuel Level Unit (Provider) — `fuel_level_dim`
- Average Fuel Consumption (Raw) — `avr_fuel_cons`
- Remaining Range (Raw) — `remaining_range`
- EV Battery Level — `ev_battery_level_percent`
- EV Battery Energy (Raw) — `ev_battery_level_Kwhr` (по умолчанию отключён)
- EV Battery Health (Raw) — `ev_battery_Soh` (по умолчанию отключён)
- EV Battery Temperature (Raw) — `ev_battery_temp` (по умолчанию отключён)
- EV Charge Time Estimate (Raw) — `ev_battery_charge_time_estimate` (по умолчанию отключён)
- EV Charging Status — `ev_charging_status` (по умолчанию отключён)
- EV Charging Type — `ev_charging_type` (по умолчанию отключён)
- GPS Satellites — `geo_ext.gnss_sat_gps`
- GLONASS Satellites — `geo_ext.gnss_sat_glonass`
- GPS Horizontal DOP — `geo_ext.gnss_dop_h` (по умолчанию отключён)
- GPS Position DOP — `geo_ext.gnss_dop_p` (по умолчанию отключён)
- GPS Vertical DOP — `geo_ext.gnss_dop_v` (по умолчанию отключён)
- Active SIM Slot (Provider) — `active_slot_number`
- SIM 1 Signal Level (Raw) — `gsm_level_sim1`
- RFID Tag Battery — `rfid_battery_percentage`
- Gear Type (Provider) — `gear_type` (по умолчанию отключён)
- Gear Park State — `gear_in_park_mode` (по умолчанию отключён)
- Brake State — `brake` (по умолчанию отключён)
- Climate State — `comfortable_climate_general_state` (по умолчанию отключён)
- Air Conditioner State — `conditioner_state` (по умолчанию отключён)
- Fan Power State — `fan_power` (по умолчанию отключён)
- Climate Temperature (Raw) — `climatic_temp` (по умолчанию отключён)
- Driver Seat Cooling State — `driver_seat_cooling_state` (по умолчанию отключён)
- Passenger Seat Cooling State — `front_pass_seat_cooling_state` (по умолчанию отключён)
- Rear Left Seat Cooling State — `rear_left_seat_cooling_state` (по умолчанию отключён)
- Rear Right Seat Cooling State — `rear_right_seat_cooling_state` (по умолчанию отключён)
- Washer Fluid State — `glass_washer_level` (по умолчанию отключён)
- Engine Coolant Alert State — `engine_criticalcoolant_alert` (по умолчанию отключён)
- Engine Oil Alert State — `engine_criticaloil_alert` (по умолчанию отключён)
- Engine Temperature Alert State — `engine_criticaltemp_alert` (по умолчанию отключён)
- Low Beam State — `lower_headlight` (по умолчанию отключён)
- High Beam State — `full_headlight` (по умолчанию отключён)
- Parking Lights State — `parking_lights` (по умолчанию отключён)
- Wiper State — `wiper_status` (по умолчанию отключён)

Обновить через Marketplace и перезапустить HA. Стабильный 1.0.0 пока не опубликован.
