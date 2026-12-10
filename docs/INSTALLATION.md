# Установка (план первого релиза)

Стабильного релиза нет. После прохождения release gate: HA 2026.12.0 → Settings → Marketplace → Custom repositories → https://github.com/kirik2606/RAK-Car-Integration → Integration → RAK Car Integration → Download → перезапуск, если требуется. Settings → Devices & services → Add integration → RAK Car Integration → учётные данные собственного облачного аккаунта.

Установка по URL не равна включению в общий каталог. HACS не нужен на HA с встроенным Marketplace; старые версии не заявлены. До миграции прочитайте [MIGRATION.md](MIGRATION.md). Не устанавливайте одновременно два активных клиента для одного аккаунта/авто, пока совместимость не доказана.

Ручная установка: будущий release asset `rak_car.zip` содержит файлы компонента в корне архива для Marketplace. Для ручной установки распаковать именно в `custom_components/rak_car/`, проверить SHA-256, перезапустить. Использовать только опубликованные релизы. Установка UI ещё не испытана.
