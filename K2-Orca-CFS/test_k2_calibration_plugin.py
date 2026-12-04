"""Offline tests for the Orca plugin's pure functions, with the orca module stubbed out."""

import sys
import types
import unittest
from pathlib import Path

orca = types.ModuleType("orca")
orca.script = types.SimpleNamespace(ScriptPluginCapabilityBase=object)
orca.plugin = lambda cls: cls
orca.base = object
sys.modules.setdefault("orca", orca)

import k2_calibration_plugin as plugin  # noqa: E402

EDITED = types.SimpleNamespace(name="another preset", is_dirty=False)
LOOPS = {"outer_wall": {"flow": 25., "speed": 200., "acceleration": 5000.},
         "inner_wall": {"flow": 40., "speed": 300., "acceleration": 5000.}}
SLOT = {"slot": "1C", "material": "ABS", "usable": True, "max_flow_ceiling_mm3_s": 48}


class Preset:
    is_compatible = True
    name = "Creality CR ABS"
    file = "abs.json"
    is_dirty = False

    def __init__(self, **changes):
        self.values = {"filament_type": "ABS", "nozzle_temperature": ["250"], "filament_diameter": ["1.75"],
                       "filament_max_volumetric_speed": ["48"], "pressure_advance": ["0.045"],
                       "enable_pressure_advance": ["1"], "adaptive_pressure_advance": ["0"],
                       "adaptive_pressure_advance_model": [""], "nozzle_temperature_range_low": ["240"],
                       "nozzle_temperature_range_high": ["280"]}
        self.values.update(changes)

    def config_value(self, key):
        return self.values.get(key)


class ProfileTest(unittest.TestCase):
    def test_temperature_follows_the_filament_range(self):
        self.assertEqual(plugin.calibration_profile(Preset(), EDITED)["temperature"], 250)
        self.assertEqual(plugin.calibration_profile(Preset(nozzle_temperature=["250.0"]), EDITED)["temperature"], 250)
        for value in ("230", "290"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "240–280 °C range"):
                plugin.calibration_profile(Preset(nozzle_temperature=[value]), EDITED)

    def test_missing_range_allows_any_temperature(self):
        preset = Preset(nozzle_temperature=["265"], nozzle_temperature_range_low=None)
        self.assertEqual(plugin.calibration_profile(preset, EDITED)["temperature"], 265)

    def test_any_filament_type_is_accepted(self):
        for material in ("PLA", "PETG-CF", "ASA", "TPU"):
            with self.subTest(material=material):
                self.assertEqual(plugin.calibration_profile(Preset(filament_type=material), EDITED)["material"],
                                 material)

    def test_a_missing_or_odd_filament_type_is_rejected(self):
        for material in ("", "PLA SILK", None):
            with self.subTest(material=material), self.assertRaisesRegex(ValueError, "filament type"):
                plugin.calibration_profile(Preset(filament_type=material), EDITED)


class ColorTest(unittest.TestCase):
    def test_the_preset_colour_is_read_as_six_hex_digits(self):
        for stored, shown in ((["#72A530"], "#72a530"), ("#FFA800CC", "#ffa800"), (None, None), ([""], None),
                              (["red"], None), (["#12345"], None)):
            with self.subTest(stored=stored):
                self.assertEqual(plugin.filament_color(Preset(default_filament_colour=stored)), shown)

    def test_the_preset_default_colour_comes_before_a_project_colour(self):
        self.assertEqual(plugin.filament_color(Preset(default_filament_colour=["#3ACA00"],
                                                      filament_colour=["#F2754E"])), "#3aca00")
        self.assertEqual(plugin.filament_color(Preset(filament_colour=["#F2754E"])), "#f2754e")

    def test_the_page_draws_a_square_in_both_dropdowns(self):
        for picker in ('id="preset-color"', 'id="slot-color"', "paint('preset', preset?.color)",
                       "paint('slot', slot?.color)", "appearance: base-select",
                       "entry(p.name + temperature, p.name, p.color)", "entry(label, s.slot, s.color)"):
            self.assertIn(picker, plugin.PAGE)


