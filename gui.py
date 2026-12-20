"""Native desktop GUI. Python 3.10+ and Tk only; no third-party packages."""
import json, queue, threading, subprocess, sys
from dataclasses import fields, asdict
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from recovery import Profile, inspect, reconstruct, RecoveryError, load_profile, check_profile, VERSION
from safety import new_file, target_path
from fat import extract_fat
from demo import generate
from fs_tools import probe_partitions, restore_btrfs, restore_tsk, trusted_system_tool
from hardware_probe import scan
from acquisition import T48_PROFILE, NativeReader, default_reader, MODELS, import_vendor_dump
from updater import check_update, install_update, install_root, RESTART_CODE

class App(tk.Tk):
    def __init__(self):
        super().__init__();self.title(f"NAND Recovery Studio  •  {VERSION}");self.geometry("1060x760");self.minsize(890,660)
        self.configure(bg="#edf1f5");self.paths=[];self.events=queue.Queue();self.progress_lock=threading.Lock();self.pending_progress=None;self.stop=threading.Event();self.busy=False
        style=ttk.Style(self);style.theme_use("clam");style.configure("TFrame",background="#edf1f5");style.configure("TLabel",background="#edf1f5",foreground="#203044");style.configure("TLabelframe",background="#edf1f5");style.configure("TLabelframe.Label",background="#edf1f5",foreground="#203044",font=("Segoe UI",10,"bold"));style.configure("Accent.TButton",background="#214d82",foreground="white",padding=7);style.map("Accent.TButton",background=[("active","#3469a5"),("disabled","#9aa8b6")]);style.configure("TButton",padding=5)
        top=tk.Frame(self,bg="#172941",height=70);top.pack(fill="x");top.pack_propagate(False)
        tk.Label(top,text="NAND Recovery Studio",font=("Segoe UI",20,"bold"),bg="#172941",fg="white").pack(anchor="w",padx=20,pady=(8,0))
        tk.Label(top,text="Многокристальное восстановление  •  RAW NAND  /  логический образ  /  файлы",font=("Segoe UI",10),bg="#172941",fg="#b4cbe0").pack(anchor="w",padx=20)
        body=ttk.Frame(self,padding=12);body.pack(fill="both",expand=True)
        self.nb=ttk.Notebook(body);self.nb.pack(fill="both",expand=True);build=ttk.Frame(self.nb,padding=12);ext=ttk.Frame(self.nb,padding=12);acq=ttk.Frame(self.nb,padding=12);self.nb.add(acq,text="  1. Чтение NAND  ");self.nb.add(build,text="  2. Реконструкция NAND  ");self.nb.add(ext,text="  3. Извлечение файлов  ");self.acquisition_tab(acq)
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
        self.img=tk.StringVar();self.dest=tk.StringVar();self.fs=tk.StringVar(value="FAT12/16/32 (встроенный)");self.offset=tk.StringVar();self.tsk=tk.StringVar(value=trusted_system_tool("tsk_recover") or "");self.tskall=tk.BooleanVar(value=False);self.snapshots=tk.BooleanVar(value=False)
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
        self.note("Режим только чтения. T48 — экспериментальная SPI NAND без Xgpro; T76 — экспериментальное RAW с OOB; T56 — каталог и импорт.")
        self.setup_updates()
        self.after(100,self.poll);self.protocol("WM_DELETE_WINDOW",self.close)
        if self.reader_path.get():self.after(250,self.detect_reader)
    def setup_updates(self):
        self.restart_requested=False
        self.update_checking=False
        self.update_manual=False
        self.update_release=None
        self.update_offer_pending=False
        self.update_events=queue.Queue()
        self.update_status=tk.StringVar(value="Проверка обновлений ещё не выполнялась")
        self.about_window=None
        menu=tk.Menu(self)
        about=tk.Menu(menu,tearoff=False)
        about.add_command(label="О программе…",command=self.show_about)
        about.add_command(label="Проверить обновления",command=lambda:self.check_updates(manual=True))
        about.add_command(label="Установить доступное обновление",command=self.offer_update)
        menu.add_cascade(label="О программе",menu=about)
        self.configure(menu=menu)
        self.after(100,self.poll_updates)
        self.after(900,self.check_updates)

    def show_about(self):
        if self.about_window is not None and self.about_window.winfo_exists():
            self.about_window.lift();return
        window=tk.Toplevel(self)
        self.about_window=window
        window.title("О программе")
        window.transient(self)
        window.resizable(False,False)
        panel=ttk.Frame(window,padding=18);panel.pack(fill="both",expand=True)
        ttk.Label(panel,text="NAND Recovery Studio",font=("Segoe UI",16,"bold")).pack(anchor="w")
        ttk.Label(panel,text=f"Версия {VERSION}",font=("Segoe UI",11)).pack(anchor="w",pady=(4,8))
        ttk.Label(panel,text="Проверка обновлений: GitHub Releases",wraplength=390).pack(anchor="w")
        ttk.Label(panel,textvariable=self.update_status,wraplength=390).pack(anchor="w",pady=(8,12))
        row=ttk.Frame(panel);row.pack(fill="x")
        ttk.Button(row,text="Проверить обновления",command=lambda:self.check_updates(manual=True)).pack(side="left")
        ttk.Button(row,text="Установить",command=self.offer_update).pack(side="left",padx=5)
        ttk.Button(row,text="Закрыть",command=window.destroy).pack(side="right")

    def check_updates(self,manual=False):
        if self.update_checking:
            self.update_manual=self.update_manual or manual
            if manual:self.show_about()
            return
        if manual:self.show_about()
        self.update_checking=True;self.update_manual=manual
        self.update_status.set("Проверяем GitHub…")
        def run():
            try:self.update_events.put(("checked",check_update(VERSION)))
            except Exception as e:self.update_events.put(("error",str(e)))
        threading.Thread(target=run,daemon=True).start()

    def poll_updates(self):
        try:
            while True:
                kind,value=self.update_events.get_nowait()
                self.update_checking=False
                manual=self.update_manual;self.update_manual=False
                self.update_offer_pending=False
                if kind=="error":
                    self.update_release=None
                    self.update_status.set(f"Не удалось проверить: {value}")
                    if manual:self.note(f"Обновление: {value}")
                elif value is None:
                    self.update_release=None
                    self.update_status.set("Новых опубликованных версий нет.")
                else:
                    self.update_release=value
                    self.update_status.set(f"Доступна версия {value.version} ({value.size/1024**2:.1f} МиБ)")
                    self.note(self.update_status.get())
                    # Never interrupt an active USB read or recovery operation.
                    if not self.busy:self.offer_update()
                    else:self.update_offer_pending=True
        except queue.Empty:pass
        if self.update_offer_pending and not self.busy:
            self.update_offer_pending=False
            if self.update_release is not None:self.offer_update()
        if not self.restart_requested:self.after(100,self.poll_updates)

    def offer_update(self):
        self.update_offer_pending=False
        release=self.update_release
        if release is None:
            self.show_about()
            if not self.update_checking:self.check_updates(manual=True)
            return
        if self.busy:
            messagebox.showinfo("Обновление","Дождитесь завершения активной операции. Затем выберите «Установить доступное обновление».")
            return
        if not messagebox.askyesno("Доступно обновление",
            f"Установить версию {release.version} вместо {VERSION}?\n\n"
            "Архив будет загружен из GitHub Releases и проверен по SHA-256. "
            "Программа перезапустится; сохраните открытый профиль. "
            "Исходные дампы, образы и старые версии не изменяются."):
            return
        root=install_root(__file__)
        def done(r):
            self.update_status.set(f"Версия {r['version']} установлена")
            self.restart_requested=True
            self.destroy()
        self.start(lambda:install_update(release,root,VERSION,self.notify,self.stop.is_set),done)

    def acquisition_tab(self,parent):
        self.reader_path=tk.StringVar(value=default_reader())
        self.algorithm_path=tk.StringVar()
        self.programmer_model=tk.StringVar(value="T48")
        self.marking=tk.StringVar()
        self.selected_chip=tk.StringVar()
        self.dump_dir=tk.StringVar()
        self.dump_number=tk.StringVar(value="1")
        self.acq_status=tk.StringVar(value="Подключите один XGecu и нажмите «Найти».")
        self.geometry_info=tk.StringVar(value="Выберите точную маркировку и корпус микросхемы.")
        self.catalog={}
        self.pathrow(parent,"USB-драйвер",self.reader_path,lambda:self.choose_open(self.reader_path))
        r=ttk.Frame(parent);r.pack(fill="x",pady=4)
        ttk.Label(r,text="Программатор",width=19).pack(side="left")
        self.model_box=ttk.Combobox(r,textvariable=self.programmer_model,values=MODELS,state="readonly",width=12);self.model_box.pack(side="left",padx=5)
        self.model_box.bind("<<ComboboxSelected>>",self.clear_catalog)
        self.detectbtn=ttk.Button(r,text="Найти",command=self.detect_reader);self.detectbtn.pack(side="left",padx=5)
        ttk.Label(parent,textvariable=self.acq_status,wraplength=820).pack(anchor="w",pady=4)
        self.pathrow(parent,"algorithm.xml (T76)",self.algorithm_path,lambda:self.choose_open(self.algorithm_path))
        r=ttk.Frame(parent);r.pack(fill="x",pady=4)
        ttk.Label(r,text="Маркировка NAND",width=19).pack(side="left")
        e=ttk.Entry(r,textvariable=self.marking);e.pack(side="left",fill="x",expand=True,padx=5)
        e.bind("<Return>",lambda _:self.search_chips())
        self.searchbtn=ttk.Button(r,text="Поиск чипа",command=self.search_chips);self.searchbtn.pack(side="right")
        r=ttk.Frame(parent);r.pack(fill="x",pady=4)
        ttk.Label(r,text="Точная модель",width=19).pack(side="left")
        self.chipbox=ttk.Combobox(r,textvariable=self.selected_chip,state="readonly");self.chipbox.pack(side="left",fill="x",expand=True,padx=5)
        self.chipbox.bind("<<ComboboxSelected>>",self.show_chip)
        ttk.Label(parent,textvariable=self.geometry_info,wraplength=820).pack(anchor="w",pady=5)
        self.pathrow(parent,"Папка дампов",self.dump_dir,self.choose_dump_dir)
        r=ttk.Frame(parent);r.pack(fill="x",pady=4)
        ttk.Label(r,text="Номер чипа SSD",width=19).pack(side="left")
        ttk.Spinbox(r,textvariable=self.dump_number,from_=1,to=9999,width=9).pack(side="left",padx=5)
        self.readbtn=ttk.Button(r,text="Читать NAND",style="Accent.TButton",command=self.read_chip);self.readbtn.pack(side="right")
        self.importbtn=ttk.Button(r,text="Импорт RAW из Xgpro",command=self.import_chip);self.importbtn.pack(side="right",padx=5)
        self.samplebtn=ttk.Button(r,text="Тест 1 страницы",command=lambda:self.read_chip(sample=True));self.samplebtn.pack(side="right",padx=5)
        self.acq_buttons=(self.detectbtn,self.searchbtn,self.readbtn,self.importbtn,self.samplebtn)
        ttk.Label(parent,text="T48: только W25N01GVZEIG@WSON8-T48, медленный SPI через GPIO, без Xgpro и algorithm.xml. T76: экспериментальный RAW с OOB. T56: импорт RAW. Не используйте единственную копию важных данных. Сверьте напряжение, корпус, адаптер и распиновку по документации. Сначала тест на ненужном чипе.",wraplength=820).pack(anchor="w",pady=8)
        ttk.Label(parent,text="После чтения замените чип и нажмите «Читать NAND» снова. Полные дампы появятся в реконструкции; номер увеличивается автоматически.",wraplength=820).pack(anchor="w",pady=4)
    def choose_dump_dir(self):
        p=filedialog.askdirectory(title="Папка для исходных дампов всех чипов SSD")
        if p:self.dump_dir.set(p)
    def clear_catalog(self,event=None):
        self.catalog={};self.selected_chip.set("");self.chipbox["values"]=()
        self.geometry_info.set("Выберите точную маркировку и корпус микросхемы.")
    def detect_reader(self):
        if self.busy:return
        try:
            if not self.reader_path.get().strip():
                r=scan();self.note(json.dumps(r,ensure_ascii=False,indent=2))
                self.acq_status.set(f"USB: {len(r['devices'])}; для точного определения установите нативный драйвер из инструкции.")
                return
            reader=NativeReader(self.reader_path.get().strip())
            def done(r):
                self.programmer_model.set(r["model"]);self.clear_catalog()
                status="экспериментальный RAW NAND" if r["raw_nand_candidate"] else "только обнаружение, RAW NAND пока недоступен"
                self.acq_status.set(f"{r['model']} • прошивка {r['firmware']} • {status}")
            self.start(lambda:reader.probe(self.stop.is_set),done)
        except Exception as e:messagebox.showerror("Программатор",str(e))
    def search_chips(self):
        if self.busy:return
        try:
            reader=NativeReader(self.reader_path.get().strip());model=self.programmer_model.get();marking=self.marking.get().strip()
            self.clear_catalog()
            def done(rows):
                if self.programmer_model.get()!=model:return
                self.catalog={x["chip"]:x for x in rows}
                self.chipbox["values"]=tuple(self.catalog)
                if len(rows)==1:self.selected_chip.set(rows[0]["chip"]);self.show_chip()
                elif not rows:self.geometry_info.set("Совместимая RAW NAND не найдена. Проверьте маркировку/корпус.")
                else:self.geometry_info.set(f"Найдено {len(rows)} вариантов. Выберите точную модель из списка.")
            self.start(lambda:reader.search(model,marking,self.stop.is_set),done)
        except Exception as e:messagebox.showerror("Каталог NAND",str(e))
    def show_chip(self,event=None):
        row=self.catalog.get(self.selected_chip.get())
        if row:self.geometry_info.set(f"{row['page_size']} + {row['spare_size']} OOB, {row['pages_per_block']} стр./блок; {row['blocks']:,} блоков; RAW {row['bytes']:,} байт; ID {row['chip_id']}")
    def read_chip(self,sample=False):
        if self.busy:return
        try:
            model=self.programmer_model.get();row=self.catalog.get(self.selected_chip.get());folder=self.dump_dir.get().strip();algorithm=self.algorithm_path.get().strip()
            if model not in ("T48","T76") or (sample and model!="T48"):raise RecoveryError("Этот режим нативного чтения пока недоступен")
            if not row:raise RecoveryError("Сначала выберите точную модель в каталоге NAND")
            if not folder or (model=="T76" and not algorithm):raise RecoveryError("Укажите папку дампов (и algorithm.xml для T76)")
            if model=="T48" and row!=T48_PROFILE:raise RecoveryError("Для T48 выберите профиль W25N01GVZEIG@WSON8-T48")
            number=int(self.dump_number.get())
            if not 1<=number<=9999:raise RecoveryError("Номер чипа: 1–9999")
            path=Path(folder).resolve()/f"chip_{number:04d}{'.sample' if sample else ''}.bin";reader=NativeReader(self.reader_path.get().strip())
            if model=="T48" and not messagebox.askyesno("T48 — только тестовый чип",
                "Подтвердите W25N01GVZEIG (WSON8), прямой DIP8-адаптер с подтяжкой CS/HOLD к VCC, правильное расположение и проверенное мультиметром питание 3,0 В согласно HARDWARE.md. Не подключайте NAND SSD BGA, другие чипы, переходники 1,8 В или важные данные. Полный дамп может занять дни или недели. Продолжить?"):return
            if not messagebox.askyesno("Экспериментальное чтение",f"Чип {row['chip']} • {model}.\n\nПодтвердите точную маркировку, корпус, питание и адаптер согласно документации. Только тестовый чип, не единственная копия данных. Эта реализация не подтверждена нами на реальном оборудовании и рассчитана на один LUN/plane. Продолжить?"):return
            def done(r):
                if sample:
                    self.acq_status.set("Тест: 2112 байт, ID и повтор страницы совпали. Образ не добавлен.")
                    self.note(f"Тестовая страница: {r['output_path']} • SHA-256 {r['sha256']}")
                    if r.get("uniform_data"):self.note("Страница целиком 00/FF — результат не подтверждает корректность данных.")
                else:self.accept_acquisition(r,number)
            self.start(lambda:reader.read(model,row,algorithm,path,self.notify,self.stop.is_set,sample=sample),done)
        except Exception as e:messagebox.showerror("Чтение NAND",str(e))
    def import_chip(self):
        if self.busy:return
        try:
            model=self.programmer_model.get();row=self.catalog.get(self.selected_chip.get());folder=self.dump_dir.get().strip()
            if not row or not folder:raise RecoveryError("Выберите точную модель NAND в каталоге и папку дампов")
            number=int(self.dump_number.get())
            if not 1<=number<=9999:raise RecoveryError("Номер чипа: 1–9999")
            path=Path(folder).resolve()/f"chip_{number:04d}.bin"
            source=filedialog.askopenfilename(title="Выберите полный RAW-файл Xgpro Hard Copy + OOB")
            if not source:return
            if not messagebox.askyesno("Импорт полного RAW","Подтвердите, что Xgpro прочитал всю NAND в режиме Hard Copy с Include Spare Area, без пропуска bad blocks и без заголовка. Размер файла будет проверен, но физическое содержимое и ID при импорте проверить нельзя."):return
            self.start(lambda:import_vendor_dump(model,row,source,path,self.notify,self.stop.is_set),
                       lambda r:self.accept_acquisition(r,number))
        except Exception as e:messagebox.showerror("Импорт RAW",str(e))
    def accept_acquisition(self,r,number):
        if r.get("uniform_data"):
            self.note("Внимание: весь дамп 00 или FF. Проверьте контакт/сравните с Xgpro; автоматически не добавлен.")
        elif not self.paths or (self.vars["page_size"].get()==str(r["page_size"]) and self.vars["spare_size"].get()==str(r["spare_size"]) and self.vars["header_bytes"].get()=="0"):
            if not self.paths:
                self.vars["page_size"].set(str(r["page_size"]));self.vars["spare_size"].set(str(r["spare_size"]));self.vars["header_bytes"].set("0")
            if r["output_path"] not in self.paths:self.paths.append(r["output_path"]);self.refresh()
        else:self.note("Дамп сохранён, но отличается геометрия; добавьте вручную после проверки.")
        self.dump_number.set(str(min(9999,number+1)))
        self.acq_status.set(f"Чип {number:04d} сохранён. SHA-256 в отчёте. Замените чип при отключённой операции.")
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
            try:self.applyprofile(load_profile(p))
            except Exception as e:messagebox.showerror("Профиль",str(e))
    def save_profile(self):
        p=filedialog.asksaveasfilename(defaultextension=".json")
        if p:
            try:
                profile=self.profile();check_profile(profile)
                with new_file(target_path(p),"w") as f:json.dump(asdict(profile),f,indent=2)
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
        with self.progress_lock:self.pending_progress=None
        self.status.set("Выполняется…");self.cancelbtn.config(state="normal")
        for b in (self.buildbtn,self.extbtn,self.checkbtn,*self.acq_buttons):b.config(state="disabled")
        def run():
            try:self.events.put(("done",work(),on_success))
            except Exception as e:self.events.put(("error",str(e),None))
        threading.Thread(target=run,daemon=True).start()
    def notify(self,n,total,msg):
        # Coalesce progress to prevent millions of directory events filling RAM.
        with self.progress_lock:self.pending_progress=(n,total,msg)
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
                if not messagebox.askyesno("Внешняя утилита","Btrfs обрабатывается внешней утилитой. Для неизвестных образов рекомендуется изолированная ВМ без повышенных прав. Продолжить?"):return
                snapshots=self.snapshots.get();self.start(lambda:restore_btrfs(image,dest,offset,snapshots,self.notify,self.stop.is_set),lambda r:None)
            else:
                exe=self.tsk.get().strip();typ={"Авто (TSK)":None,"NTFS (TSK)":"ntfs","exFAT (TSK)":"exfat","ext4 (TSK)":"ext4"}[self.fs.get()];allfiles=self.tskall.get()
                if not exe:raise RecoveryError("Укажите установленный tsk_recover")
                if offset is not None and (offset<0 or offset%512):raise RecoveryError("Для TSK смещение кратно 512 байтам")
                if not messagebox.askyesno("Внешняя утилита","Используйте доверенную версию TSK. Для неизвестных образов рекомендуется изолированная ВМ без повышенных прав. Продолжить?"):return
                self.start(lambda:restore_tsk(image,dest,exe,typ,offset,allfiles,self.stop.is_set),lambda r:None)
        except Exception as e:messagebox.showerror("Извлечение",str(e))
    def poll(self):
        with self.progress_lock:
            latest=self.pending_progress;self.pending_progress=None
        if latest and self.busy:
            n,total,msg=latest;self.status.set(msg)
            if total:self.progress["value"]=min(100,100*n/total)
        try:
            while True:
                k,v,cb=self.events.get_nowait()
                if k=="progress":
                    n,total,msg=v;self.status.set(msg)
                    if total:self.progress["value"]=100*n/total
                else:
                    self.busy=False;self.cancelbtn.config(state="disabled")
                    for b in (self.buildbtn,self.extbtn,self.checkbtn,*self.acq_buttons):b.config(state="normal")
                    if k=="done":
                        self.progress["value"]=100;self.status.set("Выполнено — проверьте отчёт");self.note(json.dumps(v,ensure_ascii=False,indent=2));cb(v)
                        if self.restart_requested:return
                    else:self.status.set("Операция остановлена");self.note(v);messagebox.showerror("Операция остановлена",v)
        except queue.Empty:pass
        self.after(100,self.poll)
    def find_programmers(self):
        if self.busy:return
        try:
            r=scan();self.note(json.dumps(r,ensure_ascii=False,indent=2));self.status.set(f"USB-устройств XGecu: {len(r['devices'])}; точная модель — в разделе чтения")
        except Exception as e:messagebox.showerror("USB",str(e))
    def close(self):
        if self.busy:
            messagebox.showinfo("Операция выполняется","Нажмите «Отмена» и дождитесь завершения.");return
        self.destroy()
if __name__=="__main__":
    app=App()
    app.mainloop()
    if app.restart_requested:
        if "--launcher-child" in sys.argv:
            raise SystemExit(RESTART_CODE)
        root=install_root(__file__)
        subprocess.Popen([sys.executable,"-E","-s",str(root/"launcher.py")],cwd=root)
