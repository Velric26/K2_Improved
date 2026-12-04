import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import chute_pa
from calibrations import cap_loops, check_request, grid, run_calibration, run_job
from session import Cancelled
from test_fakes import FakeMoonraker, stroke_flow
from test_max_flow import capture as current_capture

PRINTER = "192.0.2.118"
HOST = f"http://{PRINTER}:7125"
BASE = {"printer": PRINTER, "slot": "1B", "material": "PETG", "temperature_c": 240, "nozzle_mm": .4,
        "filament_diameter_mm": 1.75, "pa_seed": .053}
AUTO_PA = {**BASE, "kind": "pressure_advance", "max_flow_mm3_s": 20.155}
MAX_FLOW = {**BASE, "kind": "max_flow", "max_flow_mm3_s": 24}
LOOPS = {"outer_wall": {"flow": 20.16, "speed": 200., "acceleration": 5000.},
         "inner_wall": {"flow": 21.84, "speed": 200., "acceleration": 5000.},
         "solid_infill": {"flow": 25.19, "speed": 250., "acceleration": 12000.},
         "sparse_infill": {"flow": 21.84, "speed": 200., "acceleration": 12000.},
         "slowed_outer_wall": {"flow": 10.08, "speed": 100., "acceleration": 5000.}}
ADAPTIVE = {**BASE, "kind": "adaptive_pa", "max_flow_mm3_s": 26, "loops": LOOPS}


class FakeRun:
    """run_calibration against a FakeMoonraker whose chute scores are best at best_k for every flow."""

    def __init__(self, request, best_k=lambda flow: 530):
        self.fake = FakeMoonraker(loaded=request["slot"][1])
        self.folder = tempfile.TemporaryDirectory()
        self.request = request
        self.best_k = best_k
        self.update = Mock()

    def score(self, _data):
        k = round(self.fake.state["extruder"]["pressure_advance"] * 10000)
        error = abs(k - self.best_k(stroke_flow(self.fake.sent))) / 100 + .05
        return {"rise": {"rms": error}, "fall": {"rms": error}, "quality": {}}

    def __call__(self, cancel=None):
        with patch("calibrations.Moonraker", return_value=self.fake), \
                patch.object(chute_pa, "score_edges", side_effect=self.score):
            return run_calibration(HOST, Path(self.folder.name), self.request, cancel or threading.Event(), self.update)

    def report(self, result):
        return json.loads(Path(result["report_file"]).read_text(encoding="utf-8"))