class RequestTest(unittest.TestCase):
    def test_auto_pa_accepts_a_preset_with_an_adaptive_model(self):
        profile = plugin.calibration_profile(Preset(adaptive_pressure_advance=["1"]), EDITED)
        payload = plugin.request_for("pressure_advance", profile, SLOT, "192.0.2.10", .6, 20., 0.)
        self.assertEqual((payload["kind"], payload["max_flow_mm3_s"], payload["pa_seed"]), ("pressure_advance", 20., .045))
        self.assertNotIn("reader", payload)

    def test_max_flow_then_adaptive_pa_sends_loops_and_seed(self):
        profile = plugin.calibration_profile(Preset(), EDITED)
        payload = plugin.request_for("flow_then_pa", profile, SLOT, "192.0.2.10", .6, 0., 0., loops=LOOPS)
        self.assertEqual((payload["kind"], payload["temperature_c"], payload["pa_seed"]), ("flow_then_pa", 250, .045))
        self.assertEqual(payload["loops"], LOOPS)

    def test_chute_points_report_their_chute_flow(self):
        points = [{"feature": f, "acceleration": 5000, "flow": flow, "pa": .065, "selected_scores": [.04, .04],
                   "chute_flow": 21.3} for f, flow in (("outer_wall", 20.16), ("inner_wall", 21.84))]
        text, changes = plugin.describe_result("adaptive_pa", {"points": points}, {})
        self.assertIn("chute 21.3 mm³/s", text)
        self.assertIn("0.0650,20.16,5000", changes["adaptive_pressure_advance_model"])

    def test_an_unusable_or_different_slot_is_refused(self):
        profile = plugin.calibration_profile(Preset(), EDITED)
        for slot, message in (({**SLOT, "usable": False}, "cannot feed"), ({**SLOT, "material": "PETG"}, "match")):
            with self.subTest(slot=slot), self.assertRaisesRegex(ValueError, message):
                plugin.request_for("pressure_advance", profile, slot, "192.0.2.10", .6, 20., 0.)

    def test_the_page_lists_every_slot_and_disables_those_that_do_not_fit(self):
        self.assertIn("for (const s of state.slots)", plugin.PAGE)
        self.assertIn("option.disabled = !fits(s, preset)", plugin.PAGE)

    def test_auto_pa_uses_the_slot_flow_limit(self):
        profile = plugin.calibration_profile(Preset(filament_max_volumetric_speed=["60"]), EDITED)
        with self.assertRaisesRegex(ValueError, "up to 48"):
            plugin.request_for("pressure_advance", profile, SLOT, "192.0.2.10", .6, 60., 0.)


class DescribeTest(unittest.TestCase):
    FLOW = {"recommended_mm3_s": 30, "below_cutoff_mm3_s": 29, "below_cutoff_median_abs_iq": .9,
            "boundary_median_abs_iq": 1.1}

    def test_combined_result_applies_flow_and_adaptive_model(self):
        adaptive = {"points": [{"feature": feature, "acceleration": 5000, "flow": flow, "pa": .05,
                                "selected_scores": [.1, .1], "measured_flow": flow * .97}
                               for feature, flow in (("outer_wall", 16.67), ("inner_wall", 23.))],
                    "complete_grid": True}
        text, changes = plugin.describe_result(
            "flow_then_pa", {"max_flow": self.FLOW, "adaptive_pa": adaptive, "pa_state": "complete", "pa_message": ""}, {})
        self.assertIn("Auto Adaptive PA with flows capped", text)
        self.assertEqual(changes["filament_max_volumetric_speed"], "30")
        self.assertEqual(changes["adaptive_pressure_advance"], "1")
        self.assertIn("0.0500,16.67,5000", changes["adaptive_pressure_advance_model"])

    def test_skipped_adaptive_step_still_reports_max_flow(self):
        text, changes = plugin.describe_result(
            "flow_then_pa", {"max_flow": self.FLOW, "adaptive_pa": None, "pa_state": "skipped",
                             "pa_message": "Adaptive PA was skipped."}, {})
        self.assertTrue(text.endswith("Adaptive PA was skipped."))
        self.assertEqual(list(changes), ["filament_max_volumetric_speed"])

    def test_auto_pa_reports_its_pa_scores_report_and_a_limit(self):
        result = {"candidate": .15, "selected_scores": [.04, .05], "capped": True, "report_file": "r.json"}
        text, changes = plugin.describe_result("pressure_advance", result, {"max_flow_mm3_s": 20.})
        self.assertEqual(changes, {"pressure_advance": "0.15", "enable_pressure_advance": "1"})
        for line in ("Pressure advance: 0.1500", "speedup 0.0400, slowdown 0.0500", "PA LIMIT REACHED",
                     "PA report: r.json"):
            self.assertIn(line, text)

    def test_max_flow_links_its_report(self):
        text, _ = plugin.describe_result("max_flow", {**self.FLOW, "report_file": "flow.json"}, {})
        self.assertIn("Flow report: flow.json", text)


