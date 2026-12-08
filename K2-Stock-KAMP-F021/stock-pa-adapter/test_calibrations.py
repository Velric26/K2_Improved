import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import chute_pa
from calibrations import check_request, grid, plan, run_calibration, run_job
from printer import SLOTS
from session import Cancelled
from test_fakes import FakeMoonraker, stroke_flow
from test_max_flow import capture as current_capture

PRINTER = "192.0.2.118"
HOST = f"http://{PRINTER}:7125"
BASE = {"printer": PRINTER, "slot": "1B", "material": "PETG", "temperature_c": 240, "nozzle_mm": .4,
        "filament_diameter_mm": 1.75, "pa_seed": .053}
AUTO_PA = {**BASE, "kind": "pressure_advance", "max_flow_mm3_s": 20.155, "process": None}
MAX_FLOW = {**BASE, "kind": "max_flow", "max_flow_mm3_s": 24}
# A 0.4 mm process as Orca stores it. Its loops: outer 22.62, inner 24.43, slowed outer 11.31 (5,000 mm/s²),
# sparse infill 24.43 and solid infill 18.85 mm³/s (12,000 mm/s²).
PROCESS = {"layer_height": "0.2", "line_width": "0.42", "outer_wall_line_width": "0.42", "inner_wall_line_width": "0.45",
           "sparse_infill_line_width": "0.45", "internal_solid_infill_line_width": "0.42",
           "outer_wall_speed": "300", "inner_wall_speed": "300", "small_perimeter_speed": "50%",
           "sparse_infill_speed": "300", "internal_solid_infill_speed": "250", "gap_infill_speed": "250",
           "default_acceleration": "12000", "outer_wall_acceleration": "5000", "inner_wall_acceleration": "5000",
           "sparse_infill_acceleration": "100%", "internal_solid_infill_acceleration": "100%",
           "machine_max_acceleration_extruding": "20000,20000"}
ADAPTIVE = {**BASE, "kind": "adaptive_pa", "max_flow_mm3_s": 26, "process": PROCESS}


AUTO_PA["process"] = PROCESS  # The 22.62 mm³/s outer wall is capped at the filament's 20.155.


