# Tecel: offline discrete-event agent QA

**Purpose:** reproduce stale state after refresh/command, separate subscription ACK from a vehicle measurement, and see the trade-off between time held, latency, request volume, and queue pressure. This is a deliberately simplified model, **not** a Tecel implementation, SLA, live load test, or a release gate. It never uses network access, account credentials, device IDs, real commands or private logs.

## Run from the repository root

Python 3.10+ with its standard library is enough for the model. The final optional replay uses the existing Car fake-transport tests and requires Python 3.11+ (the production client's asyncio.timeout and unittest fixture). No Home Assistant installation, real alarm, extra dependency, or CI change is needed.

```sh
python research/agent_qa/tecel_des/model.py --trials 300 --format csv
python research/agent_qa/tecel_des/model.py --trace early_service_packet
python research/agent_qa/tecel_des/model.py --trace renew_at_20s
python -m unittest discover -s research/agent_qa/tecel_des -p test_model.py -v
python research/agent_qa/tecel_des/source_replay.py
```

For a single simulation use `--scenario refresh_held`; for a particular trace seed index use `--trial 9`. Redirect CSV or JSON to a local working file if needed. No generated reports need to be committed. Model runs use identical seeded random inputs for each pair of policies. Tests cover implementation of the **model's rules**. The separate `source_replay.py` executes actual Car methods using the repository's existing FakeSocket fixture; it checks compatible source constants and exercises multiple partial packets, two distinct command writes, stale samples, a foreign vehicle packet, 12 refresh calls, one auxiliary connection, and exact idle expiry. Existing app/HA/vehicle tests remain necessary.

## Documented contract and modeled client behavior

Primary sources: [Tecel issue #7](https://github.com/kirik2606/RAK-Car-Integration/issues/7), [Tecel issue #12](https://github.com/kirik2606/RAK-Car-Integration/issues/12), [repository contract](../../../docs/TECEL_API_CONTRACT.md).

The provider says that an active watch keeps the system active until the socket closes, that the mode cannot be changed in place, and that states are delivered to both an active and passive connection when both exist. `RequestCachedState(device_id)` returns known statuses; command notifications are distinct from telemetry. These facts do not specify radio latency, queue size or successful delivery deadlines. There is no assumed causal proof from ACK, cache receipt timestamp or auxiliary event.

Baseline corresponds to Car **2.0.19** behavior: the first manual cache read precedes a conditional wake, with 3-second grace, 20-second total budget, and shared 45-second cooldown. The command case can initiate wake after the first post-command cache read (nominally +5 seconds). Only one auxiliary operation is admitted per modeled account. A fresh non-target field can end a legacy manual wait, but is not assumed to be the requested target field.

Candidate corresponds to the **2.0.20** 30-second idle-window policy: selected car only, one separately negotiated socket, `WatchDevice(false)`; reusable until last explicit action + 30 seconds; ordinary cache reads and events do not renew it. Primary generation is fenced. At most three setup/watch attempts per explicit window, unless renewed by another genuine request. Post-command wake starts on successful write (modeled independently of ACK), and the usual +5/+15-second reads are separate. No actuator command retry. Auxiliary payloads are not published as measurements. Provider refusals and rate limits must remain in force. A provider 429 with an example 35-second Retry-After also models the client's minimum 300-second account cache throttle, not a purported provider minimum.

The associated Gateway 2.0.17 behavior forwards authorized explicit repeated refresh requests rather than suppressing them locally when the bound source advertises idle-renew capability. Android foreground/switch/manual/widget wake paths are modeled as explicit intentions, not a live Android runtime. The isolated scheduled-widget example reads HA once before later telemetry. A separate hypothetical scenario adds one delayed HA-only read at 30 seconds without renewing the wake. This is a useful regression scenario even if future Android implementations use a different follow-up mechanism. It must not be interpreted as a defect still present in the current Android release without rechecking the code/device.

## Assumptions to vary

Each scenario starts with stale target state, an authorized passive primary, and a sleeping vehicle. The model captures the **first relevant measurement** per car per case, not every continuously changing sensor. It distinguishes:

- **held:** active connection must survive until the radio gets the measurement;
- **latched:** a previously started exchange finishes after that connection closes. This does not imply the closed subscription remains active.

The service's internal behavior is not publicly established beyond the cited contract. Both variants should be evaluated; do not choose one solely because it fits a single symptom.

Ordinary registration worker service is 0.28–0.78 s in the model (multiplied by 3.3 in the chosen peak scenario); queues use four slots unless specified. The normal radio delay is 1.5–13.5 s in 82% of draws and 14–41 s in the rest. Cache propagation is 0.18–0.68 s, then primary delivery 0.06–0.61 s, then phone processing 0.08–0.40 s. A hypothetical early non-target observation occurs 12 ms after watch ACK in 68% of ordinary baseline manual waits; these are synthetic stress parameters, **not measured frequencies**. Ordinary watch ACK loss is 0.8%, or 8% in the synthetic peak. The worst-case peak is 24 cars, 12 accounts, two slow negotiation slots and two repeat gestures per car. No inference about actual population, server infrastructure limits, cost, network country effects, battery or SIM consumption is warranted.

Fault cases cover slow modem, missing primary push, missing command ACK, watch ACK loss, transient disconnect, rate-limit, explicit rejection, primary teardown/reconnect, revoked scope, out-of-order old packet, direct-session recovery, two cars, selected-route switch and overlapping widget recipients. The model separates fresh source marker from stale cached read, keeps primary and auxiliary lifetimes independent, and counts virtual actuator writes. It omits TLS/authentication implementation, arbitrary provider message variants, exact Android OS scheduler, multi-field merges, post-command rejection receipt bookkeeping and provider background push. The optional source replay and existing `tests/test_tecel_active_window.py` cover actual client transitions including more detailed late refusals; the model must not claim verification of them.

## Read results correctly

- `cases` counts target vehicles per trial; `requests` counts action invocations including coalesced widget callbacks.
- `ha_fresh_30s` is receipt of target measurement at HA by 30 s; `phone_fresh_20s/30s/60s` tracks actual modeled UI observation. A route switched away from the screen is intentionally not painted.
- `phone_p50/p95/p99` measures observation times only among successes. Always report missing/censored results alongside these quantiles.
- `negotiate_queue_p95` covers all attempts; `aux_seconds_per_case` and `max_parallel_aux` count modeled occupancy, not battery or traffic.
- `command_writes` counts one logical write per command request even if no ACK. A read/refresh never writes an actuator command.
- At a real complaint, compare watch send/ACK, reason and time of auxiliary close, advanced source marker on primary, cache read's source marker, and screen/widget publication. These distinguish a valid subscription from actual data and from UI delay. Use sanitized relative times; this model does not read or store diagnostics.

Agent QA: when changing this contract, explicitly revise assumptions and source constants, run both policies, independently rerun the model tests and source replay, inspect a failure trace, and describe unverified real-device behavior. Keep the tests manual and narrowly scoped rather than expanding every release's CI.
