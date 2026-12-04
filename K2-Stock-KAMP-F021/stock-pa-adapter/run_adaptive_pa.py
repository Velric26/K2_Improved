"""Measure PA for real print features on a printed tower, one loop per feature in every layer."""

import json
import math
import statistics
import time

from adaptive_pa_motion import COUPON_CENTER, MAX_ACCEL, MAX_LAYER_Z, MAX_LOOP_INSET, MAX_PA, MIN_ACCEL, MIN_SPAN
from adaptive_pa_motion import PRINT_COMMAND
from adaptive_pa_motion import coupon_span, ring_gcode, wall_ring
from analyze_sweep import MAX_EDGE_GAP, interval
from analyze_capture import clean_pressure, cv_segments
from run_short_pa_sweep import CALIBRATION_SMOOTH, limit_command, motion_limits

# START_PRINT heats, soaks per material, waits for the chamber minimum and meshes; allow it an hour.
START_PRINT_TIMEOUT = 3600
# START_PRINT switches these on for printing. Return them to the idle state END_PRINT leaves,
# without END_PRINT's CFS unload and motor shutdown.
END_RESTORE = ("SET_PIN PIN=extruder_fan VALUE=0", "SET_TEMPERATURE_FAN_SWITCH TEMPERATURE_FAN=chamber_fan VALUE=0",
               "TMC2208_STEALTHCHOP STEPPER=stepper_z VAL=0.2", "PRINT_PREPARE_CLEAR")
# The PA search widens until the best value is bracketed, but never leaves this range.
MIN_SEARCH_PA = .01
MAX_SEARCH_PA = .15
EXTEND_STEP = 50  # Ten-thousandths of a second.
# A U-shaped prime wall, two lines thick, hangs from the rear of the tower just right of the seam. Its open
# end joins the innermost loop printed in the same layer, so the tower walls hold it up. The head parks over
# its far corner between measured layers, so ooze lands there, and prints a layer of it before each measured
# layer to reset the nozzle pressure.
PRIME_OFFSET = 5.  # From the seam to the U's left leg.
PRIME_WIDTH = 6.
PRIME_DEPTH = 15.  # From the outer face to the bottom of the U.
PRIME_LENGTH = 4 * PRIME_DEPTH + 2 * PRIME_WIDTH  # Roughly, for the layer time.
PRIME_SPEED = 40
# Used when the filament preset does not override retraction.
DEFAULT_RETRACT_MM = 1.
DEFAULT_RETRACT_SPEED = 30.  # mm/s
PARK_HOVER = 1.
FIRST_LAYER_SPEED = 20
FIRST_LAYER_LIMITS = (500, 250)
# Unmeasured layers between the first layer and the test walls, ramping (speed mm/s, accel mm/s²)
# so the tower base bonds before the full wall speed and acceleration pull on it.
FOUNDATION_RAMP = ((30, 1000), (45, 1500), (60, 2000))
BRIM_WIDTH = 10.
# Orca's PA tower keeps the part and auxiliary fans off for its first layers; ABS warps with them on.
FANS_OFF = ("M106 S0", "M106 P2 S0")
SKIRT_GAP = 2.
MESH_MARGIN = 1.
CHAMBER_STATUS = "heater_generic chamber_heater"
TOWER_OBJECT = "K2_ADAPTIVE_PA_TOWER"
RESET_OBJECTS = "EXCLUDE_OBJECT_DEFINE RESET=1"


# Tower loops from the outside in. The outer wall is the outer face and the slowed outer wall the inner face.
FEATURES = ("outer_wall", "inner_wall", "solid_infill", "sparse_infill", "gap_fill", "slowed_outer_wall")
LABELS = {"outer_wall": "Outer wall", "inner_wall": "Inner wall", "solid_infill": "Internal solid infill",
          "sparse_infill": "Sparse infill", "gap_fill": "Gap fill", "slowed_outer_wall": "Slowed outer wall"}
# Real-print settings from Orca, with the value used when Orca does not send one, and the allowed range.
PRINT_SETTINGS = {
    "deretraction_speed_mm_s": (None, 5, 100), "restart_extra_mm": (0., 0, 2), "z_hop_mm": (0., 0, 2),
    "wipe_mm": (0., 0, 10), "wipe_retract_fraction": (1., 0, 1), "travel_speed_mm_s": (150., 20, 1000),
    "travel_acceleration": (5000., 500, 50000), "decel_factor": (1., .1, 1), "flow_ratio": (1., .5, 1.5),
    "fan_min_percent": (0., 0, 100), "fan_max_percent": (0., 0, 100), "fan_cooling_layer_time_s": (0., 0, 1000),
    "slow_down_layer_time_s": (0., 0, 1000), "fan_off_layers": (1, 0, 50), "aux_fan_percent": (0., 0, 100),
    "bed_temperature_other_c": (None, 45, 110)}


