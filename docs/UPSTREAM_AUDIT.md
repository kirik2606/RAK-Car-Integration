# Аудит исходного клиента

База: a72911264ada094f91f28c802f7dfb3263a0023c; исходная версия 1.0.3. Статический анализ, не измерения реального облака и не результаты автомобильных испытаний.

| Дефект | Последствие | Исправление |
| --- | --- | --- |
| coordinator: глобальный интервал публикации 30s без trailing flush | HA state machine, сценарии и RAK HA задерживаются, последнее событие может потеряться | Немедленные критические события, гарантированный flush |
| client: одно JSON сообщение на WS frame; handshake отбрасывает дополнительные records | Потеря событий/completion | Полный parser SignalR |
| client: ping 15s, health 10s, silence 60s, no EventObject 120s | Ложные reconnect при стоящем авто; таймеры переносятся между сессиями | Раздельные health/subscribe и generation |
| client: initial auth failure возвращает из run; discovery setup до 90s | HA остаётся без устройств и восстановления | Retry/reauth/discovery lifecycle |
| client: 5–60s reconnect, 409 delete task, sync requests executor, 12h token assumption | Гонки, лишние сессии, непрозрачный auth | Async session, bounded backoff+jitter и проверка expiry |
| client: dict.update для partial state | Потеря nested fields; stale values | Schema-aware merge и field age |
| binary_sensor: неизвестное -> false; available по cache | Ложные закрытые двери/двигатель off, stale данные выглядят доступными | Tri-state, availability и freshness |
| sensor: старый unit attr | HA может не публиковать единицу | native_unit_of_measurement и тесты |
| button: completion без верхнеуровневой ошибки -> success | Не доказывает принятие/результат автомобиля; доступность неверна | Structured outcome, supported capabilities, no retry |
| command: send 5s + ack 10s; outer RAK HA 10s | Unknown при обработке | Согласованный deadline |
| auth/negotiate full debug payload | Возможная утечка токенов | Redaction |
| setup/unload/reconnect: глобальная регистрация, pending tasks | Multi-entry и cleanup ошибки | Entry-owned lifecycle |
| dependency: websockets>=12 и additional_headers | Возможная несовместимость версии библиотеки | Проверить HA runtime, API и зависимости |
| tracked pycache | Неповторяемые артефакты | Убрать из дерева, ignore |
 
Внешний endpoint, допустимые enum, semantics null/partial updates, timestamps, серверные ошибки, интервалы событий и supported commands надо подтверждать на обезличенных фикстурах или разрешённом аккаунте. Не выдавать догадки за спецификацию.
