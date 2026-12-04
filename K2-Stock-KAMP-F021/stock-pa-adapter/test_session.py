import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from printer import Printer
from session import Cancelled, ChuteSession, retract_before_cooling, unverified_cleanup
from test_fakes import FakeMoonraker

SENSOR = "filament_switch_sensor filament_sensor"


def state(print_state="standby"):
    return {"print_stats": {"state": print_state}}


class UnverifiedCleanupTest(unittest.TestCase):
    def printer(self, print_state):
        printer = Mock()
        printer.status.return_value = state(print_state)
        printer.idle.return_value = print_state == "standby"
        return printer

    def test_idle_printer_continues_to_normal_cleanup(self):
        printer = self.printer("standby")
        unverified_cleanup(printer, None)
        printer.send.assert_not_called()

    def test_busy_printer_keeps_the_original_error_and_cuts_heaters(self):
        printer = self.printer("error")
        original = RuntimeError("Probe failed.")
        with self.assertRaisesRegex(RuntimeError, "Probe failed. .*heaters were switched off") as caught:
            unverified_cleanup(printer, original)
        self.assertIs(caught.exception.__cause__, original)
        printer.send.assert_called_once_with("M104 S0")

    def test_cancel_stays_a_cancel_and_a_running_print_is_left_alone(self):
        printer = self.printer("printing")
        with self.assertRaisesRegex(Cancelled, "Check the heaters"):
            unverified_cleanup(printer, Cancelled("Calibration canceled."))
        printer.send.assert_not_called()

    def test_unreachable_printer_reports_the_original_error(self):
        printer = Mock()
        printer.status.side_effect = OSError("timed out")
        with self.assertRaisesRegex(RuntimeError, "Probe failed. Cleanup could not reach the printer"):
            unverified_cleanup(printer, RuntimeError("Probe failed."))


class FinishRetractTest(unittest.TestCase):
    def hot(self, can_extrude, filament=True):
        return {"extruder": {"can_extrude": can_extrude}, SENSOR: {"filament_detected": filament}}

    def test_retracts_a_hot_loaded_nozzle(self):
        printer = Mock()
        retract_before_cooling(printer, self.hot(True), .6, 40.)
        self.assertIn("G1 E-0.6 F2400", printer.send.call_args.args)

    def test_skips_a_cold_or_empty_nozzle_and_never_raises(self):
        for hot in (self.hot(False), self.hot(True, filament=False)):
            printer = Mock()
            retract_before_cooling(printer, hot, 1., 30.)
            printer.send.assert_not_called()
        printer = Mock()
        printer.send.side_effect = RuntimeError("Extrude below minimum temp")
        retract_before_cooling(printer, self.hot(True), 1., 30.)


class ChuteSessionTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.fake = FakeMoonraker()
        self.printer = Printer(self.fake, "B", "PETG", 240, Path(self.folder.name))
        self.session = ChuteSession(self.printer, "auto_pa", Mock(), .4, (.8, 35.))

    def tearDown(self):
        self.folder.cleanup()

    def stroke(self, session):
        session.printer.send("SET_PRESSURE_ADVANCE ADVANCE=0.0600 SMOOTH_TIME=0.04", "SET_VELOCITY_LIMIT ACCEL=500 "
                             "ACCEL_TO_DECEL=100", "STOCK_PA_DIRECT_STROKE NAME=x FLOW=20")
        session.report["strokes"] += 1
        return {"candidate": .06}

    def test_opening_refuses_a_busy_or_hot_printer_before_any_command(self):
        for change in ({"print_stats": {"state": "printing"}}, {"heater_bed": {"target": 60}},
                       {"k2_stock_pa_capture": {"adapter_version": 1}}):
            with self.subTest(change=change):
                fake = FakeMoonraker()
                fake.state.update(change)
                session = ChuteSession(Printer(fake, "B", "PETG", 240, Path(self.folder.name)), "x", Mock(), .4)
                with self.assertRaises(RuntimeError):
                    session.open()
                self.assertEqual(fake.sent, [])
        self.assertEqual(self.session.open(), self.fake.extruder)

    def test_a_run_restores_the_printer_checks_the_reader_and_writes_the_report(self):
        self.session.open()
        result = self.session.run(self.stroke)
        nozzle, head = self.fake.state["extruder"], self.fake.state["toolhead"]
        self.assertEqual((nozzle["target"], nozzle["pressure_advance"], nozzle["smooth_time"]), (0, .04, .04))
        self.assertEqual((head["max_accel"], head["max_accel_to_decel"], head["position"][:2]), (5000, 2500, [130, 130]))
        self.assertIn("G1 E-0.8 F2100", self.fake.sent)
        self.assertLess(self.fake.sent.index("G1 E-0.8 F2100"), self.fake.sent.index("M104 S0"))
        self.assertEqual(self.fake.removed, [f"stock_pa_k2_handoff_{self.session.stamp}.json"])
        saved = json.loads(Path(result["report_file"]).read_text())
        self.assertEqual((saved["completed"], saved["strokes"], saved["stock_handoff"]["samples"]), (True, 1, 700))
        self.assertEqual(result["candidate"], .06)

    def test_a_failed_run_still_cleans_up_and_saves_its_report(self):
        self.session.open()
        self.fake.fail_on = "STOCK_PA_DIRECT_STROKE"
        with self.assertRaisesRegex(RuntimeError, "STOCK_PA_DIRECT_STROKE failed"):
            self.session.run(self.stroke)
        self.assertEqual(self.fake.state["extruder"]["target"], 0)
        self.assertEqual(self.fake.state["extruder"]["pressure_advance"], .04)
        self.assertFalse(json.loads(self.session.report_path.read_text())["completed"])
        self.assertEqual(self.fake.removed, [])

    def test_a_cancel_between_steps_still_cleans_up(self):
        self.session.open()
        self.printer.check_cancel = Mock(side_effect=Cancelled("Calibration canceled."))
        with self.assertRaises(Cancelled):
            self.session.run(self.stroke)
        self.assertEqual(self.fake.state["extruder"]["target"], 0)
        self.assertIn("RESTORE_GCODE_STATE NAME=k2_calibration MOVE=0", self.fake.sent)


if __name__ == "__main__":
    unittest.main()
