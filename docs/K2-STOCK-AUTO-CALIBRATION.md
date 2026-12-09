# Auto PA, Adaptive PA, and Auto Max Flow on stock K2 firmware

[Stock setup and recovery](K2-STOCK-FIRMWARE-KAMP-AUTO-PA.md) · [Chamber heater](K2-DIY-CHAMBER-HEATER.md)

## Run a calibration in Orca

1. [Install the Orca plugin](../README.md#set-up-the-orca-plugin) and select the K2's printer preset in Orca.
2. Press **Space** and open **Auto Calibrations**. The list shows saved user filament presets that Orca marks compatible with the active printer and nozzle. After changing the nozzle in Orca, use **Refresh presets and spools** and choose a preset and its matching spool: a CFS slot or the [external spool](#external-spool). Keep the purge chute clear and supervise the calibration. Every calibration runs in the purge chute, so the plate can stay as it is.
3. Review the result and choose **Apply to filament preset**. If Orca requests it, assign that preset to the plate first. Save it in Orca to retain the result and re-slice to use it.

Auto Calibrations reads the active Orca printer preset and requires the K2 to report the same nozzle diameter. It accepts **0.4 mm** and **0.6 mm** with CFS unit 1 or the external spool. Reports record the diameter used. The companion uses the stock CFS load, wipe, and purge routines. After a reboot or Klipper restart, the first stock homing often reports `key22`: the sensorless Y homing finds the stop at full speed, then misses the slower second touch. The companion retries `G28` once in that case. If homing still fails, home from the touchscreen.

### External spool

Load the external spool by hand from the K2 screen, then refresh in Orca. It appears as **External spool** next to the CFS slots, with the type and colour set on the K2. That type is only a label, so the spool works with any filament preset: the preset sets the temperature and material, and the confirmation warns when the K2's label differs. The companion never loads or unloads it: it heats, wipes and extrudes from what is already loaded, with or without a CFS connected.

The K2 reports no "external spool loaded" flag. The companion takes it as loaded when the nozzle sensor sees filament, no CFS slot is feeding, and the material the K2 recorded as left in the nozzle is the external spool's, or no CFS slot's. The stock load from the K2 screen records that, and the label can be corrected afterwards.

While the external spool is loaded, the CFS slots are greyed out: the stock recovery for a strand the CFS does not know would cut it and rewind it into the CFS. Unload the external spool from the K2 screen first.

### Materials

All three calibrations accept any material in the K2’s CFS material list: PLA, PLA-CF, PLA-GF, PETG, PETG-CF, PETG-GF, PET, PET-CF, ABS, ABS-CF, ABS-GF, ABS-FR, ASA, PA, PA-CF, PC-CF, PP, PVA, BVOH and TPU (Creality does not support TPU in the CFS, so it is only listed). The CFS reports each spool as a material code (`0` plus the id in Creality’s `material_database.json`). The companion maps the code to its type, and the slot list shows only slots whose type equals the filament preset’s **Filament type**. If no slot matches, the dialog shows the type each slot reports. The nozzle temperature always comes from the filament preset and must lie inside its range.

Only the Max Flow probe ceiling depends on the material. **PETG** and **ABS** are measured on this K2; blends (for example PETG-GF or ABS-FR) use their base material, and the rest use the hardware ceiling:

| Auto Max Flow highest probe | PETG | ABS | Others |
|---|---|---|---|
| 0.4 / 0.6 mm nozzle | 29 / 29 mm³/s (+1 in slot C) | 40 / 48 mm³/s | 40 / 48 mm³/s |

The Max Flow search still stops at the material’s own current cutoff, so the higher ceiling only allows more probes above it. The same ceiling caps the chute flows of Auto PA and Adaptive PA. Both PA calibrations start at the filament preset’s PA and search 0.0100–0.1500, so they need nothing per material.

The plugin starts its companion when it is needed; **Refresh presets and spools** starts it again if it stopped. Its logs are `helper.log` and `helper-errors.log` in `%LOCALAPPDATA%\K2AutoPA`. It stores new reports under `%LOCALAPPDATA%\K2AutoPA\reports`, one `<material>_<slot>_<time>_<calibration>_summary.json` per run. The printer writes each capture to its config folder; the companion deletes it there once the copy is saved on the PC. Companions before December 4, 2026 left them on the printer: [`python clean_printer_captures.py --printer <ip>`](../K2-Stock-KAMP-F021/stock-pa-adapter/clean_printer_captures.py) copies any missing ones to `reports\printer-captures`, and the same command with `--delete` then removes them from the printer. [Plugin](../K2-Orca-CFS/k2_calibration_plugin.py) · [Companion](../K2-Stock-KAMP-F021/stock-pa-adapter/orca_auto_pa.py)

## Auto PA

- **Target.** Auto PA calculates one flow from the active process preset’s outer-wall speed, outer-wall width, and layer height at a **1.00** flow ratio. The selected filament’s Max volumetric speed caps it and supplies it when Orca sets outer-wall speed automatically. For example, a 0.42 mm outer wall at 200 mm/s with a 0.20 mm layer yields **15.08 mm³/s** before the filament cap. Flows below 6 mm³/s are measured at 6.
- **Search.** Auto PA is one chute search at that flow, the same search Adaptive PA runs per flow (below). It starts at the filament preset’s PA, tests ±0.005 and ±0.010, widens in 0.005 steps while the best value sits at the edge, then refines at ±0.0025 and ±0.0005.
- **Scoring.** Each stroke scores the speedup and slowdown edges: the pressure’s RMS distance from its new plateau over 0.4 s, as a fraction of the step. A candidate’s score is the worse of its two median edge scores across two repeats. The lower PA wins when its score is within **0.005** of the best or within the measured repeat variation, whichever is larger. A result needs a better-scored candidate on each side, or the best score at the 0.1500 limit.

The continuous pressure reader timestamps samples on the MCU motion clock. [Search](../K2-Stock-KAMP-F021/stock-pa-adapter/chute_pa.py) · [Scoring](../K2-Stock-KAMP-F021/stock-pa-adapter/scoring.py) · [Printer-side reader](../K2-Stock-KAMP-F021/stock-pa-adapter/k2_stock_pa_direct.py)

Every calibration shares one setup and cleanup ([session.py](../K2-Stock-KAMP-F021/stock-pa-adapter/session.py)). Before heating, it checks that the K2 is idle with the heaters off, the nozzle size, the adapter version, the spool, and that every planned stroke fits the printer’s extrusion limits. Afterwards it retracts while the nozzle is still hot, shuts off the hotend, restores the previous PA, smooth time and motion limits and checks them, parks clear of the purge chute, and checks the stock pressure reader.

### Earlier two-flow PA reference runs

Until December 2026, Auto PA searched a fixed window of five candidates around a per-material centre, at two flows. The last commit with that search is `bd9c07f`.

Flow peaks are in mm³/s. Score pairs list **speedup / slowdown**, with lower scores better. Each linked JSON keeps all candidate scores and raw stroke filenames.

| Date and run | Lower / higher | Selected PA | Lower scores | Higher scores |
| --- | ---: | ---: | --- | --- |
| Nov 18, PETG 1A at 240 °C, [earlier preset ceiling](../K2-Stock-KAMP-F021/stock-pa-adapter/petg_a_short220133_direct_summary.json) | 15.08 / 24.00 | 0.0675 | 0.0417 / 0.0503 | 0.0619 / 0.0770 |
| Nov 20, ABS 1D at 280 °C, [earlier preset ceiling](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_d_short090616_direct_summary.json) | 15.08 / 32.00 | 0.0400 | 0.0374 / 0.0630 | 0.0778 / 0.0805 |
| Nov 20, ABS 1D at 280 °C, [outer and inner walls](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_d_short102547_direct_summary.json) | 15.08 / 24.42 | 0.0450 | 0.0582 / 0.0598 | 0.0683 / 0.0793 |
| Nov 20, ABS 1C at 280 °C, [combined run with measured cutoff](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_c_short104326_direct_summary.json) | 15.08 / 35.00 | 0.0500 | 0.0460 / 0.0425 | 0.1188 / 0.1250 |
| Nov 20, 0.6 mm ABS 1D at 280 °C, [both walls capped by the filament preset](../K2-Stock-KAMP-F021/stock-pa-adapter/abs_d_short164524_direct_summary.json) | 18.00 / 18.00 | 0.0420 | 0.0865 / 0.0851 | 0.1066 / 0.0900 |

The 0.6 mm run used all three refinement stages, down to **0.0005**. Its two bands used different transition sizes at the same capped peak flow.

## Adaptive PA

**Auto Adaptive PA** and **Max Flow, then Auto Adaptive PA** take the real flow, speed and acceleration of each feature from the active process preset: outer and inner wall, slowed outer wall (small-perimeter speed), sparse and internal solid infill, and gap fill only when an acceleration would otherwise have a single flow. Orca ignores an acceleration with a single flow, so a feature pair is left out when its two flows match, and the dialog says so before the run. Everything is measured in the purge chute, with no bed heating and no printing.

- **Acceleration is left out.** A chute ramp test on PETG (slot 1B, 240 °C, 0.4 mm nozzle) slowed the flow ramp to match 1,000, 5,000 and 12,000 mm/s² lines and compared it with the instant stroke. At 20 mm³/s the best PA stayed at 0.061–0.066 at every ramp except 1,000 mm/s², whose curve was flat from 0.065 to 0.085. At 12 mm³/s it rose to 0.075–0.085+ with no ramp trend. The chute PA follows the flow, not the acceleration. The test is [run_chute_ramp_test.py](../K2-Stock-KAMP-F021/stock-pa-adapter/run_chute_ramp_test.py).
- **One search per flow.** Loop flows within 2.5 mm³/s share one search at their mean flow. Flows are raised to at least 6 mm³/s, which still gives a scorable pressure step, and capped at the slot’s Max Flow probe ceiling. Each search uses the normal chute stroke (slow → peak → slow at 55 %). It starts at the preset PA, then tests ±0.005 and ±0.010 and widens in 0.005 steps while the best value sits at the edge. It refines at ±0.0025 and ±0.0005 and keeps to 0.0100–0.1500. Every candidate is stroked twice, and the stock nozzle wipe runs after every second stroke.
- **Every loop at a flow takes that flow’s PA.** The Orca model rows are PA, the loop’s own flow and its acceleration, so Orca still has two flows per acceleration. The result lists the chute flow behind each row.
- **Repeatability.** Chute results for one condition varied by about ±0.006 between days (0.053 and 0.065 at 20 mm³/s), which is larger than any acceleration effect found.

The report keeps every search with its candidate scores and stroke files. [Calibrations](../K2-Stock-KAMP-F021/stock-pa-adapter/calibrations.py) · [Search](../K2-Stock-KAMP-F021/stock-pa-adapter/chute_pa.py)

### Removed: printed-tower Adaptive PA

Adaptive PA used to print a tower of real-feature loops and score pressure through its corners. Its outer-wall values ran about 0.01–0.025 higher than the chute (PETG 0.077 against 0.052–0.065), and a PETG Cali Dragon printed with chute values had better seams and corners. The tower code (`run_adaptive_pa.py`, `adaptive_pa_motion.py`, `STOCK_PA_DIRECT_PRINT_WALL`) was removed. The last commit with it is `60261ab`.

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

## Install or update the printer adapter

The printer adapter is the three `k2_stock_pa_*.py` extras in the [adapter directory](../K2-Stock-KAMP-F021/stock-pa-adapter/). Copy them and [install_adapter.py](../K2-Stock-KAMP-F021/stock-pa-adapter/install_adapter.py) from the same repository version to a folder on the printer, then run it over SSH:

```sh
python3 /mnt/UDISK/k2-pa-adapter/install_adapter.py
```

The installer changes nothing unless the printer is idle with every heater target at zero, the copied files are a released version, and each installed file is missing, already current or a released version. It then:

- backs up what it replaces to `/mnt/UDISK/k2-before-pa-adapter-<time>`,
- installs the extras and compiles them with Klipper's Python,
- adds `[k2_stock_pa_capture]` to `printer.cfg` before the `SAVE_CONFIG` block when it is missing,
- removes `adaptive_pa_motion.py`, the module of the removed printed-tower Adaptive PA.

Power-cycle the printer while idle afterwards: a Klipper `RESTART` keeps the old Python code loaded. Moonraker then reports `adapter_version` in the `k2_stock_pa_capture` object. The companion refuses every calibration with another version than its own, and Orca shows the mismatch when it reads the slots. To roll back, copy the backed-up files over the installed ones and power-cycle again.

### Firmware check

The extras use private Klipper and Creality internals, so they were tested on one stock firmware: **1.1.8.3**. They read the running version with `fw_printenv version` and report it as `firmware` and `firmware_tested`. On any other firmware, `STOCK_PA_DIRECT_STROKE` and `STOCK_PA_DIRECT_CURRENT_FLOW` refuse to extrude and the companion explains why. The read-only self-tests still run: if `STOCK_PA_DIRECT_TEST` and `STOCK_PA_DIRECT_MOTOR_TEST` both pass on the new firmware, allow it in `printer.cfg` and power-cycle:

```ini
[k2_stock_pa_capture]
allow_firmware: 1.1.8.9
```

**1.1.8.9** passed both self-tests on Dec 9, 2026 and runs with this setting. Its Klipper Python files are the same as 1.1.8.3's. `STOCK_PA_DIRECT_TEST` failed once right after boot on its 40–250 ms timing check for the stock pressure read, then passed three times, so repeat a single failure before judging a release.
