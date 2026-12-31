#!/usr/bin/env python3
"""Local macOS editor for a catalog-pinned owner.infraboot. No deployment or secret reads."""
import argparse
import copy
import fcntl
import json
import os
from owner_language import tr
from pathlib import Path
import queue
import re
import stat
import subprocess
import sys
import tempfile
import threading

import owner_sources

try:
    import tkinter as tk
    from tkinter import font, messagebox, ttk
except ImportError:
    tk = None


HERE = Path(__file__).resolve().parent
LIMIT = 256 * 1024
NAMES = {"studio-web": "Studio Website", "portfolio-api": "CTO-Portfolio · API",
         "portfolio-web": "CTO-Portfolio · Web", "auth-api": "Auth API",
         "network-portal": "Netzwerkportal", "novaverse": "Novaverse",
         "document-center": "Document Center"}
LABELS = {
    "repository": "GitHub-Repository", "ref": "Commit (SHA-1)", "context": "Build-Kontext",
    "dockerfile": "Dockerfile oder Vorlage", "domain": "Domain", "port": "Container-Port",
    "env_file": "Pfad zur .env-Datei",
}
PATH = re.compile(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_][a-zA-Z0-9_.-]*")
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
COMMIT = re.compile("[0-9a-f]{40}")


class Invalid(Exception):
    """Only operator-safe messages may be displayed."""


def require(ok, message):
    if not ok:
        raise Invalid(message)


def validate(workspace, path):
    try:
        owner_sources.check_draft(workspace, path)
    except owner_sources.BuildInputError as exc:
        raise Invalid(str(exc)) from None


def read_private(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                and not info.st_mode & 0o077 and 0 < info.st_size <= LIMIT,
                tr('Select a private regular plan file with mode 0600.', "Der Plan muss eine private, reguläre Datei mit Modus 0600 sein."))
        return stream.read(LIMIT+1)


def field_error(name, value):
    if not value:
        return None  # Drafts are supported. Deployment has a stricter readiness check.
    if not isinstance(value, str) or not value.isascii() or not value.isprintable() or len(value) > 256:
        return tr('Use at most 256 printable ASCII characters.', "Nur druckbare ASCII-Zeichen, höchstens 256.")
    if name == "repository" and not (owner_sources.REPO.fullmatch(value) or owner_sources.TREE.fullmatch(value)):
        return tr('Use a GitHub URL without credentials ending in .git or /tree/branch/folder.', "GitHub-URL ohne Anmeldedaten mit .git oder /tree/Branch/Ordner verwenden.")
    if name == "ref" and not COMMIT.fullmatch(value):
        return tr('Enter 40 lowercase hexadecimal digits or select Use HEAD.', "40 Hexadezimalzeichen in Kleinschreibung eintragen oder Use HEAD wählen.")
    if name == "domain" and (len(value) > 253 or not DOMAIN.fullmatch(value)):
        return tr('Enter the lowercase domain without https:// or a path.', "Domain in Kleinbuchstaben ohne https:// oder Pfad eintragen.")
    if name == "port" and (not re.fullmatch("[1-9][0-9]{0,4}", value) or int(value) > 65535):
        return tr('Enter a port between 1 and 65535.', "Eine Portnummer von 1 bis 65535 eintragen.")
    if name == "context" and value != "." and not PATH.fullmatch(value):
        return tr('Enter a relative folder or . for the repository root.', "Einen relativen Ordner oder . für das Repository angeben.")
    if name == "dockerfile" and not (PATH.fullmatch(value) or value in
                                      ("@celestia/auth", "@celestia/portal", "@celestia/laravel", "@celestia/astro")):
        return tr('Enter a relative Dockerfile path or a Celestia preset.', "Relativen Dockerfile-Pfad oder eine Celestia-Vorlage eintragen.")
    if name == "env_file" and not (PATH.fullmatch(value) and value.startswith("env/") and value.endswith(".env")):
        return tr('Use a path like env/name.env.', "Nur den Pfad im Format env/name.env eintragen.")


