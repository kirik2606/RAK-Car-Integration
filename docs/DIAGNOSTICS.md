# Скачать диагностику RAK Car Integration

В Home Assistant откройте Настройки → Устройства и службы → RAK Car Integration → меню ⋮ записи интеграции → Скачать диагностику (Download diagnostics). Сохраните JSON и передайте его разработчику после просмотра. В нём есть последние 400 событий с временем UTC, этапы авторизации, HTTP-коды, подписка, переподключения, типы известных полей, агрегированные счётчики и результаты попыток команд (accepted/rejected/unknown, не физическое подтверждение). Журнал хранится в памяти и сбрасывается при перезагрузке интеграции. Не включайте debug у HTTP/WS библиотек: они могут раскрыть URL авторизации. Если запись не загрузилась и диагностика недоступна, откройте Настройки → Система → Журналы, найдите сообщения custom_components.rak_car и передайте только очищенный фрагмент. Не присылайте пароль, токены, полные URL, номера, координаты, сырые payload или полные логи HA. Не повторяйте команду с неизвестным результатом; сперва проверьте фактическое состояние автомобиля. Проверка реального автомобиля не выполнена в CI.

RC2: vehicle_checks содержит только текущие напряжение, скорость автомобиля, GPS-скорость, RPM, время получения и причины доступности команд; координаты и идентификаторы не экспортируются. Не принимайте server_authorization_required за подтверждение прав или исполнения.

RC3: command_acknowledged_unverified означает нормальный ответ RPC без доказательства принятия команды автомобилем. command_response_shapes содержит ограниченную структуру последнего ответа по каждой команде; state_transition показывает известные изменения охраны, замка, зажигания и связи. Не включайте сырые логи.

RC4: field_inventory показывает пути, типы и частоту появления полей обычных ответов, а не сырые payload; данные второй SIM пока не подтверждены. GSM cloud_value — исходная шкала, published_value — проценты. stale/last_known означает последнее известное значение, не условие безопасности. Проверяйте имена полей перед отправкой.

RC5: SIM flags, active slot, raw per-SIM signal levels and balance-presence booleans; never log SIM numbers, ICC, IMSI or balances. Optional SIM2 sensors require is_dual_sim and sim_2_is_plugged to both be true.

RC6: optional_telemetry records candidate field path, usability, default enablement and quality; no additional raw values. Known placeholders/nulls suppress discovery; unknown units stay raw.
