"""One calibration on the printer, from the checks before heating to the verified cleanup."""

import json
import sys
import time

from printer import SENSOR, limit_command, motion_limits, require_adapter, require_nozzle, slot_address


class Cancelled(RuntimeError):
    pass


def unverified_cleanup(printer, failure):
    """Return the printer state if idle; otherwise stop, keeping the original error and cutting heaters when safe."""
    try:
        state = printer.status()
    except Exception as error:
        if failure is None:
            raise
        raise type(failure)(f"{failure} Cleanup could not reach the printer ({error}).") from failure
    if printer.idle(state):
        return state
    heaters_off = False
    if state["print_stats"]["state"] != "printing":
        try:
            printer.send("M104 S0")
            heaters_off = True
        except Exception:
            pass
    message = "The printer state changed before cleanup could be verified."
    message += " The heaters were switched off." if heaters_off else " Check the heaters on the printer."
    if failure is not None:
        message = f"{failure} {message}"
    raise (Cancelled if isinstance(failure, Cancelled) else RuntimeError)(message) from failure


def retract_before_cooling(printer, state, length, speed):
    """Pull the filament back while the nozzle is still hot, so it does not ooze as it cools."""
    try:
        if state["extruder"]["can_extrude"] is True and state[SENSOR]["filament_detected"] is True:
            printer.send("SAVE_GCODE_STATE NAME=k2_finish_retract", "M83", f"G1 E-{length:g} F{speed * 60:.0f}",
                         "M400", "RESTORE_GCODE_STATE NAME=k2_finish_retract MOVE=0")
    except Exception:
        pass  # The heaters must still switch off below, whatever happens here.


class ChuteSession:
    """Everything a calibration does to the printer outside its own measurement.

    open() checks the printer before anything moves or heats: idle, nozzle and bed heaters off, the
    expected nozzle size, the adapter version and the spool. run() saves the G-code state, loads and
    wipes the spool, runs the measurement and always cleans up: a hot retract, the heater off, the
    original PA, smooth time and motion limits restored and checked, the head parked off the chute, the
    stock pressure reader checked once strokes have run, and the report written.
    """

    def __init__(self, printer, kind, update, nozzle_mm, retraction=(1., 30.)):
        self.printer = printer
        self.update = update
        self.nozzle_mm = nozzle_mm
        self.retraction = retraction
        self.stamp = time.strftime("%H%M%S")
        name = f"{printer.material.lower()}_{printer.slot.lower()}_{self.stamp}_{kind}_summary.json"
        self.report_path = printer.folder / name
        self.report = {"kind": kind, "slot": slot_address(printer.slot), "material": printer.material,
                       "nozzle_mm": nozzle_mm, "temperature_c": printer.temperature, "strokes": 0,
                       "completed": False}
        self.state = self.original = None

    def open(self):
        """Check the printer before anything moves or heats. Returns the extruder's config settings."""
        state = self.printer.status()
        require_nozzle(state, self.nozzle_mm)
        require_adapter(state)
        if not self.printer.idle(state) or state["extruder"]["target"] or state["heater_bed"]["target"]:
            raise RuntimeError("The K2 must be idle with the hotend and bed heaters off.")
        self.printer.check_slot(state)
        nozzle = state["extruder"]
        self.state = state
        self.original = (nozzle["pressure_advance"], nozzle["smooth_time"], motion_limits(state))
        return self.printer.moonraker.extruder_settings()

    def run(self, measure):
        """Prepare the slot, call measure(session) and clean up. Returns its result with the report file."""
        printer = self.printer
        printer.send("SAVE_GCODE_STATE NAME=k2_calibration")
        try:
            self.update("Preparing the toolhead, loading filament and wiping the nozzle.")
            printer.prepare_slot(self.state)
            printer.check_cancel()
            result = measure(self)
            printer.check_cancel()
            self.report["completed"] = True
        finally:
            self.close(sys.exc_info()[1])
        result["report_file"] = str(self.report_path.resolve())
        return result

    def close(self, failure):
        printer = self.printer
        pa, smooth, limits = self.original
        try:
            idle_state = unverified_cleanup(printer, failure)
            retract_before_cooling(printer, idle_state, *self.retraction)
            printer.send("M104 S0", "M400", limit_command(limits),
                         f"SET_PRESSURE_ADVANCE ADVANCE={pa:.12g} SMOOTH_TIME={smooth:.12g}",
                         "RESTORE_GCODE_STATE NAME=k2_calibration MOVE=0")
            final = printer.status()
            nozzle = final["extruder"]
            if (nozzle["target"], nozzle["pressure_advance"], nozzle["smooth_time"]) != (0, pa, smooth):
                raise RuntimeError("Could not verify nozzle shutdown and restoration of the original pressure advance.")
            printer.park_after_purge(final)
            if motion_limits(final) != limits or final["heater_bed"]["target"]:
                raise RuntimeError("Could not verify the original motion limits and bed heater state.")
            if self.report["strokes"]:
                self.check_reader()
        finally:
            self.report_path.write_text(json.dumps(self.report, indent=2), encoding="utf-8")

    def check_reader(self):
        """After strokes, a stock capture must still read pressure: the stroke's serial hooks are gone."""
        printer = self.printer
        name = f"k2_handoff_{self.stamp}"
        printer.send(f"STOCK_PA_CAPTURE WINDOWS=4 NAME={name}")
        printer.remove_capture(f"stock_pa_{name}.json")
        state = printer.status()
        printer.check_filament(state)
        if state["toolhead"]["homed_axes"] != "xyz" or not state["k2_stock_pa_capture"].get("samples"):
            raise RuntimeError("Could not verify homing and the stock reader after calibration.")
        self.report["stock_handoff"] = state["k2_stock_pa_capture"]