def print_settings(request):
    """The Orca print settings for the tower, filled with defaults and checked against their ranges."""
    given = request.get("print_settings") or {}
    if not isinstance(given, dict) or not given.keys() <= {*PRINT_SETTINGS, "outer_wall_first"}:
        raise ValueError("Unknown Adaptive PA print settings from Orca.")
    result = {"outer_wall_first": given.get("outer_wall_first", False) is True}
    for key, (default, low, high) in PRINT_SETTINGS.items():
        value = given.get(key, default)
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)
                                  or not low <= value <= high):
            raise ValueError(f"Set {key.replace('_', ' ')} between {low:g} and {high:g} in Orca.")
        result[key] = value
    if result["deretraction_speed_mm_s"] is None:
        result["deretraction_speed_mm_s"] = retraction(request)[1]
    if result["bed_temperature_other_c"] is None:
        result["bed_temperature_other_c"] = request.get("bed_temperature_c")
    return result


def grid(request, peak_limit):
    """The tower loops in outside-in order, each at the real speed, flow and acceleration of its feature."""
    loops = request.get("loops")
    if (not isinstance(loops, dict) or not {"outer_wall", "inner_wall"} <= loops.keys()
            or not loops.keys() <= set(FEATURES)):
        raise ValueError("Supply the outer and inner wall, and optional infill and slowed wall loops, from Orca.")
    ceiling, diameter, seed = (request.get(key) for key in ("max_flow_mm3_s", "filament_diameter_mm", "pa_seed"))
    if type(seed) not in (int, float) or not 0 <= seed <= MAX_PA:
        raise ValueError(f"Set a fixed starting PA between 0 and {MAX_PA:.3f} in the filament preset.")
    ratio = print_settings(request)["flow_ratio"]
    rows = []
    for feature in FEATURES:
        if feature not in loops:
            continue
        settings = loops[feature]
        if not isinstance(settings, dict):
            raise ValueError(f"Invalid {LABELS[feature].lower()} settings.")
        flow, speed, accel = (settings.get(key) for key in ("flow", "speed", "acceleration"))
        corner = settings.get("corner_velocity", 0.)
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in (flow, speed, accel)):
            raise ValueError(f"Set a positive {LABELS[feature].lower()} flow, speed and acceleration.")
        if type(corner) not in (int, float) or not 0 <= corner <= 25:
            raise ValueError(f"The {LABELS[feature].lower()} corner speed must be from 0 to 25 mm/s.")
        if not MIN_ACCEL <= accel <= MAX_ACCEL:
            raise ValueError(f"The {LABELS[feature].lower()} acceleration must be from {MIN_ACCEL:g} to {MAX_ACCEL:g} mm/s².")
        if flow > min(peak_limit, ceiling) * 1.0001:
            raise ValueError(f"The {LABELS[feature].lower()} target exceeds the supported "
                             f"{min(peak_limit, ceiling):g} mm³/s peak.")
        wall_ring(MIN_SPAN, 0., flow * ratio, speed, diameter)
        rows.append({"feature": feature, "flow": flow, "speed": speed, "acceleration": accel,
                     "corner_velocity": corner})
    groups = {}
    for row in rows:
        groups.setdefault(row["acceleration"], set()).add(round(row["flow"], 2))
    single = [accel for accel, flows in groups.items() if len(flows) < 2]
    if single:
        raise ValueError(f"Orca ignores an acceleration with a single flow ({', '.join(f'{a:g}' for a in single)} "
                         "mm/s²). Each acceleration needs two loops with different flows.")
    coupon_span(rows)
    return rows


def pack(loops, layer):
    """Insets that place the loops side by side, in the given order, from the outer face inwards."""
    insets, inset, previous = [], None, None
    for loop in loops:
        spacing = loop["flow"] / (loop["speed"] * layer)
        inset = 0. if inset is None else inset + (previous + spacing) / 2
        previous = spacing
        insets.append(inset)
    return insets


