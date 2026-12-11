# Development checkpoint — real-time core

Draft only; not a release. This change removes the global publication throttle; every accepted event is published synchronously in the HA loop with a separate snapshot. No added cloud polling. A quiet vehicle alone no longer triggers reconnect. Parser accepts multiple SignalR records and preserves post-handshake records; session cleanup clears cached state and resolves pending calls; command attempt has one overall local timeout. Native units and invalid numeric handling are corrected. Offline regression tests and workflow are provided.

**Important open items:** nested patch semantics and command result schema require redacted evidence. Only explicit enum literals in the baseline are mapped; positive guard/alarm/ignition, closed-door and other unverified enums deliberately remain unknown in this draft until validated. The four-command allowlist is not a verified capabilities list; watch acknowledgement, per-field ages, per-device discovery, async HTTP/reauth, lifecycle/multi-entry, diagnostics, RAK HA adaptation, real HA tests, performance and release packaging still require implementation. Do not install on real HA. Do not publish a release or send physical commands. The existing network authentication protocol was not changed beyond log hygiene, retry and session cleanup; no external service was contacted.

## Checkpoint 2

Async HTTP through the HA-managed session, explicit auth failure handling, retry-after, reauth flow, no guessed token from session ID, watch completion gating, per-field observation timestamps, disconnect invalidation, aggregate diagnostics, command allowlist and explicit flat capability list. No claim that the real cloud uses this capability schema or watch completion pattern; unsupported responses fail closed. Need redacted provider evidence before stable release. Dynamic discovery, complete HA lifecycle and field staleness policy remain open. No real cloud or vehicle access.

## Checkpoint 3 — candidate packaging

The Marketplace ZIP is built deterministically, with manifest and icon validation, SHA-256 and no bytecode. The HA Core 2026.12.0 smoke workflow runs in a network-disabled container; it is a runtime smoke test, not a full HA entry lifecycle or UI test. A manual release workflow requires green main CI, complete ROADMAP, explicit version and evidence file, release notes and approval. It cannot publish the current development state. The evidence file and stable release notes are intentionally absent. Local assets now preserve user edits. Full migration, real schema and physical validation remain release blockers.

## Provider policy boundary

Separate HTTP 401 and 403; runtime access denial stops automatic reconnect. Rate limit responses use a minimum 60-second pause or the longer Retry-After in the supervisor. Bare command completion remains unknown, explicit rejection is counted separately, explicit acceptance never proves physical execution. Added synthetic regression tests. Initial HA setup backoff behavior and actual provider response semantics still require verification. No live traffic.

## Checkpoint 4 — bounded publication and provider cooldown

Only reviewed slow display fields use per-device 750 ms trailing publication; any other changed field is immediate. Pending snapshots are dropped on disconnect. Entity attributes use observation timestamps from the published snapshot, not mutable client state. A conservative 120-second local observation-age limit (checked every five seconds) makes stale fields unavailable; it does not establish physical freshness or force a reconnect. Actual thresholds need real-account validation. Dynamic entity creation is driven by confirmed discovery on normal reconnect, with no added cloud polling. Initial 403 stops setup; HTTP/WebSocket cooldown is shared across entry setup and config flow to avoid retrying a rate-limited service. Confirmed subscription is required before publishing data. Existing entities are retained on discovery removal, but remain unavailable without current data. No stable release yet.

## Checkpoint 5 — safe live validation preparation

Monotonic receipt time now drives freshness and UTC timestamps are retained only for display. Unknown observation age does not qualify as available. Commands are disabled by default at the client boundary in this development package; offline tests explicitly enable them for synthetic sockets. Added bounded redacted schema evidence and the owner-operated read-only validation procedure. No real account contacted. The release gate remains closed.

## Checkpoint 6 — lifecycle laboratory

Added a real HA Core config entry/registry lifecycle test with synthetic cloud client, two independent entries, reload preserving identity, and unload service/task cleanup. This does not constitute migration from a previous integration or a real provider test. The test is executed by the package workflow in a network-disabled container.

## Owner pilot: command support and diagnostic journal

Owner requested the first installable build with commands and accepts live validation in their own HA. Entry setup enables the four allowlisted commands only under existing confirmed capabilities, connection freshness and single-attempt checks. Diagnostic export includes a bounded 400-event journal with fixed fields and no raw payloads. Real provider enum/capability/result schemas, migration and Marketplace UI remain unverified. A candidate is not the stable 1.0.0 release; keep the stable gate intact. No real commands sent by development or CI.

## Owner pilot release candidate

Explicit owner approval for an installable pre-release with commands. A dedicated branch workflow runs offline regressions, HA Core smoke and lifecycle, and hassfest before publishing v1.0.0-rc.1 with the exact tested ZIP and checksum. Stable 1.0.0 is not published by this workflow. Actual cloud responses, Marketplace UI, migration and the separate RAK HA release are not confirmed.

Lifecycle laboratory: the network-disabled container has no multicast interface; the synthetic client also mocks its unused HA HTTP session factory. Production session creation is unchanged.
