"""Install or update the K2 Calibration plugin in OrcaSlicer. Run Install-K2-Calibration.cmd, then restart Orca.

It builds companion.pyz from the repository and copies it with the plugin into Orca's plugin folder. Orca needs
nothing else: the plugin starts the companion on Orca's own Python. It also removes the logon task and the
stored printer address of earlier versions, which ran the companion separately.
"""

import argparse
import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = HERE.parent / "K2-Stock-KAMP-F021" / "stock-pa-adapter"
PLUGIN = "k2_calibration_plugin"
MODULES = ("calibrations", "chute_pa", "features", "flow_model", "materials", "orca_auto_pa", "printer", "run_max_flow",
           "scoring", "session")
OLD_TASK = "K2 Auto PA Companion"
OLD_VARIABLE = "K2_PRINTER_ADDRESS"


def text(path):
    """A source file with LF line endings, so the same sources always build the same companion."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def build_companion():
    """companion.pyz: the companion's modules in one archive that Python runs directly."""
    files = {f"{name}.py": text(SOURCES / f"{name}.py") for name in MODULES}
    files["__main__.py"] = b"import orca_auto_pa\n\norca_auto_pa.run_for_orca()\n"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, source in sorted(files.items()):
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 0
            archive.writestr(info, source)
    return data.getvalue()


def install(data_dir):
    folder = data_dir / "orca_plugins" / PLUGIN
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in (("companion.pyz", build_companion()), (f"{PLUGIN}.py", text(HERE / f"{PLUGIN}.py"))):
        temporary = folder / f"{name}.new"
        temporary.write_bytes(data)
        os.replace(temporary, folder / name)
    return folder


def retire_old_setup():
    """Remove the logon task and the stored address of versions before 3. Returns what was removed."""
    removed = []
    task = ["schtasks", "/Query", "/TN", OLD_TASK]
    if subprocess.run(task, capture_output=True).returncode == 0:
        subprocess.run(["schtasks", "/Delete", "/TN", OLD_TASK, "/F"], check=True, capture_output=True)
        removed.append(f"the logon task '{OLD_TASK}'")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        try:
            winreg.DeleteValue(key, OLD_VARIABLE)
            removed.append(f"the environment variable {OLD_VARIABLE}")
        except FileNotFoundError:
            pass
    return removed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    default = Path(os.environ.get("APPDATA", Path.home())) / "OrcaSlicer"
    parser.add_argument("--data-dir", type=Path, default=default, help="Orca's data folder, if it is not the usual one.")
    args = parser.parse_args()
    if not args.data_dir.is_dir():
        sys.exit(f"{args.data_dir} does not exist. Start OrcaSlicer once, or pass --data-dir.")
    print(f"Installed the K2 Calibration plugin in {install(args.data_dir)}")
    if os.name == "nt":
        for item in retire_old_setup():
            print(f"Removed {item} of an earlier version.")
    print("Restart OrcaSlicer and allow the plugin's permissions when it asks.")


if __name__ == "__main__":
    main()