def layout(loops, layer, outer_wall_first):
    """Insets from the outer face inwards, and the print order a slicer would use for one layer."""
    for loop, inset in zip(loops, pack(loops, layer)):
        loop["inset"] = inset
    if loops[-1]["inset"] > MAX_LOOP_INSET:
        raise RuntimeError("The tower loops are too wide for the coupon. Check the line widths in Orca.")
    walls = ["outer_wall", "inner_wall"] if outer_wall_first else ["inner_wall", "outer_wall"]
    order = [*walls, "solid_infill", "sparse_infill", "gap_fill", "slowed_outer_wall"]
    return sorted(loops, key=lambda loop: order.index(loop["feature"]))


def fan_commands(settings, layer_number, layer_seconds):
    """Part and auxiliary fan for one tower layer, as Orca's cooling settings would set them.

    Orca's layer-time slowdown is not applied: it would print these short layers below the wall speeds.
    """
    if layer_number <= settings["fan_off_layers"]:
        part, aux = 0., 0.
    else:
        low, high = settings["fan_min_percent"], settings["fan_max_percent"]
        slow, cool = settings["slow_down_layer_time_s"], settings["fan_cooling_layer_time_s"]
        if layer_seconds >= cool:
            part = low
        elif layer_seconds <= slow or cool <= slow:
            part = high
        else:
            part = high - (high - low) * (layer_seconds - slow) / (cool - slow)
        aux = settings["aux_fan_percent"]
    return f"M106 S{round(part * 255 / 100)}", f"M106 P2 S{round(aux * 255 / 100)}"

def validate_coupon(request):
    layer = request.get("layer_height_mm")
    first = request.get("first_layer_height_mm")
    bed = request.get("bed_temperature_c")
    nozzle = request["nozzle_mm"]
    if (any(type(v) not in (int, float) or not .14 <= v <= .8 * nozzle for v in (layer, first))
            or type(bed) is not int or not 45 <= bed <= 100):
        raise ValueError("Use Orca layer heights from 0.14 mm to 80% of nozzle size and a 45–100 °C bed.")
    chamber = request.get("chamber_temperature_c", 0)
    if type(chamber) is not int or not 0 <= chamber <= 60:
        raise ValueError("Set the Adaptive PA filament chamber target to 0–60 °C.")
    chamber_min = request.get("chamber_minimum_c", 0)
    if type(chamber_min) is not int or not 0 <= chamber_min <= chamber:
        raise ValueError("Set the filament's minimal chamber temperature from 0 °C to the chamber target.")
    print_settings(request)


def chamber_target(sweep):
    status = sweep.read("/printer/objects/query?heater_generic%20chamber_heater=target")["result"]["status"]
    return status.get(CHAMBER_STATUS, {}).get("target")


def start_print_line(temperature, material, bed, chamber=0, chamber_min=0):
    """The same START_PRINT line Orca's K2 machine start G-code emits for this filament."""
    line = f"START_PRINT EXTRUDER_TEMP={temperature} BED_TEMP={bed} MATERIAL={material}"
    if chamber:
        line += f" CHAMBER_TEMP={chamber} CHAMBER_MIN={chamber_min}"
    return line


def prepare_bed(sweep, skirt_moves, line, report, update):
    """Run the printer's own START_PRINT with the tower as its only KAMP mesh object."""
    x, y = zip(*(move[:2] for move in skirt_moves))
    skirt_lo, skirt_hi = (min(x), min(y)), (max(x), max(y))
    # Ask KAMP for a margin past the skirt; its grid rounding may trim the edges slightly,
    # so coverage is checked against the skirt itself.
    lo_x, lo_y = (round(v - MESH_MARGIN, 3) for v in skirt_lo)
    hi_x, hi_y = (round(v + MESH_MARGIN, 3) for v in skirt_hi)
    polygon = [[lo_x, lo_y], [hi_x, lo_y], [hi_x, hi_y], [lo_x, hi_y]]
    encoded = json.dumps(polygon, separators=(",", ":"))
    try:
        sweep.send(RESET_OBJECTS,
                   f"EXCLUDE_OBJECT_DEFINE NAME={TOWER_OBJECT} CENTER={COUPON_CENTER:g},{COUPON_CENTER:g} POLYGON={encoded}")
        objects = sweep.read("/printer/objects/query?exclude_object=objects")["result"]["status"]["exclude_object"]["objects"]
        if len(objects) != 1 or objects[0]["name"] != TOWER_OBJECT or objects[0].get("polygon") != polygon:
            raise RuntimeError("KAMP needs the Adaptive PA tower as its sole mesh object.")
        sweep.check_cancel()
        update("Running the printer's START_PRINT: heating, homing, bed mesh around the tower and nozzle wipe. "
               "Cancel takes effect when it finishes.")
        report["start_print"] = line
        sweep.send("G90", line, "M400", timeout=START_PRINT_TIMEOUT)
        sweep.check_cancel()
        status = sweep.read("/printer/objects/query?bed_mesh&configfile=settings")["result"]["status"]
        mesh = status["bed_mesh"]
        full = status["configfile"]["settings"]["bed_mesh"]
        matrix = mesh["probed_matrix"]
        if (not mesh["profile_name"] or not matrix or not matrix[0]
                or any(v > limit for v, limit in zip(mesh["mesh_min"], skirt_lo, strict=True))
                or any(v < limit for v, limit in zip(mesh["mesh_max"], skirt_hi, strict=True))
                or (mesh["mesh_min"] == full["mesh_min"] and mesh["mesh_max"] == full["mesh_max"])):
            raise RuntimeError("The adaptive mesh did not cover the skirt or used the full bed.")
    finally:
        if sweep.idle(sweep.status()):
            sweep.send(RESET_OBJECTS)
    sweep.park_after_purge(sweep.status())
    return {"min": mesh["mesh_min"], "max": mesh["mesh_max"], "probe_count": [len(matrix[0]), len(matrix)]}


