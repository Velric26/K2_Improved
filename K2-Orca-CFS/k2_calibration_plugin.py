# /// script
# requires-python = ">=3.12"
# dependencies = []
# [tool.orcaslicer.plugin]
# name = "K2 Calibration"
# description = "Run Auto Max Flow, Auto PA, Auto Adaptive PA, or Max Flow then Auto Adaptive PA on the Creality K2."
# version = "3.0.0"
# ///

import hashlib
import http.client
import json
import math
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import orca


COMPANION_PORT = 8766
# The companion API this plugin speaks (API_VERSION in orca_auto_pa.py).
REQUIRES_API = 5
# The companion travels with this file. install_plugin.py builds it from the repository's sources.
COMPANION = Path(__file__).resolve().parent / "companion.pyz"
COMPANION_START_S = 15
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
  .fields { display: grid; gap: 12px; grid-template-columns: 3fr 2fr; align-items: start; }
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
                     background: Field; color: FieldText; font: inherit;
                     white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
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
  <p id="printer">Connecting to the K2…</p>
  <div class="fields">
    <label>Orca filament preset<span class="picker"><span class="swatch" id="preset-color" hidden></span><select id="preset" aria-describedby="preset-note"></select></span></label>
    <label>Spool<span class="picker"><span class="swatch" id="slot-color" hidden></span><select id="slot"></select></span></label>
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
    <button type="button" id="refresh">Refresh presets and spools</button>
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
    // The square in a dropdown shows the colour of the chosen filament preset or spool.
    const valid = isColor(color);
    el(id + '-color').hidden = !valid;
    el(id + '-color').style.background = valid ? color : '';
    el(id).classList.toggle('colored', valid);
  }
  // A spool can be chosen when the printer can use it now and it holds the preset's filament type. The external
  // spool's type is only a label typed on the K2, so it fits every preset and the confirmation shows a difference.
  const fits = (s, preset) => Boolean(preset && !preset.issue && s.usable &&
    (s.any_material || s.material === preset.material));
  function updateSlots(previous) {
    const preset = chosenPreset();
    let note = preset?.issue || '';
    if (preset && !preset.issue && state.printer && !state.slots.some(s => fits(s, preset))) {
      note = 'No usable spool holds ' + preset.material + '.';
    }
    el('preset-note').textContent = note;
    el('preset-note').hidden = !note;
    el('slot').replaceChildren();
    el('slot').add(entry('Select a spool', '', null));
    // Every spool is listed; those that do not fit are greyed out, with the reason, and cannot be selected.
    for (const s of state.slots) {
      const label = s.name + ' · ' + (s.material || 'Unknown material') +
                    (s.loaded ? ' · Loaded' : '') + (s.note ? ' · ' + s.note : '');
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
    const printer = state.printer ? 'Creality K2 · ' + state.printer : 'K2 not connected';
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


def companion_command():
    """The exact command Orca is asked to allow: the companion on the Python that comes with Orca."""
    python = Path(os.__file__).resolve().parents[1] / ("pythonw.exe" if os.name == "nt" else "bin/python3")
    return [str(python), "-I", str(COMPANION)]


def companion_health():
    try:
        return companion("GET", "/health", timeout=3)
    except OSError:
        return None


def wait_for(condition, seconds):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(.2)
    return True


def start_companion(printer):
    """Start the companion on its own, so a calibration still reaches its cleanup if Orca closes or crashes."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    settings = {"K2_PRINTER": printer, "K2_COMPANION_PORT": str(COMPANION_PORT)}
    process = subprocess.Popen(companion_command(), env={**os.environ, **settings}, creationflags=flags,
                               cwd=os.environ.get("LOCALAPPDATA"))
    started = wait_for(lambda: process.poll() is not None or companion_health() is not None, COMPANION_START_S)
    if not started or process.poll() is not None:
        raise RuntimeError("The K2 companion did not start. Its log is %LOCALAPPDATA%\\K2AutoPA\\helper-errors.log.")


def ensure_companion(printer):
    """The health of this plugin's companion for this printer, started or replaced as needed and tied to this Orca."""
    if not COMPANION.is_file():
        raise RuntimeError("companion.pyz is missing next to the plugin. Run Install-K2-Calibration.cmd again.")
    wanted = hashlib.sha256(COMPANION.read_bytes()).hexdigest()[:12], printer
    for _ in range(2):  # Again if it was just closing.
        health = companion_health()
        if health is not None and (health.get("build"), health.get("printer")) != wanted:
            if health.get("busy"):
                raise RuntimeError("Another calibration is still running. Wait for it to finish, then refresh.")
            companion("POST", "/shutdown")
            if not wait_for(lambda: companion_health() is None, COMPANION_START_S):
                raise RuntimeError("The previous K2 companion did not stop.")
            health = None
        if health is None:
            start_companion(printer)
            health = companion_health()
        try:
            companion("POST", "/attach", {"pid": os.getpid()})
        except (OSError, RuntimeError):
            wait_for(lambda: companion_health() is None, 5)
        else:
            if health and health.get("api") == REQUIRES_API:
                return health
            raise RuntimeError("The plugin and its companion do not match. Run Install-K2-Calibration.cmd again, "
                               "then restart Orca.")
    raise RuntimeError("The K2 companion is not answering. Refresh to try again.")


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


# Process and printer settings the companion plans the Auto PA and Adaptive PA flows from (features.py).
PROCESS_KEYS = ("layer_height", "line_width", "outer_wall_line_width", "inner_wall_line_width",
                "sparse_infill_line_width", "internal_solid_infill_line_width",
                "outer_wall_speed", "inner_wall_speed", "small_perimeter_speed", "sparse_infill_speed",
                "internal_solid_infill_speed", "gap_infill_speed", "default_acceleration",
                "outer_wall_acceleration", "inner_wall_acceleration", "sparse_infill_acceleration",
                "internal_solid_infill_acceleration", "machine_max_acceleration_extruding")


def process_settings(bundle):
    """The raw values of PROCESS_KEYS from the active presets, as Orca stores them."""
    settings = {}
    for key in PROCESS_KEYS:
        value = scalar(bundle.full_config_value(key))
        settings[key] = value if value is None or isinstance(value, (str, int, float, dict)) else str(value)
    return settings


LOOP_LABELS = {"outer_wall": "Outer wall", "inner_wall": "Inner wall", "solid_infill": "Internal solid infill",
               "sparse_infill": "Sparse infill", "gap_fill": "Gap fill", "slowed_outer_wall": "Slowed outer wall"}


def filament_retraction(bundle, preset):
    """Retraction length and speed: the printer's, overridden by the filament where it does."""
    def either(key):
        value = setting(preset.config_value(f"filament_{key}"))
        return setting(bundle.full_config_value(key)) if value is None else value

    return {"retraction_mm": either("retraction_length") or 0.,
            "retraction_speed_mm_s": either("retraction_speed") or 30.}


def printer_address(bundle):
    """The K2's host name or address from the active printer preset's connection settings."""
    address = str(scalar(bundle.current_printer_preset().config_value("print_host")) or "").strip()
    host = urlsplit(address if "://" in address else "//" + address).hostname
    if not host or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", host):
        raise ValueError("Set the K2's address in the connection settings of the active Orca printer preset.")
    return host


def selected_nozzle(bundle, printer=None):
    if printer is not None and printer_address(bundle) != printer:
        raise ValueError(f"Select the Orca printer preset that connects to {printer}.")
    return float(scalar(bundle.current_printer_preset().config_value("nozzle_diameter")))


def material_warning(profile, slot):
    """What to check before calibrating a spool the K2 has labelled as something else."""
    if slot["material"] == profile["material"]:
        return ""
    label = f"as {slot['material']}" if slot["material"] else "without a material"
    return (f"\n\nCheck the spool: the K2 has it set {label}, and this preset is {profile['material']}. It will be heated to "
            f"{profile['temperature']} °C and calibrated as {profile['material']}. Continue only if that is what is loaded.")


def request_for(mode, profile, slot, printer, nozzle, process=None):
    if mode not in MODES:
        raise ValueError("Choose a calibration.")
    if not slot.get("usable"):
        raise ValueError(f"{slot['name']} cannot be used now. {slot['note']}".strip())
    if slot["material"] != profile["material"] and not slot.get("any_material"):
        raise ValueError("The spool's material on the K2 needs to match the filament preset.")
    payload = {"kind": mode, "printer": printer, "slot": slot["slot"], "material": profile["material"],
               "temperature_c": profile["temperature"], "nozzle_mm": nozzle,
               "filament_diameter_mm": profile["diameter"], "max_flow_mm3_s": profile["flow"]}
    if mode != "max_flow":
        # The companion works out the flows from these raw settings and shows them first (/plan).
        payload.update(process=process, pa_seed=float(profile["pa"]))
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
        lines.append(f"Outer-wall PA target: {pa['outer_wall_flow_mm3_s']:.4g} mm³/s.")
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
        printer, nozzle = printer_address(bundle), selected_nozzle(bundle)
        profiles, default = list_profiles(bundle)
        self.publish(busy=True, profiles=profiles, default_preset=default, nozzle=f"{nozzle:g}",
                     calibration_supported=False, status="Reading the K2 nozzle setting and spools…")
        self.launch(self.read_slots, nozzle, bool(profiles), printer)

    def read_slots(self, nozzle, has_profiles, printer):
        try:
            health = ensure_companion(printer)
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
                status = "Select a filament preset and its matching spool."
            self.health = health
            self.publish(busy=False, printer=health["printer"], slots=setup["slots"], status=status,
                         calibration_supported=supported)
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
            self.health = {}
            self.publish(busy=False, printer=None, slots=[], calibration_supported=False,
                         status=f"Could not read the K2. {error}")

    def start(self, mode, name, address):
        if not self.health:
            raise RuntimeError("Refresh the spools first.")
        slot = next((s for s in self.state["slots"] if s["slot"] == address), None)
        if slot is None:
            raise ValueError("Select a spool.")
        bundle = orca.host.preset_bundle()
        profile = get_profile(bundle, name)
        nozzle = selected_nozzle(bundle, self.health["printer"])
        if (not self.state["calibration_supported"] or f"{nozzle:g}" != self.state["nozzle"]):
            raise ValueError("Refresh the presets and confirm that Orca and the K2 report the same nozzle diameter.")
        preset = bundle.filaments.find_preset(name)
        payload = request_for(mode, profile, slot, self.health["printer"], nozzle, process_settings(bundle))
        # Printer retraction, overridden by the filament where it does, for every calibration. It stays out of
        # the profile, which Apply compares against the preset to confirm nothing changed.
        payload.update(filament_retraction(bundle, preset))
        ensure_companion(self.health["printer"])
        planned = companion("POST", "/plan", payload)
        text = (f"{MODES[mode]} · {profile['name']} · {slot['name']} · {nozzle:g} mm nozzle\n\n"
                + "Keep the purge chute clear"
                + " and stay by the printer. "
                + f"The nozzle will heat to {profile['temperature']} °C and the toolhead will move."
                + material_warning(profile, slot))
        if mode == "pressure_advance":
            text += f"\n\nOuter-wall PA target from the active process preset: {planned['outer_wall_flow_mm3_s']:.4g} mm³/s."
        elif mode in ("adaptive_pa", "flow_then_pa"):
            if mode == "flow_then_pa":
                text += ("\n\nStep 1 measures Max Flow. Step 2 then runs Auto Adaptive PA with the loop flow targets "
                         "capped at the measured Max Flow.")
            text += ("\n\nAdaptive PA is measured in the purge chute: one PA search per distinct loop flow, with "
                     "the stock nozzle wipe between strokes. Acceleration does not change the chute PA, so every "
                     "loop at a flow takes that flow's PA. No bed heating or printing.")
            for feature, target in planned["loops"].items():
                text += f"\n{LOOP_LABELS[feature]}: {target['flow']:.4g} mm³/s, {target['acceleration']:.4g} mm/s²"
            for note in planned["notes"]:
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
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, IndexError, http.client.HTTPException) as error:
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
        orca.request_permissions(network=[f"http://127.0.0.1:{COMPANION_PORT}"], threading=True,
                                 process=[subprocess.list2cmdline(companion_command())])
        orca.register_capability(AutoCalibrations)
