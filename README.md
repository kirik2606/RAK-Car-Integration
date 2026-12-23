# RAK Car Integration

<img src="custom_components/rak_car/brand/icon.png" alt="RAK" width="96">

Независимая пользовательская интеграция Home Assistant для автомобильной телеметрии и разрешённых владельцем команд через облачный сервис. Часть экосистемы RAK; устанавливается отдельно от [RAK HA Integration](https://github.com/kirik2606/RAK-HA-Integration).

**Стабильная версия: 2.0.13.** [Скачать rak_car.zip](https://github.com/kirik2606/RAK-Car-Integration/releases/download/v2.0.13/rak_car.zip) · [Описание выпуска и контрольная сумма](https://github.com/kirik2606/RAK-Car-Integration/releases/tag/v2.0.13) · [Последний стабильный выпуск](https://github.com/kirik2606/RAK-Car-Integration/releases/latest) · [Инструкция по установке](docs/INSTALLATION.md).

Через Home Assistant обновляйте в порядке: [RAK Car 2.0.13](https://github.com/kirik2606/RAK-Car-Integration/releases/tag/v2.0.13), если это ваш источник → [RAK HA Integration 2.0.13](https://github.com/kirik2606/RAK-HA-Integration/releases/tag/v2.0.13) → [Android 5.4.20](https://github.com/kirik2606/RAK-HA/releases/tag/v5.4.20). Для прямого подключения или SMS интеграции Home Assistant не нужны.

Проект неофициальный, независимый и не связан с производителями оборудования, операторами облачного сервиса или Home Assistant. Не использует их товарные знаки как собственный бренд. Интерфейс облака не считается публичным гарантированным API; доступность и поведение зависят от поставщика. Используйте только свою учётную запись и разрешённые функции.

## Обратная связь

[Сообщить об ошибке или предложить улучшение на GitHub](https://github.com/kirik2606/RAK-Car-Integration/issues). Без аккаунта можно попробовать [форму отзывов](https://rak-feedback.kirik19942606.workers.dev/?project=RAK-Car-Integration); если она не открывается, используйте GitHub Issues. Обращения из формы тоже публичны. Не публикуйте пароли, токены, QR, VIN, координаты, номера телефонов или полные файлы диагностики. О проблемах безопасности см. [SECURITY.md](SECURITY.md).

## Возможности

- Источники: Tecel (Призрак), Pandora, StarLine и ZONT. Способ получения данных зависит от провайдера: события облака или периодический опрос. Набор датчиков/команд, интервал обновления и доступность GPS зависят от автомобиля и прав.
- Датчики, GPS, доступные автомобилю кнопки, диагностика транспорта и качества данных.
- Безопасная обработка неизвестных состояний, разрывов связи и неопределённых результатов команд.
- Создание, редактирование и удаление пользовательских числовых датчиков по шаблонам Jinja2 в настройках интеграции.
- Через отдельный шлюз RAK HA Integration телефон получает разрешённые для выбранного автомобиля данные и действия.

## Документация

[Установка](docs/INSTALLATION.md) · [Миграция](docs/MIGRATION.md) · [Совместимость](docs/COMPATIBILITY.md) · [Архитектура](docs/ARCHITECTURE.md) · [Исторический план](ROADMAP.md) · [Тестирование](docs/TESTING.md) · [Безопасность](SECURITY.md) · [Конфиденциальность](PRIVACY.md).

Установка: Settings → Marketplace → пользовательский репозиторий `https://github.com/kirik2606/RAK-Car-Integration`, тип Integration. [Релизы](https://github.com/kirik2606/RAK-Car-Integration/releases). Общий каталог — отдельное одобрение, не обещается автоматически.

## Лицензия

MIT: [LICENSE](LICENSE). Сохранены авторство и уведомление исходного кода; исходная ревизия `a72911264ada094f91f28c802f7dfb3263a0023c`. Графика RAK используется с разрешения правообладателя и не означает разрешения на использование чужих товарных знаков. Исходная история сохранена.