def print_ring(sweep, span, inset, flow, speed, diameter, z):
    (x, y), moves = wall_ring(span, inset, flow, speed, diameter)
    sweep.send("G90", "M83", "M220 S100", "M221 S100", f"G1 Z{z + 1:.5f} F600",
               f"G1 X{x:.5f} Y{y:.5f} F4800", f"G1 Z{z:.5f} F600", *ring_gcode(moves, speed), "M400", timeout=65)


def retraction(request):
    """(length mm, speed mm/s) from the filament preset's override, else the defaults."""
    return (request.get("retraction_mm", DEFAULT_RETRACT_MM),
            request.get("retraction_speed_mm_s", DEFAULT_RETRACT_SPEED))


def rear_edge_y(span, inset, x):
    """Y of the tower's rear edge right of the seam, at the given inset."""
    (x0, y0), moves = wall_ring(span, inset, 1., 100., 1.75)
    x1, y1 = moves[-2][:2]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def prime_start(span):
    """The U's far left corner, where each prime layer starts and the head parks."""
    x = COUPON_CENTER + PRIME_OFFSET
    return x, rear_edge_y(span, 0., x) - PRIME_DEPTH


def innermost(loops, layer):
    """(inset, line spacing) of the innermost loop, which the prime wall joins."""
    loop = max(loops, key=lambda loop: loop["inset"])
    return loop["inset"], loop["flow"] / (loop["speed"] * layer)


def prime_tower_gcode(span, wall, line_area, speed, diameter, z, height, unretract=None):
    """One layer of the U prime wall, joined to the (inset, spacing) wall: undo the (length, speed)
    retraction if given, then print two nested U lines."""
    u = line_area / height
    ratio = line_area / (math.pi * (diameter / 2) ** 2)
    left, bottom = prime_start(span)
    right = left + PRIME_WIDTH
    inset, spacing = wall

    def top(x):
        return rear_edge_y(span, inset, x) - (spacing + u) / 2

    if not 0 < u <= PRIME_WIDTH / 4 or top(right) - bottom < 4 * u:
        raise ValueError("The prime wall line width does not fit its footprint.")
    path = ((right, bottom), (right, top(right)), (right - u, top(right - u)), (right - u, bottom + u),
            (left + u, bottom + u), (left + u, top(left + u)), (left, top(left)), (left, bottom))
    lines = ["G90", "M83", "M220 S100", "M221 S100"]
    if unretract:
        lines.append(f"G1 E{unretract[0]:.3f} F{unretract[1] * 60:.0f}")
    lines += [f"G1 Z{z + PARK_HOVER:.5f} F600", f"G1 X{left:.5f} Y{bottom:.5f} F6000", f"G1 Z{z:.5f} F600"]
    previous = (left, bottom)
    for point in path:
        lines.append(f"G1 X{point[0]:.5f} Y{point[1]:.5f} E{math.dist(previous, point) * ratio:.7f} "
                     f"F{speed * 60:.1f}")
        previous = point
    return lines


def print_prime_tower(sweep, span, wall, line_area, speed, diameter, z, height, unretract=None):
    sweep.send(*prime_tower_gcode(span, wall, line_area, speed, diameter, z, height, unretract), "M400",
               timeout=65)


