import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import install_adapter
from install_adapter import KNOWN, MODULES, SAVE_CONFIG, SECTION, install, with_section

HERE = Path(__file__).resolve().parent
OLD_CAPTURE = "ADAPTER_VERSION = 2\n"
PRINTER_CFG = "[printer]\nkinematics: corexy\n\n[k2_chamber_bang_bang]\n\n" + SAVE_CONFIG + "\n#*# [bed_mesh default]\n"


def lf(path):
    return path.read_bytes().replace(b"\r\n", b"\n")


class KnownVersionTest(unittest.TestCase):
    def test_the_current_modules_are_listed_as_released(self):
        # A changed printer extra needs its new hash in KNOWN, so the next installer accepts it.
        for module in MODULES:
            with self.subTest(module=module):
                self.assertIn(hashlib.sha256(lf(HERE / f"{module}.py")).hexdigest(), KNOWN[module])


class SectionTest(unittest.TestCase):
    def test_the_section_goes_before_the_save_config_block(self):
        text = with_section(PRINTER_CFG)
        self.assertLess(text.index(SECTION), text.index(SAVE_CONFIG))
        self.assertTrue(text.endswith("#*# [bed_mesh default]\n"))
        self.assertIsNone(with_section(text))
        self.assertEqual(with_section("[printer]\n"), "[printer]\n\n" + SECTION + "\n")


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        root = Path(self.root.name)
        self.staged, self.extras, self.backups = root / "staged", root / "extras", root / "udisk"
        for folder in (self.staged, self.extras, self.backups):
            folder.mkdir()
        for module in MODULES:
            (self.staged / f"{module}.py").write_bytes(lf(HERE / f"{module}.py"))
        self.config = root / "printer.cfg"
        self.config.write_text(PRINTER_CFG, encoding="utf-8")
        self.compiled = []
        self.lines = []

    def tearDown(self):
        self.root.cleanup()

    def run_install(self, idle=lambda: None):
        return install(str(self.staged), str(self.extras), str(self.config), str(self.backups), idle,
                       self.compiled.extend, "now", self.lines.append)

    def previous_release(self):
        """Adapter 2 as installed on the printer: its three modules, their .pyc files and the tower module."""
        for module in MODULES:
            data = lf(HERE / f"{module}.py")
            if module != "k2_stock_pa_zip":
                data = b"# an earlier release\n"
            (self.extras / f"{module}.py").write_bytes(data)
            (self.extras / f"{module}.pyc").write_bytes(b"old pyc")
        (self.extras / "adaptive_pa_motion.py").write_text("tower")
        (self.extras / "adaptive_pa_motion.pyc").write_text("tower pyc")
        for module in ("k2_stock_pa_capture", "k2_stock_pa_direct"):
            KNOWN[module][hashlib.sha256(b"# an earlier release\n").hexdigest()] = "test release"
        self.addCleanup(lambda: [KNOWN[m].pop(hashlib.sha256(b"# an earlier release\n").hexdigest())
                                 for m in ("k2_stock_pa_capture", "k2_stock_pa_direct")])

    def test_an_update_backs_up_replaces_compiles_and_tidies(self):
        self.previous_release()
        self.assertEqual(self.run_install(), 0)
        backup = self.backups / "k2-before-pa-adapter-now"
        self.assertEqual(sorted(os.listdir(backup)), sorted(
            ["k2_stock_pa_capture.py", "k2_stock_pa_capture.pyc", "k2_stock_pa_direct.py", "k2_stock_pa_direct.pyc",
             "adaptive_pa_motion.py", "adaptive_pa_motion.pyc", "printer.cfg"]))
        for module in MODULES:
            self.assertEqual((self.extras / f"{module}.py").read_bytes(), lf(HERE / f"{module}.py"))
        self.assertEqual(sorted(Path(p).name for p in self.compiled), ["k2_stock_pa_capture.py", "k2_stock_pa_direct.py"])
        self.assertFalse((self.extras / "adaptive_pa_motion.py").exists())
        self.assertIn(SECTION, self.config.read_text())
        self.assertIn("Power-cycle the printer", self.lines[-1])
        self.assertEqual(list(self.extras.glob("*.new")), [])

    def test_a_current_install_changes_nothing(self):
        for module in MODULES:
            (self.extras / f"{module}.py").write_bytes(lf(HERE / f"{module}.py"))
        self.config.write_text(with_section(PRINTER_CFG), encoding="utf-8")
        self.assertEqual(self.run_install(), 0)
        self.assertEqual(os.listdir(self.backups), [])
        self.assertIn("already installed", self.lines[-1])

    def test_a_fresh_printer_gets_every_module_and_the_section(self):
        self.assertEqual(self.run_install(), 0)
        self.assertEqual(len(self.compiled), 3)
        self.assertIn("(was none)", self.lines[-1])

    def test_unknown_files_staging_problems_and_a_busy_printer_change_nothing(self):
        cases = (
            (lambda: (self.extras / "k2_stock_pa_direct.py").write_text("someone else's module"), "not a known"),
            (lambda: (self.staged / "k2_stock_pa_zip.py").write_bytes(
                lf(HERE / "k2_stock_pa_zip.py").replace(b"\n", b"\r\n")), "LF line endings"),
            (lambda: (self.staged / "k2_stock_pa_capture.py").unlink(), "Stage k2_stock_pa_capture.py"),
        )
        for damage, message in cases:
            with self.subTest(message=message):
                self.setUp()
                damage()
                before = self.config.read_text()
                with self.assertRaisesRegex(SystemExit, message):
                    self.run_install()
                self.assertEqual(os.listdir(self.backups), [])
                self.assertEqual(self.config.read_text(), before)
        with self.assertRaisesRegex(SystemExit, "Not idle .a print is printing."):
            self.run_install(idle=lambda: "a print is printing")
        self.assertEqual(self.compiled, [])

    def test_the_compile_step_uses_klippers_python_when_present(self):
        run = Mock()
        original = install_adapter.subprocess.run
        install_adapter.subprocess.run = run
        try:
            install_adapter.compile_for_klipper(["/x/k2_stock_pa_direct.py"])
        finally:
            install_adapter.subprocess.run = original
        command = run.call_args.args[0]
        self.assertEqual(command[-1], "/x/k2_stock_pa_direct.py")
        self.assertIn("py_compile.compile(path, cfile=path[:-3] + '.pyc'", command[2])


if __name__ == "__main__":
    unittest.main()
