"""Installatore e disinstallatore di GitQuick (procedura guidata).

Uso da riga di comando (per prove e installazioni automatiche):
  Setup.exe --silent [--dir CARTELLA] [--no-desktop] [--no-startmenu]
  uninstall.exe --uninstall [--silent] [--purge] [--save-keys]
      --purge      elimina anche impostazioni, token e chiavi
      --save-keys  salva token e chiavi in "Token Api Key.txt" sul desktop prima di disinstallare
Se GitQuick è già installato, Setup.exe --silent lo aggiorna (o lo reinstalla) nella stessa cartella.
"""
import base64
import ctypes
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import winreg
import zipfile
from ctypes import wintypes
from pathlib import Path

import customtkinter as ctk
from PIL import Image
from tkinter import filedialog

APP = "GitQuick"
VERSION = "1.1.5"
REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\GitQuick"
NO_WINDOW = 0x08000000
BREAKAWAY = 0x01000000
NEW_GROUP = 0x00000200
C = dict(bg="#0d1117", panel="#161b22", border="#30363d", text="#e6edf3", muted="#8b949e",
         green="#238636", green_h="#2ea043", blue="#1f6feb", red="#da3633")


def res(rel):
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / rel


def known_folder(csidl):
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf)
    return Path(buf.value)


def desktop():
    return known_folder(0x10)


def programs():
    return known_folder(0x02)


DEFAULT_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "GitQuick"
APPDATA_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "GitQuick"


def log(msg):
    try:
        with open(Path(os.environ.get("TEMP", ".")) / "GitQuick_setup.log", "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def is_registered():
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY))
        return True
    except OSError:
        return False


def installed_dir():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY) as k:
            p = Path(winreg.QueryValueEx(k, "InstallLocation")[0])
            if p.exists():
                return p
    except OSError:
        pass
    # non registrata in Windows ma presente nella cartella predefinita: la tratto come installata
    return DEFAULT_DIR if (DEFAULT_DIR / "GitQuick.exe").exists() else None


def own_dir():
    """Cartella da cui gira questo uninstall.exe (se lo è), altrimenti None."""
    if getattr(sys, "frozen", False) and Path(sys.executable).name.lower() == "uninstall.exe":
        return Path(sys.executable).parent
    return None


def installed_version():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY) as k:
            return str(winreg.QueryValueEx(k, "DisplayVersion")[0])
    except OSError:
        pass
    d = installed_dir()  # installazione non registrata: leggo la versione dal sorgente installato
    if d:
        try:
            for line in (d / "sorgente" / "installer.py").read_text(encoding="utf-8").splitlines():
                if line.startswith("VERSION = "):
                    return line.split('"')[1]
        except Exception:
            pass
    return "0"


def ver_tuple(v):
    return tuple(int(x) for x in (v.split(".") + ["0", "0", "0"])[:3] if x.isdigit()) or (0, 0, 0)


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_decrypt(b64):
    """Decifra i valori salvati da GitQuick (DPAPI di Windows, stesso utente)."""
    if not b64:
        return ""
    try:
        raw = base64.b64decode(b64)
    except Exception:
        return ""
    try:
        buf = ctypes.create_string_buffer(raw, len(raw))
        bin_ = _Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        bout = _Blob()
        if ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(bin_), None, None, None, None, 0, ctypes.byref(bout)):
            data = ctypes.string_at(bout.pbData, bout.cbData)
            ctypes.windll.kernel32.LocalFree(bout.pbData)
            return data.decode("utf-8")
    except Exception:
        log("dpapi_decrypt: " + traceback.format_exc())
    try:  # senza DPAPI (pywin32 assente) l'app salva solo in base64
        return raw.decode("utf-8")
    except Exception:
        return ""


