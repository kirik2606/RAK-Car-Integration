# Tecel service contract — provider guidance, 2026-12-16

Status: technical guidance communicated by the provider to the project owner. This is not a complete API specification, a claim of partnership, a production validation result or authorization to bypass access restrictions. The original correspondence and personal details are not reproduced here.

## Confirmed for the next release candidate

- Passport base: `https://services.tecel.ru/prod/passport` (instead of Monitoring's `/passport`).
- Resource hub base: `https://services.tecel.ru/prod/das` (instead of Monitoring's `/api/Control`); use SignalR.
- Numeric `Type`: Android **2695318341** (Java long), Home Assistant **23752416**. Never reuse the old Monitoring identity, vary Type on refusal, or use another client's Type.
- Optional `ClientData`: `AppName` (own application name), `AppVersion` (actual installed build), `UniqueId` (random persistent installation identifier, not account/vehicle/hardware ID), `OsVersion` (actual OS name and version). No impersonation of Monitoring Web or a Windows browser. Do not send installation identifiers in logs or diagnostics. Do not rotate on refusal. Omit undocumented optional metadata unless required by confirmed contract.
- Provider recommends the official SignalR library: https://learn.microsoft.com/en-us/aspnet/core/signalr/java-client?view=aspnetcore-11.0
- Persistent background connections can increase vehicle battery drain and SIM data use. Do not introduce increased polling, always-on Android connection, unbounded parallel sessions or automatic command retries. The narrowly scoped exception for a manual/command wake is documented below (2026-12-24).

## Unconfirmed — verify rather than infer

- Full Passport paths (candidate suffixes `/api` and `/version_data`), need for version discovery and legacy `x-vtoken` fields, token form/lifetime, header/query authorization on the hub; keep old observed behavior explicitly provisional, not an official contract.
- SignalR methods and payloads: GetDevices, WatchDevice, EventObject, four existing control commands, GetEvents2 (Android history), response/result/error semantics, field types/units, partial updates, limits, and subscription teardown.
- Whether energy cost is caused by the hub session, subscription or requests to the vehicle; recommended HA continuous monitoring or economical alternative, safe frequency and concurrency. Keep existing HA push behavior for controlled testing only; no increased load or change of automation semantics without clarification.
- Ask provider for Python SignalR recommendation; the Java recommendation is not evidence that a Microsoft Python client exists.

## Release gates

Work from published releases, not stale default branches. No stable release or merge to main during this pilot. The next candidate is an immutable prerelease with distinct tag/version; subsequent corrections use a new RC, never overwrite a published asset. Keep other providers, SMS, registry/device/profile identities, credentials, signing and existing HA wire contract unchanged. Preserve TLS/hostname validation, no redirect/downgrade, 401/403/429 distinctions and Retry-After, bounded cancellation, one command attempt only; acknowledgement is not proof of physical execution. Do not erase policy refusal or rotate identifiers to reconnect. Use offline synthetic fixtures and existing full CI gates before publication; only owner performs explicitly authorized live tests, preferably read-only first. Record actual test evidence and remaining unknowns; no stable until provider clarification, owner testing and separate approval.

RAK HA Integration (gateway) has no direct Tecel connection. No code change or compatibility expansion there unless a later confirmed semantic change requires it.

## Home Assistant implementation plan

Base: v2.0.0 (not main 1.1.0). First review candidate: 2.0.1-rc.1. The branch's publication workflow creates an immutable GitHub prerelease only after all package and exact-HA-Core synthetic tests pass. `client.py`: new service bases and Type; use actual manifest version and runtime OS, persistent random UUID stored once per HA installation via Home Assistant Store, shared by validation and setup. Remove Monitoring identity from ClientData and HTTP agent. Keep Passport-specific fields provisional pending clarification. Do not change internal provider key `prizrak` or entity IDs. Retain existing async Python transport until provider recommends an alternative; no new dependencies without review. Preserve cloud-push and bounded reconnect, no higher frequency; test config flow, reauth, unload, multiple entries, status handling, telemetry and all other providers. Add HA Core, HACS, hassfest, configured ZIP and SHA-256 checks; no changes to gateway contract. Verify warning on ongoing subscription before stable.

## 2026-12-16 route clarification

Owner browser comparison and supplied Prizrak 4.50 APK analysis identify `/prod/das/Control` as the SignalR hub under the supplied DAS base. GET returns `Connection ID required` at the hub and 405 at its negotiate route, like the prior Monitoring hub. RC6 restores POST negotiate and uses the full Control endpoint. Authenticated integration validation is still required. No change to assigned Type or access policy.


## 2026-12-24: an economical subscription is not mutable

[Issue #12](https://github.com/kirik2606/RAK-Car-Integration/issues/12) clarifies that changing the watch option on an existing SignalR connection is not supported. An RPC completion is not proof of a mode change. Keep the primary watch economical (`keep_offline: true`) for the authenticated vehicle catalog. The primary alone receives vehicle telemetry and routes cache/command completions.

On the first authorized foreground refresh, explicit vehicle refresh or successfully dispatched primary command, immediately open a separate active SignalR connection for the selected vehicle. The existing authenticated identity is used with a separate negotiated token, handshake and exactly one scoped `WatchDevice` with `keep_offline: false`. A confirmed, still-open auxiliary socket is reused for subsequent explicit actions: the inactivity deadline is **last qualifying action + 30 s**, reset rather than added. No discovery, actuator, cached-state requests or telemetry publication on auxiliary sockets; SignalR keepalive only when required. A command ACK does not renew or start the window, and a late explicit command refusal removes only its own pending lease, not an independent authorized refresh or another command. An auxiliary ACK, EventObject, primary/cache packet, +5/+15 s fallback read, or command confirmation observation neither closes nor renews the window. Only one auxiliary connection per authenticated selected vehicle is permitted, so another discovered vehicle's action does not overwrite this one.

The auxiliary closes at expiry (bounded transport cleanup), loss of authorization/primary generation, or explicit refusal. A transient setup or transport failure can retry the same scoped subscription at most three times in a live window; any Retry-After is respected, and no retry continues beyond expiry. An uncertain auxiliary close fences further auxiliary connections to avoid overlap. Real provider refusals and rate limits remain in force, with no arbitrary 45 s cooldown. The primary never rotates to change watch mode. Its existing bounded scoped cache reads and +5/+15 s command observations remain independent and never replay a command. An auxiliary ACK is not vehicle state.

These are synthetic contract and HA-runtime tests, not a physical measurement of provider latency, vehicle energy use or SIM traffic.
