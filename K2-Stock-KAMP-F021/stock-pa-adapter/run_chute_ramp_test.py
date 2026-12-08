"""Does the chute's best PA change with how fast the flow ramps? A supervised experiment in the purge chute.

Each chute stroke steps the extruder slow → peak → slow. The head barely moves, so its acceleration sets
how fast the volumetric flow ramps: ramp (mm³/s²) = head accel × peak flow, because the fast segment
moves 1 mm/s. A real line ramps at print accel × line area. This script picks the head acceleration
that reproduces the ramp of a real acceleration, then scores the same PA candidates at each ramp and
flow. If the best PA moves with the ramp, a chute-based Adaptive PA is worth building.
"""

import argparse
import json
import statistics
from pathlib import Path

from printer import (CALIBRATION_LIMITS, CALIBRATION_SMOOTH, PURGE_POSITION, SLOTS, Moonraker, Printer,
                     limit_command)
from scoring import score_edges
from session import ChuteSession

PAS = (350, 450, 550, 650, 750, 850)  # Ten-thousandths of a second.
STEP = "step"  # The normal chute stroke: head accel 500, an almost instant flow change.


def head_accel(print_accel, line_area, flow):
    """Head acceleration whose flow ramp in the stroke matches a real line at print_accel."""
    return print_accel * line_area / flow


def conditions(flows, accels, line_area):
    rows = []
    for flow in flows:
        for accel in (*accels, STEP):
            head = CALIBRATION_LIMITS[0] if accel == STEP else head_accel(accel, line_area, flow)
            rows.append({"flow": flow, "print_accel": accel, "head_accel": head, "ramp_mm3_s2": head * flow})
    return rows


def stroke(printer, condition, k, repeat, stamp, diameter, prime_mm):
    printer.check_ready()
    accel = condition["print_accel"]
    name = f"{printer.slot.lower()}_ramp_{stamp}_{k}_{round(condition['flow'])}_{accel}_{repeat}"
    head = condition["head_accel"]
    printer.send(f"SET_PRESSURE_ADVANCE ADVANCE={k / 10000:.4f} SMOOTH_TIME={CALIBRATION_SMOOTH}",
                 f"G1 E{prime_mm:g} F120", "M400", limit_command((head, head)),
                 f"STOCK_PA_DIRECT_STROKE NAME={name} FLOW={condition['flow']:.8f} SLOT={printer.slot}"
                 f" MATERIAL={printer.material} TEMPERATURE={printer.temperature} DIAMETER={diameter:.8f}",
                 limit_command(CALIBRATION_LIMITS), f"G1 X{PURGE_POSITION[0]:g} F120", "M400", timeout=90)
    filename = f"stock_pa_direct_{name}.json"
    result = score_edges(printer.download_capture(filename))
    edges = [result[edge]["rms"] if result[edge] else None for edge in ("rise", "fall")]
    return {"flow": condition["flow"], "print_accel": accel, "head_accel": head, "pa": k / 10000,
            "repeat": repeat, "file": filename, "rise": edges[0], "fall": edges[1],
            "quality": result["quality"]}


def summarize(captures):
    """Best PA per condition: the lowest median of the mean rise/fall RMS, with a parabola through its neighbours."""
    table = {}
    for c in captures:
        if c["rise"] is not None and c["fall"] is not None:
            key = (c["flow"], str(c["print_accel"]))
            table.setdefault(key, {}).setdefault(c["pa"], []).append((c["rise"] + c["fall"]) / 2)
    out = []
    for (flow, accel), by_pa in sorted(table.items()):
        curve = sorted((pa, statistics.median(v), len(v)) for pa, v in by_pa.items())
        i = min(range(len(curve)), key=lambda n: curve[n][1])
        best = curve[i][0]
        if 0 < i < len(curve) - 1:
            (x0, y0, _), (x1, y1, _), (x2, y2, _) = curve[i - 1:i + 2]
            bend = y0 - 2 * y1 + y2
            if bend > 0:
                best = x1 + (x2 - x1) * (y0 - y2) / (2 * bend)
        out.append({"flow": flow, "print_accel": accel, "best_pa": round(best, 4), "edge": i in (0, len(curve) - 1),
                    "curve": [(pa, round(score, 4), n) for pa, score, n in curve]})
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--slot", required=True, choices=sorted(SLOTS.values()))
    parser.add_argument("--material", required=True)
    parser.add_argument("--temperature", type=int, required=True)
    parser.add_argument("--flows", type=float, nargs="+", required=True)
    parser.add_argument("--accels", type=float, nargs="+", default=(1000., 5000., 12000.))
    parser.add_argument("--line-area", type=float, required=True, help="Outer wall flow ÷ speed, mm².")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    stop = args.output / "STOP"

    def check_cancel():
        if stop.exists():
            raise RuntimeError("Stopped by the STOP file.")

    printer = Printer(Moonraker(args.host), args.slot, args.material, args.temperature, args.output, check_cancel)
    session = ChuteSession(printer, "chute_ramp", print, .4)
    session.open()
    stamp = session.stamp
    rows = conditions(args.flows, [int(a) for a in args.accels], args.line_area)
    report = session.report
    report.update(line_area_mm2=args.line_area, conditions=rows, captures=[])

    def measure(_session):
        printer.check_position(printer.status())
        printer.send(limit_command(CALIBRATION_LIMITS), "G90", "M83", "M220 S100", "M221 S100")
        total = len(PAS) * len(rows) * 2
        for repeat in (1, 2):
            for k in (PAS if repeat == 1 else reversed(PAS)):
                for condition in (rows if repeat == 1 else reversed(rows)):
                    check_cancel()
                    if report["strokes"] and report["strokes"] % 2 == 0:
                        printer.wipe()
                    row = stroke(printer, condition, k, repeat, stamp, 1.75, 3.0)
                    report["strokes"] += 1
                    report["captures"].append(row)
                    print(f"[{report['strokes']}/{total}] PA {row['pa']:.4f} flow {row['flow']:g} accel "
                          f"{row['print_accel']} (head {row['head_accel']:.1f}): rise {row['rise']} fall {row['fall']}",
                          flush=True)
                    report["results"] = summarize(report["captures"])
                    session.report_path.write_text(json.dumps(report, indent=1), encoding="utf-8")
        return {}

    try:
        session.run(measure)
    finally:
        report["results"] = summarize(report["captures"])
        session.report_path.write_text(json.dumps(report, indent=1), encoding="utf-8")
        for result in report["results"]:
            print(f"flow {result['flow']:g} accel {result['print_accel']}: best PA {result['best_pa']:.4f}"
                  + (" (at the edge of the candidates)" if result["edge"] else ""), flush=True)


if __name__ == "__main__":
    main()
