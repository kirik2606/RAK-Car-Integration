# Tecel runtime notes

Classification: maintainer working note. Not a public API specification, not a release announcement, and not a statement of endorsement or partnership. No correspondence, names, or personal details are reproduced here.

## Home Assistant subscription

- Send `WatchDevice` with both `device_ids` and `keep_offline: true`.
- This is the low-energy subscription mode intended for Home Assistant. Status updates are expected to be more discrete; do not compensate by adding frequent polling.
- Keep this parameter specific to Home Assistant. Do not add it to the Android application, where the normal subscription is retained for more timely status updates.

## Device identity

- Treat numeric `device_id` as the identity key. A display name is presentation only and must never be used as a lookup key, deduplication key, or persistent identifier.
- Current integration behavior validates `device_id` from `GetDevices`, sends those IDs to `WatchDevice`, and routes incoming `EventObject` updates by ID. Devices with identical names must remain distinct.
- A system ID shown in the web monitor should only replace a value obtained from `GetDevices` after confirming that it is the same identifier and has the same numeric semantics as `device_id`. Until then, keep `GetDevices` for the device catalog and capabilities; do not invent a mapping from a name.

## Request and reconnect behavior

- No fixed requests-per-second ceiling was communicated; at most five requests may execute concurrently. Excess work is queued server-side. Avoid bulk fan-out and do not assume unlimited parallelism. If new parallel request classes are added, introduce a shared bounded queue/semaphore rather than increasing concurrency.
- Preserve the existing event-driven status flow. Do not add periodic vehicle-state polling or increase request frequency.
- Preserve the existing bounded exponential reconnect/backoff and the current handling of authorization refusal. Do not retry policy refusals aggressively or change identifiers to get around them.
- No changes to the existing connection lifecycle are required by this note.

## Implementation status

- `client.py` adds `keep_offline: true` to the Home Assistant `WatchDevice` payload.
- A synthetic regression verifies the exact payload and verifies that two devices with the same display name remain separate by ID.
- The current client does not add a separate application-side global five-request semaphore; the concurrency limit above is an operational constraint for future parallel work, not a claim that such a limiter is already implemented.
