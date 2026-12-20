"""CI packaging: explicit allowlist, no workspaces/real acquisition data."""
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from acquisition import EXE
from recovery import VERSION
from updater import Release, RELEASES, asset_name, manifest, package_files, platform_name, extract_verified_zip

ROOT=Path(__file__).resolve().parent

def package():
    platform=platform_name()
    dist=ROOT/"dist";dest=dist/f"NAND-Recovery-Studio-{VERSION}"
    if dest.exists():raise RuntimeError("Package staging folder already exists")
    dest.mkdir(parents=True)
    for name in sorted(package_files(platform)):
        target=dest/name
        target.parent.mkdir(parents=True,exist_ok=True)
        if name=="version.json":
            target.write_text(json.dumps(manifest(VERSION,platform),indent=2),encoding="utf-8")
        elif name=="bin/"+EXE:
            shutil.copy2(ROOT/"native-reader"/"target"/"release"/EXE,target)
        else:
            shutil.copy2(ROOT/name,target)
    archive=dist/asset_name(VERSION,platform)
    shutil.make_archive(str(archive.with_suffix("")),"zip",root_dir=dist,base_dir=dest.name)
    digest=hashlib.sha256(archive.read_bytes()).hexdigest()
    release=Release(VERSION,platform,f"{RELEASES}/download/v{VERSION}/{archive.name}",archive.stat().st_size,digest)
    # Validate exactly the archive layout that installed clients will receive.
    with tempfile.TemporaryDirectory() as tmp:
        extract_verified_zip(archive,Path(tmp)/"payload",release)
    print(archive)

if __name__=="__main__":package()
