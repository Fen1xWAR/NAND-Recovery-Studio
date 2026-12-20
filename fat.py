"""Read-only FAT12/16/32 filesystem extraction, with bounded traversal."""
from __future__ import annotations
import json, os, re, struct
from pathlib import Path
from recovery import RecoveryError, Cancelled
u16=lambda b,i:struct.unpack_from("<H",b,i)[0]
u32=lambda b,i:struct.unpack_from("<I",b,i)[0]

def parse_boot(b,available):
    if len(b)<512 or b[510:512]!=b"\x55\xaa" or b[0] not in (0xEB,0xE9): return None
    sec=u16(b,11); spc=b[13]; reserved=u16(b,14); fats=b[16]; roots=u16(b,17); total=u16(b,19) or u32(b,32); fatsize=u16(b,22) or u32(b,36)
    if sec not in (512,1024,2048,4096) or not spc or spc&(spc-1) or spc>128 or not reserved or not 1<=fats<=4 or not fatsize or not total or total*sec>available: return None
    rootsecs=(roots*32+sec-1)//sec
    data=reserved+fats*fatsize+rootsecs
    if data>=total: return None
    clusters=(total-data)//spc
    bits=12 if clusters<4085 else 16 if clusters<65525 else 32
    if (bits==32 and (roots or u16(b,22))) or (bits!=32 and (not roots or not u16(b,22))): return None
    if ((clusters+2)*bits+7)//8 > fatsize*sec: return None
    return dict(sec=sec,spc=spc,reserved=reserved,fats=fats,roots=roots,total=total,fatsize=fatsize,rootsecs=rootsecs,data=data,clusters=clusters,bits=bits,rootcluster=u32(b,44) if bits==32 else 0)

def locate(f,size,offset=None):
    if size<512: raise RecoveryError("Образ слишком мал")
    def probe(o):
        if o<0 or o+512>size:return None
        f.seek(o); return parse_boot(f.read(512),size-o)
    if offset is not None:
        p=probe(offset)
        if not p: raise RecoveryError("По указанному смещению FAT не обнаружена")
        return offset,p
    p=probe(0)
    if p:return 0,p
    f.seek(0); mbr=f.read(512)
    if mbr[510:512]!=b"\x55\xaa":raise RecoveryError("FAT не обнаружена. Проверьте геометрию, порядок чипов и смещение.")
    offsets=[]
    for i in range(4):
        e=mbr[446+16*i:462+16*i]
        if e[4] in (1,4,6,0x0b,0x0c,0x0e,0x11,0x14,0x16,0x1b,0x1c,0x1e): offsets.append(u32(e,8)*512)
    if any(mbr[450+16*i]==0xee for i in range(4)):
        for ss in (512,4096):
            f.seek(ss); g=f.read(ss)
            if g[:8]!=b"EFI PART":continue
            entries=struct.unpack_from("<Q",g,72)[0]; n=u32(g,80); es=u32(g,84)
            if not (128<=es<=4096 and 0<n<=4096):continue
            for i in range(n):
                f.seek(entries*ss+i*es); en=f.read(es)
                if len(en)<56 or en[:16]==b"\0"*16:continue
                offsets.append(struct.unpack_from("<Q",en,32)[0]*ss)
    for o in offsets:
        p=probe(o)
        if p:return o,p
    raise RecoveryError("FAT12/16/32 не обнаружена. Для NTFS, exFAT, ext4 используйте внешний TSK или проверьте смещение.")

