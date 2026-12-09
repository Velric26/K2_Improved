import ast
import hashlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import install_plugin


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class PackageTest(unittest.TestCase):
    def test_the_archive_holds_every_module_the_companion_imports(self):
        needed, queue = set(), ["orca_auto_pa"]
        while queue:
            name = queue.pop()
            if name in needed:
                continue
            needed.add(name)
            tree = ast.parse((install_plugin.SOURCES / f"{name}.py").read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                         else [node.module] if isinstance(node, ast.ImportFrom) else [])
                queue += [module for module in names if (install_plugin.SOURCES / f"{module}.py").is_file()]
        self.assertEqual(sorted(needed), sorted(install_plugin.MODULES))
        with zipfile.ZipFile(io.BytesIO(install_plugin.build_companion())) as archive:
            self.assertEqual(sorted(archive.namelist()), sorted(["__main__.py", *(f"{name}.py" for name in needed)]))

    def test_the_same_sources_build_the_same_archive(self):
        self.assertEqual(install_plugin.build_companion(), install_plugin.build_companion())

    def test_installs_the_plugin_and_its_companion_side_by_side(self):
        with tempfile.TemporaryDirectory() as folder:
            for _ in range(2):  # Installing again updates it.
                target = install_plugin.install(Path(folder))
            self.assertEqual(target, Path(folder) / "orca_plugins" / "k2_calibration_plugin")
            self.assertEqual(sorted(path.name for path in target.iterdir()),
                             ["companion.pyz", "k2_calibration_plugin.py"])


class LifetimeTest(unittest.TestCase):
    def test_the_packaged_companion_serves_orca_and_stops_after_it_closes(self):
        port = free_port()

        def request(method, endpoint, payload=None):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request(method, endpoint, json.dumps(payload) if payload else None,
                                   {"Content-Type": "application/json"} if payload else {})
                response = connection.getresponse()
                return response.status, json.load(response)
            finally:
                connection.close()

        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "companion.pyz"
            archive.write_bytes(install_plugin.build_companion())
            environment = {**os.environ, "K2_PRINTER": "192.0.2.118", "K2_COMPANION_PORT": str(port),
                           "LOCALAPPDATA": folder}
            orca = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
            companion = subprocess.Popen([sys.executable, "-I", str(archive)], env=environment, cwd=folder)
            try:
                for _ in range(100):
                    try:
                        status, health = request("GET", "/health")
                        break
                    except OSError:
                        time.sleep(.1)
                self.assertEqual((status, health["printer"], health["busy"]), (200, "192.0.2.118", False))
                self.assertEqual(health["build"], hashlib.sha256(archive.read_bytes()).hexdigest()[:12])
                self.assertEqual(request("POST", "/attach", {"pid": orca.pid})[0], 200)
                # A second companion cannot take the port or the first one's log.
                second = subprocess.run([sys.executable, "-I", str(archive)], env=environment, cwd=folder,
                                        capture_output=True, timeout=20)
                self.assertNotEqual(second.returncode, 0)
                self.assertEqual(request("GET", "/health")[0], 200)
                orca.communicate(b"\n")
                self.assertEqual(companion.wait(20), 0)
                log = (Path(folder) / "K2AutoPA" / "helper.log").read_text(encoding="utf-8")
                self.assertIn("for http://192.0.2.118:7125", log)
                self.assertIn("Companion exiting",
                              (Path(folder) / "K2AutoPA" / "helper-errors.log").read_text(encoding="utf-8"))
            finally:
                for process in (orca, companion):
                    if process.poll() is None:
                        process.kill()
                        process.wait()


if __name__ == "__main__":
    unittest.main()