def first_layer_paths(width, height, loop_insets):
    """First-layer flow, the skirt offset, and the brim rings followed by every tower loop, inside out."""
    spacing = width - height * (1 - math.pi / 4)
    if not .2 <= spacing <= 1.2:
        raise RuntimeError("The first-layer line width is outside the tower's extrusion bounds.")
    brim_loops = round(BRIM_WIDTH / spacing)
    brim = tuple(-index * spacing for index in range(brim_loops, 0, -1))
    skirt = brim[0] - SKIRT_GAP - width
    return FIRST_LAYER_SPEED * height * spacing, skirt, brim + tuple(sorted(loop_insets, reverse=True))


def print_first_layer(sweep, span, borders, flow, diameter, height):
    limits = motion_limits(sweep.status())
    sweep.send(*FANS_OFF, limit_command(FIRST_LAYER_LIMITS),
               f"SET_PRESSURE_ADVANCE ADVANCE=0 SMOOTH_TIME={CALIBRATION_SMOOTH}")
    for border in borders:
        sweep.check_cancel()
        print_ring(sweep, span, border, flow, FIRST_LAYER_SPEED, diameter, height)
    print_prime_tower(sweep, span, (max(borders), flow / (FIRST_LAYER_SPEED * height)), flow / FIRST_LAYER_SPEED,
                      FIRST_LAYER_SPEED, diameter, height, height)
    sweep.send(limit_command(limits))


def print_foundation(sweep, span, loops, diameter, first, layer, seed, ratio=1., fans=None):
    """Print every tower loop slowly for FOUNDATION_RAMP layers and return the next free layer number."""
    limits = motion_limits(sweep.status())
    outer = next(loop for loop in loops if loop["feature"] == "outer_wall")
    for number, (speed, accel) in enumerate(FOUNDATION_RAMP, 1):
        sweep.check_cancel()
        accel = min(accel, min(loop["acceleration"] for loop in loops))
        commands = [limit_command((accel, accel / 2)),
                    f"SET_PRESSURE_ADVANCE ADVANCE={seed:.4f} SMOOTH_TIME={CALIBRATION_SMOOTH}"]
        if fans:
            commands[:0] = fans(number, sum(2 * span / min(speed, loop["speed"]) for loop in loops))
        sweep.send(*commands)
        z = first + number * layer
        print_prime_tower(sweep, span, innermost(loops, layer), outer["flow"] / outer["speed"], min(speed, PRIME_SPEED),
                          diameter, z, layer)
        for loop in loops:
            loop_speed = min(speed, loop["speed"])
            print_ring(sweep, span, loop["inset"], loop["flow"] * ratio * loop_speed / loop["speed"],
                       loop_speed, diameter, z)
    sweep.send(limit_command(limits))
    return len(FOUNDATION_RAMP)

