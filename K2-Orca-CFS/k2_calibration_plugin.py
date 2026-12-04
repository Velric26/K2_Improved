# /// script
# requires-python = ">=3.12"
# dependencies = []
# [tool.orcaslicer.plugin]
# name = "K2 Calibration"
# description = "Run Auto Max Flow, Auto PA, Auto Adaptive PA, or Max Flow then Auto Adaptive PA on the Creality K2."
# version = "2.0.0"
# ///

import http.client
import json
import math
import re
import threading
import time
from urllib.parse import urlsplit

import orca


COMPANION_PORT = 8766
# The companion API this plugin speaks (API_VERSION in orca_auto_pa.py).
REQUIRES_API = 2
MODES = {"max_flow": "Auto Max Flow", "pressure_advance": "Auto PA",
         "flow_then_pa": "Max Flow then Auto Adaptive PA", "adaptive_pa": "Auto Adaptive PA"}


PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { padding: 24px; margin: 0; }
  main { max-width: 680px; margin: 0 auto; }
  h1 { font-size: 24px; margin: 0 0 6px; }
  h2 { font-size: 17px; margin: 20px 0 10px; }
  p { line-height: 1.5; }
  #printer { margin: 0 0 18px; }
  .fields { display: grid; gap: 12px; grid-template-columns: 2fr 1fr; }
  label { display: grid; gap: 5px; min-width: 0; }
  select { width: 100%; }
  .picker { position: relative; display: block; }
  .picker select.colored { padding-left: 30px; }
  .swatch { position: absolute; left: 9px; top: 50%; width: 14px; height: 14px; margin-top: -7px;
            border-radius: 3px; box-shadow: 0 0 0 1px rgba(128, 128, 128, .7); pointer-events: none; }
  /* Chromium 135+ (Orca's WebView2) lets the open list show each entry's colour square too. */
  .option-swatch { display: none; }
  @supports (appearance: base-select) {
    .picker select, .picker select::picker(select) { appearance: base-select; }
    .picker select { padding: 5px 8px; border: 1px solid rgba(128, 128, 128, .6); border-radius: 4px;
                     background: Field; color: FieldText; font: inherit; }
    .picker select.colored { padding-left: 30px; }
    .picker select::picker(select) { margin-top: 2px; padding: 3px 0; border: 1px solid rgba(128, 128, 128, .6);
                                     border-radius: 4px; background: Canvas; color: CanvasText; }
    .picker option { display: flex; align-items: center; gap: 8px; padding: 4px 9px; }
    .picker option::checkmark { display: none; }
    .picker option:checked { font-weight: 600; }
    .picker option:not(:disabled):hover, .picker option:not(:disabled):focus-visible {
      background: Highlight; color: HighlightText; }
    .picker option:disabled { opacity: .45; }
    .option-swatch { display: inline-block; flex: none; width: 13px; height: 13px; border-radius: 3px;
                     box-shadow: 0 0 0 1px rgba(128, 128, 128, .7); }
    .option-swatch.none { visibility: hidden; }
  }
  h2.group { font-size: 13px; font-weight: 600; margin: 18px 0 8px; opacity: .75; }
  .actions { display: grid; gap: 8px; grid-template-columns: repeat(3, minmax(0, 1fr)); align-items: stretch; }
  .actions button { padding: 8px 10px; line-height: 1.35; text-align: center; }
  .actions button small { display: block; font-size: 12px; opacity: .8; }
  .actions button.wide { grid-column: 1 / -1; }
  .tools { display: flex; gap: 8px; flex-wrap: wrap; margin: 18px 0 14px; }
  .tools button { padding: 7px 12px; }
  #status { min-height: 1.5em; white-space: pre-line; }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; line-height: 1.5; }
  @media (max-width: 460px) { .fields, .actions { grid-template-columns: 1fr; } }
</style>
<main>
  <h1>Auto Calibrations</h1>
  <p id="printer">Connecting to the K2 companion…</p>
  <div class="fields">
    <label>Orca filament preset<span class="picker"><span class="swatch" id="preset-color" hidden></span><select id="preset" aria-describedby="preset-note"></select></span></label>
    <label>CFS slot<span class="picker"><span class="swatch" id="slot-color" hidden></span><select id="slot"></select></span></label>
  </div>
  <p id="preset-note" hidden></p>
  <h2 class="group">Calibrate</h2>
  <div class="actions">
    <button type="button" id="flow">Auto Max Flow<small>Purge chute</small></button>
    <button type="button" id="pa">Auto PA<small>Purge chute</small></button>
    <button type="button" id="adaptive">Auto Adaptive PA<small>Purge chute</small></button>
    <button type="button" id="both" class="wide">Max Flow, then Auto Adaptive PA<small>Measures Max Flow, then Adaptive PA with flows capped at it, all in the purge chute</small></button>
  </div>
  <div class="tools">
    <button type="button" id="refresh">Refresh presets and slots</button>
    <button type="button" id="cancel" disabled>Cancel</button>
  </div>
  <p id="status" role="status" aria-live="polite"></p>
  <section id="result" hidden>
    <h2>Result</h2>
    <pre id="report"></pre>
    <button type="button" id="apply" hidden>Apply to filament preset</button>
  </section>
