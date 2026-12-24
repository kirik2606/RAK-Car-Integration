# Agent QA simulations (optional)

These offline, reproducible research suites complement the [QA agent playbook](https://github.com/kirik2606/RAK-HA/blob/main/docs/QA_AGENT_PLAYBOOK.md). Run them explicitly; they do not add mandatory CI jobs, contact providers, or issue commands to real vehicles.

- [Tecel connection and subscription discrete-event simulation](tecel_des/README.md): modeled lifecycle/latency/queue experiments, plus optional replay of actual Car code through fake transport.
- [Cross-provider queue and observation ordering](cross_provider_des/README.md): synthetic queue model and adapter replay for StarLine, Pandora and ZONT, with checked-in seeded reports.

Model output is not field evidence or a provider SLA. Keep model invariants, actual source replays, and real-device validation separate. Record conditional findings and uncovered paths rather than treating static review or simulated runs as complete end-to-end testing.
