# Stock firmware and local changes on the K2 Combo

**November 21, 2026.** This base K2 Combo runs the Creality F021 stock stack with the stock extruder and CFS. It now uses a 0.4 mm nozzle; the November print reviews below used a 0.6 mm nozzle. The overlay targets firmware **1.1.8.3**. Since Dec 9, 2026, the printer runs **1.1.8.9** with the same files ([update notes](#official-updates-and-restoration)). Both report the Klipper build `09faed31-dirty`.

## Current setup

| Area | What is installed or verified |
| --- | --- |
| Bed mesh | KAMP-K2 adaptive meshing in `START_PRINT` and a **16×16** full-bed grid over **X/Y 5–255 mm**. The stock purge stays in use. A previous 5×5 mm test job used a 3×3 mesh. |
| Print upload and CFS | Orca uses the **CrealityPrint** host at the printer’s LAN address. The stock service handles CFS slot mapping, cut, load, and unload. The [stock CFS record](K2-stock-CFS-behavior.md) has the popup and motion traces. |
| Device UI | Orca’s **Device UI** field points to Fluidd on port **4408**. The calibration companion connects to Moonraker on port **7125**. |
| Orca Auto Calibrations | Official OrcaSlicer with the **K2 Calibration** plugin. The live printer exposes the pressure capture, PA stroke, and servo current commands. [Controls, algorithms, and run comparisons](K2-STOCK-AUTO-CALIBRATION.md) |
| Hotend PID | Retuned with `PID_CALIBRATE`; the stock values swung the nozzle about ±2 °C while printing. [Values and how to retune](#hotend-pid) |
| Chamber heater | Stock Klipper controls a separate 50 W heater through `FAN_AC`. The heater check requires **0.10 °C in 240 seconds** while more than **8 °C** below target. [Wiring, controls, test results, and USB expansion](K2-DIY-CHAMBER-HEATER.md) |

KAMP needs Orca’s object definitions before `START_PRINT` so it can size the mesh to the job. The [16×16 config](../K2-Stock-KAMP-F021/printer.16x16.cfg) records the grid settings. The KAMP archive starts at 11×11. After restoring it, verify the live bounds before applying the 16×16 setting. [KAMP-K2 implementation](https://github.com/grant0013/KAMP-K2/blob/ef8fd5d/docs/how-it-works.md)

## Startup heating and bed soak

Before KAMP probes, `START_PRINT` reasserts the bed target and the **140 °C** probing nozzle target, then waits for both. This also runs when Creality has already marked preparation complete. With meshing enabled, the bed soak starts after both targets are reached. Orca passes the starting filament type as `MATERIAL` so the macro can select the soak even when upload metadata is missing. [Startup macro](../K2-Stock-KAMP-F021/overlay/gcode_macro.cfg)

| Material | Timed soak before probing |
| --- | --- |
| PLA | 6 min (360 s) |
| PETG | 8 min (480 s) |
| ABS | None (0 s) |
| ASA | None (0 s) |

The chamber and bed start warming together when the filament requests chamber heating. The macro keeps the bed at its target while waiting for the chamber minimum and during probing. The chamber minimum applies independently of the timed soak. [Orca chamber settings](K2-DIY-CHAMBER-HEATER.md#installed-heater-on-f021)

### Verified ABS startup reference

On November 21, 2026, a read-only review of `Labrador_90cm_part_01_ABS_2h27m_3.gcode` found the same executable commands as `_2.gcode`. Both files use the **0.6 mm** K2 Mod profile and issue this `START_PRINT` command.

```gcode
START_PRINT EXTRUDER_TEMP=280 BED_TEMP=100 MATERIAL=ABS CHAMBER_TEMP=55 CHAMBER_MIN=50
```

1. Heat the bed to **100 °C** and the chamber toward **55 °C**. Start adaptive probing once the bed and nozzle standby temperatures are reached and the chamber reaches **50 °C**. The loaded ABS policy adds zero seconds of soak.
2. After the mesh, heat the nozzle to **280 °C**. `T0` selects the stock CFS slot mapped for the job. The file confirms **280 °C** again, then extrudes two prime lines totaling **30 mm of filament**.
3. Apply **PA 0.045** and start the brim at **Z 0.30 mm**.

The file has no bed or nozzle shutoff during startup or printing. The bed command after layer one repeats **100 °C**. `END_PRINT` shuts down the heaters. The review verified the file and the loaded macro without starting a print. Since the soak is set in Klipper, the same ABS file picks up the new policy without re-slicing.

## Secure SSH access

The K2 ships with a well-known root password, and its Dropbear SSH server accepts it from any device on the LAN. Change it, and use an SSH key for routine access. Run these steps while the printer is idle.

1. **Back up the password file.** Over SSH, copy it somewhere you can restore from: `mkdir -p /mnt/UDISK/k2-before-passwd && cp -p /etc/shadow /mnt/UDISK/k2-before-passwd/ && chmod 600 /mnt/UDISK/k2-before-passwd/shadow`.
2. **Add a key for your PC.** In PowerShell on Windows, `ssh-keygen -t ed25519 -f $env:USERPROFILE\.ssh\k2_ed25519` creates the key pair. Append the contents of `k2_ed25519.pub` to `/etc/dropbear/authorized_keys` on the printer and `chmod 600` the file. The K2's Dropbear reads root's keys from that file, not from `/root/.ssh/authorized_keys`. Test with `ssh -i $env:USERPROFILE\.ssh\k2_ed25519 -o BatchMode=yes root@<printer> echo ok`.
3. **Change the password.** Run `ssh -t -i $env:USERPROFILE\.ssh\k2_ed25519 root@<printer> passwd` and type a new, long password twice. The key keeps working, so a typo cannot lock you out. `logread` shows `password for root changed by root`.
4. **Check both logins.** `ssh -o PubkeyAuthentication=no root@<printer> exit` must accept the new password, and the key test from step 2 must still print `ok`.

To undo, copy the saved `shadow` back to `/etc/shadow`. To remove the key, delete its line from `/etc/dropbear/authorized_keys`. The 1.1.8.9 update kept both, because they live in the writable system layer. A factory reset may not, so repeat these checks after either.

## Official updates and restoration

What an update does, as seen going from 1.1.8.3 to **1.1.8.9** on Dec 9, 2026:

- **The new release goes to the other system partition.** The K2 has two (`rootfsA`, `rootfsB`), so the previous release stays on the one it left.
- **Changes to system files stay.** They live in a writable layer (`/overlay/upper`) that updates don't clear: the Klipper extras, the patched `display-server` and `webcam.py`, the go2rtc start script, the SSH key and the root password. They hide the new release's files of the same name, so a release that changes `display-server` or `webcam.py` needs them patched again.
- **The first boot empties the config folder.** Creality's `master-server` kept `printer.cfg`, replaced `gcode_macro.cfg` with the stock file, and deleted everything else it hadn't shipped: `KAMP/`, the chamber include, backups and the `printer-*.cfg` autosaves. Klipper then stopped on the missing KAMP include. Later boots don't repeat this.
- **Klipper's start script can replace `printer.cfg`.** It does so when the `Version:` line at the top differs from the release's default, keeping only the `SAVE_CONFIG` block and saving the old file as `printer.cfg.1`. 1.1.8.9 kept `v1.1.260206`, so `printer.cfg` stayed.

1.1.8.9 changed `master-server`, `app-server`, `web-server`, the camera tool, the CFS firmware files, three Klipper C helpers for the CFS link, the Wi-Fi driver and the Klipper start script. No Klipper Python file changed, and neither did `display-server`, `webcam.py`, or the stock `printer.cfg` and `gcode_macro.cfg`. Everything here works on it after the steps below.

1. **Back up off the printer.** Copy the config folder, the changed files in `/overlay/upper`, `/mnt/UDISK/go2rtc`, the slicer presets and the calibration reports. Record the printer and CFS versions.
2. **Unplug the chamber heater's AC supply** if it is installed. If `printer.cfg` is replaced, PA0 becomes the stock board fan again, and `START_PRINT` switches it on for the whole print.
3. **Install the update** from the touchscreen while idle. [Creality update guide](https://www.creality.com/blog/k2-series-cfs-firmware-upgrade-guide)
4. **Compare the two releases.** Mount the partition the printer no longer boots from read-only, for example `mount -t squashfs -o ro /dev/by-name/rootfsA /tmp/rootA`, and compare it with `/rom`. If the Klipper Python files, `display-server` and `webcam.py` are unchanged, the files here apply as they are.
5. **Put the config files back** with hash checks: the overlay `gcode_macro.cfg`, `KAMP/` and `chamber_heater_fan_ac.cfg`. Then power-cycle and check that they are still there and Klipper is ready.
6. **Allow the new release** for the [calibration adapter](K2-STOCK-AUTO-CALIBRATION.md#firmware-check) once its self-tests pass, and power-cycle. The chamber module's early preheat gets its own `allow_firmware` after a print, as in the [chamber guide](K2-DIY-CHAMBER-HEATER.md#installed-heater-on-f021).
7. **Verify one path at a time.** Check the loaded `START_PRINT` soak schedule and confirm the bed wait and any chamber minimum wait come before `BED_MESH_CALIBRATE`. Check a small off-center adaptive mesh, Orca CFS mapping, the camera, the chamber tile on the touchscreen and one calibration result. Check chamber output and shutoff with its AC supply isolated before a powered test.

The [1.1.8.3 KAMP archive](../K2-Stock-KAMP-F021/overlay-f021-1.1.8.3.tar.gz) pins KAMP-K2 to `ef8fd5d87580e4c43f9f09525d46203aa977ecf7` and checks the original file hashes. It matches the [`overlay`](../K2-Stock-KAMP-F021/overlay) folder, including the startup heating, soak and chamber `M141` and exhaust macros (rebuilt Dec 8, 2026, with [exhaust control from the filament profile](#exhaust-fans)). After editing a file under `overlay`, run `python build_overlay.py` to rebuild the archive and `overlay.sha256`. [`test_overlay.py`](../K2-Stock-KAMP-F021/test_overlay.py) fails while they differ. `sh apply.sh` refuses to run unless the printer is idle with the nozzle, bed and chamber targets at zero. Its clean files are at `/mnt/UDISK/k2-stock-kamp-f021-before-overlay`. On that release, `sh apply.sh revert` from the extracted package restores the whole saved `printer.cfg` and `gcode_macro.cfg`. Back up later edits before using it. [KAMP-K2 update and rollback notes](https://github.com/grant0013/KAMP-K2/blob/ef8fd5d/docs/troubleshooting.md#after-a-creality-firmware-update)

## Exhaust fans

The filament profile controls the two rear exhaust fans. In Orca, open the filament's **Cooling** tab and set **Exhaust fan**:

| Setting | Effect on the K2 |
| --- | --- |
| **Activate air filtration** off | The exhaust stays off for the whole print. |
| **During print** | A steady speed for the whole print. 40% is 40% power, and anything from 1% to 20% runs at 20%, the stock minimum. |
| **Complete print** | Runs after the print until the nozzle is below 40 °C, then stops. |

On stock firmware this setting does not work. Orca sends it as `M106 P3`, and the stock `M106` macro knows only fans 0–2, so it changes the part cooling fan instead. The stock `START_PRINT` also switches on a thermostat that runs the exhaust at full speed above a 35 °C chamber and stops it below, with a 0.3 °C margin on each side. The overlay sends `M106 P3` to the exhaust and no longer switches the thermostat on. `CHAMBER_EXHAUST S=<n>` still starts it by hand, and the next `M106 P3` or print start ends it.

- **PLA:** nothing vents the chamber unless the profile does. Activate air filtration for PLA, or print with the lid or door open.
- **Filaments with chamber heating:** leave **During print** at 0%, or the exhaust blows out the heat.
- **After a power-loss resume** the exhaust is off, because the stock resume data does not include fan 3. Set it on the screen if the print needs it.

## Hotend PID

The stock hotend PID values made the nozzle oscillate. Through a 7.5-hour PLA print at 220 °C, it swung between about 218 and 222 °C on a cycle of roughly 10 seconds, with the heater moving between 3% and 88% power. The print showed small colour changes. `PID_CALIBRATE` gave gentler values, which held the nozzle within ±0.5 °C over 150 seconds at both 220 and 240 °C:

| `[extruder]` | `pid_kp` | `pid_ki` | `pid_kd` |
| --- | --- | --- | --- |
| Stock | 30.236 | 3.475 | 65.763 |
| Tuned Dec 9, 2026 | 24.538 | 2.517 | 59.811 |

PLA (220 °C, part fan 100%, side fan 80%) and PETG (240 °C, part fan 40%) gave the same values within 0.2%, so one set covers both. These values are from one printer. Tune your own, because hotends differ.

Creality's `[extruder]` has two PID sets. `pid_kp`, `pid_ki` and `pid_kd` apply up to `high_temp_value` (280 °C), and `pid_kp_high_temp`, `pid_ki_high_temp` and `pid_kd_high_temp` apply above it. The firmware picks the set each time the nozzle target changes. `PID_CALIBRATE` stores its result in the set that matches its target and uses it straight away. To keep separate values for two temperature ranges, set `high_temp_value` between them.

To retune, start with the printer idle:

1. **Set the fans the filament uses**, for example `M106 S255` and `M106 P2 S204` for 100% part fan and 80% side fan.
2. **Run `PID_CALIBRATE HEATER=extruder TARGET=220`** with the filament's printing temperature. It takes 2–3 minutes and prints `pid_Kp=… pid_Ki=… pid_Kd=…` in the console. Then set the nozzle target to 0 and the fans off with `M106 S0` and `M106 P2 S0`.
3. **Copy the three values into `printer.cfg`** under `[extruder]`, after backing it up. Don't use `SAVE_CONFIG`: it restarts Klipper, and on this K2 a restart without a power cycle twice ended in a motor connection error (key798) that only a power cycle cleared. The new values are already active, so no restart is needed.

To check a print, read `klippy.log`. It has a `Stats` line every 3 seconds with `extruder: target=… temp=… pwm=…`. The overlay's `printer.cfg` keeps the stock values, so re-enter yours after running `apply.sh`.

## Camera in Fluidd

The stock firmware no longer serves an MJPEG stream, so Fluidd cannot show the built-in camera on its own. `http://<printer>:8000/` returns an empty page. Creality's WebRTC endpoint `http://<printer>:8000/call/webrtc_local` still works, and [go2rtc](https://github.com/AlexxIT/go2rtc) (1.9.10 or later) converts it into a stream Fluidd can play. go2rtc runs on the printer and starts at boot.

1. **Install go2rtc** in `/mnt/UDISK/go2rtc/`: the `go2rtc_linux_arm` build (ARMv7) and this `go2rtc.yaml`.

   ```yaml
   api:
     listen: ":1984"
     origin: "*"  # Fluidd is served from port 4408, a different origin.
   rtsp:
     listen: ""  # Not needed.
   webrtc:
     listen: ":8555"
   streams:
     k2: webrtc:http://127.0.0.1:8000/call/webrtc_local#format=creality
   ```

2. **Start it at boot** with `/etc/init.d/go2rtc`, then run `/etc/init.d/go2rtc enable` and `/etc/init.d/go2rtc start`:

   ```sh
   #!/bin/sh /etc/rc.common
   START=99
   USE_PROCD=1

   start_service() {
   	procd_open_instance
   	procd_set_param command /mnt/UDISK/go2rtc/go2rtc -config /mnt/UDISK/go2rtc/go2rtc.yaml
   	procd_set_param respawn 3600 10 0
   	procd_close_instance
   }
   ```

   Check the stream at `http://<printer>:1984/stream.html?src=k2`.
3. **Add the camera in Fluidd** under Settings → Cameras: service **WebRTC (go2rtc)**, stream URL `http://<printer>:1984/stream.html?src=k2`. Snapshots need ffmpeg, which the printer does not have, so only the live view works.
4. **Patch Moonraker so Fluidd shows it.** Fluidd 1.30 only shows cameras with `enabled` set, and Creality's Moonraker 1.0.5 drops that field. Add one line at the end of `WebCam.__init__` in `/usr/share/moonraker/components/webcam.py`, after `self.source`:

   ```python
   self.enabled: bool = kwargs.get("enabled", True)
   ```

   Back up the file first. The verified stock file has SHA-256 `8afaf0491fd587e2f9c13b33a58ae7864afbcf18c0bd667133030b840c6dcb8e`; the patched file has `57e21ded5315f37a7d00369d6d20a33930ee4b59c11a52d4b03b18d85de154fd`. Then restart Moonraker while idle (`/etc/init.d/moonraker restart`). This does not restart Klipper.

go2rtc connects to the camera only while someone is watching. With one viewer, go2rtc and the stock camera service add about 7% of the printer's CPU (27% busy without go2rtc, 34% with one viewer, idle printer) and go2rtc uses about 30 MB of memory. The 1.1.8.9 update kept `/etc/init.d/go2rtc`, the Moonraker patch and `/mnt/UDISK/go2rtc`, and the camera worked without changes.

## TODO: Fluidd "docs forbidden" warning

When Fluidd connects, it warns `Access to file docs forbidden by reserved path 'moonraker'`. Moonraker blocks its own install folder, which it works out as two levels above `utils.py`. Creality installed Moonraker directly in `/usr/share/moonraker`, so that comes out as all of `/usr/share`. Fluidd's **docs** (`/usr/share/klipper/docs`) and **config_examples** (`/usr/share/klipper/config`) folders sit inside it and are refused. Printing, configs, G-code files and logs are not affected. A small Moonraker patch could limit the blocked folder to `/usr/share/moonraker`, but it would be another change to redo after every firmware update. Decide whether it is worth it.

## TODO: optical bed sensor (`[z_align]`)

The bed has an optical sensor near the bottom of its travel, set up in the stock `printer.cfg` as Creality's `[z_align]` module.

- **Wiring and limits:** `endstop_pin_z: PA15` on the main MCU. The module supports up to four sensors. The bottom-travel safety limit is `position_max` (270) minus `zmax_safe_pox_diff` (2).
- **Movement:** it lowers the bed at 10 mm/s, rises 10 mm after the first trigger, then probes at 10 mm/s. It filters over 10 trigger readings, makes up to 5 attempts, and allows 10 steps (0.025 mm) of mismatch between sensors.
- **Moonraker:** registers a related `/printer/zdown_force_stop` endpoint.

To document:

- What it does, and when the stock macros, print start or end, and the screen call it.
- Its G-code commands and parameters.
- Whether it levels or squares the Z axes, or only finds the bed's lowest position.
- How repeatable its trigger point is.

Possible extra uses to check:

- A safe-bottom check before long Z moves.
- Measuring Z travel, to catch skipped Z steps after a print.
- A quick check of the bed-to-frame distance after a nozzle or bed change.
- A reference for drift in long calibrations.
