"""CI-only packaging: explicit allowlist, no workspaces/real acquisition data."""
import os, shutil
from pathlib import Path
from acquisition import EXE
ROOT=Path(__file__).resolve().parent
def package():
    dist=ROOT/"dist";dest=dist/"NAND-Recovery-Studio-0.2.2"
    if dest.exists():raise RuntimeError("Package staging folder already exists")
    dest.mkdir(parents=True)
    for name in ("README.md","HARDWARE.md","ROADMAP.md","SECURITY.md","TEST_RESULTS.txt",
                 "Start_Windows.bat","Start_Linux.sh","gui.py","recovery.py","fat.py",
                 "fs_tools.py","safety.py","demo.py","hardware_probe.py","acquisition.py"):
        shutil.copy2(ROOT/name,dest/name)
    source=dest/"native-reader";(source/"src").mkdir(parents=True)
    for name in ("Cargo.toml","Cargo.lock","README.md","LICENSE","src/main.rs","src/spi_nand.rs"):
        shutil.copy2(ROOT/"native-reader"/name,source/name)
    (dest/"bin").mkdir()
    shutil.copy2(ROOT/"native-reader"/"target"/"release"/EXE,dest/"bin"/EXE)
    platform="Windows-x64" if os.name=="nt" else "Linux-x64"
    fmt="zip" if os.name=="nt" else "gztar"
    print(shutil.make_archive(str(dist/f"NAND-Recovery-Studio-0.2.2-{platform}"),fmt,root_dir=dist,base_dir=dest.name))
if __name__=="__main__":package()
