"""The PA search, measured with strokes in the purge chute. Auto PA and Auto Adaptive PA both use it.

Each stroke steps the extruder slow → peak → slow at one PA and is scored on both edges. A search per
flow tries candidates, widens while its best PA sits at the edge, then refines. The chute ramp test
(2026-12-03, PETG) found that the best chute PA follows the flow but not the flow ramp rate, so a
search per distinct flow covers every acceleration at that flow.

PA values are integer ten-thousandths of a second (k) inside this module and floats in its results.
The printed-tower Adaptive PA this replaced is in commit 60261ab (run_adaptive_pa.py).
"""

import math
import statistics

from printer import CALIBRATION_LIMITS, CALIBRATION_SMOOTH, PURGE_POSITION, limit_command
from scoring import score_edges

GROUP_SPAN = 2.5  # mm³/s. Flows this close share one search: the chute repeats to about ±0.006 PA.
MIN_FLOW = 6.  # mm³/s. Lower peaks give too weak a pressure step to score.
PRIME_MM = 3.
STROKES_PER_WIPE = 2
MIN_K, MAX_K = 100, 1500  # The searched PA range, 0.0100–0.1500.
SEED_OFFSETS = (-100, -50, 0, 50, 100)
EXTEND_STEP = 50
REFINE_STEPS = (25, 5)
MIN_TOLERANCE = .005
# The printer's stroke: head speed (mm/min) and seconds of the slow, peak and slow segments.
STROKE = ((24, .85), (60, .60), (24, .85))
SLOW_RATIO = .55


def pa(k):
    return k / 10000


def check_stroke(extruder, diameter, flow):
    """Refuse before heating a stroke the printer would refuse: the same limits as STOCK_PA_DIRECT_STROKE."""
    if not math.isclose(diameter, extruder["filament_diameter"], rel_tol=.005):
        raise RuntimeError("Set the printer's filament diameter in the Orca filament preset.")
    area = math.pi * (diameter / 2) ** 2
    peak = flow / area
    for (velocity, duration), speed in zip(STROKE, (peak * SLOW_RATIO, peak, peak * SLOW_RATIO)):
        if (speed > extruder["max_extrude_only_velocity"] or speed * duration > extruder["max_extrude_only_distance"]
                or speed * area / (velocity / 60) > extruder["max_extrude_cross_section"]):
            raise RuntimeError(f"A {flow:.4g} mm³/s chute stroke exceeds the printer's extrusion limits.")


def rank(captures):
    """Rows per PA with two scored repeats, and the lowest PA within tolerance of the best."""
    candidates = {}
    for capture in captures:
        if capture["scores"] is not None:
            candidates.setdefault(capture["k"], []).append(capture["scores"])
    rows = []
    for k, repeats in sorted(candidates.items()):
        if len(repeats) >= 2:
            rise, fall = zip(*repeats, strict=True)
            midpoints = [statistics.median(edge) for edge in (rise, fall)]
            rows.append({"k": k, "scores": midpoints, "worst": max(midpoints),
                         "noise": max((max(edge) - min(edge)) / 2 for edge in (rise, fall))})
    if not rows:
        return rows, None
    best = min(row["worst"] for row in rows)
    choice = next(row for row in rows if row["worst"] <= best + tolerance(rows))
    return rows, choice


def tolerance(rows):
    return max(MIN_TOLERANCE, statistics.median(row["noise"] for row in rows))


def limit_bound(rows, lower, upper):
    """The tested edge row sitting on a hard PA limit, if it ties the best score, else None.

    Scores that are still equal or better at the limit mean the real optimum lies beyond it.
    """
    best = min(row["worst"] for row in rows)
    for row, limit in ((rows[-1], upper), (rows[0], lower)):
        if row["k"] == limit and row["worst"] <= best + tolerance(rows):
            return row
    return None