</main>
<script>
  const el = id => document.getElementById(id);
  const send = (type, extra={}) => window.orca.postMessage({type, ...extra});
  let state = {profiles: [], slots: [], busy: true};
  const chosenPreset = () => state.profiles.find(p => p.name === el('preset').value);
  const isColor = color => /^#[0-9a-f]{6}$/i.test(color || '');
  function entry(label, value, color) {
    // A dropdown entry with its colour square; engines without customizable selects show the text only.
    const option = new Option(label, value);
    const square = document.createElement('span');
    square.className = 'option-swatch' + (isColor(color) ? '' : ' none');
    if (isColor(color)) square.style.background = color;
    option.prepend(square);
    return option;
  }
  function paint(id, color) {
    // The square in a dropdown shows the colour of the chosen filament preset or CFS spool.
    const valid = isColor(color);
    el(id + '-color').hidden = !valid;
    el(id + '-color').style.background = valid ? color : '';
    el(id).classList.toggle('colored', valid);
  }
  // A slot can be chosen when the CFS can feed it and it holds the preset's filament type.
  const fits = (s, preset) => Boolean(preset && !preset.issue && s.usable && s.material === preset.material);
  function updateSlots(previous) {
    const preset = chosenPreset();
    let note = preset?.issue || '';
    if (preset && !preset.issue && state.printer && !state.slots.some(s => fits(s, preset))) {
      note = 'No CFS slot in unit 1 holds ' + preset.material + '.';
    }
    el('preset-note').textContent = note;
    el('preset-note').hidden = !note;
    el('slot').replaceChildren();
    el('slot').add(entry('Select a CFS slot', '', null));
    // Every slot is listed; those that do not fit are greyed out and cannot be selected.
    for (const s of state.slots) {
      const label = s.slot + ' · ' + (s.material || 'Unknown material') +
                    (s.loaded ? ' · Loaded' : '') + (s.material && !s.usable ? ' · Unavailable' : '');
      const option = entry(label, s.slot, s.color);
      option.disabled = !fits(s, preset);
      el('slot').add(option);
    }
    if (state.slots.some(s => s.slot === previous && fits(s, preset))) el('slot').value = previous;
    updateButtons();
  }
  function updateButtons() {
    const slot = state.slots.find(s => s.slot === el('slot').value);
    const preset = chosenPreset();
    const ready = !state.busy && state.calibration_supported && state.printer && slot && fits(slot, preset);
    paint('preset', preset?.color);
    paint('slot', slot?.color);
    const flow = ready;
    el('flow').disabled = !flow;
    el('pa').disabled = !ready;
    el('adaptive').disabled = !ready;
    el('both').disabled = !flow;
    el('preset').disabled = state.busy || !state.profiles.length;
    el('slot').disabled = state.busy || !preset || Boolean(preset.issue);
    el('refresh').disabled = state.busy;
    el('cancel').disabled = !state.can_cancel;
    el('apply').disabled = state.busy;
  }
  el('preset').onchange = () => updateSlots('');
  el('slot').onchange = updateButtons;
  for (const [id, mode] of Object.entries({flow:'max_flow', pa:'pressure_advance',
                                           adaptive:'adaptive_pa', both:'flow_then_pa'})) {
    el(id).onclick = () => {
      send('start', {mode, preset:el('preset').value, slot:el('slot').value});
    };
  }
  for (const type of ['refresh','cancel','apply']) el(type).onclick = () => send(type);
  window.orca.onMessage(message => {
    const oldPreset = el('preset').value, oldSlot = el('slot').value;
    state = message;
    const printer = state.printer ? 'Creality K2 · ' + state.printer : 'K2 companion unavailable';
    el('printer').textContent = printer + (state.nozzle ? ' · ' + state.nozzle + ' mm nozzle' : '');
    el('preset').replaceChildren();
    for (const p of state.profiles) {
      const temperature = p.temperature ? ' · ' + p.temperature + ' °C' : '';
      el('preset').add(entry(p.name + temperature, p.name, p.color));
    }
    if (state.profiles.some(p => p.name === oldPreset)) el('preset').value = oldPreset;
    else if (state.default_preset) el('preset').value = state.default_preset;
    updateSlots(oldSlot);
    el('status').textContent = state.status || '';
    el('result').hidden = !state.report;
    el('report').textContent = state.report || '';
    el('apply').hidden = !state.can_apply;
    updateButtons();
  });
  updateButtons();
  send('refresh');
