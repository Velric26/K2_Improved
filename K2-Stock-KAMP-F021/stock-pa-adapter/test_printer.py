import ast
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from printer import ADAPTER_VERSION, SENSOR, Moonraker, Printer, external_loaded, require_adapter
from test_fakes import FakeMoonraker

HERE = Path(__file__).resolve().parent
HOST = "http://192.0.2.118:7125"


def printer_functions(path):
    """The module-level functions of a printer extra, which imports from Klipper and cannot be imported here."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    namespace = {"subprocess": subprocess}
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace


def printer(fake=None, slot="B", temperature=240, folder=HERE):
    return Printer(fake or FakeMoonraker(), slot, "PETG", temperature, folder)


class MoonrakerTest(unittest.TestCase):
    def test_captures_are_saved_on_the_pc_before_the_printer_copy_is_deleted(self):
        with tempfile.TemporaryDirectory() as folder:
            moonraker = Moonraker(HOST)
            moonraker.read = Mock(return_value={"samples": [1]})
            saved = []
            moonraker.remove_capture = Mock(side_effect=lambda name: saved.append((Path(folder) / name).is_file()))
            data = moonraker.download_capture("stock_pa_direct_x.json", Path(folder), feed=2)
            moonraker.read.assert_called_once_with("/server/files/config/stock_pa_direct_x.json", timeout=8)
            self.assertEqual(json.loads((Path(folder) / "stock_pa_direct_x.json").read_text()), data)
            self.assertEqual(data, {"samples": [1], "feed": 2})
            self.assertEqual(saved, [True])

    def test_removing_a_capture_deletes_it_through_moonraker_and_tolerates_errors(self):
        moonraker = Moonraker(HOST + "/")
        with patch("printer.urlopen") as opened:
            moonraker.remove_capture("stock_pa_direct_x.json")
            request = opened.call_args.args[0]
            self.assertEqual((request.get_method(), request.full_url),
                             ("DELETE", HOST + "/server/files/config/stock_pa_direct_x.json"))
            opened.side_effect = OSError("offline")
            with patch("builtins.print") as printed:
                moonraker.remove_capture("stock_pa_direct_x.json")
            self.assertIn("Could not delete", printed.call_args.args[0])


class AdapterTest(unittest.TestCase):
    def test_companion_and_printer_extras_agree_on_the_adapter_version(self):
        source = (HERE / "k2_stock_pa_capture.py").read_text(encoding="utf-8")
        self.assertIn(f"ADAPTER_VERSION = {ADAPTER_VERSION}", source.splitlines())

    def test_a_missing_or_different_adapter_is_refused(self):
        require_adapter({"k2_stock_pa_capture": {"adapter_version": ADAPTER_VERSION, "firmware_tested": True}})
        with self.assertRaisesRegex(RuntimeError, "not been tested on firmware 1.2.0.0"):
            require_adapter({"k2_stock_pa_capture": {"adapter_version": ADAPTER_VERSION, "firmware": "1.2.0.0",
                                                     "firmware_tested": False}})
        for status, installed in (({}, 0), ({"k2_stock_pa_capture": {"samples": 9}}, 0),
                                  ({"k2_stock_pa_capture": {"adapter_version": 99}}, 99)):
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, f"is version {installed}, but"):
                require_adapter(status)

    def test_both_printer_modules_read_and_allow_firmware_the_same_way(self):
        for name in ("k2_stock_pa_capture.py", "../k2_chamber_bang_bang.py"):
            with self.subTest(module=name):
                functions = printer_functions(HERE / name)
                run = Mock(return_value=Mock(stdout="version=1.1.8.3\n"))
                with patch.object(subprocess, "run", run):
                    self.assertEqual(functions["firmware_version"](), "1.1.8.3")
                self.assertEqual(run.call_args.args[0], ["/usr/sbin/fw_printenv", "version"])
                run = Mock(side_effect=[OSError("missing"), Mock(stdout="version=1.1.9.0")])
                with patch.object(subprocess, "run", run):
                    self.assertEqual(functions["firmware_version"](), "1.1.9.0")
                with patch.object(subprocess, "run", Mock(side_effect=OSError("missing"))):
                    self.assertIsNone(functions["firmware_version"]())
                with patch.object(subprocess, "run", Mock(return_value=Mock(stdout="## Error: version not found"))):
                    self.assertIsNone(functions["firmware_version"]())
                config = Mock(get=Mock(return_value=" 1.1.9.0, 1.2.0.0 "))
                self.assertEqual(functions["allowed_firmware"](config, ("1.1.8.3",)), ("1.1.8.3", "1.1.9.0", "1.2.0.0"))
                config.get.assert_called_once_with("allow_firmware", "")

    def test_printer_adapter_holds_no_calibration_constants(self):
        source = (HERE / "k2_stock_pa_direct.py").read_text(encoding="utf-8")
        names = {target.id for node in ast.parse(source).body if isinstance(node, ast.Assign)
                 for target in node.targets if isinstance(target, ast.Name)}
        for name in ("STROKE_PROFILES", "EQUIVALENT_CODES", "MAP_FLOWS", "ABS_06_CEILING",
                     "PA_STROKE_LIMIT", "MAX_TEST_FLOW", "SERIES_FLOWS"):
            self.assertNotIn(name, names)
        for code in ("000003", "000004", "007001"):
            self.assertNotIn(code, source)


class PrinterTest(unittest.TestCase):
    def test_parking_exits_chute_along_y_before_crossing_x(self):
        fake = FakeMoonraker()
        head = printer(fake)
        head.park_after_purge(fake.status())
        self.assertEqual(fake.sent[2:8], ["M220 S100", "G90", "G1 X115.000000 Y291.500000 Z12.000000 F600",
                                          "G1 Y130.000000 F2400", "G1 X130.000000 F2400", "M400"])
        self.assertEqual(fake.sent[-1], "RESTORE_GCODE_STATE NAME=k2_calibration_park MOVE=0")
        fake.sent.clear()
        head.park_after_purge(fake.status())
        self.assertEqual(fake.sent, [])

    def test_each_stroke_needs_the_slot_loaded_at_the_chute_and_at_temperature(self):
        fake = FakeMoonraker()
        head = printer(fake)
        with self.assertRaisesRegex(RuntimeError, "temperature"):
            head.check_ready()
        fake.send("M109 S240")
        head.check_ready()
        fake.state["toolhead"]["position"][1] = 200
        with self.assertRaisesRegex(RuntimeError, "purge position"):
            head.check_ready()
        fake.state["toolhead"]["position"][1] = 291.5
        fake.state["box"]["T1"]["filament"] = "A"
        with self.assertRaisesRegex(RuntimeError, "slot 1B"):
            head.check_ready()
        fake.state["print_stats"]["state"] = "printing"
        with self.assertRaisesRegex(RuntimeError, "no longer idle"):
            head.check_ready()

    def test_cfs_material_must_match_the_slot(self):
        fake = FakeMoonraker()
        head = Printer(fake, "C", "ABS", 280, HERE)
        head.check_slot(fake.status())
        self.assertEqual(head.material_code, "007001")
        with self.assertRaisesRegex(RuntimeError, "Expected PETG in connected CFS slot 1C"):
            Printer(fake, "C", "PETG", 240, HERE).check_slot(fake.status())


class ExternalSpoolTest(unittest.TestCase):
    def spool(self, fake, material="PLA"):
        return Printer(fake, "EXT", material, 220, HERE)

    def test_only_a_strand_loaded_from_the_external_spool_counts(self):
        self.assertTrue(external_loaded(FakeMoonraker(loaded="EXT").state))
        self.assertFalse(external_loaded(FakeMoonraker(loaded="B").state))
        self.assertFalse(external_loaded(FakeMoonraker(loaded=None).state))
        # After a restart the CFS forgets slot B, but the nozzle still holds slot B's material.
        forgotten = FakeMoonraker(loaded="B").state
        forgotten["box"]["T1"]["filament"] = "None"
        self.assertFalse(external_loaded(forgotten))
        # Its type and colour are typed on the K2 screen and can be corrected after loading.
        relabelled = FakeMoonraker(loaded="EXT").state
        relabelled["filament_rack"]["material_type"] = "000003"
        self.assertTrue(external_loaded(relabelled))
        # A second CFS unit feeding the nozzle is not the external spool either.
        second = FakeMoonraker(loaded="EXT").state
        second["box"]["T2"] = {"filament": "A"}
        self.assertFalse(external_loaded(second))

    def test_it_needs_to_be_loaded_but_takes_any_preset(self):
        for material in ("PLA", "PETG"):
            spool = self.spool(FakeMoonraker(loaded="EXT"), material)
            spool.check_slot(spool.status())
            self.assertEqual(spool.material_code, "000001")
        with self.assertRaisesRegex(RuntimeError, "Load the external spool"):
            self.spool(FakeMoonraker()).check_slot(FakeMoonraker(loaded="B").state)

    def test_preparation_only_heats_and_wipes(self):
        fake = FakeMoonraker(loaded="EXT")
        self.spool(fake).prepare_slot(fake.status())
        self.assertEqual(fake.sent, ["BOX_GO_TO_EXTRUDE_POS", "M400", "M109 S220", "BOX_NOZZLE_CLEAN",
                                     "BOX_GO_TO_EXTRUDE_POS", "M109 S220", "M400"])

    def test_a_cfs_slot_is_refused_while_it_is_loaded(self):
        fake = FakeMoonraker(loaded="EXT")
        with self.assertRaisesRegex(RuntimeError, "Unload it from the K2 screen"):
            printer(fake).prepare_slot(fake.status())
        self.assertEqual(fake.sent, [])

    def test_the_printer_adapter_checks_the_same_source(self):
        loaded = printer_functions(HERE / "k2_stock_pa_direct.py")["source_loaded"]
        for source in ("B", "EXT"):
            box = FakeMoonraker(loaded=source).state["box"]
            self.assertEqual([slot for slot in ("A", "B", "C", "D", "EXT") if loaded(box, slot)], [source])
        box = FakeMoonraker(loaded="B").state["box"]
        box["map"]["T1B"] = "T1A"
        self.assertFalse(loaded(box, "B"))


class PrepareSlotTest(unittest.TestCase):
    def test_preparation_unloads_and_loads_the_selected_stock_slot(self):
        fake = FakeMoonraker(loaded="A")
        fake.status = Mock(side_effect=[{SENSOR: {"filament_detected": False}}, FakeMoonraker(loaded="D").state])
        state = FakeMoonraker(loaded="A").state
        Printer(fake, "D", "ABS", 280, HERE).prepare_slot(state, recover_unassigned=False)
        self.assertLess(fake.sent.index("BOX_QUIT_MATERIAL"), fake.sent.index("BOX_LOAD_MATERIAL_EXTRUDE_MATERIAL TNN=T1D"))
        self.assertIn("BOX_LOAD_MATERIAL_MATERIAL_FLUSH TNN=T1D", fake.sent)
        self.assertIn("BOX_NOZZLE_CLEAN", fake.sent)
        self.assertEqual(fake.sent[-2:], ["M109 S280", "M400"])

    def test_unassigned_cfs_filament_is_recovered_before_loading(self):
        loaded = FakeMoonraker(loaded="C").state
        state = FakeMoonraker(loaded=None).state
        state["toolhead"]["homed_axes"] = ""
        state[SENSOR]["filament_detected"] = True
        fake = FakeMoonraker()
        fake.status = Mock(side_effect=[{SENSOR: {"filament_detected": False}}, loaded, loaded])
        Printer(fake, "C", "ABS", 230, HERE).prepare_slot(state)
        self.assertIn("G28", fake.sent)
        self.assertEqual(fake.sent[4:8], ["BOX_LOAD_MATERIAL_HEATING", "BOX_LOAD_MATERIAL_CUT_MATERIAL",
                                          "BOX_LOAD_MATERIAL_RETRUDE_MATERIAL", "M400"])
        self.assertLess(fake.sent.index("BOX_LOAD_MATERIAL_RETRUDE_MATERIAL"),
                        fake.sent.index("BOX_LOAD_MATERIAL_EXTRUDE_MATERIAL TNN=T1C"))
        self.assertNotIn("BOX_QUIT_MATERIAL", fake.sent)

    def test_recovery_stops_if_filament_still_blocks_the_sensor(self):
        state = FakeMoonraker(loaded=None).state
        state[SENSOR]["filament_detected"] = True
        fake = FakeMoonraker()
        fake.status = Mock(return_value=state)
        head = Printer(fake, "C", "ABS", 230, HERE)
        with self.assertRaisesRegex(RuntimeError, "did not clear"):
            head.prepare_slot(state)
        self.assertNotIn("BOX_LOAD_MATERIAL_EXTRUDE_MATERIAL TNN=T1C", fake.sent)
        self.assertEqual(fake.sent[-1], "BOX_RESTORE_FAN")
        fake.sent.clear()
        state["box"]["enable"] = 0
        with self.assertRaisesRegex(RuntimeError, "cannot confirm CFS unit 1"):
            head.prepare_slot(state)
        self.assertEqual(fake.sent, [])


class HomingRetryTest(unittest.TestCase):
    def error(self, text):
        return HTTPError("http://k2/printer/gcode/script", 400, text, {}, None)

    def test_retries_once_after_a_missed_y_touch(self):
        fake = FakeMoonraker()
        fake.send = Mock(side_effect=[self.error('{"code":"key22", "msg":"No trigger on y after full movement"}'), {}])
        printer(fake).home()
        self.assertEqual([call.args[0] for call in fake.send.call_args_list], ["G28", "G28"])

    def test_other_errors_and_repeat_misses_still_fail(self):
        fake = FakeMoonraker()
        fake.send = Mock(side_effect=[self.error("Printer is shutdown")])
        with self.assertRaises(HTTPError):
            printer(fake).home()
        miss = self.error('{"code":"key22"}')
        fake.send.side_effect = [miss, miss]
        with self.assertRaises(HTTPError):
            printer(fake).home()
        self.assertEqual(fake.send.call_count, 3)


if __name__ == "__main__":
    unittest.main()
