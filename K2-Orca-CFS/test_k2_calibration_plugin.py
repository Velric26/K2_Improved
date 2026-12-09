"""Offline tests for the Orca plugin's pure functions, with the orca module stubbed out."""

import hashlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

orca = types.ModuleType("orca")
orca.script = types.SimpleNamespace(ScriptPluginCapabilityBase=object)
orca.plugin = lambda cls: cls
orca.base = object
sys.modules.setdefault("orca", orca)

import k2_calibration_plugin as plugin  # noqa: E402

EDITED = types.SimpleNamespace(name="another preset", is_dirty=False)
PROCESS = {"layer_height": "0.2", "outer_wall_speed": "200"}
SLOT = {"slot": "1C", "name": "CFS 1C", "material": "ABS", "usable": True, "note": "", "max_flow_ceiling_mm3_s": 48}
EXTERNAL = {**SLOT, "slot": "EXT", "name": "External spool", "any_material": True}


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
        payload = plugin.request_for("pressure_advance", profile, SLOT, "192.0.2.10", .6, PROCESS)
        self.assertEqual((payload["kind"], payload["max_flow_mm3_s"], payload["pa_seed"], payload["process"]),
                         ("pressure_advance", 48., .045, PROCESS))
        self.assertNotIn("reader", payload)

    def test_max_flow_then_adaptive_pa_sends_the_raw_settings_and_seed(self):
        profile = plugin.calibration_profile(Preset(), EDITED)
        payload = plugin.request_for("flow_then_pa", profile, SLOT, "192.0.2.10", .6, PROCESS)
        self.assertEqual((payload["kind"], payload["temperature_c"], payload["pa_seed"]), ("flow_then_pa", 250, .045))
        self.assertEqual((payload["process"], payload["max_flow_mm3_s"]), (PROCESS, 48.))
        self.assertNotIn("process", plugin.request_for("max_flow", profile, SLOT, "192.0.2.10", .6, PROCESS))

    def test_chute_points_report_their_chute_flow(self):
        points = [{"feature": f, "acceleration": 5000, "flow": flow, "pa": .065, "selected_scores": [.04, .04],
                   "chute_flow": 21.3} for f, flow in (("outer_wall", 20.16), ("inner_wall", 21.84))]
        text, changes = plugin.describe_result("adaptive_pa", {"points": points}, {})
        self.assertIn("chute 21.3 mm³/s", text)
        self.assertIn("0.0650,20.16,5000", changes["adaptive_pressure_advance_model"])

    def test_an_unusable_or_different_slot_is_refused(self):
        profile = plugin.calibration_profile(Preset(), EDITED)
        for slot, message in (({**EXTERNAL, "usable": False, "note": "Load it from the K2 screen"},
                               "External spool cannot be used now. Load it from the K2 screen"),
                              ({**SLOT, "material": "PETG"}, "match")):
            with self.subTest(slot=slot), self.assertRaisesRegex(ValueError, message):
                plugin.request_for("pressure_advance", profile, slot, "192.0.2.10", .6, PROCESS)

    def test_the_external_spool_is_sent_like_a_slot(self):
        profile = plugin.calibration_profile(Preset(), EDITED)
        payload = plugin.request_for("pressure_advance", profile, EXTERNAL, "192.0.2.10", .6, PROCESS)
        self.assertEqual((payload["slot"], payload["material"]), ("EXT", "ABS"))
        self.assertEqual(plugin.material_warning(profile, EXTERNAL), "")

    def test_the_external_spool_fits_every_preset_with_a_warning(self):
        profile = plugin.calibration_profile(Preset(), EDITED)
        for label, text in (("PLA", "set as PLA, and this preset is ABS"), (None, "set without a material")):
            slot = {**EXTERNAL, "material": label}
            payload = plugin.request_for("pressure_advance", profile, slot, "192.0.2.10", .6, PROCESS)
            self.assertEqual(payload["material"], "ABS")
            self.assertIn(text, plugin.material_warning(profile, slot))
            self.assertIn("250 °C", plugin.material_warning(profile, slot))
        self.assertIn("s.any_material || s.material === preset.material", plugin.PAGE)

    def test_the_page_lists_every_slot_and_disables_those_that_do_not_fit(self):
        self.assertIn("for (const s of state.slots)", plugin.PAGE)
        self.assertIn("option.disabled = !fits(s, preset)", plugin.PAGE)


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
        result = {"candidate": .15, "selected_scores": [.04, .05], "capped": True, "report_file": "r.json",
                  "outer_wall_flow_mm3_s": 20.}
        text, changes = plugin.describe_result("pressure_advance", result, {"max_flow_mm3_s": 20.})
        self.assertEqual(changes, {"pressure_advance": "0.15", "enable_pressure_advance": "1"})
        for line in ("Outer-wall PA target: 20 mm³/s.", "Pressure advance: 0.1500", "speedup 0.0400, slowdown 0.0500", "PA LIMIT REACHED",
                     "PA report: r.json"):
            self.assertIn(line, text)

    def test_max_flow_links_its_report(self):
        text, _ = plugin.describe_result("max_flow", {**self.FLOW, "report_file": "flow.json"}, {})
        self.assertIn("Flow report: flow.json", text)


