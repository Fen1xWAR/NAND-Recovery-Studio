"""Generate deterministic, fictional 4-chip test data (FAT12, no real SSD data)."""
import json, random, struct, hashlib
from pathlib import Path
from dataclasses import asdict
from recovery import Profile

def generate(folder):
    root=Path(folder).resolve();root.mkdir()
    img=bytearray(1440*1024); img[0:3]=b"\xeb\x3c\x90";img[3:11]=b"NANDDEMO"
    struct.pack_into("<HBHBHHBHHHII",img,11,512,1,1,2,224,2880,0xf0,9,18,2,0,0)
    img[510:512]=b"\x55\xaa"
    fat=bytearray(9*512);fat[:3]=b"\xf0\xff\xff"
    def setfat(c,v):
        off=c+c//2
        if c&1:fat[off]=(fat[off]&15)|((v&15)<<4);fat[off+1]=v>>4
        else:fat[off]=v&255;fat[off+1]=(fat[off+1]&240)|(v>>8)
    def entry(name,ext,attr,cl,size):
        e=bytearray(32);e[:11]=name.encode().ljust(8,b" ")+ext.encode().ljust(3,b" ");e[11]=attr;struct.pack_into("<H",e,26,cl);struct.pack_into("<I",e,28,size);return e
    expected={"HELLO.TXT":b"Four NAND chips, one reconstructed filesystem.\r\n","DATA/BINARY.BIN":bytes(range(256))*5,"DATA/REPORT.TXT":b"NAND Recovery Studio test dataset.\r\n"}
    start=33*512
    def write(cl,data):
        n=(len(data)+511)//512
        for i in range(n):
            pos=start+(cl+i-2)*512;d=data[i*512:(i+1)*512];img[pos:pos+len(d)]=d
            setfat(cl+i,cl+i+1 if i+1<n else 0xfff)
    write(2,expected["HELLO.TXT"]);write(4,expected["DATA/BINARY.BIN"]);write(7,expected["DATA/REPORT.TXT"])
    folder=entry("BINARY","BIN",0x20,4,len(expected["DATA/BINARY.BIN"]))+entry("REPORT","TXT",0x20,7,len(expected["DATA/REPORT.TXT"]))
    write(3,folder)
    img[19*512:19*512+64]=entry("HELLO","TXT",0x20,2,len(expected["HELLO.TXT"]))+entry("DATA","",0x10,3,0)
    img[512:10*512]=fat;img[10*512:19*512]=fat
    (root/"expected.img").write_bytes(img)
    (root/"expected_sha256.json").write_text(json.dumps({k:hashlib.sha256(v).hexdigest() for k,v in expected.items()},indent=2))
    pages=[bytes(img[i:i+512]) for i in range(0,len(img),512)]
    for mode in ("interleave","oob-map","concat"):
        d=root/mode;d.mkdir()
        p=Profile(page_size=512,spare_size=16,mode=mode,stripe_pages=4,logical_pages=len(pages) if mode=="oob-map" else 0,xor_hex="A5" if mode=="oob-map" else "")
        records=[bytearray() for _ in range(4)]
        order=list(range(len(pages)))
        if mode=="oob-map": random.Random(42).shuffle(order)
        for pos,i in enumerate(order):
            chip=(pos//4)%4 if mode=="interleave" else (pos%4 if mode=="oob-map" else pos//(len(pages)//4))
            payload=pages[i]
            if mode=="oob-map":payload=bytes(v^0xa5 for v in payload)
            records[chip].extend(payload+struct.pack("<II",i,2)+b"\xff"*8)
        if mode=="oob-map":
            # A deliberately obsolete physical page: newer record must win.
            records[0].extend(b"\x00"*512+struct.pack("<II",0,1)+b"\xff"*8)
        for i,b in enumerate(records):(d/f"chip_{i+1:02d}.bin").write_bytes(b)
        (d/"profile.json").write_text(json.dumps(asdict(p),indent=2))
    return str(root)
if __name__=="__main__":
    import sys
    print(generate(sys.argv[1]))