def save_keys_file():
    """Scrive «Token Api Key.txt» sul desktop con token e chiavi inseriti dall'utente. Ritorna il percorso."""
    try:
        cfg = json.loads((APPDATA_DIR / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    token, key = dpapi_decrypt(cfg.get("token", "")), dpapi_decrypt(cfg.get("api_key", ""))
    if not token and not key:
        return None
    path = desktop() / "Token Api Key.txt"
    lines = ["", "=" * 62, f"GitQuick - dati salvati il {datetime.datetime.now():%d/%m/%Y alle %H:%M}", "=" * 62,
             "ATTENZIONE: questo file contiene dati segreti scritti in chiaro.",
             "Non condividerlo e cancellalo dopo averli messi al sicuro.", ""]
    if token:
        lines.append(f"Token GitHub:   {token}")
    if key:
        lines += [f"Provider IA:    {cfg.get('provider', '')}", f"Modello IA:     {cfg.get('model', '')}",
                  f"Chiave API IA:  {key}"]
    with open(path, "a", encoding="utf-8-sig") as f:
        f.write("\n".join(lines) + "\n")
    return path


def kill_app():
    subprocess.run(["taskkill", "/F", "/IM", "GitQuick.exe"], capture_output=True, creationflags=NO_WINDOW)


def make_shortcut(lnk, target, workdir, icon, desc):
    Path(lnk).parent.mkdir(parents=True, exist_ok=True)
    q = lambda s: str(s).replace("'", "''")
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
          f"$s.TargetPath='{q(target)}';$s.WorkingDirectory='{q(workdir)}';"
          f"$s.IconLocation='{q(icon)}';$s.Description='{q(desc)}';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, check=True,
                   creationflags=NO_WINDOW)


def remove_hook():
    """Toglie da ~/.claude/settings.json l'hook di GitQuick (lascia intatti gli altri)."""
    p = Path.home() / ".claude" / "settings.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        stop = data.get("hooks", {}).get("Stop")
        if not stop:
            return
        changed = False
        for g in stop:
            keep = [h for h in g.get("hooks", [])
                    if not ("gitquick" in str(h.get("command", "")).lower()
                            and str(h.get("command", "")).lower().endswith("--hook"))]
            if len(keep) != len(g.get("hooks", [])):
                changed, g["hooks"] = True, keep
        if not changed:
            return
        data["hooks"]["Stop"] = [g for g in stop if g.get("hooks")]
        if not data["hooks"]["Stop"]:
            data["hooks"].pop("Stop")
        if not data["hooks"]:
            data.pop("hooks")
        shutil.copy2(p, p.with_suffix(".json.bak-gitquick"))
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        log("remove_hook: " + traceback.format_exc())


def install(opts, progress=lambda f: None, say=lambda t: None):
    d = Path(opts["dir"]).expanduser()
    if d.exists() and any(d.iterdir()) and not (d / "GitQuick.exe").exists() and not (d / "uninstall.exe").exists():
        d = d / "GitQuick"  # cartella scelta non vuota e non nostra: uso una sottocartella
    update = (d / "GitQuick.exe").exists()
    say("Chiudo GitQuick se è aperto…")
    kill_app()
    d.mkdir(parents=True, exist_ok=True)
    if update:
        cfgp = APPDATA_DIR / "config.json"
        if cfgp.exists():  # i salvataggi non si toccano; ne tengo comunque una copia
            try:
                shutil.copy2(cfgp, APPDATA_DIR / "config.json.bak-prima-aggiornamento")
            except OSError:
                log("backup config: " + traceback.format_exc())
    if update:  # tolgo la vecchia versione; il vecchio sorgente (se l'hai modificato) resta in «sorgente_precedente»
        say("Preparo l'aggiornamento…")
        shutil.rmtree(d / "_internal", ignore_errors=True)
        try:
            (d / "GitQuick.exe").unlink()
        except OSError:
            pass
        if (d / "sorgente").exists():
            shutil.rmtree(d / "sorgente_precedente", ignore_errors=True)
            try:
                (d / "sorgente").rename(d / "sorgente_precedente")
            except OSError:
                shutil.rmtree(d / "sorgente", ignore_errors=True)
    with zipfile.ZipFile(res("payload.zip")) as z:
        infos = z.infolist()
        total = sum(i.file_size for i in infos) or 1
        done = 0
        for info in infos:
            if info.filename.startswith("app/"):
                dest = d / info.filename[4:]
            elif info.filename.startswith("src/"):
                dest = d / "sorgente" / info.filename[4:]
            else:
                continue
            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            say(f"Copio {dest.name}")
            with z.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 256)
            done += info.file_size
            progress(done / total * 0.92)
    say("Creo il disinstallatore…")
    if getattr(sys, "frozen", False):
        shutil.copy2(sys.executable, d / "uninstall.exe")
    exe, ico = d / "GitQuick.exe", d / "sorgente" / "assets" / "icon.ico"
    ico = ico if ico.exists() else exe
    say("Creo i collegamenti…")
    if opts.get("desktop", True):
        make_shortcut(desktop() / "GitQuick.lnk", exe, d, ico, "GitQuick - commit e GitHub in un click")
    if opts.get("startmenu", True):
        make_shortcut(programs() / "GitQuick" / "GitQuick.lnk", exe, d, ico, "GitQuick - commit e GitHub in un click")
    progress(0.97)
    say("Registro il programma in Windows…")
    size_kb = int(sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) / 1024)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_WRITE) as k:
        for name, val in (("DisplayName", "GitQuick"), ("DisplayVersion", VERSION), ("Publisher", "GitQuick"),
                          ("InstallLocation", str(d)), ("DisplayIcon", str(exe)),
                          ("UninstallString", f'"{d / "uninstall.exe"}" --uninstall'),
                          ("QuietUninstallString", f'"{d / "uninstall.exe"}" --uninstall --silent')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        for name, val in (("EstimatedSize", size_kb), ("NoModify", 1), ("NoRepair", 1)):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, val)
    progress(1.0)
    return d


