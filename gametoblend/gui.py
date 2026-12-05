import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .isolation import blender_executable
from .pipeline import run


class Window(ttk.Frame):
    def __init__(self, root, output, database):
        super().__init__(root, padding=18)
        self.root = root
        self.database = database
        self.events = queue.Queue()
        self.source = tk.StringVar()
        self.output = tk.StringVar(value=str(output))
        self.note = tk.StringVar()
        self.only = tk.StringVar()
        self.source_files = tk.StringVar()
        self.recovery = tk.BooleanVar()
        self.material_preview = tk.BooleanVar()
        self.status = tk.StringVar(value="Unity-ийн файл эсвэл хавтас сонго.")
        self.library = None
        self.entries = {}
        self.running = False
        self.pack(fill="both", expand=True)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(7, weight=1)

        ttk.Label(self, text="Unity → Blender", font=("Sans", 19, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 13))
        self.field(1, "Эх файл", self.source)
        ttk.Button(self, text="Хавтас…", command=lambda: self.choose_folder(self.source)).grid(row=1, column=2, padx=4)
        ttk.Button(self, text="Файл…", command=self.choose_file).grid(row=1, column=3)
        self.field(2, "Гаралт", self.output)
        ttk.Button(self, text="Хавтас…", command=lambda: self.choose_folder(self.output)).grid(row=2, column=2, padx=4)
        self.field(3, "Ашиглах зөвшөөрлийн тэмдэглэл", self.note)
        self.field(4, "Asset нэрээр шүүх", self.only)
        self.field(5, "SourceFiles (unitypackage)", self.source_files)
        ttk.Button(self, text="Хавтас…", command=lambda: self.choose_folder(self.source_files)).grid(row=5, column=2, padx=4)
        controls = ttk.Frame(self)
        controls.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(10, 12))
        self.start_button = ttk.Button(controls, text="Blender сан үүсгэх", command=self.start)
        self.start_button.pack(side="left")
        ttk.Checkbutton(controls, text="AssetStudio FBX экспорт", variable=self.recovery).pack(side="left", padx=12)
        ttk.Checkbutton(controls, text="Ойролцоо material", variable=self.material_preview).pack(side="left")
        self.open_button = ttk.Button(controls, text="Гаралтын хавтас", state="disabled", command=self.open_folder)
        self.open_button.pack(side="right")

        panel = ttk.Frame(self)
        panel.grid(row=7, column=0, columnspan=4, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(panel, columns=("name", "status", "info"), show="headings", selectmode="browse")
        for key, title, width in (("name", "Asset", 185), ("status", "Төлөв", 75), ("info", "Файл эсвэл тайлбар", 420)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, stretch=(key == "info"))
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(panel, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind("<Double-1>", self.open_selection)
        self.tree.bind("<Return>", self.open_selection)
        ttk.Label(self, textvariable=self.status, wraplength=780).grid(
            row=8, column=0, columnspan=4, pady=(12, 0), sticky="w")
        self.root.after(120, self.poll)

    def field(self, row, label, variable):
        ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10))
        ttk.Entry(self, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=4)

    def choose_folder(self, variable):
        existing = Path(variable.get()).expanduser()
        folder = filedialog.askdirectory(parent=self.root, initialdir=str(existing) if existing.is_dir() else str(Path.cwd()))
        if folder:
            variable.set(folder)

    def choose_file(self):
        filename = filedialog.askopenfilename(parent=self.root, initialdir=str(Path.cwd()))
        if filename:
            self.source.set(filename)

    def start(self):
        if self.running:
            return
        source, output, note = (item.get().strip() for item in (self.source, self.output, self.note))
        if not source or not output or not note:
            messagebox.showinfo("Unity → Blender", "Эх файл, гаралт болон зөвшөөрлийн тэмдэглэлээ оруул.", parent=self.root)
            return
        only, recovery = self.only.get().strip() or None, self.recovery.get()
        self.tree.delete(*self.tree.get_children())
        self.entries.clear()
        self.library = None
        self.running = True
        self.start_button.configure(state="disabled")
        self.open_button.configure(state="disabled")
        self.status.set("Эх файлыг шалгаж байна…")

        material_preview = self.material_preview.get()
        source_files = self.source_files.get().strip() or None

        def work():
            try:
                result = run(source, output, self.database, note, only=only, recovery=recovery, material_preview=material_preview, source_files=source_files,
                             progress=lambda msg: self.events.put(("progress", msg)))
            except Exception as exc:
                self.events.put(("error", str(exc)))
            else:
                self.events.put(("complete", result))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        for _ in range(40):
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self.status.set(payload)
                continue
            self.running = False
            self.start_button.configure(state="normal")
            if kind == "error":
                self.status.set(payload)
                messagebox.showerror("Unity → Blender", payload, parent=self.root)
                continue
            self.library, index = payload
            self.open_button.configure(state="normal")
            for entry in index["entries"]:
                reasons = entry.get("reasons", []) + entry.get("preview_reasons", [])
                for mapping in entry.get("material_approximations", []):
                    reasons.extend(mapping.get("reasons", []))
                details = " · ".join(dict.fromkeys(filter(None, [entry.get("file"), *reasons])))
                row = self.tree.insert("", "end", values=(entry["name"], entry["status"], details))
                self.entries[row] = entry
            diagnostics = index.get("input_diagnostics", [])
            for diagnostic in diagnostics:
                source = diagnostic["source"]
                details = f"{diagnostic['reason']} · {diagnostic['code']}"
                row = self.tree.insert("", "end", values=(source, "INPUT", details))
                self.entries[row] = {"report": "asset_index.json"}
            counts = [f"{key} {count}" for key, count in index["summary"].items()]
            if diagnostics:
                counts.append(f"INPUT {len(diagnostics)}")
            self.status.set(" · ".join(counts) + f"   |   {self.library}")
        self.root.after(120, self.poll)

    def open_folder(self):
        if self.library:
            self.open(["xdg-open", self.library])

    def open_selection(self, event):
        selected = self.tree.selection()
        if not self.library or not selected:
            return
        entry = self.entries[selected[0]]
        relative = entry.get("file") or entry.get("report")
        if relative:
            path = self.library / relative
            if path.suffix == ".blend":
                try:
                    blender = blender_executable()
                except RuntimeError as exc:
                    messagebox.showerror("Unity → Blender", str(exc), parent=self.root)
                    return
                if not blender:
                    messagebox.showerror("Unity → Blender", "Blender executable is unavailable", parent=self.root)
                    return
                self.open([blender, "--disable-autoexec", path])
            else:
                self.open(["xdg-open", path])

    def open(self, args):
        try:
            subprocess.Popen(args, start_new_session=True)
        except OSError as exc:
            messagebox.showerror("Unity → Blender", str(exc), parent=self.root)


def launch(output, database):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise RuntimeError("Run the GUI in a Linux desktop session, or use the CLI") from exc
    root.title("GameToBlend")
    root.geometry("910x530")
    root.minsize(760, 400)
    Window(root, output, database)
    root.mainloop()
