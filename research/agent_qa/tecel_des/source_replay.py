"""Optional offline replay of production Car through its existing FakeSocket fixture."""
import argparse
import json
import sys
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

from model import LEASE, SETUP_TIMEOUT, ACK_TIMEOUT, RETRY_BUDGET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[3],
                        help="RAK Car repo root; defaults to this script's own checkout")
    args = parser.parse_args()
    sys.path.insert(0, str(args.checkout.resolve() / "tests"))

    from test_tecel_active_window import ActiveWindow, client_module

    # Fail loudly if modeled constants change. This is agent-only, not a CI gate.
    for name, value in {
        "ACTIVE_REFRESH_SECONDS": LEASE, "ACTIVE_SETUP_TIMEOUT": SETUP_TIMEOUT,
        "ACTIVE_ACK_TIMEOUT": ACK_TIMEOUT, "ACTIVE_REFRESH_ATTEMPTS": RETRY_BUDGET,
    }.items():
        if getattr(client_module, name) != value:
            raise AssertionError(f"Update the model for changed {name}")

    class Sequence(ActiveWindow):
        async def test_stream(self):
            # Real production client, entirely synthetic sockets and clock.
            # ACKs do not imply telemetry. Both commands represent distinct,
            # fictional actions and must not be replayed.
            wall = datetime.now(timezone.utc) - timedelta(seconds=150)
            test = self

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    v = wall + timedelta(seconds=test.now - 1000)
                    return v if tz else v.replace(tzinfo=None)

            self.enterContext(patch.object(client_module, "datetime", Clock))

            def mark(seconds):
                return (wall + timedelta(seconds=seconds)).isoformat()

            def guard():
                return self.c.device_states[1]["guard"]

            await self.manual()
            await self.eventually(lambda: len(self.watches()) == 1
                                  and self.c._active_refreshes[1].acknowledged)
            self.now = 1001
            self.event(1, connection_state="WaitingForConnect", last_device_exchange_time=mark(1))

            self.now = 1005
            self.assertTrue(await self.command(1, "GuardOff"))
            self.assertEqual(guard(), "SafeGuardOn")

            self.now = 1008
            self.event(1, guard="SafeGuardOff", last_device_exchange_time=mark(8))
            self.assertEqual(guard(), "SafeGuardOff")

            self.now = 1010
            self.event(1, accum_voltage=12.1, last_device_exchange_time=mark(10))
            self.assertEqual(guard(), "SafeGuardOff")
            self.now = 1014
            self.event(1, guard="SafeGuardOn", last_device_exchange_time=mark(6))
            self.assertEqual(guard(), "SafeGuardOff")

            # Auxiliary copy cannot replace another vehicle's primary observation.
            self.sockets[0].messages.put_nowait(json.dumps({
                "type": 1, "target": "EventObject",
                "arguments": [{"device_id": 2, "device_state": {"guard": "SafeGuardOff"}}],
            }) + "\x1e")
            await self.tick(1015)
            self.assertEqual(self.c.device_states[2]["guard"], "SafeGuardOn")

            self.assertTrue(await self.command(1, "GuardOn"))
            self.assertEqual(guard(), "SafeGuardOff")
            self.now = 1019
            self.event(1, guard="SafeGuardOn", last_device_exchange_time=mark(19))
            self.assertEqual(guard(), "SafeGuardOn")

            # A burst of genuine refresh requests resets, not accumulates,
            # the deadline. The original socket should remain usable.
            self.now = 1020
            for _ in range(12):
                await self.manual()
            self.assertEqual(len(self.watches()), 1)
            self.assertEqual(self.c._active_refreshes[1].deadline, 1020 + LEASE)
            await self.tick(1020 + LEASE - .01)
            self.assertFalse(self.sockets[0].closed)
            await self.tick(1020 + LEASE)
            await self.eventually(lambda: self.sockets[0].closed)
            self.assertFalse(self.primary.closed)

            observed = [frame["target"] for frame in self.primary.sent
                        if frame.get("target") in ("GuardOn", "GuardOff")]
            self.assertEqual(observed, ["GuardOff", "GuardOn"])
            self.assertEqual(self.c._active_refreshes, {})

    suite = unittest.TestSuite([Sequence("test_stream")])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
