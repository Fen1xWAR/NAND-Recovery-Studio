"""Filesystem detection and optional external recovery adapters."""
from __future__ import annotations
import os, shutil, struct, subprocess, tempfile
from pathlib import Path
from safety import RecoveryError, Cancelled, target_path, new_file, open_regular, check_directory, identity, unlink_owned, regular_stat
import time
from fat import parse_boot

def probe_partitions(image):
    src=Path(image).resolve(strict=True)
    with open_regular(src) as f:
        size=os.fstat(f.fileno()).st_size;candidates=[(0,size,"RAW")]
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
    src=Path(src).resolve(strict=True);target=target_path(target)
    owned=None
    try:
        with open_regular(src) as f:
            if offset<0 or length<=0 or offset+length>os.fstat(f.fileno()).st_size:raise RecoveryError("Неверные границы раздела")
            if shutil.disk_usage(target.parent).free<length:raise RecoveryError("Недостаточно места для временного образа раздела Btrfs")
            with new_file(target) as dst:
                owned=identity(os.fstat(dst.fileno()));f.seek(offset);remaining=length
                while remaining:
                    if cancelled():raise Cancelled("Копирование раздела отменено")
                    chunk=f.read(min(4*1024*1024,remaining))
                    if not chunk:raise RecoveryError("Неожиданный конец образа")
                    dst.write(chunk);remaining-=len(chunk);progress(length-remaining,length,"Копирование раздела Btrfs")
    except BaseException:
        unlink_owned(target,owned);raise

def trusted_system_tool(name):
    """Never look in a dump folder, current directory, or arbitrary PATH."""
    if os.name=="nt":
        candidates=[Path(os.environ.get("SystemRoot","C:/Windows"))/"System32"/name]
    else:
        candidates=[Path(d)/name for d in ("/usr/bin","/usr/sbin","/bin","/sbin")]
    for p in candidates:
        try:
            q=p.resolve(strict=True)
            regular_stat(q)
            if os.access(q,os.X_OK):return str(q)
        except (OSError,RecoveryError):pass
    return None

def explicit_tsk(exe):
    p=Path(exe).expanduser()
    if not p.is_absolute():raise RecoveryError("Укажите абсолютный путь к доверенному tsk_recover")
    p=p.resolve(strict=True);regular_stat(p)
    if p.name.lower() not in ("tsk_recover.exe","tsk_recover"):raise RecoveryError("Выберите именно tsk_recover, а не произвольный скрипт")
    if os.name=="nt" and p.suffix.lower()!=".exe":raise RecoveryError("В Windows требуется tsk_recover.exe")
    if not os.access(p,os.X_OK):raise RecoveryError("Утилита не исполняемая")
    return str(p)

def run_external(args,logpath,cancelled,max_log=64*1024*1024):
    # No shell, no interactive input, no arbitrary environment-driven command lookup.
    if cancelled():raise Cancelled("Операция отменена")
    with new_file(target_path(logpath)) as log:
        proc=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,shell=False)
        try:
            while proc.poll() is None:
                if cancelled():raise Cancelled("Операция отменена; частичные файлы сохранены")
                if os.fstat(log.fileno()).st_size>max_log:raise RecoveryError("Превышен лимит журнала процесса")
                time.sleep(.2)
            if os.fstat(log.fileno()).st_size>max_log:raise RecoveryError("Превышен лимит журнала процесса")
            if proc.returncode:raise RecoveryError(f"Внешняя утилита завершилась кодом {proc.returncode}; проверьте журнал")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()

def restore_tsk(image,destination,exe,typ=None,offset=None,allfiles=False,cancelled=lambda:False):
    if typ not in (None,"ntfs","exfat","ext4"):raise RecoveryError("Неизвестный тип файловой системы")
    src=Path(image).resolve(strict=True);size=regular_stat(src).st_size
    if offset is not None and (type(offset) is not int or offset<0 or offset>=size or offset%512):raise RecoveryError("Смещение TSK должно быть кратно 512 и находиться внутри образа")
    dest=target_path(destination);logpath=target_path(dest.parent/(dest.name+".tsk.log"));binary=explicit_tsk(exe)
    args=[binary,"-e" if allfiles else "-a","-i","raw","-b","512"]
    if typ:args+=["-f",typ]
    if offset is not None:args+=["-o",str(offset//512)]
    args+=[str(src),str(dest)]
    dest.mkdir(mode=0o700);check_directory(dest)
    run_external(args,logpath,cancelled)
    return {"status":"TSK finished — verify recovered files","destination":str(dest),"log":str(logpath)}

def restore_btrfs(image,destination,offset=None,include_snapshots=False,progress=lambda *_:None,cancelled=lambda:False):
    src=Path(image).resolve(strict=True);dest=target_path(destination)
    logpath=target_path(dest.parent/(dest.name+".btrfs.log"))
    matches=[p for p in probe_partitions(src) if p["type"]=="Btrfs" and (offset is None or p["offset"]==offset)]
    if not matches:raise RecoveryError("Не обнаружен Btrfs Superblock. Проверьте раздел или реконструкцию.")
    if len(matches)>1:raise RecoveryError("Найдено несколько Btrfs-разделов. Укажите смещение нужного раздела.")
    p=matches[0]
    if os.name=="nt":
        wsl=trusted_system_tool("wsl.exe")
        if not wsl:raise RecoveryError("Для Btrfs на Windows установите WSL и btrfs-progs в Linux-дистрибутиве")
        def wslpath(path):
            q=subprocess.run([wsl,"--exec","/usr/bin/wslpath","-a","-u",str(path)],stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=30)
            result=q.stdout.decode("utf-8").strip().strip("\x00")
            if not result.startswith("/") or "\n" in result or "\x00" in result:raise RecoveryError("Неверный путь WSL")
            return result
        # Absolute paths inside WSL avoid running a different binary from its PATH.
        prefix=[wsl,"--exec","/usr/bin/btrfs"]; convert=wslpath
    else:
        exe=trusted_system_tool("btrfs")
        if not exe:raise RecoveryError("Установите btrfs-progs в Linux")
        prefix=[exe];convert=str
    with tempfile.TemporaryDirectory(prefix="nand_btrfs_",dir=dest.parent) as tmp:
        volume=src
        if p["offset"] or p["length"]!=regular_stat(src).st_size:
            volume=Path(tmp)/"volume.img"
            slice_volume(src,volume,p["offset"],p["length"],progress,cancelled)
        if cancelled():raise Cancelled("Операция отменена")
        dest.mkdir(mode=0o700);check_directory(dest)
        args=prefix+["restore","-v"]+(["-s"] if include_snapshots else [])+[convert(volume),convert(dest)]
        run_external(args,logpath,cancelled)
        return {"status":"btrfs restore завершён; проверьте журнал и файлы","partition":p,"destination":str(dest),"log":str(logpath)}