class Search:
    """The PA search for one flow.

    It asks for the seed and ±0.005/±0.010 first, widens outward in EXTEND_STEP while its best PA sits
    at the edge, then refines at ±0.0025 and ±0.0005. It is done when refined or pinned at a limit;
    a finished search takes no more strokes.
    """

    STAGES = {"seed": "first sweep", "widen": "widening", "fine": "refining ±0.0025", "finest": "refining ±0.0005"}

    def __init__(self, flow, seed, lower=MIN_K, upper=MAX_K):
        self.flow, self.lower, self.upper = flow, lower, upper
        start = max(lower, min(upper, seed))
        self.wanted = {max(lower, min(upper, start + offset)) for offset in SEED_OFFSETS}
        self.captures = []
        self.stage = "seed"
        self.done = False
        self.choice = self.rows = None
        self.capped = False

    def tested(self):
        return {capture["k"] for capture in self.captures}

    def pending(self):
        return set() if self.done else self.wanted - self.tested()

    def advance(self):
        """Move to the next search stage once the current one has been measured."""
        while not self.done and not self.pending():
            self.rows, self.choice = rank(self.captures)
            if self.choice is None:
                self.done = True
                break
            center = self.choice["k"]
            if self.stage in ("seed", "widen"):
                ks = [row["k"] for row in self.rows]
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
                self.stage, step = "fine", REFINE_STEPS[0]
            elif self.stage == "fine":
                self.stage, step = "finest", REFINE_STEPS[1]
            else:
                self.done = True
                break
            self.wanted |= {k for k in (center - step, center + step) if self.lower <= k <= self.upper}

    def status(self):
        """One progress line: the flow, and its result or the current stage."""
        label = f"{self.flow:.4g} mm³/s"
        if not self.done:
            return f"{label}: {self.STAGES[self.stage]}"
        entry = self.result()
        if entry["pa"] is None:
            return f"{label}: done, no PA"
        return f"{label}: done, PA {entry['pa']:.4f}" + (" (limit)" if entry.get("capped") else "")

    def result(self):
        """The chosen PA, if bracketed by worse candidates or pinned at a limit, with the evidence."""
        entry = {"flow": self.flow, "pa": None,
                 "scores": [dict(row, pa=pa(row["k"])) for row in self.rows or []],
                 "captures": [dict(capture, pa=pa(capture["k"])) for capture in self.captures]}
        rows, choice = self.rows, self.choice
        if choice and (self.capped or len(rows) >= 3 and rows[0]["k"] < choice["k"] < rows[-1]["k"]):
            entry.update(pa=pa(choice["k"]), selected_scores=choice["scores"])
            if self.capped:
                entry["capped"] = True
        else:
            entry["reason"] = "No bracketed PA with two usable traces per candidate."
        return entry


def flow_groups(flows, ceiling):
    """Measured flows, ascending, and the index of the group each input flow belongs to.

    Flows within GROUP_SPAN share their mean, raised to MIN_FLOW and capped at the ceiling.
    """
    order = sorted(range(len(flows)), key=lambda i: flows[i])
    groups = []
    for i in order:
        if groups and flows[i] <= groups[-1][0] + GROUP_SPAN:
            groups[-1][1].append(i)
        else:
            groups.append((flows[i], [i]))
    measured = []
    index = [None] * len(flows)
    for number, (_, items) in enumerate(groups):
        mean = sum(flows[i] for i in items) / len(items)
        measured.append(min(max(mean, MIN_FLOW), ceiling))
        for i in items:
            index[i] = number
    # Capping at the ceiling can merge the top groups.
    merged, remap = [], []
    for flow in measured:
        if not (merged and math.isclose(flow, merged[-1])):
            merged.append(flow)
        remap.append(len(merged) - 1)
    return merged, [remap[i] for i in index]


def measure(printer, flows, seed, diameter, stamp, report, update, title):
    """Search each flow in the chute, interleaving the searches. Returns one result per flow.

    seed is the starting PA in ten-thousandths. Strokes wipe the nozzle every STROKES_PER_WIPE.
    """
    searches = [Search(flow, seed) for flow in flows]
    printer.check_position(printer.status())
    printer.send(limit_command(CALIBRATION_LIMITS), "G90", "M83", "M220 S100", "M221 S100")
    strokes = 0

    def stroke(search, k, repeat):
        nonlocal strokes
        printer.check_cancel()
        if strokes and strokes % STROKES_PER_WIPE == 0:
            printer.wipe()
        printer.check_ready()
        update(f"{title} · PA {pa(k):.4f} at {search.flow:.4g} mm³/s · repeat {repeat}\n"
               + "\n".join(s.status() for s in searches))
        name = f"{printer.slot.lower()}_pa_{stamp}_{round(search.flow * 10)}_{k}_{repeat}"
        printer.send(f"SET_PRESSURE_ADVANCE ADVANCE={pa(k):.4f} SMOOTH_TIME={CALIBRATION_SMOOTH}",
                     f"G1 E{PRIME_MM:g} F120", "M400",
                     f"STOCK_PA_DIRECT_STROKE NAME={name} FLOW={search.flow:.8f} SLOT={printer.slot}"
                     f" MATERIAL={printer.material} TEMPERATURE={printer.temperature} DIAMETER={diameter:.8f}",
                     f"G1 X{PURGE_POSITION[0]:g} F120", "M400", timeout=60)
        strokes += 1
        report["strokes"] = strokes
        filename = f"stock_pa_direct_{name}.json"
        result = score_edges(printer.download_capture(filename))
        rise, fall = result["rise"], result["fall"]
        scores = [rise["rms"], fall["rms"]] if rise and fall else None
        search.captures.append({"k": k, "repeat": repeat, "scores": scores, "file": filename,
                                "reason": None if scores else "unscored_edge", "quality": result["quality"]})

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
    for entry in results:
        if entry.get("capped"):
            update(f"PA limit reached at {entry['flow']:.4g} mm³/s: the {entry['pa']:.4f} limit is used.")
    return results
