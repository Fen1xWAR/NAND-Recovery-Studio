"""Filesystem detection and optional external recovery adapters."""
from __future__ import annotations
import os, shutil, struct, subprocess, tempfile
from pathlib import Path
from recovery import RecoveryError, Cancelled
from fat import parse_boot

def probe_partitions(image):
    src=Path(image).resolve(strict=True); size=src.stat().st_size
    candidates=[(0,size,"RAW")]
    with src.open("rb") as f:
        def read(o,n):
            if o<0 or o+n>size:return b""
            f.seek(o);return f.read(n)
        mbr=read(0,512)
        if len(mbr)==512 and mbr[510:]==b"\x55\xaa":
            for i in range(4):
                ent=mbr[446+16*i:462+16*i];start,n=struct.unpack_from("<II",ent,8)
                if ent[4] and ent[4]!=0xee and start and n and (start+n)*512<=size:
                    candidates.append((start*512,n*512,"MBR"))
        for sec in (512,4096):
            g=read(sec,sec)
            if g[:8]!=b"EFI PART":continue
            entries=struct.unpack_from("<Q",g,72)[0];n,es=struct.unpack_from("<II",g,80)
            if not (0<n<=4096 and 128<=es<=4096 and entries*sec+n*es<=size):continue
            for i in range(n):
                e=read(entries*sec+i*es,es)
                if len(e)<56 or not any(e[:16]):continue
                a,b=struct.unpack_from("<QQ",e,32)
                if a and a<=b and (b+1)*sec<=size:candidates.append((a*sec,(b-a+1)*sec,f"GPT/{sec}"))
        result=[];checked=set()
        for o,n,table in candidates:
            if o in checked:continue
            checked.add(o);b=read(o,512);typ=None
            if len(b)==512 and b[3:11]==b"NTFS    " and b[510:512]==b"\x55\xaa":typ="NTFS"
            elif len(b)==512 and b[3:11]==b"EXFAT   " and b[510:512]==b"\x55\xaa":typ="exFAT"
            elif n>=0x10048 and read(o+0x10040,8)==b"_BHRfS_M":typ="Btrfs"
            elif b and (p:=parse_boot(b,n)):typ="FAT"+str(p["bits"])
            elif n>=1082 and read(o+1080,2)==b"\x53\xef":typ="ext (2/3/4)"
            if typ:result.append({"type":typ,"offset":o,"length":n,"table":table})
        return result

def slice_volume(src,target,offset,length,progress,cancelled):
    if offset<0 or length<=0 or offset+length>src.stat().st_size:raise RecoveryError("Неверные границы раздела")
    if shutil.disk_usage(target.parent).free<length:raise RecoveryError("Недостаточно места для временного образа раздела Btrfs")
    with src.open("rb") as f,target.open("xb") as dst:
        f.seek(offset);remaining=length
        while remaining:
            if cancelled():raise Cancelled("Копирование раздела отменено")
            chunk=f.read(min(4*1024*1024,remaining))
            if not chunk:raise RecoveryError("Неожиданный конец образа")
            dst.write(chunk);remaining-=len(chunk);progress(length-remaining,length,"Копирование раздела Btrfs")

def restore_btrfs(image,destination,offset=None,include_snapshots=False,progress=lambda *_:None,cancelled=lambda:False):
    src=Path(image).resolve(strict=True);dest=Path(destination).resolve()
    if dest.exists():raise RecoveryError("Нужна новая папка извлечения")
    matches=[p for p in probe_partitions(src) if p["type"]=="Btrfs" and (offset is None or p["offset"]==offset)]
    if not matches:raise RecoveryError("Не обнаружен Btrfs Superblock. Проверьте раздел или реконструкцию.")
    if len(matches)>1:raise RecoveryError("Найдено несколько Btrfs-разделов. Укажите смещение нужного раздела.")
    p=matches[0]
    if os.name=="nt":
        wsl=shutil.which("wsl.exe")
        if not wsl:raise RecoveryError("Для Btrfs на Windows установите WSL и btrfs-progs в Linux-дистрибутиве")
        def wslpath(path):
            q=subprocess.run([wsl,"--exec","wslpath","-a","-u",str(path)],capture_output=True,check=True)
            return q.stdout.decode("utf-8").strip().strip("\x00")
        prefix=[wsl,"--exec","btrfs"]; convert=wslpath
    else:
        exe=shutil.which("btrfs")
        if not exe:raise RecoveryError("Установите btrfs-progs в Linux")
        prefix=[exe];convert=str
    with tempfile.TemporaryDirectory(prefix="nand_btrfs_",dir=dest.parent) as tmp:
        volume=src
        if p["offset"] or p["length"]!=src.stat().st_size:
            volume=Path(tmp)/"volume.img"
            slice_volume(src,volume,p["offset"],p["length"],progress,cancelled)
        if cancelled():raise Cancelled("Операция отменена")
        dest.mkdir()
        logpath=dest.parent/(dest.name+".btrfs.log")
        args=prefix+["restore","-v"]+(["-s"] if include_snapshots else [])+[convert(volume),convert(dest)]
        with logpath.open("xb") as log:
            proc=subprocess.Popen(args,stdout=log,stderr=subprocess.STDOUT)
            while proc.poll() is None:
                if cancelled():
                    proc.terminate()
                    try:proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait()
                    raise Cancelled("Btrfs отменён; частичные файлы сохранены")
                import time;time.sleep(.2)
        if proc.returncode:raise RecoveryError(f"btrfs restore завершился кодом {proc.returncode}; проверьте {logpath}")
        return {"status":"btrfs restore завершён; проверьте журнал и файлы","partition":p,"destination":str(dest),"log":str(logpath)}
