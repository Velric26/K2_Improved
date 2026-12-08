"""Extrude Max Flow volumes into the K2 purge chute, wiping the nozzle between pulls, to see whether it clogs."""

import argparse
import math
from pathlib import Path

from materials import MATERIAL_TYPES
from printer import SLOTS, Moonraker, Printer
from run_max_flow import check_extrusion_limits
from session import ChuteSession

DIAMETER = 1.75


def run(printer, flow, seconds, pulls, log=print):
    session = ChuteSession(printer, "chute_test", log, printer.status()["extruder"]["nozzle_diameter"])
    check_extrusion_limits(DIAMETER, session.open(), flow, seconds)
    speed = flow / (math.pi * (DIAMETER / 2) ** 2)
    distance = speed * seconds

    def pull_all(_session):
        printer.send("SET_PRESSURE_ADVANCE ADVANCE=0", "M400")
        for pull in range(1, pulls + 1):
            printer.check_cancel()
            printer.check_position(printer.status())
            log(f"Pull {pull}/{pulls}: {flow:g} mm³/s for {seconds:g} s ({distance:.0f} mm of filament into the chute, "
                f"{pull * distance:.0f} mm in total).")
            printer.send("G90", "M83", "M220 S100", "M221 S100", f"G1 E{distance:.4f} F{speed * 60:.2f}", "M400",
                         timeout=seconds + 40)
            if pull < pulls:
                log("Wiping the nozzle.")
                printer.wipe()
        return {"pulls": pulls}

    session.run(pull_all)
    log("Done. Look at the chute and the waste bin.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="Moonraker URL for the stock K2.")
    parser.add_argument("--slot", choices=sorted(SLOTS.values()), default="A")
    parser.add_argument("--material", choices=sorted(MATERIAL_TYPES), default="PETG")
    parser.add_argument("--temperature", type=int, required=True)
    parser.add_argument("--flow", type=float, default=25., help="mm³/s")
    parser.add_argument("--seconds", type=float, default=16.)
    parser.add_argument("--pulls", type=int, default=6)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    run(Printer(Moonraker(args.host), args.slot, args.material, args.temperature, args.output),
        args.flow, args.seconds, args.pulls)
