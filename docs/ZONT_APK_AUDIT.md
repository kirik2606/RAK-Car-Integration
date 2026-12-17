# ZONT 25.4.10 APK and public API audit

Source: uploaded ZONT+25.4.10.apk, assets/www/app-main-81353e.js. Static review only. Public documentation: https://zont-online.ru/api/docs/.

The original UI checks firmware_version[1] >= 236 for delay and >= 241 with both engine and webasto configured for separate interactions. Delay uses time=60 * selected minutes (fallback five minutes); API describes seconds to which the run is extended. RAK uses a conservative fixed 300 seconds, only when remaining time is below that, with an explicit active engine session and firmware evidence. Combined normal start uses state=enabled, engine-only uses engine; combined action offered only on idle compatible vehicles. Siren bool port is explicitly documented; distinct from alarm/guard. HTTP ok is not vehicle acknowledgment; keep the existing post-command observation.

Comet uses WebSocket subprotocol zont-comet, JSON array frames, event fields device_id/port.name/port.value, _comet_session and _comet_session_expired. Browser session authentication is not yet verified with third-party X-ZONT-Token; do not activate or emulate original-app credentials. Retain HTTP. Custom commands documented at send_custom_command with device_id/command_id from device custom_controls; not yet exposed, requires device-scoped dynamic capability and explicit permission design.
