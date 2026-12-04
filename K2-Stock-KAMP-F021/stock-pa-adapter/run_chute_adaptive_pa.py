"""Auto Adaptive PA measured in the purge chute instead of on a printed tower.

The chute ramp test (2026-12-03, PETG) found that the best chute PA follows the flow but not the flow
ramp rate, so acceleration is left out: each distinct loop flow gets its own PA search with the normal
chute stroke, and every loop at that flow, at any acceleration, takes that PA. Orca's model rows stay
the same shape as the tower's (PA, flow, acceleration).
"""

import json
import math

from analyze_sweep import score_edges
from run_adaptive_pa import MAX_SEARCH_PA, MIN_SEARCH_PA, LoopSearch
from run_short_pa_sweep import CALIBRATION_LIMITS, CALIBRATION_SMOOTH, limit_command

GROUP_SPAN = 2.5  # mm³/s. Flows this close share one search: the chute repeats to about ±0.006 PA.
MIN_FLOW = 6.  # mm³/s. Lower peaks give too weak a pressure step to score.
PRIME_MM = 3.
STROKES_PER_WIPE = 2


def flow_groups(conditions, peak_limit):
    """Measured flows, ascending, and the index of the group each condition belongs to."""
    order = sorted(range(len(conditions)), key=lambda i: conditions[i]["flow"])
    groups = []
    for i in order:
        flow = conditions[i]["flow"]
        if groups and flow <= groups[-1][0] + GROUP_SPAN:
            groups[-1][1].append(i)
        else:
            groups.append((flow, [i]))
    measured = []
    index = [None] * len(conditions)
    for number, (_, items) in enumerate(groups):
        mean = sum(conditions[i]["flow"] for i in items) / len(items)
        measured.append(min(max(mean, MIN_FLOW), peak_limit))
        for i in items:
            index[i] = number
    # Capping at the peak limit can merge the top groups.
    merged, remap = [], []
    for flow in measured:
        if merged and math.isclose(flow, merged[-1]):
            remap.append(len(merged) - 1)
        else:
            merged.append(flow)
            remap.append(len(merged) - 1)
    return merged, [remap[i] for i in index]


class ChuteSearch(LoopSearch):
    def __init__(self, flow, start, lower, upper):
        super().__init__({"feature": "chute", "flow": flow, "speed": 0., "acceleration": 0.,
                          "corner_velocity": 0., "inset": 0.}, start, lower, upper)

    def status(self):
        label = f"{self.loop['flow']:.4g} mm³/s"
        if self.done:
            entry = self.result()
            if entry["pa"] is None:
                return f"{label}: done, no PA"
            return f"{label}: done, PA {entry['pa']:.4f}" + (" (limit)" if entry.get("capped") else "")
        return f"{label}: {self.STAGES[self.stage]}"


def measure(sweep, conditions, stamp, report, request, update, peak_limit):
    """PA per distinct flow in the chute, then one point per tower condition."""
    diameter = request["filament_diameter_mm"]
    lower = round(MIN_SEARCH_PA * 10000)
    upper = round(MAX_SEARCH_PA * 10000)
    start = max(lower, min(upper, round(request["pa_seed"] * 10000)))
    flows, group = flow_groups(conditions, peak_limit)
    searches = [ChuteSearch(flow, start, lower, upper) for flow in flows]
    report.update(flows=flows, groups=[{"feature": c["feature"], "flow": c["flow"], "acceleration": c["acceleration"],
                                         "measured_flow": flows[g]} for c, g in zip(conditions, group)])
    sweep.check_position(sweep.status())
    sweep.send(limit_command(CALIBRATION_LIMITS), "G90", "M83", "M220 S100", "M221 S100")
    strokes = 0

    def stroke(search, k, repeat):
        nonlocal strokes
        sweep.check_cancel()
        if strokes and strokes % STROKES_PER_WIPE == 0:
            sweep.wipe()
        current = sweep.status()
        if not sweep.idle(current):
            raise RuntimeError("The printer is no longer idle.")
        sweep.check_filament(current)
        sweep.check_position(current)
        nozzle = current["extruder"]
        if nozzle["target"] != sweep.temperature or abs(nozzle["temperature"] - sweep.temperature) > 5:
            raise RuntimeError("The nozzle temperature moved outside the calibration range.")
        flow = search.loop["flow"]
        update(f"Chute Adaptive PA · PA {k / 10000:.4f} at {flow:.4g} mm³/s · repeat {repeat}\n"
               + "\n".join(s.status() for s in searches))
        name = f"{sweep.slot.lower()}_capa_{stamp}_{round(flow * 10)}_{k}_{repeat}"
        sweep.send(f"SET_PRESSURE_ADVANCE ADVANCE={k / 10000:.4f} SMOOTH_TIME={CALIBRATION_SMOOTH}",
                   f"G1 E{PRIME_MM:g} F120", "M400",
                   f"STOCK_PA_DIRECT_STROKE NAME={name} FLOW={flow:.8f} BAND=PEAK SLOT={sweep.slot}"
                   f" MATERIAL={sweep.material} TEMPERATURE={sweep.temperature} DIAMETER={diameter:.8f}",
                   "G1 X115 F120", "M400", timeout=60)
        strokes += 1
        filename = f"stock_pa_direct_{name}.json"
        data = sweep.read(f"/server/files/config/{filename}")
        (sweep.folder / filename).write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        result = score_edges(data)
        rise, fall = result["rise"], result["fall"]
        scores = [rise["rms"], fall["rms"]] if rise and fall else None
        search.captures.append({"pa": k / 10000, "repeat": repeat, "scores": scores, "flow": {"cruise_mm3_s": flow},
                                "reason": None if scores else "unscored_edge", "quality": result["quality"],
                                "file": filename})

    while True:
        for search in searches:
            search.advance()
        active = [search for search in searches if not search.done]
        if not active:
            break
        wanted = {search: search.pending() for search in active}
        for repeat in (1, 2):
            for search in (active if repeat == 1 else reversed(active)):
                for k in sorted(wanted[search], reverse=(repeat == 2)):
                    stroke(search, k, repeat)
    results = [search.result() for search in searches]
    report["searches"] = results
    for flow, entry in zip(flows, results):
        if entry.get("capped"):
            update(f"PA limit reached at {flow:.4g} mm³/s: the {entry['pa']:.4f} limit is used.")
    points = []
    for condition, g in zip(conditions, group):
        entry = results[g]
        point = {key: condition[key] for key in ("feature", "flow", "speed", "acceleration")}
        point.update(pa=entry["pa"], measured_flow=flows[g], chute_flow=flows[g])
        for key in ("selected_scores", "capped", "reason"):
            if key in entry:
                point[key] = entry[key]
        points.append(point)
    report["conditions"] = points
    return points
