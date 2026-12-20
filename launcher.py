"""Stable portable launcher: starts the selected app version; never rewrites data."""
import subprocess
import sys
from pathlib import Path

from updater import RESTART_CODE, active_entry


def main():
    root = Path(__file__).resolve().parent
    previous = None
    while True:
        try:
            entry = active_entry(root)
        except Exception as exc:
            print(f"NAND Recovery Studio: cannot activate update: {exc}", file=sys.stderr)
            entry = root / "gui.py"
        if entry == previous:
            print("Update restart requested without switching version.", file=sys.stderr)
            return 1
        code = subprocess.call([sys.executable, "-E", "-s", str(entry), "--launcher-child"], cwd=root)
        if code != RESTART_CODE:
            return code
        previous = entry


if __name__ == "__main__":
    raise SystemExit(main())
