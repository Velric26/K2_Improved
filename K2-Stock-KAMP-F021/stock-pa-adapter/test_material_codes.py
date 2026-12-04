import unittest
from pathlib import Path
from unittest.mock import patch

import orca_auto_pa
from materials import CFS_MATERIALS, MATERIAL_TYPES, family
from run_direct_pa_refinement import coarse_settings
from run_max_flow import probe_ceiling
from run_short_pa_sweep import Sweep


def status(codes):
    letters = "ABCD"
    return {"result": {"status": {
        "extruder": {"nozzle_diameter": 0.6}, "k2_stock_pa_capture": {"adapter_version": 1},
        "box": {"state": "connect", "map": {f"T1{x}": f"T1{x}" for x in letters},
                "T1": {"filament": "None", "material_type": list(codes)}}}}}


class MaterialCodeTests(unittest.TestCase):
    def test_creality_abs_code_is_listed_as_abs(self):
        with patch.object(Sweep, "read", return_value=status(("000003", "000003", "007001", "000004"))):
            slots = orca_auto_pa.calibration_setup("http://192.0.2.10:7125", Path("."))["slots"]
        self.assertEqual([(s["slot"], s["material"]) for s in slots],
                         [("1A", "PETG"), ("1B", "PETG"), ("1C", "ABS"), ("1D", "ABS")])

    def test_slots_need_the_matching_printer_adapter(self):
        old = status(("000003", "000003", "007001", "000004"))
        del old["result"]["status"]["k2_stock_pa_capture"]
        with patch.object(Sweep, "read", return_value=old):
            with self.assertRaisesRegex(RuntimeError, "adapter is version 0, but this companion needs version 1"):
                orca_auto_pa.calibration_setup("http://192.0.2.10:7125", Path("."))

    def test_unknown_code_is_still_skipped(self):
        with patch.object(Sweep, "read", return_value=status(("000003", "000003", "009999", "000004"))):
            slots = orca_auto_pa.calibration_setup("http://192.0.2.10:7125", Path("."))["slots"]
        self.assertEqual([s["slot"] for s in slots], ["1A", "1B", "1D"])

    def test_sweep_accepts_creality_abs_in_slot_c(self):
        sweep = Sweep("http://192.0.2.10:7125", Path("."), "t", "C", "ABS")
        sweep.check_slot(status(("000003", "000003", "007001", "000004"))["result"]["status"])
        self.assertEqual(sweep.material_code, "007001")
        with self.assertRaises(RuntimeError):
            Sweep("http://192.0.2.10:7125", Path("."), "t", "C", "PETG").check_slot(
                status(("000003", "000003", "007001", "000004"))["result"]["status"])

    def test_every_cfs_database_material_is_listed(self):
        self.assertEqual(len(CFS_MATERIALS), 47)
        self.assertTrue(all(len(code) == 6 and code.isdigit() for code in CFS_MATERIALS))
        self.assertEqual(MATERIAL_TYPES, {"PLA", "PLA-CF", "PLA-GF", "PETG", "PETG-CF", "PETG-GF", "PET", "PET-CF",
                                          "ABS", "ABS-CF", "ABS-GF", "ABS-FR", "ASA", "TPU", "PA", "PA-CF", "PC-CF",
                                          "PP", "PVA", "BVOH"})

    def test_pla_and_blends_are_listed_by_type(self):
        with patch.object(Sweep, "read", return_value=status(("000001", "002001", "006004", "019001"))):
            slots = orca_auto_pa.calibration_setup("http://192.0.2.10:7125", Path("."))["slots"]
        self.assertEqual([(s["slot"], s["material"], s["pa_peak_limit_mm3_s"]) for s in slots],
                         [("1A", "PLA", 48), ("1B", "PLA-CF", 48), ("1C", "PETG-GF", 30), ("1D", "ASA", 48)])

    def test_sweep_accepts_any_listed_pla(self):
        sweep = Sweep("http://192.0.2.10:7125", Path("."), "t", "D", "PLA")
        sweep.check_slot(status(("000003", "000003", "000003", "001001"))["result"]["status"])
        self.assertEqual((sweep.material_code, sweep.temperature, sweep.center), ("001001", 220, 40))
        with self.assertRaises(RuntimeError):
            sweep.check_slot(status(("000003", "000003", "000003", "002001"))["result"]["status"])


class MaterialSettingTests(unittest.TestCase):
    def test_measured_families_keep_their_settings(self):
        self.assertEqual(coarse_settings("PETG"), (550, 600, 650, 700, 750))
        self.assertEqual(coarse_settings("ABS"), (400, 450, 500, 550, 600))
        self.assertEqual((probe_ceiling("A", "PETG"), probe_ceiling("C", "PETG"), probe_ceiling("A", "ABS", .6)),
                         (29, 30, 48))

    def test_other_materials_use_family_or_default_settings(self):
        self.assertEqual(coarse_settings("PLA-CF"), (300, 350, 400, 450, 500))
        self.assertEqual(coarse_settings("PETG-GF"), coarse_settings("PETG"))
        self.assertEqual(coarse_settings("TPU"), (400, 450, 500, 550, 600))
        self.assertEqual((probe_ceiling("A", "PLA"), probe_ceiling("A", "PLA", .6), probe_ceiling("B", "ASA")),
                         (40, 48, 40))
        self.assertEqual(family("ABS-FR"), "ABS")

    def test_unknown_types_are_refused(self):
        with self.assertRaisesRegex(ValueError, "CFS material"):
            probe_ceiling("A", "PLA+")
        with self.assertRaisesRegex(ValueError, "CFS material"):
            orca_auto_pa.check_request({"printer": "192.0.2.10", "slot": "1A", "material": "HIPS"}, "192.0.2.10")


if __name__ == "__main__":
    unittest.main()
