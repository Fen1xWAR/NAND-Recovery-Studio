import hashlib, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from acquisition import NativeReader, EXE, validate_chip, RecoveryError, Cancelled, _process, import_vendor_dump, T48_PROFILE
from sys import executable

ROW=dict(chip="TEST-NAND@DIP8",chip_id="0x0000c851",page_size=512,
         spare_size=16,pages_per_block=2,blocks=3,bytes=3168)
DATA=bytes(range(256))*12+bytes(range(96))

class FakeDriver:
    def __init__(self): self.calls=[];self.mode="T76";self.complete=True;self.short=False;self.bad_id=False;self.sample_as_full=False
    def __call__(self, exe,args,cwd,**kw):
        self.calls.append(args[0])
        if args[0]=="version":return {"event":"version","abi":2,"driver":"minipro-core 0.16.0"}
        if args[0]=="probe":return {"event":"probe","model":self.mode,"firmware":"test","raw_nand_candidate":self.mode in ("T48","T76")}
        if args[0]=="search":return {"event":"catalog","chips":[ROW]}
        if args[0]=="sample":
            assert args[1:4]==["T48",T48_PROFILE["chip"],"-"]
            data=bytes(range(256))*8+bytes(range(64))
            Path(args[4]).write_bytes(data[:-1] if self.short else data)
            return {**T48_PROFILE,"event":"complete","model":"T48","layout":"physical-page+spare",
                    "firmware":"test","bytes":2112,"backend":"t48-spi-bitbang","complete_chip":self.sample_as_full,
                    "verified_first_page":True,"chip_id":"0x0000dead" if self.bad_id else T48_PROFILE["chip_id"]}
        if args[0]=="read":
            Path(args[4]).write_bytes(DATA[:-1] if self.short else DATA)
            if not self.complete:raise Cancelled("Cancelled")
            return {**ROW,"event":"complete","model":"T76","layout":"physical-page+spare",
                    "firmware":"test","chip_id":"0x0000dead" if self.bad_id else ROW["chip_id"]}
        raise AssertionError("Unexpected verb")

