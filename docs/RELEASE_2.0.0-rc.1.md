# RAK Car Integration 2.0.0-rc.1 — development candidate

**Status: development branch, not a published release.** Real provider authentication,
telemetry and physical command results have not been independently tested.
No real cloud credentials, vehicles or commands are used in automated tests.

## Scope

- One integration domain `rak_car`, four provider choices in the HA config flow.
- Prizrak (TEC): existing client and existing commands.
- StarLine: documented developer application keys, StarLine ID, server-selected CAPTCHA
  and SMS challenge. The CAPTCHA link opens the identity server in a browser.
  SLID/SLNet session is persisted; password, App Secret and one-time codes are not.
  Cloud polling at 300 seconds, at most one OBD request per account per 600 seconds.
  Shared cars are read-only pending verification of delegated permissions.
- Pandora / PanDECT: community Python library `pandora-cas==0.0.16`; username/password,
  cloud WebSocket updates and conditional autostart support. No official browser-based
  authorization or MFA flow has been verified; unsupported authentication challenges
  must fail rather than be bypassed. The implementation is unofficial.
- ZONT: documented API token or password-to-token exchange; contact email required by
  the API as X-ZONT-Client. v3 catalog plus documented v1 vehicle states; polling every
  300 seconds. Only ZTC devices are imported. The v1 command API can return success
  even if delivery failed; RAK reports unknown outcome, never retries automatically.
- Shared entity suffixes for comparable readings; liters and percentages are separate.
  New provider IDs are namespaced by provider and account; unsupported readings are
  omitted until observed. Individual doors are not inferred from a single common signal.
  Extra data and capabilities vary by model and configuration.

## Native authorization references

- StarLine: https://starline.ru/open-api/ and https://my.starline.ru/developer
- ZONT: https://zont-online.ru/api/docs/ and https://zont-online.ru/api/widget/v3/
- Pandora community API: https://github.com/alryaz/python-pandora-cas
- StarLine device model library: https://github.com/Anonym-tsk/starline

The project remains independent and unofficial. Do not copy tokens or passwords into
issues or CI. Open only links issued by the provider, enter challenge codes into HA,
and never circumvent an access denial.

## Limits and release gate

- Real sign-in, actual account challenge variations and cloud responses remain unverified
  for new providers; StarLine CAPTCHA HTTPS link must be verified with a real challenge.
- ZONT battery voltage is projected from the documented ztc_state history, when
  available on the vehicle, with its source timestamp and a bounded query window.
  Moving GPS and further vehicle telemetry remain unverified; stationary coordinates
  are not substituted for vehicle location.
- No universal physical command confirmation or Android / RAK HA contract claim.
  Existing explicit provider command acknowledgements are not physical confirmation.
- Do not use autostart in an enclosed space. Physical commands require separate,
  controlled owner testing. Read-only validation should precede command testing.
- Existing setup can be removed and re-added (owner accepted the break); do not delete
  any HA configuration automatically. Make a backup; new account/device IDs can change
  entity references and history. Reconfigure dashboard and RAK HA bindings manually.
- Release only after offline tests, real HA load, dependency/package and validation
  checks, owner approval, and explicit documentation of live-test limitations.

