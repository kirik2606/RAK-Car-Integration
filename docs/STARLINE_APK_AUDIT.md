# StarLine mobile APK 3.9.2692 audit

Observed mobile host prod-mobapp.starline.ru and SLID authorization, v3 products/data/abilities/controls, settings, comfort options and v2 async command status. APK is a static reference; mobile authentication for RAK is not authorized or verified. Keep developer.starline.ru and existing registered application identity. Do not copy vendor credentials. Official reference: https://developer.starline.ru/spec/openapi.json .

Use the documented v3 device data read for CAN mileage and both fuel units, preserve provider timestamps, validate device identity, and retain bounded account-wide rotation (10 minutes). Legacy cached OBD read on missing v3 OBD shape; auth/rate limits respected. DVR on/off only if dvr advertised by owned vehicle controls; existing command identity validation and one-attempt semantics remain. No guessed stop-search, security bypass, custom/flex actions, comfort setting writes or mobile host switching. No live vehicle verification.
