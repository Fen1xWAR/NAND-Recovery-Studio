"""Read-only acquisition via the native Rust USB worker; never calls Xgpro.

The bridge is a trusted locally built executable, not downloaded or installed
automatically. Only fixed verbs and argument positions are accepted.
"""
from __future__ import annotations
import hashlib, json, os, queue, re, shutil, subprocess, tempfile, threading, time
from pathlib import Path
from safety import (RecoveryError, Cancelled, target_path, new_file, open_regular,
                    regular_stat, fingerprint, identity, unlink_owned, check_directory)

MODELS = ("T48", "T56", "T76")
ABI = 2
MAX_BYTES = 2**32-1
MAX_LINE = 65536
T48_PROFILE = dict(chip="W25N01GVZEIG@WSON8-T48",chip_id="0x00efaa21",page_size=2048,
                   spare_size=64,pages_per_block=64,blocks=1024,bytes=138412032)
EXE = "nand-studio-reader.exe" if os.name == "nt" else "nand-studio-reader"

def default_reader():
    base = Path(__file__).resolve().parent
    for p in (base/"bin"/EXE, base/"native-reader"/"target"/"release"/EXE):
        if p.is_file(): return str(p)
    return ""

def trusted_reader(value):
    p = Path(value).expanduser()
    if not p.is_absolute() or p.name.lower() != EXE.lower():
        raise RecoveryError(f"Укажите абсолютный путь к доверенному {EXE}")
    regular_stat(p)
    return p.resolve(strict=True)

def validate_model(model):
    if model not in MODELS: raise RecoveryError("Неизвестная модель программатора")
    return model

def validate_chip(row):
    if not isinstance(row, dict): raise RecoveryError("Неверная запись каталога")
    name = row.get("chip")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._@()+/,#\-]{0,99}",name):
        raise RecoveryError("Недопустимое имя микросхемы")
    fields = ("page_size","spare_size","pages_per_block","blocks","bytes")
    if any(type(row.get(k)) is not int for k in fields):
        raise RecoveryError("Геометрия не определена")
    p,s,ppb,b,n = (row[k] for k in fields)
    if not (512<=p<=32768 and p&(p-1)==0 and 1<=s<=8192 and 1<=ppb<=1024
            and 1<=b<=65535 and 0<n<=MAX_BYTES and (p+s)*ppb*b==n
            and (p+s)*ppb<=32*1024*1024):
        raise RecoveryError("Неподдерживаемая геометрия или размер NAND")
    chip_id = row.get("chip_id")
    if not isinstance(chip_id,str) or not re.fullmatch(r"0x[0-9a-fA-F]{8}",chip_id) or int(chip_id,16) in (0,0xffffffff):
        raise RecoveryError("Каталог не содержит проверяемый ID чипа")
    return {k:row[k] for k in ("chip","chip_id",*fields)}

def clean_env():
    return {k:v for k,v in os.environ.items()
            if not k.upper().startswith(("MINIPRO_","T76_","RUST_LOG","RUST_BACKTRACE","LD_PRELOAD","DYLD_"))}

