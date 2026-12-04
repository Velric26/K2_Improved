import math
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from printer import Printer
from run_max_flow import COMMAND, MAX_PROBES, MIN_FLOW, STEP_SECONDS, MaxFlowRun, probe_ceiling, search_current
from test_fakes import EXTRUDER, FakeMoonraker


def capture(flows, iq):
    area = math.pi * (.875 ** 2)
    feeds = [flow / area for flow in flows]
    segments = [[flow, i * STEP_SECONDS, (i + 1) * STEP_SECONDS] for i, flow in enumerate(flows)]
    return {"mode": "servo_current", "planned_segments": segments, "filament_feed_mm_s": feeds,
            "moves": [[start, STEP_SECONDS, speed, 0] for (_, start, _), speed in zip(segments, feeds)],
            "motor_current": [[start + 8 + i / 4, -iq(flow), 0] for flow, start, _ in segments for i in range(31)],
            "motor_missed": 0}


class MaxFlowTest(unittest.TestCase):
    def test_limits_and_supported_profiles_are_checked_before_preparation(self):
        sweep = Mock(slot="D", material="ABS")
        self.assertEqual(MaxFlowRun(sweep, 1.75, Mock(), EXTRUDER).ceiling, 40)
        self.assertEqual(probe_ceiling("A", "PETG"), 29)
        self.assertEqual(probe_ceiling("C", "PETG"), 30)
        self.assertEqual(probe_ceiling("C", "ABS"), 40)
        self.assertEqual(probe_ceiling("C", "ABS", .6), 48)
        self.assertEqual(probe_ceiling("C", "PETG", .6), 30)
        with self.assertRaisesRegex(RuntimeError, "diameter"):
            MaxFlowRun(sweep, 2.85, Mock(), EXTRUDER)
        with self.assertRaisesRegex(RuntimeError, "extrusion-only"):
            MaxFlowRun(sweep, 1.75, Mock(), {**EXTRUDER, "max_extrude_only_distance": 260})

    def test_without_a_model_two_points_set_the_line(self):
        # Current rises .03 per mm³/s and crosses 1.0 at 33.3.
        probe = Mock(side_effect=lambda flow: .03 * flow)
        result = search_current(probe, 40)
        calls = [call.args[0] for call in probe.call_args_list]
        self.assertEqual(calls[:2], [15, 25])
        self.assertEqual(calls[2], 33)
        self.assertEqual((result["below_cutoff_mm3_s"], result["recommended_mm3_s"]), (33, 34))
        self.assertLessEqual(len(calls), 5)

    def test_model_prediction_goes_straight_to_the_crossing(self):
        probe = Mock(side_effect=lambda flow: .03 * flow)
        result = search_current(probe, 40, prior=(0., .03))
        self.assertEqual([call.args[0] for call in probe.call_args_list], [15, 33, 34, 32])
        self.assertEqual(result["recommended_mm3_s"], 34)

    def test_model_slope_is_corrected_by_the_first_probe(self):
        # The model slope is right but this spool sits higher, so the crossing moves down to 29.5.
        probe = Mock(side_effect=lambda flow: .115 + .03 * flow)  # crosses 1.0 at 29.5
        result = search_current(probe, 40, prior=(0., .03))
        self.assertEqual([call.args[0] for call in probe.call_args_list][:2], [15, 29])
        self.assertEqual(result["recommended_mm3_s"], 30)

    def test_moves_down_and_catches_a_one_step_dip(self):
        readings = {15: .51, 24: 1.038, 23: .999, 22: 1.044, 21: .943}
        probe = Mock(side_effect=readings.__getitem__)
        result = search_current(probe, 29, prior=(0., .049))
        self.assertEqual([call.args[0] for call in probe.call_args_list], [15, 24, 23, 22, 21])
        self.assertEqual(result["recommended_mm3_s"], 22)
        self.assertEqual(result["below_cutoff_mm3_s"], 21)

    def test_budget_and_ceiling_without_an_adjacent_crossing(self):
        low = Mock(return_value=.99)
        self.assertEqual(search_current(low, 29)["reason"], "current_below_threshold")
        self.assertLessEqual(low.call_count, MAX_PROBES)
        self.assertEqual(low.call_args.args, (29,))
        self.assertEqual(search_current(lambda _flow: .1, 29)["reason"], "current_below_threshold")
        top = search_current(lambda flow: 1.01 if flow == 29 else .99, 29)
        self.assertEqual(top["recommended_mm3_s"], 29)
        self.assertEqual(top["below_cutoff_mm3_s"], 28)
        hit = Mock(return_value=1.)
        self.assertEqual(search_current(hit, 29)["reason"], "unbracketed_current")
        self.assertEqual([call.args[0] for call in hit.call_args_list], list(range(15, MIN_FLOW - 1, -1)))

    def test_initial_threshold_hit_requires_a_measured_lower_neighbor(self):
        probe = Mock(side_effect={15: 1.11, 14: 1.0, 13: .99995, 12: .91}.__getitem__)
        result = search_current(probe, 29)
        self.assertEqual([call.args[0] for call in probe.call_args_list], [15, 14, 13, 12])
        self.assertEqual(result["recommended_mm3_s"], 14)
        self.assertEqual(result["below_cutoff_mm3_s"], 13)
        self.assertEqual(result["below_cutoff_median_abs_iq"], .99995)

    def test_run_uses_and_updates_the_saved_model(self):
        with tempfile.TemporaryDirectory() as folder:
            sweep = Printer(FakeMoonraker(loaded="C"), "C", "ABS", 250, Path(folder))
            first = MaxFlowRun(sweep, 1.75, Mock(), EXTRUDER, nozzle_mm=.6)
            line = lambda flow: .035 * flow - .0675  # crosses 1.0 at 30.5
            with patch.object(first, "probe", side_effect=lambda _r, _n, flow: line(flow)):
                result = first.run(48)
            self.assertEqual(result["prediction"], {"source": "two_point"})
            self.assertEqual(result["recommended_mm3_s"], 31)
            self.assertAlmostEqual(result["measured_line"]["iq_per_mm3_s"], .035)
            second = MaxFlowRun(sweep, 1.75, Mock(), EXTRUDER, nozzle_mm=.6)
            with patch.object(second, "probe", side_effect=lambda _r, _n, flow: line(flow)) as probe:
                again = second.run(48)
            self.assertEqual(again["prediction"]["source"], "model")
            self.assertAlmostEqual(again["prediction"]["cutoff_mm3_s"], 30, delta=1)
            self.assertEqual([call.args[2] for call in probe.call_args_list][:2], [15, 30])
            self.assertEqual(again["recommended_mm3_s"], 31)

    def test_run_sends_one_bounded_probe_at_a_time_and_saves_captures(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = FakeMoonraker(loaded="A")
            fake.send("M109 S240")
            traces = lambda flow: .045 * flow + .05  # crosses 1.0 at 21.1
            flows = iter((15, 25, 21, 22, 20))
            fake.capture = lambda name, state: capture((next(flows),), traces)
            report = {"strokes": 0}
            result = MaxFlowRun(Printer(fake, "A", "PETG", 240, Path(folder)), 1.75, Mock(), EXTRUDER,
                                nozzle_mm=.6).run(24, report, "t")
            self.assertIs(result, report)
            self.assertEqual(fake.sent.count("BOX_NOZZLE_CLEAN"), 4)
            self.assertEqual((result["recommended_mm3_s"], result["tested_through_mm3_s"], result["strokes"]), (22, 25, 5))
            self.assertEqual(result["steps"][2]["settled_motor_samples"], 31)
            commands = fake.lines(COMMAND)
            self.assertEqual([int(re.search(r"FLOW=(\d+)", command)[1]) for command in commands], [15, 25, 21, 22, 20])
            self.assertTrue(all(command.startswith(COMMAND + " NAME=a_mf_t_") for command in commands))
            self.assertTrue(all((Path(folder) / row["capture"]).is_file() for row in result["steps"]))
            self.assertEqual(fake.removed, [row["capture"] for row in result["steps"]])

    def test_bad_motor_samples_stop_the_search(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = FakeMoonraker(loaded="A")
            fake.capture = lambda name, state: {**capture((15,), lambda _flow: .7), "motor_current": []}
            result = MaxFlowRun(Printer(fake, "A", "PETG", 240, Path(folder)), 1.75, Mock(), EXTRUDER).run(24)
            self.assertEqual((result["reason"], result["unusable_flow_mm3_s"]), ("unusable_current", 15))
            self.assertIsNone(result["recommended_mm3_s"])
            self.assertEqual(len(fake.lines(COMMAND)), 1)

if __name__ == "__main__":
    unittest.main()
