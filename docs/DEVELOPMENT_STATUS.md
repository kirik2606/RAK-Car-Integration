# Development checkpoint — real-time core

Draft only; not a release. This change removes the global publication throttle; every accepted event is published synchronously in the HA loop with a separate snapshot. No added cloud polling. A quiet vehicle alone no longer triggers reconnect. Parser accepts multiple SignalR records and preserves post-handshake records; session cleanup clears cached state and resolves pending calls; command attempt has one overall local timeout. Native units and invalid numeric handling are corrected. Offline regression tests and workflow are provided.

**Important open items:** nested patch semantics and command result schema require redacted evidence. Only explicit enum literals in the baseline are mapped; positive guard/alarm/ignition, closed-door and other unverified enums deliberately remain unknown in this draft until validated. The four-command allowlist is not a verified capabilities list; watch acknowledgement, per-field ages, per-device discovery, async HTTP/reauth, lifecycle/multi-entry, diagnostics, RAK HA adaptation, real HA tests, performance and release packaging still require implementation. Do not install on real HA. Do not publish a release or send physical commands. The existing network authentication protocol was not changed beyond log hygiene, retry and session cleanup; no external service was contacted.

## Checkpoint 2

Async HTTP through the HA-managed session, explicit auth failure handling, retry-after, reauth flow, no guessed token from session ID, watch completion gating, per-field observation timestamps, disconnect invalidation, aggregate diagnostics, command allowlist and explicit flat capability list. No claim that the real cloud uses this capability schema or watch completion pattern; unsupported responses fail closed. Need redacted provider evidence before stable release. Dynamic discovery, complete HA lifecycle and field staleness policy remain open. No real cloud or vehicle access.

## Checkpoint 3 — candidate packaging

The Marketplace ZIP is built deterministically, with manifest and icon validation, SHA-256 and no bytecode. The HA Core 2026.12.0 smoke workflow runs in a network-disabled container; it is a runtime smoke test, not a full HA entry lifecycle or UI test. A manual release workflow requires green main CI, complete ROADMAP, explicit version and evidence file, release notes and approval. It cannot publish the current development state. The evidence file and stable release notes are intentionally absent. Local assets now preserve user edits. Full migration, real schema and physical validation remain release blockers.

## Provider policy boundary

Separate HTTP 401 and 403; runtime access denial stops automatic reconnect. Rate limit responses use a minimum 60-second pause or the longer Retry-After in the supervisor. Bare command completion remains unknown, explicit rejection is counted separately, explicit acceptance never proves physical execution. Added synthetic regression tests. Initial HA setup backoff behavior and actual provider response semantics still require verification. No live traffic.
