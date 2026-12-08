"""Loopback companion for Orca's stock K2 extrusion calibrations: the HTTP API on 127.0.0.1.

The calibrations themselves are in calibrations.py.
"""

import argparse
import atexit
import faulthandler
import hashlib
import json
import re
import signal
import sys
import traceback
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from calibrations import SUPPORTED_NOZZLES_MM, check_request, plan, run_job
from materials import CFS_MATERIALS
from printer import EXTERNAL, SLOTS, Moonraker, external_loaded, require_adapter, slot_name
from run_max_flow import probe_ceiling
from session import Cancelled

# Raise when the plugin and companion must change together; the plugin requires the same number.
API_VERSION = 4
MAX_REQUEST_BYTES = 8192
SLOT_QUERY = ("/printer/objects/query?box&filament_rack&filament_switch_sensor%20filament_sensor"
              "&extruder=nozzle_diameter&k2_stock_pa_capture")


def build_id(folder=Path(__file__).resolve().parent):
    """Hash of the companion code on disk; the launcher restarts a companion whose build differs."""
    digest = hashlib.sha256()
    for path in sorted(folder.glob("*.py")):
        if not path.name.startswith("test_"):
            digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:12]


def cfs_color(value):
    """A CFS spool colour, reported as "0" plus RRGGBB, as #rrggbb; None if the CFS reports none."""
    if isinstance(value, str) and re.fullmatch(r"0[0-9A-Fa-f]{6}", value):
        return "#" + value[1:].lower()
    return None


def calibration_setup(host):
    """Every spool Orca can show: the CFS unit 1 slots and the external spool.

    Each has its material, colour and probe ceiling, whether it can be used now, and otherwise a note why not.
    any_material marks the external spool, whose type on the K2 is only a label: it fits every filament preset.
    """
    status = Moonraker(host).read(SLOT_QUERY)["result"]["status"]
    require_adapter(status)
    nozzle_mm = status["extruder"]["nozzle_diameter"]
    box, rack = status["box"], status.get("filament_rack") or {}
    external = external_loaded(status)
    slots = []

    def add(address, code, color, loaded, problem):
        material = CFS_MATERIALS.get(code)
        slot = SLOTS[address]
        slots.append({"slot": address, "name": slot_name(slot), "material": material, "loaded": loaded,
                      "any_material": slot == EXTERNAL, "note": problem, "color": cfs_color(color),
                      "usable": not problem and (material is not None or slot == EXTERNAL),
                      "max_flow_ceiling_mm3_s": probe_ceiling(slot, material, nozzle_mm) if material else None})

    if box["state"] == "connect":
        unit = box["T1"]
        colors = unit.get("color_value") or []
        for index, letter in enumerate("ABCD"):
            address = f"1{letter}"
            problem = ""
            if box["map"].get("T" + address) != "T" + address:
                problem = "Mapped to another tool"  # The stock load commands use the slot's own tool.
            elif external:
                problem = "Unload the external spool first"
            add(address, unit["material_type"][index], colors[index] if index < len(colors) else None,
                unit["filament"] == letter, problem)
    add(EXTERNAL, rack.get("material_type"), rack.get("color_value"), external,
        "" if external else "Load it from the K2 screen")
    return {"slots": slots, "nozzle_mm": nozzle_mm}


