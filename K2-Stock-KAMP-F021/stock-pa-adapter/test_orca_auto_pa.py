import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import orca_auto_pa
from orca_auto_pa import API_VERSION, CalibrationServer, build_id
from session import Cancelled
from test_calibrations import AUTO_PA, PRINTER


class BuildTest(unittest.TestCase):
    def test_build_changes_with_the_companion_code_but_not_the_tests(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "calibrations.py").write_text("a = 1")
            first = build_id(folder)
            (folder / "test_calibrations.py").write_text("b = 1")
            self.assertEqual(build_id(folder), first)
            (folder / "calibrations.py").write_text("a = 2")
            self.assertNotEqual(build_id(folder), first)


class StallWatchTest(unittest.TestCase):
    def test_reports_only_long_pauses(self):
        times = iter([0, .25, 1, 1.3, 2, 4.5])
        logged = []
        orca_auto_pa.watch_for_stalls(clock=lambda: next(times), sleep=lambda s: None, log=logged.append, rounds=3)
        self.assertEqual(len(logged), 1)
        self.assertIn("stalled for 2.2 s", logged[0])


class ServerTest(unittest.TestCase):
    def test_loopback_job_status_cancel_overlap_and_shutdown(self):
        ready = threading.Event()

        def fake_job(_host, _output, payload, cancel, update):
            update("Measuring.")
            ready.set()
            if payload["slot"] == "1B":
                if not cancel.wait(3):
                    raise RuntimeError("Test timed out")
                raise Cancelled("Canceled by Orca.")
            return {"candidate": 0.05, "slot": payload["slot"]}

        def request(url, method, data=None):
            encoded = json.dumps(data).encode() if data is not None else None
            query = Request(url, data=encoded, method=method, headers={"Content-Type": "application/json"})
            with urlopen(query, timeout=2) as response:
                return json.load(response)

        with patch("orca_auto_pa.run_job", side_effect=fake_job), \
                CalibrationServer(0, f"http://{PRINTER}:7125", Path(".")) as server:
            root = f"http://127.0.0.1:{server.server_port}"
            base = root + "/calibrations"
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def wait_for(url, state):
                for _ in range(100):
                    received = request(url, "GET")
                    if received["state"] == state:
                        return received
                    time.sleep(.01)
                self.fail(f"Job did not reach {state}.")

            try:
                self.assertEqual(request(root + "/health", "GET"),
                                 {"service": "k2-auto-pa", "printer": PRINTER, "api": API_VERSION,
                                  "build": build_id(), "busy": False, "supported_nozzles_mm": [.4, .6]})
                self.assertEqual(request(root + "/plan", "POST", AUTO_PA), {"outer_wall_flow_mm3_s": 20.155})
                with self.assertRaises(HTTPError) as unplanned:
                    request(root + "/plan", "POST", {**AUTO_PA, "process": None})
                self.assertEqual(unplanned.exception.code, 400)
                first = request(base, "POST", AUTO_PA)
                first_url = f"{base}/{first['id']}"
                self.assertTrue(ready.wait(2))
                self.assertEqual(request(first_url, "GET")["message"], "Measuring.")
                self.assertTrue(request(root + "/health", "GET")["busy"])
                for url, payload, code in ((base, AUTO_PA, 409), (root + "/shutdown", None, 409),
                                           (base, {**AUTO_PA, "kind": "sweep"}, 400)):
                    with self.assertRaises(HTTPError) as refused:
                        request(url, "POST", payload)
                    self.assertEqual(refused.exception.code, code)
                request(first_url, "DELETE")
                wait_for(first_url, "canceled")
                second = request(base, "POST", {**AUTO_PA, "slot": "1C"})
                self.assertEqual(wait_for(f"{base}/{second['id']}", "complete")["result"],
                                 {"candidate": .05, "slot": "1C"})
                with self.assertRaises(HTTPError) as page:
                    urlopen(Request(root + "/shutdown", data=b"", method="POST", headers={"Origin": "http://x"}),
                            timeout=2)
                self.assertEqual(page.exception.code, 403)
                self.assertEqual(request(root + "/shutdown", "POST")["message"], "Stopping.")
                thread.join(2)
                self.assertFalse(thread.is_alive())
                with self.assertRaisesRegex(RuntimeError, "restarting"):
                    server.start_calibration(AUTO_PA)
            finally:
                server.cancel.set()
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