class FAT:
    def __init__(self,f,offset,p):
        self.f=f; self.o=offset; self.p=p; self.cs=p["sec"]*p["spc"]; self.maxc=p["clusters"]+1
        self.fato=offset+p["reserved"]*p["sec"]
        self.datao=offset+p["data"]*p["sec"]
    def read(self,off,n):
        self.f.seek(off); b=self.f.read(n)
        if len(b)!=n: raise RecoveryError("Неожиданный конец образа")
        return b
    def next(self,c):
        if self.p["bits"]==12:
            v=u16(self.read(self.fato+c+c//2,2),0); v=v>>4 if c&1 else v&0xfff; end=0xff8
        elif self.p["bits"]==16:v=u16(self.read(self.fato+c*2,2),0); end=0xfff8
        else:v=u32(self.read(self.fato+c*4,4),0)&0xfffffff; end=0xffffff8
        return None if v>=end else v
    def chain(self,c):
        visited=set()
        while c is not None:
            if not 2<=c<=self.maxc or c in visited:raise RecoveryError("Повреждённая или циклическая цепочка FAT")
            visited.add(c);yield c;c=self.next(c)
    def cluster(self,c):return self.read(self.datao+(c-2)*self.cs,self.cs)
    def directory(self,c=None):
        if c is None and self.p["bits"]!=32:
            blocks=[self.read(self.o+(self.p["reserved"]+self.p["fats"]*self.p["fatsize"])*self.p["sec"],self.p["roots"]*32)]
        else:
            blocks=(self.cluster(x) for x in self.chain(self.p["rootcluster"] if c is None else c))
        lfn=[]
        for block in blocks:
            for i in range(0,len(block),32):
                e=block[i:i+32]
                if len(e)<32:return
                if e[0]==0:return
                if e[0]==0xe5:lfn=[];continue
                if e[11]==0xf:lfn.append(e);continue
                if e[11]&8:lfn=[];continue
                base=e[:8].rstrip(b" ");ext=e[8:11].rstrip(b" ")
                if base and base[0]==5:base=b"\xe5"+base[1:]
                name=(base+(b"."+ext if ext else b"")).decode("cp437",errors="replace")
                if name in (".",".."):lfn=[];continue
                # Validate LFN ordinal sequence and checksum; otherwise fall back to short name.
                chk=0
                for v in e[:11]:chk=(((chk&1)<<7)+(chk>>1)+v)&255
                if lfn and len(lfn)<=20 and lfn[0][0]==(0x40|len(lfn)) and all((v[0]&31)==len(lfn)-j and v[13]==chk for j,v in enumerate(lfn)):
                    raw=b"".join(v[1:11]+v[14:26]+v[28:32] for v in reversed(lfn))
                    name=raw.decode("utf-16le",errors="replace").split("\0",1)[0].rstrip("\uffff") or name
                lfn=[]
                cl=u16(e,26)|((u16(e,20)&0xfff)<<16 if self.p["bits"]==32 else 0)
                yield name,bool(e[11]&16),cl,u32(e,28)

def safe(name):
    name=re.sub(r'[<>:"/\\|?*\x00-\x1f]',"_",name).strip(" .")
    if not name or name in (".",".."):name="_unnamed"
    if name.split(".")[0].upper() in {"CON","PRN","AUX","NUL",*(f"COM{i}" for i in range(1,10)),*(f"LPT{i}" for i in range(1,10))}:name="_"+name
    return name[:160]

def extract_fat(image,destination,offset=None,progress=lambda *_:None,cancelled=lambda:False):
    image=Path(image).resolve(strict=True); dest=Path(destination).resolve()
    if dest.exists():raise RecoveryError("Папка извлечения должна быть новой")
    with open(image,"rb") as f:
        o,p=locate(f,image.stat().st_size,offset)
        fat=FAT(f,o,p); dest.mkdir()
        result={"filesystem":"FAT"+str(p["bits"]),"offset":o,"files":0,"directories":0,"bytes":0,"errors":[]}
        visited=set()
        def visit(c,folder,depth=0):
            if depth>64:raise RecoveryError("Слишком глубокая вложенность")
            if c is not None:
                if c in visited:raise RecoveryError("Повторная ссылка на каталог")
                visited.add(c)
            used={"_recovery_report.json"} if depth==0 else set()
            for name,isdir,cl,size in fat.directory(c):
                if cancelled():raise Cancelled("Извлечение отменено")
                s=safe(name);candidate=s;idx=1
                while candidate.casefold() in used or (folder/candidate).exists():
                    candidate=f"{s}_{idx}";idx+=1
                used.add(candidate.casefold()); target=folder/candidate
                try:
                    if isdir:
                        if cl<2:raise RecoveryError("Неверный адрес каталога")
                        target.mkdir();result["directories"]+=1;visit(cl,target,depth+1)
                    else:
                        remaining=size
                        with open(target,"xb") as out:
                            if size:
                                for k in fat.chain(cl):
                                    if cancelled():raise Cancelled("Извлечение отменено")
                                    data=fat.cluster(k)[:remaining];out.write(data);remaining-=len(data)
                                    if not remaining:break
                            if remaining:raise RecoveryError("Цепочка короче указанного размера файла")
                        result["files"]+=1;result["bytes"]+=size
                        progress(result["files"],0,str(target.relative_to(dest)))
                except Cancelled:
                    if not isdir and target.exists():target.unlink()
                    raise
                except (OSError,RecoveryError) as e:
                    result["errors"].append({"path":str(target.relative_to(dest)),"error":str(e)})
                    if not isdir and target.exists():target.unlink()
        try:visit(None,dest)
        except Cancelled:result["cancelled"]=True
        except (OSError,RecoveryError) as e:result["errors"].append({"path":".","error":str(e)})
        with open(dest/"_recovery_report.json","x",encoding="utf-8") as r:json.dump(result,r,ensure_ascii=False,indent=2)
        return result
