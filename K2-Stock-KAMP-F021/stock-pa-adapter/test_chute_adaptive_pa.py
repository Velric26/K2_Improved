import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import orca_auto_pa
import run_chute_adaptive_pa as chute

CONDITIONS = [
    {"feature": "outer_wall", "flow": 20.16, "speed": 200., "acceleration": 5000.},
    {"feature": "inner_wall", "flow": 21.84, "speed": 200., "acceleration": 5000.},
    {"feature": "solid_infill", "flow": 25.19, "speed": 250., "acceleration": 12000.},
    {"feature": "sparse_infill", "flow": 21.84, "speed": 200., "acceleration": 12000.},
    {"feature": "slowed_outer_wall", "flow": 10.08, "speed": 100., "acceleration": 5000.},
]


class GroupTest(unittest.TestCase):
    def test_close_flows_share_one_search_and_peaks_are_capped(self):
        flows, group = chute.flow_groups(CONDITIONS, 24.)
        self.assertEqual(len(flows), 3)
        self.assertAlmostEqual(flows[0], 10.08)
        self.assertAlmostEqual(flows[1], (20.16 + 21.84 + 21.84) / 3)
        self.assertEqual(flows[2], 24.)
        self.assertEqual(group, [1, 1, 2, 1, 0])

    def test_low_flows_are_raised_and_capped_groups_merge(self):
        conditions = [{"flow": 3.}, {"flow": 30.}, {"flow": 40.}]
        self.assertEqual(chute.flow_groups(conditions, 24.), ([chute.MIN_FLOW, 24.], [0, 1, 1]))


