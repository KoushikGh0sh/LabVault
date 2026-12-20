"""Tk desktop client. All store access and verification go through the LabVault CLI."""
from datetime import datetime
from collections import deque
import os
from pathlib import Path
import queue
import re
import subprocess
import stat
import threading
import tkinter as tk
from tkinter import filedialog, ttk

CLI = Path(__file__).resolve().with_name("labvault")
INK, TEAL, LIGHT, PAPER = "#142F3F", "#006B63", "#EDF4F4", "#FFFFFF"
MUTED, BORDER, RED = "#496371", "#CDDEDF", "#A33E30"
FONT = "DejaVu Sans"


def unescape(value):
    # CLI escapes controls and literal backslashes. The subprocess decoder
    # also escapes invalid UTF-8 bytes. Decode once before passing argv back.
    raw = re.sub(rb"\\x([0-9a-f]{2})", lambda m: bytes([int(m[1], 16)]), value.encode("utf-8"))
    return os.fsdecode(raw)


def readable(n):
    n = int(n)
    for unit in ["B", "KiB", "MiB", "GiB"]:
        if n < 1024 or unit == "GiB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024


class LabVault(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("LabVault")
        self.geometry("1100x780")
        self.minsize(980, 735)
        self.configure(bg=LIGHT)
        self.option_add("*Font", (FONT, 10))
        self.events = queue.Queue()
        self.busy = False
        self.loaded = None
        self.paths = {}
        self.fields = {name: tk.StringVar() for name in ["source", "store", "label", "target"]}
        self.fields["label"].set("Lab session")
        self.inputs = []
        self.topline = tk.StringVar(value="Ready")
        self.status = tk.StringVar(value="Choose a project and a separate backup store.")
        self.counters = tk.StringVar(value="No save in this session")
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background=PAPER, fieldbackground=PAPER, foreground=INK,
                        rowheight=30, borderwidth=0, font=(FONT, 10))
        style.configure("Treeview.Heading", background=LIGHT, foreground=MUTED,
                        font=(FONT, 9, "bold"), padding=6, relief="flat")
        style.map("Treeview", background=[("selected", "#C5EEE6")],
                  foreground=[("selected", INK)])
        style.configure("TEntry", fieldbackground=PAPER, bordercolor=BORDER,
                        padding=6, foreground=INK)
        bar = tk.Frame(self, bg=INK)
        bar.pack(fill="x")
        self.text(bar, "LabVault", 21, PAPER, True).pack(side="left", padx=(24, 15), pady=12)
        self.text(bar, "Local backup and recovery", 10, "#C6D9DE").pack(side="left")
        self.text(bar, self.topline, 11, "#96E5CE", True).pack(side="right", padx=24)

        panel = self.panel()
        for i, (key, label, action, command) in enumerate([
                ("source", "Project folder", "Browse", lambda: self.pick("source")),
                ("store", "Backup store", "Browse", lambda: self.pick("store")),
                ("label", "Version label", "Save version", self.save)]):
            self.field(panel, i, key, label, action, command, key == "label")
        self.text(panel, self.counters, 10, TEAL).grid(row=3, column=0, columnspan=2,
                                                       sticky="w", pady=(7, 0))
        self.button(panel, "Refresh history", self.history).grid(row=3, column=2, sticky="ew", pady=(7, 0))

        middle = tk.Frame(self, bg=LIGHT)
        middle.pack(fill="both", expand=True, padx=18, pady=(12, 0))
        middle.rowconfigure(0, weight=1)
        middle.columnconfigure(0, weight=5, uniform="list")
        middle.columnconfigure(1, weight=4, uniform="list")
        self.versions = self.table(middle, 0, "History", [
            ("Version", 76), ("Label", 155), ("Saved (UTC)", 140), ("Size", 92)])
        self.files = self.table(middle, 1, "Version contents", [("Relative path", 238), ("Size", 94)])
        self.versions.bind("<<TreeviewSelect>>", self.browse)

        recovery = self.panel()
        self.field(recovery, 0, "target", "New destination", "Choose parent", lambda: self.pick("target"))
        actions = tk.Frame(recovery, bg=PAPER)
        actions.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.button(actions, "Restore entire version", lambda: self.restore(False), True).pack(side="right")
        self.button(actions, "Restore selected file", lambda: self.restore(True)).pack(side="right", padx=10)
        self.text(actions, "Restore creates a new folder.", 9, MUTED).pack(side="left")

        log = self.panel()
        log_top = tk.Frame(log, bg=PAPER)
        log_top.pack(fill="x")
        self.text(log_top, "Activity", 11, INK, True).pack(side="left")
        self.button(log_top, "Open log", self.activity).pack(side="right")
        self.log = tk.Text(log, height=4, wrap="word", relief="flat", bg=PAPER,
                           fg=INK, font=(FONT, 10), state="disabled", spacing1=3)
        self.log.tag_configure("error", foreground=RED)
        self.log.tag_configure("ok", foreground=TEAL)
        self.log.pack(fill="x")
        self.feedback = self.text(self, self.status, 10, MUTED)
        self.feedback.pack(anchor="w", padx=20, pady=8)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(30, self.poll)

    def panel(self):
        frame = tk.Frame(self, bg=PAPER, padx=14, pady=10)
        frame.pack(fill="x", padx=18, pady=(12, 0))
        return frame

    @staticmethod
    def text(parent, value, size, color, bold=False):
        arg = {"textvariable": value} if isinstance(value, tk.Variable) else {"text": value}
        return tk.Label(parent, **arg, anchor="w", font=(FONT, size, "bold" if bold else "normal"),
                        bg=parent["bg"], fg=color)

    def button(self, parent, text, command, primary=False):
        b = tk.Button(parent, text=text, command=command, font=(FONT, 10, "bold"),
                      relief="flat", borderwidth=0, cursor="hand2", padx=14, pady=6,
                      bg=TEAL if primary else LIGHT, fg=PAPER if primary else INK,
                      activebackground="#B9E6DB", activeforeground=INK)
        self.inputs.append(b)
        return b

    def field(self, parent, i, key, label, action, callback, primary=False):
        parent.columnconfigure(1, weight=1)
        parent.columnconfigure(0, minsize=145)
        parent.columnconfigure(2, minsize=156)
        self.text(parent, label, 10, INK, True).grid(row=i, column=0, sticky="w")
        entry = ttk.Entry(parent, textvariable=self.fields[key], font=(FONT, 10))
        entry.grid(row=i, column=1, sticky="ew", padx=(0, 12), pady=2)
        self.inputs.append(entry)
        self.button(parent, action, callback, primary).grid(row=i, column=2, sticky="ew")

    def table(self, parent, col, title, columns):
        frame = tk.Frame(parent, bg=PAPER, padx=12, pady=10)
        frame.grid(row=0, column=col, sticky="nsew", padx=(0, 6) if col == 0 else (6, 0))
        heading = tk.Frame(frame, bg=PAPER, height=33)
        heading.pack(fill="x", pady=(0, 6))
        heading.pack_propagate(False)
        self.text(heading, title, 12, INK, True).pack(side="left")
        if not col:
            self.button(heading, "Compare with previous", self.diff).pack(side="right")
        tree = ttk.Treeview(frame, columns=[c for c, _ in columns], show="headings",
                            selectmode="browse", height=4)
        for key, width in columns:
            anchor = "e" if key == "Size" else "w"
            tree.heading(key, text=key, anchor=anchor)
            tree.column(key, width=width, minwidth=55, anchor=anchor, stretch=key in ("Label", "Relative path"))
        scroll = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        return tree

    def pick(self, key):
        path = filedialog.askdirectory(parent=self, mustexist=key != "store")
        if path:
            if key == "target":
                path = str(Path(path) / ("recovered-" + datetime.now().strftime("%Y%m%d-%H%M%S")))
            self.fields[key].set(path)
            if key == "store" and (Path(path) / "versions").is_dir():
                self.history()

    def note(self, message, error=False):
        self.status.set(message.splitlines()[0][:110])
        self.feedback.configure(fg=RED if error else MUTED)
        self.log.configure(state="normal")
        self.log.insert("end", datetime.now().strftime("%H:%M:%S    ") + message + "\n",
                        "error" if error else "ok")
        self.log.see("end")
        self.log.configure(state="disabled")

    def close(self):
        if self.busy:
            self.status.set("Wait for the operation to finish before closing.")
        else:
            self.destroy()

    def run(self, args, callback, live=False):
        if self.busy:
            return
        self.busy = True
        self.topline.set({"list": "Reading history…", "save": "Saving…",
                          "diff": "Comparing versions…", "restore": "Restoring…"}[args[0]])
        for widget in self.inputs:
            widget.configure(state="disabled")
        for tree in [self.files, self.versions]:
            tree.state(["disabled"])
        if live:
            self.counters.set("Starting backup…")

        def work():
            try:
                with subprocess.Popen([CLI, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      encoding="utf-8", errors="backslashreplace") as proc:
                    # Drain both pipes so warnings cannot corrupt tabular data
                    # or block a worker while the UI waits for save progress.
                    messages = []

                    def diagnostics():
                        for line in proc.stderr:
                            line = line.rstrip("\n")
                            if live and re.fullmatch(r"queue=\d+/\d+ scanner=\S+( w\d+=\S+)*"
                                                    r" files=\d+ new=\d+ reused=\d+ payload=\d+"
                                                    r" compressed=\d+ skipped=\d+", line):
                                self.events.put(("live", line))
                            elif line:
                                messages.append(line)

                    reader = threading.Thread(target=diagnostics)
                    reader.start()
                    lines = [line.rstrip("\n") for line in proc.stdout]
                    reader.join()
                    code = proc.wait()
                    if code:
                        lines = messages + lines
                    elif messages:
                        self.events.put(("diagnostic", "\n".join(messages)))
                    self.events.put(("done", code, lines, callback, live))
            except (OSError, ValueError) as exc:
                self.events.put(("done", 1, [str(exc)], callback, live))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            event = self.events.get_nowait()
            if event[0] == "diagnostic":
                self.note(event[1], True)
                continue
            if event[0] == "live":
                data = dict(pair.split("=", 1) for pair in event[1].split())
                self.counters.set(f"Queue {data['queue']}     {data['files']} files     "
                                  f"{data['new']} new     {data['reused']} reused     "
                                  f"{readable(data['payload'])} added     {data['compressed']} compressed")
                continue
            _, code, lines, callback, live = event
            self.busy = False
            for widget in self.inputs:
                widget.configure(state="normal")
            for tree in [self.files, self.versions]:
                tree.state(["!disabled"])
            self.topline.set("Ready" if code == 0 else "Check activity")
            if code:
                if live:
                    self.counters.set("Save stopped. Refresh history to see committed versions.")
                self.note("\n".join(lines) or f"Operation stopped (exit {code}).", True)
            else:
                callback(lines)
        self.after(30, self.poll)

    def value(self, key):
        value = self.fields[key].get()
        return value.strip() if key == "label" else value

    def show_detail(self, title, lines):
        win = tk.Toplevel(self)
        win.title(title)
        win.configure(background=PAPER)
        win.geometry("790x460")
        win.transient(self)
        self.text(win, title, 14, INK, True).pack(anchor="w", padx=18, pady=14)
        scroll = ttk.Scrollbar(win)
        scroll.pack(side="right", fill="y")
        output = tk.Text(win, wrap="word", bg=PAPER, fg=INK, font=("DejaVu Sans Mono", 10),
                         relief="flat", padx=18, spacing1=6, yscrollcommand=scroll.set)
        scroll.configure(command=output.yview)
        output.insert("end", "\n".join(lines))
        output.configure(state="disabled")
        output.pack(fill="both", expand=True)
        win.bind("<Escape>", lambda _: win.destroy())

    def diff(self):
        selected = self.versions.selection()
        if not selected or self.loaded != self.value("store"):
            return self.note("Refresh history and select a version.", True)
        current = selected[0]
        previous = self.versions.next(current)
        if not previous:
            return self.note("This is the earliest listed version.")
        self.run(["diff", self.loaded, previous, current],
                 lambda lines: self.show_detail(f"Changes from V{previous} to V{current}",
                                                lines or ["No file or folder changes."]))

    def activity(self):
        store = self.value("store")
        if not store:
            return self.note("Choose a backup store.", True)
        try:
            d = os.open(Path(store) / "runs", os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open("activity.log", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
            finally:
                os.close(d)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                return self.note("Activity log is not a file.", True)
            with os.fdopen(fd, errors="replace") as f:
                events = deque(f, 200)
            lines = []
            skipped = 0
            for line in reversed(events):
                try:
                    row = dict(re.findall(r"(\w+)=(\S+)", line))
                    when = datetime.fromtimestamp(int(row["time"])).strftime("%Y-%m-%d %H:%M:%S")
                    lines.append(f"{when}    V{row['version']}  {row['action']:<8} {row['status']:<7}"
                                 f"{float(row['elapsed_ms']):>10,.1f} ms    {readable(row['written_bytes'])} written")
                except (OSError, ValueError, OverflowError, KeyError):
                    skipped += 1
            if skipped:
                lines.append(f"Skipped {skipped} damaged log record(s).")
            self.show_detail("Recent operations in this store", lines or ["No activity yet."])
        except (OSError, ValueError) as exc:
            self.note(f"Cannot read activity log. {exc}", True)

    def save(self):
        src, store, label = [self.value(k) for k in ("source", "store", "label")]
        if not src or not store or not label:
            return self.note("Enter a project folder, store and label.", True)

        def saved(lines):
            for line in lines:
                if line.startswith("Saved version"):
                    self.note(line)
            stats = dict(pair.split("=", 1) for line in lines
                         if line.startswith(("workers_joined=", "compressed=", "new_objects="))
                         for pair in line.split())
            self.counters.set(f"{stats['files']} files     {stats['new_objects']} new objects     "
                              f"{stats['reused_objects']} reused     {stats['compressed']} compressed"
                              f"     {readable(stats['new_payload_bytes'])} added")
            self.history()

        self.run(["save", src, store, label, "--live"], saved, True)

    def history(self):
        store = self.value("store")
        if not store:
            return self.note("Choose a backup store.", True)
        self.loaded = None
        self.versions.delete(*self.versions.get_children())
        self.files.delete(*self.files.get_children())

        def loaded(lines):
            self.loaded = store
            for line in reversed(lines):
                fields = line.split("\t")
                if len(fields) == 6 and fields[0].isdigit():
                    v, utc, _, size, _, label = fields
                    self.versions.insert("", "end", iid=v, values=("V"+v, label, utc[:16].replace("T", " "), readable(size)))
                elif not line.startswith("VERSION\t"):
                    self.note(line, True)
            items = self.versions.get_children()
            if items:
                self.versions.selection_set(items[0])
            else:
                self.note("No usable versions in this store.")

        self.run(["list", store], loaded)

    def browse(self, event=None):
        selected = self.versions.selection()
        if not selected or self.busy or not self.loaded:
            return
        version = selected[0]
        self.files.delete(*self.files.get_children())
        self.paths.clear()

        def loaded(lines):
            for line in lines[1:]:
                kind, size, path = line.split("\t", 2)
                item = self.files.insert("", "end", values=(path, "Folder" if kind == "dir" else readable(size)))
                if kind == "file":
                    self.paths[item] = (version, unescape(path))

        self.run(["list", self.loaded, version], loaded)

    def restore(self, single):
        version = self.versions.selection()
        if not version or self.loaded != self.value("store"):
            return self.note("Refresh history and select a version.", True)
        dest = self.value("target")
        if not dest:
            return self.note("Choose a new destination folder.", True)
        args = ["restore", self.loaded, version[0], dest]
        if single:
            selection = self.files.selection()
            data = self.paths.get(selection[0]) if selection else None
            if not data or data[0] != version[0]:
                return self.note("Select a file in Version contents.", True)
            args.append(data[1])
        self.run(args, lambda lines: self.note(lines[-1] + "   " + dest))


if __name__ == "__main__":
    LabVault().mainloop()
