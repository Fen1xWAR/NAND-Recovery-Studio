"""NAND Recovery Studio 0.1 — read-only raw NAND acquisition post-processor."""
from __future__ import annotations
import argparse, array, hashlib, json, os, struct, time
from pathlib import Path
from dataclasses import dataclass, asdict

VERSION = "0.1.0"
class RecoveryError(Exception): pass
class Cancelled(RecoveryError): pass

@dataclass
class Profile:
    page_size: int = 2048
    spare_size: int = 64
    header_bytes: int = 0
    mode: str = "interleave"
    stripe_pages: int = 1
    xor_hex: str = ""
    lpn_offset: int = 0
    sequence_offset: int = 4
    logical_pages: int = 0

def check_profile(p):
    for k in ("page_size","spare_size","header_bytes","stripe_pages","lpn_offset","sequence_offset","logical_pages"):
        if type(getattr(p,k)) is not int: raise RecoveryError(f"{k}: требуется целое число")
    if p.page_size < 512 or p.page_size > 65536 or p.page_size % 512: raise RecoveryError("Размер страницы: 512–65536, кратный 512")
    if not 0 <= p.spare_size <= 8192 or p.header_bytes < 0: raise RecoveryError("Неверный размер OOB/заголовка")
    if p.mode not in ("interleave","concat","oob-map"): raise RecoveryError("Неизвестный режим")
    if not 1 <= p.stripe_pages <= 65536: raise RecoveryError("Неверная ширина полосы")
    if p.mode == "oob-map":
        if not 1 <= p.logical_pages <= 16_000_000: raise RecoveryError("OOB: число логических страниц от 1 до 16 000 000 (лимит прототипа)")
        if not (0 <= p.lpn_offset <= p.spare_size-4 and 0 <= p.sequence_offset <= p.spare_size-4 and abs(p.lpn_offset-p.sequence_offset)>=4): raise RecoveryError("OOB: запишите разные непересекающиеся смещения 4-байтовых LPN и версии")
    try: return bytes.fromhex(p.xor_hex)
    except ValueError: raise RecoveryError("XOR: введите hex-байты, например A5 FF")