class FakeCompanion:
    """Stands in for the companion process and its HTTP API."""

    def __init__(self, archive, running=None, starts=True, api=plugin.REQUIRES_API):
        self.build = hashlib.sha256(archive.read_bytes()).hexdigest()[:12]
        self.running, self.starts, self.api = running, starts, api
        self.calls = []
        self.refuse_attach = 0

    def health(self, **changes):
        return {"build": self.build, "printer": "192.0.2.118", "api": self.api, "busy": False,
                "supported_nozzles_mm": [.4, .6], **changes}

    def companion(self, method, endpoint, payload=None, timeout=None):
        if self.running is None:
            raise ConnectionRefusedError("refused")
        if endpoint != "/health":
            self.calls.append(endpoint)
        if endpoint == "/shutdown":
            self.running = None
        elif endpoint == "/attach" and self.refuse_attach:
            self.refuse_attach -= 1
            self.running = None
            raise RuntimeError("The companion is stopping.")
        elif endpoint == "/slots":
            return {"slots": [SLOT], "nozzle_mm": .4}
        return self.running

    def popen(self, command, env, **options):
        self.calls.append("start")
        self.command = command
        if self.starts:
            self.running = self.health(printer=env["K2_PRINTER"])
        return types.SimpleNamespace(poll=lambda: None if self.starts else 1)


class CompanionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Path(folder.name) / "companion.pyz"
        self.archive.write_bytes(b"companion")

    def use(self, fake):
        for target, value in (("COMPANION", self.archive), ("companion", fake.companion)):
            patcher = patch.object(plugin, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, name, value in ((plugin.subprocess, "Popen", fake.popen), (plugin.time, "sleep", lambda s: None)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake

    def test_starts_a_missing_companion_with_the_allowed_command_and_attaches_to_it(self):
        fake = self.use(FakeCompanion(self.archive))
        self.assertEqual(plugin.ensure_companion("192.0.2.118")["printer"], "192.0.2.118")
        self.assertEqual(fake.calls, ["start", "/attach"])
        self.assertEqual(fake.command, plugin.companion_command())

    def test_reuses_its_own_companion_even_while_it_is_busy(self):
        fake = self.use(FakeCompanion(self.archive))
        fake.running = fake.health(busy=True)
        plugin.ensure_companion("192.0.2.118")
        self.assertEqual(fake.calls, ["/attach"])

    def test_replaces_an_idle_companion_of_another_version_or_printer(self):
        for changes in ({"build": "older"}, {"printer": "192.0.2.5"}, {"build": "older", "api": 4}):
            with self.subTest(changes):
                fake = self.use(FakeCompanion(self.archive))
                fake.running = fake.health(**changes)
                self.assertEqual(plugin.ensure_companion("192.0.2.118")["build"], fake.build)
                self.assertEqual(fake.calls, ["/shutdown", "start", "/attach"])

    def test_leaves_another_companion_alone_while_it_calibrates(self):
        fake = self.use(FakeCompanion(self.archive))
        fake.running = fake.health(build="older", busy=True)
        with self.assertRaisesRegex(RuntimeError, "still running"):
            plugin.ensure_companion("192.0.2.118")
        self.assertEqual(fake.calls, [])

    def test_starts_again_when_the_companion_was_just_closing(self):
        fake = self.use(FakeCompanion(self.archive))
        fake.running, fake.refuse_attach = fake.health(), 1
        plugin.ensure_companion("192.0.2.118")
        self.assertEqual(fake.calls, ["/attach", "start", "/attach"])

    def test_reports_a_companion_that_does_not_start_match_or_exist(self):
        self.use(FakeCompanion(self.archive, starts=False))
        with self.assertRaisesRegex(RuntimeError, "did not start"):
            plugin.ensure_companion("192.0.2.118")
        self.use(FakeCompanion(self.archive, api=plugin.REQUIRES_API + 1))
        with self.assertRaisesRegex(RuntimeError, "do not match"):
            plugin.ensure_companion("192.0.2.118")
        self.archive.unlink()
        with self.assertRaisesRegex(RuntimeError, "missing"):
            plugin.ensure_companion("192.0.2.118")

    def test_reads_the_spools_through_the_companion(self):
        self.use(FakeCompanion(self.archive))
        capability = plugin.AutoCalibrations()
        published = []
        capability.publish = lambda **changes: published.append(changes)
        capability.read_slots(.4, True, "192.0.2.118")
        self.assertTrue(published[-1]["calibration_supported"])
        self.assertEqual(published[-1]["printer"], "192.0.2.118")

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


class SettingsTest(unittest.TestCase):
    def test_the_raw_process_settings_are_sent_as_orca_stores_them(self):
        settings = plugin.process_settings(Bundle(layer_height=["0.3"], gap_infill_speed=None))
        self.assertEqual(set(settings), set(plugin.PROCESS_KEYS))
        self.assertEqual((settings["layer_height"], settings["small_perimeter_speed"], settings["gap_infill_speed"]),
                         ("0.3", "50%", None))

    def test_plugin_and_companion_read_the_same_settings(self):
        source = Path(__file__).resolve().parents[1] / "K2-Stock-KAMP-F021/stock-pa-adapter/features.py"
        text = source.read_text(encoding="utf-8")
        for key in plugin.PROCESS_KEYS:
            self.assertIn(f'"{key}"', text)

    def test_retraction_follows_the_printer_unless_the_filament_overrides(self):
        self.assertEqual(plugin.filament_retraction(Bundle(), Preset(**PETG)),
                         {"retraction_mm": 1.5, "retraction_speed_mm_s": 30.})
        override = plugin.filament_retraction(Bundle(), Preset(**{**PETG, "filament_retraction_length": ["0.8"]}))
        self.assertEqual(override["retraction_mm"], .8)


if __name__ == "__main__":
    unittest.main()
