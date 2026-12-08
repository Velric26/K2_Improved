"""The calibrations Orca can start: request checks, then each measurement inside one ChuteSession.

- Auto Max Flow probes the extruder's servo current (run_max_flow.py).
- Auto PA searches one PA at the outer wall's flow in the purge chute (chute_pa.py).
- Auto Adaptive PA searches one PA per distinct feature-loop flow, the same way.
- Max Flow then Adaptive PA runs both, with the loop flows capped at the measured Max Flow.

The flows come from the raw process settings Orca sends (features.py). plan() is what Orca shows
before a run, and the run measures exactly that plan.
"""

import math
from urllib.parse import urlsplit

from chute_pa import MAX_K, check_stroke, flow_groups, measure as measure_chute
from features import FEATURES, LABELS, PROCESS_KEYS, feature_loops, outer_wall_flow
from materials import MATERIAL_TYPES
from printer import SLOTS, Moonraker, Printer, slot_address, slot_name
from run_max_flow import MaxFlowRun, probe_ceiling
from session import Cancelled, ChuteSession

KINDS = ("max_flow", "pressure_advance", "adaptive_pa", "flow_then_pa")
NOZZLE_RANGE_C = (150, 300)  # Hardware sanity bounds. Orca enforces the filament preset range.
SUPPORTED_NOZZLES_MM = (0.4, 0.6)
DEFAULT_RETRACTION = (1., 30.)  # mm, mm/s


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def retraction(request):
    """(length mm, speed mm/s) from the filament preset's override, else the defaults."""
    return (request.get("retraction_mm", DEFAULT_RETRACTION[0]),
            request.get("retraction_speed_mm_s", DEFAULT_RETRACTION[1]))


def grid(loops, ceiling=None):
    """The feature loops as rows, checked: both walls, positive values, two flows per acceleration."""
    if (not isinstance(loops, dict) or not {"outer_wall", "inner_wall"} <= loops.keys()
            or not loops.keys() <= set(FEATURES)):
        raise ValueError("Supply the outer and inner wall, and optional infill and slowed wall loops, from Orca.")
    rows = []
    for feature in FEATURES:
        if feature not in loops:
            continue
        settings = loops[feature]
        if not isinstance(settings, dict):
            raise ValueError(f"Invalid {LABELS[feature].lower()} settings.")
        flow, speed, accel = (settings.get(key) for key in ("flow", "speed", "acceleration"))
        if not all(positive(value) for value in (flow, speed, accel)):
            raise ValueError(f"Set a positive {LABELS[feature].lower()} flow, speed and acceleration.")
        if positive(ceiling) and flow > ceiling * 1.0001:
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


def plan(request):
    """What a checked request measures, from Orca's raw process settings.

    Auto PA: the outer wall flow, capped by the filament's max volumetric speed, which also stands in
    when Orca sets the outer wall speed automatically. Adaptive PA: the feature loops, capped at the
    filament's max flow, or at the slot's probe ceiling when Max Flow measures the real cap first.
    """
    kind, process, nozzle = request["kind"], request["process"], request["nozzle_mm"]
    preset_flow = request["max_flow_mm3_s"]
    slot = SLOTS[request["slot"]]
    ceiling = probe_ceiling(slot, request["material"], nozzle)
    if kind == "pressure_advance":
        flow = min(outer_wall_flow(process, nozzle) or preset_flow, preset_flow)
        if flow > ceiling:
            raise ValueError(f"The outer wall requests {flow:.4g} mm³/s. Auto PA supports up to {ceiling:g} mm³/s "
                             f"for {request['material']} from {slot_name(slot)}.")
        return {"outer_wall_flow_mm3_s": flow}
    if kind in ("adaptive_pa", "flow_then_pa"):
        cap = preset_flow if kind == "adaptive_pa" else ceiling
        loops, notes = feature_loops(process, nozzle, cap)
        grid(loops, cap)
        return {"loops": loops, "notes": notes}
    return {}


def check_request(payload, printer_host):
    """Validate an Orca request before anything reaches the printer. Returns (slot, material)."""
    if not isinstance(payload, dict) or payload.get("printer") != printer_host:
        raise ValueError("The calibration helper is configured for a different K2.")
    slot, material = payload.get("slot"), payload.get("material")
    if slot not in SLOTS or material not in MATERIAL_TYPES:
        raise ValueError("Select a spool in CFS unit 1, or the external spool, whose CFS material matches the "
                         "filament preset type.")
    kind = payload.get("kind")
    if kind not in KINDS:
        raise ValueError("Unknown K2 calibration type.")
    if payload.get("nozzle_mm") not in SUPPORTED_NOZZLES_MM:
        sizes = " or ".join(f"{size:g}" for size in SUPPORTED_NOZZLES_MM)
        raise ValueError(f"Select a supported nozzle diameter in Orca ({sizes} mm).")
    temperature = payload.get("temperature_c")
    if type(temperature) is not int or not NOZZLE_RANGE_C[0] <= temperature <= NOZZLE_RANGE_C[1]:
        raise ValueError("Use a nozzle temperature from %d to %d °C." % NOZZLE_RANGE_C)
    if not (positive(payload.get("max_flow_mm3_s")) and positive(payload.get("filament_diameter_mm"))):
        raise ValueError("Set positive max volumetric speed and filament diameter values in Orca.")
    for key, low, high in (("retraction_mm", 0, 5), ("retraction_speed_mm_s", 5, 100)):
        if key in payload and (type(payload[key]) not in (int, float) or not low <= payload[key] <= high):
            raise ValueError(f"Set the filament retraction between {low:g} and {high:g} ({key}).")
    probe_ceiling(SLOTS[slot], material, payload["nozzle_mm"])
    if kind != "max_flow":
        seed = payload.get("pa_seed")
        if type(seed) not in (int, float) or not 0 <= seed <= MAX_K / 10000:
            raise ValueError(f"Set a fixed starting PA between 0 and {MAX_K / 10000:.3f} in the filament preset.")
        process = payload.get("process")
        if (not isinstance(process, dict) or not set(PROCESS_KEYS) <= process.keys()
                or not all(value is None or type(value) in (str, int, float, bool, dict, list)
                           for value in process.values())):
            raise ValueError("Send the process settings from the active Orca process preset.")
        try:
            plan(payload)
        except (TypeError, KeyError) as error:
            raise ValueError(f"Check the process preset ({error}).") from error
    return SLOTS[slot], material


