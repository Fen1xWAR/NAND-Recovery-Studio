"""Non-invasive native device discovery. Does not energize a NAND socket.

Windows SetupAPI / Linux sysfs, no third-party USB dependencies.
A match confirms the connected USB identifier, not raw NAND read support.
"""
from __future__ import annotations
import argparse, ctypes as C, json, os, re, sys
from pathlib import Path

KNOWN={("A466","0A53"):"T48 / T56 / TL866II+",("A466","1A86"):"T76"}
def identify(hardware_ids):
    for value in hardware_ids:
        m=re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})",value.upper())
        if m and m.groups() in KNOWN:
            return dict(vid=m[1],pid=m[2],model_hint=KNOWN[m.groups()],nand_read_supported=False)
    return None

def linux_devices(root=Path("/sys/bus/usb/devices")):
    devices=[]
    if not root.is_dir():return devices
    for p in root.iterdir():
        def val(key):
            try:return (p/key).read_text(errors="replace").strip()
            except OSError:return ""
        vid,pid=val("idVendor").upper(),val("idProduct").upper()
        if (vid,pid) not in KNOWN:continue
        row=identify([f"USB\\VID_{vid}&PID_{pid}"])
        row.update(product=val("product"),manufacturer=val("manufacturer"),usb_speed_mbps=val("speed"),path=str(p),source="sysfs")
        devices.append(row)
    return devices

def windows_devices():
    from ctypes import wintypes as W
    import uuid
    setup=C.WinDLL("setupapi",use_last_error=True)
    class GUID(C.Structure):
        _fields_=[("Data1",W.DWORD),("Data2",W.WORD),("Data3",W.WORD),("Data4",C.c_ubyte*8)]
    class DEVINFO(C.Structure):
        _fields_=[("cbSize",W.DWORD),("ClassGuid",GUID),("DevInst",W.DWORD),("Reserved",C.c_size_t)]
    def bind(name,restype,*argtypes):
        f=getattr(setup,name);f.restype=restype;f.argtypes=argtypes;return f
    get=bind("SetupDiGetClassDevsW",W.HANDLE,C.POINTER(GUID),W.LPCWSTR,W.HWND,W.DWORD)
    enum=bind("SetupDiEnumDeviceInfo",W.BOOL,W.HANDLE,W.DWORD,C.POINTER(DEVINFO))
    prop=bind("SetupDiGetDeviceRegistryPropertyW",W.BOOL,W.HANDLE,C.POINTER(DEVINFO),W.DWORD,C.POINTER(W.DWORD),C.c_void_p,W.DWORD,C.POINTER(W.DWORD))
    destroy=bind("SetupDiDestroyDeviceInfoList",W.BOOL,W.HANDLE)
    handle=get(None,"USB",None,0x02|0x04)
    if handle==C.c_void_p(-1).value:raise C.WinError(C.get_last_error())
    rows=[]
    try:
        index=0
        while True:
            d=DEVINFO();d.cbSize=C.sizeof(d)
            if not enum(handle,index,C.byref(d)):
                error=C.get_last_error()
                if error==259:break
                raise C.WinError(error)
            index+=1
            def values(key):
                size=W.DWORD();kind=W.DWORD()
                prop(handle,C.byref(d),key,C.byref(kind),None,0,C.byref(size))
                if not size.value or size.value>1024*1024:return []
                b=C.create_string_buffer(size.value)
                if not prop(handle,C.byref(d),key,C.byref(kind),b,size,C.byref(size)):return []
                return [x for x in b.raw.decode("utf-16le",errors="replace").split("\0") if x]
            row=identify(values(1)) # SPDRP_HARDWAREID
            if row:
                row.update(product="; ".join(values(12) or values(0)),manufacturer="; ".join(values(11)),driver_service="; ".join(values(4)),source="SetupAPI")
                rows.append(row)
    finally:destroy(handle)
    return rows

def scan():
    if os.name=="nt":devices=windows_devices()
    elif sys.platform.startswith("linux"):devices=linux_devices()
    else:raise RuntimeError("Обнаружение USB реализовано для Windows и Linux")
    return {"devices":devices,"raw_nand_acquisition":"not_enabled","note":"USB presence only. Exact model for shared IDs requires protocol handshake; no socket operation was issued."}

if __name__=="__main__":
    print(json.dumps(scan(),indent=2,ensure_ascii=False))
