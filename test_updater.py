import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch

from safety import Cancelled, RecoveryError
import updater as u


CURRENT = "0.2.3"
NEW = "0.2.4"
PLATFORM = u.platform_name() if os.name == "nt" or os.uname().sysname == "Linux" else "Linux-x64"


def archive_bytes(version=NEW, platform_id=PLATFORM, extra=None, omit=None, wrong_manifest=False):
    data = io.BytesIO()
    prefix = f"NAND-Recovery-Studio-{version}/"
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(u.package_files(platform_id)):
            if name == omit:
                continue
            content = (json.dumps(u.manifest("0.0.1" if wrong_manifest else version, platform_id))
                       if name == "version.json" else f"test {name}")
            z.writestr(prefix + name, content)
        if extra is not None:
            z.writestr(*extra)
    return data.getvalue()


def release(data, version=NEW, platform_id=PLATFORM):
    name = u.asset_name(version, platform_id)
    return u.Release(version, platform_id, f"{u.RELEASES}/download/v{version}/{name}",
                     len(data), hashlib.sha256(data).hexdigest())


def metadata(r, **kwargs):
    asset = {"name": u.asset_name(r.version, r.platform), "state": "uploaded",
             "browser_download_url": r.url, "size": r.size, "digest": "sha256:"+r.sha256}
    return {"draft": False, "prerelease": False, "tag_name": "v"+r.version, "assets": [asset], **kwargs}


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("gui.py", "launcher.py", "updater.py", "user.bin", "profile.json"):
            (self.root/name).write_bytes(b"untouched")
        self.raw = archive_bytes()
        self.release = release(self.raw)

    def install(self, data=None, r=None, **kw):
        raw = self.raw if data is None else data
        chosen = r or release(raw)
        return u.install_update(chosen, self.root, CURRENT, opener=lambda url: io.BytesIO(raw), **kw)

    def test_numeric_version_order_and_equal(self):
        self.assertGreater(u.version_tuple("0.10.0"), u.version_tuple("0.9.9"))
        self.assertIsNone(u.parse_release(metadata(self.release), NEW, PLATFORM))
        self.assertIsNone(u.parse_release(metadata(self.release), "1.0.0", PLATFORM))
        for bad in ("v1.2.3", "01.2.3", "1.2", "1.2.3-beta", "../1.2.3", "1.2.٣"):
            with self.assertRaises(RecoveryError):
                u.version_tuple(bad)

    def test_parse_exact_asset_and_digest(self):
        payload = metadata(self.release)
        self.assertEqual(u.parse_release(payload, CURRENT, PLATFORM), self.release)
        for field, value in (("digest", None), ("digest", "sha256:abc"), ("size", u.MAX_ARCHIVE+1),
                             ("size", True), ("browser_download_url", "https://evil.example/x"),
                             ("state", "new"), ("name", "Source code.zip")):
            changed = metadata(self.release)
            changed["assets"][0][field] = value
            with self.subTest(field=field,value=value), self.assertRaises(RecoveryError):
                u.parse_release(changed, CURRENT, PLATFORM)
        with self.assertRaises(RecoveryError):
            u.parse_release(metadata(self.release, prerelease=True), CURRENT, PLATFORM)
        with self.assertRaises(RecoveryError):
            u.parse_release(metadata(self.release, draft=True), CURRENT, PLATFORM)
        payload["assets"] *= 2
        with self.assertRaises(RecoveryError):
            u.parse_release(payload, CURRENT, PLATFORM)

    def test_startup_network_check(self):
        def open_api(url):
            self.assertEqual(url, u.API)
            return io.BytesIO(json.dumps(metadata(self.release)).encode())
        self.assertEqual(u.check_update(CURRENT, PLATFORM, opener=open_api),self.release)
        with self.assertRaises(RecoveryError):
            u.check_update(CURRENT, PLATFORM, opener=lambda _:io.BytesIO(b'{' ))
        def missing(url):
            raise urllib.error.HTTPError(url,404,"Not found",{},None)
        self.assertIsNone(u.check_update(CURRENT,PLATFORM,opener=missing))

    def test_redirect_restricts_hosts_and_tls(self):
        handler=u.GitHubRedirect(self.release.url)
        req=urllib.request.Request(self.release.url)
        for target in ("http://github.com/x", "https://evil.example/x",
                       "https://github.com.evil.example/x", "https://user@release-assets.githubusercontent.com/x",
                       "https://github.com/other/project/releases/download/asset", "https://objects.githubusercontent.com:444/x"):
            with self.subTest(target=target),self.assertRaises(RecoveryError):
                handler.redirect_request(req,None,302,"",{},target)
        self.assertIsNotNone(handler.redirect_request(req,None,302,"",{},"https://release-assets.githubusercontent.com/signed-path"))

    def test_install_new_version_and_preserve_user_data(self):
        result=self.install()
        self.assertEqual(result["version"],NEW)
        target=self.root/u.VERSIONS/("v"+NEW)
        self.assertEqual(u.active_entry(self.root,PLATFORM),target/"gui.py")
        for name in ("gui.py","launcher.py","updater.py","user.bin","profile.json"):
            self.assertEqual((self.root/name).read_bytes(),b"untouched")
        self.assertEqual(u.install_root(target/"gui.py"),self.root.resolve())
        self.assertFalse((self.root/u.VERSIONS/"update.lock").exists())
        self.assertFalse(any((self.root/u.VERSIONS).glob(".download-*")))

    def test_wrong_digest_aborts_without_activation(self):
        bad=u.Release(self.release.version,self.release.platform,self.release.url,self.release.size,"0"*64)
        with self.assertRaises(RecoveryError):
            self.install(r=bad)
        self.assertEqual(u.active_entry(self.root),self.root/"gui.py")
        self.assertFalse((self.root/u.VERSIONS/("v"+NEW)).exists())

    def test_archive_path_traversal_rejected(self):
        for name in ("../escape.py", "/absolute.py", "C:/bad.py",
                     f"NAND-Recovery-Studio-{NEW}/../oops", f"NAND-Recovery-Studio-{NEW}/GUI.py"):
            with self.subTest(name=name),self.assertRaises(RecoveryError):
                self.install(data=archive_bytes(extra=(name,b"bad")))
            self.assertEqual(u.active_entry(self.root),self.root/"gui.py")
        self.assertFalse((self.root/"escape.py").exists())

    def test_symlink_entry_rejected(self):
        # Replace an expected regular file with a symlink.
        name="README.md"
        link=zipfile.ZipInfo(f"NAND-Recovery-Studio-{NEW}/{name}")
        link.create_system=3
        link.external_attr=(stat.S_IFLNK|0o777)<<16
        with self.assertRaises(RecoveryError):
            self.install(data=archive_bytes(extra=(link,b"../user.bin"),omit=name))

    def test_missing_and_wrong_manifest(self):
        for data in (archive_bytes(omit="gui.py"),archive_bytes(wrong_manifest=True)):
            with self.assertRaises(RecoveryError):
                self.install(data=data)
            self.assertEqual(u.active_entry(self.root),self.root/"gui.py")

    def test_cancel_and_collision_preserve_active(self):
        with self.assertRaises(Cancelled):
            self.install(cancel=lambda:True)
        self.install()
        with self.assertRaises(RecoveryError):
            self.install()
        self.assertEqual(u.active_entry(self.root).parent.name,"v"+NEW)

    def test_incomplete_download_never_activates(self):
        with self.assertRaises(RecoveryError):
            self.install(data=self.raw[:-10], r=self.release)
        self.assertEqual(u.active_entry(self.root),self.root/"gui.py")

    def test_concurrent_update_lock(self):
        base=self.root/u.VERSIONS;base.mkdir()
        (base/"update.lock").write_text("held")
        with self.assertRaises(RecoveryError):
            self.install()
        self.assertEqual((base/"update.lock").read_text(),"held")

    def test_pointer_failure_leaves_old_app(self):
        with patch.object(u,"_activate",side_effect=OSError("test I/O fault")):
            with self.assertRaises(OSError):
                self.install()
        self.assertEqual(u.active_entry(self.root),self.root/"gui.py")
        self.assertTrue((self.root/u.VERSIONS/("v"+NEW)/"gui.py").exists())

    def test_damaged_pointer_cannot_escape(self):
        base=self.root/u.VERSIONS;base.mkdir()
        (base/"active.json").write_text('{"version":"../outside"}')
        with self.assertRaises(RecoveryError):
            u.active_entry(self.root,PLATFORM)

    def test_symlink_version_store_rejected(self):
        target=self.root/"outside";target.mkdir()
        try:
            (self.root/u.VERSIONS).symlink_to(target,target_is_directory=True)
        except (OSError,NotImplementedError):
            self.skipTest("symlink permission unavailable")
        with self.assertRaises(RecoveryError):
            self.install()
        self.assertEqual(list(target.iterdir()),[])


if __name__=="__main__":
    unittest.main()
