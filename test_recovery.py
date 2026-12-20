import hashlib, json, struct, tempfile, unittest
from pathlib import Path
from dataclasses import replace
from recovery import Profile, RecoveryError, Cancelled, reconstruct
from fat import extract_fat
from demo import generate

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(generate(Path(self.tmp.name)/"demo"))
        self.reference=(self.root/"expected.img").read_bytes()
    def tearDown(self): self.tmp.cleanup()
    def profile(self,mode):
        d=self.root/mode
        return sorted(d.glob("chip_*.bin")),Profile(**json.loads((d/"profile.json").read_text()))
    def test_all_modes_and_files(self):
        expected=json.loads((self.root/"expected_sha256.json").read_text())
        for mode in ("interleave","concat","oob-map"):
            with self.subTest(mode=mode):
                paths,p=self.profile(mode)
                hashes=[hashlib.sha256(x.read_bytes()).digest() for x in paths]
                out=self.root/(mode+".img")
                report=reconstruct(paths,p,out)
                self.assertEqual(out.read_bytes(),self.reference)
                self.assertEqual(report["sha256"],hashlib.sha256(self.reference).hexdigest())
                self.assertEqual(report["stale_pages"],1 if mode=="oob-map" else 0)
                recovered=self.root/(mode+"_files")
                rs=extract_fat(out,recovered); self.assertEqual(rs["files"],3); self.assertFalse(rs["errors"])
                for rel,h in expected.items(): self.assertEqual(hashlib.sha256((recovered/rel).read_bytes()).hexdigest(),h)
                self.assertEqual(hashes,[hashlib.sha256(x.read_bytes()).digest() for x in paths])
    def test_invalid_geometry(self):
        paths,p=self.profile("interleave")
        with self.assertRaises(RecoveryError):reconstruct(paths,replace(p,spare_size=17),self.root/"bad.img")
        self.assertFalse((self.root/"bad.img").exists())
    def test_unequal_chips(self):
        paths,p=self.profile("interleave")
        paths[0].write_bytes(paths[0].read_bytes()[:-528])
        with self.assertRaises(RecoveryError):reconstruct(paths,p,self.root/"bad.img")
    def test_no_overwrite(self):
        paths,p=self.profile("interleave")
        with self.assertRaises(RecoveryError):reconstruct(paths,p,paths[0])
        self.assertEqual(len(paths[0].read_bytes()),720*528)
    def test_missing_and_conflict(self):
        paths,p=self.profile("oob-map")
        b=paths[0].read_bytes()
        lpn=struct.unpack_from("<I",b,512)[0]
        paths[0].write_bytes(b[528:])
        # conflicting current record (LPN from an untouched chip)
        b=paths[1].read_bytes();present=struct.unpack_from("<I",b,512)[0]
        with paths[3].open("ab") as f:f.write(bytes(512)+struct.pack("<II",present,2)+bytes(8))
        r=reconstruct(paths,p,self.root/"partial.img")
        self.assertEqual(r["status"],"partial")
        self.assertEqual(r["missing_pages"],1)
        self.assertEqual(r["conflicting_pages"],1)
        self.assertEqual((self.root/"partial.img").read_bytes()[lpn*512:(lpn+1)*512],bytes(512))
    def test_cancel(self):
        paths,p=self.profile("interleave");out=self.root/"cancel.img"
        with self.assertRaises(Cancelled):reconstruct(paths,p,out,cancelled=lambda:True)
        self.assertFalse(out.exists())
    def test_mbr_offset(self):
        mbr=bytearray(512);mbr[510:512]=b"\x55\xaa";mbr[450]=1;struct.pack_into("<II",mbr,454,1,2880)
        img=self.root/"mbr.img";img.write_bytes(mbr+self.reference)
        r=extract_fat(img,self.root/"mbr_files")
        self.assertEqual(r["offset"],512);self.assertEqual(r["files"],3)

    def test_fat16_and_fat32(self):
        for bits in (16,32):
            with self.subTest(bits=bits):
                sec=512; clusters=8192 if bits==16 else 66000; reserved=1 if bits==16 else 32
                rootentries=512 if bits==16 else 0; rootsecs=rootentries*32//sec
                fsz=((clusters+2)*(bits//8)+511)//512; data=reserved+fsz+rootsecs
                total=data+clusters
                boot=bytearray(512);boot[:3]=b"\xeb\x3c\x90";boot[510:]=b"\x55\xaa"
                struct.pack_into("<HBHBHHBHHHII",boot,11,512,1,reserved,1,rootentries,total if total<65536 else 0,0xf8,fsz if bits==16 else 0,0,0,0,total if total>=65536 else 0)
                if bits==32:struct.pack_into("<I",boot,36,fsz);struct.pack_into("<I",boot,44,2)
                img=self.root/f"fat{bits}.img"
                with img.open("wb") as f:
                    f.truncate(total*sec);f.seek(0);f.write(boot);f.seek(reserved*sec)
                    if bits==16:f.write(struct.pack("<HHH",0xfff8,0xffff,0xffff))
                    else:f.write(struct.pack("<IIII",0xffffff8,0xfffffff,0xfffffff,0xfffffff))
                    root=(reserved+fsz)*512 if bits==16 else data*512
                    e=bytearray(32);e[:11]=b"TEST    TXT";e[11]=0x20;struct.pack_into("<H",e,26,2 if bits==16 else 3);struct.pack_into("<I",e,28,5)
                    f.seek(root);f.write(e);f.seek((data+(bits==32))*512);f.write(b"hello")
                dest=self.root/f"fat{bits}_files";r=extract_fat(img,dest)
                self.assertEqual(r["filesystem"],f"FAT{bits}");self.assertFalse(r["errors"]);self.assertEqual((dest/"TEST.TXT").read_bytes(),b"hello")
    def test_partition_probe(self):
        from fs_tools import probe_partitions,slice_volume
        img=self.root/"gpt.img";n=400
        raw=bytearray(n*512);raw[510:512]=b"\x55\xaa";raw[450]=0xee
        raw[512:520]=b"EFI PART";struct.pack_into("<QII",raw,512+72,2,2,128)
        raw[1024:1040]=bytes([1])*16;struct.pack_into("<QQ",raw,1024+32,40,299)
        raw[1152:1168]=bytes([2])*16;struct.pack_into("<QQ",raw,1152+32,300,399)
        raw[40*512+0x10040:40*512+0x10048]=b"_BHRfS_M"
        raw[300*512+3:300*512+11]=b"NTFS    ";raw[300*512+510:300*512+512]=b"\x55\xaa"
        img.write_bytes(raw)
        found=probe_partitions(img);self.assertEqual([x["type"] for x in found],["Btrfs","NTFS"])
        target=self.root/"slice.img";slice_volume(img,target,found[0]["offset"],found[0]["length"],lambda *_:None,lambda:False)
        self.assertEqual(target.read_bytes(),raw[40*512:300*512])

if __name__=="__main__":unittest.main(verbosity=2)
