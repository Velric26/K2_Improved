# K2 Improved

Stock-firmware improvements for the **Creality K2 Combo (F021)**, tested against **1.1.8.3** and running on **1.1.8.9** with the same files. The project includes KAMP adaptive meshing, an OrcaSlicer calibration plugin, and an optional chamber heater overlay. Creality’s stock firmware handles printing and the CFS.

- [Stock firmware, mesh, and update recovery](docs/K2-STOCK-FIRMWARE-KAMP-AUTO-PA.md)
- [Orca Auto PA and Auto Max Flow](docs/K2-STOCK-AUTO-CALIBRATION.md)
- [Chamber heater and USB vent expansion](docs/K2-DIY-CHAMBER-HEATER.md)
- [Stock CFS mapping and cutter behavior](docs/K2-stock-CFS-behavior.md)
- [Open-source alternatives (plan B)](docs/K2-OPEN-SOURCE-ALTERNATIVES.md)

## Set up the Orca plugin

Use Windows and official OrcaSlicer with scripting plugin support. Nothing else is needed on the PC: the plugin runs on the Python that comes with Orca.

1. Install the [printer-side calibration adapter](docs/K2-STOCK-AUTO-CALIBRATION.md#install-or-update-the-printer-adapter).
2. Run [`K2-Orca-CFS\Install-K2-Calibration.cmd`](K2-Orca-CFS/Install-K2-Calibration.cmd). Run it again after every update of this repository.
3. Restart Orca, allow the plugin's permissions and activate **K2 Calibration** in the Plugins window.
4. Open **Auto Calibrations** from Speed Dial. The printer address is the one in the connection settings of the active Orca printer preset.

See the [calibration guide](docs/K2-STOCK-AUTO-CALIBRATION.md) for supported spools and how to save results.

The plugin asks for three permissions: to connect to `127.0.0.1`, to use threads, and to run one command, its companion. The companion (`companion.pyz`, next to the plugin) is a hidden process that runs the calibrations through the printer's Moonraker API on port **7125**. The plugin starts it when you open Auto Calibrations, and it stops a few seconds after Orca closes. It is separate from Orca so that a running calibration still turns off the heater and cleans up if Orca closes or crashes.

Versions before 3 ran the companion from a launcher and a logon task. The installer removes that task and its `K2_PRINTER_ADDRESS` variable.

Calibration constants (material codes, flow ceilings and test plans) live only in the companion. The printer adapter checks hardware bounds: the 150–300 °C nozzle range and the live extruder limits. The companion's code, in the adapter folder:

- `orca_auto_pa.py`: the loopback HTTP API the plugin talks to, and the companion's lifetime.
- `calibrations.py`: request checks, the plan Orca shows before a run, and the calibrations.
- `features.py`: the feature flows, worked out from the raw process settings Orca sends.
- `session.py`: the checks before heating and the verified cleanup every calibration shares.
- `chute_pa.py` and `scoring.py`: the PA search in the purge chute and how each stroke is scored.
- `run_max_flow.py` and `flow_model.py`: the Max Flow search and its per-material current model.
- `printer.py`: the Moonraker client and the printer checks and stock moves.
- `k2_stock_pa_*.py` and `install_adapter.py`: the printer extras and their installer, which runs on the printer.

Each part checks one version number:

- **Plugin and companion:** the companion’s `/health` reports its `api` version and a `build` hash of its code. The plugin requires the same API version (`REQUIRES_API`).
- **Companion and printer adapter:** the adapter reports `adapter_version` in its `k2_stock_pa_capture` status. The companion requires the version it was written for (`ADAPTER_VERSION` in `printer.py`), on a [tested firmware](docs/K2-STOCK-AUTO-CALIBRATION.md#firmware-check).
- **Running companion:** the plugin replaces an idle companion whose build or printer differs from its own. A busy one keeps running until its calibration ends.

Raise the matching number when a change needs both sides; the tests fail while the two copies differ.

Auto Max Flow predicts where the extruder current crosses its cutoff with one formula per material, `Iq = a + b0 · (0.4 / nozzle)^n · e^(−k·(T − 250)/10) · flow`. Each finished run updates the fit in `%LOCALAPPDATA%\K2AutoPA\reports\flow_model.json`, which stores running sums rather than points. Without data for a material, the search measures two flows and extrapolates.

To run the tests offline, including the archived-run replay and the packaged companion:

```powershell
python -m unittest discover -s .\K2-Stock-KAMP-F021\stock-pa-adapter
```

```powershell
python -m unittest discover -s .\K2-Orca-CFS
```

## Upstream sources

The KAMP package uses the pinned [KAMP-K2 implementation](https://github.com/grant0013/KAMP-K2/tree/ef8fd5d). Creality-supplied configuration is based on [K2 Series Klipper](https://github.com/CrealityOfficial/K2_Series_Klipper). The pressure support includes a decoder and an offline analysis helper from [K2-OpenKlipper](https://github.com/grant0013/K2-OpenKlipper). The adapted files retain their upstream notices. [GNU GPL v3 text](K2-Stock-KAMP-F021/UPSTREAM-LICENSE.md)
