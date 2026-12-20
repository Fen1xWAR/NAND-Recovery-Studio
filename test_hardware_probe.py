import tempfile,unittest
from pathlib import Path
from hardware_probe import identify,linux_devices
class TestHardwareProbe(unittest.TestCase):
    def test_t48_t56_shared_id(self):
        r=identify(["USB\\VID_A466&PID_0A53&REV_0100"])
        self.assertIn("T48",r["model_hint"]);self.assertIn("T56",r["model_hint"]);self.assertFalse(r["nand_read_supported"])
    def test_t76(self):
        self.assertEqual(identify(["usb\\vid_a466&pid_1a86"])["model_hint"],"T76")
    def test_unknown(self):
        self.assertIsNone(identify(["USB\\VID_1234&PID_5678"]))
    def test_linux_fixture(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); dev=root/"1-1";dev.mkdir()
            for k,v in {"idVendor":"a466","idProduct":"1a86","product":"XGecu T76","speed":"5000"}.items():(dev/k).write_text(v)
            rows=linux_devices(root);self.assertEqual(len(rows),1);self.assertEqual(rows[0]["usb_speed_mbps"],"5000")
if __name__=="__main__":unittest.main()