class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.exe=self.root/EXE;self.exe.touch()
        self.algorithm=self.root/"algorithm.xml";self.algorithm.write_text("<test/>")
        self.driver=FakeDriver();self.reader=NativeReader(self.exe,self.driver);self.out=self.root/"chip_0001.bin"
    def read(self,**kwargs):return self.reader.read("T76",ROW,self.algorithm,self.out,**kwargs)
    def test_probe_and_catalog(self):
        self.assertEqual(self.reader.probe()["model"],"T76")
        self.assertEqual(self.reader.search("T76","TEST"),[ROW])
    def test_success_and_report(self):
        r=self.read();self.assertEqual(self.out.read_bytes(),DATA)
        self.assertEqual(r["sha256"],hashlib.sha256(DATA).hexdigest())
        report=json.loads(Path(r["report_path"]).read_text())
        self.assertEqual(report["layout"],"physical-page+spare")
        self.assertFalse(report["verified_repeated_read"]);self.assertFalse(report["uniform_data"])
        self.assertNotIn(str(self.root),json.dumps(report))
        self.assertEqual(self.driver.calls,["version","probe","read"])
    def test_no_overwrite(self):
        self.out.write_bytes(b"keep")
        with self.assertRaises(RecoveryError):self.read()
        self.assertEqual(self.out.read_bytes(),b"keep");self.assertEqual(self.driver.calls,[])
    def test_wrong_model_no_read(self):
        self.driver.mode="T48"
        with self.assertRaises(RecoveryError):self.read()
        self.assertNotIn("read",self.driver.calls);self.assertFalse(self.out.exists())
    def test_t48_t56_blocked(self):
        for model in ("T48","T56"):
            with self.assertRaises(RecoveryError):self.reader.read(model,ROW,self.algorithm,self.out)
        self.assertEqual(self.driver.calls,[])
    def test_wrong_id_no_output(self):
        self.driver.bad_id=True
        with self.assertRaises(RecoveryError):self.read()
        self.assertFalse(self.out.exists())
    def test_short_dump_rejected(self):
        self.driver.short=True
        with self.assertRaises(RecoveryError):self.read()
        self.assertFalse(self.out.exists())
    def test_cancel_no_output(self):
        self.driver.complete=False
        with self.assertRaises(Cancelled):self.read()
        self.assertFalse(self.out.exists());self.assertEqual(list(self.root.glob(".nrs-read-*")),[])
    def test_pre_cancel(self):
        with self.assertRaises(Cancelled):self.read(cancel=lambda:True)
        self.assertEqual(self.driver.calls,[])
    def test_validate_geometry_and_chip(self):
        for row in ({**ROW,"bytes":17},{**ROW,"spare_size":0},{**ROW,"chip":"--erase"},{**ROW,"chip_id":"0x00000000"},{**ROW,"bytes":True}):
            with self.assertRaises(RecoveryError):validate_chip(row)
    def test_native_t48_sample_without_algorithm(self):
        self.driver.mode="T48"
        self.assertTrue(self.reader.probe()["raw_nand_candidate"])
        self.assertEqual(self.reader.read("T48",T48_PROFILE,None,self.out,sample=True)["event"],"sample")
        self.assertEqual(self.out.stat().st_size,2112)
        report=json.loads(self.out.with_name(self.out.name+".report.json").read_text())
        self.assertFalse(report["complete_chip"])
        self.assertTrue(report["verified_first_page"])
        self.assertEqual(report["chip_bytes"],138412032)
        self.assertEqual(report["backend"],"t48-spi-bitbang")
    def test_t48_sample_cannot_masquerade_as_full(self):
        self.driver.mode="T48";self.driver.sample_as_full=True
        with self.assertRaises(RecoveryError):
            self.reader.read("T48",T48_PROFILE,None,self.out,sample=True)
        self.assertFalse(self.out.exists())
    def test_t48_rejects_modified_profile(self):
        with self.assertRaises(RecoveryError):
            self.reader.read("T48",{**T48_PROFILE,"chip_id":"0x00efaa22"},None,self.out,sample=True)
        self.assertEqual(self.driver.calls,[])
    def test_t48_sample_wrong_id_and_short(self):
        self.driver.mode="T48";self.driver.bad_id=True
        with self.assertRaises(RecoveryError):
            self.reader.read("T48",T48_PROFILE,None,self.out,sample=True)
        self.driver.bad_id=False;self.driver.short=True
        with self.assertRaises(RecoveryError):
            self.reader.read("T48",T48_PROFILE,None,self.out,sample=True)
        self.assertFalse(self.out.exists())
    def test_t48_catalog_and_vendor_import(self):
        self.assertEqual(self.reader.search("T48","TEST"),[ROW])
        p=self.root/"xgpro.bin";p.write_bytes(DATA)
        r=import_vendor_dump("T48",ROW,p,self.out)
        self.assertEqual(self.out.read_bytes(),DATA);self.assertEqual(p.read_bytes(),DATA)
        self.assertEqual(r["hardware_status"],"vendor_import");self.assertIsNone(r["actual_chip_id"])
    def test_t48_vendor_short_rejected(self):
        p=self.root/"xgpro.bin";p.write_bytes(DATA[:-1])
        with self.assertRaises(RecoveryError):import_vendor_dump("T48",ROW,p,self.out)
        self.assertFalse(self.out.exists());self.assertEqual(p.read_bytes(),DATA[:-1])
    def test_process_json_protocol(self):
        r=_process(Path(executable),["-c",'print(\'NRS_JSON {"event":"probe","model":"T76"}\')'],self.root)
        self.assertEqual(r["model"],"T76")
        with self.assertRaises(RecoveryError):
            _process(Path(executable),["-c",'print("not a protocol response")'],self.root)
    def test_process_no_override_env(self):
        with patch.dict(os.environ,{"MINIPRO_SIMULATE_PROGRAMMER":"T76","T76_OVC_LEVEL":"9"}):
            r=_process(Path(executable),["-c",'import os,json; print("NRS_JSON "+json.dumps({"event":"probe","override": "T76_OVC_LEVEL" in os.environ or "MINIPRO_SIMULATE_PROGRAMMER" in os.environ}))'],self.root)
        self.assertFalse(r["override"])

if __name__=="__main__":unittest.main()