def sources(plan):
    return {node["id"]: node["source"] for node in plan["nodes"] if "source" in node}


class Plan:
    def __init__(self, workspace, path):
        require(workspace.is_absolute() and path == workspace/"owner.infraboot" and not workspace.is_symlink(),
                tr('Select the absolute workspace path and its owner.infraboot.', "Wähle den absoluten Arbeitsordner und dessen owner.infraboot."))
        info = workspace.stat()
        require(stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o077 and info.st_uid == os.getuid(),
                tr('Use a private workspace (chmod 700).', "Der Arbeitsordner muss privat sein (chmod 700)."))
        self.workspace = workspace.resolve()
        self.path = self.workspace/path.name
        self.original = read_private(self.path)
        validate(self.workspace, self.path)
        self.data = json.loads(self.original)
        self.apps = sources(self.data)
        self.saved = copy.deepcopy(self.apps)

    def dependencies(self, name):
        return [edge["to"] for edge in self.data["edges"] if edge["from"] == name]

    def review(self):
        domains = {}
        for app, src in self.apps.items():
            for field, label in LABELS.items():
                problem = field_error(field, src[field])
                require(not problem, f"{app} · {label}. {problem}")
            if src["enabled"] and src["domain"]:
                other = domains.setdefault(src["domain"], app)
                require(other == app, tr(f"{app} and {other} require separate domains.", f"{app} und {other} brauchen unterschiedliche Domains."))
        for node in self.data["nodes"]:
            if node.get("source", {}).get("enabled", True):
                for dep in self.dependencies(node["id"]):
                    if dep in self.apps and not self.apps[dep]["enabled"]:
                        raise Invalid(tr(f"{node['id']} requires {dep}. Check selected applications.", f"{node['id']} benötigt {dep}. Prüfe die Auswahl der Anwendungen."))

    def check(self, save=False):
        self.review()
        changed = tr('File changed outside the editor. Reopen the plan.', "Die Datei wurde außerhalb des Menüs geändert. Öffne den Plan erneut.")
        require(read_private(self.path) == self.original, changed)
        if self.data == json.loads(self.original):
            validate(self.workspace, self.path)
            return
        data = (json.dumps(self.data, indent=2, ensure_ascii=False)+"\n").encode()
        with tempfile.NamedTemporaryFile(dir=self.workspace, prefix=".owner-", suffix=".infraboot", delete=False) as out:
            staged = Path(out.name)
            try:
                os.fchmod(out.fileno(), 0o600)
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
                validate(self.workspace, staged)
                if save:
                    # Serialize other editors and recheck the original after Node validation.
                    with os.fdopen(os.open(self.path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR), "rb+") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        require(read_private(self.path) == self.original and read_private(staged) == data, changed)
                        os.replace(staged, self.path)
                    self.original = data
                    self.saved = copy.deepcopy(self.apps)
            finally:
                staged.unlink(missing_ok=True)

    def missing(self):
        return [(name, key) for name, src in self.apps.items() if src["enabled"] for key in LABELS if not src[key]]


# Dark Novaverse tokens from Web Foundation. Source states also carry text.
PAPER, PANEL, CONTROL = "#14111c", "#1b1526", "#221b30"
INK, MUTED, LINE, LILAC, FOCUS = "#f8f5fa", "#c7bfd4", "#51485f", "#c5a7fc", "#d9bdff"
GOOD, WARN, BAD = "#87ebc4", "#f1cf85", "#ffb0c2"


def status(source):
    if not source["enabled"]:
        return "Aus", "off"
    if any(field_error(k, source[k]) for k in LABELS):
        return "Prüfen", "error"
    missing = sum(not source[k] for k in LABELS)
    return (f"{missing} offen", "draft") if missing else ("Erfasst", "filled")


def resolve_head(repo, result, branch=None):
    try:
        if branch and COMMIT.fullmatch(branch):
            commit = branch
        else:
            commit = owner_sources.head(repo,branch) if branch else owner_sources.head(repo)
        result.put(commit if COMMIT.fullmatch(commit) else None)
    except (ValueError, OSError, subprocess.SubprocessError, IndexError):
        result.put(None)