class CalibrationServer(ThreadingHTTPServer):
    def __init__(self, port, host, output):
        super().__init__(("127.0.0.1", port), Handler)
        self.host = host
        self.output = output
        self.lock = threading.Lock()
        self.jobs = {}
        self.active_id = None
        self.cancel = threading.Event()
        self.build = build_id()
        self.closing = False

    def stop_if_idle(self):
        """Stop serving unless a calibration runs; no new calibration can start once this returns True."""
        with self.lock:
            if self.active_id is not None:
                return False
            self.closing = True
        threading.Thread(target=self.shutdown, daemon=True).start()
        return True

    def start_calibration(self, payload):
        check_request(payload, urlsplit(self.host).hostname)
        with self.lock:
            if self.closing:
                raise RuntimeError("The companion is restarting. Refresh in Orca and try again.")
            if self.active_id is not None:
                raise RuntimeError("A calibration is already running.")
            self.cancel.clear()
            job_id = uuid4().hex
            job = {"id": job_id, "state": "running", "message": "Checking the K2."}
            self.jobs[job_id] = job
            if len(self.jobs) > 8:
                del self.jobs[next(iter(self.jobs))]
            self.active_id = job_id
            threading.Thread(target=self.work, args=(job_id, payload), daemon=False).start()
            return dict(job)

    def work(self, job_id, payload):
        def update(message):
            with self.lock:
                self.jobs[job_id]["message"] = message

        try:
            result = run_job(self.host, self.output, payload, self.cancel, update)
            outcome = {"state": "complete", "result": result}
        except Cancelled as error:
            outcome = {"state": "canceled", "message": str(error)}
        except Exception as error:
            # Keep the full traceback: messages such as "timed out" do not say which call failed.
            traceback.print_exc(file=sys.stderr)
            outcome = {"state": "failed", "message": str(error) or type(error).__name__}
        with self.lock:
            self.jobs[job_id].update(outcome)
            self.active_id = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Orca polls job status every second. Log only requests that change something or fail.
        if self.command == "GET" and str(args[1] if len(args) > 1 else "").startswith("2"):
            return
        super().log_message(format, *args)

    def reply(self, status, value):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path == "/shutdown":
            if self.headers.get("Origin"):
                self.reply(403, {"message": "Only the launcher stops the companion."})
            elif self.server.stop_if_idle():
                self.reply(200, {"message": "Stopping."})
            else:
                self.reply(409, {"message": "A calibration is running."})
            return
        if self.path not in ("/calibrations", "/plan"):
            self.reply(404, {"message": "Unknown calibration endpoint."})
            return
        if self.headers.get("Origin") or self.headers.get_content_type() != "application/json":
            self.reply(403, {"message": "Send calibration requests from Orca."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_REQUEST_BYTES:
                raise ValueError("Invalid calibration request length.")
            payload = json.loads(self.rfile.read(size))
            if self.path == "/plan":
                # What a request would measure, for Orca to show before the user confirms it.
                check_request(payload, urlsplit(self.server.host).hostname)
                self.reply(200, plan(payload))
                return
            job = self.server.start_calibration(payload)
        except ValueError as error:
            self.reply(400, {"message": str(error)})
        except RuntimeError as error:
            self.reply(409, {"message": str(error)})
        else:
            self.reply(202, job)

    def job_response(self, cancel=False):
        prefix = "/calibrations/"
        job_id = self.path[len(prefix):] if self.path.startswith(prefix) else ""
        with self.server.lock:
            job = self.server.jobs.get(job_id)
            if job is None:
                response = None
            else:
                if cancel and self.server.active_id == job_id:
                    self.server.cancel.set()
                response = dict(job)
        if response is None:
            self.reply(404, {"message": "Calibration not found."})
        else:
            self.reply(200, response)

    def do_GET(self):
        if self.path == "/health":
            with self.server.lock:
                busy = self.server.active_id is not None
            self.reply(200, {"service": "k2-auto-pa", "printer": urlsplit(self.server.host).hostname,
                             "api": API_VERSION, "build": self.server.build, "busy": busy,
                             "supported_nozzles_mm": SUPPORTED_NOZZLES_MM})
            return
        if self.path == "/slots":
            try:
                setup = calibration_setup(self.server.host)
            except (KeyError, IndexError, OSError, RuntimeError, ValueError) as error:
                self.reply(503, {"message": str(error)})
            else:
                self.reply(200, setup)
            return
        self.job_response()

    def do_DELETE(self):
        if self.headers.get("Origin"):
            self.reply(403, {"message": "Cancel calibrations from Orca."})
            return
        self.job_response(cancel=True)


STALL_TICK_S = .25
STALL_REPORT_S = 1.5


def watch_for_stalls(tick=STALL_TICK_S, report=STALL_REPORT_S, clock=time.monotonic, sleep=time.sleep,
                     log=lambda text: print(text, file=sys.stderr, flush=True), rounds=None):
    """Log when this process stops running for a while (GIL hog or OS throttling), which delays Orca's polls."""
    while rounds is None or rounds > 0:
        before = clock()
        sleep(tick)
        late = clock() - before - tick
        if late >= report:
            log(f"[{time.strftime('%d/%b/%Y %H:%M:%S')}] Companion stalled for {late:.1f} s.")
        if rounds is not None:
            rounds -= 1


def log_lifecycle(interval=60, log=lambda text: print(text, file=sys.stderr, flush=True)):
    """Leave a trail in the error log: crashes, signals, exit, and a heartbeat that dates a silent kill."""
    faulthandler.enable()
    atexit.register(lambda: log(f"[{time.strftime('%d/%b/%Y %H:%M:%S')}] Companion exiting."))
    threading.excepthook = lambda args: log(f"[{time.strftime('%d/%b/%Y %H:%M:%S')}] Thread {args.thread.name} "
                                            f"failed: {args.exc_type.__name__}: {args.exc_value}")
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is not None:
            def handler(received, frame):
                log(f"[{time.strftime('%d/%b/%Y %H:%M:%S')}] Companion received {signal.Signals(received).name}.")
                raise SystemExit(1)
            signal.signal(number, handler)

    def beat():
        while True:
            time.sleep(interval)
            log(f"[{time.strftime('%d/%b/%Y %H:%M:%S')}] Companion alive.")
    threading.Thread(target=beat, daemon=True).start()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="Moonraker URL for the stock K2.")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--build", action="store_true", help="Print the build of the code on disk and exit.")
    args = parser.parse_args()
    if args.build:
        print(build_id())
        return
    if not args.host:
        parser.error("--host is required")
    args.output.mkdir(parents=True, exist_ok=True)
    with CalibrationServer(args.port, args.host, args.output) as server:
        print(f"Orca Auto PA listening on 127.0.0.1:{args.port}", flush=True)
        threading.Thread(target=watch_for_stalls, daemon=True).start()
        log_lifecycle()
        server.serve_forever()


if __name__ == "__main__":
    main()