class HealthTest(unittest.TestCase):
    def read_slots(self, api):
        replies = {"/health": {"printer": "192.0.2.118", "supported_nozzles_mm": [.4, .6]},
                   "/slots": {"slots": [SLOT], "nozzle_mm": .4}}
        if api is not None:
            replies["/health"]["api"] = api
        capability = plugin.AutoCalibrations()
        published = []
        capability.publish = lambda **changes: published.append(changes)
        original = plugin.companion
        plugin.companion = lambda method, endpoint, payload=None: replies[endpoint]
        try:
            capability.read_slots(.4, True)
        finally:
            plugin.companion = original
        return published[-1]

    def test_the_companion_api_must_match_the_plugin(self):
        self.assertTrue(self.read_slots(plugin.REQUIRES_API)["calibration_supported"])
        self.assertIn("companion is older", self.read_slots(None)["status"])
        self.assertIn("older K2 Calibration plugin", self.read_slots(plugin.REQUIRES_API + 1)["status"])

    def test_plugin_and_companion_declare_the_same_api(self):
        source = Path(__file__).resolve().parents[1] / "K2-Stock-KAMP-F021/stock-pa-adapter/orca_auto_pa.py"
        self.assertIn(f"API_VERSION = {plugin.REQUIRES_API}", source.read_text(encoding="utf-8").splitlines())


class PollingTest(unittest.TestCase):
    JOB = "/calibrations/" + "a" * 32

    def run_job(self, replies, clock):
        calls = []

        def companion(method, endpoint, payload=None):
            calls.append(method)
            reply = replies.pop(0)
            if isinstance(reply, (int, float)):
                clock[0] += reply
                raise TimeoutError("timed out")
            return reply

        capability = plugin.AutoCalibrations()
        statuses = []
        capability.publish = lambda **changes: statuses.append(changes.get("status"))
        originals = plugin.companion, plugin.time.monotonic, plugin.time.sleep
        plugin.companion, plugin.time.monotonic, plugin.time.sleep = companion, lambda: clock[0], lambda s: None
        try:
            capability.run({"kind": "auto_pa"}, {"name": "x"})
        finally:
            plugin.companion, plugin.time.monotonic, plugin.time.sleep = originals
        return calls, statuses

    def test_missed_polls_do_not_cancel_the_printer_job(self):
        clock = [0.]

        start = {"id": "a" * 32, "state": "running"}
        replies = [start, 30, 30, 30, {"state": "canceled", "message": "done"}]
        calls, statuses = self.run_job(replies, clock)
        self.assertNotIn("DELETE", calls)
        self.assertTrue(any(s and s.startswith("Waiting for the K2 companion") for s in statuses))

    def test_long_lost_contact_cancels_and_reports(self):
        clock = [0.]

        replies = [{"id": "a" * 32, "state": "running"}, 70, 70, {"state": "canceled"}]
        calls, statuses = self.run_job(replies, clock)
        self.assertEqual(calls[-1], "DELETE")
        self.assertTrue(statuses[-2].startswith("Calibration could not finish. Lost contact"))


if __name__ == "__main__":
    unittest.main()


