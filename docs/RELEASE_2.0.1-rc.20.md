# RAK Car Integration 2.0.1-rc.20

Tecel capability aliases and parking search; optional trunk requires positive support. Bounded post-command WatchDevice refresh and return to economy mode. Pandora first reconciliation read after one second, per-field physical sample time required before accepting a matching observation, and trunk/door bit-state freshness. No command replay or live vehicle testing.

StarLine and ZONT also start the bounded read-only reconciliation after one second instead of five, retaining the five-second account-wide minimum interval, three-read cap, rate-limit handling and no command replay. The StarLine catalog regression now actually executes its coroutine.