class MeasureTest(unittest.TestCase):
    """Drive measure() with a synthetic chute: the best PA depends only on the stroke flow."""

    def test_each_flow_finds_its_pa_and_every_loop_at_it_takes_it(self):
        best = {10.08: .085, 24.: .06}
        best[round((20.16 + 21.84 + 21.84) / 3, 4)] = .065
        state = {"pa": None, "flow": None}
        strokes = []

        def send(*lines, **kwargs):
            for line in lines:
                if line.startswith("SET_PRESSURE_ADVANCE"):
                    state["pa"] = float(line.split("ADVANCE=")[1].split()[0])
                if line.startswith("STOCK_PA_DIRECT_STROKE"):
                    state["flow"] = float(line.split("FLOW=")[1].split()[0])
                    strokes.append((state["flow"], state["pa"]))

        def score(data):
            target = best[round(state["flow"], 4)]
            error = abs(state["pa"] - target) * 10 + .05
            return {"rise": {"rms": error}, "fall": {"rms": error}, "quality": {}}

        sweep = Mock(slot="B", material="PETG", temperature=240, folder=Path(tempfile.mkdtemp()))
        sweep.send.side_effect = send
        sweep.read.return_value = {}
        sweep.idle.return_value = True
        sweep.status.return_value = {"extruder": {"target": 240, "temperature": 240}}
        report = {}
        with patch.object(chute, "score_edges", side_effect=score):
            points = chute.measure(sweep, CONDITIONS, "t", report, {"filament_diameter_mm": 1.75, "pa_seed": .053},
                                   Mock(), 24.)
        by = {p["feature"]: p for p in points}
        self.assertAlmostEqual(by["slowed_outer_wall"]["pa"], .085, delta=.0006)
        self.assertAlmostEqual(by["outer_wall"]["pa"], .065, delta=.0006)
        self.assertEqual(by["outer_wall"]["pa"], by["sparse_infill"]["pa"])
        self.assertAlmostEqual(by["solid_infill"]["pa"], .06, delta=.0006)
        self.assertEqual((by["solid_infill"]["flow"], by["solid_infill"]["chute_flow"]), (25.19, 24.))
        self.assertEqual({flow for flow, _ in strokes}, set(report["flows"]))
        self.assertEqual(sweep.wipe.call_count, (len(strokes) - 1) // chute.STROKES_PER_WIPE)


class CompanionTest(unittest.TestCase):
    def test_chute_run_skips_the_bed_and_restores_the_printer(self):
        loops = {c["feature"]: {k: c[k] for k in ("flow", "speed", "acceleration")} | {"corner_velocity": 0.}
                 for c in CONDITIONS}
        request = {"printer": "192.0.2.10", "slot": "1B", "material": "PETG", "kind": "adaptive_pa",
                   "source": "chute", "temperature_c": 240, "nozzle_mm": .4, "filament_diameter_mm": 1.75,
                   "max_flow_mm3_s": 26, "pa_seed": .053, "loops": loops, "layer_height_mm": .28,
                   "first_layer_height_mm": .2, "bed_temperature_c": 70}
        state = {"extruder": {"target": 0, "nozzle_diameter": .4, "pressure_advance": .04, "smooth_time": .04},
                 "heater_bed": {"target": 0}, "k2_stock_pa_capture": {"samples": 700},
                 "toolhead": {"homed_axes": "xyz", "max_accel": 20000, "max_accel_to_decel": 10000}}

        def read(route, body=None):
            if route == "/printer/gcode/help":
                return {"result": {"STOCK_PA_CAPTURE": "",
                                   "STOCK_PA_DIRECT_STROKE": "bounded stroke (host-defined limits)"}}
            self.assertEqual(route, "/printer/objects/query?configfile=settings")
            return {"result": {"status": {"configfile": {"settings": {"extruder": {"filament_diameter": 1.75}}}}}}

        def measure(sweep, conditions, stamp, report, request, update, peak_limit):
            self.assertEqual([c["feature"] for c in conditions], list(loops))
            report["searches"] = [{}]
            return [dict(c, pa=.06, selected_scores=[.05, .05], measured_flow=c["flow"]) for c in conditions]

        with tempfile.TemporaryDirectory() as output, patch("orca_auto_pa.Sweep") as factory, \
                patch("orca_auto_pa.prepare_slot") as prepare, patch("orca_auto_pa.measure_chute", side_effect=measure), \
                patch("orca_auto_pa.measure_walls") as walls:
            sweep = factory.return_value
            sweep.status.return_value = state
            sweep.read.side_effect = read
            sweep.folder = Path(output)
            sweep.run_name = "petg_b"
            result = orca_auto_pa.run_calibration("http://192.0.2.10:7125", Path(output), request, threading.Event(), Mock())
            walls.assert_not_called()
            prepare.assert_called_once_with(sweep, state, recover_unassigned=True)
            self.assertTrue(result["complete_grid"])
            self.assertEqual(result["source"], "chute")
            self.assertTrue(Path(result["report_file"]).name.endswith("_chute_adaptive_summary.json"))
            sent = [line for call in sweep.send.call_args_list for line in call.args]
            self.assertNotIn("START_PRINT", " ".join(sent))
            self.assertNotIn("M140 S0", sent)
            self.assertIn("SET_VELOCITY_LIMIT ACCEL=20000 ACCEL_TO_DECEL=10000", sent)
            sweep.park_after_purge.assert_called_once()


class RequestTest(unittest.TestCase):
    def test_source_is_only_for_adaptive_pa(self):
        with self.assertRaisesRegex(ValueError, "tower or in the purge chute"):
            orca_auto_pa.check_request({"printer": "192.0.2.10", "slot": "1A", "material": "PETG",
                                        "kind": "pressure_advance", "source": "chute"}, "192.0.2.10")
        with self.assertRaisesRegex(ValueError, "tower or in the purge chute"):
            orca_auto_pa.check_request({"printer": "192.0.2.10", "slot": "1A", "material": "PETG",
                                        "kind": "adaptive_pa", "source": "bed"}, "192.0.2.10")


if __name__ == "__main__":
    unittest.main()