# The resolved settings of the 0.30 mm K2 0.6 nozzle process used for real prints.
BOWL = {"layer_height": "0.3", "line_width": "0.62", "outer_wall_line_width": "0.62", "inner_wall_line_width": "0.62",
        "sparse_infill_line_width": "0.62", "internal_solid_infill_line_width": "0.62",
        "outer_wall_speed": "100", "inner_wall_speed": "150", "small_perimeter_speed": "50%",
        "sparse_infill_speed": "120", "internal_solid_infill_speed": "150",
        "default_acceleration": "12000", "outer_wall_acceleration": "5000", "inner_wall_acceleration": "5000",
        "sparse_infill_acceleration": "100%", "internal_solid_infill_acceleration": "100%",
        "machine_max_acceleration_extruding": "20000,20000", "default_jerk": "12", "outer_wall_jerk": "8",
        "inner_wall_jerk": "8", "infill_jerk": "12", "travel_speed": "500", "travel_acceleration": "12000",
        "accel_to_decel_enable": "1", "accel_to_decel_factor": "100%", "wall_sequence": "inner-outer-inner wall",
        "print_flow_ratio": "1", "retraction_length": "1.5", "retraction_speed": "30", "deretraction_speed": "30",
        "retract_restart_extra": "0", "z_hop": "0.4", "wipe": "1", "wipe_distance": "2", "retract_before_wipe": "70%"}
PETG = {"filament_flow_ratio": ["0.97"], "fan_min_speed": ["10"], "fan_max_speed": ["30"],
        "fan_cooling_layer_time": ["30"], "slow_down_layer_time": ["1"], "close_fan_the_first_x_layers": ["1"],
        "additional_cooling_fan_speed": ["0"], "filament_retraction_length": ["nil"], "textured_plate_temp": ["70"]}


class Bundle:
    def __init__(self, **changes):
        self.values = {**BOWL, **changes}

    def full_config_value(self, key):
        return self.values.get(key)


class FeatureLoopTest(unittest.TestCase):
    def test_loops_use_the_real_feature_settings(self):
        loops, notes = plugin.feature_loops(Bundle(), .6, 23.)
        self.assertEqual(set(loops), {"outer_wall", "inner_wall", "slowed_outer_wall", "sparse_infill", "solid_infill"})
        self.assertAlmostEqual(loops["outer_wall"]["flow"], 16.6686, places=3)
        self.assertEqual((loops["inner_wall"]["flow"], loops["solid_infill"]["flow"]), (23., 23.))
        self.assertAlmostEqual(loops["slowed_outer_wall"]["speed"], 50.)
        self.assertAlmostEqual(loops["sparse_infill"]["flow"], 20.0023, places=3)
        self.assertEqual(loops["sparse_infill"]["acceleration"], 12000.)
        self.assertEqual(loops["outer_wall"]["acceleration"], 5000.)
        self.assertEqual(notes, [])

    def test_an_acceleration_with_one_flow_is_left_out(self):
        loops, notes = plugin.feature_loops(Bundle(sparse_infill_speed="150"), .6, 23.)
        self.assertNotIn("sparse_infill", loops)
        self.assertNotIn("solid_infill", loops)
        self.assertIn("Orca ignores", notes[-1])

    def test_capped_infill_keeps_one_loop_and_pairs_with_gap_fill(self):
        # A 19 mm³/s filament caps sparse and solid infill to one flow; gap fill gives 12,000 mm/s² its second flow.
        loops, notes = plugin.feature_loops(Bundle(gap_infill_speed="50"), .6, 19.)
        self.assertEqual({f for f, v in loops.items() if v["acceleration"] == 12000.}, {"sparse_infill", "gap_fill"})
        self.assertEqual(loops["sparse_infill"]["flow"], 19.)
        self.assertAlmostEqual(loops["gap_fill"]["flow"], 8.3343, places=3)
        self.assertIn("same flow and acceleration", notes[0])

    def test_gap_fill_is_left_out_when_its_acceleration_already_has_two_flows(self):
        loops, _ = plugin.feature_loops(Bundle(gap_infill_speed="150"), .6, 23.)
        self.assertNotIn("gap_fill", loops)
        self.assertEqual({f for f, v in loops.items() if v["acceleration"] == 12000.}, {"sparse_infill", "solid_infill"})

    def test_retraction_follows_the_printer_unless_the_filament_overrides(self):
        self.assertEqual(plugin.filament_retraction(Bundle(), Preset(**PETG)),
                         {"retraction_mm": 1.5, "retraction_speed_mm_s": 30.})
        override = plugin.filament_retraction(Bundle(), Preset(**{**PETG, "filament_retraction_length": ["0.8"]}))
        self.assertEqual(override["retraction_mm"], .8)


if __name__ == "__main__":
    unittest.main()
