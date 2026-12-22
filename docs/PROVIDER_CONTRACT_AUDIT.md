# Проверка контрактов поставщиков

StarLine: https://developer.starline.ru/ (полная схема интерактивного портала не доступна для чтения); пример user_info с device controls и ts_activity: https://github.com/home-assistant/core/issues/108146 ; современные форматы отдельных команд: https://github.com/HuaweiDonor/zepp-starline и https://github.com/sfominx/starline ; Home Assistant Core StarLine binary_sensor.py (run = ignition, r_start = remote start) и switch.py (ign = engine control). Независимые реализации не заменяют официальную спецификацию. Сохранены v2/user/{id}/user_info и v1/device/{id}/set_param. Приоритет общей команды arm/ign, иначе явно заявленная отдельная команда с value=1; неизвестные/отсутствующие controls не дают права на команду. Shared read-only. Activity freshness — консервативная проверка времени активности, не время измерения поля. OBD только при функции obd_params.

ZONT: https://zont-online.ru/api/docs/ ; https://my.zont.online/api ; admin@zont.online — официальный контакт API. set_io_port guard-state enabled/disabled, auto-ignition state engine/disabled; ok не подтверждает доставку. Проверенный формат сохранён.

Pandora: https://github.com/alryaz/python-pandora-cas/tree/v0.0.16 ; enums.CommandID: 1/2/4/8; токен и login через community client. Публичный официальный контракт не найден; apps@alarmtrade.ru (поддержка Pandora Connect). TEC: https://tecel.ru/support/use/docs/ ; https://github.com/dsultanr/prizrak-ha-integration ; support@tecel.ru (поддержка). Публичная схема SignalR не подтверждена. Не менять неподтверждённые форматы. Официальный запрос поддержки не отправлялся.

Все проверки офлайн, без реального аккаунта и физических команд. Полное официальное соответствие не подтверждено; все подключения экспериментальные.
