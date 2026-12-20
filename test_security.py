"""Regression cases for malicious/corrupt disk content and path handling."""
import os, struct, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from demo import generate
from recovery import Profile, RecoveryError, Cancelled, inspect, reconstruct, load_profile
from fat import extract_fat, safe
from fs_tools import probe_partitions, slice_volume, explicit_tsk
from safety import target_path, new_file, unlink_owned, identity

class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.demo=Path(generate(self.root/"demo"))
        self.image=self.demo/"expected.img"
        self.chips=sorted((self.demo/"interleave").glob("*.bin"))
        self.p=load_profile(self.demo/"interleave"/"profile.json")
    def tearDown(self):self.tmp.cleanup()

    def test_bad_profile(self):
        profile=self.root/"profile.json"
        for raw in (b'{"page_size":512,"page_size":1024}',b'{"xor_hex":[]}',b'{"mode":[]}',b'['*1500+b']'*1500,b' '*65537):
            with self.subTest(raw=raw[:32]):
                profile.write_bytes(raw)
                with self.assertRaises(RecoveryError):load_profile(profile)

    def test_hardlink_rejected(self):
        link=self.root/"dup.bin"
        try:os.link(self.chips[0],link)
        except OSError:self.skipTest("Hard links not supported")
        with self.assertRaises(RecoveryError):inspect([self.chips[0],link],self.p)

    def test_dangling_symlink_rejected(self):
        link=self.root/"out.img"; elsewhere=self.root/"never.img"
        try:link.symlink_to(elsewhere)
        except OSError:self.skipTest("Symlinks not supported")
        with self.assertRaises(RecoveryError):reconstruct(self.chips,self.p,link)
        self.assertFalse(elsewhere.exists())
        self.assertTrue(link.is_symlink())

    def test_modified_input_rejected(self):
        out=self.root/"out.img"; touched=False
        def mutate(done,total,message):
            nonlocal touched
            if not touched:
                touched=True
                with self.chips[0].open("ab") as f:f.write(b"changed")
        with self.assertRaises(RecoveryError):reconstruct(self.chips,self.p,out,mutate)
        self.assertTrue(touched);self.assertFalse(out.exists())

    def test_extraction_never_deletes_unowned_file(self):
        from fat import new_file as actual
        dest=self.root/"extracted"
        def race(path,*a,**kw):
            if path.name=="HELLO.TXT":path.write_bytes(b"other process")
            return actual(path,*a,**kw)
        with patch("fat.new_file",race):
            r=extract_fat(self.image,dest)
        self.assertEqual((dest/"HELLO.TXT").read_bytes(),b"other process")
        self.assertGreater(r["error_count"],0)

    def test_directory_entry_budget(self):
        with patch("fat.MAX_DIRECTORY_ENTRIES",1):
            r=extract_fat(self.image,self.root/"too-many")
        self.assertGreater(r["error_count"],0)

    def test_safe_names(self):
        for v in ("..","../escape","a/b","a\\b","C:evil.exe","CON.txt","COM¹.txt","LPT²","NUL .txt","CONIN$","abc\u202egpj.exe","я"*250):
            with self.subTest(name=v):
                s=safe(v)
                self.assertNotIn(s,(".","..",""))
                self.assertNotIn("/",s);self.assertNotIn("\\",s);self.assertNotIn(":",s)
                self.assertNotIn("\u202e",s);self.assertLessEqual(len(s.encode()),161)
                if v.startswith(("CON","NUL","COM","LPT")):self.assertTrue(s.startswith("_"))

    def test_mbr_partition_overrun(self):
        mbr=bytearray(512);mbr[510:]=b"\x55\xaa";mbr[450]=1
        struct.pack_into("<II",mbr,454,1,1) # filesystem physically present but larger than declared partition
        img=self.root/"badpart.img";img.write_bytes(mbr+self.image.read_bytes())
        self.assertEqual(probe_partitions(img),[])
        with self.assertRaises(RecoveryError):extract_fat(img,self.root/"data")

    def test_short_gpt_header(self):
        img=self.root/"short.img";b=bytearray(520);b[510:512]=b"\x55\xaa";b[450]=0xee;b[512:]=b"EFI PART";img.write_bytes(b)
        with self.assertRaises(RecoveryError):extract_fat(img,self.root/"short")

    def test_cancelled_partition_slice_cleanup(self):
        dest=self.root/"partial.img"
        with self.assertRaises(Cancelled):slice_volume(self.image,dest,0,512,lambda *_:None,lambda:True)
        self.assertFalse(dest.exists())

    def test_tsk_requires_absolute_named_binary(self):
        for p in ("tsk_recover",str(self.image)):
            with self.assertRaises(RecoveryError):explicit_tsk(p)

    def test_exact_published_fixtures(self):
        bundled=Path(__file__).parent/"demo_data"
        for p in self.demo.rglob("*"):
            if p.is_file():self.assertEqual(p.read_bytes(),(bundled/p.relative_to(self.demo)).read_bytes(),p.name)

if __name__=="__main__":unittest.main()
