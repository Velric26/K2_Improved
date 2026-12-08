"""The stock K2 through Moonraker: one HTTP client, and the checks and stock moves for one spool.

The spool is a slot of CFS unit 1 or the external spool. The CFS slots load and unload themselves with
the stock routines. The external spool is loaded by hand from the K2 screen and only used here.
"""

import json
import math
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from materials import codes_for

STATE = (
    "/printer/objects/query?print_stats=state&virtual_sdcard=is_active"
    "&pause_resume=is_paused&webhooks=state&toolhead=homed_axes,position,axis_maximum,max_accel,max_accel_to_decel"
    "&extruder=temperature,target,nozzle_diameter,pressure_advance,smooth_time,can_extrude&heater_bed=target"
    "&filament_switch_sensor%20filament_sensor=filament_detected"
    "&box=state,enable,filament,map,T1,T2,T3,T4&filament_rack&k2_stock_pa_capture"
)
SENSOR = "filament_switch_sensor filament_sensor"
# The printer extras version this code drives; k2_stock_pa_capture.py reports its own in get_status().
ADAPTER_VERSION = 4
CALIBRATION_LIMITS = (500., 100.)  # Head acceleration and accel-to-decel for chute strokes, mm/s².
CALIBRATION_SMOOTH = .040
EXTERNAL = "EXT"
SLOTS = {"1A": "A", "1B": "B", "1C": "C", "1D": "D", EXTERNAL: EXTERNAL}  # Orca's address: the adapter's SLOT.
PURGE_POSITION = (115., 291.5)
WIPE = ("BOX_NOZZLE_CLEAN", "BOX_GO_TO_EXTRUDE_POS")


def idle(state):
    return (state["print_stats"]["state"] in ("standby", "complete", "cancelled")
            and not state["virtual_sdcard"]["is_active"]
            and not state["pause_resume"]["is_paused"]
            and state["webhooks"]["state"] == "ready")


def slot_address(slot):
    return slot if slot == EXTERNAL else f"1{slot}"


def slot_name(slot):
    return "External spool" if slot == EXTERNAL else f"CFS {slot_address(slot)}"


def external_loaded(state):
    """Whether the strand in the nozzle comes from the external spool.

    The K2 has no flag for it. Filament is at the nozzle, no CFS slot is feeding, and the material the K2
    recorded as left in the nozzle is the external spool's, or at least no CFS slot's: the spool's type and
    colour are typed on the K2 screen and may be edited after loading. A CFS strand the printer lost track
    of in a restart keeps its own slot's type and colour.
    """
    rack, box = state.get("filament_rack"), state["box"]
    units = [box.get(unit) or {} for unit in ("T1", "T2", "T3", "T4")]
    if (not rack or state[SENSOR]["filament_detected"] is not True
            or any(unit.get("filament") not in (None, "None") for unit in units)):
        return False

    def material(kind, color):
        return kind, str(color).lower()

    strand = material(rack.get("remain_material_type"), rack.get("remain_material_color"))
    cfs = {material(*pair) for unit in units
           for pair in zip(unit.get("material_type") or (), unit.get("color_value") or ())}
    return strand == material(rack.get("material_type"), rack.get("color_value")) or strand not in cfs


def motion_limits(state):
    head = state["toolhead"]
    return head["max_accel"], head["max_accel_to_decel"]


def limit_command(limits):
    accel, accel_to_decel = limits
    return f"SET_VELOCITY_LIMIT ACCEL={accel:.12g} ACCEL_TO_DECEL={accel_to_decel:.12g}"


def require_adapter(status):
    """Stop unless the printer runs the extras version this companion was written for, on tested firmware."""
    adapter = status.get("k2_stock_pa_capture") or {}
    installed = adapter.get("adapter_version", 0)
    if installed != ADAPTER_VERSION:
        raise RuntimeError(f"The printer adapter is version {installed}, but this companion needs version "
                           f"{ADAPTER_VERSION}. Run install_adapter.py on the printer and power-cycle it.")
    if not adapter.get("firmware_tested"):
        raise RuntimeError(f"The printer adapter has not been tested on firmware {adapter.get('firmware')}. "
                           "Run STOCK_PA_DIRECT_TEST and STOCK_PA_DIRECT_MOTOR_TEST in the printer console; if both "
                           "pass, add allow_firmware to [k2_stock_pa_capture] and power-cycle the printer.")


def require_nozzle(status, expected):
    reported = status["extruder"]["nozzle_diameter"]
    if not math.isclose(reported, expected, rel_tol=0, abs_tol=1e-6):
        raise RuntimeError(f"Orca selected {expected:g} mm, but the K2 reports {reported:g} mm. "
                           "Set the same nozzle diameter on the K2 and in Orca.")


