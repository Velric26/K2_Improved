import unittest

from features import PROCESS_KEYS, feature_loops, outer_wall_flow, setting, width_value

# A 0.6 mm nozzle process as Orca stores it (moved here from the plugin tests with the maths).
BOWL = {"layer_height": "0.3", "line_width": "0.62", "outer_wall_line_width": "0.62", "inner_wall_line_width": "0.62",
        "sparse_infill_line_width": "0.62", "internal_solid_infill_line_width": "0.62",
        "outer_wall_speed": "100", "inner_wall_speed": "150", "small_perimeter_speed": "50%",
        "sparse_infill_speed": "120", "internal_solid_infill_speed": "150", "gap_infill_speed": None,
        "default_acceleration": "12000", "outer_wall_acceleration": "5000", "inner_wall_acceleration": "5000",
        "sparse_infill_acceleration": "100%", "internal_solid_infill_acceleration": "100%",
        "machine_max_acceleration_extruding": "20000,20000"}


def process(**changes):
    return {**BOWL, **changes}


class ValueTest(unittest.TestCase):
    def test_orca_numbers_percentages_and_widths(self):
        self.assertEqual(setting("50%", 100.), 50.)
        self.assertIsNone(setting("50%"))
        self.assertEqual(setting("20000,20000"), 20000.)
        self.assertIsNone(setting("nil"))
        self.assertEqual(setting(["12"]), 12.)
        self.assertAlmostEqual(width_value(.4, "105%"), .42)
        self.assertAlmostEqual(width_value(.4, {"value": 105, "percent": True}), .42)
        self.assertEqual(width_value(.4, "0.45"), .45)

    def test_the_plugin_sends_every_setting_the_planner_reads(self):
        self.assertEqual(set(BOWL), set(PROCESS_KEYS))

    def test_outer_wall_flow_at_a_unit_flow_ratio(self):
        standard = process(layer_height="0.2", outer_wall_line_width="0.42", outer_wall_speed="200")
        self.assertAlmostEqual(outer_wall_flow(standard, .4), 15.0832, places=3)
        self.assertEqual(outer_wall_flow(process(outer_wall_speed="0"), .6), 0)
        with self.assertRaisesRegex(ValueError, "layer height"):
            outer_wall_flow(process(layer_height="0"), .6)


class FeatureLoopTest(unittest.TestCase):
    def test_loops_use_the_real_feature_settings(self):
        loops, notes = feature_loops(process(), .6, 23.)
        self.assertEqual(set(loops), {"outer_wall", "inner_wall", "slowed_outer_wall", "sparse_infill", "solid_infill"})
        self.assertAlmostEqual(loops["outer_wall"]["flow"], 16.6686, places=3)
        self.assertEqual((loops["inner_wall"]["flow"], loops["solid_infill"]["flow"]), (23., 23.))
        self.assertAlmostEqual(loops["slowed_outer_wall"]["speed"], 50.)
        self.assertAlmostEqual(loops["sparse_infill"]["flow"], 20.0023, places=3)
        self.assertEqual(loops["sparse_infill"]["acceleration"], 12000.)
        self.assertEqual(loops["outer_wall"]["acceleration"], 5000.)
        self.assertEqual(notes, [])

    def test_an_acceleration_with_one_flow_is_left_out(self):
        loops, notes = feature_loops(process(sparse_infill_speed="150"), .6, 23.)
        self.assertNotIn("sparse_infill", loops)
        self.assertNotIn("solid_infill", loops)
        self.assertIn("Orca ignores", notes[-1])

    def test_capped_infill_keeps_one_loop_and_pairs_with_gap_fill(self):
        # A 19 mm³/s filament caps sparse and solid infill to one flow; gap fill gives 12,000 mm/s² its second flow.
        loops, notes = feature_loops(process(gap_infill_speed="50"), .6, 19.)
        self.assertEqual({f for f, v in loops.items() if v["acceleration"] == 12000.}, {"sparse_infill", "gap_fill"})
        self.assertEqual(loops["sparse_infill"]["flow"], 19.)
        self.assertAlmostEqual(loops["gap_fill"]["flow"], 8.3343, places=3)
        self.assertIn("same flow and acceleration", notes[0])

    def test_gap_fill_is_left_out_when_its_acceleration_already_has_two_flows(self):
        loops, _ = feature_loops(process(gap_infill_speed="150"), .6, 23.)
        self.assertNotIn("gap_fill", loops)
        self.assertEqual({f for f, v in loops.items() if v["acceleration"] == 12000.}, {"sparse_infill", "solid_infill"})

    def test_a_lower_cap_slows_the_loops_down_to_it(self):
        free, _ = feature_loops(process(), .6, 100.)
        loops, _ = feature_loops(process(), .6, 18.)
        self.assertTrue(all(loop["flow"] <= 18. for loop in loops.values()))
        area = free["inner_wall"]["flow"] / free["inner_wall"]["speed"]
        self.assertEqual(loops["inner_wall"]["flow"], 18.)
        self.assertAlmostEqual(loops["inner_wall"]["speed"], 18. / area)

    def test_the_machine_limit_caps_accelerations(self):
        loops, _ = feature_loops(process(machine_max_acceleration_extruding="8000"), .6, 23.)
        self.assertEqual(loops["sparse_infill"]["acceleration"], 8000.)


if __name__ == "__main__":
    unittest.main()