def uninstall(purge=False, progress=lambda f: None, say=lambda t: None, save_keys=False):
    d = own_dir() or installed_dir() or Path(sys.executable).parent
    ours = (d / "GitQuick.exe").exists() and (d / "uninstall.exe").exists()
    saved = None
    if save_keys:
        say("Salvo token e chiavi sul desktop…")
        try:
            saved = save_keys_file()
        except Exception:
            log("save_keys_file: " + traceback.format_exc())
    say("Chiudo GitQuick…")
    kill_app()
    progress(0.2)
    say("Rimuovo i collegamenti…")
    for lnk in (desktop() / "GitQuick.lnk", programs() / "GitQuick" / "GitQuick.lnk"):
        try:
            lnk.unlink()
        except OSError:
            pass
    try:
        (programs() / "GitQuick").rmdir()
    except OSError:
        pass
    progress(0.4)
    say("Rimuovo l'integrazione con Claude Code…")
    remove_hook()
    progress(0.55)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REG_KEY)
    except OSError:
        pass
    if purge:
        say("Elimino impostazioni, token e chiavi…")
        shutil.rmtree(APPDATA_DIR, ignore_errors=True)
    progress(0.8)
    say("Elimino i file del programma…")
    if ours:
        # 1) cancello subito tutto tranne questo exe (che non può cancellare sé stesso mentre gira)
        for child in list(d.iterdir()):
            if child.name.lower() == "uninstall.exe":
                continue
            for _ in range(3):
                try:
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
                    break
                except OSError:
                    time.sleep(1)
        progress(0.95)
        # 2) un processo a parte elimina l'ultimo file e la cartella appena questo exe si chiude
        q = str(d).replace("'", "''")
        ps = (f"for($i=0;$i -lt 30 -and (Test-Path -LiteralPath '{q}');$i++)"
              f"{{ Start-Sleep 1; Remove-Item -LiteralPath '{q}' -Recurse -Force -ErrorAction SilentlyContinue }}")
        cmd = ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps]
        try:  # preferisco staccarlo anche da un eventuale job di Windows; se non è permesso, riprovo senza
            subprocess.Popen(cmd, creationflags=NO_WINDOW | BREAKAWAY | NEW_GROUP, close_fds=True)
        except OSError:
            subprocess.Popen(cmd, creationflags=NO_WINDOW | NEW_GROUP, close_fds=True)
    progress(1.0)
    return saved