class RequestTest(unittest.TestCase):
    def test_accepts_only_the_configured_device_and_verified_settings(self):
        for request in (AUTO_PA, MAX_FLOW, ADAPTIVE, {**ADAPTIVE, "kind": "flow_then_pa"}):
            self.assertEqual(check_request(request, PRINTER), ("B", "PETG"))
        self.assertEqual(check_request({**AUTO_PA, "slot": "1D", "material": "ABS", "temperature_c": 280,
                                        "nozzle_mm": .6}, PRINTER), ("D", "ABS"))
        for change in ({"printer": "different"}, {"slot": "2D"}, {"material": "HIPS"}, {"kind": None},
                       {"kind": "sweep"}, {"temperature_c": 400}, {"temperature_c": "250"}, {"nozzle_mm": .2},
                       {"max_flow_mm3_s": 0}, {"filament_diameter_mm": None}, {"pa_seed": None},
                       {"pa_seed": .2}, {"retraction_mm": 6}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_request({**AUTO_PA, **change}, PRINTER)
        check_request({**MAX_FLOW, "pa_seed": None}, PRINTER)

    def test_auto_pa_flow_stays_within_the_slot_ceiling(self):
        with self.assertRaisesRegex(ValueError, "up to 29 mm"):
            check_request({**AUTO_PA, "max_flow_mm3_s": 29.5}, PRINTER)
        self.assertEqual(check_request({**AUTO_PA, "slot": "1C", "max_flow_mm3_s": 30}, PRINTER), ("C", "PETG"))
        with self.assertRaisesRegex(ValueError, "up to 40 mm"):
            check_request({**AUTO_PA, "slot": "1D", "material": "ABS", "max_flow_mm3_s": 41}, PRINTER)

    def test_loops_need_both_walls_and_two_flows_per_acceleration(self):
        self.assertEqual(len(grid(ADAPTIVE)), 5)
        with self.assertRaisesRegex(ValueError, "outer and inner wall"):
            grid({**ADAPTIVE, "loops": {"outer_wall": LOOPS["outer_wall"]}})
        with self.assertRaisesRegex(ValueError, "single flow"):
            grid({**ADAPTIVE, "loops": {**LOOPS, "solid_infill": {**LOOPS["solid_infill"], "flow": 21.84}}})
        with self.assertRaisesRegex(ValueError, "exceeds the 20 mm"):
            grid({**ADAPTIVE, "max_flow_mm3_s": 20})


class AutoPATest(unittest.TestCase):
    def test_auto_pa_searches_the_outer_wall_flow_and_restores_the_printer(self):
        run = FakeRun(AUTO_PA)
        result = run()
        self.assertEqual(result["candidate"], .053)
        self.assertEqual((result["outer_wall_flow_mm3_s"], result["chute_flow_mm3_s"]), (20.155, 20.155))
        self.assertEqual((result["slot"], result["material"], result["temperature_c"]), ("1B", "PETG", 240))
        strokes = run.fake.lines("STOCK_PA_DIRECT_STROKE")
        self.assertTrue(all("FLOW=20.15500000" in line for line in strokes))
        nozzle = run.fake.state["extruder"]
        self.assertEqual((nozzle["target"], nozzle["pressure_advance"]), (0, .04))
        report = run.report(result)
        self.assertEqual((report["kind"], report["completed"], report["strokes"]), ("pressure_advance", True, 18))
        self.assertEqual(report["candidate"], .053)
        self.assertTrue(Path(result["report_file"]).name.startswith("petg_b_"))

    def test_a_low_outer_wall_flow_is_measured_at_the_chute_minimum(self):
        result = FakeRun({**AUTO_PA, "max_flow_mm3_s": 4.})()
        self.assertEqual((result["outer_wall_flow_mm3_s"], result["chute_flow_mm3_s"]), (4., chute_pa.MIN_FLOW))


class AdaptivePATest(unittest.TestCase):
    def test_each_flow_finds_its_pa_and_every_loop_at_it_takes_it(self):
        best = {10.08: 850, 25.19: 600, round((20.16 + 21.84 + 21.84) / 3, 4): 650}
        run = FakeRun(ADAPTIVE, lambda flow: best[round(flow, 4)])
        result = run()
        by = {point["feature"]: point for point in result["points"]}
        self.assertEqual(by["slowed_outer_wall"]["pa"], .085)
        self.assertEqual((by["outer_wall"]["pa"], by["sparse_infill"]["pa"]), (.065, .065))
        self.assertEqual((by["solid_infill"]["chute_flow"], by["solid_infill"]["pa"]), (25.19, .06))
        self.assertTrue(result["complete_grid"])
        report = run.report(result)
        self.assertEqual(len(report["searches"]), 3)
        self.assertEqual(report["conditions"], result["points"])
        self.assertNotIn("M140 S0", run.fake.sent)


class MaxFlowCalibrationTest(unittest.TestCase):
    def test_max_flow_probes_in_the_chute_and_checks_the_reader_afterwards(self):
        run = FakeRun(MAX_FLOW)
        flows = iter((15, 25, 21, 22, 20))
        run.fake.capture = lambda name, state: current_capture((next(flows),), lambda flow: .045 * flow + .05)
        result = run()
        self.assertEqual(result["recommended_mm3_s"], 22)
        self.assertEqual(len(run.fake.lines("STOCK_PA_DIRECT_CURRENT_FLOW")), 5)
        self.assertIn("SET_PRESSURE_ADVANCE ADVANCE=0", run.fake.sent)
        self.assertEqual(run.fake.state["extruder"]["pressure_advance"], .04)
        self.assertTrue(run.fake.lines("STOCK_PA_CAPTURE WINDOWS=4"))
        report = run.report(result)
        self.assertEqual((report["kind"], report["strokes"], len(report["steps"])), ("max_flow", 5, 5))


class PreflightTest(unittest.TestCase):
    def test_problems_found_before_heating_send_no_command(self):
        for request, change, message in (
                (AUTO_PA, lambda fake: fake.extruder.update(max_extrude_only_velocity=5.), "extrusion limits"),
                (ADAPTIVE, lambda fake: fake.extruder.update(filament_diameter=2.85), "filament diameter"),
                (MAX_FLOW, lambda fake: fake.state["k2_stock_pa_capture"].update(adapter_version=1), "version 1"),
                (AUTO_PA, lambda fake: fake.state["extruder"].update(nozzle_diameter=.6), "K2 reports 0.6 mm"),
                (AUTO_PA, lambda fake: fake.state["extruder"].update(target=200), "heaters off")):
            with self.subTest(message=message):
                run = FakeRun(request)
                change(run.fake)
                with self.assertRaisesRegex(RuntimeError, message):
                    run()
                self.assertEqual(run.fake.sent, [])

    def test_a_cancel_stops_the_search_and_cleans_up(self):
        run = FakeRun(AUTO_PA)
        cancel = threading.Event()
        run.update.side_effect = lambda text: cancel.set() if "repeat" in text else None
        with self.assertRaises(Cancelled):
            run(cancel)
        self.assertEqual(len(run.fake.lines("STOCK_PA_DIRECT_STROKE")), 1)
        self.assertEqual(run.fake.state["extruder"]["target"], 0)


class CombinedTest(unittest.TestCase):
    PAYLOAD = {**BASE, "slot": "1C", "material": "ABS", "kind": "flow_then_pa", "nozzle_mm": .6,
               "temperature_c": 250, "max_flow_mm3_s": 31,
               "loops": {"outer_wall": {"flow": 15.0, "speed": 100, "acceleration": 5000},
                         "inner_wall": {"flow": 25.0, "speed": 150, "acceleration": 5000}}}

    def test_combined_run_caps_adaptive_loops_at_the_measured_max_flow(self):
        payload = self.PAYLOAD
        check_request(payload, PRINTER)
        for measured, outer, inner in ((18, 15, 18), (20, 15, 20), (48, 15, 25)):
            max_flow = {"recommended_mm3_s": measured}
            adaptive = {"points": [], "complete_grid": True}
            with patch("calibrations.run_calibration", side_effect=[max_flow, adaptive]) as run:
                result = run_job(PRINTER, Path.cwd(), payload, threading.Event(), Mock())
            self.assertEqual([call.args[2]["kind"] for call in run.call_args_list], ["max_flow", "adaptive_pa"])
            second = run.call_args.args[2]
            self.assertEqual((second["slot"], second["temperature_c"], second["max_flow_mm3_s"]), ("1C", 250, measured))
            loops = second["loops"]
            self.assertEqual((loops["outer_wall"]["flow"], loops["inner_wall"]["flow"]), (outer, inner))
            for wall in ("outer_wall", "inner_wall"):
                speed = payload["loops"][wall]["speed"] * loops[wall]["flow"] / payload["loops"][wall]["flow"]
                self.assertAlmostEqual(loops[wall]["speed"], speed)
            self.assertEqual(check_request(second, PRINTER), ("C", "ABS"))
            self.assertEqual((result["max_flow"], result["adaptive_pa"], result["pa_state"]),
                             (max_flow, adaptive, "complete"))

    def test_combined_run_skips_pa_without_cutoff_and_keeps_result_on_pa_error(self):
        with patch("calibrations.run_calibration", return_value={"recommended_mm3_s": None}) as run:
            result = run_job(PRINTER, Path.cwd(), self.PAYLOAD, threading.Event(), Mock())
        run.assert_called_once()
        self.assertEqual(result["pa_state"], "skipped")
        max_flow = {"recommended_mm3_s": 23}
        with patch("calibrations.run_calibration", side_effect=[max_flow, RuntimeError("PA fault")]):
            result = run_job(PRINTER, Path.cwd(), self.PAYLOAD, threading.Event(), Mock())
        self.assertEqual((result["pa_state"], result["max_flow"]), ("failed", max_flow))
        # A cap at or below the outer wall leaves both walls at one flow, which Orca's model ignores.
        with patch("calibrations.run_calibration", return_value={"recommended_mm3_s": 12}) as run:
            result = run_job(PRINTER, Path.cwd(), self.PAYLOAD, threading.Event(), Mock())
        run.assert_called_once()
        self.assertEqual(result["pa_state"], "skipped")
        self.assertIn("single flow", result["pa_message"])

    def test_capping_drops_an_acceleration_left_with_one_flow(self):
        capped = cap_loops(LOOPS, 21.)
        self.assertEqual(capped["outer_wall"]["flow"], 20.16)
        self.assertEqual(capped["inner_wall"]["flow"], 21.)
        self.assertNotIn("solid_infill", capped)
        self.assertNotIn("sparse_infill", capped)


if __name__ == "__main__":
    unittest.main()
