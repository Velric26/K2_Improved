import unittest
from pathlib import Path
from unittest.mock import patch

import orca_auto_pa
from calibrations import check_request
from materials import CFS_MATERIALS, MATERIAL_TYPES, family
from printer import ADAPTER_VERSION, Moonraker, Printer
from run_max_flow import probe_ceiling

HOST = "http://192.0.2.10:7125"


def status(codes, adapter=ADAPTER_VERSION):
    letters = "ABCD"
    return {"result": {"status": {
        "extruder": {"nozzle_diameter": 0.6}, "k2_stock_pa_capture": {"adapter_version": adapter},
        "box": {"state": "connect", "map": {f"T1{x}": f"T1{x}" for x in letters},
                "T1": {"filament": "None", "material_type": list(codes),
                       "color_value": ["0ffa800", "072A530", "0ff37af", "-1"]}}}}}


def slots(codes, adapter=ADAPTER_VERSION):
    with patch.object(Moonraker, "read", return_value=status(codes, adapter)):
        return orca_auto_pa.calibration_setup(HOST)["slots"]


class MaterialCodeTests(unittest.TestCase):
    def test_creality_abs_code_is_listed_as_abs(self):
        self.assertEqual([(s["slot"], s["material"]) for s in slots(("000003", "000003", "007001", "000004"))],
                         [("1A", "PETG"), ("1B", "PETG"), ("1C", "ABS"), ("1D", "ABS")])

    def test_each_slot_reports_its_spool_colour(self):
        self.assertEqual([s["color"] for s in slots(("000003", "000003", "007001", "000004"))],
                         ["#ffa800", "#72a530", "#ff37af", None])
        self.assertIsNone(orca_auto_pa.cfs_color(None))

    def test_slots_need_the_matching_printer_adapter(self):
        with self.assertRaisesRegex(RuntimeError, f"adapter is version 1, but this companion needs version "
                                                  f"{ADAPTER_VERSION}"):
            slots(("000003", "000003", "007001", "000004"), adapter=1)

    def test_unknown_or_remapped_slots_are_listed_as_unusable(self):
        listed = slots(("000003", "000003", "009999", "000004"))
        self.assertEqual([(s["slot"], s["material"], s["usable"]) for s in listed],
                         [("1A", "PETG", True), ("1B", "PETG", True), ("1C", None, False), ("1D", "ABS", True)])
        self.assertIsNone(listed[2]["max_flow_ceiling_mm3_s"])
        remapped = status(("000003", "000003", "000003", "000004"))
        remapped["result"]["status"]["box"]["map"]["T1D"] = "T1A"
        with patch.object(Moonraker, "read", return_value=remapped):
            listed = orca_auto_pa.calibration_setup(HOST)["slots"]
        self.assertEqual((listed[3]["material"], listed[3]["usable"]), ("ABS", False))

    def test_pla_and_blends_are_listed_by_type_with_their_ceilings(self):
        self.assertEqual([(s["slot"], s["material"], s["max_flow_ceiling_mm3_s"])
                          for s in slots(("000001", "002001", "006004", "019001"))],
                         [("1A", "PLA", 48), ("1B", "PLA-CF", 48), ("1C", "PETG-GF", 30), ("1D", "ASA", 48)])

    def test_every_cfs_database_material_is_listed(self):
        self.assertEqual(len(CFS_MATERIALS), 47)
        self.assertTrue(all(len(code) == 6 and code.isdigit() for code in CFS_MATERIALS))
        self.assertEqual(MATERIAL_TYPES, {"PLA", "PLA-CF", "PLA-GF", "PETG", "PETG-CF", "PETG-GF", "PET", "PET-CF",
                                          "ABS", "ABS-CF", "ABS-GF", "ABS-FR", "ASA", "TPU", "PA", "PA-CF", "PC-CF",
                                          "PP", "PVA", "BVOH"})

    def test_a_slot_accepts_any_code_of_its_material(self):
        codes = status(("000003", "000003", "000003", "001001"))["result"]["status"]
        printer = Printer(Moonraker(HOST), "D", "PLA", 220, Path("."))
        printer.check_slot(codes)
        self.assertEqual(printer.material_code, "001001")
        with self.assertRaises(RuntimeError):
            printer.check_slot(status(("000003", "000003", "000003", "002001"))["result"]["status"])


class MaterialSettingTests(unittest.TestCase):
    def test_probe_ceilings_by_family_slot_and_nozzle(self):
        self.assertEqual((probe_ceiling("A", "PETG"), probe_ceiling("C", "PETG"), probe_ceiling("A", "ABS", .6)),
                         (29, 30, 48))
        self.assertEqual((probe_ceiling("A", "PLA"), probe_ceiling("A", "PLA", .6), probe_ceiling("B", "ASA")),
                         (40, 48, 40))
        self.assertEqual(family("ABS-FR"), "ABS")

    def test_unknown_types_are_refused(self):
        with self.assertRaisesRegex(ValueError, "CFS material"):
            probe_ceiling("A", "PLA+")
        with self.assertRaisesRegex(ValueError, "CFS material"):
            check_request({"printer": "192.0.2.10", "slot": "1A", "material": "HIPS"}, "192.0.2.10")


if __name__ == "__main__":
    unittest.main()