</script></html>"""


REQUEST_TIMEOUT_S = 10
# The companion runs the printer job on its own and cleans up when it ends, so a slow or
# missed status poll is not a reason to cancel. Give up only after this long without contact.
LOST_CONTACT_S = 120


def companion(method, endpoint, payload=None, timeout=REQUEST_TIMEOUT_S):
    connection = http.client.HTTPConnection("127.0.0.1", COMPANION_PORT, timeout=timeout)
    body = json.dumps(payload) if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    try:
        connection.request(method, endpoint, body, headers)
        response = connection.getresponse()
        value = json.load(response)
        if not 200 <= response.status < 300:
            raise RuntimeError(value.get("message", f"K2 companion returned HTTP {response.status}."))
        return value
    finally:
        connection.close()


def scalar(value):
    return value[0] if isinstance(value, (list, tuple)) else value


def calibration_profile(preset, edited):
    if not preset.is_compatible:
        raise ValueError("Select a filament preset compatible with the active printer and nozzle.")
    if edited.name == preset.name and edited.is_dirty:
        raise ValueError(f"Save the changes to {preset.name} before calibrating.")

    def value(key):
        return scalar(preset.config_value(key))

    material = value("filament_type")
    temperature = round(float(value("nozzle_temperature")))
    diameter = float(value("filament_diameter"))
    current_flow = float(value("filament_max_volumetric_speed"))
    if not isinstance(material, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,16}", material):
        raise ValueError("Set the filament type in the filament preset.")
    low, high = (value(key) for key in ("nozzle_temperature_range_low", "nozzle_temperature_range_high"))
    if low not in (None, "") and high not in (None, "") and not int(float(low)) <= temperature <= int(float(high)):
        raise ValueError(f"Set the nozzle temperature inside the filament's {int(float(low))}–{int(float(high))} °C range.")
    if not all(math.isfinite(v) and v > 0 for v in (diameter, current_flow)):
        raise ValueError("Set a valid filament diameter and maximum volumetric speed.")
    adaptive = value("adaptive_pressure_advance")
    return {"name": preset.name, "file": preset.file, "material": material,
            "temperature": temperature, "diameter": diameter, "flow": current_flow,
            "pa": value("pressure_advance"), "enabled": value("enable_pressure_advance"),
            "adaptive_model": value("adaptive_pressure_advance_model"),
            "adaptive": adaptive in (True, 1, "1", "true")}


def get_profile(bundle, name):
    preset = bundle.filaments.find_preset(name)
    if preset is None or preset.name != name or not preset.is_user() or not preset.file:
        raise ValueError("Select a saved user filament preset.")
    return calibration_profile(preset, bundle.filaments.edited_preset())


def filament_color(preset):
    """The preset's colour as #rrggbb, or None when it has none.

    A filament preset keeps its colour in default_filament_colour (Orca's "Default color");
    filament_colour is the colour a project assigns, which user presets rarely set.
    """
    for key in ("default_filament_colour", "filament_colour"):
        try:
            value = scalar(preset.config_value(key))
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
            continue
        if isinstance(value, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", value.strip()):
            return value.strip()[:7].lower()
    return None


def list_profiles(bundle):
    collection = bundle.filaments
    edited = collection.edited_preset()
    assigned = [preset.name for preset in bundle.current_filament_presets() if preset is not None]
    profiles = []
    for index in range(collection.size()):
        preset = collection.preset(index)
        if not preset.is_user() or not preset.file or not preset.is_compatible:
            continue
        try:
            profile = calibration_profile(preset, edited)
        except ValueError as error:
            profiles.append({"name": preset.name, "issue": str(error), "color": filament_color(preset)})
        except (TypeError, IndexError, OverflowError):
            profiles.append({"name": preset.name, "issue": "Check the saved temperature, diameter and max flow settings.",
                             "color": filament_color(preset)})
        else:
            profiles.append({**{key: profile[key] for key in ("name", "material", "temperature", "adaptive")},
                             "color": filament_color(preset)})
    profiles.sort(key=lambda p: p["name"].casefold())
    ready = [p["name"] for p in profiles if not p.get("issue")]
    default = next((name for name in assigned if name in ready), ready[0] if ready else None)
    return profiles, default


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
    value = scalar(value)
    if isinstance(value, str) and value.endswith("%"):
        return nozzle * float(value[:-1]) / 100
    if isinstance(value, dict):
        return float(value["value"]) * (nozzle / 100 if value["percent"] else 1)
    return float(value) if value not in (None, "") else 0.


def line_area(bundle, nozzle, width_key):
    def config(key):
        return scalar(bundle.full_config_value(key))

    width = width_value(nozzle, config(width_key)) or width_value(nozzle, config("line_width")) or 1.125 * nozzle
    layer = float(config("layer_height"))
    area = layer * (width - layer * (1 - math.pi / 4))
    if not all(math.isfinite(v) for v in (width, layer, area)) or area <= 0 or layer <= 0:
        raise ValueError(f"Check the {width_key.replace('_', ' ')} and layer height in the process preset.")
    return area


def wall_geometry(bundle, nozzle, wall):
    speed = float(scalar(bundle.full_config_value(f"{wall}_wall_speed")))
    if not math.isfinite(speed) or speed < 0:
        raise ValueError(f"Check {wall} wall width, speed and layer height in the process preset.")
    return line_area(bundle, nozzle, f"{wall}_wall_line_width"), speed


def wall_flow(bundle, nozzle, wall):
    area, speed = wall_geometry(bundle, nozzle, wall)
    return area * speed


LOOP_LABELS = {"outer_wall": "Outer wall", "inner_wall": "Inner wall", "solid_infill": "Internal solid infill",
               "sparse_infill": "Sparse infill", "gap_fill": "Gap fill", "slowed_outer_wall": "Slowed outer wall"}


def feature_loops(bundle, nozzle, ceiling):
    """The real flow, speed and acceleration of each feature the Adaptive PA model covers.

    Returns the loops and notes about features left out. Orca ignores an acceleration with a single
    flow, so the infill pair is dropped when its two flows match.
    """
    def config(key, base=None):
        return setting(bundle.full_config_value(key), base)

    default = config("default_acceleration") or 0.
    if not math.isfinite(default) or default <= 0:
        raise ValueError("Set a positive normal printing acceleration in the active process preset.")
    cap = config("machine_max_acceleration_extruding") or float("inf")

    def loop(area, speed, accel):
        speed = min(speed or ceiling / area, ceiling / area)
        return {"flow": min(speed * area, ceiling), "speed": speed, "acceleration": min(accel or default, cap)}

    loops, notes = {}, []
    for wall in ("outer", "inner"):
        area, speed = wall_geometry(bundle, nozzle, wall)
        loops[f"{wall}_wall"] = loop(area, speed, config(f"{wall}_wall_acceleration"))
    outer_area, outer_speed = wall_geometry(bundle, nozzle, "outer")
    slowed = config("small_perimeter_speed", outer_speed)
    if slowed and slowed < loops["outer_wall"]["speed"]:
        loops["slowed_outer_wall"] = loop(outer_area, slowed, loops["outer_wall"]["acceleration"])
    else:
        notes.append("Slowed outer wall left out: no small-perimeter speed below the outer-wall speed.")
    for feature, prefix in (("sparse_infill", "sparse_infill"), ("solid_infill", "internal_solid_infill")):
        speed = config(f"{prefix}_speed")
        if speed:
            loops[feature] = loop(line_area(bundle, nozzle, f"{prefix}_line_width"), speed,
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
        gap_loop = loop(line_area(bundle, nozzle, "line_width"), gap, default)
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
                notes.append(f"{', '.join(LOOP_LABELS[f] for f in dropped)} left out: Orca ignores an acceleration "
                             f"({accel:g} mm/s²) with a single flow.")
    return loops, notes


def filament_retraction(bundle, preset):
    """Retraction length and speed: the printer's, overridden by the filament where it does."""
    def either(key):
        value = setting(preset.config_value(f"filament_{key}"))
        return setting(bundle.full_config_value(key)) if value is None else value

    return {"retraction_mm": either("retraction_length") or 0.,
            "retraction_speed_mm_s": either("retraction_speed") or 30.}


def selected_nozzle(bundle, printer=None):
    preset = bundle.current_printer_preset()
    if printer is not None:
        address = str(preset.config_value("print_host") or "")
        host = urlsplit(address if "://" in address else "//" + address).hostname
        if host != printer:
            raise ValueError(f"Select the Orca printer preset that connects to {printer}.")
    return float(scalar(preset.config_value("nozzle_diameter")))


def request_for(mode, profile, slot, printer, nozzle, outer, inner, *, loops=None):
    if mode not in MODES:
        raise ValueError("Choose a calibration.")
    if not slot.get("usable"):
        raise ValueError("The CFS cannot feed this slot for a calibration. Choose another slot.")
    if slot["material"] != profile["material"]:
        raise ValueError("The CFS material needs to match the filament preset.")
    payload = {"kind": mode, "printer": printer, "slot": slot["slot"], "material": profile["material"],
               "temperature_c": profile["temperature"], "nozzle_mm": nozzle,
               "filament_diameter_mm": profile["diameter"], "max_flow_mm3_s": profile["flow"]}
    if mode == "pressure_advance":
        max_flow = profile["flow"]
        peak = min(outer or max_flow, max_flow)
        limit = slot.get("max_flow_ceiling_mm3_s")
        if limit is None or peak > limit:
            allowed = f"up to {limit:g} mm³/s" if limit is not None else "no flow"
            raise ValueError(f"The outer wall requests {peak:g} mm³/s. Auto PA supports {allowed} "
                             f"at {profile['temperature']} °C for {profile['material']} in CFS {slot['slot']}.")
        payload.update(max_flow_mm3_s=peak, pa_seed=float(profile["pa"]))
    elif mode in ("adaptive_pa", "flow_then_pa"):
        payload.update(loops=loops, pa_seed=float(profile["pa"]))
    return payload


def describe_adaptive(result):
    lines = []
    rows = []
    capped = []
    for point in result["points"]:
        label = (f"{LOOP_LABELS.get(point['feature'], point['feature'])} · {point['acceleration']:g} mm/s² · "
                 f"target {point['flow']:.4g} mm³/s")
        if point.get("chute_flow") is not None:
            label += f" · chute {point['chute_flow']:.4g} mm³/s"
        if point["pa"] is None:
            lines.append(f"{label} · no PA ({point.get('reason', 'no bracketed PA')})")
            continue
        rise, fall = point["selected_scores"]
        lines.append(f"{label} · PA {point['pa']:.4f} · speedup {rise:.4f} · slowdown {fall:.4f}"
                     + (" · PA LIMIT REACHED" if point.get("capped") else ""))
        # Orca looks the model up by the feature's nominal flow, before the flow ratio.
        rows.append(f"{point['pa']:.4f},{point['flow']:.8g},{point['acceleration']:g}")
        if point.get("capped"):
            capped.append(point)
    if capped:
        lines.insert(0, f"NOTICE: the PA search hit its {capped[0]['pa']:.4f} limit (allowed range 0.0100–0.1500) "
                        f"for {len(capped)} of {len(result['points'])} loops. The limit value is used for those. "
                        "Check the filament, nozzle and temperature.")
        lines.insert(1, "")
    changes = {}
    measured = {point["feature"] for point in result["points"] if point["pa"] is not None}
    if {"outer_wall", "inner_wall"} <= measured:
        changes = {"enable_pressure_advance": "1", "adaptive_pressure_advance": "1",
                   "adaptive_pressure_advance_model": json.dumps("\n".join(rows))}
        lines.extend(["", "Orca model rows (PA, flow, acceleration)", *rows])
    else:
        lines.append("The outer and inner wall both need a PA to apply a model.")
    if result.get("report_file"):
        lines.append(f"Adaptive PA report: {result['report_file']}")
    return lines, changes


def describe_result(mode, result, request):
    if mode == "adaptive_pa":
        lines, changes = describe_adaptive(result)
        return "\n".join(lines), changes
    lines, changes = [], {}
    flow = result.get("max_flow") if mode == "flow_then_pa" else result if mode == "max_flow" else None
    pa = result if mode == "pressure_advance" else None
    if flow is not None:
        cutoff = flow.get("recommended_mm3_s")
        if cutoff is None:
            if flow.get("reason") == "current_below_threshold":
                ceiling = flow["tested_through_mm3_s"]
                step = next(row for row in flow["steps"] if row["flow_mm3_s"] == ceiling)
                lines.append(f"Median current stayed below 1.0 through the {ceiling:g} mm³/s test ceiling "
                             f"({step['motor_median_abs_iq']:.3f} at the ceiling).")
            elif flow.get("reason") == "unbracketed_current":
                lines.append(f"Max Flow tested through {flow['tested_through_mm3_s']:g} mm³/s and ran out "
                             "of probes before verifying a pair around the 1.0 current cutoff.")
            else:
                lines.append("Max Flow found no verified pair around the 1.0 current cutoff.")
        else:
            lines.extend([f"Max volumetric speed: {cutoff:g} mm³/s",
                          f"{flow['below_cutoff_mm3_s']:g} mm³/s: median |Iq| {flow['below_cutoff_median_abs_iq']:.5g} (below 1.0)",
                          f"{cutoff:g} mm³/s: median |Iq| {flow['boundary_median_abs_iq']:.5g} (at or above 1.0)"])
            changes["filament_max_volumetric_speed"] = f"{cutoff:g}"
        if flow.get("report_file"):
            lines.append(f"Flow report: {flow['report_file']}")
    if mode == "flow_then_pa":
        adaptive = result.get("adaptive_pa")
        if adaptive is None:
            lines.append(result["pa_message"])
        else:
            adaptive_lines, adaptive_changes = describe_adaptive(adaptive)
            lines.extend(["", "Auto Adaptive PA with flows capped at the measured Max Flow", *adaptive_lines])
            changes.update(adaptive_changes)
    elif pa is not None:
        lines.append(f"Outer-wall PA target: {request['max_flow_mm3_s']:.4g} mm³/s.")
    if pa is not None:
        candidate = pa.get("candidate")
        if candidate is None:
            lines.append("Auto PA found no eligible pressure advance value.")
        else:
            lines.append(f"Pressure advance: {candidate:.4f}")
            changes.update(pressure_advance=f"{candidate:.6g}", enable_pressure_advance="1")
            scores = pa.get("selected_scores")
            if scores:
                lines.append(f"Outer-wall scores: speedup {scores[0]:.4f}, slowdown {scores[1]:.4f}")
            if pa.get("capped"):
                lines.append("PA LIMIT REACHED: the best PA lies at or beyond the 0.1500 search limit.")
        if pa.get("report_file"):
            lines.append(f"PA report: {pa['report_file']}")
    return "\n".join(lines), changes


class AutoCalibrations(orca.script.ScriptPluginCapabilityBase):
    def __init__(self):
        super().__init__()
        self.state = {"profiles": [], "slots": [], "status": "", "busy": False}
        self.health = {}
        self.cancel = threading.Event()
        self.job_path = None
        self.apply_result = None
        self.window = None

    def get_name(self):
        return "Auto Calibrations"

    def execute(self):
        if self.window is None or not self.window.is_open():
            self.window = orca.host.ui.create_window(
                html=PAGE, title=self.get_name(), width=760, height=610,
                on_message=self.on_message, on_close=self.on_window_close,
            )
        return orca.ExecutionResult.success("Auto Calibrations opened.")

    def publish(self, **changes):
        self.state.update(changes)
        window = self.window
        if window is not None:
            window.post(dict(self.state))

    def launch(self, function, *args):
        try:
            threading.Thread(target=function, args=args, daemon=True).start()
        except (RuntimeError, OSError) as error:
            self.publish(busy=False, can_cancel=False, status=str(error))

    def refresh(self):
        bundle = orca.host.preset_bundle()
        nozzle = selected_nozzle(bundle)
        profiles, default = list_profiles(bundle)
        self.publish(busy=True, profiles=profiles, default_preset=default, nozzle=f"{nozzle:g}",
                     calibration_supported=False, status="Reading the K2 nozzle setting and CFS slots…")
        self.launch(self.read_slots, nozzle, bool(profiles))

    def read_slots(self, nozzle, has_profiles):
        try:
            health = companion("GET", "/health")
            api = health.get("api", 0)
            if api < REQUIRES_API:
                raise RuntimeError("The K2 companion is older than this plugin. "
                                   "Run Start-K2-AutoPA-Orca.cmd to restart it, then refresh.")
            if api > REQUIRES_API:
                raise RuntimeError("Orca has an older K2 Calibration plugin than the companion. "
                                   "Run Start-K2-AutoPA-Orca.cmd to update it, then restart Orca.")
            sizes = health["supported_nozzles_mm"]
            setup = companion("GET", "/slots")
            reported = setup["nozzle_mm"]
            matches = math.isclose(nozzle, reported, rel_tol=0, abs_tol=1e-6)
            supported = nozzle in sizes and matches
            if nozzle not in sizes:
                allowed = " or ".join(f"{size:g}" for size in sizes)
                status = f"Auto Calibrations supports {allowed} mm nozzles."
            elif not matches:
                status = (f"Orca selected {nozzle:g} mm, but the K2 reports {reported:g} mm. "
                          "Set the same diameter on the K2 and in Orca, then refresh.")
            elif not has_profiles:
                status = f"No saved filament presets are compatible with the active {nozzle:g} mm printer preset."
            else:
                status = "Select a filament preset and its matching CFS slot."
            self.health = health
            self.publish(busy=False, printer=health["printer"], slots=setup["slots"], status=status,
                         calibration_supported=supported)
        except ConnectionRefusedError:
            self.health = {}
            self.publish(busy=False, printer=None, slots=[], calibration_supported=False,
                         status=("The K2 companion is not running. Start the 'K2 Auto PA Companion' "
                                 "scheduled task (or run Start-K2-AutoPA-Orca.cmd), then refresh."))
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
            self.health = {}
            self.publish(busy=False, printer=None, slots=[], calibration_supported=False,
                         status=f"Could not read the K2. {error}")

    def start(self, mode, name, address):
        if not self.health:
            raise RuntimeError("Connect the K2 companion and refresh the slots.")
        slot = next((s for s in self.state["slots"] if s["slot"] == address), None)
        if slot is None:
            raise ValueError("Select a connected CFS slot.")
        bundle = orca.host.preset_bundle()
        profile = get_profile(bundle, name)
        nozzle = selected_nozzle(bundle, self.health["printer"])
        if (not self.state["calibration_supported"] or f"{nozzle:g}" != self.state["nozzle"]):
            raise ValueError("Refresh the presets and confirm that Orca and the K2 report the same nozzle diameter.")
        preset = bundle.filaments.find_preset(name)
        outer = wall_flow(bundle, nozzle, "outer") if mode == "pressure_advance" else 0.
        inner = 0.
        loops, notes = None, []
        if mode == "adaptive_pa":
            loops, notes = feature_loops(bundle, nozzle, profile["flow"])
        elif mode == "flow_then_pa":
            # The measured Max Flow caps these targets once step 1 finishes.
            loops, notes = feature_loops(bundle, nozzle, slot["max_flow_ceiling_mm3_s"])
        payload = request_for(mode, profile, slot, self.health["printer"], nozzle, outer, inner, loops=loops)
        # Printer retraction, overridden by the filament where it does, for every calibration. It stays out of
        # the profile, which Apply compares against the preset to confirm nothing changed.
        payload.update(filament_retraction(bundle, preset))
        text = (f"{MODES[mode]} · {profile['name']} · CFS {address} · {nozzle:g} mm nozzle\n\n"
                + "Keep the purge chute clear"
                + " and stay by the printer. "
                + f"The nozzle will heat to {profile['temperature']} °C and the toolhead will move.")
        if mode == "pressure_advance":
            text += f"\n\nOuter-wall PA target from the active process preset: {payload['max_flow_mm3_s']:.4g} mm³/s."
        elif mode in ("adaptive_pa", "flow_then_pa"):
            if mode == "flow_then_pa":
                text += ("\n\nStep 1 measures Max Flow. Step 2 then runs Auto Adaptive PA with the loop flow targets "
                         "capped at the measured Max Flow.")
            text += ("\n\nAdaptive PA is measured in the purge chute: one PA search per distinct loop flow, with "
                     "the stock nozzle wipe between strokes. Acceleration does not change the chute PA, so every "
                     "loop at a flow takes that flow's PA. No bed heating or printing.")
            for feature, target in loops.items():
                text += f"\n{LOOP_LABELS[feature]}: {target['flow']:.4g} mm³/s, {target['acceleration']:.4g} mm/s²"
            for note in notes:
                text += f"\n{note}"
        if orca.host.ui.message(text, title=self.get_name(), buttons="yes_no", icon="question") != "yes":
            return
        self.cancel.clear()
        self.apply_result = None
        self.publish(busy=True, can_cancel=True, can_apply=False, report="", status="Starting calibration…")
        self.launch(self.run, payload, profile)

    def run(self, payload, profile):
        try:
            job = companion("POST", "/calibrations", payload)
            if not re.fullmatch("[a-f0-9]{32}", job["id"]):
                raise ValueError("The K2 companion returned an invalid calibration ID.")
            self.job_path = "/calibrations/" + job["id"]
            cancel_sent = False
            last_contact = time.monotonic()
            while job["state"] == "running":
                waiting = None
                try:
                    if self.cancel.is_set() and not cancel_sent:
                        job = companion("DELETE", self.job_path)
                        cancel_sent = True
                    else:
                        job = companion("GET", self.job_path)
                    last_contact = time.monotonic()
                except (OSError, http.client.HTTPException) as error:
                    silent = time.monotonic() - last_contact
                    if silent >= LOST_CONTACT_S:
                        raise RuntimeError(f"Lost contact with the K2 companion for {silent:.0f} s ({error}).") from error
                    waiting = f"Waiting for the K2 companion ({silent:.0f} s)… The printer job keeps running."
                self.publish(can_cancel=not cancel_sent,
                             status=waiting or ("Canceling after the current printer operation…" if cancel_sent
                                                else job.get("message", "Measuring…")))
                if job["state"] == "running":
                    time.sleep(1)
            if job["state"] != "complete":
                self.publish(status=job.get("message", "Calibration ended."))
                return
            report, changes = describe_result(payload["kind"], job["result"], payload)
            nozzle = payload["nozzle_mm"]
            if payload["kind"] == "pressure_advance" and profile["adaptive"]:
                report += ("\nThis preset keeps its Adaptive PA model on. Applying updates the fixed PA, "
                           "which Orca uses as the fallback.")
            if changes:
                self.apply_result = (profile, changes, nozzle)
            self.publish(report=f"Filament preset: {profile['name']} · {nozzle:g} mm nozzle\n{report}",
                         status="Calibration finished.", can_apply=bool(changes))
        except (RuntimeError, OSError, ValueError, KeyError, http.client.HTTPException) as error:
            if self.job_path:
                try:
                    companion("DELETE", self.job_path)
                except (RuntimeError, OSError, ValueError, http.client.HTTPException):
                    pass
            self.publish(status=f"Calibration could not finish. {error}")
        finally:
            self.job_path = None
            self.publish(busy=False, can_cancel=False)

    def apply(self):
        profile, changes, nozzle = self.apply_result
        bundle = orca.host.preset_bundle()
        if not math.isclose(selected_nozzle(bundle), nozzle, rel_tol=0, abs_tol=1e-6):
            raise ValueError(f"Select the tested {nozzle:g} mm nozzle preset before applying this result.")
        if get_profile(bundle, profile["name"]) != profile:
            raise ValueError("The tested filament preset changed. Restore the tested preset before applying this result.")
        slot = next((number for number, assigned in enumerate(bundle.current_filament_presets(), 1)
                     if assigned is not None and assigned.name == profile["name"]), None)
        if slot is None:
            raise ValueError(f"Assign {profile['name']} to a filament in Prepare first, then click Apply again.")
        self.publish(busy=True, status="Applying the result to the Orca filament editor…")
        self.launch(self.apply_changes, slot, profile, changes)

    def apply_changes(self, slot, profile, changes):
        try:
            transaction = orca.host.preset.filament.begin_update(slot)
            if transaction.target_name != profile["name"]:
                raise RuntimeError("The filament assigned in Orca changed.")
            for key, value in changes.items():
                transaction.set(key, value)
            transaction.commit()
            self.apply_result = None
            self.publish(status=f"Applied to {profile['name']}. Save the filament preset in Orca to keep it.",
                         can_apply=False)
        except (RuntimeError, ValueError) as error:
            self.publish(status=str(error))
        finally:
            self.publish(busy=False)

    def on_message(self, message):
        if not isinstance(message, dict):
            return
        action = message.get("type")
        if action == "cancel" and self.state.get("can_cancel"):
            self.cancel.set()
            self.publish(can_cancel=False, status="Canceling after the current printer operation…")
            return
        if self.state["busy"]:
            self.publish()
            return
        try:
            if action == "refresh":
                self.refresh()
            elif action == "start":
                self.start(message["mode"], message["preset"], message["slot"])
            elif action == "apply" and self.apply_result:
                self.apply()
        except (RuntimeError, ValueError, KeyError, TypeError, IndexError) as error:
            self.publish(status=str(error))

    def on_window_close(self):
        # A running calibration keeps going. Reopen Auto Calibrations to follow it, cancel it
        # or apply its result.
        self.window = None

    def on_unload(self):
        self.cancel.set()
        if self.job_path:
            try:
                companion("DELETE", self.job_path)
            except (RuntimeError, OSError, ValueError, http.client.HTTPException):
                pass


@orca.plugin
class K2CalibrationPlugin(orca.base):
    def register_capabilities(self):
        orca.request_permissions(network=[f"http://127.0.0.1:{COMPANION_PORT}"], threading=True)
        orca.register_capability(AutoCalibrations)
