"""Rebuild overlay.sha256 and the overlay archive from the overlay folder.

Run it after editing any file under overlay/, then commit all three.
test_overlay.py fails while they differ.
"""
import hashlib
import io
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "overlay-f021-1.1.8.3.tar.gz"
SHA_FILE = HERE / "overlay.sha256"
# apply.sh checks these paths, relative to overlay/, in this order.
CHECKED = ("printer.cfg", "gcode_macro.cfg", "KAMP/KAMP_Settings.cfg", "KAMP/Adaptive_Meshing.cfg",
           "restore_bed_mesh.py")
# Archive entries in order; a trailing slash is a folder.
PACKAGE = ("apply.sh", "stock.sha256", "overlay.sha256", "overlay/gcode_macro.cfg", "overlay/KAMP/",
           "overlay/KAMP/Adaptive_Meshing.cfg", "overlay/KAMP/KAMP_Settings.cfg", "overlay/printer.cfg",
           "overlay/restore_bed_mesh.py", "UPSTREAM-LICENSE.md")


def checksums():
    return "".join(f"{hashlib.sha256((HERE / 'overlay' / name).read_bytes()).hexdigest()}  {name}\n"
                   for name in CHECKED).encode()


def build():
    SHA_FILE.write_bytes(checksums())
    now = int(time.time())
    with tarfile.open(ARCHIVE, "w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for name in PACKAGE:
            info = tarfile.TarInfo(name.rstrip("/"))
            info.mtime = now
            if name.endswith("/"):
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(info)
                continue
            data = (HERE / name).read_bytes()
            info.size, info.mode = len(data), 0o755 if name.endswith(".sh") else 0o644
            tar.addfile(info, io.BytesIO(data))


if __name__ == "__main__":
    build()
    print(f"Wrote {SHA_FILE.name} and {ARCHIVE.name}.")
