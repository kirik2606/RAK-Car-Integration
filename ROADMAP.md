# ROADMAP — RAK Car Integration 1.0.0

Первоначальный полный план. Решение владельца от 11.12.2026: заморозить rc.6 и выпустить самостоятельный RAK Car 1.0.0 после повторного CI и подтверждённой владельцем ручной проверки. Незакрытые пункты сохраняются как технический долг / будущая проверка, а не отмечаются выполненными. Связка с RAK HA, полная миграция и расширенные измерения не заявляются подтверждёнными. См. [release evidence](release_evidence.json) и [заметки о выпуске](docs/RELEASE_1.0.0.md).

## 0. Foundation
- [x] Сохранить историю и MIT; зафиксировать исходную ревизию.
- [x] Утвердить раздельные интеграции `rak_car` / `rak_ha`, бренд, независимый статус.
- [x] Оформить план, правила агента, аудит, архитектуру, миграцию, тестирование и политику релизов.
- [ ] Проверить механический перенос в новый домен, убрать устаревшие ссылки и артефакты, проверить лицензию всех ресурсов.
- [ ] Настроить CI (lint, compile, unit/integration, hassfest, Marketplace/HACS validation), pinned dependency/runtime, reproducible test fixture, сборку и release workflow.

## 1. Cloud transport
- [ ] Перейти на async HTTP HA session, reuse, timeouts; отличать invalid auth, сеть, version error, 429/5xx, reauth; не логировать секреты.
- [ ] Проверить срок токена по реальным ответам, обновлять без гонок, не сбрасывать валидный токен при обычном 404.
- [ ] Реализовать SignalR framing, несколько records в одном сообщении, handshake + последующие records, completion/error/close, robust parsing и пределы размеров.
- [ ] Подтверждать GetDevices/WatchDevice; ограниченные таймауты discovery, reconnect, повторная подписка и динамическое обнаружение.
- [ ] Разделить heartbeat транспорта и редкие данные автомобиля; сбрасывать таймеры на новую сессию; убрать принудительный reconnect только из-за 120 секунд тишины, если не доказано нарушение подписки.
- [ ] Backoff+jitter, Retry-After, сброс после устойчивой сессии, отсутствие гонок 409/delete, fresh connection generation; один supervised loop.
- [ ] Initial setup/retry/reauth, корректный unload/reload, multi-entry services, cleanup pending calls и задач при disconnect/cancel.

## 2. Real-time
- [ ] Убрать глобальное окно 30 секунд; важные поля (связь, движение, охрана, двери, тревога, зажигание, rpm) публиковать без искусственного ожидания.
- [ ] Некритичные обновления ограниченно объединять до 1 сек. с trailing flush; отдельные очереди по авто; не терять критичные переходы; не обновлять весь набор без необходимости.
- [ ] Измерить задержки receive→HA state machine (p95 ≤100 мс важных событий, обычных ≤1 сек. в контролируемой нагрузке; p99 и max публиковать отдельно), частоту событий, Recorder, память, CPU. Не обещать время доставки GSM.

## 3. Telemetry
- [ ] Schema-aware merge partial fields (вложенные GPS и т.п.), null/unknown semantics, snapshots без общего mutable cache, порядок/дубликаты по подтверждённой схеме.
- [ ] Native units, корректные классы датчиков, диапазоны, enum mapping; не угадывать неподдерживаемые поля; проверить все 41 исходное поле, GPS tracker и четыре кнопки.
- [ ] unknown/unavailable вместо false/off для отсутствующих значений; различать доступность транспорта, подписки и автомобиля; помечать stale и сохранять last-known отдельно.
- [ ] Per-field observed_at, source timestamp только при подтверждённой семантике, не освежать нетронутые поля; доступность кнопок и telemetry quality.

## 4. Commands
- [ ] Проверять capabilities / possible_commands и фиксированный allowlist; запрет неожиданных команд.
- [ ] Сериализация конфликтующих команд на автомобиль, bounded timeout, немедленный fail/unknown при disconnect/cancel; не повторять автоматически.
- [ ] Различать not_sent / rejected / accepted / outcome_unknown / observed_state; проверять ошибки внутри результата, не считать completion физическим выполнением.
- [ ] Согласовать сквозной deadline с RAK HA (сейчас его outer timeout 10s; исходный send+response до 15s). Учитывать ledger/HA; не сокращать таймауты наугад.
- [ ] Диагностика команд и задержек без секретов; отдельный безопасный тест, никаких физических действий из CI.

## 5. Migration & RAK HA
- [ ] Определить контракт нового provider: domain, registry binding, source ID, suffixes, availability, timestamps, quality и commands.
- [ ] В отдельном PR к RAK HA добавить новый источник без ослабления существующей привязки и авторизации; проверить Android API и сценарии; не изменять wire без версионирования.
- [ ] Проверить отдельную установку, переход с прежнего домена, сохранение/переназначение entity_id, карточек, history, automation, привязки RAK HA и откат. Не обещать автоматический перенос registry/history.
- [ ] Остановить старый клиент перед активацией нового для того же авто; не включать автоматические команды без явного выбора.

## 6. Diagnostics / release
- [ ] Redacted diagnostics: connection state, last message, last per-device event, per-field age, reconnects, dropped records, ack/observed latency, failures, version; не выводить raw data.
- [ ] Пройти весь docs/TESTING.md, проверить упаковку, безопасность, стабильность, docs, переводы RU/EN, release metadata, иконку и Marketplace UI.
- [ ] При разрешении владельца выполнить read-only проверку в рабочем окружении; физические команды — отдельный согласованный безопасный сценарий. Зафиксировать реальные ограничения.
- [ ] Владелец одобрил выпуск; все блокирующие пункты закрыты с evidence; version 1.0.0, tag v1.0.0, GitHub Release, ZIP, checksum, release notes, установка и обновление через собственный URL.
- [ ] Отдельно подать в общий каталог только после проверки требований, если владелец решит.
