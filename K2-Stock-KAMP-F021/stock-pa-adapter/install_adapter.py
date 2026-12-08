"""Runs on the K2. Installs or updates the calibration adapter: the printer extras in this folder.

Copy k2_stock_pa_capture.py, k2_stock_pa_direct.py, k2_stock_pa_zip.py and this script from one
repository version to a folder on the printer, for example /mnt/UDISK/k2-pa-adapter, then run:

    python3 /mnt/UDISK/k2-pa-adapter/install_adapter.py

It changes nothing unless the printer is idle with every heater target at zero, the staged files are
a released version, and each installed file is missing, already current or a released version. It
backs up what it replaces, compiles the new files for Klipper, adds [k2_stock_pa_capture] to
printer.cfg when it is missing and removes the module of the printed-tower Adaptive PA.
Power-cycle the printer afterwards: a Klipper RESTART keeps the old Python code loaded.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from urllib.request import urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
EXTRAS = "/usr/share/klipper/klippy/extras"
CONFIG = "/mnt/UDISK/printer_data/config/printer.cfg"
BACKUPS = "/mnt/UDISK"
KLIPPY_PYTHON = "/usr/share/klippy-env/bin/python"
API = "http://127.0.0.1:7125"
MODULES = ("k2_stock_pa_capture", "k2_stock_pa_direct", "k2_stock_pa_zip")
OBSOLETE = ("adaptive_pa_motion",)  # The printed-tower Adaptive PA, removed in 6f225cd.
SECTION = "[k2_stock_pa_capture]"
SAVE_CONFIG = "#*# <---------------------- SAVE_CONFIG ---------------------->"
# sha256 of every released version of each module (LF line endings). When a module changes, add the
# new hash here; test_install_adapter.py fails until the current files are listed.
KNOWN = {
    "k2_stock_pa_capture": {
        "28edc72b081b4ead91ebcffa85f80c7fb5b1fe40a7c4d669d3882b526a274c1f": "566ec92, Nov 20 2026",
        "b3983ddcf10465b2f24ecb4980f993d0616e524ef913eaf8f18bb5d055b7d77c": "adapter 1, bd9c07f",
        "6ee4485974fb07994b16e1db310a295e47ba5d26cf1e55662b4d61ab4476f0c1": "adapter 2, bcadf16",
        "959302dcfbcf20936fb26f7d65e6ef86b34bda8edf534881fe57d5ae0a73fb65": "adapter 3",
        "9719f640d161b7a2659c0e4f394121063e6a564d0f58a6b1baefe90d1668548b": "adapter 4",
    },
    "k2_stock_pa_direct": {
        "4067b8e3e9c376ed3e6188dad09f4a891d974f89622fb2327d9ef05e21743184": "566ec92, Nov 20 2026",
        "4c3298089e36639561a1da2153d5773155f26d9320a5bf931ca3a4124d0e007e": "38b36af, Nov 25 2026",
        "e800045e9e1ab0e54c2673c580fa9c88edcff3244fe8e495c7bbfadd235fddcc": "11601c6, Nov 25 2026",
        "a7d16df66e0d0e11c7e364d718682a02e7f4739a90871e61329536c3c8b87536": "0d9398c, Nov 25 2026",
        "57fcb2f4759352b5cac434bdeaf6812f9fcc77a69d1707bc016fa461e03a7494": "c940b86, Dec 3 2026",
        "2b32b9563d4bc971182b7b10c26fe5a3b962dc2e2e58617440fb24b7687c6281": "adapter 1, 6f225cd",
        "dab8e032e8885013ad6f751de6852b2f3a1cbf066e2c6248be2764308e6258cd": "adapter 2, bcadf16",
        "fcc15ee2c729768ca9246657b01cb85b978d812123eaeb9128b33dc1d325ee79": "adapter 3",
        "ae34c572dc45d036ae99a304c0e418a0957625a5e9f721058b063148b0dd1bbf": "adapter 4",
    },
    "k2_stock_pa_zip": {
        "0393a15bef854b75e35364003cfc78ec237cc5dfcc750700d194145e1b6374de": "566ec92, Nov 20 2026",
    },
}


def digest(path):
    with open(path, "rb") as source:
        return hashlib.sha256(source.read()).hexdigest()


def adapter_version(path):
    """ADAPTER_VERSION in a k2_stock_pa_capture.py, or 0 for files from before the version number."""
    try:
        with open(path, encoding="utf-8", errors="replace") as source:
            match = re.search(r"^ADAPTER_VERSION = (\d+)$", source.read(), re.M)
    except OSError:
        return None
    return int(match[1]) if match else 0


def query(fields):
    with urlopen(API + "/printer/objects/query?" + fields, timeout=5) as response:
        return json.load(response)["result"]["status"]


def idle_problem():
    try:
        status = query("webhooks=state&print_stats=state&virtual_sdcard=is_active&pause_resume=is_paused"
                       "&extruder=target&heater_bed=target&heater_generic%20chamber_heater=target")
    except (OSError, ValueError, KeyError) as error:
        return "Klipper is not ready (%s)" % error
    if status["webhooks"]["state"] != "ready":
        return "Klipper is not ready"
    if status["print_stats"]["state"] in ("printing", "paused") or status["virtual_sdcard"]["is_active"] \
            or status["pause_resume"]["is_paused"]:
        return "a print is %s" % status["print_stats"]["state"]
    hot = [name for name in ("extruder", "heater_bed", "heater_generic chamber_heater")
           if status.get(name, {}).get("target")]
    return "heater targets are set: " + ", ".join(hot) if hot else None


def with_section(text):
    """printer.cfg with [k2_stock_pa_capture] added before the SAVE_CONFIG block, or None if present."""
    if re.search(r"^\[k2_stock_pa_capture\]\s*$", text, re.M):
        return None
    if SAVE_CONFIG in text:
        head, tail = text.split(SAVE_CONFIG, 1)
        return head.rstrip("\n") + "\n\n" + SECTION + "\n\n" + SAVE_CONFIG + tail
    return text.rstrip("\n") + "\n\n" + SECTION + "\n"


def compile_for_klipper(paths):
    """Write each module's .pyc next to it with Klipper's own Python, as the stock extras are kept."""
    python = KLIPPY_PYTHON if os.path.exists(KLIPPY_PYTHON) else sys.executable
    script = ("import py_compile, sys\n"
              "for path in sys.argv[1:]:\n"
              "    py_compile.compile(path, cfile=path[:-3] + '.pyc', doraise=True)\n")
    subprocess.run([python, "-c", script, *paths], check=True)


def write(source, target):
    temporary = target + ".pa-adapter.new"
    shutil.copyfile(source, temporary)
    with open(temporary, "rb+") as handle:
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def install(here=HERE, extras=EXTRAS, config=CONFIG, backups=BACKUPS, idle=idle_problem,
            compile_modules=compile_for_klipper, stamp=None, out=print):
    """Install the staged modules. Returns 0 when done, or exits with a reason and nothing changed."""
    problem = idle()
    if problem:
        sys.exit("Not idle (%s). Nothing was changed." % problem)
    replace = []
    for module in MODULES:
        staged = os.path.join(here, module + ".py")
        if not os.path.exists(staged):
            sys.exit("Stage %s.py next to this script. Nothing was changed." % module)
        if digest(staged) not in KNOWN[module]:
            sys.exit("Staged %s.py is not a released version; copy it unchanged from the repository, with LF line "
                     "endings. Nothing was changed." % module)
        target = os.path.join(extras, module + ".py")
        if not os.path.exists(target):
            replace.append((staged, target))
        elif digest(target) == digest(staged):
            out("Already current: %s" % target)
        elif digest(target) in KNOWN[module]:
            replace.append((staged, target))
        else:
            sys.exit("%s is not a known adapter version. Nothing was changed." % target)
    obsolete = [os.path.join(extras, name + suffix) for name in OBSOLETE for suffix in (".py", ".pyc")
                if os.path.exists(os.path.join(extras, name + suffix))]
    with open(config, encoding="utf-8") as source:
        printer_cfg = with_section(source.read())
    if not (replace or obsolete or printer_cfg):
        out("Adapter version %d is already installed. Nothing was changed."
            % adapter_version(os.path.join(extras, "k2_stock_pa_capture.py")))
        return 0

    before = adapter_version(os.path.join(extras, "k2_stock_pa_capture.py"))
    backup = os.path.join(backups, "k2-before-pa-adapter-" + (stamp or time.strftime("%Y%m%d-%H%M%S")))
    os.mkdir(backup, 0o700)
    for _, target in replace:
        for path in (target, target[:-3] + ".pyc"):
            if os.path.exists(path):
                shutil.copy2(path, backup)
    for path in obsolete:
        shutil.copy2(path, backup)
    if printer_cfg:
        shutil.copy2(config, backup)
    out("Backup: %s" % backup)

    for staged, target in replace:
        write(staged, target)
        out("Installed: %s" % target)
    if replace:
        compile_modules([target for _, target in replace])
    for path in obsolete:
        os.remove(path)
        out("Removed: %s" % path)
    if printer_cfg:
        temporary = config + ".pa-adapter.new"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(printer_cfg)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, config)
        out("Added %s to %s" % (SECTION, config))
    getattr(os, "sync", lambda: None)()
    after = adapter_version(os.path.join(extras, "k2_stock_pa_capture.py"))
    out("Adapter version %s installed (was %s). Power-cycle the printer while idle to load it."
        % (after, before if before is not None else "none"))
    return 0


if __name__ == "__main__":
    install()
