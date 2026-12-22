# RAK Car Integration 2.0.1-rc.12

- Pandora: explicit offline alarm wakeup via upstream async_wake_up_device, on initial connection and stream recovery only; five-minute per-device cooldown in the running client. Acknowledgement is not online status. No guard, engine, or trunk command is sent.
- StarLine: model control catalog, including trunk when advertised.
- Existing RC11 additional actions retained. Offline tests do not contact vehicles. Carrier/SMS cost and real-car wakeup require owner verification.