class Editor:
    def __init__(self, root, plan):
        self.root, self.plan = root, plan
        self.current = None
        self.loading = False
        self.busy = False
        root.title("Epic Nova   /   Deployment-Quellen")
        compact = root.winfo_screenheight() < 740
        root.minsize(890, 600 if compact else 665)
        root.geometry(f"{min(1080, root.winfo_screenwidth()-40)}x{min(702, root.winfo_screenheight()-70)}")
        root.configure(bg=PAPER)
        families = set(font.families(root))
        face = next((f for f in ("Plus Jakarta Sans", "Avenir Next", "Open Sans", "Helvetica") if f in families),
                    font.nametofont("TkDefaultFont").actual("family"))
        mono = "Menlo" if "Menlo" in families else font.nametofont("TkFixedFont").actual("family")
        text, bold = (face, -14), (face, -14, "bold")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", background=CONTROL, foreground=INK, padding=(12, 8), font=bold,
                        bordercolor=LINE, lightcolor=CONTROL, darkcolor=CONTROL, focuscolor=FOCUS)
        style.map("TButton", background=[("active", "#403050")], foreground=[("disabled", MUTED)])
        style.configure("Save.TButton", background=LILAC, foreground=PAPER, padding=(17, 8),
                        lightcolor=LILAC, darkcolor=LILAC, focuscolor=PAPER)
        style.map("Save.TButton", background=[("active", FOCUS)])
        style.configure("TCheckbutton", font=text, background=PAPER, foreground=INK, focuscolor=FOCUS,
                        indicatorbackground=CONTROL, indicatorforeground=PAPER)
        style.map("TCheckbutton", background=[("active", PAPER)],
                  indicatorbackground=[("selected", FOCUS), ("active", LINE)])
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, font=text, foreground=INK,
                        rowheight=43, borderwidth=0, bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL)
        style.map("Treeview", background=[("selected", "#422e61")], foreground=[("selected", INK)],
                  bordercolor=[("focus", FOCUS)])
        rail = tk.Frame(root, bg=PANEL, padx=14, pady=24)
        rail.pack(side="left", fill="y")
        mark = tk.Canvas(rail, width=256, height=36, bg=PANEL, highlightthickness=0)
        mark.pack(anchor="w", padx=8)
        mark.create_oval(5, 6, 31, 32, outline=LILAC, width=2)
        mark.create_line(0, 29, 11, 25, 27, 15, 36, 7, smooth=True, width=2, fill=GOOD)
        mark.create_polygon(29, 0, 31, 6, 37, 8, 31, 10, 29, 16, 27, 10, 21, 8, 27, 6, fill=INK)
        mark.create_text(51, 18, anchor="w", text="EPIC NOVA", font=(face, -17, "bold"), fill=INK)
        tk.Label(rail, text="Git-Quellen", bg=PANEL, fg=INK, font=(face, -22, "bold")).pack(
            anchor="w", padx=8, pady=(27, 10))
        self.tree = ttk.Treeview(rail, selectmode="browse", columns=("state",), show="tree", height=8)
        self.tree.column("#0", width=204, stretch=False)
        self.tree.column("state", width=74, anchor="center", stretch=False)
        for tag, color in (("filled", INK), ("draft", WARN), ("off", MUTED), ("error", BAD)):
            self.tree.tag_configure(tag, foreground=color)
        for name in plan.apps:
            self.tree.insert("", "end", iid=name, text=NAMES.get(name, name))
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        self.summary = tk.Label(rail, bg=PANEL, fg=MUTED, font=text, justify="left")
        self.summary.pack(anchor="w", padx=8, pady=(12, 0))
        body = tk.Frame(root, bg=PAPER, padx=28, pady=12 if compact else 22)
        body.pack(fill="both", expand=True)
        top = tk.Frame(body, bg=PAPER)
        top.pack(fill="x")
        self.enabled = tk.BooleanVar(root)
        ttk.Checkbutton(top, text="Im Deployment", variable=self.enabled).pack(side="right")
        self.title = tk.Label(top, font=(face, -26, "bold"), bg=PAPER, fg=INK)
        self.title.pack(side="left")
        self.relations = tk.Label(body, bg=PAPER, fg=MUTED, font=(face, -13), anchor="w")
        self.relations.pack(fill="x", pady=(1, 8 if compact else 16))
        form = tk.Frame(body, bg=PAPER)
        form.pack(fill="x")
        self.fields, self.values = {}, {}
        for key in LABELS:
            if key not in ("port", "dockerfile"):
                line = tk.Frame(form, bg=PAPER)
                line.pack(fill="x", pady=(0, 6 if compact else 12))
            cell = tk.Frame(line, bg=PAPER)
            paired = key in ("context", "dockerfile", "domain", "port")
            pos = int(key in ("dockerfile", "port"))
            line.columnconfigure(pos, weight=1, uniform="fields")
            cell.grid(row=0, column=pos, sticky="ew", padx=(14 if pos else 0, 0))
            tk.Label(cell, bg=PAPER, fg=MUTED, text=LABELS[key], font=bold).pack(anchor="w", pady=(0, 4))
            var = self.values[key] = tk.StringVar(root)
            if key == "ref":
                self.head = ttk.Button(cell, text="Use HEAD", command=self.use_head)
                self.head.pack(side="right", padx=(10, 0))
            border = tk.Frame(cell, bg=CONTROL, highlightbackground=LINE, highlightthickness=1)
            border.pack(fill="x")
            field = self.fields[key] = tk.Entry(border, textvariable=var, bg=CONTROL, fg=INK, relief="flat",
                                               insertbackground=FOCUS, selectbackground=LILAC,
                                               selectforeground=PAPER, highlightthickness=0, borderwidth=0,
                                               font=(mono, -14), width=10 if paired else 20)
            field.pack(fill="x", ipady=6 if compact else 9, padx=9)
            field.bind("<FocusIn>", lambda _, box=border: box.configure(highlightbackground=FOCUS))
            field.bind("<FocusOut>", lambda _, box=border: box.configure(highlightbackground=LINE))
            var.trace_add("write", self.edit)
        self.enabled.trace_add("write", self.edit)
        tk.Label(body, text="Nur der Pfad wird gespeichert. Zugangsdaten bleiben in der lokalen .env-Datei.",
                 bg=PAPER, fg=MUTED, font=(face, -13)).pack(anchor="w")
        actions = tk.Frame(body, bg=PAPER)
        actions.pack(side="bottom", fill="x")
        ttk.Button(actions, text="Speichern", style="Save.TButton", command=lambda: self.check(True)).pack(side="right")
        ttk.Button(actions, text="Plan prüfen", command=self.check).pack(side="right", padx=10)
        self.file = tk.Label(actions, bg=PAPER, fg=LILAC, font=text)
        self.file.pack(side="left")
        self.notice = tk.Label(body, bg=PAPER, fg=MUTED, font=text, anchor="w", justify="left",
                               height=2, wraplength=500)
        self.notice.pack(fill="x", pady=(10, 4))
        self.notice.bind("<Configure>", lambda e: self.notice.configure(wraplength=max(200, e.width-10)))
        root.protocol("WM_DELETE_WINDOW", self.close)
        if sys.platform == "darwin":
            root.createcommand("tk::mac::Quit", self.close)
        root.bind("<Command-s>" if sys.platform == "darwin" else "<Control-s>", lambda _: self.check(True))
        self.refresh()
        self.tree.selection_set(next(iter(plan.apps)))
        self.select()
        self.message("Leere Felder lassen sich als Entwurf speichern.")

    def message(self, text, color=MUTED):
        self.notice.configure(text=text, fg=color)

    def refresh(self):
        for name, data in self.plan.apps.items():
            label, tag = status(data)
            self.tree.item(name, values=(label,), tags=(tag,))
        active = sum(app["enabled"] for app in self.plan.apps.values())
        self.summary.configure(text=f"{active} von {len(self.plan.apps)} im Deployment\n{len(self.plan.missing())} offene Felder")
        self.file.configure(text=("● " if self.plan.apps != self.plan.saved else "") + self.plan.path.name)

    def select(self, event=None):
        selection = self.tree.selection()
        if not selection or self.current == selection[0]:
            return
        self.current = name = selection[0]
        self.loading = True
        src = self.plan.apps[name]
        for key, var in self.values.items():
            var.set(src[key])
        self.enabled.set(src["enabled"])
        self.loading = False
        self.title.configure(text=NAMES.get(name, name))
        self.relations.configure(text="Benötigt   " + "  /  ".join(NAMES.get(dep, dep) for dep in self.plan.dependencies(name)))
        self.message("")

    def edit(self, *args):
        if self.loading:
            return
        self.plan.apps[self.current].update({k: var.get() for k, var in self.values.items()}, enabled=self.enabled.get())
        self.refresh()
        self.message("")

    def use_head(self):
        if self.busy:
            return
        name, repo, ref = self.current, self.values["repository"].get(), self.values["ref"].get()
        current_context = self.values["context"].get()
        try:
            clone, branch, folder = owner_sources.location({"repository":repo, "context":current_context})
        except ValueError:
            self.message("Gib zuerst die GitHub-URL ohne Anmeldedaten ein.", WARN)
            return
        self.busy = True
        self.head.state(["disabled"])
        self.message("Frage Git-Revision ab. Für private Projekte kann Git im Terminal nachfragen.")
        output = queue.Queue()
        threading.Thread(target=resolve_head, args=(clone, output, branch), daemon=True).start()

        def poll():
            try:
                value = output.get_nowait()
            except queue.Empty:
                self.root.after(100, poll)
                return
            self.busy = False
            self.head.state(["!disabled"])
            if (self.current, self.values["repository"].get(), self.values["ref"].get(),
                    self.values["context"].get()) != (name, repo, ref, current_context):
                self.message("Auswahl oder Quelle geändert. Der vorhandene Commit bleibt erhalten.", WARN)
            elif value:
                self.values["repository"].set(clone)
                self.values["context"].set(folder)
                self.values["ref"].set(value)
                self.message("Git-Revision übernommen. Prüfe Ordner und Commit vor dem Speichern.", GOOD)
            else:
                self.message("HEAD nicht abrufbar. Prüfe die URL und deinen Git-Zugang im Terminal.", BAD)
        poll()

    def check(self, save=False):
        try:
            self.plan.check(save)
        except Invalid as exc:
            self.message(str(exc), BAD)
            return False
        except OSError:
            self.message("Zugriff fehlgeschlagen. Prüfe Dateirechte und ob ein anderer Editor den Plan hält.", BAD)
            return False
        self.refresh()
        missing = self.plan.missing()
        text = "Gespeichert." if save else "Planstruktur geprüft."
        if missing:
            name, key = missing[0]
            text += f" Entwurf mit {len(missing)} leeren Feldern. Als Nächstes {name} / {LABELS[key]}."
        else:
            text += " Prüfe vor dem Deployment die lokalen Dateien und Zugangsdaten."
        self.message(text, WARN if missing else GOOD)
        return True

    def close(self):
        if self.plan.apps != self.plan.saved:
            answer = messagebox.askyesnocancel("Änderungen speichern?", "Soll owner.infraboot vor dem Schließen gespeichert werden?")
            if answer is None or (answer and not self.check(True)):
                return
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    if tk is None:
        sys.exit(f"Tk fehlt. Installiere es mit brew install python-tk@{sys.version_info.major}.{sys.version_info.minor}")
    try:
        document = Plan(args.workspace, args.plan)
        root = tk.Tk()
    except Invalid as exc:
        sys.exit(str(exc))
    except (ValueError, OSError):
        sys.exit("Der lokale Plan konnte nicht gelesen werden. Prüfe Arbeitsordner und Dateirechte.")
    except tk.TclError:
        sys.exit("Das Menü benötigt eine grafische Sitzung. Starte es direkt auf dem Mac.")
    Editor(root, document)
    root.mainloop()


if __name__ == "__main__":
    main()
