"""A fake K2 for tests: Moonraker's answers, and the state changes the G-code sent to it makes."""

import copy
import json
import re
from pathlib import Path

from printer import ADAPTER_VERSION, SENSOR

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CODES = {"A": "000003", "B": "000003", "C": "007001", "D": "000004"}  # PETG, PETG, ABS, ABS
COLORS = {"A": "0ffa800", "B": "072a530", "C": "0ff37af", "D": "09ea7ae"}
EXTRUDER = {"filament_diameter": 1.75, "max_extrude_only_velocity": 212.86, "max_extrude_only_distance": 1000,
            "max_extrude_cross_section": 100}


def number(line, key):
    match = re.search(rf"\b{key}=?(-?[\d.]+)", line)
    return float(match[1]) if match else None


class FakeMoonraker:
    """An idle K2, homed over the purge chute, with filament loaded from slot B and the heaters off.

    loaded is a CFS slot letter, "EXT" for the external spool (PLA), or None for an empty nozzle.

    capture(filename, state) supplies the data of each capture the code downloads.
    """

    host = "http://192.0.2.118:7125"

    def __init__(self, loaded="B", nozzle_mm=.4):
        cfs = loaded if loaded in CODES else "None"
        rack = ("000001", "026eeee")
        remain = rack if loaded == "EXT" else (CODES.get(loaded, "000003"), COLORS.get(loaded, "072a530"))
        self.state = {
            "print_stats": {"state": "standby"}, "virtual_sdcard": {"is_active": False},
            "pause_resume": {"is_paused": False}, "webhooks": {"state": "ready"},
            "toolhead": {"homed_axes": "xyz", "position": [115., 291.5, 10., 0.], "max_accel": 5000,
                         "max_accel_to_decel": 2500},
            "extruder": {"temperature": 25., "target": 0, "nozzle_diameter": nozzle_mm, "pressure_advance": .04,
                         "smooth_time": .04, "can_extrude": False},
            "heater_bed": {"target": 0}, SENSOR: {"filament_detected": loaded is not None},
            "box": {"state": "connect", "enable": 1, "filament": 1, "map": {f"T1{x}": f"T1{x}" for x in "ABCD"},
                    "T1": {"filament": cfs, "material_type": [CODES[x] for x in "ABCD"],
                           "color_value": [COLORS[x] for x in "ABCD"]}},
            "filament_rack": {"vender": "-1", "material_type": rack[0], "color_value": rack[1],
                              "remain_material_type": remain[0], "remain_material_color": remain[1]},
            "k2_stock_pa_capture": {"adapter_version": ADAPTER_VERSION, "firmware": "1.1.8.3",
                                    "firmware_tested": True},
        }
        self.extruder = dict(EXTRUDER)
        self.sent = []
        self.removed = []
        self.capture = lambda filename, state: {}
        self.fail_on = None  # A command that raises, to test cleanup after a failure.

    def lines(self, prefix=""):
        return [line for line in self.sent if line.startswith(prefix)]

    def status(self):
        return copy.deepcopy(self.state)

    def send(self, *lines, timeout=90):
        for line in lines:
            self.sent.append(line)
            if self.fail_on and line.startswith(self.fail_on):
                raise RuntimeError(f"{self.fail_on} failed")
            self.apply(line)
        return "ok"

    def apply(self, line):
        nozzle, head = self.state["extruder"], self.state["toolhead"]
        if line.startswith(("M104", "M109")):
            nozzle["target"] = int(number(line, "S"))
            if line.startswith("M109"):
                nozzle["temperature"] = float(nozzle["target"])
            nozzle["can_extrude"] = nozzle["temperature"] >= 170
        elif line.startswith("SET_PRESSURE_ADVANCE"):
            nozzle["pressure_advance"] = number(line, "ADVANCE")
            if number(line, "SMOOTH_TIME") is not None:
                nozzle["smooth_time"] = number(line, "SMOOTH_TIME")
        elif line.startswith("SET_VELOCITY_LIMIT"):
            head["max_accel"], head["max_accel_to_decel"] = number(line, "ACCEL"), number(line, "ACCEL_TO_DECEL")
        elif line.startswith("STOCK_PA_CAPTURE"):
            self.state["k2_stock_pa_capture"].update(samples=700, file=f"stock_pa_{line.split('NAME=')[1]}.json")
        elif line.startswith("G1 ") and ("X" in line or "Y" in line):
            for index, axis in enumerate("XY"):
                value = number(line, axis)
                if value is not None:
                    head["position"][index] = value

    def read(self, route, body=None, timeout=8):
        if "gcode_move" in route:
            position = self.state["toolhead"]["position"]
            return {"result": {"status": {"gcode_move": {"position": position, "gcode_position": position}}}}
        if route.startswith("/printer/objects/query?box"):
            return {"result": {"status": self.status()}}
        raise AssertionError(f"Unexpected Moonraker route {route}")

    def extruder_settings(self):
        return dict(self.extruder)

    def remove_capture(self, filename):
        self.removed.append(filename)

    def download_capture(self, filename, folder, timeout=8, **extra):
        data = dict(self.capture(filename, self.status()), **extra)
        (folder / filename).write_text(json.dumps(data), encoding="utf-8")
        self.remove_capture(filename)
        return data


def stroke_flow(sent):
    """The flow of the last chute stroke sent."""
    return number([line for line in sent if line.startswith("STOCK_PA_DIRECT_STROKE")][-1], "FLOW")
