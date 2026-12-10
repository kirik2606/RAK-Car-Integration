# Архитектура

Автомобиль ↔ внешний облачный сервис ↔ RAK Car Integration (`rak_car`) ↔ сущности HA ↔ RAK HA Integration (`rak_ha`) ↔ Android.

Две интеграции, два репозитория и независимые release cycles. В этом репозитории один устанавливаемый пакет. Целевая структура: transport (HTTP/SignalR), session supervisor, device store & validation, publish coordinator, HA entity platforms, command broker, diagnostics. Lifecycle config entry управляет всеми ресурсами; сеть не блокирует HA. Разные времена: transport received, field observed, HA published, provider measured (только если подтверждено). Cache и published state не тождественны. Сущности остаются публичным контрактом HA; RAK HA использует registry-validated binding и отдельный адаптер. Не связывать транспорт с Android/API. Не отправлять команды в фоне при восстановлении. Дизайн ещё не реализован.