# ───────────────────────────────── procedura guidata ─────────────────────────────────
class Wizard(ctk.CTk):
    def __init__(self, uninstall_mode=False):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.un = uninstall_mode
        self.title("Disinstalla GitQuick" if uninstall_mode else "Installazione di GitQuick")
        self.geometry("740x480")
        self.resizable(False, False)
        self.configure(fg_color=C["bg"])
        try:
            self.iconbitmap(str(res("assets/icon.ico")))
        except Exception:
            pass
        self.existing = installed_dir()
        self.v_dir = ctk.StringVar(value=str(self.existing or DEFAULT_DIR))
        self.v_desktop = ctk.BooleanVar(value=True)
        self.v_start = ctk.BooleanVar(value=True)
        self.v_launch = ctk.BooleanVar(value=True)
        self.v_purge = ctk.BooleanVar(value=False)
        self.v_save = ctk.BooleanVar(value=True)
        self.updating = False

        side = ctk.CTkFrame(self, width=210, corner_radius=0, fg_color=C["panel"], border_color=C["border"],
                            border_width=1)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        try:
            img = ctk.CTkImage(Image.open(res("assets/icon.png")), size=(110, 110))
            ctk.CTkLabel(side, text="", image=img).pack(pady=(46, 10))
        except Exception:
            pass
        ctk.CTkLabel(side, text="GitQuick", font=("Segoe UI", 24, "bold")).pack()
        ctk.CTkLabel(side, text=f"Versione {VERSION}", text_color=C["muted"]).pack(pady=(0, 6))
        ctk.CTkLabel(side, text="Commit e GitHub\nin un click", text_color=C["muted"],
                     font=("Segoe UI", 12)).pack(pady=(10, 0))

        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.pack(side="left", fill="both", expand=True, padx=28, pady=24)
        if uninstall_mode:
            self.page_uninstall()
        elif self.existing:
            self.page_existing()
        else:
            self.page_welcome()

    # --- utilità ---
    def clear(self):
        for w in self.body.winfo_children():
            w.destroy()

    def head(self, title, sub=""):
        ctk.CTkLabel(self.body, text=title, font=("Segoe UI", 22, "bold"), anchor="w").pack(anchor="w")
        if sub:
            ctk.CTkLabel(self.body, text=sub, text_color=C["muted"], anchor="w", justify="left",
                         wraplength=440).pack(anchor="w", pady=(4, 10))

    def footer(self, buttons):
        row = ctk.CTkFrame(self.body, fg_color="transparent")
        row.pack(side="bottom", fill="x", pady=(10, 0))
        for text, cmd, kind in reversed(buttons):
            col = {"green": (C["green"], C["green_h"]), "gray": ("#21262d", "#30363d")}[kind]
            ctk.CTkButton(row, text=text, command=cmd, fg_color=col[0], hover_color=col[1], height=36, width=120,
                          border_width=1 if kind == "gray" else 0, border_color=C["border"]).pack(
                side="right", padx=(8, 0))

    def bullets(self, items):
        for t in items:
            ctk.CTkLabel(self.body, text="•  " + t, anchor="w", justify="left", wraplength=450,
                         font=("Segoe UI", 13)).pack(anchor="w", pady=3)

    # --- installazione ---
    def page_existing(self):
        """GitQuick è già installato: aggiorna / reinstalla / disinstalla."""
        self.clear()
        cur = installed_version()
        if ver_tuple(VERSION) > ver_tuple(cur):
            title, label = "Aggiornamento disponibile", "Aggiorna"
            sub = (f"Hai GitQuick {cur}: questa installazione porta alla versione {VERSION}.\n"
                   "Impostazioni, token e chiavi restano dove sono.")
        elif ver_tuple(VERSION) == ver_tuple(cur):
            title, label = "GitQuick è già installato", "Aggiorna"
            sub = (f"La versione {cur} è già sul tuo computer. «Aggiorna» ricopia i file (ripara) e "
                   "lascia impostazioni, token e chiavi dove sono.")
        else:
            title, label = "Hai una versione più recente", "Installa comunque"
            sub = f"Sul computer c'è la {cur}, questo programma installa la {VERSION}. Vuoi tornare indietro?"
        self.head(title, sub)
        self.bullets([f"Cartella: {self.existing}", "Se hai modificato il codice in «sorgente», la vecchia copia "
                                                      "resta in «sorgente_precedente»."])
        self.footer([("Annulla", self.destroy, "gray"), ("Disinstalla", self.page_uninstall, "gray"),
                     (label, self.start_update, "green")])

    def start_update(self):
        d = self.existing
        fresh = not is_registered()  # installazione "orfana": ricreo anche i collegamenti
        opts = dict(dir=str(d), desktop=fresh or (desktop() / "GitQuick.lnk").exists(),
                    startmenu=fresh or (programs() / "GitQuick" / "GitQuick.lnk").exists())
        self.updating = True
        self.run_install(opts, "Aggiornamento in corso…")

    def page_welcome(self):
        self.clear()
        self.head("Benvenuto in GitQuick", "Questa procedura installa GitQuick sul tuo computer.")
        self.bullets(["Commit, push e creazione di repository GitHub in un click",
                      "Trascini una cartella e fai tutto da lì",
                      "IA facoltativa: Gemini, OpenAI oppure Claude",
                      "Nessuna chiave inclusa: al primo avvio ti guido passo passo"])
        self.footer([("Annulla", self.destroy, "gray"), ("Avanti", self.page_options, "green")])

    def page_options(self):
        self.clear()
        self.head("Dove installare", "GitQuick verrà copiato in questa cartella (non serve essere amministratore).")
        row = ctk.CTkFrame(self.body, fg_color="transparent")
        row.pack(fill="x")
        ctk.CTkEntry(row, textvariable=self.v_dir, fg_color=C["bg"], border_color=C["border"]).pack(
            side="left", fill="x", expand=True)
        ctk.CTkButton(row, text="Sfoglia…", width=90, fg_color="#21262d", hover_color="#30363d",
                      command=self.browse).pack(side="left", padx=(8, 0))
        ctk.CTkCheckBox(self.body, text="Collegamento sul desktop", variable=self.v_desktop,
                        fg_color=C["blue"]).pack(anchor="w", pady=(18, 4))
        ctk.CTkCheckBox(self.body, text="Collegamento nel menu Start", variable=self.v_start,
                        fg_color=C["blue"]).pack(anchor="w", pady=4)
        ctk.CTkLabel(self.body, text="Spazio richiesto: circa 130 MB (programma + codice sorgente).",
                     text_color=C["muted"]).pack(anchor="w", pady=(14, 0))
        self.footer([("Indietro", self.page_welcome, "gray"), ("Installa", self.start_install, "green")])

    def browse(self):
        p = filedialog.askdirectory(title="Scegli la cartella di installazione")
        if p:
            self.v_dir.set(str(Path(p)))

    def progress_page(self, title, sub):
        self.clear()
        self.head(title, sub)
        self.pbar = ctk.CTkProgressBar(self.body, progress_color=C["green"], height=14)
        self.pbar.pack(fill="x", pady=(24, 8))
        self.pbar.set(0)
        self.pstat = ctk.CTkLabel(self.body, text="", text_color=C["muted"], anchor="w")
        self.pstat.pack(anchor="w")

    def start_install(self):
        opts = dict(dir=self.v_dir.get().strip(), desktop=self.v_desktop.get(), startmenu=self.v_start.get())
        if not opts["dir"]:
            return
        self.run_install(opts, "Installazione in corso…")

    def run_install(self, opts, title):
        self.progress_page(title, "Non chiudere questa finestra.")
        def w():
            try:
                d = install(opts, lambda f: self.after(0, self.pbar.set, f),
                            lambda t: self.after(0, self.pstat.configure, {"text": t[:70]}))
                self.after(0, self.page_done, d)
            except Exception:
                log(traceback.format_exc())
                self.after(0, self.page_error, traceback.format_exc().strip().splitlines()[-1])
        threading.Thread(target=w, daemon=True).start()

    def page_done(self, d):
        self.clear()
        self.installed = d
        if self.updating:
            self.head("GitQuick è aggiornato", f"Ora hai la versione {VERSION}.\nI tuoi salvataggi sono intatti.\n"
                                              f"Cartella:\n{d}")
        else:
            self.head("GitQuick è pronto", f"Installato in:\n{d}")
        ctk.CTkCheckBox(self.body, text="Avvia GitQuick adesso", variable=self.v_launch,
                        fg_color=C["blue"]).pack(anchor="w", pady=(10, 0))
        self.footer([("Fine", self.finish, "green")])

    def finish(self):
        if self.v_launch.get() and not self.un:
            try:
                subprocess.Popen([str(self.installed / "GitQuick.exe")], cwd=str(self.installed))
            except Exception:
                log(traceback.format_exc())
        self.destroy()

    def page_error(self, msg):
        self.clear()
        self.head("Qualcosa è andato storto", msg[:260] + "\n\nDettagli in: %TEMP%\\GitQuick_setup.log")
        self.footer([("Chiudi", self.destroy, "gray"), ("Riprova", self.page_options, "green")])

    # --- disinstallazione ---
    def page_uninstall(self):
        self.clear()
        d = self.existing or Path(sys.executable).parent
        self.head("Disinstalla GitQuick", f"Verrà rimosso da:\n{d}")
        self.bullets(["Collegamenti sul desktop e nel menu Start",
                      "Integrazione con Claude Code (hook)",
                      "Tutti i file nella cartella, compresa «sorgente»"])
        ctk.CTkCheckBox(self.body, text="Salva token e chiavi in «Token Api Key.txt» sul desktop",
                        variable=self.v_save, fg_color=C["blue"]).pack(anchor="w", pady=(14, 0))
        ctk.CTkCheckBox(self.body, text="Elimina anche impostazioni, token GitHub e chiavi IA",
                        variable=self.v_purge, fg_color=C["red"]).pack(anchor="w", pady=(8, 0))
        self.footer([("Annulla", self.destroy, "gray"), ("Disinstalla", self.start_uninstall, "green")])

    def start_uninstall(self):
        self.progress_page("Disinstallazione…", "Un momento.")
        def w():
            try:
                saved = uninstall(self.v_purge.get(), lambda f: self.after(0, self.pbar.set, f),
                                  lambda t: self.after(0, self.pstat.configure, {"text": t}),
                                  save_keys=self.v_save.get())
                self.after(0, self.page_uninstalled, saved)
            except Exception:
                log(traceback.format_exc())
                self.after(0, self.page_error, traceback.format_exc().strip().splitlines()[-1])
        threading.Thread(target=w, daemon=True).start()

    def page_uninstalled(self, saved=None):
        self.clear()
        sub = "I file residui vengono eliminati in pochi secondi."
        if saved:
            sub += f"\n\nToken e chiavi sono nel file «{Path(saved).name}» sul desktop: mettili al sicuro e poi cancellalo."
        elif self.v_save.get():
            sub += "\n\nNon c'erano token o chiavi da salvare."
        self.head("GitQuick è stato rimosso", sub)
        self.footer([("Fine", self.destroy, "green")])


def main():
    a = sys.argv[1:]
    unin = "--uninstall" in a or Path(sys.executable).name.lower() == "uninstall.exe"
    if "--silent" in a:
        try:
            if unin:
                uninstall("--purge" in a, save_keys="--save-keys" in a)
            else:
                d = a[a.index("--dir") + 1] if "--dir" in a else str(installed_dir() or DEFAULT_DIR)
                install(dict(dir=d, desktop="--no-desktop" not in a, startmenu="--no-startmenu" not in a))
            sys.exit(0)
        except SystemExit:
            raise
        except Exception:
            log(traceback.format_exc())
            sys.exit(1)
    Wizard(unin).mainloop()


if __name__ == "__main__":
    main()
