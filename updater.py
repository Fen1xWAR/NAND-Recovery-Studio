"""Portable, consent-based updates from the project's public GitHub Releases.

No credentials, third-party packages, shell commands or in-place replacement.
Only a verified complete release is activated. The original installation and
all user data stay in place. Local write access to the application directory
is already sufficient to modify the application; this is not a sandbox.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from safety import Cancelled, RecoveryError, check_directory, new_file, open_regular, regular_stat, identity, unlink_owned

REPO = "Fen1xWAR/NAND-Recovery-Studio"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"
VERSIONS = ".nrs-versions"
RESTART_CODE = 75
MAX_ARCHIVE = 32 * 1024 * 1024
MAX_EXPANDED = 96 * 1024 * 1024
MAX_JSON = 2 * 1024 * 1024
TIMEOUT = 15
BASE_FILES = frozenset({
    "README.md", "HARDWARE.md", "ROADMAP.md", "SECURITY.md", "TEST_RESULTS.txt",
    "Start_Windows.bat", "Start_Linux.sh", "gui.py", "recovery.py", "fat.py",
    "fs_tools.py", "safety.py", "demo.py", "hardware_probe.py", "acquisition.py",
    "updater.py", "launcher.py", "version.json",
    "native-reader/Cargo.toml", "native-reader/Cargo.lock", "native-reader/README.md",
    "native-reader/LICENSE", "native-reader/src/main.rs", "native-reader/src/spi_nand.rs",
})


def version_tuple(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})", value):
        raise RecoveryError("Неподдерживаемый формат версии")
    return tuple(map(int, value.split(".")))


def platform_name() -> str:
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise RecoveryError("Автообновление доступно только для x64")
    if os.name == "nt":
        return "Windows-x64"
    if platform.system() == "Linux":
        return "Linux-x64"
    raise RecoveryError("Автообновление доступно только для Windows/Linux x64")


def package_files(platform_id: str) -> frozenset[str]:
    if platform_id not in ("Windows-x64", "Linux-x64"):
        raise RecoveryError("Неизвестная платформа обновления")
    executable = "nand-studio-reader.exe" if platform_id == "Windows-x64" else "nand-studio-reader"
    return BASE_FILES | {"bin/" + executable}


def asset_name(version: str, platform_id: str) -> str:
    version_tuple(version)
    package_files(platform_id)
    return f"NAND-Recovery-Studio-{version}-{platform_id}.zip"


@dataclass(frozen=True)
class Release:
    version: str
    platform: str
    url: str
    size: int
    sha256: str


def validate_release(release: Release) -> Release:
    name = asset_name(release.version, release.platform)
    expected_url = f"{RELEASES}/download/v{release.version}/{name}"
    if release.url != expected_url or type(release.size) is not int or not 0 < release.size <= MAX_ARCHIVE:
        raise RecoveryError("Некорректный архив релиза GitHub")
    if not isinstance(release.sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", release.sha256):
        raise RecoveryError("GitHub не предоставил корректный SHA-256 архива")
    return release


def parse_release(data, current: str, platform_id: str) -> Release | None:
    installed = version_tuple(current)
    package_files(platform_id)
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise RecoveryError("GitHub не вернул опубликованный стабильный релиз")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise RecoveryError("Некорректный тег релиза")
    version = tag[1:]
    if version_tuple(version) <= installed:
        return None
    assets = data.get("assets")
    if not isinstance(assets, list) or len(assets) > 100:
        raise RecoveryError("Некорректный список файлов релиза")
    matches = [a for a in assets if isinstance(a, dict) and a.get("name") == asset_name(version, platform_id)]
    if len(matches) != 1 or matches[0].get("state") != "uploaded":
        raise RecoveryError("Для этой платформы нет готового архива релиза")
    obj = matches[0]
    digest = obj.get("digest")
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise RecoveryError("GitHub не предоставил SHA-256 — обновление заблокировано")
    return validate_release(Release(version, platform_id, obj.get("browser_download_url"), obj.get("size"), digest[7:]))


class GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, original: str):
        self.original = original

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            u = urllib.parse.urlsplit(newurl)
            safe = (u.scheme == "https" and u.username is None and u.password is None
                    and u.port in (None, 443) and u.fragment == "")
            if self.original == API:
                safe = safe and newurl == API
            else:
                safe = safe and (newurl == self.original or u.hostname in {
                    "release-assets.githubusercontent.com", "objects.githubusercontent.com"})
        except ValueError:
            safe = False
        if not safe:
            raise RecoveryError("Недоверенное перенаправление GitHub")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str):
    # urllib uses the platform TLS trust store; do not override verification.
    opener = urllib.request.build_opener(GitHubRedirect(url))
    headers = {"User-Agent": "NAND-Recovery-Studio/Updater", "Accept": "application/vnd.github+json" if url == API else "application/octet-stream"}
    if url == API:
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    return opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT)


def check_update(current: str, platform_id: str | None = None, *, opener=_open) -> Release | None:
    platform_id = platform_id or platform_name()
    version_tuple(current)
    try:
        with opener(API) as response:
            data = response.read(MAX_JSON + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RecoveryError(f"GitHub API недоступен (HTTP {e.code})") from None
    except (OSError, urllib.error.URLError):
        raise RecoveryError("Не удалось подключиться к GitHub. Проверьте интернет.") from None
    if len(data) > MAX_JSON:
        raise RecoveryError("Ответ GitHub слишком большой")
    try:
        payload = json.loads(data)
    except (ValueError, UnicodeError):
        raise RecoveryError("Некорректный ответ GitHub") from None
    return parse_release(payload, current, platform_id)


def _download(release: Release, destination: Path, progress, cancel, opener):
    validate_release(release)
    sha = hashlib.sha256()
    count = 0
    start = time.monotonic()
    try:
        with opener(release.url) as response, new_file(destination) as out:
            while True:
                if cancel():
                    raise Cancelled("Загрузка отменена")
                if time.monotonic() - start > 300:
                    raise RecoveryError("Тайм-аут загрузки обновления")
                data = response.read(64 * 1024)
                if not data:
                    break
                count += len(data)
                if count > release.size or count > MAX_ARCHIVE:
                    raise RecoveryError("Размер архива не соответствует релизу")
                sha.update(data)
                out.write(data)
                progress(count, release.size, "Загрузка обновления GitHub")
            out.flush()
            os.fsync(out.fileno())
    except urllib.error.HTTPError as e:
        raise RecoveryError(f"Не удалось загрузить обновление (HTTP {e.code})") from None
    except urllib.error.URLError:
        raise RecoveryError("Соединение с GitHub прервано") from None
    if count != release.size or not hmac.compare_digest(sha.hexdigest(), release.sha256):
        raise RecoveryError("Размер или SHA-256 архива не совпадает. Обновление не установлено.")


def manifest(version: str, platform_id: str) -> dict:
    version_tuple(version)
    package_files(platform_id)
    return {"schema": 1, "version": version, "platform": platform_id}


def _read_small_json(path: Path):
    with open_regular(path) as f:
        data = f.read(4097)
    if len(data) > 4096:
        raise RecoveryError("Недопустимый файл метаданных обновления")
    try:
        return json.loads(data)
    except (ValueError, UnicodeError):
        raise RecoveryError("Повреждён файл метаданных обновления") from None


def extract_verified_zip(archive: Path, destination: Path, release: Release, cancel=lambda: False):
    """No extractall: all file names/types/limits are validated before writes."""
    expected = package_files(release.platform)
    root = f"NAND-Recovery-Studio-{release.version}/"
    directories = {root}
    for path in expected:
        segments = path.split("/")
        for i in range(1, len(segments)):
            directories.add(root + "/".join(segments[:i]) + "/")
    files = {root + p for p in expected}
    seen = set()
    total = 0
    with open_regular(archive) as source, zipfile.ZipFile(source) as z:
        infos = z.infolist()
        if len(infos) > len(files) + len(directories):
            raise RecoveryError("Лишние записи в архиве обновления")
        for entry in infos:
            name = entry.filename
            # zipfile truncates filenames with NUL (orig_filename preserves them).
            if entry.orig_filename != name or name in seen or name not in files | directories:
                raise RecoveryError("Непредусмотренный путь/дубликат в архиве")
            seen.add(name)
            directory = name in directories
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if (entry.is_dir() != directory or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                    or entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or entry.file_size < 0 or (directory and entry.file_size != 0)):
                raise RecoveryError("Недопустимый тип записи в архиве")
            total += entry.file_size
            if total > MAX_EXPANDED:
                raise RecoveryError("Распакованный архив слишком большой")
        if not files <= seen:
            raise RecoveryError("В архиве отсутствуют обязательные файлы программы")
        destination.mkdir(mode=0o700)
        for name in sorted(files):
            if cancel():
                raise Cancelled("Распаковка отменена")
            relative = name[len(root):]
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            count = 0
            info = z.getinfo(name)
            with z.open(info) as src, new_file(target) as dst:
                while data := src.read(64 * 1024):
                    if cancel():
                        raise Cancelled("Распаковка отменена")
                    count += len(data)
                    if count > info.file_size:
                        raise RecoveryError("Некорректная длина записи")
                    dst.write(data)
                if count != info.file_size:
                    raise RecoveryError("Неполная запись в архиве")
                dst.flush()
                os.fsync(dst.fileno())
            if os.name != "nt" and relative in ("Start_Linux.sh", "bin/nand-studio-reader"):
                target.chmod(0o700)
        if _read_small_json(destination / "version.json") != manifest(release.version, release.platform):
            raise RecoveryError("Версия или платформа архива не соответствует релизу")


def install_root(module: str | Path) -> Path:
    here = Path(module).resolve().parent
    if here.parent.name == VERSIONS and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", here.name):
        return here.parent.parent
    return here


def _version_dir(root: Path, *, create=False) -> Path:
    check_directory(root)
    base = root / VERSIONS
    if create:
        try:
            base.mkdir(mode=0o700)
        except FileExistsError:
            pass
    check_directory(base)
    return base


def active_entry(root: Path, platform_id: str | None = None) -> Path:
    """Only an activated version in a known directory can be selected."""
    root = Path(root)
    check_directory(root)
    regular_stat(root / "gui.py")
    base = root / VERSIONS
    if not os.path.lexists(base):
        return root / "gui.py"
    base = _version_dir(root)
    pointer = base / "active.json"
    if not os.path.lexists(pointer):
        return root / "gui.py"
    obj = _read_small_json(pointer)
    if not isinstance(obj, dict) or set(obj) != {"version"}:
        raise RecoveryError("Некорректный указатель активной версии")
    version = obj["version"]
    version_tuple(version)
    selected = base / ("v" + version)
    check_directory(selected)
    for name in ("bin", "native-reader", "native-reader/src"):
        check_directory(selected / name)
    expected = manifest(version, platform_id or platform_name())
    if _read_small_json(selected / "version.json") != expected:
        raise RecoveryError("Некорректная активная версия")
    for name in package_files(expected["platform"]):
        regular_stat(selected / name)
    return selected / "gui.py"


def _activate(base: Path, version: str):
    pointer = base / "active.json"
    if os.path.lexists(pointer):
        regular_stat(pointer)
    fd, temp = tempfile.mkstemp(prefix=".active-", suffix=".json", dir=base)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": version}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, pointer)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def install_update(release: Release, root: Path, current: str,
                   progress=lambda *_: None, cancel=lambda: False, *, opener=_open):
    validate_release(release)
    if version_tuple(release.version) <= version_tuple(current) or release.platform != platform_name():
        raise RecoveryError("Обновление устарело или предназначено для другой платформы")
    root = Path(root).resolve(strict=True)
    for name in ("launcher.py", "gui.py", "updater.py"):
        regular_stat(root / name)
    if cancel():
        raise Cancelled("Обновление отменено")
    base = _version_dir(root, create=True)
    root_id = check_directory(root)
    base_id = check_directory(base)
    lock = base / "update.lock"
    try:
        with new_file(lock) as f:
            lock_id = identity(os.fstat(f.fileno()))
    except FileExistsError:
        raise RecoveryError("Обновление уже выполняется или осталось после сбоя. Закройте все экземпляры; см. README.") from None
    try:
        active = active_entry(root)
        if active.parent != root and version_tuple(active.parent.name[1:]) > version_tuple(current):
            raise RecoveryError("Уже установлена более новая версия. Перезапустите программу.")
        target = base / ("v" + release.version)
        if os.path.lexists(target):
            raise RecoveryError("Каталог этой версии уже существует. Проверьте его перед повторной установкой.")
        if shutil.disk_usage(base).free < MAX_EXPANDED + release.size + 1024 * 1024:
            raise RecoveryError("Недостаточно места для обновления")
        with tempfile.TemporaryDirectory(prefix=".download-", dir=base) as temp:
            temp = Path(temp)
            archive = temp / "release.zip"
            _download(release, archive, progress, cancel, opener)
            progress(0, 0, "Проверка SHA-256 и безопасная распаковка")
            payload = temp / "payload"
            extract_verified_zip(archive, payload, release, cancel)
            if cancel():
                raise Cancelled("Обновление отменено")
            check_directory(root, root_id)
            check_directory(base, base_id)
            if os.path.lexists(target):
                raise RecoveryError("Каталог версии появился во время загрузки")
            # Move only the verified new directory, then atomically switch the
            # tiny launch pointer. Existing versions and data are untouched.
            os.rename(payload, target)
            try:
                _activate(base, release.version)
            except Exception:
                # A verified but inactive directory is safe to retain. Do not
                # recursively delete an unknown path after an I/O failure.
                raise
        return {"version": release.version, "status": "installed", "folder": str(target)}
    finally:
        # A stale lock after process death is deliberate; see README.
        unlink_owned(lock, lock_id)
