"""Auto Adaptive PA, measured in the purge chute.

The chute ramp test (2026-12-03, PETG) found that the best chute PA follows the flow but not the flow
ramp rate, so acceleration is left out: each distinct loop flow gets its own PA search with the normal
chute stroke, and every loop at that flow, at any acceleration, takes that PA. Orca's model rows keep
the usual shape (PA, flow, acceleration).

The printed-tower Adaptive PA this replaced is in commit 60261ab (run_adaptive_pa.py).
"""

import json
import math
import statistics

from analyze_sweep import score_edges
from run_short_pa_sweep import CALIBRATION_LIMITS, CALIBRATION_SMOOTH, limit_command

GROUP_SPAN = 2.5  # mm³/s. Flows this close share one search: the chute repeats to about ±0.006 PA.
MIN_FLOW = 6.  # mm³/s. Lower peaks give too weak a pressure step to score.
PRIME_MM = 3.
STROKES_PER_WIPE = 2
MAX_PA = .15
MIN_SEARCH_PA = .01
MAX_SEARCH_PA = .15
EXTEND_STEP = 50  # Ten-thousandths of a second.
DEFAULT_RETRACT_MM = 1.
DEFAULT_RETRACT_SPEED = 30.  # mm/s
# Orca features whose real flow and acceleration the model covers.
FEATURES = ("outer_wall", "inner_wall", "solid_infill", "sparse_infill", "gap_fill", "slowed_outer_wall")
LABELS = {"outer_wall": "Outer wall", "inner_wall": "Inner wall", "solid_infill": "Internal solid infill",
          "sparse_infill": "Sparse infill", "gap_fill": "Gap fill", "slowed_outer_wall": "Slowed outer wall"}


def retraction(request):
    """(length mm, speed mm/s) from the filament preset's override, else the defaults."""
    return (request.get("retraction_mm", DEFAULT_RETRACT_MM),
            request.get("retraction_speed_mm_s", DEFAULT_RETRACT_SPEED))


def grid(request):
    """The feature loops from Orca, each with its real flow, speed and acceleration."""
    loops = request.get("loops")
    if (not isinstance(loops, dict) or not {"outer_wall", "inner_wall"} <= loops.keys()
            or not loops.keys() <= set(FEATURES)):
        raise ValueError("Supply the outer and inner wall, and optional infill and slowed wall loops, from Orca.")
    seed = request.get("pa_seed")
    if type(seed) not in (int, float) or not 0 <= seed <= MAX_PA:
        raise ValueError(f"Set a fixed starting PA between 0 and {MAX_PA:.3f} in the filament preset.")
    ceiling = request.get("max_flow_mm3_s")
    rows = []
    for feature in FEATURES:
        if feature not in loops:
            continue
        settings = loops[feature]
        if not isinstance(settings, dict):
            raise ValueError(f"Invalid {LABELS[feature].lower()} settings.")
        flow, speed, accel = (settings.get(key) for key in ("flow", "speed", "acceleration"))
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in (flow, speed, accel)):
            raise ValueError(f"Set a positive {LABELS[feature].lower()} flow, speed and acceleration.")
        if type(ceiling) in (int, float) and flow > ceiling * 1.0001:
            raise ValueError(f"The {LABELS[feature].lower()} target exceeds the {ceiling:g} mm³/s max flow.")
        rows.append({"feature": feature, "flow": flow, "speed": speed, "acceleration": accel})
    groups = {}
    for row in rows:
        groups.setdefault(row["acceleration"], set()).add(round(row["flow"], 2))
    single = [accel for accel, flows in groups.items() if len(flows) < 2]
    if single:
        raise ValueError(f"Orca ignores an acceleration with a single flow ({', '.join(f'{a:g}' for a in single)} "
                         "mm/s²). Each acceleration needs two loops with different flows.")
    return rows


def rank(captures):
    candidates = {}
    for capture in captures:
        if capture["scores"] is not None:
            candidates.setdefault(capture["pa"], []).append(capture["scores"])
    rows = []
    for pa, repeats in sorted(candidates.items()):
        if len(repeats) >= 2:
            rise, fall = zip(*repeats, strict=True)
            midpoints = [statistics.median(edge) for edge in (rise, fall)]
            rows.append({"pa": pa, "scores": midpoints, "worst": max(midpoints),
                         "noise": max((max(edge) - min(edge)) / 2 for edge in (rise, fall))})
    if not rows:
        return rows, None
    best = min(row["worst"] for row in rows)
    choice = next(row for row in rows if row["worst"] <= best + tolerance(rows))
    return rows, choice


def tolerance(rows):
    return max(.005, statistics.median(row["noise"] for row in rows))


