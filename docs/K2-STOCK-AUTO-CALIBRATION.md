# Auto PA, Adaptive PA, and Auto Max Flow on stock K2 firmware

[Stock setup and recovery](K2-STOCK-FIRMWARE-KAMP-AUTO-PA.md) · [Chamber heater](K2-DIY-CHAMBER-HEATER.md)

## Run a calibration in Orca

1. Start the [Windows launcher](../K2-Orca-CFS/Start-K2-AutoPA-Orca.cmd) with the printer address and official Orca executable as described in the [setup instructions](../README.md#set-up-the-orca-companion). It starts the PC companion on `127.0.0.1:8766`. Activate **K2 Calibration** in Orca’s Plugins window on first use.
2. Press **Space** and open **Auto Calibrations**. The list shows saved user filament presets that Orca marks compatible with the active printer and nozzle. After changing the nozzle in Orca, use **Refresh presets and slots** and choose a preset and its matching CFS slot. Keep the purge chute clear and supervise the calibration. Adaptive PA on the printed tower also needs a clear plate; in the purge chute (the default) it does not.
3. Review the result and choose **Apply to filament preset**. If Orca requests it, assign that preset to the plate first. Save it in Orca to retain the result and re-slice to use it.

Auto Calibrations reads the active Orca printer preset and requires the K2 to report the same nozzle diameter. It accepts **0.4 mm** and **0.6 mm** with CFS unit 1. Reports record the diameter used. The companion uses the stock CFS load, wipe, and purge routines. After a reboot or Klipper restart, the first stock homing often reports `key22`: the sensorless Y homing finds the stop at full speed, then misses the slower second touch. The companion retries `G28` once in that case. If homing still fails, home from the touchscreen.

### Materials

All three calibrations accept any material in the K2’s CFS material list: PLA, PLA-CF, PLA-GF, PETG, PETG-CF, PETG-GF, PET, PET-CF, ABS, ABS-CF, ABS-GF, ABS-FR, ASA, PA, PA-CF, PC-CF, PP, PVA, BVOH and TPU (Creality does not support TPU in the CFS, so it is only listed). The CFS reports each spool as a material code (`0` plus the id in Creality’s `material_database.json`). The companion maps the code to its type, and the slot list shows only slots whose type equals the filament preset’s **Filament type**. If no slot matches, the dialog shows the type each slot reports. The nozzle temperature always comes from the filament preset and must lie inside its range.

Only **PETG** and **ABS** have settings measured on this K2. Blends (for example PETG-GF or ABS-FR) use the settings of their base material. The rest start from estimates until they have their own runs:

| Setting | PETG | ABS | PLA | Others |
|---|---|---|---|---|
| Auto PA first candidates | 0.055–0.075 | 0.040–0.060 | 0.030–0.050 (estimate) | 0.040–0.060 (estimate) |
| Auto Max Flow highest probe, 0.4 / 0.6 mm | 29 / 29 mm³/s (+1 in slot C) | 40 / 48 mm³/s | 40 / 48 mm³/s | 40 / 48 mm³/s |

The Max Flow search still stops at the material’s own current cutoff, so the higher ceiling only allows more probes above it. Auto PA refines in 0.0025 and 0.0005 steps around the best first candidate. If a new material’s best PA sits at the edge of its first candidates, set a measured centre in [materials.py](../K2-Stock-KAMP-F021/stock-pa-adapter/materials.py). Adaptive PA already takes its fan, bed and chamber settings from the presets and searches 0.0100–0.1500, so it needs nothing per material. The first PLA Adaptive PA run (SUNLU PLA, 1D, 0.4 mm nozzle, 220 °C) found 0.045 for both walls at 20–22 mm³/s and 5,000 mm/s², 0.047–0.055 for solid infill and gap fill at 25 mm³/s and 12,000 mm/s², 0.0575 for sparse infill at 22 mm³/s and 12,000 mm/s², and 0.072 for the slowed outer wall at 10 mm³/s. The wall values sit inside the PLA Auto PA candidates, so the estimate stays.

If the companion is stopped, launch again with the same arguments and `-CompanionOnly`, then use **Refresh presets and slots** in Orca. The launcher stores new reports under `%LOCALAPPDATA%\K2AutoPA\reports`. [Plugin](../K2-Orca-CFS/k2_calibration_plugin.py) · [Companion](../K2-Stock-KAMP-F021/stock-pa-adapter/orca_auto_pa.py)

## Auto PA targets and scoring

- **Standalone Auto PA** calculates one target from the active process preset’s outer-wall speed, outer-wall width, and layer height at a **1.00** flow ratio. The selected filament’s Max volumetric speed caps the target and supplies it when Orca sets outer-wall speed automatically. For example, a 0.42 mm outer wall at 200 mm/s with a 0.20 mm layer yields **15.08 mm³/s** before the filament cap.
- Standalone scoring uses the worse of the median speedup and slowdown pressure errors across two usable repeats. The lower PA wins when this score is within **0.005** of the best score or within the measured repeat variation, whichever is larger.
- Auto PA sweeps in **0.0050** steps, then check the leader’s neighbors at **±0.0025** and **±0.0005**.

The continuous pressure reader timestamps samples on the MCU motion clock. When any calibration ends, the companion retracts while the nozzle is still hot (Adaptive PA has already retracted over its tower), restores the previous PA and motion settings, shuts off the hotend, parks clear of the purge chute, and checks the stock pressure reader. [Scoring code](../K2-Stock-KAMP-F021/stock-pa-adapter/run_direct_pa_refinement.py) · [Printer-side reader](../K2-Stock-KAMP-F021/stock-pa-adapter/k2_stock_pa_direct.py)

### Earlier two-flow PA reference runs

Flow peaks are in mm³/s. Score pairs list **speedup / slowdown**, with lower scores better. Each linked JSON keeps all candidate scores and raw stroke filenames.

| Date and run | Lower / higher | Selected PA | Lower scores | Higher scores |
| --- | ---: | ---: | --- | --- |
| Nov 18, PETG 1A at 240 °C, [earlier preset ceiling](../K2-Stock-KAMP-F021/stock-pa-adapter/petg_a_short220133_direct_summary.json) | 15.08 / 24.00 | 0.0675 | 0.0417 / 0.0503 | 0.0619 / 0.0770 |
| Nov 20, ABS 1D at 280 °C, [earlier preset ceiling](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_d_short090616_direct_summary.json) | 15.08 / 32.00 | 0.0400 | 0.0374 / 0.0630 | 0.0778 / 0.0805 |
| Nov 20, ABS 1D at 280 °C, [outer and inner walls](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_d_short102547_direct_summary.json) | 15.08 / 24.42 | 0.0450 | 0.0582 / 0.0598 | 0.0683 / 0.0793 |
| Nov 20, ABS 1C at 280 °C, [combined run with measured cutoff](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_c_short104326_direct_summary.json) | 15.08 / 35.00 | 0.0500 | 0.0460 / 0.0425 | 0.1188 / 0.1250 |
| Nov 20, 0.6 mm ABS 1D at 280 °C, [both walls capped by the filament preset](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_d_short164524_direct_summary.json) | 18.00 / 18.00 | 0.0420 | 0.0865 / 0.0851 | 0.1066 / 0.0900 |

The 0.6 mm run used all three refinement stages, down to **0.0005**. Its two bands used different transition sizes at the same capped peak flow.

## Chute Adaptive PA

**Adaptive PA measures in** sets where Auto Adaptive PA and Max Flow then Auto Adaptive PA measure. **Purge chute** is the default. It takes the same feature loops from the active process preset as the tower, but measures in the purge chute, with no bed heating and no printing.

- **Acceleration is left out.** A chute ramp test on PETG (slot 1B, 240 °C, 0.4 mm nozzle) slowed the flow ramp to match 1,000, 5,000 and 12,000 mm/s² lines and compared it with the instant stroke. At 20 mm³/s the best PA stayed at 0.061–0.066 at every ramp except 1,000 mm/s², whose curve was flat from 0.065 to 0.085. At 12 mm³/s it rose to 0.075–0.085+ with no ramp trend. The chute PA follows the flow, not the acceleration. The test is [run_chute_ramp_test.py](../K2-Stock-KAMP-F021/stock-pa-adapter/run_chute_ramp_test.py).
- **One search per flow.** Loop flows within 2.5 mm³/s share one search at their mean flow. Flows are raised to at least 6 mm³/s, which still gives a scorable pressure step, and capped at the slot’s Auto PA peak limit. Each search uses the normal chute stroke (slow → peak → slow at 55 %) and the tower’s search steps. It starts at the preset PA, then tests ±0.005 and ±0.010 and widens in 0.005 steps while the best value sits at the edge. It refines at ±0.0025 and ±0.0005 and keeps to 0.0100–0.1500. Every candidate is stroked twice, and the stock nozzle wipe runs after every second stroke.
- **Every loop at a flow takes that flow’s PA.** The Orca model rows are written exactly as for the tower (PA, the loop’s own flow, its acceleration), so Orca still has two flows per acceleration. The result lists the chute flow behind each row.
- **Repeatability.** Chute results for one condition varied by about ±0.006 between days (0.053 and 0.065 at 20 mm³/s), which is larger than any acceleration effect found.

The report is saved as `<material>_<slot>_short<time>_chute_adaptive_summary.json`. [Runner](../K2-Stock-KAMP-F021/stock-pa-adapter/run_chute_adaptive_pa.py)

## Printed Adaptive PA

Choose **Auto Adaptive PA** in **Auto Calibrations**. Every tower layer prints one loop per print feature, each at the speed, flow, acceleration and corner speed your process preset uses for that feature. Flows are capped at the filament's maximum volumetric speed, and accelerations at the printer's limit and 12,000 mm/s².

| Loop, from the outside in | Settings it uses |
| --- | --- |
| Outer wall (outer face) | Outer-wall speed, width, acceleration and jerk |
| Inner wall | Inner-wall speed, width, acceleration and jerk |
| Internal solid infill | Internal solid infill speed, width and acceleration, infill jerk |
| Sparse infill | Sparse infill speed, width and acceleration, infill jerk |
| Gap fill | Gap fill speed at the normal line width, default acceleration and jerk; only when its acceleration would otherwise have a single flow |
| Slowed outer wall (inner face) | Small-perimeter speed, at the outer wall's width, acceleration and jerk |

Orca's Adaptive PA model fits PA against flow separately for each acceleration and ignores an acceleration that has only one flow. Outside the measured range it holds the nearest measured value rather than extrapolating. The plugin therefore leaves out a feature pair whose acceleration would have a single flow, and tells you before the run. When the filament's maximum volumetric speed caps sparse and solid infill to the same flow, only sparse infill is kept, and gap fill supplies the second flow at the default acceleration. Gap fill is added only in that case: when its acceleration already has two flows, it would repeat a measured condition (the first PLA run measured gap fill and solid infill at the same 25 mm³/s and 12,000 mm/s²), so it is left out. The slowed outer wall is left out when the small-perimeter speed is not below the outer-wall speed.

The tower also follows the rest of the print profile:

- **Retraction:** the printer's retraction length, speed, deretraction speed and extra restart length, unless the filament overrides them.
- **Travel:** z-hop height (as a plain lift), wipe distance and the share retracted before the wipe, plus travel speed and acceleration.
- **Motion:** the accel-to-decel factor.
- **Flow:** the filament and process flow ratios.
- **Wall order:** taken from the process.
- **Temperatures:** the bed switches to the other-layers temperature after the first layer.
- **Fans:** the part fan follows the filament's cooling settings for the tower's layer time, and the auxiliary fan uses the filament's value.
- **Not applied:** layer-cooling slowdown, which would print these short layers below the real feature speeds.

**Max Flow, then Auto Adaptive PA** first runs Auto Max Flow in the purge chute, then prints the tower with every loop flow capped at the measured cutoff. Without a verified cutoff, or when capping leaves both walls at one flow, the tower step is skipped and the Max Flow result stays available.

The tower uses the footprint of Orca’s **PA Tower**, including its rear seam, diagonal sides, and sharp tip, scaled up when longer straights are needed.

- **First layer:** one priming skirt 2 mm outside a 10 mm attached brim, then every tower loop, at 20 mm/s, 500 mm/s² and zero PA, with the fans off. It takes about 6 minutes on the 70 mm footprint.
- **Base layers:** three unscored layers follow at 30, 45 and 60 mm/s with 1,000, 1,500 and 2,000 mm/s², never above the loop settings.
- **Prime wall:** a U-shaped wall, two lines thick, 6 mm wide and 15 mm deep, hangs from the rear of the tower 5 mm right of the seam. Its open end joins the innermost loop printed in that layer, so the tower walls hold it up instead of it standing alone. The nozzle parks over its far corner, so ooze lands there.
- **Each scored layer:**
  1. It prints one prime-wall layer.
  2. One printer command starts the pressure capture with the nozzle still over the prime wall, which gives the pressure baseline.
  3. The command retracts, lifts, travels, unretracts and prints the layer's loops back to back in slicer order. Each loop switches to its own acceleration and corner speed.
  4. It then wipes, retracts and returns to the prime wall.
  5. The capture file saves, and the next candidate is chosen, with the nozzle over the prime wall.
- **End of run:** the nozzle lifts 20 mm and parks at X130 Y250, behind the tower. [Orca PA Tower source](https://github.com/OrcaSlicer/OrcaSlicer/blob/main/src/slic3r/GUI/Plater.cpp#L16205-L16232)

Adaptive PA starts the same way as a print of the selected filament. It defines the tower, brim and skirt as the only KAMP object, then runs the printer’s `START_PRINT` with the line Orca’s K2 start G-code would send: `START_PRINT EXTRUDER_TEMP=<test temperature> BED_TEMP=<first-layer bed> MATERIAL=<type>`, plus `CHAMBER_TEMP` and `CHAMBER_MIN` when the filament enables chamber control. Heating, the per-material bed soak, the chamber wait, homing, the adaptive mesh and the nozzle wipes therefore follow the printer macro, so a change there applies to prints and calibration alike. The test then checks that the mesh covers the skirt. Cancel takes effect when `START_PRINT` finishes. Closing the Auto Calibrations window leaves any calibration running; reopen it from Orca to follow, cancel or apply the result. The run report records the `START_PRINT` line, the print settings used, first-layer settings, mesh bounds, and probe counts. Cleanup skips `END_PRINT`, which would unload the CFS filament, but returns the fans, Z stepper mode, square-corner velocity and chamber target that `START_PRINT` changed.

Each scored layer prints one candidate PA. Each loop of the layer is scored over its own part of the capture: steady and peak flow, corner flow, and separate pressure errors entering and leaving the corners.

Every loop runs its own search:

- **Start:** the filament's PA ±0.005 and ±0.010.
- **Widening:** while its best PA sits at the edge of what was tested, the search widens outward in 0.005 steps.
- **Refining:** it then refines at **0.0025** and **0.0005**.
- **Winning PA:** it needs two usable traces and measured candidates on either side.
- **Limits:** the search never leaves **0.010–0.150**. When the best score ties or beats the rest at a limit, the loop uses that limit and is marked as capped, and the result window shows a notice.
- **Progress:** while it runs, the status line lists every loop with its current best PA and whether it is still searching or done.
- **Finished loops:** a loop that has finished is no longer printed, and its place is freed. On each scored layer the loops being measured move out to the outermost free places, in tower order, so the outer face is always a measured loop. When fewer than two loops are measured, the outer wall (or the inner wall) prints unscored as a support loop inside them, so every layer has at least two loops. Each capture records the inset it printed at.

When the outer and inner walls both have a PA, **Apply to filament preset** writes one Adaptive PA model row per measured loop, using each feature's flow as Orca computes it, before the flow ratio. The fixed PA remains the fallback. Save the preset in Orca and re-slice to use it. Standalone Auto PA also runs on a preset with an Adaptive PA model and updates only that fixed fallback.

### Adaptive PA reference run

Nov 26, 0.6 mm ABS 1C at 250 °C, bed 100 °C, chamber 55 °C (minimum 50), 0.42 mm layers, 70 mm tower with 20 mm brim, started through `START_PRINT`. All four points bracketed; 18 captures each. [Summary JSON](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_c_short163754_adaptive_summary.json)

| Wall | Flow (mm³/s) | Acceleration (mm/s²) | Selected PA | Speedup / slowdown score |
| --- | ---: | ---: | ---: | --- |
| Outer | 22.25 | 2,500 | 0.0490 | 0.0638 / 0.0637 |
| Inner | 33.38 | 2,500 | 0.0375 | 0.0924 / 0.0794 |
| Outer | 22.25 | 5,000 | 0.0490 | 0.0905 / 0.1069 |
| Inner | 33.38 | 5,000 | 0.0415 | 0.0761 / 0.0742 |

Mesh 71.4–188.6 × 62.0–188.6 mm, 9 × 9 probes. Compare these values with the printed corners before relying on the model.

### TODO: confirm tower PA against a printed part

Tower and chute results disagree on the outer wall. ABS 1C at 250 °C: chute 0.037 (twice), tower 0.047–0.052. PETG 1C at 240 °C: chute 0.052, tower 0.077–0.079 once the search could reach higher values. The tower values were the working reference. A PETG limón Cali Dragon print then showed better seams at the chute value, which led to Chute Adaptive PA (above); corners are still to be compared. To confirm them, print the same outer walls with the bowl profile at the chute value and at the tower value, and compare corners and seams.

### TODO: try a simpler tower shape

Check whether a simpler shape measures Adaptive PA as well as the current outline based on Orca's PA Tower: for example an L, or a single straight line, with layers stacked on top of each other. A simpler shape could use less plastic and time. Things to check:

- Each straight still has to reach full speed and hold it long enough to score.
- The corners would change. The current outline has 90° and 135° corners, and the score depends on them.
- A single line or an L stands less securely than a closed outline.
- Confirm against a run on the current shape before switching.

## Auto Max Flow

The companion extrudes into the purge chute at the stock purge position and runs the stock nozzle wipe between probes. It starts at **15 mm³/s**, estimates the current crossing, and checks adjacent **1 mm³/s** steps. Each step is **16 seconds** with an eight-second measurement window after settling. It reuses measured steps and stops after at most eight probes. If current stays below cutoff and probes are running out, it reserves the last two for the top adjacent pair.

The recommendation is the measured upper step with median absolute servo current **≥1.0**, paired with a measured step **1 mm³/s lower** at **<1.0**. The search can check one additional lower step for a transient dip. It requires valid current and motion readings. The probe ceilings are **40 mm³/s for 0.4 mm ABS**, **48 for 0.6 mm ABS**, **29 for PETG in A/B/D**, and **30 for PETG in C**. The 0.6 mm ABS search uses its measured current rise from 15 to 39 mm³/s for the initial estimate and makes a second estimate near 39 when needed. The higher ceiling awaits a hardware run. The result is a free-air motor-load boundary. A printed tower provides an independent print-quality limit. [Search code](../K2-Stock-KAMP-F021/stock-pa-adapter/run_max_flow.py) · [Orca flow tower](https://github.com/OrcaSlicer/OrcaSlicer_WIKI/blob/main/calibration/volumetric_speed_calib.md)

### Max Flow reference runs

| Run | Flow steps below → at cutoff (mm³/s) | Median absolute current | Printed reference |
| --- | ---: | ---: | --- |
| Nov 19, ABS 1D at 280 °C, [adaptive](../K2-Stock-KAMP-F021/stock-pa-adapter/maxflow_da37b97ce73c_summary.json) | 31 → 32 | 0.891 → 1.047 | 31 mm³/s, [continuous map](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_d_map_120912_summary.json) |
| Nov 19, ABS 1C at 280 °C, [adaptive](../K2-Stock-KAMP-F021/stock-pa-adapter/maxflow_0f9db75bec5e_summary.json) | 32 → 33 | 0.896 → 1.022 | Pending |
| Nov 20, ABS 1C at 280 °C, [combined run](../K2-Stock-KAMP-F021/stock-pa-adapter/maxflow_a854b076e249_summary.json) | 34 → 35 | 0.972 → 1.054 | Pending |
| Nov 20, 0.6 mm ABS 1D at 280 °C, [first run](../K2-Stock-KAMP-F021/stock-pa-adapter/maxflow_146b2e3b1aa5_summary.json) | 15 and 33–39 tested | 0.248 at 15, 0.788 at 39 | No cutoff in the sampled range |
| Nov 19, PETG 1A at 240 °C, [16-second continuous sweep](../K2-Stock-KAMP-F021/stock-pa-adapter/petg_a_map16_144546_summary.json) | 21 → 22 | 0.967 → 1.016 | 24 mm³/s |

## Restore the adapter

Back up the current stock config and files. Copy `k2_stock_pa_capture.py`, `k2_stock_pa_direct.py`, `k2_stock_pa_zip.py`, and `adaptive_pa_motion.py` from the [adapter directory](../K2-Stock-KAMP-F021/stock-pa-adapter/) to `/usr/share/klipper/klippy/extras/`. Merge the `[k2_stock_pa_capture]` section from the [saved adapter config](../K2-Stock-KAMP-F021/stock-pa-adapter/printer.with-timestamp-adapter.cfg) into the new stock config. Restart while idle and confirm `STOCK_PA_CAPTURE`, `STOCK_PA_DIRECT_PA_STROKE`, `STOCK_PA_DIRECT_CURRENT_FLOW`, and `STOCK_PA_DIRECT_PRINT_WALL` are registered before opening Orca. Keep the linked JSON reports and raw captures for comparisons.