def _process(exe, args, cwd, *, cancel=lambda:False, progress=lambda *_:None, marker=None,
             timeout=45, idle=180):
    # Read bounded JSON-lines in a worker; no full stdout/stderr buffering.
    q=queue.Queue(maxsize=256); done=threading.Event()
    kwargs={"shell":False,"cwd":str(cwd),"stdin":subprocess.DEVNULL,
            "stdout":subprocess.PIPE,"stderr":subprocess.STDOUT,"env":clean_env()}
    if os.name=="nt": kwargs["creationflags"]=subprocess.CREATE_NO_WINDOW
    proc=subprocess.Popen([str(exe),*map(str,args)],**kwargs)
    def reader():
        try:
            while not done.is_set():
                line=proc.stdout.readline(MAX_LINE+1)
                if not line:break
                if len(line)>MAX_LINE:
                    line=b"NRS_JSON "+b'{"event":"error","message":"Driver output line too long"}'
                while not done.is_set():
                    try:q.put(line,timeout=.1);break
                    except queue.Full:pass
        finally:
            while not done.is_set():
                try:q.put(None,timeout=.1);break
                except queue.Full:pass
    t=threading.Thread(target=reader,daemon=True);t.start()
    start=last=time.monotonic(); requested=None; terminal=[]; errors=[]; logs=[]
    try:
        eof=False
        while not eof:
            now=time.monotonic()
            if cancel() and requested is None:
                requested=now
                if marker is not None:
                    with new_file(marker):pass
                    progress(0,0,"Запрошена остановка; ожидаем завершения безопасного блока")
                else:raise Cancelled("Операция отменена")
            if requested is not None and now-requested>60:
                raise Cancelled("Драйвер не завершил обмен. Отключите программатор от USB перед повтором.")
            if now-start>timeout or now-last>idle:
                raise RecoveryError("Тайм-аут драйвера; отключите программатор от USB перед повтором.")
            try:item=q.get(timeout=.1)
            except queue.Empty:continue
            if item is None:eof=True;continue
            last=time.monotonic()
            line=item.decode("utf-8","replace").strip()
            if not line.startswith("NRS_JSON "):
                logs=(logs+[line[:300]])[-8:];continue
            try:r=json.loads(line[9:])
            except ValueError:raise RecoveryError("Некорректный протокол драйвера")
            if not isinstance(r,dict):raise RecoveryError("Некорректное сообщение драйвера")
            ev=r.get("event")
            if ev=="progress":
                n,total=r.get("done"),r.get("total")
                if type(n) is not int or type(total) is not int or not 0<=n<=total<=MAX_BYTES:
                    raise RecoveryError("Некорректный прогресс")
                progress(n,total,str(r.get("message","Чтение"))[:120])
            elif ev=="error":errors=(errors+[str(r.get("message","Ошибка драйвера"))[:1000]])[-4:]
            else:
                if len(terminal)>=1:raise RecoveryError("Повтор ответа драйвера")
                terminal.append(r)
        rc=proc.wait(timeout=5)
        if requested is not None or cancel():raise Cancelled("Чтение отменено; неполный дамп не добавлен.")
        if rc or errors:raise RecoveryError("; ".join(errors or logs or [f"Код драйвера: {rc}"]))
        if len(terminal)!=1:raise RecoveryError("Драйвер не подтвердил завершение")
        return terminal[0]
    finally:
        done.set()
        if proc.poll() is None:
            proc.kill()
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:pass
        proc.stdout.close()

