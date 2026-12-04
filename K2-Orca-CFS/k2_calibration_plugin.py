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
    <label>Orca filament preset<select id="preset" aria-describedby="preset-note"></select></label>
    <label>CFS slot<select id="slot"></select></label>
  </div>
  <p id="preset-note" hidden></p>
  <h2 class="group">Calibrate</h2>
  <div class="actions">
    <button type="button" id="flow">Auto Max Flow<small>Purge chute</small></button>
    <button type="button" id="pa">Auto PA<small>Purge chute</small></button>
    <button type="button" id="adaptive">Auto Adaptive PA<small id="adaptive-where">Purge chute</small></button>
    <button type="button" id="both" class="wide">Max Flow, then Auto Adaptive PA<small id="both-where">Measures Max Flow, then Adaptive PA with flows capped at it, all in the purge chute</small></button>
  </div>
  <div class="fields">
    <label>Adaptive PA measures in<select id="source">
      <option value="chute">Purge chute · one PA per loop flow</option>
      <option value="tower">Printed tower · each loop's flow and acceleration</option>
    </select></label>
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
  function updateSlots(previous) {
    const preset = chosenPreset();
    const slots = preset && !preset.issue ? state.slots.filter(s => s.material === preset.material) : [];
    let note = preset?.issue || '';
    if (preset && !preset.issue && state.printer && !slots.length) {
      const loaded = state.slots.map(s => s.slot + ' ' + s.material).join(', ');
      note = 'No CFS slot in unit 1 holds ' + preset.material + '.' +
             (loaded ? ' The CFS reports ' + loaded + '.' : '');
    }
    el('preset-note').textContent = note;
    el('preset-note').hidden = !note;
    el('slot').replaceChildren();
    el('slot').add(new Option('Select a CFS slot', ''));
    for (const s of slots) {
      el('slot').add(new Option(s.slot + ' · ' + s.material + (s.loaded ? ' · Loaded' : ''), s.slot));
    }
    if (slots.some(s => s.slot === previous)) el('slot').value = previous;
    updateButtons();
  }
  function updateButtons() {
    const slot = state.slots.find(s => s.slot === el('slot').value);
    const preset = chosenPreset();
    const ready = !state.busy && state.calibration_supported && state.printer &&
      slot && preset && !preset.issue && slot.material === preset.material;
    const flow = ready && slot.max_flow;
    el('flow').disabled = !flow;
    el('pa').disabled = !ready;
    el('adaptive').disabled = !ready || !state.adaptive_supported;
    el('both').disabled = !flow || !state.adaptive_supported;
    el('source').disabled = state.busy;
    const chute = el('source').value === 'chute';
    el('adaptive-where').textContent = chute ? 'Purge chute' : 'Prints a tower';
    el('both-where').textContent = chute
      ? 'Measures Max Flow, then Adaptive PA with flows capped at it, all in the purge chute'
      : 'Measures Max Flow in the chute, then prints the tower with flows capped at it';
    el('preset').disabled = state.busy || !state.profiles.length;
    el('slot').disabled = state.busy || !preset || Boolean(preset.issue);
    el('refresh').disabled = state.busy;
    el('cancel').disabled = !state.can_cancel;
    el('apply').disabled = state.busy;
  }
  el('preset').onchange = () => updateSlots('');
  el('slot').onchange = updateButtons;
  el('source').onchange = updateButtons;
  for (const [id, mode] of Object.entries({flow:'max_flow', pa:'pressure_advance',
                                           adaptive:'adaptive_pa', both:'flow_then_pa'})) {
    el(id).onclick = () => {
      send('start', {mode, preset:el('preset').value, slot:el('slot').value, source:el('source').value});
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
      el('preset').add(new Option(p.name + temperature, p.name));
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
            profiles.append({"name": preset.name, "issue": str(error)})
        except (TypeError, IndexError, OverflowError):
            profiles.append({"name": preset.name, "issue": "Check the saved temperature, diameter and max flow settings."})
        else:
            profiles.append({key: profile[key] for key in ("name", "material", "temperature", "adaptive")})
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


TOWER_ACCEL_LIMIT = 12000.  # The printer adapter's highest tower acceleration.
LOOP_LABELS = {"outer_wall": "Outer wall", "inner_wall": "Inner wall", "solid_infill": "Internal solid infill",
               "sparse_infill": "Sparse infill", "gap_fill": "Gap fill", "slowed_outer_wall": "Slowed outer wall"}


def tower_loops(bundle, nozzle, ceiling):
    """The real flow, speed, acceleration and corner speed of each feature the tower measures.

    Returns the loops and notes about features left out. Orca ignores an acceleration with a single
    flow, so the infill pair is dropped when its two flows match.
    """
    def config(key, base=None):
        return setting(bundle.full_config_value(key), base)

    default = config("default_acceleration") or 0.
    if not math.isfinite(default) or default <= 0:
        raise ValueError("Set a positive normal printing acceleration in the active process preset.")
    cap = min(config("machine_max_acceleration_extruding") or float("inf"), TOWER_ACCEL_LIMIT)
    default_corner = config("default_jerk") or 0.

    def corner(key):
        return (config(key) or default_corner) if default_corner else 0.

    def loop(area, speed, accel, corner_velocity):
        speed = min(speed or ceiling / area, ceiling / area)
        return {"flow": min(speed * area, ceiling), "speed": speed, "acceleration": min(accel or default, cap),
                "corner_velocity": corner_velocity}

    loops, notes = {}, []
    for wall in ("outer", "inner"):
        area, speed = wall_geometry(bundle, nozzle, wall)
        loops[f"{wall}_wall"] = loop(area, speed, config(f"{wall}_wall_acceleration"), corner(f"{wall}_wall_jerk"))
    outer_area, outer_speed = wall_geometry(bundle, nozzle, "outer")
    slowed = config("small_perimeter_speed", outer_speed)
    if slowed and slowed < loops["outer_wall"]["speed"]:
        loops["slowed_outer_wall"] = {**loops["outer_wall"], **loop(outer_area, slowed, loops["outer_wall"]["acceleration"],
                                                                     loops["outer_wall"]["corner_velocity"])}
    else:
        notes.append("Slowed outer wall left out: no small-perimeter speed below the outer-wall speed.")
    for feature, prefix in (("sparse_infill", "sparse_infill"), ("solid_infill", "internal_solid_infill")):
        speed = config(f"{prefix}_speed")
        if speed:
            loops[feature] = loop(line_area(bundle, nozzle, f"{prefix}_line_width"), speed,
                                  config(f"{prefix}_acceleration", default), corner("infill_jerk"))
    if ("solid_infill" in loops and "sparse_infill" in loops and loops["solid_infill"]["acceleration"]
            == loops["sparse_infill"]["acceleration"]
            and round(loops["solid_infill"]["flow"], 2) == round(loops["sparse_infill"]["flow"], 2)):
        del loops["solid_infill"]
        notes.append("Internal solid infill left out: it prints at the same flow and acceleration as sparse infill.")
    # Gap fill prints at the default acceleration with the normal line width. It is only added when its
    # acceleration has a single flow, so it gives that acceleration the second flow Orca needs.
    gap = config("gap_infill_speed")
    if gap:
        gap_loop = loop(line_area(bundle, nozzle, "line_width"), gap, default, corner("default_jerk"))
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


def tower_print_settings(bundle, preset, bed_key=None):
    """Real-print settings for the tower: printer defaults, overridden by the filament where it does."""
    def config(key, base=None):
        return setting(bundle.full_config_value(key), base)

    def filament(key, base=None):
        return setting(preset.config_value(key), base)

    def either(key, base=None):
        value = filament(f"filament_{key}", base)
        return config(key, base) if value is None else value

    def flag(value):
        return scalar(value) in (True, 1, "1", "true")

    retract = either("retraction_length") or 0.
    retract_speed = either("retraction_speed") or 30.
    wipe_raw = scalar(preset.config_value("filament_wipe"))
    wipe = flag(bundle.full_config_value("wipe")) if wipe_raw in (None, "", "nil") else flag(wipe_raw)
    # Share of the retraction done before the wipe move; the rest happens while wiping.
    before_share = (either("retract_before_wipe", 1.) or 0.) if wipe else 1.
    travel_accel = config("travel_acceleration") or config("default_acceleration")
    decel = config("accel_to_decel_factor", 1.) if flag(bundle.full_config_value("accel_to_decel_enable")) else 1.
    other_bed = filament(bed_key + "_temp") if bed_key else None
    settings = {
        "retraction_mm": retract, "retraction_speed_mm_s": retract_speed,
        "deretraction_speed_mm_s": either("deretraction_speed") or retract_speed,
        "restart_extra_mm": either("retract_restart_extra") or 0.,
        "z_hop_mm": either("z_hop") or 0., "wipe_mm": (either("wipe_distance") or 0.) if wipe else 0.,
        "wipe_retract_fraction": max(0., min(1., 1. - before_share)),
        "travel_speed_mm_s": config("travel_speed") or 150., "travel_acceleration": travel_accel or 5000.,
        "decel_factor": max(.1, min(1., decel or 1.)),
        "flow_ratio": (filament("filament_flow_ratio") or 1.) * (config("print_flow_ratio") or 1.),
        "outer_wall_first": str(scalar(bundle.full_config_value("wall_sequence"))).startswith("outer"),
        "fan_min_percent": filament("fan_min_speed") or 0., "fan_max_percent": filament("fan_max_speed") or 0.,
        "fan_cooling_layer_time_s": filament("fan_cooling_layer_time") or 0.,
        "slow_down_layer_time_s": filament("slow_down_layer_time") or 0.,
        "fan_off_layers": int(filament("close_fan_the_first_x_layers") or 1),
        "aux_fan_percent": filament("additional_cooling_fan_speed") or 0.}
    if other_bed:
        settings["bed_temperature_other_c"] = int(other_bed)
    retraction = {key: settings.pop(key) for key in ("retraction_mm", "retraction_speed_mm_s")}
    return retraction, settings


def coupon_settings(bundle, preset):
    plate = scalar(bundle.full_config_value("curr_bed_type"))
    if plate in (None, "", "Default Plate"):
        plate = scalar(bundle.current_printer_preset().config_value("default_bed_type")) or "Textured PEI Plate"
    if plate == "Default Plate":
        plate = "Textured PEI Plate"
    key = {"Textured PEI Plate": "textured_plate", "High Temp Plate": "hot_plate",
           "Engineering Plate": "eng_plate", "Cool Plate": "cool_plate",
           "Textured Cool Plate": "textured_cool_plate", "Supertack Plate": "supertack_plate"}.get(plate)
    if key is None:
        raise ValueError("Select a known bed type for the Adaptive PA coupon.")
    bed = scalar(preset.config_value(key + "_temp_initial_layer"))
    if bed is None:
        raise ValueError(f"Set a first-layer bed temperature for {plate} in the filament preset.")
    chamber = chamber_min = 0
    if scalar(preset.config_value("activate_chamber_temp_control")) in (True, 1, "1", "true"):
        value = scalar(preset.config_value("chamber_temperature"))
        if value is None:
            raise ValueError("Set a build chamber temperature in the selected filament preset.")
        chamber = int(str(value).split(",", 1)[0])
        if not 0 <= chamber <= 60:
            raise ValueError("Set the Adaptive PA filament chamber target to 0–60 °C.")
        # Orca's K2 start G-code passes this as START_PRINT CHAMBER_MIN.
        minimum = scalar(preset.config_value("chamber_minimal_temperature"))
        chamber_min = int(float(str(minimum).split(",", 1)[0])) if minimum not in (None, "") else 0
        if not 0 <= chamber_min <= chamber:
            raise ValueError("Set the minimal chamber temperature between 0 °C and the chamber target.")
    _, settings = tower_print_settings(bundle, preset, key)
    return {"print_settings": settings, "bed_temperature_c": int(str(bed).split(",", 1)[0]),
            "chamber_temperature_c": chamber, "chamber_minimum_c": chamber_min,
            "layer_height_mm": float(scalar(bundle.full_config_value("layer_height"))),
            "first_layer_height_mm": float(scalar(bundle.full_config_value("initial_layer_print_height")))}


def selected_nozzle(bundle, printer=None):
    preset = bundle.current_printer_preset()
    if printer is not None:
        address = str(preset.config_value("print_host") or "")
        host = urlsplit(address if "://" in address else "//" + address).hostname
        if host != printer:
            raise ValueError(f"Select the Orca printer preset that connects to {printer}.")
    return float(scalar(preset.config_value("nozzle_diameter")))


def request_for(mode, profile, slot, printer, nozzle, outer, inner, *, loops=None, source="tower"):
    if mode not in MODES:
        raise ValueError("Choose a calibration.")
    if source not in ("tower", "chute"):
        raise ValueError("Choose where Adaptive PA measures.")
    if slot["material"] != profile["material"]:
        raise ValueError("The CFS material needs to match the filament preset.")
    if mode in ("max_flow", "flow_then_pa") and not slot["max_flow"]:
        raise ValueError("Max Flow is not available for this CFS slot.")
    payload = {"kind": mode, "printer": printer, "slot": slot["slot"], "material": profile["material"],
               "temperature_c": profile["temperature"], "nozzle_mm": nozzle,
               "filament_diameter_mm": profile["diameter"], "max_flow_mm3_s": profile["flow"]}
    if mode == "pressure_advance":
        max_flow = profile["flow"]
        peak = min(outer or max_flow, max_flow)
        limit = slot.get("pa_peak_limit_mm3_s")
        if limit is None or peak > limit:
            allowed = f"up to {limit:g} mm³/s" if limit is not None else "no flow"
            raise ValueError(f"The outer wall requests {peak:g} mm³/s. Auto PA supports {allowed} "
                             f"at {profile['temperature']} °C for {profile['material']} in CFS {slot['slot']}.")
        payload.update(reader="continuous", max_flow_mm3_s=peak)
    elif mode in ("adaptive_pa", "flow_then_pa"):
        payload.update(loops=loops, pa_seed=float(profile["pa"]), source=source)
    return payload


def describe_adaptive(result):
    lines = []
    rows = []
    capped = []
    for point in result["points"]:
        label = (f"{LOOP_LABELS.get(point['feature'], point['feature'])} · {point['acceleration']:g} mm/s² · "
                 f"target {point['flow']:.4g} mm³/s")
        if point.get("observed_flow") is not None:
            label += f" · recorded {point['observed_flow']:.4g} mm³/s"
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
        if flow.get("capture"):
            lines.append(f"Flow report: {flow['capture']}")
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
            if scores and len(scores) == 2:
                lines.append(f"Outer-wall scores: speedup {scores[0]:.4f}, slowdown {scores[1]:.4f}")
            elif scores and len(scores) == 4:
                lines.append(f"Lower flow scores: speedup {scores[0]:.4f}, slowdown {scores[1]:.4f}")
                lines.append(f"Higher flow scores: speedup {scores[2]:.4f}, slowdown {scores[3]:.4f}")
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
            if not health.get("combined_calibration"):
                raise RuntimeError("Restart the K2 companion with the combined-calibration update.")
            if (not health.get("profile_temperature_range") or not health.get("max_flow_then_adaptive_pa")
                    or not health.get("real_feature_loops")):
                raise RuntimeError("Restart the K2 companion with the Adaptive PA combination update.")
            if not health.get("standalone_pa_outer_wall_only"):
                raise RuntimeError("Restart the K2 companion with the outer-wall PA update.")
            sizes = health.get("supported_nozzles_mm")
            if not sizes:
                raise RuntimeError("Restart the K2 companion with the nozzle-detection update.")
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
                         calibration_supported=supported, adaptive_supported=bool(
                             health.get("printed_adaptive_pa") and health.get("adaptive_pa_profile_preheat")))
        except ConnectionRefusedError:
            self.health = {}
            self.publish(busy=False, printer=None, slots=[], calibration_supported=False,
                         status=("The K2 companion is not running. Start the 'K2 Auto PA Companion' "
                                 "scheduled task (or run Start-K2-AutoPA-Orca.cmd), then refresh."))
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
            self.health = {}
            self.publish(busy=False, printer=None, slots=[], calibration_supported=False,
                         status=f"Could not read the K2. {error}")

    def start(self, mode, name, address, source="tower"):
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
            loops, notes = tower_loops(bundle, nozzle, profile["flow"])
        elif mode == "flow_then_pa":
            # The measured Max Flow caps these targets once step 1 finishes.
            loops, notes = tower_loops(bundle, nozzle, slot["pa_peak_limit_mm3_s"])
        chute = source == "chute" and mode in ("adaptive_pa", "flow_then_pa")
        if chute and not self.health.get("chute_adaptive_pa"):
            raise RuntimeError("Restart the K2 companion with the chute Adaptive PA update.")
        payload = request_for(mode, profile, slot, self.health["printer"], nozzle, outer, inner, loops=loops,
                              source=source)
        # Printer retraction, overridden by the filament where it does, for every calibration. It stays out of
        # the profile, which Apply compares against the preset to confirm nothing changed.
        payload.update(tower_print_settings(bundle, preset)[0])
        text = (f"{MODES[mode]} · {profile['name']} · CFS {address} · {nozzle:g} mm nozzle\n\n"
                + ("Keep the purge chute clear" if mode == "max_flow" or chute else "Clear the build plate and purge chute")
                + " and stay by the printer. "
                + f"The nozzle will heat to {profile['temperature']} °C and the toolhead will move.")
        if mode == "pressure_advance":
            text += f"\n\nOuter-wall PA target from the active process preset: {payload['max_flow_mm3_s']:.4g} mm³/s."
        elif mode in ("adaptive_pa", "flow_then_pa"):
            payload.update(coupon_settings(bundle, preset))
            if mode == "flow_then_pa":
                text += ("\n\nStep 1 measures Max Flow. Step 2 then runs Auto Adaptive PA with the loop flow targets "
                         "capped at the measured Max Flow."
                         + ("" if chute else " Keep the purge chute and build area clear throughout both tests."))
        if mode in ("adaptive_pa", "flow_then_pa") and chute:
            text += ("\n\nAdaptive PA is measured in the purge chute: one PA search per distinct loop flow, with "
                     "the stock nozzle wipe between strokes. Acceleration does not change the chute PA, so every "
                     "loop at a flow takes that flow's PA. No bed heating or printing.")
            for feature, target in loops.items():
                text += f"\n{LOOP_LABELS[feature]}: {target['flow']:.4g} mm³/s, {target['acceleration']:.4g} mm/s²"
            for note in notes:
                text += f"\n{note}"
        elif mode in ("adaptive_pa", "flow_then_pa"):
            text += ("\n\nThe printer runs its normal START_PRINT, as for a print of this filament: bed "
                     f"{payload['bed_temperature_c']} °C, homing, a bed mesh around the tower and brim, and a nozzle wipe.")
            if payload["chamber_temperature_c"]:
                text += (f"\nThe chamber heats to {payload['chamber_temperature_c']} °C and START_PRINT waits for "
                         f"{payload['chamber_minimum_c']} °C.")
            text += ("\nEvery tower layer prints one loop per feature at your real settings and records pressure "
                     "through the corners. Finished loops stop; at least two loops print per layer.")
            for feature, target in loops.items():
                text += (f"\n{LOOP_LABELS[feature]}: {target['flow']:.4g} mm³/s at {target['speed']:.4g} mm/s, "
                         f"{target['acceleration']:.4g} mm/s²")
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
                self.start(message["mode"], message["preset"], message["slot"], message.get("source", "tower"))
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
