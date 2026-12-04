"""Copy old calibration captures from the printer's config folder to this PC, then delete them there.

Companions before December 4, 2026 left every capture on the printer. Run this once without
--delete to copy the missing files and see the count, then again with --delete.
"""

import argparse
import json
import os
import re
from pathlib import Path
from urllib.request import Request, urlopen

CAPTURE = re.compile(r"stock_pa_[A-Za-z0-9_-]+\.json")
REPORTS = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "K2AutoPA" / "reports"


def get(url, timeout=30):
    with urlopen(url, timeout=timeout) as response:
        return response.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--printer", required=True, help="printer IP address or host name")
    parser.add_argument("--reports", type=Path, default=REPORTS, help="companion report folder")
    parser.add_argument("--delete", action="store_true", help="delete the printer copies once saved here")
    args = parser.parse_args()
    host = f"http://{args.printer}:7125"
    files = [item for item in json.loads(get(f"{host}/server/files/list?root=config"))["result"]
             if CAPTURE.fullmatch(item["path"])]
    saved = {path.name for path in args.reports.rglob("stock_pa_*.json")}
    archive = args.reports / "printer-captures"
    missing = [item for item in files if item["path"] not in saved]
    if missing:
        archive.mkdir(parents=True, exist_ok=True)
    for item in missing:
        data = get(f"{host}/server/files/config/{item['path']}")
        if len(data) != item["size"]:
            raise SystemExit(f"{item['path']} downloaded incompletely; nothing was deleted.")
        (archive / item["path"]).write_bytes(data)
    size = sum(item["size"] for item in files) / 1e6
    print(f"{len(files)} captures on the printer ({size:.0f} MB); copied {len(missing)} new ones to {archive}.")
    if not args.delete:
        return
    query = "/printer/objects/query?print_stats=state&extruder=target"
    status = json.loads(get(host + query))["result"]["status"]
    if status["print_stats"]["state"] in ("printing", "paused") or status["extruder"]["target"]:
        raise SystemExit("A print or calibration is running; nothing was deleted.")
    for item in files:
        with urlopen(Request(f"{host}/server/files/config/{item['path']}", method="DELETE"), timeout=30):
            pass
    print(f"Deleted {len(files)} captures from the printer.")


if __name__ == "__main__":
    main()