def inspect(paths, p):
    check_profile(p)
    if not paths: raise RecoveryError("Добавьте все дампы NAND в правильном порядке")
    paths=[Path(x).expanduser().resolve(strict=True) for x in paths]
    if len(set(paths)) != len(paths): raise RecoveryError("Один и тот же файл добавлен дважды")
    stride=p.page_size+p.spare_size
    sizes=[]
    for path in paths:
        if not path.is_file(): raise RecoveryError(f"Не файл: {path}")
        n=path.stat().st_size-p.header_bytes
        if n<=0 or n%stride: raise RecoveryError(f"{path.name}: размер после заголовка не кратен {stride}; проверьте геометрию")
        sizes.append(n//stride)
    if p.mode=="interleave" and len(set(sizes))!=1: raise RecoveryError("Для чередования дампы должны содержать одинаковое число страниц. Проверьте полноту каждого чипа.")
    pages=p.logical_pages if p.mode=="oob-map" else sum(sizes)
    return paths,sizes,pages*p.page_size

def xor_page(data,key):
    if not key: return data
    if len(key)==1:
        return data.translate(bytes(i^key[0] for i in range(256)))
    # repeat the key from the start of each physical page; no proprietary descrambling
    mask=(key*((len(data)+len(key)-1)//len(key)))[:len(data)]
    return (int.from_bytes(data,"little")^int.from_bytes(mask,"little")).to_bytes(len(data),"little")

def reconstruct(paths, profile, output, progress=lambda *_:None, cancelled=lambda:False):
    p=profile; key=check_profile(p)
    paths,counts,logical_bytes=inspect(paths,p)
    out=Path(output).expanduser().resolve()
    if out.exists(): raise RecoveryError("Выходной файл уже существует. Выберите новое имя.")
    if not out.parent.is_dir(): raise RecoveryError("Выходная папка не существует")
    report_path=Path(str(out)+".report.json")
    if report_path.exists(): raise RecoveryError("Отчёт с таким именем уже существует")
    from shutil import disk_usage
    if disk_usage(out.parent).free < logical_bytes: raise RecoveryError("Недостаточно места для полного логического образа")
    total=sum(counts); now=time.monotonic(); done=0
    report={"version":VERSION,"profile":asdict(p),"chips":[{"path":str(f),"pages":n} for f,n in zip(paths,counts)],"logical_bytes":logical_bytes,"physical_pages":total,"pages_written":0,"missing_pages":0,"stale_pages":0,"duplicate_pages":0,"conflicting_pages":0,"invalid_lpn":0,"empty_pages":0,"status":"incomplete","warnings":[]}
    files=[]; created=False; stride=p.page_size+p.spare_size
    last=0
    def track(force=False):
        nonlocal last
        if cancelled(): raise Cancelled("Операция отменена")
        if force or done-last>=512:
            progress(done,total,f"Обработано {done:,} / {total:,} страниц")
            last=done
    def read_page(i):
        raw=files[i].read(stride)
        if len(raw)!=stride: raise RecoveryError(f"Дамп {paths[i].name} изменился или чтение прервано")
        return raw[:p.page_size],raw[p.page_size:]
    try:
        # Open all inputs in binary read-only mode. 'xb' never replaces an existing file.
        for f in paths:
            h=open(f,"rb"); files.append(h); h.seek(p.header_bytes)
        with open(out,"x+b",buffering=1024*1024) as dst:
            created=True
            if p.mode=="oob-map":
                dst.truncate(logical_bytes)
                seen=bytearray(p.logical_pages)
                versions=array.array("I",[0])*p.logical_pages
                for i,n in enumerate(counts):
                    for j in range(n):
                        track(); data,oob=read_page(i); done+=1
                        lpn=struct.unpack_from("<I",oob,p.lpn_offset)[0]
                        gen=struct.unpack_from("<I",oob,p.sequence_offset)[0]
                        if lpn==0xffffffff: report["empty_pages"]+=1; continue
                        if lpn>=p.logical_pages: report["invalid_lpn"]+=1; continue
                        if seen[lpn] and gen<versions[lpn]: report["stale_pages"]+=1; continue
                        data=xor_page(data,key)
                        if seen[lpn] and gen==versions[lpn]:
                            dst.seek(lpn*p.page_size)
                            if dst.read(p.page_size)==data: report["duplicate_pages"]+=1
                            else: report["conflicting_pages"]+=1
                            continue
                        if seen[lpn]: report["stale_pages"]+=1
                        else: report["pages_written"]+=1
                        seen[lpn]=1; versions[lpn]=gen
                        dst.seek(lpn*p.page_size); dst.write(data)
                report["missing_pages"]=p.logical_pages-report["pages_written"]
                if report["missing_pages"]: report["warnings"].append("Missing logical pages are zero-filled, NOT recovered data.")
                if report["conflicting_pages"]: report["warnings"].append("Same LPN/version conflicts: first observed copy kept, content unverified.")
                if report["invalid_lpn"]: report["warnings"].append("Some physical pages had invalid logical addresses; verify profile.")
            else:
                def copy_one(i):
                    nonlocal done
                    track(); data,_=read_page(i); dst.write(xor_page(data,key)); done+=1; report["pages_written"]+=1
                if p.mode=="concat":
                    for i,n in enumerate(counts):
                        for _ in range(n): copy_one(i)
                else:
                    for start in range(0,counts[0],p.stripe_pages):
                        n=min(p.stripe_pages,counts[0]-start)
                        for i in range(len(files)):
                            for _ in range(n): copy_one(i)
            track(True); dst.flush(); os.fsync(dst.fileno())
        h=hashlib.sha256()
        with open(out,"rb") as f:
            while chunk:=f.read(4*1024*1024):
                if cancelled(): raise Cancelled("Хеширование отменено")
                h.update(chunk)
        report["sha256"]=h.hexdigest()
        report["status"]="partial" if any(report[k] for k in ("missing_pages","conflicting_pages","invalid_lpn")) else "reconstructed_unverified"
        report["warnings"].append("No ECC/LDPC correction, controller-specific FTL, cryptographic decryption or bad-block remapping. Verify data independently.")
        report["seconds"]=round(time.monotonic()-now,3)
        with open(report_path,"x",encoding="utf-8") as f: json.dump(report,f,indent=2,ensure_ascii=False)
        return report
    except BaseException:
        if created:
            # Remove unfinished destination only; never modify input dumps.
            try: out.unlink()
            except OSError: pass
        raise
    finally:
        for f in files: f.close()

def main():
    parser=argparse.ArgumentParser(description="NAND Recovery Studio: multi-chip RAW reconstruction")
    sub=parser.add_subparsers(dest="cmd",required=True)
    b=sub.add_parser("build"); b.add_argument("--profile",required=True); b.add_argument("--output",required=True); b.add_argument("chips",nargs="+")
    f=sub.add_parser("extract-fat"); f.add_argument("image"); f.add_argument("destination"); f.add_argument("--offset",type=int)
    d=sub.add_parser("demo"); d.add_argument("folder")
    a=parser.parse_args()
    if a.cmd=="build":
        p=Profile(**json.loads(Path(a.profile).read_text(encoding="utf-8")))
        print(json.dumps(reconstruct(a.chips,p,a.output,lambda d,t,s:print(s) if d==t else None),indent=2,ensure_ascii=False))
    elif a.cmd=="extract-fat":
        from fat import extract_fat
        print(json.dumps(extract_fat(a.image,a.destination,a.offset),indent=2,ensure_ascii=False))
    else:
        from demo import generate
        print(generate(a.folder))
if __name__=="__main__":
    try: main()
    except (OSError,ValueError,RecoveryError) as e:
        print(f"ERROR: {e}"); raise SystemExit(1)