def adaptive_points(conditions, group, flows, results):
    """One point per feature loop: the PA of its flow's search."""
    points = []
    for condition, g in zip(conditions, group):
        entry = results[g]
        point = {key: condition[key] for key in ("feature", "flow", "speed", "acceleration")}
        point.update(pa=entry["pa"], chute_flow=flows[g])
        for key in ("selected_scores", "capped", "reason"):
            if key in entry:
                point[key] = entry[key]
        points.append(point)
    return points


def run_calibration(host, output, request, cancel, update):
    """Run one Max Flow, Auto PA or Adaptive PA calibration and return its result."""
    slot, material = check_request(request, urlsplit(host).hostname)
    kind = request["kind"]

    def check_cancel():
        if cancel.is_set():
            raise Cancelled("Calibration canceled.")

    nozzle_mm = request["nozzle_mm"]
    diameter = request["filament_diameter_mm"]
    printer = Printer(Moonraker(host), slot, material, request["temperature_c"], output, check_cancel)
    session = ChuteSession(printer, kind, update, nozzle_mm, retraction(request))
    extruder = session.open()
    report = session.report

    if kind == "max_flow":
        flow_run = MaxFlowRun(printer, diameter, update, extruder, nozzle_mm=nozzle_mm)

        def measure(_session):
            return flow_run.run(request["max_flow_mm3_s"], report, session.stamp)
    else:
        planned = plan(request)
        if kind == "pressure_advance":
            conditions = [{"feature": "outer_wall", "flow": planned["outer_wall_flow_mm3_s"]}]
        else:
            conditions = grid(planned["loops"])
            report["notes"] = planned["notes"]
        flows, group = flow_groups([c["flow"] for c in conditions],
                                   probe_ceiling(slot, material, nozzle_mm))
        for flow in flows:
            check_stroke(extruder, diameter, flow)
        seed = round(request["pa_seed"] * 10000)
        report.update(flows=flows, groups=[{"feature": c["feature"], "flow": c["flow"], "chute_flow": flows[g]}
                                           for c, g in zip(conditions, group)])

        def measure(_session):
            title = "Auto PA" if kind == "pressure_advance" else "Adaptive PA"
            results = measure_chute(printer, flows, seed, diameter, session.stamp, report, update, title)
            if kind == "pressure_advance":
                entry = results[0]
                outcome = {"candidate": entry["pa"], "outer_wall_flow_mm3_s": conditions[0]["flow"],
                           "chute_flow_mm3_s": flows[0]}
                outcome.update({key: entry[key] for key in ("selected_scores", "capped", "reason") if key in entry})
            else:
                points = adaptive_points(conditions, group, flows, results)
                report["conditions"] = points
                outcome = {"points": points, "complete_grid": all(p["pa"] is not None for p in points)}
            report.update(outcome)
            return dict(outcome)

    result = session.run(measure)
    result.update(slot=slot_address(slot), material=material, nozzle_mm=nozzle_mm, temperature_c=printer.temperature)
    return result


def run_job(host, output, request, cancel, update):
    """One request from Orca; Max Flow then Adaptive PA runs as two calibrations."""
    if request.get("kind") != "flow_then_pa":
        return run_calibration(host, output, request, cancel, update)

    update("Step 1 of 2. Measuring max flow.")
    flow_request = {**request, "kind": "max_flow"}
    flow = run_calibration(host, output, flow_request, cancel, lambda text: update("Max Flow · " + text))
    result = {"max_flow": flow, "adaptive_pa": None, "pa_state": "skipped",
              "pa_message": "Adaptive PA was skipped because Max Flow found no verified cutoff."}
    measured = flow.get("recommended_mm3_s")
    if measured is None:
        return result

    # Planned again at the measured Max Flow: faster loops slow down to it.
    adaptive_request = {**request, "kind": "adaptive_pa", "max_flow_mm3_s": measured}
    try:
        result["loops"] = plan(adaptive_request)["loops"]
    except ValueError as error:
        result["pa_message"] = f"Adaptive PA was skipped: capped at {measured:g} mm³/s, {error}"
        return result
    if cancel.is_set():
        result.update(pa_state="canceled", pa_message="Adaptive PA was canceled before starting.")
        return result

    update(f"Step 2 of 2. Measuring Adaptive PA with wall flow capped at {measured:.4g} mm³/s.")
    try:
        adaptive = run_calibration(host, output, adaptive_request, cancel, lambda text: update("Adaptive PA · " + text))
    except Cancelled as error:
        result.update(pa_state="canceled", pa_message=str(error))
    except Exception as error:
        result.update(pa_state="failed", pa_message=str(error))
    else:
        result.update(adaptive_pa=adaptive, pa_state="complete", pa_message="")
    return result