def score_printed_wall(data, loop=None):
    """Score one loop of a capture: pressure against the planned flow through its corners.

    loop holds the loop's flow, speed, acceleration and its start and end print times. Without it the
    capture's own single-wall plan is used. The pressure baseline is the still nozzle before the first
    extruder move of the capture, so every loop of a layer shares it.
    """
    plan = data["planned_segments"]
    if loop is None:
        loop = {"flow": plan["wall_flow_mm3_s"], "speed": plan["xy_speed"], "accel": plan["xy_acceleration"],
                "start": plan.get("measured_start"), "end": plan.get("measured_end")}
    e_area = math.pi * (plan["filament_diameter_mm"] / 2) ** 2
    window = loop.get("start"), loop.get("end")
    measured = [row for row in data["moves"] if row[1] > 0 and (row[2] > 0 or row[3] != 0)
                and (None in window or window[0] - .002 <= row[0] < window[1] + .002)]
    if not measured:
        return None, {}, "no_extrusion_motion"
    peak = max(max(v, v + a * duration) for _, duration, v, a in measured) * e_area
    volume = sum(duration * (v + .5 * a * duration) for _, duration, v, a in measured) * e_area
    plateaus = [(start, end, v * e_area) for start, end, v, _ in cv_segments(measured)
                if end - start >= .09 and v * e_area >= peak * .95]
    flow = {"peak_mm3_s": peak, "volume_mm3": volume, "corner_flow_mm3_s": []}
    if not plateaus:
        return None, flow, "no_cruise_plateau"
    flow["cruise_mm3_s"] = cruise = statistics.median(v for _, _, v in plateaus)
    if abs(cruise - loop["flow"]) > max(.03, loop["flow"] * .025):
        return None, flow, "target_flow_not_reached"
    if data.get("stream_errors"):
        return None, flow, "motion_capture_error"
    clean = clean_pressure(data["samples"])
    if not clean:
        return None, flow, "no_pressure_samples"
    times, pressure = zip(*clean)
    first = min(row[0] for row in data["moves"] if row[1] > 0)
    rest = interval(times, pressure, first - .25, first - .04)
    steady = [p for start, end, _ in plateaus for p in interval(times, pressure, start + .04, end - .02)]
    if len(rest) < 20 or len(steady) < 20:
        return None, flow, "missing_pressure_baseline"
    zero, high = statistics.median(rest), statistics.median(steady)
    scale = high - zero
    if abs(scale) < 20000:
        return None, flow, "weak_pressure_step"
    edges = []
    corner_records = []
    for decel, accel in zip(measured, measured[1:]):
        start, duration, v, a = decel
        junction, ramp, low, rise = accel
        if (a >= 0 or rise <= 0 or not math.isclose(start + duration, junction, abs_tol=.002)
                or not math.isclose(v + a * duration, low, abs_tol=.04)
                or min(v, low + rise * ramp) * e_area < cruise * .90
                or low * e_area > cruise * .6):
            continue
        flow["corner_flow_mm3_s"].append(low * e_area)
        xy_factor = e_area * loop["speed"] / loop["flow"]
        speedup, slowdown = rise * xy_factor, -a * xy_factor
        tolerance = max(75., loop["accel"] * .08)
        if any(abs(value - loop["accel"]) > tolerance for value in (speedup, slowdown)):
            continue
        end = junction + ramp
        scores = []
        windows = ((junction, end + .045, accel), (start - .02, junction, decel))
        for begin, stop, (t0, duration, v0, rate) in windows:
            samples = interval(times, clean, begin, stop)
            ticks = [begin, *(t for t, _ in samples), stop]
            if len(samples) < 5 or max(b - a for a, b in zip(ticks, ticks[1:])) > MAX_EDGE_GAP:
                break
            residuals = [(p - zero) / scale -
                         (v0 + rate * min(duration, max(0., t - t0))) * e_area / cruise for t, p in samples]
            scores.append(math.sqrt(statistics.mean(value ** 2 for value in residuals)))
        if len(scores) == 2:
            edges.append(scores)
            corner_records.append({"time_s": junction, "flow_mm3_s": low * e_area, "scores": scores,
                                   "speedup_mm_s2": speedup, "slowdown_mm_s2": slowdown})
    flow["usable_corners"] = corner_records
    if len(edges) < 2:
        return None, flow, "insufficient_usable_corners"
    return [statistics.median(edge) for edge in zip(*edges)], flow, None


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