def limit_bound(rows, lower, upper):
    """The tested edge row sitting on a hard PA limit, if it ties the best score, else None.

    Scores that are still equal or better at the limit mean the real optimum lies beyond it.
    """
    best = min(row["worst"] for row in rows)
    for row, limit in ((rows[-1], upper), (rows[0], lower)):
        if round(row["pa"] * 10000) == limit and row["worst"] <= best + tolerance(rows):
            return row
    return None


class Search:
    """The PA search for one flow, in ten-thousandths of a second.

    It asks for the seed and ±0.005/±0.010 first, widens outward in EXTEND_STEP while its best PA sits
    at the edge, then refines at ±0.0025 and ±0.0005. It is done when refined or pinned at a limit;
    a finished search takes no more strokes.
    """

    def __init__(self, loop, start, lower, upper):
        self.loop, self.lower, self.upper = loop, lower, upper
        self.captures = []
        self.stage = "seed"
        self.wanted = {max(lower, min(upper, start + offset)) for offset in (-100, -50, 0, 50, 100)}
        self.done = False
        self.choice = self.rows = None
        self.capped = False

    def tested(self):
        return {round(capture["pa"] * 10000) for capture in self.captures}

    def pending(self):
        return set() if self.done else self.wanted - self.tested()

    def advance(self):
        """Move to the next search stage once the current one has been printed."""
        while not self.done and not self.pending():
            self.rows, self.choice = rank(self.captures)
            if self.choice is None:
                self.done = True
                break
            center = round(self.choice["pa"] * 10000)
            if self.stage in ("seed", "widen"):
                ks = [round(row["pa"] * 10000) for row in self.rows]
                best = min(row["worst"] for row in self.rows)
                more = set()
                if center == min(ks) and center > self.lower:
                    more = {max(self.lower, center - EXTEND_STEP * n) for n in (1, 2)}
                # Keep going up while the highest tested PA still ties the best score: the optimum may lie
                # beyond it, and the tie-break toward lower PA would otherwise stop the search too early.
                elif (center == max(ks) or self.rows[-1]["worst"] <= best + tolerance(self.rows)) and max(ks) < self.upper:
                    more = {min(self.upper, max(ks) + EXTEND_STEP * n) for n in (1, 2)}
                more -= self.tested()
                if more:
                    self.stage = "widen"
                    self.wanted |= more
                    continue
                pinned = limit_bound(self.rows, self.lower, self.upper)
                if pinned:
                    self.choice, self.capped, self.done = pinned, True, True
                    break
                self.stage, step = "fine", 25
            elif self.stage == "fine":
                self.stage, step = "finest", 5
            else:
                self.done = True
                break
            self.wanted |= {k for k in (center - step, center + step) if self.lower <= k <= self.upper}

    STAGES = {"seed": "first sweep", "widen": "widening", "fine": "refining ±0.0025", "finest": "refining ±0.0005"}

    def status(self):
        """One progress line: the loop, its current best PA, and whether it is done or still searching."""
        label = LABELS[self.loop["feature"]]
        if self.done:
            entry = self.result()
            if entry["pa"] is None:
                return f"{label}: done, no PA"
            return f"{label}: done, PA {entry['pa']:.4f}" + (" (limit)" if entry.get("capped") else "")
        _, choice = rank(self.captures)
        best = f"best so far {choice['pa']:.4f}" if choice else "no score yet"
        return f"{label}: {self.STAGES[self.stage]}, {best}"

    def result(self):
        entry = {key: self.loop[key] for key in ("feature", "flow", "speed", "acceleration", "corner_velocity",
                                                 "inset")}
        entry.update(pa=None, scores=self.rows or [], captures=self.captures)
        recorded = [c["flow"]["cruise_mm3_s"] for c in self.captures if "cruise_mm3_s" in c["flow"]]
        if recorded:
            entry["observed_flow"] = statistics.median(recorded)
        rows, choice = self.rows, self.choice
        if choice and (self.capped or len(rows) >= 3 and rows[0]["pa"] < choice["pa"] < rows[-1]["pa"]):
            measured = [c["flow"]["cruise_mm3_s"] for c in self.captures
                        if c["pa"] == choice["pa"] and c["scores"] is not None]
            entry.update(pa=choice["pa"], selected_scores=choice["scores"], measured_flow=statistics.median(measured))
            if self.capped:
                entry["capped"] = True
        else:
            entry["reason"] = entry.get("reason") or "No bracketed PA with two usable traces per candidate."
        return entry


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


class ChuteSearch(Search):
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
    """PA per distinct flow in the chute, then one point per feature loop."""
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
