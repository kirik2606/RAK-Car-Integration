"""Offline regression tests, no credentials and no external network."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "rak_car"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


protocol = load("protocol")
state = load("state_model")


class ProtocolTests(unittest.TestCase):
    def test_handshake_and_multiple_records(self):
        p = protocol.RecordParser()
        self.assertEqual(p.feed('{}\x1e{"type":6}\x1e{"type":3}\x1e'),
                         [{}, {"type": 6}, {"type": 3}])

    def test_partial_record(self):
        p = protocol.RecordParser()
        self.assertEqual(p.feed('{"type":'), [])
        self.assertEqual(p.feed('6}\x1e'), [{"type": 6}])

    def test_malformed_and_oversized(self):
        for frame in ('[]\x1e', '{bad}\x1e', b'\xff'):
            with self.subTest(frame=frame), self.assertRaises(protocol.ProtocolError):
                protocol.RecordParser().feed(frame)
        with self.assertRaises(protocol.ProtocolError):
            protocol.RecordParser(limit=4).feed("12345")


class StateTests(unittest.TestCase):
    def test_nested_patch_and_null(self):
        old = {"geo": {"lat": 1, "lon": 2}, "speed": 0}
        new = state.merge_state(old, {"geo": {"lat": 3}})
        self.assertEqual(new["geo"], {"lat": 3, "lon": 2})
        self.assertEqual(old["geo"]["lat"], 1)
        self.assertIsNone(state.merge_state(new, {"geo": None})["geo"])

    def test_unknown_not_off(self):
        for key in ("driver_door", "guard", "alarm", "ignition_switch", "central_lock"):
            for value in (None, "", "Unknown", "Unrecognized", 0):
                self.assertIsNone(state.binary_value(key, value))
        self.assertTrue(state.binary_value("driver_door", "Open"))
        self.assertFalse(state.binary_value("driver_door", "Close"))
        self.assertFalse(state.binary_value("central_lock", "Close"))
        self.assertTrue(state.binary_value("guard", "SafeGuardOn"))
        self.assertFalse(state.binary_value("parking_brake", "Off"))
        self.assertTrue(state.binary_value("ignition_switch", "EngineOn"))
        self.assertTrue(state.binary_value("alarm", "On"))
        self.assertFalse(state.binary_value("guard", "SafeGuardOff"))
        self.assertFalse(state.binary_value("ignition_switch", "EngineOff"))
        self.assertTrue(state.binary_value("connection_state", "Connected"))
        self.assertFalse(state.binary_value("connection_state", "Disconnected"))

    def test_optional_second_sim_requires_both_flags(self):
        for state_value in ({}, {"is_dual_sim": True}, {"is_dual_sim": True, "sim_2_is_plugged": False},
                            {"is_dual_sim": False, "sim_2_is_plugged": True},
                            {"is_dual_sim": "true", "sim_2_is_plugged": True}):
            self.assertFalse(state.second_sim_present(state_value))
        self.assertTrue(state.second_sim_present({"is_dual_sim": True, "sim_2_is_plugged": True}))
        merged = state.merge_state({"balance_sim2": {"currency": "RUB", "value": 4}}, {"balance_sim2": {"value": -2}})
        self.assertEqual(merged["balance_sim2"], {"currency": "RUB", "value": -2})

    def test_optional_telemetry_rejects_placeholders_and_preserves_zero(self):
        for value in (None, "", "Unknown", "NotSupported", "Not installed", "N/A", "Not_Applicable", True, {}, "a\n"):
            self.assertIsNone(state.optional_value(value, "text"))
        self.assertEqual(state.optional_value("EngineStarted", "text"), "EngineStarted")
        self.assertEqual(state.optional_value("Off", "text"), "Off")
        self.assertEqual(state.optional_value(0, "nonnegative"), 0)
        self.assertEqual(state.optional_value(-15, "number"), -15)
        self.assertIsNone(state.optional_value(-1, "nonnegative"))
        self.assertIsNone(state.optional_value(101, "percent"))
        self.assertIsNone(state.optional_value("50", "percent"))
        self.assertIsNone(state.optional_value(True, "number"))

    def test_tecel_engine_enum_is_explicit(self):
        self.assertIs(state.tecel_engine_running("EngineStarted"), True)
        self.assertIs(state.tecel_engine_running("EngineOffNoKey"), False)
        self.assertIs(state.tecel_engine_running("EngineOff"), False)
        for value in (None, "EngineOn", "ACC", "Unknown", True):
            self.assertIsNone(state.tecel_engine_running(value))

    def test_numeric_invalid(self):
        for value in (None, True, "nan", "inf", "Unknown", -1):
            self.assertIsNone(state.number_value(value, 0))
        self.assertEqual(state.number_value("0", 0), 0)
        self.assertEqual(state.number_value(12.4, 0), 12.4)
        self.assertIsNone(state.number_value(91, -90, 90))


if __name__ == "__main__":
    unittest.main()
