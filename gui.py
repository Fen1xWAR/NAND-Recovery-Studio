"""Native desktop GUI. Python 3.10+ and Tk only; no third-party packages."""
import json, queue, threading, traceback, shutil, subprocess
from dataclasses import fields, asdict
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from recovery import Profile, inspect, reconstruct, RecoveryError
from fat import extract_fat
from demo import generate
from fs_tools import probe_partitions, restore_btrfs
from hardware_probe import scan

class App(tk.Tk):
    def __init__(self):
        super().__init__();self.title("NAND Recovery Studio  •  0.1.0");self.geometry("1060x760");self.minsize(890,660)
        self.configure(bg="#edf1f5");self.paths=[];self.events=queue.Queue();self.stop=threading.Event();self.busy=False
        style=ttk.Style(self);style.theme_use("clam");style.configure("TFrame",background="#edf1f5");style.configure("TLabel",background="#edf1f5",foreground="#203044");style.configure("TLabelframe",background="#edf1f5");style.configure("TLabelframe.Label",background="#edf1f5",foreground="#203044",font=("Segoe UI",10,"bold"));style.configure("Accent.TButton",background="#214d82",foreground="white",padding=7);style.map("Accent.TButton",background=[("active","#3469a5"),("disabled","#9aa8b6")]);style.configure("TButton",padding=5)
        top=tk.Frame(self,bg="#172941",height=70);top.pack(fill="x");top.pack_propagate(False)
        tk.Label(top,text="NAND Recovery Studio",font=("Segoe UI",20,"bold"),bg="#172941",fg="white").pack(anchor="w",padx=20,pady=(8,0))
        tk.Label(top,text="Многокристальное восстановление  •  RAW NAND  /  логический образ  /  файлы",font=("Segoe UI",10),bg="#172941",fg="#b4cbe0").pack(anchor="w",padx=20)
        body=ttk.Frame(self,padding=12);body.pack(fill="both",expand=True)
        self.nb=ttk.Notebook(body);self.nb.pack(fill="both",expand=True);build=ttk.Frame(self.nb,padding=12);ext=ttk.Frame(self.nb,padding=12);self.nb.add(build,text="  1. Реконструкция NAND  ");self.nb.add(ext,text="  2. Извлечение файлов  ")
        build.columnconfigure(0,weight=3);build.columnconfigure(1,weight=2);build.rowconfigure(0,weight=1)
        chips=ttk.LabelFrame(build,text="Дампы чипов / каналов в порядке чтения",padding=8);chips.grid(row=0,column=0,sticky="nsew",padx=(0,8))
        listframe=ttk.Frame(chips);listframe.pack(fill="both",expand=True)
        self.lst=tk.Listbox(listframe,selectmode="extended",font=("Consolas",10),bg="white",fg="#203044",highlightthickness=0,relief="flat");self.lst.pack(side="left",fill="both",expand=True)
        sb=ttk.Scrollbar(listframe,orient="vertical",command=self.lst.yview);sb.pack(side="right",fill="y");self.lst.config(yscrollcommand=sb.set)
        r=ttk.Frame(chips);r.pack(fill="x",pady=(8,0))
        for title,fn in [("Добавить",self.add),("Удалить",self.remove),("↑",lambda:self.move(-1)),("↓",lambda:self.move(1)),("Демо",self.make_demo)]:ttk.Button(r,text=title,command=fn).pack(side="left",padx=2)
        self.chipinfo=ttk.Label(chips,text="0 дампов");self.chipinfo.pack(anchor="w",pady=6)
        pr=ttk.LabelFrame(build,text="Геометрия и алгоритм",padding=8);pr.grid(row=0,column=1,sticky="nsew");pr.columnconfigure(1,weight=1)
        self.vars={f.name:tk.StringVar(value=str(getattr(Profile(),f.name))) for f in fields(Profile)}
        spec=[("Размер страницы, байт","page_size"),("OOB / spare, байт","spare_size"),("Заголовок дампа, байт","header_bytes"),("Режим","mode"),("Страниц в полосе","stripe_pages"),("XOR (hex, необязательно)","xor_hex"),("OOB: смещение LPN","lpn_offset"),("OOB: смещение версии","sequence_offset"),("OOB: логических страниц","logical_pages")]
        for i,(label,k) in enumerate(spec):
            ttk.Label(pr,text=label).grid(row=i,column=0,sticky="w",pady=3,padx=(0,6))
            widget=ttk.Combobox(pr,textvariable=self.vars[k],values=["interleave","concat","oob-map"],state="readonly") if k=="mode" else ttk.Entry(pr,textvariable=self.vars[k],width=16)
            widget.grid(row=i,column=1,sticky="ew",pady=3)
        ttk.Label(pr,text="interleave — циклические полосы; concat — подряд;\noob-map — известные 32-битные LPN и версии.",wraplength=330).grid(row=10,column=0,columnspan=2,sticky="w",pady=5)
        r=ttk.Frame(pr);r.grid(row=11,column=0,columnspan=2,sticky="ew")
        ttk.Button(r,text="Открыть профиль",command=self.load_profile).pack(side="left");ttk.Button(r,text="Сохранить",command=self.save_profile).pack(side="left",padx=4)
        self.output=tk.StringVar();r=ttk.Frame(build);r.grid(row=1,column=0,columnspan=2,sticky="ew",pady=8);self.pathrow(r,"Образ .img",self.output,lambda:self.choose_save(self.output))
        r=ttk.Frame(build);r.grid(row=2,column=0,columnspan=2,sticky="ew")
        self.checkbtn=ttk.Button(r,text="Проверить геометрию",command=self.preflight);self.checkbtn.pack(side="left")
        self.buildbtn=ttk.Button(r,text="Собрать образ SSD",style="Accent.TButton",command=self.build);self.buildbtn.pack(side="right")
        self.img=tk.StringVar();self.dest=tk.StringVar();self.fs=tk.StringVar(value="FAT12/16/32 (встроенный)");self.offset=tk.StringVar();self.tsk=tk.StringVar(value=shutil.which("tsk_recover") or "");self.tskall=tk.BooleanVar(value=False);self.snapshots=tk.BooleanVar(value=False)
        self.pathrow(ext,"Входной образ",self.img,lambda:self.choose_open(self.img))
        self.pathrow(ext,"Новая папка",self.dest,lambda:self.choose_dir_target(self.dest))
        r=ttk.Frame(ext);r.pack(fill="x",pady=8);ttk.Label(r,text="Файловая система",width=22).pack(side="left");ttk.Combobox(r,textvariable=self.fs,values=["FAT12/16/32 (встроенный)","NTFS (TSK)","Btrfs (btrfs-progs / WSL)","Авто (TSK)","exFAT (TSK)","ext4 (TSK)"],state="readonly",width=33).pack(side="left")
        r=ttk.Frame(ext);r.pack(fill="x",pady=8);ttk.Label(r,text="Смещение раздела, байт",width=22).pack(side="left");ttk.Entry(r,textvariable=self.offset,width=20).pack(side="left");ttk.Label(r,text="Пусто = автоопределение").pack(side="left",padx=8)
        self.pathrow(ext,"tsk_recover.exe",self.tsk,lambda:self.choose_open(self.tsk))
        ttk.Checkbutton(ext,text="TSK: включить удалённые файлы (если доступны)",variable=self.tskall).pack(anchor="w",pady=8)
        ttk.Checkbutton(ext,text="Btrfs: включить снимки (snapshots)",variable=self.snapshots).pack(anchor="w",pady=4)
        ttk.Label(ext,text="FAT — встроенный анализатор. NTFS/exFAT/ext4 — внешний пакет The Sleuth Kit. Btrfs — btrfs-progs (Linux или WSL). Внешние утилиты не включены.",wraplength=800).pack(anchor="w",pady=5)
        ttk.Button(ext,text="Найти разделы MBR/GPT",command=self.scan_fs).pack(anchor="w")
        self.extbtn=ttk.Button(ext,text="Извлечь файлы",style="Accent.TButton",command=self.extract);self.extbtn.pack(anchor="e")
        status=ttk.Frame(body);status.pack(fill="x",pady=(8,4));self.status=tk.StringVar(value="Готов к работе");ttk.Label(status,textvariable=self.status).pack(side="left");ttk.Button(status,text="Найти XGecu USB",command=self.find_programmers).pack(side="right",padx=4);self.cancelbtn=ttk.Button(status,text="Отмена",command=self.stop.set,state="disabled");self.cancelbtn.pack(side="right")
        self.progress=ttk.Progressbar(body,maximum=100);self.progress.pack(fill="x");self.log=tk.Text(body,height=7,font=("Consolas",10),bg="#f8fafc",fg="#203044",relief="flat",state="disabled");self.log.pack(fill="both",pady=(8,0))
        self.note("Режим только чтения. Прямое подключение T48/T76 не реализовано — используйте RAW-дампы Xgpro с OOB.")
        self.after(100,self.poll);self.protocol("WM_DELETE_WINDOW",self.close)
    def pathrow(self,parent,label,var,fn):
        r=ttk.Frame(parent);r.pack(fill="x",pady=4);ttk.Label(r,text=label,width=19).pack(side="left");ttk.Entry(r,textvariable=var).pack(side="left",fill="x",expand=True,padx=5);ttk.Button(r,text="Выбрать…",command=fn).pack(side="right")
    def note(self,msg):
        self.log.config(state="normal");self.log.insert("end",str(msg)+"\n");self.log.see("end");self.log.config(state="disabled")
    def refresh(self):
        self.lst.delete(0,"end")
        for i,p in enumerate(self.paths):
            try:size=Path(p).stat().st_size/1024**2
            except OSError:size=0
            self.lst.insert("end",f"{i+1:02d}  {Path(p).name}  ({size:,.1f} MiB)")
        self.chipinfo.config(text=f"{len(self.paths)} дампов")
    def add(self):
        if self.busy:return
        for p in filedialog.askopenfilenames(title="Выберите все дампы"):
            if p not in self.paths:self.paths.append(p)
        self.refresh()
    def remove(self):
        if self.busy:return
        for i in reversed(self.lst.curselection()):del self.paths[i]
        self.refresh()
    def move(self,delta):
        if self.busy:return
        s=self.lst.curselection()
        if len(s)!=1:return
        i=s[0];j=i+delta
        if 0<=j<len(self.paths):self.paths[i],self.paths[j]=self.paths[j],self.paths[i];self.refresh();self.lst.selection_set(j)
    def choose_save(self,v):
        p=filedialog.asksaveasfilename(defaultextension=".img",filetypes=[("RAW image","*.img"),("All files","*.*")])
        if p:v.set(p)
    def choose_open(self,v):
        p=filedialog.askopenfilename()
        if p:v.set(p)
    def choose_dir_target(self,v):
        p=filedialog.askdirectory(title="Выберите родительскую папку")
        if p:v.set(str(Path(p)/"recovered"))
    def profile(self):
        return Profile(**{k:(v.get() if k in ("mode","xor_hex") else int(v.get())) for k,v in self.vars.items()})
    def applyprofile(self,p):
        for k,v in asdict(p).items():self.vars[k].set(str(v))
    def load_profile(self):
        p=filedialog.askopenfilename(filetypes=[("JSON","*.json")])
        if p:
            try:self.applyprofile(Profile(**json.loads(Path(p).read_text(encoding="utf-8"))))
            except Exception as e:messagebox.showerror("Профиль",str(e))
    def save_profile(self):
        p=filedialog.asksaveasfilename(defaultextension=".json")
        if p:
            try:Path(p).write_text(json.dumps(asdict(self.profile()),indent=2),encoding="utf-8")
            except Exception as e:messagebox.showerror("Профиль",str(e))
    def preflight(self):
        try:
            _,counts,n=inspect(self.paths,self.profile());self.note(f"Геометрия OK: {counts}; образ {n:,} байт");self.status.set("Геометрия подтверждена (не содержимое)")
        except Exception as e:messagebox.showerror("Проверка",str(e))
    def make_demo(self):
        if self.busy:return
        p=filedialog.askdirectory(title="Выберите папку для создания demo")
        if not p:return
        try:
            root=Path(generate(Path(p)/"nand_demo"));d=root/"interleave";self.paths=[str(x) for x in sorted(d.glob("chip_*.bin"))];self.applyprofile(Profile(**json.loads((d/"profile.json").read_text())));self.refresh();self.output.set(str(root/"reconstructed.img"));self.dest.set(str(root/"recovered"));self.note(f"Тестовый набор создан: {root}")
        except Exception as e:messagebox.showerror("Демо",str(e))
    def start(self,work,on_success):
        if self.busy:return
        self.busy=True;self.stop.clear();self.progress["value"]=0
        self.status.set("Выполняется…");self.cancelbtn.config(state="normal")
        for b in (self.buildbtn,self.extbtn,self.checkbtn):b.config(state="disabled")
        def run():
            try:self.events.put(("done",work(),on_success))
            except Exception as e:self.events.put(("error",str(e),None))
        threading.Thread(target=run,daemon=True).start()
    def notify(self,n,total,msg):self.events.put(("progress",(n,total,msg),None))
    def build(self):
        try:
            paths=list(self.paths);profile=self.profile();out=self.output.get().strip()
            if not out:raise RecoveryError("Укажите файл образа")
            inspect(paths,profile)
            self.start(lambda:reconstruct(paths,profile,out,self.notify,self.stop.is_set),lambda r:self.img.set(out))
        except Exception as e:messagebox.showerror("Реконструкция",str(e))
    def scan_fs(self):
        try:
            if not self.img.get().strip():raise RecoveryError("Укажите образ")
            found=probe_partitions(self.img.get());self.note(json.dumps(found,ensure_ascii=False,indent=2));self.status.set(f"Найдено разделов: {len(found)}")
            if len(found)==1:
                p=found[0];self.offset.set(str(p["offset"]));typ=p["type"]
                self.fs.set("FAT12/16/32 (встроенный)" if typ.startswith("FAT") else {"Btrfs":"Btrfs (btrfs-progs / WSL)","NTFS":"NTFS (TSK)","exFAT":"exFAT (TSK)","ext (2/3/4)":"ext4 (TSK)"}[typ])
        except Exception as e:messagebox.showerror("Разделы",str(e))
    def extract(self):
        try:
            image=self.img.get().strip();dest=self.dest.get().strip();offset=int(self.offset.get()) if self.offset.get().strip() else None
            if not image or not dest:raise RecoveryError("Укажите образ и новую папку")
            if self.fs.get().startswith("FAT"):
                self.start(lambda:extract_fat(image,dest,offset,self.notify,self.stop.is_set),lambda r:None)
            elif self.fs.get().startswith("Btrfs"):
                snapshots=self.snapshots.get();self.start(lambda:restore_btrfs(image,dest,offset,snapshots,self.notify,self.stop.is_set),lambda r:None)
            else:
                exe=self.tsk.get().strip();typ={"Авто (TSK)":None,"NTFS (TSK)":"ntfs","exFAT (TSK)":"exfat","ext4 (TSK)":"ext4"}[self.fs.get()];allfiles=self.tskall.get()
                if not exe:raise RecoveryError("Укажите установленный tsk_recover")
                if offset is not None and (offset<0 or offset%512):raise RecoveryError("Для TSK смещение кратно 512 байтам")
                def work():
                    out=Path(dest).resolve();src=Path(image).resolve(strict=True)
                    if out.exists():raise RecoveryError("Нужна новая папка")
                    out.mkdir();args=[str(Path(exe).resolve()),"-e" if allfiles else "-a","-i","raw","-b","512"]
                    if typ:args+=["-f",typ]
                    if offset is not None:args+=["-o",str(offset//512)]
                    args +=[str(src),str(out)]
                    # Capture subprocess output to file, avoiding a pipe deadlock.
                    with open(out.parent/(out.name+".tsk.log"),"x",encoding="utf-8") as log:
                        proc=subprocess.Popen(args,stdout=log,stderr=subprocess.STDOUT)
                        while proc.poll() is None:
                            if self.stop.wait(.2):proc.terminate();proc.wait();raise RecoveryError("TSK отменён; частичные файлы сохранены")
                    if proc.returncode:raise RecoveryError(f"TSK завершился кодом {proc.returncode}; проверьте журнал")
                    return {"status":"TSK finished","destination":str(out)}
                self.start(work,lambda r:None)
        except Exception as e:messagebox.showerror("Извлечение",str(e))
    def poll(self):
        try:
            while True:
                k,v,cb=self.events.get_nowait()
                if k=="progress":
                    n,total,msg=v;self.status.set(msg)
                    if total:self.progress["value"]=100*n/total
                else:
                    self.busy=False;self.cancelbtn.config(state="disabled")
                    for b in (self.buildbtn,self.extbtn,self.checkbtn):b.config(state="normal")
                    if k=="done":
                        self.progress["value"]=100;self.status.set("Выполнено — проверьте отчёт");self.note(json.dumps(v,ensure_ascii=False,indent=2));cb(v)
                    else:self.status.set("Операция остановлена");self.note(v);messagebox.showerror("Операция остановлена",v)
        except queue.Empty:pass
        self.after(100,self.poll)
    def find_programmers(self):
        if self.busy:return
        try:
            r=scan();self.note(json.dumps(r,ensure_ascii=False,indent=2));self.status.set(f"USB-устройств XGecu: {len(r['devices'])} (чтение NAND пока недоступно)")
        except Exception as e:messagebox.showerror("USB",str(e))
    def close(self):
        if self.busy:
            messagebox.showinfo("Операция выполняется","Нажмите «Отмена» и дождитесь завершения.");return
        self.destroy()
if __name__=="__main__":App().mainloop()
