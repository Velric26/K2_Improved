"""Feature flows from the raw process settings Orca sends: what Auto PA and Adaptive PA measure.

The Orca plugin only reads PROCESS_KEYS from the active process and printer presets and sends them as
Orca stores them ("0.42", "105%", "50%", "20000,20000"). Every flow, cap and model rule is worked out here.
"""

import math

# Process and printer settings the plugin sends.
PROCESS_KEYS = ("layer_height", "line_width", "outer_wall_line_width", "inner_wall_line_width",
                "sparse_infill_line_width", "internal_solid_infill_line_width",
                "outer_wall_speed", "inner_wall_speed", "small_perimeter_speed", "sparse_infill_speed",
                "internal_solid_infill_speed", "gap_infill_speed", "default_acceleration",
                "outer_wall_acceleration", "inner_wall_acceleration", "sparse_infill_acceleration",
                "internal_solid_infill_acceleration", "machine_max_acceleration_extruding")
# Orca features whose real flow and acceleration the adaptive model covers.
FEATURES = ("outer_wall", "inner_wall", "solid_infill", "sparse_infill", "gap_fill", "slowed_outer_wall")
LABELS = {"outer_wall": "Outer wall", "inner_wall": "Inner wall", "solid_infill": "Internal solid infill",
          "sparse_infill": "Sparse infill", "gap_fill": "Gap fill", "slowed_outer_wall": "Slowed outer wall"}


def scalar(value):
    return value[0] if isinstance(value, (list, tuple)) else value


def setting(value, base=None):
    """An Orca number, a percentage of base, or None when unset or "nil"."""
    value = scalar(value)
    if isinstance(value, str):
        value = value.split(",", 1)[0].strip()
        if value in ("", "nil"):
            return None
        if value.endswith("%"):
            return None if base is None else base * float(value[:-1]) / 100
    return None if value is None else float(value)


def width_value(nozzle, value):
    """A line width in mm: Orca stores it in mm or as a percentage of the nozzle."""
    value = scalar(value)
    if isinstance(value, str) and value.endswith("%"):
        return nozzle * float(value[:-1]) / 100
    if isinstance(value, dict):
        return float(value["value"]) * (nozzle / 100 if value["percent"] else 1)
    return float(value) if value not in (None, "") else 0.


def line_area(process, nozzle, width_key):
    """Cross-section of one extruded line: a rectangle with rounded sides, as Orca models it."""
    width = (width_value(nozzle, process.get(width_key)) or width_value(nozzle, process.get("line_width"))
             or 1.125 * nozzle)
    layer = float(scalar(process.get("layer_height")))
    area = layer * (width - layer * (1 - math.pi / 4))
    if not all(math.isfinite(v) for v in (width, layer, area)) or area <= 0 or layer <= 0:
        raise ValueError(f"Check the {width_key.replace('_', ' ')} and layer height in the process preset.")
    return area


def wall_geometry(process, nozzle, wall):
    speed = float(scalar(process.get(f"{wall}_wall_speed")))
    if not math.isfinite(speed) or speed < 0:
        raise ValueError(f"Check {wall} wall width, speed and layer height in the process preset.")
    return line_area(process, nozzle, f"{wall}_wall_line_width"), speed


def outer_wall_flow(process, nozzle):
    """The outer wall's flow at a 1.00 flow ratio; 0 when Orca sets its speed automatically."""
    area, speed = wall_geometry(process, nozzle, "outer")
    return area * speed


def feature_loops(process, nozzle, ceiling):
    """The real flow, speed and acceleration of each feature the Adaptive PA model covers.

    Returns the loops and notes about features left out. Speeds above the ceiling flow slow down to it.
    Orca ignores an acceleration with a single flow, so a feature that would leave its acceleration
    with one flow is dropped; the outer and inner walls are always kept.
    """
    def config(key, base=None):
        return setting(process.get(key), base)

    default = config("default_acceleration") or 0.
    if not math.isfinite(default) or default <= 0:
        raise ValueError("Set a positive normal printing acceleration in the active process preset.")
    cap = config("machine_max_acceleration_extruding") or float("inf")

    def loop(area, speed, accel):
        speed = min(speed or ceiling / area, ceiling / area)
        return {"flow": min(speed * area, ceiling), "speed": speed, "acceleration": min(accel or default, cap)}

    loops, notes = {}, []
    for wall in ("outer", "inner"):
        area, speed = wall_geometry(process, nozzle, wall)
        loops[f"{wall}_wall"] = loop(area, speed, config(f"{wall}_wall_acceleration"))
    outer_area, outer_speed = wall_geometry(process, nozzle, "outer")
    slowed = config("small_perimeter_speed", outer_speed)
    if slowed and slowed < loops["outer_wall"]["speed"]:
        loops["slowed_outer_wall"] = loop(outer_area, slowed, loops["outer_wall"]["acceleration"])
    else:
        notes.append("Slowed outer wall left out: no small-perimeter speed below the outer-wall speed.")
    for feature, prefix in (("sparse_infill", "sparse_infill"), ("solid_infill", "internal_solid_infill")):
        speed = config(f"{prefix}_speed")
        if speed:
            loops[feature] = loop(line_area(process, nozzle, f"{prefix}_line_width"), speed,
                                  config(f"{prefix}_acceleration", default))
    if ("solid_infill" in loops and "sparse_infill" in loops and loops["solid_infill"]["acceleration"]
            == loops["sparse_infill"]["acceleration"]
            and round(loops["solid_infill"]["flow"], 2) == round(loops["sparse_infill"]["flow"], 2)):
        del loops["solid_infill"]
        notes.append("Internal solid infill left out: it prints at the same flow and acceleration as sparse infill.")
    # Gap fill prints at the default acceleration with the normal line width. It is only added when its
    # acceleration has a single flow, so it gives that acceleration the second flow Orca needs.
    gap = config("gap_infill_speed")
    if gap:
        gap_loop = loop(line_area(process, nozzle, "line_width"), gap, default)
        flows = {round(v["flow"], 2) for v in loops.values() if v["acceleration"] == gap_loop["acceleration"]}
        if len(flows) == 1 and round(gap_loop["flow"], 2) not in flows:
            loops["gap_fill"] = gap_loop
    groups = {}
    for feature, values in loops.items():
        groups.setdefault(values["acceleration"], {})[feature] = round(values["flow"], 2)
    for accel, flows in groups.items():
        if len(set(flows.values())) < 2:
            dropped = [feature for feature in flows if feature not in ("outer_wall", "inner_wall")]
            for feature in dropped:
                del loops[feature]
            if dropped:
                notes.append(f"{', '.join(LABELS[f] for f in dropped)} left out: Orca ignores an acceleration "
                             f"({accel:g} mm/s²) with a single flow.")
    return loops, notes