class NativeReader:
    def __init__(self, path, process=_process):
        self.exe=trusted_reader(path)
        self.process=process
    def _invoke(self, args, cwd, **kw):
        return self.process(self.exe,args,cwd,**kw)
    def _check(self,cwd,cancel=lambda:False):
        r=self._invoke(["version"],cwd,cancel=cancel)
        if r.get("event")!="version" or r.get("abi")!=ABI or r.get("driver")!="minipro-core 0.16.0":
            raise RecoveryError("Несовместимый USB-драйвер; используйте актуальную сборку NAND Studio")
    def probe(self, cancel=lambda:False):
        with tempfile.TemporaryDirectory(prefix="nrs-probe-") as tmp:
            self._check(tmp,cancel)
            r=self._invoke(["probe"],tmp,cancel=cancel)
        if r.get("event")!="probe":raise RecoveryError("Драйвер не вернул модель")
        model=validate_model(r.get("model"))
        return {"model":model,"firmware":str(r.get("firmware",""))[:80],
                "raw_nand_candidate":model in ("T48","T76") and r.get("raw_nand_candidate") is True}
    def search(self, model, marking, cancel=lambda:False):
        validate_model(model)
        if not isinstance(marking,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._@()+/,#\-]{2,99}",marking):
            raise RecoveryError("Введите не менее трёх символов маркировки NAND")
        with tempfile.TemporaryDirectory(prefix="nrs-search-") as tmp:
            self._check(tmp,cancel)
            r=self._invoke(["search",model,marking],tmp,cancel=cancel)
        if r.get("event")!="catalog" or not isinstance(r.get("chips"),list) or len(r["chips"])>100:
            raise RecoveryError("Некорректный каталог NAND")
        return [validate_chip(row) for row in r["chips"]]
    def read(self, model, row, algorithm, output, progress=lambda *_:None, cancel=lambda:False, *, sample=False):
        validate_model(model)
        row=validate_chip(row)
        t48=model=="T48"
        if t48:
            if row!=T48_PROFILE:
                raise RecoveryError("T48: нативное чтение только W25N01GVZEIG@WSON8-T48")
            algorithm="-"
        elif model=="T76" and not sample:
            algorithm=Path(algorithm).expanduser()
            if not algorithm.is_absolute() or algorithm.name.lower()!="algorithm.xml":
                raise RecoveryError("Укажите доверенный файл algorithm.xml для T76")
            regular_stat(algorithm)
            algorithm=algorithm.resolve(strict=True)
        else:raise RecoveryError("Данный режим нативного чтения не поддерживается")
        size=row["page_size"]+row["spare_size"] if sample else row["bytes"]
        out=target_path(output); report=target_path(out.with_name(out.name+".report.json"))
        root=check_directory(out.parent)
        # One temporary image + final exclusive copy support NTFS/ext4/exFAT.
        if shutil.disk_usage(out.parent).free < size*2+1024*1024:
            raise RecoveryError("Недостаточно места: необходимо примерно два размера RAW-дампа")
        if cancel():raise Cancelled("Чтение отменено до подачи питания")
        owned=report_owned=None
        try:
            with tempfile.TemporaryDirectory(prefix=".nrs-read-",dir=out.parent) as tmp:
                tmp=Path(tmp);raw=tmp/"physical.bin";marker=tmp/"cancel"
                self._check(tmp,cancel)
                probe=self._invoke(["probe"],tmp,cancel=cancel)
                if probe.get("event")!="probe" or probe.get("model")!=model or probe.get("raw_nand_candidate") is not True:
                    raise RecoveryError("Подключён не выбранный программатор или NAND недоступна")
                progress(0,size,"Проверка ID, инициализация NAND")
                r=self._invoke(["sample" if sample else "read",model,row["chip"],algorithm,raw,marker,
                    row["page_size"],row["spare_size"],row["bytes"]],tmp,
                    cancel=cancel,progress=progress,marker=marker,timeout=(3600 if sample else 30*24*3600 if t48 else 24*3600),idle=180)
                if (r.get("event")!="complete" or r.get("model")!=model or
                    r.get("layout")!="physical-page+spare" or
                    any(r.get(k)!=row[k] for k in ("chip","page_size","spare_size","pages_per_block","blocks")) or r.get("bytes")!=size or
                    (t48 and (r.get("backend")!="t48-spi-bitbang" or r.get("complete_chip") is not (not sample) or r.get("verified_first_page") is not True))):
                    raise RecoveryError("Драйвер вернул неполную или изменённую геометрию")
                def norm(v):
                    if not isinstance(v,str) or not re.fullmatch(r"0x[0-9a-fA-F]{8}",v):return None
                    n=int(v,16)
                    if not n or n==0xffffffff:return None
                    while n<0x01000000:n<<=8
                    return n
                if (norm(r.get("chip_id")) is None or norm(r.get("chip_id"))!=norm(row["chip_id"]) or
                    (t48 and r.get("chip_id")!=T48_PROFILE["chip_id"])):
                    raise RecoveryError("Драйвер не подтвердил ID микросхемы")
                if cancel():raise Cancelled("Чтение отменено")
                check_directory(out.parent,root)
                sha=hashlib.sha256(); copied=0; all_ff=True;all_zero=True
                with open_regular(raw) as src:
                    before=os.fstat(src.fileno())
                    if before.st_size != size or before.st_nlink!=1:raise RecoveryError("Неполный RAW с OOB")
                    with new_file(out) as dst:
                        owned=identity(os.fstat(dst.fileno()))
                        while data:=src.read(4*1024*1024):
                            if cancel():raise Cancelled("Сохранение отменено")
                            sha.update(data);dst.write(data);copied+=len(data)
                            all_ff=all_ff and data.count(255)==len(data)
                            all_zero=all_zero and data.count(0)==len(data)
                            progress(copied,size,"Сохранение и SHA-256")
                        if copied!=size or fingerprint(os.fstat(src.fileno()))!=fingerprint(before):
                            raise RecoveryError("Дамп изменился во время сохранения")
                        dst.flush();os.fsync(dst.fileno())
                result={**row,"bytes":size,"chip_bytes":row["bytes"],"complete_chip":not sample,
                    "event":"sample" if sample else "acquired","model":model,"firmware":str(r.get("firmware",""))[:80],
                    "actual_chip_id":r["chip_id"],"sha256":sha.hexdigest(),"file":out.name,
                    "layout":"physical-page+spare","hardware_status":"experimental",
                    "uniform_data":bool(all_ff or all_zero),"verified_repeated_read":False,
                    "verified_first_page":t48,"backend":"t48-spi-bitbang" if t48 else "t76-native"}
                check_directory(out.parent,root)
                with new_file(report,"w") as f:
                    report_owned=identity(os.fstat(f.fileno()));json.dump(result,f,ensure_ascii=False,indent=2)
                return {**result,"output_path":str(out),"report_path":str(report)}
        except BaseException:
            unlink_owned(out,owned);unlink_owned(report,report_owned);raise

def import_vendor_dump(model, row, source, output, progress=lambda *_:None, cancel=lambda:False):
    """Import an operator-verified Xgpro Hard Copy; never controls chip power."""
    validate_model(model);row=validate_chip(row)
    srcpath=Path(source).expanduser().absolute()
    out=target_path(output);report=target_path(out.with_name(out.name+".report.json"))
    root=check_directory(out.parent);owned=report_owned=None
    if shutil.disk_usage(out.parent).free < row["bytes"]+1024*1024:
        raise RecoveryError("Недостаточно места для копии дампа")
    try:
        with open_regular(srcpath) as src:
            before=os.fstat(src.fileno());before_path=regular_stat(srcpath)
            if before.st_size!=row["bytes"] or before.st_nlink!=1:
                raise RecoveryError("Размер файла не совпадает с полной NAND + OOB; проверьте Hard Copy")
            sha=hashlib.sha256();copied=0;all_ff=True;all_zero=True
            if cancel():raise Cancelled("Импорт отменён")
            with new_file(out) as dst:
                owned=identity(os.fstat(dst.fileno()))
                while data:=src.read(4*1024*1024):
                    if cancel():raise Cancelled("Импорт отменён")
                    dst.write(data);sha.update(data);copied+=len(data)
                    all_ff=all_ff and data.count(255)==len(data)
                    all_zero=all_zero and data.count(0)==len(data)
                    progress(copied,row["bytes"],"Копирование RAW и SHA-256")
                dst.flush();os.fsync(dst.fileno())
                if (copied!=row["bytes"] or fingerprint(os.fstat(src.fileno()))!=fingerprint(before)
                    or fingerprint(regular_stat(srcpath))!=fingerprint(before_path)):
                    raise RecoveryError("Исходный дамп изменился")
        result={**row,"event":"acquired","model":model,"firmware":"not_checked",
            "actual_chip_id":None,"sha256":sha.hexdigest(),"file":out.name,
            "layout":"operator-confirmed-physical-page+spare","hardware_status":"vendor_import",
            "uniform_data":bool(all_ff or all_zero),"verified_repeated_read":False}
        check_directory(out.parent,root)
        with new_file(report,"w") as f:
            report_owned=identity(os.fstat(f.fileno()));json.dump(result,f,ensure_ascii=False,indent=2)
        return {**result,"output_path":str(out),"report_path":str(report)}
    except BaseException:
        unlink_owned(out,owned);unlink_owned(report,report_owned);raise
