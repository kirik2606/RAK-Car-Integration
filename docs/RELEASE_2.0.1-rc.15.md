# RAK Car Integration 2.0.1-rc.15

- Tecel: after a dispatched primary command without new target telemetry, renew the existing WatchDevice subscription once, retaining all devices and keep_offline. Delay 5 seconds; account cooldown 10 seconds; bounded window 20 seconds. Never replay a command or infer vehicle state from ACK. Cancel on disconnect. Explicit refusal of optional refresh does not invalidate the active subscription.
- Existing provider support and command safety retained. Real vehicle confirmation requires owner testing.

- Pandora, StarLine, ZONT: existing account-wide guard read window now covers engine commands and one bounded follow-up for extra actions. No invented heater/command telemetry. Provider limits, timestamps and existing command authorization retained.
