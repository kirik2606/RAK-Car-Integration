# RAK Car Integration 2.0.1-rc.3

Combines immutable RC2 connection diagnostics and explicit manual-only command adapter with the tested maintainer guidance branch. Home Assistant now uses WatchDevice with keep_offline: true, the provider-directed low-energy mode; Android direct subscriptions remain ordinary. Numeric device ID remains the identity, even with duplicate names. No increased polling, automatic command replay, altered reconnect policy, or new provider methods. Explicit refusals remain blocked; no physical vehicle or live account validation. CI required before publication.