class LoopSearch:
    """The PA search for one tower loop, in ten-thousandths of a second.

    It asks for the seed and ±0.005/±0.010 first, widens outward in EXTEND_STEP while its best PA sits
    at the edge, then refines at ±0.0025 and ±0.0005. It is done when refined or pinned at a limit;
    a finished loop is no longer printed.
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


def loop_seconds(span, loop, diameter, ratio):
    _, moves = wall_ring(span, loop["inset"], loop["flow"] * ratio, loop["speed"], diameter)
    points = [move[:2] for move in moves]
    return sum(math.dist(a, b) for a, b in zip(points, points[1:] + points[:1])) / loop["speed"]


def measure(sweep, loops, stamp, report, request, update):
    diameter = request["filament_diameter_mm"]
    seed = request["pa_seed"]
    settings = print_settings(request)
    ratio = settings["flow_ratio"]
    lower = round(MIN_SEARCH_PA * 10000)
    upper = round(MAX_SEARCH_PA * 10000)
    start = max(lower, min(upper, round(seed * 10000)))
    span = coupon_span(loops)
    bed, bed_other = request["bed_temperature_c"], settings["bed_temperature_other_c"]
    chamber = request.get("chamber_temperature_c", 0)
    chamber_min = request.get("chamber_minimum_c", 0)
    layer, first = request["layer_height_mm"], request["first_layer_height_mm"]
    loops = layout([dict(loop) for loop in loops], layer, settings["outer_wall_first"])
    outer = next(loop for loop in loops if loop["feature"] == "outer_wall")
    width = outer["flow"] / (outer["speed"] * layer) + layer * (1 - math.pi / 4)
    first_flow, skirt, borders = first_layer_paths(width, first, [loop["inset"] for loop in loops])
    _, skirt_moves = wall_ring(span, skirt, first_flow, FIRST_LAYER_SPEED, diameter)
    retract = retraction(request)
    unretract = (retract[0] + settings["restart_extra_mm"], settings["deretraction_speed_mm_s"])
    report.update(span_mm=span, bed_temperature_c=bed, bed_temperature_other_c=bed_other,
                  chamber_temperature_c=chamber, chamber_minimum_c=chamber_min, layer_height_mm=layer,
                  first_layer_height_mm=first, print_settings=settings,
                  first_layer={"skirt_loops": 1, "skirt_gap_mm": SKIRT_GAP,
                               "brim_loops": len(borders) - len(loops), "brim_width_mm": -borders[0],
                               "speed_mm_s": FIRST_LAYER_SPEED, "acceleration_mm_s2": FIRST_LAYER_LIMITS[0],
                               "pressure_advance": 0},
                  foundation_layers=[{"speed_mm_s": s, "acceleration_mm_s2": a} for s, a in FOUNDATION_RAMP],
                  prime_tower={"shape": "U joined to the innermost loop", "width_mm": PRIME_WIDTH,
                               "depth_mm": PRIME_DEPTH, "offset_from_seam_mm": PRIME_OFFSET, "lines": 2},
                  retraction={"length_mm": retract[0], "speed_mm_s": retract[1],
                              "deretraction_speed_mm_s": unretract[1], "restart_extra_mm": settings["restart_extra_mm"]})
    sweep.check_cancel()
    line = start_print_line(sweep.temperature, sweep.material, bed, chamber, chamber_min)
    report["adaptive_mesh"] = prepare_bed(sweep, skirt_moves, line, report, update)
    update(f"Printing the priming skirt, brim and first layer at {FIRST_LAYER_SPEED} mm/s.")
    report["coupon_started"] = True
    print_first_layer(sweep, span, (skirt, *borders), first_flow, diameter, first)
    if bed_other != bed:
        sweep.send(f"M140 S{bed_other}")
    update(f"Printing {len(FOUNDATION_RAMP)} slow base layers before the measured loops.")
    report["retracted"] = False  # True while the filament sits retracted over the prime tower.
    outer_area = outer["flow"] / outer["speed"]
    prime_seconds = PRIME_LENGTH / PRIME_SPEED
    park = prime_start(span)
    layer_number = print_foundation(sweep, span, loops, diameter, first, layer, seed, ratio,
                                    lambda number, seconds: fan_commands(settings, number + 1, seconds))
    if bed_other != bed:
        update(f"Waiting for the bed to reach its {bed_other} °C printing temperature.")
        sweep.send(f"M190 S{bed_other}", timeout=900)
    corner_default = sweep.read("/printer/objects/query?toolhead=square_corner_velocity")[
        "result"]["status"]["toolhead"]["square_corner_velocity"]
    searches = [LoopSearch(loop, start, lower, upper) for loop in loops]
    report["loops"] = [{key: loop[key] for key in ("feature", "flow", "speed", "acceleration", "corner_velocity",
                                                   "inset")} for loop in loops]
    order = {loop["feature"]: index for index, loop in enumerate(loops)}
    position = {loop["feature"]: loop["inset"] for loop in loops}
    stopped = None

    def print_layer(k, repeat, measured):
        """One scored layer: measured loops plus support loops so at least two are printed.

        A finished loop frees its place: the measured loops move out to the outermost free places in
        tower order, and the support loops sit inside them.
        """
        nonlocal layer_number
        printed = list(measured)
        for feature in ("outer_wall", "inner_wall", *FEATURES):
            if len(printed) >= 2:
                break
            support = next((s for s in searches if s.loop["feature"] == feature), None)
            if support and support not in printed:
                printed.append(support)
        outward = sorted(measured, key=lambda s: position[s.loop["feature"]]) + sorted(
            (s for s in printed if s not in measured), key=lambda s: position[s.loop["feature"]])
        placed = {s: dict(s.loop, inset=inset) for s, inset in zip(outward, pack([s.loop for s in outward], layer))}
        printed.sort(key=lambda search: order[search.loop["feature"]])
        pa = k / 10000
        layer_number += 1
        z = first + layer_number * layer
        if z > MAX_LAYER_Z:
            raise TowerFull
        if not sweep.idle(sweep.status()):
            raise RuntimeError("The printer is no longer ready for the next coupon layer.")
        name = f"{sweep.slot.lower()}_apa_{stamp}_{layer_number}_{k}_{repeat}"
        update(f"Auto Adaptive PA · layer {layer_number} · PA {pa:.4f} · repeat {repeat}\n"
               + "\n".join(search.status() + ("  ← printing" if search in measured else "") for search in searches))
        seconds = prime_seconds + sum(loop_seconds(span, placed[s], diameter, ratio) for s in printed)
        sweep.send(*fan_commands(settings, layer_number + 1, seconds),
                   f"SET_PRESSURE_ADVANCE ADVANCE={pa:.4f} SMOOTH_TIME={CALIBRATION_SMOOTH}")
        print_prime_tower(sweep, span, innermost(list(placed.values()), layer), outer_area, PRIME_SPEED,
                          diameter, z, layer,
                          unretract=unretract if report["retracted"] else None)
        report["retracted"] = False
        # Loops are separated by "/": Klipper reads ";" as the start of a comment.
        rows = "/".join(f"{placed[s]['inset']:.5f},{s.loop['flow'] * ratio:.6f},{s.loop['speed']:.5f},"
                        f"{s.loop['acceleration']:g},{s.loop['corner_velocity'] or corner_default:.4f},"
                        f"{int(s in measured)}" for s in printed)
        started = time.monotonic()
        # One capture prints every loop of the layer back to back, then retracts and parks on the prime tower;
        # the next candidate is scored while the nozzle waits there.
        sweep.send(f"{PRINT_COMMAND} NAME={name} LOOPS={rows} SPAN={span:.5f} Z={z:.5f} BED={bed_other} "
                   f"SLOT={sweep.slot} MATERIAL={sweep.material} TEMPERATURE={sweep.temperature} "
                   f"DIAMETER={diameter:.8f} PARK_X={park[0]:.5f} PARK_Y={park[1]:.5f} "
                   f"RETRACT={retract[0]:.4f} RETRACT_SPEED={retract[1]:.4f} "
                   f"DERETRACT_SPEED={unretract[1]:.4f} RESTART_EXTRA={settings['restart_extra_mm']:.4f} "
                   f"ZHOP={settings['z_hop_mm']:.4f} WIPE={settings['wipe_mm']:.4f} "
                   f"WIPE_RETRACT={settings['wipe_retract_fraction']:.4f} "
                   f"TRAVEL_SPEED={settings['travel_speed_mm_s']:.4f} "
                   f"TRAVEL_ACCEL={settings['travel_acceleration']:.4f} DECEL_FACTOR={settings['decel_factor']:.4f}",
                   timeout=120)
        layer_seconds = round(time.monotonic() - started, 2)
        report["retracted"] = True
        filename = f"stock_pa_direct_{name}.json"
        data = sweep.read(f"/server/files/config/{filename}")
        (sweep.folder / filename).write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        planned = data["planned_segments"]["loops"]
        for search, plan in zip(printed, planned, strict=True):
            if search in measured:
                scores, measured_flow, reason = score_printed_wall(data, plan)
                search.captures.append({"pa": pa, "repeat": repeat, "z_mm": z, "inset_mm": placed[search]["inset"],
                                        "scores": scores,
                                        "flow": measured_flow, "reason": reason, "file": filename,
                                        "layer_seconds": layer_seconds})

    try:
        while True:
            for search in searches:
                search.advance()
            active = [search for search in searches if not search.done]
            if not active:
                break
            wanted = {search: search.pending() for search in active}
            candidates = set().union(*wanted.values())
            for repeat in (1, 2):
                for k in sorted(candidates, reverse=(repeat == 2)):
                    sweep.check_cancel()
                    print_layer(k, repeat, [search for search in active if k in wanted[search]])
    except TowerFull:
        stopped = "The tower reached its height limit before every loop finished."
        update(stopped)
    points = []
    for search in searches:
        entry = search.result()
        if stopped and entry["pa"] is None:
            entry["reason"] = stopped
        if entry.get("capped"):
            update(f"PA limit reached: {LABELS[entry['feature']].lower()} uses the {entry['pa']:.4f} limit.")
        points.append(entry)
    report["conditions"] = points
    return [{key: entry[key] for key in ("feature", "flow", "speed", "acceleration", "pa", "selected_scores",
                                         "measured_flow", "observed_flow", "capped", "reason") if key in entry}
            for entry in points]


class TowerFull(Exception):
    pass