class FakeRun:
    """run_calibration against a FakeMoonraker whose chute scores are best at best_k for every flow."""

    def __init__(self, request, best_k=lambda flow: 530, loaded=None):
        self.fake = FakeMoonraker(loaded=loaded or SLOTS[request["slot"]])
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
                       {"pa_seed": .2}, {"retraction_mm": 6}, {"process": None},
                       {"process": {"layer_height": "0.2"}}, {"process": {**PROCESS, "layer_height": object()}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_request({**AUTO_PA, **change}, PRINTER)
        check_request({**MAX_FLOW, "pa_seed": None}, PRINTER)

    def test_auto_pa_plans_the_outer_wall_flow_within_the_slot_ceiling(self):
        self.assertEqual(plan(AUTO_PA), {"outer_wall_flow_mm3_s": 20.155})
        self.assertAlmostEqual(plan({**AUTO_PA, "max_flow_mm3_s": 40})["outer_wall_flow_mm3_s"], 22.6248, places=3)
        auto = {**PROCESS, "outer_wall_speed": "0"}
        self.assertEqual(plan({**AUTO_PA, "process": auto}), {"outer_wall_flow_mm3_s": 20.155})
        fast = {**PROCESS, "outer_wall_speed": "400"}
        with self.assertRaisesRegex(ValueError, "requests 30.17 mm³/s. Auto PA supports up to 29 mm"):
            check_request({**AUTO_PA, "max_flow_mm3_s": 40, "process": fast}, PRINTER)
        self.assertEqual(check_request({**AUTO_PA, "slot": "1D", "material": "ABS", "max_flow_mm3_s": 40,
                                        "process": fast}, PRINTER), ("D", "ABS"))

    def test_adaptive_pa_plans_the_loops_at_the_filament_or_probe_cap(self):
        planned = plan(ADAPTIVE)
        self.assertEqual(set(planned["loops"]), {"outer_wall", "inner_wall", "slowed_outer_wall", "sparse_infill",
                                                 "solid_infill"})
        self.assertEqual(planned["notes"], [])
        capped = plan({**ADAPTIVE, "max_flow_mm3_s": 18})
        self.assertTrue(all(loop["flow"] <= 18 for loop in capped["loops"].values()))
        self.assertEqual(set(capped["loops"]), {"outer_wall", "inner_wall", "slowed_outer_wall"})
        self.assertIn("Orca ignores an acceleration (12000 mm/s²)", capped["notes"][-1])
        combined = plan({**ADAPTIVE, "kind": "flow_then_pa", "max_flow_mm3_s": 10})["loops"]
        self.assertAlmostEqual(combined["inner_wall"]["flow"], 24.4248, places=3)
        with self.assertRaisesRegex(ValueError, "single flow"):
            plan({**ADAPTIVE, "process": {**PROCESS, "inner_wall_line_width": "0.42", "small_perimeter_speed": "100%"}})

    def test_loops_need_both_walls_and_two_flows_per_acceleration(self):
        loops = plan(ADAPTIVE)["loops"]
        self.assertEqual(len(grid(loops)), 5)
        with self.assertRaisesRegex(ValueError, "outer and inner wall"):
            grid({"outer_wall": loops["outer_wall"]})
        with self.assertRaisesRegex(ValueError, "single flow"):
            grid({**loops, "solid_infill": {**loops["solid_infill"], "flow": loops["sparse_infill"]["flow"]}})
        with self.assertRaisesRegex(ValueError, "exceeds the 20 mm"):
            grid(loops, 20)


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

    def test_auto_pa_uses_the_loaded_external_spool_without_the_cfs(self):
        run = FakeRun({**AUTO_PA, "slot": "EXT", "material": "PLA", "temperature_c": 220})
        result = run()
        self.assertEqual((result["candidate"], result["slot"], result["material"]), (.053, "EXT", "PLA"))
        self.assertTrue(all(" SLOT=EXT MATERIAL=PLA " in line for line in run.fake.lines("STOCK_PA_DIRECT_STROKE")))
        self.assertFalse([line for line in run.fake.sent if line.startswith(
            ("BOX_LOAD", "BOX_QUIT", "BOX_CUT", "BOX_RETRUDE", "LOAD_MATERIAL", "QUIT_MATERIAL"))])
        self.assertEqual(run.fake.state["extruder"]["target"], 0)
        self.assertTrue(Path(result["report_file"]).name.startswith("pla_ext_"))
        self.assertEqual(run.report(result)["slot"], "EXT")
        # The K2 label says PLA; a PETG preset still calibrates it as PETG.
        self.assertEqual(FakeRun({**AUTO_PA, "slot": "EXT"})()["material"], "PETG")

    def test_a_cfs_slot_sends_nothing_while_the_external_spool_is_loaded(self):
        run = FakeRun(AUTO_PA, loaded="EXT")
        with self.assertRaisesRegex(RuntimeError, "external spool is loaded"):
            run()
        self.assertEqual(run.fake.sent, [])

    def test_a_low_outer_wall_flow_is_measured_at_the_chute_minimum(self):
        result = FakeRun({**AUTO_PA, "max_flow_mm3_s": 4.})()
        self.assertEqual((result["outer_wall_flow_mm3_s"], result["chute_flow_mm3_s"]), (4., chute_pa.MIN_FLOW))


class AdaptivePATest(unittest.TestCase):
    def test_each_flow_finds_its_pa_and_every_loop_at_it_takes_it(self):
        # The loops group into 11.31, 18.85 and 23.82 mm³/s (outer wall, inner wall and sparse infill).
        best = lambda flow: 850 if flow < 15 else 700 if flow < 20 else 600
        run = FakeRun(ADAPTIVE, best)
        result = run()
        by = {point["feature"]: point for point in result["points"]}
        self.assertEqual(by["slowed_outer_wall"]["pa"], .085)
        self.assertEqual(by["solid_infill"]["pa"], .07)
        self.assertEqual({by[f]["pa"] for f in ("outer_wall", "inner_wall", "sparse_infill")}, {.06})
        self.assertAlmostEqual(by["outer_wall"]["chute_flow"], (22.6248 + 2 * 24.4248) / 3, places=3)
        self.assertTrue(result["complete_grid"])
        report = run.report(result)
        self.assertEqual(len(report["searches"]), 3)
        self.assertEqual(report["conditions"], result["points"])
        self.assertNotIn("M140 S0", run.fake.sent)
        self.assertEqual(report["notes"], [])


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
                (AUTO_PA, lambda fake: fake.state["k2_stock_pa_capture"].update(firmware="1.2.0.0",
                                                                                firmware_tested=False),
                 "not been tested on firmware 1.2.0.0"),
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
    PAYLOAD = {**ADAPTIVE, "slot": "1C", "material": "ABS", "kind": "flow_then_pa", "temperature_c": 250,
               "max_flow_mm3_s": 31}

    def test_combined_run_caps_adaptive_loops_at_the_measured_max_flow(self):
        payload = self.PAYLOAD
        check_request(payload, PRINTER)
        for measured in (23, 24, 40):
            max_flow = {"recommended_mm3_s": measured}
            adaptive = {"points": [], "complete_grid": True}
            with patch("calibrations.run_calibration", side_effect=[max_flow, adaptive]) as run:
                result = run_job(PRINTER, Path.cwd(), payload, threading.Event(), Mock())
            self.assertEqual([call.args[2]["kind"] for call in run.call_args_list], ["max_flow", "adaptive_pa"])
            second = run.call_args.args[2]
            self.assertEqual((second["slot"], second["temperature_c"], second["max_flow_mm3_s"]), ("1C", 250, measured))
            self.assertEqual(result["loops"], plan(second)["loops"])
            self.assertTrue(all(loop["flow"] <= measured for loop in result["loops"].values()))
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
        with patch("calibrations.run_calibration", return_value={"recommended_mm3_s": 10}) as run:
            result = run_job(PRINTER, Path.cwd(), self.PAYLOAD, threading.Event(), Mock())
        run.assert_called_once()
        self.assertEqual(result["pa_state"], "skipped")
        self.assertIn("single flow", result["pa_message"])


if __name__ == "__main__":
    unittest.main()
