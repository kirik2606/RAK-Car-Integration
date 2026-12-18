# Changelog

## 2.0.3

- Tecel: датчик работы двигателя учитывает корректные обороты при неоднозначном состоянии зажигания. Сохраняет время исходного наблюдения.

## 2.0.2

- Tecel: отдельное наблюдение работы двигателя из подтверждённых состояний EngineStarted / EngineOffNoKey / EngineOff, без подстановки RPM.
- Сохраняется полное окно наблюдения после команды, даже при раннем частичном обновлении; исходная экономичная подписка восстанавливается без повторной команды.


## 2.0.1-rc.14

- StarLine: asynchronous command POST and bounded GET polling by validated device, type, value and command ID. Never resend on timeout or adopt another running command. Pandora push and wakeup retained.

## 2.0.1-rc.13

- StarLine: catalog availability follows owned device state capability, not configured controls flag; parse object and list formats. Pandora: preserve upstream per-field sample timestamps and reject stale/unknown state for commands. Existing RC12 wakeup preserved.

## 2.0.1-rc.12

- Pandora wakeup on connection/recovery with per-device cooldown; preserve observed online state.

## 2.0.1 (stable candidate)

- Восстановление потока Pandora при переходе автомобиля из offline в online.
- Получение полного списка доступных кнопок StarLine через документированный `ctrls_library`; открытие багажника появляется только если команда `disarm_trunk` объявлена устройством.
- Кэш каталога StarLine на 6 часов; соблюдение ограничений сервиса и fallback к `user_info.controls`.

## Unreleased · stable 2.0.1 candidate

- Reconnect Pandora's cloud stream when the device transitions from offline to online, so the first fresh vehicle state is observed without requiring a second client restart.
- Read StarLine's documented `ctrls_library` once per device per six hours; expose only model-supported commands, including trunk security release when advertised. Fall back to the existing `user_info.controls` list if the catalog is unavailable and respect 429/auth failures.

## 2.0.1-rc.11 — дополнительные действия

- Дополнительные кнопки обнаруживаются по возможностям устройства: продление активного автозапуска, багажник, поиск и подогреватель. Неподтверждённые команды не добавляются; поиск может быть кратким звуковым сигналом. Продление в HA не зависит от состояния доступности кнопки, но отправка блокируется при неактивном или устаревшем автозапуске. ZONT: отдельный режим подогревателя без остановки двигателя. Реальные автомобили не испытывались.

## 2.0.0

- Стабильный выпуск на базе RC7, без изменения механизмов управления; добавлена ссылка на форму обратной связи.

## 2.0.0-rc.7 — личные ключи StarLine

- Возвращена форма App ID / App Secret собственного приложения StarLine для первичного подключения и повторной авторизации. Общие ключи StarLine исключены из ZIP, сессии сохранены. ZONT без изменений.

## 2.0.0-rc.6 — общая конфигурация StarLine и ZONT

- Вход только по логину и паролю, CAPTCHA/SMS StarLine по запросу. Служебные данные RAK подставляются в распространяемый ZIP из GitHub Actions Secrets; не попадают в git. Существующие записи и токены сохраняются. Без конфигурации новые подключения не выполняются. Pandora и TEC без изменений.

## 2.0.0-rc.5 — проверка возможностей StarLine

- Команды выбираются по controls конкретного собственного устройства: arm/ign либо отдельные arm_start/arm_stop и ign_start/ign_stop. Нет автоматического повторения или запасного POST. При отсутствии возможностей управление недоступно.
- Проверка времени активности перед командами, отдельное состояние remote_start, OBD только при заявленной поддержке, исключение дублирования shared/owned. Не выдаём remote_start за физическую работу двигателя.

## 2.0.0-rc.4 — исправление StarLine Open API

- Исправлен SLID login: токен приложения в заголовке `token`, а не в URL; канонические пути StarLine ID без завершающего слеша. Обработка документированного ответа `Need confirmation` и CAPTCHA. Проверки синтетического HTTP-контракта.
- Собственные App ID/Secret, экспериментальный статус, запрет повторной отправки команд и остальные провайдеры без изменений. Реальный аккаунт не испытывался.

## 2.0.0-rc.3 — экспериментальный предрелиз

- Все прямые подключения явно помечены экспериментальными в форме настройки. Механизмы авторизации, телеметрии и команд сохранены из RC2.
- StarLine: сохраняется Open API с ключами разработчика; второй способ входа исключён из этого выпуска по решению владельца.
- Независимая интеграция; реальные автомобили в CI не испытываются.

## 1.1.0

- Добавлено меню пользовательских вычисляемых датчиков: создание, редактирование и удаление.
- Числовые шаблоны Home Assistant Jinja2, автоматический пересчёт, единицы и иконки, привязка к автомобилю.
- Сохранение настроек и идентификатора сущности, обработка недоступных значений и очистка реестра при удалении.
- Добавлен сценарий проверки в реальном HA Core с синтетическими данными.

## 1.0.0

- Первый самостоятельный стабильный выпуск на базе проверенного владельцем rc.6.
