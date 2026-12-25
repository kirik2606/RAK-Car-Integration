# Установка и обновление RAK Car Integration

Для установки выбирайте **последний стабильный выпуск**, не ветку разработки, Source code или Pre-release. Минимальная версия Home Assistant, объявленная в `hacs.json`, — 2026.12.0. Сделайте резервную копию HA до обновления.

Через Home Assistant обновляйте в порядке: [RAK Car Integration](https://github.com/kirik2606/RAK-Car-Integration/releases/latest), если это ваш источник → [RAK HA Integration](https://github.com/kirik2606/RAK-HA-Integration/releases/latest) → [RAK HA для Android](https://github.com/kirik2606/RAK-HA/releases/latest). Для прямого подключения или SMS интеграции Home Assistant не нужны.

1. В HA откройте Настройки → Marketplace → добавление по ссылке (Add from link). Укажите `https://github.com/kirik2606/RAK-Car-Integration`, при необходимости выберите тип «Интеграция». Если Marketplace попросит, подключите GitHub по его инструкции. Проект не обязан входить в общий каталог. Если добавить или установить его по ссылке не получилось, используйте ручную установку ниже. [Инструкция Marketplace](https://www.home-assistant.io/integrations/marketplace/#custom-repositories).
2. Выберите стабильный выпуск, установите и перезапустите Home Assistant штатным способом. Настройки → Устройства и службы → Добавить интеграцию → **RAK Car Integration**. Выберите провайдера и введите данные только своей учётной записи.
3. Проверьте телеметрию выбранной машины в HA. Команды, таймер и геолокация зависят от поставщика, модели и прав. Для одного авто не запускайте параллельно старый и новый облачные клиенты без плана [миграции](MIGRATION.md).

**Вручную:** на [странице стабильного выпуска](https://github.com/kirik2606/RAK-Car-Integration/releases/latest) скачайте `rak_car.zip` и `rak_car.zip.sha256`. Сверьте SHA-256. В этом ZIP файл `manifest.json` лежит **в корне**: распакуйте содержимое **в** `config/custom_components/rak_car/` (внутри должен получиться ровно один `rak_car/manifest.json`). Перезапустите HA, добавьте интеграцию через «Устройства и службы», как описано в шаге 2, и проверьте телеметрию по шагу 3.

[Диагностика](DIAGNOSTICS.md) · [Совместимость](COMPATIBILITY.md) · [Конфиденциальность](../PRIVACY.md).
