# Установка и обновление RAK Car Integration

Для установки выбирайте **последний стабильный выпуск**, не ветку разработки, Source code или Pre-release. Минимальная версия Home Assistant, объявленная в `hacs.json`, — 2026.12.0. Сделайте резервную копию HA до обновления.

Через Home Assistant обновляйте в порядке: [RAK Car 2.0.11](https://github.com/kirik2606/RAK-Car-Integration/releases/tag/v2.0.11), если это ваш источник → [RAK HA Integration 2.0.13](https://github.com/kirik2606/RAK-HA-Integration/releases/tag/v2.0.13) → [Android 5.4.18](https://github.com/kirik2606/RAK-HA/releases/tag/v5.4.18). Для прямого подключения или SMS интеграции Home Assistant не нужны.

1. В Marketplace Home Assistant (или HACS, если он у вас настроен) добавьте как пользовательский репозиторий интеграций `https://github.com/kirik2606/RAK-Car-Integration`. Если установка через каталог недоступна, используйте ручной способ ниже. Присутствие в общем каталоге не предполагается.
2. Выберите стабильный выпуск, установите и перезапустите Home Assistant штатным способом. Настройки → Устройства и службы → Добавить интеграцию → **RAK Car Integration**. Выберите провайдера и введите данные только своей учётной записи.
3. Проверьте телеметрию выбранной машины в HA. Команды, таймер и геолокация зависят от поставщика, модели и прав. Для одного авто не запускайте параллельно старый и новый облачные клиенты без плана [миграции](MIGRATION.md).

**Вручную:** на [странице стабильного выпуска](https://github.com/kirik2606/RAK-Car-Integration/releases/latest) скачайте `rak_car.zip` и `rak_car.zip.sha256`. Сверьте SHA-256. В этом ZIP файл `manifest.json` лежит **в корне**: распакуйте содержимое **в** `config/custom_components/rak_car/` (внутри должен получиться ровно один `rak_car/manifest.json`). Перезапустите HA и продолжайте с шага 2.

[Диагностика](DIAGNOSTICS.md) · [Совместимость](COMPATIBILITY.md) · [Конфиденциальность](../PRIVACY.md).
