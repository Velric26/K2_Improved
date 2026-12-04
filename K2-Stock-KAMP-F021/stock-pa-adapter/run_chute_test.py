"""Extrude Max Flow volumes into the K2 purge chute, wiping the nozzle between pulls, to see whether it clogs."""

import argparse
import math
import time
from pathlib import Path

from orca_auto_pa import prepare_slot
from run_short_pa_sweep import Sweep
from run_max_flow import check_extrusion_limits

DIAMETER = 1.75
WIPE = ("BOX_NOZZLE_CLEAN", "BOX_GO_TO_EXTRUDE_POS")


def run(sweep, flow, seconds, pulls, log=print):
    state = sweep.status()
    nozzle = state["extruder"]
    if (not sweep.idle(state) or state["toolhead"]["homed_axes"] != "xyz"
            or nozzle["target"] or state["heater_bed"]["target"]):
        raise RuntimeError("Start with the K2 idle, XYZ homed and both heaters off.")
    settings = sweep.read("/printer/objects/query?configfile=settings")["result"]["status"]["configfile"]["settings"]
    check_extrusion_limits(DIAMETER, settings["extruder"], flow, seconds)
    speed = flow / (math.pi * (DIAMETER / 2) ** 2)
    distance = speed * seconds
    sweep.send("SAVE_GCODE_STATE NAME=k2_chute_test")
    try:
        log(f"Preparing {sweep.material} from slot {sweep.slot} and wiping the nozzle.")
        prepare_slot(sweep, state, recover_unassigned=True)
        sweep.send("SET_PRESSURE_ADVANCE ADVANCE=0", "M400")
        for pull in range(1, pulls + 1):
            sweep.check_cancel and sweep.check_cancel()
            sweep.check_position(sweep.status())
            log(f"Pull {pull}/{pulls}: {flow:g} mm³/s for {seconds:g} s ({distance:.0f} mm of filament into the chute, "
                f"{pull * distance:.0f} mm in total).")
            sweep.send("G90", "M83", "M220 S100", "M221 S100", f"G1 E{distance:.4f} F{speed * 60:.2f}", "M400",
                       timeout=seconds + 40)
            if pull < pulls:
                log("Wiping the nozzle.")
                sweep.send(*WIPE, f"M109 S{sweep.temperature}", "M400", timeout=130)
    finally:
        if sweep.idle(sweep.status()):
            sweep.send("M104 S0", f"SET_PRESSURE_ADVANCE ADVANCE={nozzle['pressure_advance']:.12g} "
                       f"SMOOTH_TIME={nozzle['smooth_time']:.12g}", "RESTORE_GCODE_STATE NAME=k2_chute_test MOVE=0")
            final = sweep.status()
            if final["extruder"]["target"]:
                raise RuntimeError("Could not verify heater shutdown.")
            sweep.park_after_purge(final)
    log("Done. Look at the chute and the waste bin.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="Moonraker URL for the stock K2.")
    parser.add_argument("--slot", choices="ABCD", default="A")
    parser.add_argument("--material", choices=("PETG", "ABS"), default="PETG")
    parser.add_argument("--flow", type=float, default=25., help="mm³/s")
    parser.add_argument("--seconds", type=float, default=16.)
    parser.add_argument("--pulls", type=int, default=6)
    args = parser.parse_args()
    run(Sweep(args.host, Path(__file__).resolve().parent, time.strftime("%H%M%S"), args.slot, args.material),
        args.flow, args.seconds, args.pulls)
