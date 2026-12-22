# RAK Car Integration — справочник датчиков и работа с телеметрией

**Версия справочника: 1.0.0-rc.6.** Описывает [исходный код исторической версии](https://github.com/kirik2606/RAK-Car-Integration/tree/v1.0.0-rc.6), а не исходный код текущей ветки main. На момент составления справочника стабильный 1.0.0 ещё не был выпущен. Интеграция неофициальная; перечисленные поля основаны на исходном коде и фактической структурной диагностике rc.4. Наличие поля в ответе не подтверждает наличие оборудования, корректность масштаба или физического измерения.

Всего предусмотрено 28 основных сенсоров, 13 бинарных сенсоров, 1 GPS-трекер, 3 условных сенсора SIM2 и 52 дополнительных кандидата телеметрии (20 включаются по умолчанию при обнаружении, 32 отключены по умолчанию). Это максимум определений на автомобиль, а не гарантированное число сущностей. Четыре существующие кнопки относятся к отдельному механизму управления; новых команд в rc.6 нет.

## 1. Где найти и настроить датчики

1. Установите опубликованный rc.6 через Marketplace или вручную, согласно [инструкции именно этого релиза](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/docs/INSTALLATION.md). Перезапустите HA после обновления.
2. Откройте **Настройки → Устройства и службы → RAK Car Integration → устройство автомобиля**. Основные сущности создаются после обнаружения устройства; опциональные появляются по мере получения подходящей телеметрии.
3. В списке сущностей включите фильтр отключённых сущностей. Если интересующий дополнительный датчик создан, но отключён по умолчанию, откройте его настройки и включите. Перезагрузка интеграции может потребоваться, если HA её запросит.
4. В **Инструменты разработчика → Состояния** найдите фактический entity_id и атрибуты. Датчики можно добавить на панель «Сущности» или график истории. Для каждой машины используйте её собственные идентификаторы.

Идентификаторы по умолчанию: `sensor.rak_car_<device_id>_<suffix>`, `binary_sensor.rak_car_<device_id>_<suffix>`, `device_tracker.rak_car_<device_id>`. В реестре они могут быть переименованы; таблицы ниже показывают суффиксы по коду, а не обещание неизменности пользовательского entity_id. Уникальные идентификаторы формируются как `rak_car_<device_id>_<suffix>`, для трекера — `rak_car_<device_id>_tracker`. Не вставляйте реальный device_id, серийный номер и координаты в публичные отчёты.

## 2. Основные датчики (sensor)

Создаются для каждого обнаруженного автомобиля. Поддержка конкретного поля не гарантирована: отсутствие значения может дать `unknown` или `unavailable`. Единицы базовых датчиков унаследованы из исходной интеграции, кроме явно исправленного GSM; это не независимая верификация масштаба TECEL.

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Единица HA | Назначение |
|---|---|---|---|---|
| `serial_no` | Serial Number | `serial_no` | — | Серийный номер блока. Не публикуйте его. |
| `last_update` | Last Update | `last_update` | — | Время последнего обработанного снимка в HA; не время измерения поля. |
| `last_device_exchange_time` | Last Device Exchange | `last_device_exchange_time` | — | Время обмена с устройством из ответа облака; ISO-строка разбирается как timestamp. |
| `latitude` | Latitude | `geo.lat` | ° | Широта, −90…90. Последняя известная координата. |
| `longitude` | Longitude | `geo.lon` | ° | Долгота, −180…180. Последняя известная координата. |
| `gnss_speed` | GNSS Speed | `geo_ext.gnss_speed` | km/h | Скорость по GNSS; при отсутствии данных — unknown, не 0. |
| `altitude` | Altitude | `geo_ext.gnss_height` | m | Высота по GNSS. |
| `satellites` | Satellites | `geo_ext.gnss_sat_used` | — | Количество спутников, участвующих в решении. |
| `azimuth` | Azimuth | `geo_ext.gnss_azimuth` | ° | Азимут/курс из GNSS. |
| `battery_voltage` | Battery Voltage | `accum_voltage` | V | Напряжение основной АКБ, не процент заряда; точность отображения 1 знак. |
| `fuel_level` | Fuel Level | `fuel_level` | L | Текущее отображение в литрах унаследовано от исходной интеграции; сверяйте с fuel_level_dimension. |
| `temperature` | Inside Temperature | `inside_temp` | °C | Температура салона. |
| `outside_temperature` | Outside Temperature | `outside_temp` | °C | Наружная температура, может быть null. |
| `engine_temperature` | Engine Temperature | `engine_temp` | °C | Температура двигателя, может быть null. |
| `speed` | Speed | `speed` | km/h | Скорость автомобиля, отдельно от GNSS. |
| `rpm` | Engine RPM | `rpm` | RPM | Обороты двигателя. |
| `odometer` | Odometer | `route` | km | Пробег; HA total_increasing, единица из исходной интеграции. |
| `gsm_level` | GSM Signal | `gsm_level` | % | Общий уровень связи: исходные 0…10 × 10; 4 → 40 %. Не dBm. |
| `sim_vendor` | SIM Operator | `sim_1_vendor` | — | Оператор первой SIM. |
| `sim_balance` | SIM Balance | `balance.value` | — | Баланс SIM1; валюта в атрибуте currency, когда передана. |
| `driver_seat_heating` | Driver Seat Heating | `driver_seat_heating_state` | — | Состояние подогрева сиденья водителя. |
| `front_pass_seat_heating` | Passenger Seat Heating | `front_pass_seat_heating_state` | — | Состояние подогрева переднего пассажирского сиденья. |
| `rear_left_seat_heating` | Rear Left Seat Heating | `rear_left_seat_heating_state` | — | Состояние подогрева заднего левого сиденья. |
| `rear_right_seat_heating` | Rear Right Seat Heating | `rear_right_seat_heating_state` | — | Состояние подогрева заднего правого сиденья. |
| `front_window_heating` | Front Window Heating | `front_window_heating_state` | — | Состояние обогрева лобового стекла. |
| `rear_window_heating` | Rear Window Heating | `rear_window_heating_state` | — | Состояние обогрева заднего стекла. |
| `mirror_heating` | Mirror Heating | `mirror_heating_state` | — | Состояние обогрева зеркал. |
| `wheel_heating` | Wheel Heating | `wheel_heating_state` | — | Состояние обогрева руля. |

Числовые датчики с единицей или state_class проходят преобразование в конечное число; скорость, обороты, топливо и напряжение не могут быть отрицательными. Координаты ограничены допустимыми диапазонами. GSM отдельно преобразуется 0…10 × 10; значения за пределами шкалы не интерпретируются. `last_update` формируется локально, `last_device_exchange_time` берётся из ответа. Для `serial_no` и двух временных полей доступность определяется наличием снимка, а не обычной меткой получения поля.

## 3. Бинарные датчики (binary_sensor)

В таблице приведено фактическое преобразование rc.6, включая унаследованную широкую интерпретацию некоторых строк. Пустое, Unknown, None, Null, Unavailable, Unrecognized и значения другого типа возвращают неизвестное состояние. Для `guard`, `alarm`, `ignition_switch` неизвестная новая непустая строка может интерпретироваться как on, поэтому такие признаки нельзя использовать как независимое доказательство безопасности.

| Суффикс | Имя в HA | Поле TECEL | Класс HA | Преобразование |
|---|---|---|---|---|
| `driver_door` | Driver Door | `driver_door` | door | Open → on, Close → off |
| `front_pass_door` | Passenger Door | `front_pass_door` | door | Open → on, Close → off |
| `rear_left_door` | Rear Left Door | `rear_left_door` | door | Open → on, Close → off |
| `rear_right_door` | Rear Right Door | `rear_right_door` | door | Open → on, Close → off |
| `trunk` | Trunk | `trunk` | door | Open → on, Close → off |
| `hood` | Hood | `hood` | door | Open → on, Close → off |
| `central_lock` | Central Lock | `central_lock` | lock | Open → on (разблокировано), Close → off (заблокировано) |
| `connection` | Connection | `connection_state` | connectivity | Connected → on; Disconnected, ConnectFailed, WaitingForConnect → off |
| `guard` | Guard | `guard` | — | SafeGuardOff → off; другие непустые строки, кроме известных заглушек, → on |
| `alarm` | Alarm | `alarm` | safety | Off → off; другие непустые строки, кроме известных заглушек, → on |
| `ignition` | Ignition | `ignition_switch` | running | EngineOffNoKey / EngineOff → off; EngineOn / EngineStarted → on; ACC и нераспознанные строки → unknown |
| `parking_brake` | Parking Brake | `parking_brake` | problem | On → on, Off → off |
| `gps` | GPS | `geo.gps_state` | — | Actual → on, иная непустая строка без заглушек → off |

Примечание: класс `lock` отображает on как разблокировано; это не логика on = закрыто. Класс `running` у зажигания не означает физически работающий двигатель. `connection` показывает последнее состояние связи самого автомобиля, не состояние WebSocket HA.

## 4. GPS-трекер (device_tracker)

`device_tracker.rak_car_<device_id>` получает `geo.lat` и `geo.lon`; обе координаты должны присутствовать и быть допустимыми. Используется тип источника GPS. Атрибуты при наличии: `gps_state`, `satellites`, `altitude`, `gps_speed`, `azimuth`, `speed`. Общий `quality` трекера относится к широте, не к каждой координате или каждому дополнительному атрибуту. Для проверки давности каждой координаты смотрите отдельные сенсоры latitude/longitude. Старую точку можно показывать на карте, но нельзя трактовать как подтверждённое текущее местоположение. Не публикуйте координаты и историю поездок.

## 5. Вторая SIM (с rc.5)

Сенсоры SIM2 создаются только при одновременно полученных JSON-флагах `is_dual_sim: true` и `sim_2_is_plugged: true` (именно булевы значения). Одного наличия `balance_sim2` или `possible_commands.dualSim` недостаточно. При позднем появлении карты сущности добавляются в течение работающей сессии. При подтверждённом извлечении карты они становятся unavailable, запись реестра остаётся; старые значения SIM2 удаляются из кэша. При повторной установке нужно получить новые значения. При одном слоте или неизвестных флагах новые SIM2-сущности не создаются.

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Единица HA | Назначение |
|---|---|---|---|---|
| `sim2_vendor` | SIM 2 Operator | `sim_2_vendor` | — | Оператор второй SIM. Пустое/неизвестное значение не подменяется оператором SIM1. |
| `sim2_balance` | SIM 2 Balance | `balance_sim2.value` | — | Числовой баланс второй SIM, отрицательное значение допустимо. Валюта — атрибут currency. |
| `sim2_signal_level` | SIM 2 Signal Level | `gsm_level_sim2` | — | Уровень второй SIM в исходной шкале; без процентов до проверки. |

Баланс может быть отрицательным. `currency` берётся из `balance.currency` либо `balance_sim2.currency`, если это подходящая строка; не подставляйте рубли автоматически. Общий GSM (проценты) отличается от отдельных SIM-уровней (raw). Нумерацию `active_slot_number` и индивидуальную шкалу пока нельзя считать подтверждёнными. ICC, IMSI, телефон и IMEI не входят в этот набор сенсоров.

## 6. Дополнительная телеметрия (с rc.6)

Кандидаты определены отдельно для каждого автомобиля. Новый сенсор появляется только при наличии наблюдённого поля и подходящего значения: `null`, пустая строка, известные заглушки (Unknown, NotSupported, NotInstalled, N/A и др.), неверный тип или нечисловое значение не создают новую сущность. Числа не извлекаются из строк; ноль считается допустимым значением, но может быть заглушкой поставщика. После создания отсутствие/непригодность нового значения даёт unknown или unavailable по правилам доступности. Временная давность сама по себе не удаляет сущность.

**«Вкл.»** — включён в HA по умолчанию при обнаружении; **«Выкл.»** — регистрируется при обнаружении, но его нужно включить вручную. Даже подходящий числовой или строковый ответ не доказывает наличие климатического, EV или другого оборудования. Если сущность не нужна, отключите её в HA. `Raw` означает исходную шкалу без подтверждённых единиц; не называйте её секундами, минутами, литрами, вольтами или часами до проверки. Строки не преобразуются в on/off и не переводятся автоматически. Для новых rc.6 датчиков state_class и device_class не назначены; не рассчитывайте на долгосрочную статистику HA только потому, что значение числовое.

### Автозапуск и подогрев

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Тип / единица | По умолчанию | Назначение и ограничения |
|---|---|---|---|---|---|
| `autolaunch_state` | Remote Start State | `autolaunch` | строка | Вкл. | Строка состояния автозапуска; не бинарный признак работающего мотора. |
| `autolaunch_ready_state` | Remote Start Readiness | `autolaunch_ready` | строка | Вкл. | Готовность к автозапуску в кодах поставщика; не разрешение на запуск. |
| `autolaunch_fault` | Remote Start Fault Code | `autolaunch_fault_code` | строка | Вкл. | Причина/код ошибки автозапуска. |
| `autolaunch_not_ready` | Remote Start Not Ready Code | `autolaunch_not_ready_code` | строка | Вкл. | Код причины неготовности. |
| `autolaunch_remaining` | Remote Start Remaining Time (Raw) | `autolaunch_remaining_time` | число ≥ 0, raw | Вкл. | Остаток времени автозапуска; единица не подтверждена. |
| `autolaunch_operating` | Remote Start Operating Time (Raw) | `autolaunch_operating_time` | число ≥ 0, raw | Выкл. | Время работы в режиме автозапуска; единица не подтверждена. |
| `autolaunch_stop_reason` | Remote Start Stop Condition | `autolaunch_stop_condition` | строка | Выкл. | Строка условия остановки; не команда. |
| `heater_state` | Heater State | `heater` | строка | Вкл. | Строка состояния предпускового подогревателя. |
| `heater_fault` | Heater Fault Code | `heater_fault_code` | строка | Вкл. | Код ошибки подогревателя. |
| `heater_remaining` | Heater Remaining Time (Raw) | `heater_remaining_time` | число ≥ 0, raw | Вкл. | Оставшееся время подогрева, единица не проверена. |
| `heater_operating` | Heater Operating Time (Raw) | `heater_operating_time` | число ≥ 0, raw | Выкл. | Длительность работы подогрева, единица не проверена. |
| `preheat_delay_remaining` | Preheat Delay Remaining (Raw) | `preheat_engine_delay_remaining_time` | число ≥ 0, raw | Выкл. | Оставшееся время задержки предварительного прогрева. |

### Двигатель, резервное питание и топливо

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Тип / единица | По умолчанию | Назначение и ограничения |
|---|---|---|---|---|---|
| `motor_hours_raw` | Engine Operating Counter (Raw) | `motohour` | число ≥ 0, raw | Вкл. | Счётчик наработки двигателя; масштаб/единица не подтверждены. |
| `backup_battery_raw` | Backup Battery Voltage (Raw) | `backup_battery_voltage` | число ≥ 0, raw | Вкл. | Резервная батарея; формат напряжения (В/мВ/другая шкала) не подтверждён. |
| `fuel_tank_size_raw` | Fuel Tank Size (Raw) | `fueltank_size` | число ≥ 0, raw | Вкл. | Размер бака в исходной шкале. |
| `fuel_level_dimension` | Fuel Level Unit (Provider) | `fuel_level_dim` | строка | Вкл. | Строка единицы уровня топлива из облака; пока не меняет единицу основного датчика. |
| `average_fuel_consumption_raw` | Average Fuel Consumption (Raw) | `avr_fuel_cons` | число ≥ 0, raw | Вкл. | Средний расход топлива без подтверждённой единицы. |
| `remaining_range_raw` | Remaining Range (Raw) | `remaining_range` | число ≥ 0, raw | Вкл. | Оставшийся запас хода без подтверждённой единицы. |

### Электромобили

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Тип / единица | По умолчанию | Назначение и ограничения |
|---|---|---|---|---|---|
| `ev_battery_level` | EV Battery Level | `ev_battery_level_percent` | 0–100 % | Вкл. | Заряд тяговой батареи, 0…100 %. |
| `ev_battery_energy_raw` | EV Battery Energy (Raw) | `ev_battery_level_Kwhr` | число ≥ 0, raw | Выкл. | Энергия тяговой батареи в исходной шкале. |
| `ev_battery_health_raw` | EV Battery Health (Raw) | `ev_battery_Soh` | число ≥ 0, raw | Выкл. | Показатель состояния здоровья тяговой батареи (SoH); единица не проверена. |
| `ev_battery_temperature_raw` | EV Battery Temperature (Raw) | `ev_battery_temp` | число, raw | Выкл. | Температура батареи в исходной шкале. |
| `ev_charge_time_raw` | EV Charge Time Estimate (Raw) | `ev_battery_charge_time_estimate` | число ≥ 0, raw | Выкл. | Оценка времени зарядки без подтверждённой единицы. |
| `ev_charging_status` | EV Charging Status | `ev_charging_status` | строка | Выкл. | Состояние зарядки по кодам облака. |
| `ev_charging_type` | EV Charging Type | `ev_charging_type` | строка | Выкл. | Тип зарядки по кодам облака. |

### GPS, SIM и RFID

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Тип / единица | По умолчанию | Назначение и ограничения |
|---|---|---|---|---|---|
| `gps_satellites` | GPS Satellites | `geo_ext.gnss_sat_gps` | число ≥ 0, raw | Вкл. | Количество спутников GPS, отдельно от общего satellites. |
| `glonass_satellites` | GLONASS Satellites | `geo_ext.gnss_sat_glonass` | число ≥ 0, raw | Вкл. | Количество спутников ГЛОНАСС. |
| `gps_hdop` | GPS Horizontal DOP | `geo_ext.gnss_dop_h` | число ≥ 0, raw | Выкл. | Горизонтальный геометрический фактор точности; не метры. |
| `gps_pdop` | GPS Position DOP | `geo_ext.gnss_dop_p` | число ≥ 0, raw | Выкл. | Пространственный геометрический фактор точности; не метры. |
| `gps_vdop` | GPS Vertical DOP | `geo_ext.gnss_dop_v` | число ≥ 0, raw | Выкл. | Вертикальный геометрический фактор точности; не метры. |
| `active_sim_slot` | Active SIM Slot (Provider) | `active_slot_number` | число ≥ 0, raw | Вкл. | Номер активного слота в формате поставщика; нумерация не подтверждена. |
| `sim1_signal_level` | SIM 1 Signal Level (Raw) | `gsm_level_sim1` | число ≥ 0, raw | Вкл. | Уровень SIM1 в исходной шкале, не проценты. |
| `rfid_battery` | RFID Tag Battery | `rfid_battery_percentage` | 0–100 % | Вкл. | Процент батарейки RFID-метки, 0…100 %. |

### Трансмиссия, тормоз, климат и комфорт

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Тип / единица | По умолчанию | Назначение и ограничения |
|---|---|---|---|---|---|
| `gear_state` | Gear Type (Provider) | `gear_type` | строка | Выкл. | Тип коробки передач по строке поставщика; не выбранная передача. |
| `gear_park_state` | Gear Park State | `gear_in_park_mode` | строка | Выкл. | Состояние режима Parking; не гарантия фиксации автомобиля. |
| `brake_state` | Brake State | `brake` | строка | Выкл. | Состояние тормоза по строке поставщика. |
| `climate_state` | Climate State | `comfortable_climate_general_state` | строка | Выкл. | Общее состояние комфортного климата. |
| `air_conditioner_state` | Air Conditioner State | `conditioner_state` | строка | Выкл. | Состояние кондиционера. |
| `fan_power_state` | Fan Power State | `fan_power` | строка | Выкл. | Строка уровня вентилятора. |
| `climate_temperature_raw` | Climate Temperature (Raw) | `climatic_temp` | число, raw | Выкл. | Температурный параметр климата без подтверждённой шкалы. |
| `driver_seat_cooling_state` | Driver Seat Cooling State | `driver_seat_cooling_state` | строка | Выкл. | Состояние вентиляции сиденья водителя. |
| `passenger_seat_cooling_state` | Passenger Seat Cooling State | `front_pass_seat_cooling_state` | строка | Выкл. | Состояние вентиляции переднего пассажирского сиденья. |
| `rear_left_seat_cooling_state` | Rear Left Seat Cooling State | `rear_left_seat_cooling_state` | строка | Выкл. | Состояние вентиляции заднего левого сиденья. |
| `rear_right_seat_cooling_state` | Rear Right Seat Cooling State | `rear_right_seat_cooling_state` | строка | Выкл. | Состояние вентиляции заднего правого сиденья. |

### Омыватель, предупреждения и освещение

| Суффикс `entity_id` | Имя в HA | Поле TECEL | Тип / единица | По умолчанию | Назначение и ограничения |
|---|---|---|---|---|---|
| `washer_fluid_state` | Washer Fluid State | `glass_washer_level` | строка | Выкл. | Состояние уровня жидкости омывателя. |
| `engine_coolant_alert` | Engine Coolant Alert State | `engine_criticalcoolant_alert` | строка | Выкл. | Строка предупреждения об охлаждающей жидкости. |
| `engine_oil_alert` | Engine Oil Alert State | `engine_criticaloil_alert` | строка | Выкл. | Строка предупреждения о масле. |
| `engine_temperature_alert` | Engine Temperature Alert State | `engine_criticaltemp_alert` | строка | Выкл. | Строка температурного предупреждения. |
| `low_beam_state` | Low Beam State | `lower_headlight` | строка | Выкл. | Состояние ближнего света. |
| `high_beam_state` | High Beam State | `full_headlight` | строка | Выкл. | Состояние дальнего света. |
| `parking_lights_state` | Parking Lights State | `parking_lights` | строка | Выкл. | Состояние габаритных огней. |
| `wiper_state` | Wiper State | `wiper_status` | строка | Выкл. | Состояние стеклоочистителей. |

## 7. Качество данных, стоянка и разрывы связи

Интеграция получает частичные события по cloud push; последнее известное значение поля сохраняется в пределах облачной сессии. При стоянке и временной потере связи автомобиля датчики не отключаются массово только из-за давности. Неизменившееся поле не получает новую метку времени от обновления другого поля. Если облако присылает явный null, старое значение не подставляется. При разрыве облачного соединения очищается кэш; после перезапуска данные заново получаются из облака. Сохранение на диск последнего значения самой интеграцией не реализовано.

| Атрибут / состояние | Значение | Как использовать |
|---|---|---|
| `field_observed_at` | ISO-время получения конкретного поля в HA, UTC | Для проверки давности; не использовать `last_updated` HA вместо него |
| `vehicle_measured_at` | В rc.6 всегда null | Физическое время измерения неизвестно |
| `quality: unverified` | Поле наблюдалось и не признано устаревшим локальной политикой | Только непроверенная телеметрия; не гарантия актуального измерения |
| `quality: stale` | Прошло 120 с с получения, либо для поля кроме connection_state машина не Connected, либо поле старше последней смены состояния связи | Последнее известное, не использовать для актуального условия |
| `quality: unknown` | Нет метки наблюдения | Не считать нулём или off |
| `last_known` | true только при stale | Можно явно пометить старое значение на панели |
| `unknown` (state) | Нет интерпретируемого значения | Не считать безопасным состоянием |
| `unavailable` (state) | Нет данных/снимка, поле не наблюдалось, либо SIM2 отсутствует; у трекера также недопустимые координаты | Не принимать решение по нему |

Проверка давности выполняется примерно раз в 5 секунд. Порог 120 секунд — локальная политика, не гарантия SLA TECEL. События низкоприоритетных полей могут объединяться на срок 0,75 с. Связь с автомобилем и связь с облаком — разные вещи. Возвращение автомобиля онлайн не делает старые значения свежими: требуется новое наблюдение поля. `stale_field_count` в диагностике считает наблюдённые пути, а не число недоступных сущностей.

## 8. Примеры работы в HA (только чтение)

Во всех примерах `123` — условный идентификатор автомобиля. Замените на фактические entity_id из реестра. Примеры не включают отправку команд.

### 8.1. Панель с основными показаниями и временем получения

В режиме редактирования панели добавьте карточку «Сущности» или вставьте YAML карточки:

```yaml
type: entities
title: Автомобиль — последние данные
entities:
  - entity: sensor.rak_car_123_battery_voltage
  - type: attribute
    entity: sensor.rak_car_123_battery_voltage
    attribute: field_observed_at
    name: Получено в HA
  - type: attribute
    entity: sensor.rak_car_123_battery_voltage
    attribute: quality
    name: Качество данных
  - entity: sensor.rak_car_123_speed
  - entity: binary_sensor.rak_car_123_connection
  - entity: sensor.rak_car_123_gsm_level
  - entity: sensor.rak_car_123_last_device_exchange_time
```

### 8.2. Проверка пригодности для информационного уведомления

Вставьте шаблон в Инструменты разработчика → Шаблон. Он проверяет наличие числа, качество, давность получения поля и последнее состояние связи. Это дополнительный консервативный фильтр для уведомления, а не доказательство физической безопасности. Не используйте его для автозапуска, снятия с охраны или других управляющих действий.

```jinja
{% set e = 'sensor.rak_car_123_battery_voltage' %}
{% set c = 'binary_sensor.rak_car_123_connection' %}
{% set v = states(e) | float(none) %}
{% set t = as_timestamp(state_attr(e, 'field_observed_at'), none) %}
{% set ct = as_timestamp(state_attr(c, 'field_observed_at'), none) %}
{% set n = as_timestamp(now()) %}
{{ v is not none and t is not none and ct is not none
   and state_attr(e, 'quality') == 'unverified'
   and is_state(c, 'on') and state_attr(c, 'quality') == 'unverified'
   and 0 <= n - t < 120 and 0 <= n - ct < 120
   and v < 12.0 }}
```

12.0 В — пример пользовательского порога информационного уведомления, не универсальная диагностика батареи. Если данных нет или они старые, выражение возвращает false. Не подставляйте `float(0)` для неизвестных значений. Шаблон можно использовать в условии уведомления, не команды. В rc.6 признак `unverified` остаётся непроверенным даже при прохождении этого условия. При длительной стоянке фильтр сознательно не выдаёт уведомление по старому числу; старое число всё ещё видно на панели.

### 8.3. Отображение опционального датчика

Откройте список сущностей автомобиля. Если `sensor.rak_car_123_autolaunch_remaining` ещё нет, не создавайте его вручную с нулём: он появится только после подходящего значения от облака. Если найден, но выключен, включите. Для raw-полей сначала сравните показания с официальным приложением при обычной эксплуатации. Не запускайте машину только ради теста, если это небезопасно. Пока единица не подтверждена, не используйте арифметику времени/расстояния в автоматизациях.

## 9. RAK HA Integration и совместимость

RAK Car и RAK HA — отдельные интеграции и отдельные релизы. rc.6 не меняет RAK HA и не доказывает готовность его нового источника. До выпуска и проверки совместимого RAK HA не переводите существующие автоматизации на новые сущности автоматически. При разработке адаптера используйте привязку к реестру сущностей конкретного автомобиля, фактический `field_observed_at` и `quality`; исключайте stale/unknown/unavailable из актуальных условий. Не считайте поле `unverified` независимым доказательством безопасности. Для отображения можно передавать last-known с явным признаком качества. Протокол управления и разрешения не расширяются новыми датчиками.

## 10. Диагностика: почему датчик не появился

Скачайте диагностику через страницу записи RAK Car Integration (см. [инструкцию rc.6](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/docs/DIAGNOSTICS.md)). В JSON:

| Путь | Что проверить |
|---|---|
| `data.transport_connected`, `subscription_confirmed` | Есть ли транспорт и подписка |
| `data.received_events`, `reconnects` | Поступают ли события, есть ли переподключения |
| `data.vehicle_checks[].current_readings` | Сравнить cloud_value/published_value для напряжения, скорости, GNSS, RPM, GSM, время/качество/доступность |
| `data.vehicle_checks[].sim` | is_dual_sim, sim_2_is_plugged, sim2_entities_expected, уровни SIM и признаки числового баланса |
| `data.vehicle_checks[].optional_telemetry` | По суффиксу проверить path, usable, enabled_default, quality. usable — тип/значение подходит, не доказательство оборудования или включения сущности |
| `data.schema_evidence.field_inventory.paths` | Все наблюдённые пути и типы в пределах ограничений инвентаризации, не сырые значения |
| `data.schema_evidence.field_inventory.truncated` | Если true, инвентаризация достигла ограничения; отсутствие пути не доказывает его отсутствие в API |
| `data.event_journal` | События подключения, команды и известные переходы состояния |

Если `usable` false — не ждите появления нового rc.6 датчика до получения пригодного значения. Если true, проверьте реестр отключённых сущностей, выбранный автомобиль и наличие наблюдения поля. Для SIM2 проверьте именно оба флага. Если датчик доступен, но stale, это ожидаемо при стоянке. Если неизвестная единица или код не совпадает с приложением, не исправляйте значение догадкой: зафиксируйте версию HA/интеграции, суффикс, исходный путь, ожидаемое поведение и обезличенный пример. Перед отправкой диагностики просмотрите файл; не публикуйте сырые ответы авторизации, идентификаторы, SIM-номера, координаты и финансовые сведения.

## 11. Сверка и развитие справочника

Источник истины для данного документа — неизменяемый тег `v1.0.0-rc.6`: [основные определения](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/custom_components/rak_car/const.py), [дополнительные определения](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/custom_components/rak_car/optional_telemetry.py), [sensor.py](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/custom_components/rak_car/sensor.py), [state_model.py](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/custom_components/rak_car/state_model.py), [coordinator.py](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/custom_components/rak_car/coordinator.py), [diagnostics.py](https://github.com/kirik2606/RAK-Car-Integration/blob/v1.0.0-rc.6/custom_components/rak_car/diagnostics.py).

При каждом изменении датчиков обновляйте справочник и заметки о релизе: суффикс, исходное поле, тип, единица, преобразование, условие создания, default enabled, обработка null/unknown/stale, ограничения и пример использования. Сохраняйте entity_id/unique_id существующих сущностей либо документируйте миграцию. Для новой шкалы или enum сначала соберите фактическое подтверждение, затем добавьте регрессионный тест. Не выводите команды из имён флагов `possible_commands`. Не публикуйте стабильный релиз без проверки.

### Таймер автозапуска и программная нейтраль (2.0.5)

- `remote_start` отражает сессию автозапуска, а не физически работающий двигатель и не наличие команды. `engine_running` и `ignition` независимы. У StarLine без отдельного `r_start` сессия неизвестна, даже если статус двигателя известен.
- `program_neutral` — состояние программной нейтрали StarLine. Это не общий допуск к запуску; не определяет, требуется ли процедура конкретному автомобилю.
- `remote_start_remaining_seconds` — целые секунды, если существующий запрос StarLine вернул поддерживаемое поле `r_start_timer` для того же автомобиля. `field_observed_at` — время получения ответа; `vehicle_measured_at` здесь не заполняется. Точная частота обновления зависит от обычного запроса, один на аккаунт не чаще чем раз в 10 минут. Повторы не обновляют отметку времени.
- `remote_start_remaining_minutes` — приблизительные целые минуты Pandora с отдельным временем поля. Для Призрака нормализация включается **только для подтверждённой конкретной машины** в настройках интеграции → «Призрак: подтверждённые минуты автозапуска». Не включай до проверки сырого датчика `autolaunch_remaining` обычным сравнением показаний; это только отображение, не доказательство сессии и не разрешение команды.
- `remote_start_until` — плановое окончание активного автозапуска ZONT (timestamp), не измерение и не доказательство остановки. Не подменяет состояние сессии при истечении.
- Параметры готовности остаются необязательными: исходные коды Призрака не переименовываются в «готов/запрещён» без подтверждения семантики. Существующие кнопки и права доступа не изменены.