class Moonraker:
    def __init__(self, host):
        self.host = host.rstrip("/")

    def read(self, route, body=None, timeout=8):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.host + route, data, headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)

    def send(self, *lines, timeout=90):
        return self.read("/printer/gcode/script", {"script": "\n".join(lines)}, timeout)["result"]

    def status(self):
        # The query includes the CFS, whose replies stall for seconds while its bus retries.
        return self.read(STATE, timeout=30)["result"]["status"]

    def extruder_settings(self):
        return self.read("/printer/objects/query?configfile=settings")["result"]["status"]["configfile"][
            "settings"]["extruder"]

    def remove_capture(self, filename):
        """Delete a capture in the printer's config folder. A failure only leaves the file there."""
        try:
            with urlopen(Request(f"{self.host}/server/files/config/{filename}", method="DELETE"), timeout=8):
                pass
        except OSError as exc:
            print(f"Could not delete {filename} on the printer: {exc}", flush=True)

    def download_capture(self, filename, folder, timeout=8, **extra):
        """Save a capture from the printer's config folder in folder, then delete it on the printer."""
        data = self.read(f"/server/files/config/{filename}", timeout=timeout)
        data.update(extra)
        (folder / filename).write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        self.remove_capture(filename)
        return data


class Printer:
    """One spool being calibrated: its stock moves, and the checks before each one."""

    def __init__(self, moonraker, slot, material, temperature, folder, check_cancel=lambda: None):
        self.moonraker = moonraker
        self.slot = slot
        self.material = material
        self.temperature = temperature
        self.folder = folder
        self.check_cancel = check_cancel
        self.material_code = None  # The spool's material code on the K2, read by check_slot.

    def read(self, route, body=None, timeout=8):
        return self.moonraker.read(route, body, timeout)

    def send(self, *lines, timeout=90):
        return self.moonraker.send(*lines, timeout=timeout)

    def status(self):
        return self.moonraker.status()

    def download_capture(self, filename, timeout=8, **extra):
        return self.moonraker.download_capture(filename, self.folder, timeout, **extra)

    def remove_capture(self, filename):
        self.moonraker.remove_capture(filename)

    idle = staticmethod(idle)

    def check_position(self, state):
        head = state["toolhead"]
        x, y, z, _ = head["position"]
        if (head["homed_axes"] != "xyz" or abs(x - PURGE_POSITION[0]) > .2 or abs(y - PURGE_POSITION[1]) > .2
                or z < 4):
            raise RuntimeError("The homed nozzle must be at the verified stock purge position.")

    def check_slot(self, state):
        """The selected spool can be used: a CFS slot with the right material, or a loaded external spool."""
        if self.slot == EXTERNAL:
            # Its type on the K2 is a label the user typed, so the Orca preset decides; Orca shows any difference.
            if not external_loaded(state):
                raise RuntimeError("Load the external spool from the K2 screen first.")
            self.material_code = state["filament_rack"].get("material_type")
            return
        if external_loaded(state):
            # The stock recovery for an unknown strand would cut it and rewind it into the CFS.
            raise RuntimeError("The external spool is loaded, or other filament the CFS does not know. Unload it from "
                               "the K2 screen before using a CFS slot.")
        box = state["box"]
        address = f"T1{self.slot}"
        code = box["T1"]["material_type"]["ABCD".index(self.slot)]
        if box["state"] != "connect" or box["map"][address] != address or code not in codes_for(self.material):
            raise RuntimeError(f"Expected {self.material} in connected CFS slot 1{self.slot}.")
        self.material_code = code

    def check_filament(self, state):
        self.check_slot(state)
        if self.slot == EXTERNAL:
            return  # check_slot requires it loaded.
        if not state[SENSOR]["filament_detected"] or state["box"]["T1"]["filament"] != self.slot:
            raise RuntimeError(f"Expected filament already loaded from slot 1{self.slot}.")

    def check_ready(self):
        """Before each stroke: idle, loaded from this slot, at the purge position and at temperature."""
        self.check_cancel()
        state = self.status()
        if not self.idle(state):
            raise RuntimeError("The printer is no longer idle.")
        self.check_filament(state)
        self.check_position(state)
        nozzle = state["extruder"]
        if nozzle["target"] != self.temperature or abs(nozzle["temperature"] - self.temperature) > 5:
            raise RuntimeError("The nozzle temperature moved outside the calibration range.")

    def wipe(self):
        """The stock nozzle wipe, then back over the chute at temperature."""
        self.send(*WIPE, f"M109 S{self.temperature}", "M400", timeout=130)
        state = self.status()
        self.check_position(state)
        self.check_filament(state)

    def home(self):
        """G28, retried once if the K2's sensorless Y homing misses (key22).

        After a Klipper restart or reboot, the first Y homing finds the stop at full speed but often
        misses the slower second touch. A second G28 then succeeds.
        """
        try:
            self.send("G28", "M400", timeout=150)
        except HTTPError as error:
            if "key22" not in str(error) or not self.idle(self.status()):
                raise
            self.send("G28", "M400", timeout=150)

    def prepare_slot(self, state, recover_unassigned=True):
        """Home, load a CFS slot with the stock routine, then wipe at temperature."""
        self.check_slot(state)
        if self.slot == EXTERNAL:
            if state["toolhead"]["homed_axes"] != "xyz":
                self.home()
            self.check_cancel()
            self.send("BOX_GO_TO_EXTRUDE_POS", "M400")
            self.heat_and_wipe()
            return
        box = state["box"]
        current = box["T1"]["filament"]
        detected = state[SENSOR]["filament_detected"]
        recover = False
        if detected and current not in ("A", "B", "C", "D"):
            recover = (recover_unassigned and current in (None, "None") and box.get("enable") == 1
                       and box.get("filament") == 1)
            if not recover:
                raise RuntimeError("The nozzle detects filament, but the K2 cannot confirm CFS unit 1 as its source.")

        if state["toolhead"]["homed_axes"] != "xyz":
            self.home()
        self.check_cancel()
        self.send("BOX_GO_TO_EXTRUDE_POS", "M400")
        if current != self.slot or not detected:
            if detected and not recover:
                self.send("BOX_QUIT_MATERIAL", "M400", timeout=200)
                if self.status()[SENSOR]["filament_detected"]:
                    raise RuntimeError("The filament sensor did not clear after the stock unload.")
            self.check_cancel()
            address = f"T1{self.slot}"
            try:
                if recover:
                    # Match the stock load sequence for a nozzle that already contains filament.
                    # The stock retract command resolves the existing strand before a new slot is fed.
                    self.send("BOX_LOAD_MATERIAL_HEATING", "BOX_LOAD_MATERIAL_CUT_MATERIAL",
                              "BOX_LOAD_MATERIAL_RETRUDE_MATERIAL", "M400", timeout=240)
                    if self.status()[SENSOR]["filament_detected"]:
                        raise RuntimeError("The stock CFS recovery did not clear the nozzle filament sensor.")
                    self.check_cancel()
                    self.send(f"M109 S{self.temperature}", timeout=130)
                else:
                    self.send("BOX_GO_TO_EXTRUDE_POS", f"M109 S{self.temperature}", "BOX_SAVE_FAN", timeout=130)
                self.send(f"BOX_LOAD_MATERIAL_EXTRUDE_MATERIAL TNN={address}",
                          f"BOX_LOAD_MATERIAL_MATERIAL_FLUSH TNN={address}", "BOX_LOAD_MATERIAL_END",
                          "M400", timeout=260)
            except Exception:
                if self.idle(self.status()):
                    self.send("BOX_RESTORE_FAN")
                raise
        self.heat_and_wipe()

    def heat_and_wipe(self):
        self.check_filament(self.status())
        self.check_cancel()
        self.send(f"M109 S{self.temperature}", *WIPE, f"M109 S{self.temperature}", "M400", timeout=130)

    def park_after_purge(self, state):
        """Leave the chute along Y, then move to X130 Y130, if the head is still over it."""
        head = state["toolhead"]
        if not self.idle(state) or head["homed_axes"] != "xyz" or head["position"][1] <= 250:
            return
        self.send("M400")
        state = self.status()
        head = state["toolhead"]
        if not self.idle(state) or head["homed_axes"] != "xyz" or head["position"][1] <= 250:
            return
        movement = self.read("/printer/objects/query?gcode_move=position,gcode_position")["result"]["status"][
            "gcode_move"]
        origin = [absolute - logical for absolute, logical in zip(movement["position"], movement["gcode_position"])]
        x, y, z, _ = head["position"]
        height = max(12., z) - origin[2]
        self.send("SAVE_GCODE_STATE NAME=k2_calibration_park")
        try:
            self.send("M220 S100", "G90", f"G1 X{x - origin[0]:.6f} Y{y - origin[1]:.6f} Z{height:.6f} F600",
                      f"G1 Y{130 - origin[1]:.6f} F2400", f"G1 X{130 - origin[0]:.6f} F2400", "M400")
        finally:
            self.send("RESTORE_GCODE_STATE NAME=k2_calibration_park MOVE=0")
        position = self.status()["toolhead"]["position"]
        if abs(position[0] - 130) > .25 or abs(position[1] - 130) > .25:
            raise RuntimeError("Could not verify the toolhead parked at X130 Y130.")
