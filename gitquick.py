"""GitQuick - commit, push e creazione repository GitHub in un click.

- Git: usa il `git` installato sul PC.
- GitHub: usa le API REST con un Personal Access Token (nessun GitHub Desktop).
- IA (facoltativa): Google Gemini, OpenAI o Anthropic (Claude).
"""
import base64
import datetime
import json
import logging
import platform
import queue
import shutil
import sys
import time
import os
import re
import subprocess
import threading
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

import customtkinter as ctk
import requests
from tkinter import filedialog, messagebox
from tkinterdnd2 import DND_FILES, TkinterDnD

try:
    import win32crypt  # cifratura DPAPI legata all'utente Windows
except Exception:  # pragma: no cover
    win32crypt = None

APP_NAME = "GitQuick"
APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
CONFIG_FILE = APP_DIR / "config.json"
NO_WINDOW = 0x08000000
GH_API = "https://api.github.com"
AI_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-sonnet-5-5"

C = dict(bg="#0d1117", panel="#161b22", border="#30363d", text="#e6edf3",
         muted="#8b949e", green="#238636", green_h="#2ea043", blue="#1f6feb",
         red="#da3633", input="#0d1117")

DEFAULT_IGNORE = """# Generato da GitQuick
__pycache__/
*.pyc
.venv/
venv/
node_modules/
dist/
build/
*.egg-info/
releases/
.env
.env.*
*.log
.idea/
.vscode/
.DS_Store
Thumbs.db
"""

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".idea", ".vscode"}
SECRET_NAMES = {".env", "id_rsa", "id_ed25519"}
KEY_FILES = ["README.md", "package.json", "pyproject.toml", "requirements.txt", "setup.py",
             "Cargo.toml", "go.mod", "pom.xml", "index.html", "main.py", "app.py", "index.js",
             "main.js", "src/main.py", "src/index.js"]


# ───────────────────────── configurazione e segreti ─────────────────────────
# ───────────────────────── log per lo sviluppo (non visibili nell'app) ─────────────────────────
LOG = logging.getLogger("gitquick")
LOG_DIR = APP_DIR / "logs"
_SECRET_RES = [re.compile(p) for p in (
    r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}", r"github_pat_[A-Za-z0-9_]{16,}",
    r"AIza[0-9A-Za-z_\-]{20,}", r"AQ\.[A-Za-z0-9_\-]{20,}", r"sk-[A-Za-z0-9_\-]{20,}",
    r"(?i)(?:Basic|Bearer)\s+[A-Za-z0-9+/=._\-]{16,}", r"(?i)x-api-key['\":\s=]+\S+")]


def redact(text):
    for rx in _SECRET_RES:
        text = rx.sub("***", text)
    return text


class _SafeFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def init_logging(hook=False):
    """File di log in %APPDATA%\\GitQuick\\logs: gitquick.log (app), autopush.log (hook), errori.log (solo problemi)."""
    if LOG.handlers:
        return
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        LOG.setLevel(logging.DEBUG)
        LOG.propagate = False
        fmt = _SafeFormatter("%(asctime)s [%(levelname)-8s] [%(threadName)s] %(module)s.%(funcName)s:%(lineno)d  "
                             "%(message)s")
        h = RotatingFileHandler(LOG_DIR / ("autopush.log" if hook else "gitquick.log"),
                                maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        h.setFormatter(fmt)
        LOG.addHandler(h)
        if not hook:
            eh = RotatingFileHandler(LOG_DIR / "errori.log", maxBytes=500_000, backupCount=3, encoding="utf-8")
            eh.setLevel(logging.WARNING)
            eh.setFormatter(fmt)
            LOG.addHandler(eh)
        for old in ("errori.log", "autopush.log"):  # vecchi file della prima versione
            try:
                (APP_DIR / old).unlink()
            except OSError:
                pass
        sys.excepthook = lambda t, v, tb: LOG.critical("Eccezione non gestita", exc_info=(t, v, tb))
        threading.excepthook = lambda a: LOG.critical(
            "Eccezione non gestita nel thread %s", getattr(a.thread, "name", "?"),
            exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
        try:
            gv = subprocess.run(["git", "--version"], capture_output=True, text=True,
                                creationflags=NO_WINDOW).stdout.strip()
        except Exception:
            gv = "git non trovato"
        LOG.info("=== GitQuick avviato (%s) === exe=%s python=%s os=%s %s | %s",
                 "HOOK" if hook else "APP", bool(getattr(sys, "frozen", False)), platform.python_version(),
                 platform.system(), platform.version(), gv)
    except Exception:
        LOG.addHandler(logging.NullHandler())


def _enc(s: str) -> str:
    if not s:
        return ""
    raw = s.encode()
    if win32crypt:
        raw = win32crypt.CryptProtectData(raw, None, None, None, None, 0)
    return base64.b64encode(raw).decode()


def _dec(s: str) -> str:
    if not s:
        return ""
    try:
        raw = base64.b64decode(s)
        if win32crypt:
            raw = win32crypt.CryptUnprotectData(raw, None, None, None, 0)[1]
        return raw.decode()
    except Exception:
        return ""


class Config:
    def __init__(self):
        self.d = {"token": "", "api_key": "", "model": DEFAULT_MODEL, "lang": "Italiano",
                  "recent": [], "programs": [], "ai": False, "readme": False, "push": True, "private": True, "organize": True}
        try:
            self.d.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
        for k, v in (("pinned", []), ("muted", []), ("names", {}), ("colors", {}), ("notif", {})):
            self.d.setdefault(k, v)
        if "ai_set" not in self.d:  # prima c'erano i campi a mano: se c'è una chiave, l'IA è già impostata
            self.d["ai_set"] = bool(self.d.get("api_key")) and self.d.get("provider") in PROVIDERS
        if "proj_progs" not in self.d:  # migrazione dalla vecchia impostazione globale
            auto = [p["name"] for p in self.d.get("programs", []) if p.get("auto", True)]
            self.d["proj_progs"] = ({os.path.normcase(os.path.normpath(r)): list(auto)
                                     for r in self.d.get("recent", [])} if auto else {})

    def save(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(self.d, indent=2), encoding="utf-8")

    token = property(lambda s: _dec(s.d["token"]), lambda s, v: s.d.__setitem__("token", _enc(v)))
    api_key = property(lambda s: _dec(s.d["api_key"]), lambda s, v: s.d.__setitem__("api_key", _enc(v)))

    def add_recent(self, p):
        r = [x for x in self.d["recent"] if x != p]
        self.d["recent"] = ([p] + r)[:40]
        self.save()

    def remove_recent(self, p):
        self.d["recent"] = [x for x in self.d["recent"] if x != p]
        self.save()


# ───────────────────────────── git e GitHub ─────────────────────────────
class GitError(Exception):
    pass


def git(cwd, *args, token=None, check=True, timeout=None):
    cmd = ["git"]
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        cmd += ["-c", f"http.extraheader=Authorization: Basic {basic}"]
    cmd += list(args)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", creationflags=NO_WINDOW, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {' '.join(args)}: tempo scaduto")
    LOG.debug("git %s | cwd=%s | rc=%s | %.2fs%s", " ".join(args), cwd, r.returncode, time.time() - t0,
              " | con token" if token else "")
    if r.returncode != 0:
        LOG.log(logging.WARNING if check else logging.DEBUG, "git %s -> stderr: %s", " ".join(args),
                (r.stderr or r.stdout).strip()[:800])
    if check and r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        if token:
            msg = msg.replace(token, "***")
        raise GitError(msg or f"git {' '.join(args)} fallito")
    return r.stdout.strip()


def is_repo(p):
    r = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=p, capture_output=True,
                       text=True, creationflags=NO_WINDOW)
    return r.returncode == 0 and r.stdout.strip() == "true"


def gh(method, path, token, extra=None, **kw):
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28", **(extra or {})}
    t0 = time.time()
    try:
        resp = requests.request(method, GH_API + path, headers=h, timeout=30, **kw)
    except Exception:
        LOG.error("GitHub %s %s: richiesta fallita", method, path, exc_info=True)
        raise
    LOG.debug("GitHub %s %s -> HTTP %s (%.2fs)", method, path.split("?")[0], resp.status_code, time.time() - t0)
    if resp.status_code >= 400:
        LOG.warning("GitHub %s %s -> HTTP %s: %s", method, path.split("?")[0], resp.status_code, resp.text[:300])
    return resp


TOKEN_URL = ("https://github.com/settings/tokens/new?scopes=repo,workflow,notifications"
             "&description=GitQuick&default_expires_at=90")


def web_url(remote):
    m = re.match(r"git@github\.com:(.+?)(?:\.git)?$", remote or "")
    if m:
        return f"https://github.com/{m.group(1)}"
    return remote.removesuffix(".git") if (remote or "").startswith("http") else ""


def find_executable(name, budget=6.0):
    """Cerca un eseguibile per nome: PATH, registro, Menu Start, poi cartelle programmi (tempo limitato)."""
    n = name.strip().strip('"')
    if not n:
        return None
    base = n if n.lower().endswith((".exe", ".bat", ".cmd")) else n + ".exe"
    w = shutil.which(n) or shutil.which(base)
    if w:
        return w
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{base}") as k:
                    v = winreg.QueryValue(k, None).strip().strip('"')
                    if v and os.path.exists(v):
                        return v
            except OSError:
                pass
    except ImportError:
        pass
    try:  # collegamenti del Menu Start
        import win32com.client
        sh = win32com.client.Dispatch("WScript.Shell")
        for root in (os.path.join(os.environ.get("ProgramData", ""), r"Microsoft\Windows\Start Menu\Programs"),
                     os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs")):
            for dp, _, fns in os.walk(root):
                for f in fns:
                    fl = f.lower()
                    if fl.endswith(".lnk") and n.lower() in fl and "uninstall" not in fl:
                        tgt = sh.CreateShortCut(os.path.join(dp, f)).Targetpath
                        if tgt.lower().endswith(".exe") and os.path.exists(tgt):
                            return tgt
    except Exception:
        pass
    t0, low = time.time(), base.lower()

    def walk(d, depth):
        if time.time() - t0 > budget or depth > 3:
            return None
        subs = []
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.is_file() and e.name.lower() == low:
                        return e.path
                    if e.is_dir(follow_symlinks=False):
                        subs.append(e.path)
        except OSError:
            return None
        for s in subs:
            r = walk(s, depth + 1)
            if r:
                return r
        return None

    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if root and os.path.isdir(root):
            r = walk(root, 0)
            if r:
                return r
    return None


def slugify(name):
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.")
    return s or "nuovo-progetto"


def read_text(path, limit=1500):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read(limit)
    except Exception:
        return ""


def file_tree(root, max_entries=120):
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in SKIP_DIRS)
        rel = os.path.relpath(dp, root)
        for f in sorted(fn):
            if f in SECRET_NAMES or f.startswith(".env"):
                continue
            out.append(os.path.normpath(os.path.join(rel, f)).replace("\\", "/"))
            if len(out) >= max_entries:
                return out
    return out


def project_context(root):
    parts = ["FILE:\n" + "\n".join(file_tree(root))]
    for k in KEY_FILES:
        t = read_text(os.path.join(root, k))
        if t:
            parts.append(f"--- {k} ---\n{t}")
        if len("".join(parts)) > 9000:
            break
    return "\n".join(parts)[:10000]


def change_context(root, only=None):
    spec = ["--", *only] if only else []
    status = git(root, "status", "--porcelain", "-uall", *spec, check=False)
    ctx = ["MODIFICHE:\n" + status[:3000]]
    has_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                              creationflags=NO_WINDOW).returncode == 0
    if has_head:
        ctx.append("DIFF:\n" + git(root, "diff", "HEAD", "--unified=2", *spec, check=False)[:9000])
        for line in status.splitlines():
            if line.startswith("??") and sum(len(x) for x in ctx) < 12000:
                f = line[3:].strip().strip('"')
                if Path(f).name not in SECRET_NAMES and not f.startswith(".env"):
                    ctx.append(f"--- nuovo: {f} ---\n" + read_text(os.path.join(root, f), 800))
    else:
        ctx.append(project_context(root))
    return "\n".join(ctx)[:14000]


# ─────────────────────────────────── IA ───────────────────────────────────
PROVIDERS = {
    "Google Gemini": dict(kind="openai", base="https://generativelanguage.googleapis.com/v1beta/openai",
                          key=True, key_url="https://aistudio.google.com/apikey",
                          key_re=r"AIza[0-9A-Za-z_\-]{30,}|AQ\.[A-Za-z0-9_\-]{30,}", short="Google AI Studio"),
    "OpenAI": dict(kind="openai", base="https://api.openai.com/v1", key=True,
                   key_url="https://platform.openai.com/api-keys", key_re=r"sk-(?!ant-)[A-Za-z0-9_\-]{30,}",
                   short="OpenAI"),
    "Anthropic (Claude)": dict(kind="anthropic", base=AI_URL, key=True,
                               key_url="https://console.anthropic.com/settings/keys",
                               key_re=r"sk-ant-[A-Za-z0-9_\-]{30,}", short="Anthropic"),
}


def provider(cfg):
    return PROVIDERS.get(cfg.d.get("provider"), PROVIDERS["Google Gemini"])


def ai_ready(cfg):
    return bool(cfg.api_key) or not provider(cfg)["key"]


def ai_configured(cfg):
    """True se l'utente ha completato «Aggiungi IA»."""
    return (bool(cfg.d.get("ai_set")) and cfg.d.get("provider") in PROVIDERS and ai_ready(cfg)
            and bool(cfg.d.get("model")))


# ---- elenco dei modelli realmente disponibili (chiede al provider, con la chiave dell'utente) ----
def _models_get(url, name, **kw):
    r = requests.get(url, timeout=20, **kw)
    LOG.info("Elenco modelli %s -> HTTP %s", name, r.status_code)
    if r.status_code != 200:
        LOG.error("Elenco modelli %s HTTP %s: %s", name, r.status_code, r.text[:500])
        if r.status_code in (400, 401, 403):
            raise GitError("Chiave API non valida o senza permessi: controlla di averla copiata intera.")
        raise GitError(f"Il servizio non risponde ({r.status_code}). Riprova tra poco.")
    return r.json()


_EXCLUDE = ("embed", "tts", "image", "audio", "live", "aqa", "whisper", "dall", "moderation", "realtime",
            "transcribe", "search", "instruct", "codex", "davinci", "babbage", "computer-use", "robotics",
            "vision", "deep-research", "diarize", "omni-moderation", "sora", "veo", "imagen")


def _dedupe_dated(ids):
    s = set(ids)
    out = []
    for i in ids:
        base = re.sub(r"-(\d{4}-\d{2}-\d{2}|\d{8}|\d{4})$", "", i)
        if base != i and base in s:
            continue
        out.append(i)
    return out


def list_models(name, key):
    try:
        if name == "Google Gemini":
            try:
                ids, tok = [], ""
                for _ in range(10):
                    params = {"pageSize": 1000}
                    if tok:
                        params["pageToken"] = tok
                    data = _models_get("https://generativelanguage.googleapis.com/v1beta/models", name,
                                       headers={"x-goog-api-key": key}, params=params)
                    ids += [m["name"].removeprefix("models/") for m in data.get("models", [])
                            if "generateContent" in m.get("supportedGenerationMethods", [])]
                    tok = data.get("nextPageToken", "")
                    if not tok:
                        break
            except GitError:
                data = _models_get("https://generativelanguage.googleapis.com/v1beta/openai/models", name,
                                   headers={"Authorization": f"Bearer {key}"})
                ids = [m["id"].removeprefix("models/") for m in data.get("data", [])]
            ids = [i for i in ids if i.startswith("gemini") and not any(x in i for x in _EXCLUDE)]
        elif name == "OpenAI":
            data = _models_get("https://api.openai.com/v1/models", name, headers={"Authorization": f"Bearer {key}"})
            ids = [m["id"] for m in data.get("data", []) if re.match(r"^(gpt-|o\d|chatgpt-)", m["id"])
                   and not any(x in m["id"] for x in _EXCLUDE)]
        elif name == "Anthropic (Claude)":
            data = _models_get("https://api.anthropic.com/v1/models", name, params={"limit": 1000},
                               headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
            ids = [m["id"] for m in data.get("data", [])]
        else:
            raise GitError("Provider IA non supportato.")
    except requests.exceptions.ConnectionError:
        LOG.error("Elenco modelli %s: connessione fallita", name, exc_info=True)
        raise GitError("Nessuna connessione: controlla la rete.")
    except requests.exceptions.Timeout:
        raise GitError("Il servizio non ha risposto in tempo. Riprova.")
    return sorted(set(_dedupe_dated(ids)), key=_ver, reverse=True)


def _ver(i):
    return [int(x) for x in re.findall(r"\d+", i)] or [0]


_UNSTABLE = ("preview", "exp", "beta", "thinking", "tuning")
_LIGHT = ("lite", "nano", "mini", "haiku", "8b", "small", "tiny")


def _words(i):
    return set(re.split(r"[-_.:/]", i.lower()))


def _has(i, words):
    return bool(_words(i) & set(words))


def _stable(ids):
    ok = [i for i in ids if not _has(i, _UNSTABLE) and "-latest" not in i]  # niente anteprime né alias «latest»
    return ok or ids


_TIERS = (("lite", "nano", "8b", "tiny"), ("mini", "small", "haiku"))


def _light_pool(ids):
    """Modelli leggeri stabili, dal più nuovo al più vecchio (prima la fascia più leggera)."""
    pool = _stable(ids)
    for tier in _TIERS:
        g = sorted((i for i in pool if _has(i, tier)), key=_ver, reverse=True)
        if g:
            return g
    return []


def pick_balanced(name, ids):
    """Modello «equilibrato» (non leggero): serve solo se l'IA non ha modelli leggeri."""
    pool = _stable(ids)
    skip = _LIGHT + ("pro", "opus", "chat")
    prefs = {"Google Gemini": ("flash",), "OpenAI": ("gpt",), "Anthropic (Claude)": ("sonnet",)}.get(name, ())
    for p in prefs:
        c = [i for i in pool if p in _words(i) and not _has(i, skip)]
        if c:
            return max(c, key=_ver)
    c = [i for i in pool if not _has(i, _LIGHT)] or pool
    return max(c, key=_ver) if c else ""


def pick_main(name, ids):
    """Consigliato: il più leggero (bastano testi brevi). Tra i leggeri non il più nuovo,
    che di solito è anche il più affollato e quindi il più soggetto a sovraccarico."""
    g = _light_pool(ids)
    if g:
        return g[1] if len(g) >= 2 else g[0]
    return pick_balanced(name, ids)


def pick_reserve(name, ids, main):
    """Riserva automatica: un altro modello leggero (stesso criterio), altrimenti quello equilibrato."""
    others = [i for i in _light_pool(ids) if i != main]
    if others:
        return others[1] if len(others) >= 2 else others[0]
    b = pick_balanced(name, ids)
    return b if b != main else ""


def probe_model(name, key, model):
    """Prova il modello con una richiesta minuscola: 'ok' (risponde), 'busy' (esiste ma è sovraccarico), 'no'."""
    pr = PROVIDERS[name]
    try:
        if pr["kind"] == "anthropic":
            r = requests.post(AI_URL, timeout=20, headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                                             "content-type": "application/json"},
                              json={"model": model, "max_tokens": 8, "messages": [{"role": "user", "content": "ok"}]})
        else:
            r = requests.post(pr["base"].rstrip("/") + "/chat/completions", timeout=20,
                              headers={"Authorization": f"Bearer {key}", "content-type": "application/json"},
                              json={"model": model, "messages": [{"role": "user", "content": "ok"}]})
    except Exception:
        LOG.info("Prova modello %s %s -> nessuna risposta", name, model)
        return "no"
    LOG.info("Prova modello %s %s -> HTTP %s", name, model, r.status_code)
    if r.status_code == 200:
        return "ok"
    return "busy" if r.status_code in TRANSIENT else "no"


def _uniq(seq):
    seen, out = set(), []
    for x in seq:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def choose_main(name, key, ids, tries=5):
    """Il consigliato, ma solo se risponde davvero: altrimenti il prossimo candidato leggero."""
    order = _uniq([pick_main(name, ids)] + _light_pool(ids) + [pick_balanced(name, ids)])
    for m in order[:tries]:
        if probe_model(name, key, m) == "ok":
            return m
    return order[0] if order else ""


def choose_reserve(name, key, ids, main, tries=5):
    """Riserva verificata (diversa dal principale). Stringa vuota se nessuna risponde."""
    order = _uniq([pick_reserve(name, ids, main)] + [i for i in _light_pool(ids)] + [pick_balanced(name, ids)])
    for m in [i for i in order if i != main][:tries]:
        if probe_model(name, key, m) == "ok":
            return m
    return ""


def local_commit_message(root, lang="Italiano", only=None):
    """Titolo del commit senza IA: breve e leggibile."""
    en = lang == "English"
    has_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                              creationflags=NO_WINDOW).returncode == 0
    if not has_head:
        return "Initial commit" if en else "Primo commit"
    names = []
    for l in git(root, "status", "--porcelain", "-uall", *(["--", *only] if only else []), check=False).splitlines():
        if l.strip():  # git toglie lo spazio iniziale della prima riga: tolgo io la sigla di stato
            names.append(re.sub(r"^\s*\S+\s+", "", l).split(" -> ")[-1].strip().strip('"'))
    verb = "Update" if en else "Aggiorna"
    if len(names) == 1:
        return f"{verb} {Path(names[0]).name}"
    if 1 < len(names) <= 3:
        return f"{verb} " + ", ".join(Path(n).name for n in names)
    return f"{verb} {len(names)} " + ("files" if en else "file")


def log_detail(msg):
    LOG.error("%s", str(msg)[:2000])


def ai_error(cfg, r, model=None):
    """Trasforma una risposta di errore del provider IA in una frase semplice."""
    low, code = (r.text or "").lower(), r.status_code
    model = model or cfg.d.get('model', '')
    LOG.error("IA %s modello=%s HTTP %s: %s", cfg.d.get('provider'), model, code, (r.text or '')[:800])
    if "model" in low and any(k in low for k in ("not found", "not supported", "does not exist", "invalid model",
                                                  "unknown model", "model_not_found", "is not available")):
        return f"Modello IA non corretto: «{model}». Inserisci un modello valido in Impostazioni → Modello IA."
    if code in (401, 403) or any(k in low for k in ("api key not valid", "invalid api key", "incorrect api key",
                                                      "api_key_invalid", "permission_denied")):
        return "Chiave API non valida o senza permessi. Controllala in Impostazioni."
    if code == 404:
        return "Indirizzo API o modello non corretti. Controlla Impostazioni."
    if code == 429:
        return "Limite di richieste o quota IA esaurita. Riprova tra poco o controlla il tuo piano."
    if code >= 500:
        return ("Il servizio IA è sovraccarico in questo momento (ho già riprovato). Riprova tra poco, "
                "oppure imposta un «Modello di riserva» in Impostazioni.")
    return f"Richiesta IA rifiutata ({code}). Controlla provider, indirizzo API e modello in Impostazioni."


def simple_error(ex):
    """Messaggio breve e leggibile per qualunque errore (git, GitHub, rete, IA)."""
    t = str(ex).strip()
    low = t.lower()
    LOG.error("Errore mostrato all'utente: %s", t[:1500], exc_info=sys.exc_info() if sys.exc_info()[0] else None)
    if "refusing to allow" in low and "workflow" in low:
        return "Al token manca il permesso «workflow»: crea un nuovo token dal pulsante in Impostazioni."
    if any(k in low for k in ("gh001", "file size limit", "large files detected")):
        return "Un file supera il limite di 100 MB di GitHub: aggiungilo a .gitignore o usa Git LFS."
    if any(k in low for k in ("non-fast-forward", "fetch first", "[rejected]", "updates were rejected")):
        return "GitHub ha rifiutato il push: sul sito ci sono modifiche che qui mancano. Riprova dopo aver scaricato le novità."
    if any(k in low for k in ("authentication failed", "invalid username or password", "could not read username",
                              "bad credentials", "401 client error", "error: 403", "returned error: 403",
                              "denied to")):
        return "GitHub ha rifiutato l'accesso: token scaduto, senza permesso «repo» o senza accesso a questa repository."
    if "repository not found" in low or "404 client error" in low:
        return "Repository non trovata su GitHub: controlla il nome e i permessi del token."
    if any(k in low for k in ("could not resolve host", "unable to access", "failed to connect", "timed out",
                              "network is unreachable", "connection aborted", "max retries exceeded")):
        return "Nessuna connessione a GitHub: controlla la rete."
    first = next((l for l in t.splitlines() if l.strip()), "Errore sconosciuto")
    return first[:220]


class AITransient(GitError):
    """Errore temporaneo del servizio IA (sovraccarico, quota): si può riprovare."""


TRANSIENT = (429, 500, 502, 503, 504)
AI_HOOKS = {"notify": None}


def _post_retry(url, model, tries=3, **kw):
    delays = (0, 3, 8)[:max(1, tries)]
    r = None
    for i, wait in enumerate(delays):
        if wait:
            if AI_HOOKS["notify"]:
                AI_HOOKS["notify"](f"⏳ Servizio IA occupato, riprovo tra {wait} secondi…")
            time.sleep(wait)
        t0 = time.time()
        r = requests.post(url, **kw)
        LOG.info("IA POST %s modello=%s -> HTTP %s (%.1fs) tentativo %d/%d", url.split("/")[2], model,
                 r.status_code, time.time() - t0, i + 1, len(delays))
        if r.status_code not in TRANSIENT:
            break
    return r


def _race(cfg, system, prompt, max_tokens, models, timeout):
    """Manda la stessa richiesta a tutti i modelli INSIEME e prende la prima risposta valida."""
    out_q = queue.Queue()
    t0 = time.time()

    def run(m):
        try:
            out_q.put((m, _ai_call(cfg, system, prompt, max_tokens, m, 1, timeout), None))
        except BaseException as ex:  # noqa: BLE001 - l'errore viene valutato dal chiamante
            out_q.put((m, None, ex))

    for m in models:
        threading.Thread(target=run, args=(m,), daemon=True).start()
    errors = []
    for _ in models:
        m, text, ex = out_q.get()
        if ex is None:
            LOG.info("IA in parallelo: vince %s in %.1fs (gara tra %s)", m, time.time() - t0, ", ".join(models))
            return text
        LOG.warning("IA in parallelo: %s fallito dopo %.1fs: %s", m, time.time() - t0, ex)
        errors.append(ex)
    # tutti falliti: se c'è un errore "vero" (chiave, richiesta) lo mostro, altrimenti l'ultimo
    hard = [e for e in errors if isinstance(e, GitError) and not isinstance(e, AITransient)]
    raise (hard or errors)[-1]


def ai_call(cfg, system, prompt, max_tokens=1500, timeout=40):
    models = [cfg.d.get("model", "")]
    m2 = (cfg.d.get("model2") or "").strip()
    if m2 and m2 != models[0]:
        models.append(m2)
    try:
        if len(models) == 1:
            return _ai_call(cfg, system, prompt, max_tokens, models[0], 3, timeout)
        tmo = timeout if max_tokens > 600 else 20  # testi brevi: niente lunghe attese
        for attempt in (1, 2):
            try:
                return _race(cfg, system, prompt, max_tokens, models, tmo)
            except (AITransient, requests.exceptions.Timeout):
                if attempt == 2:
                    raise
                if AI_HOOKS["notify"]:
                    AI_HOOKS["notify"]("⏳ Servizio IA occupato, riprovo…")
                time.sleep(2)
    except requests.exceptions.Timeout:
        LOG.error("IA timeout", exc_info=True)
        raise GitError("Il servizio IA non ha risposto in tempo. Riprova.")
    except requests.exceptions.ConnectionError as ex:
        LOG.error("IA connessione fallita", exc_info=True)
        raise GitError("Impossibile contattare il servizio IA: controlla la connessione.")
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):
        LOG.error("IA risposta non riconosciuta", exc_info=True)
        raise GitError("Risposta del servizio IA non riconosciuta: controlla indirizzo API e modello.")


def _ai_call(cfg, system, prompt, max_tokens, model, tries=3, timeout=40):
    p, key = provider(cfg), cfg.api_key
    if not ai_ready(cfg):
        raise GitError(f"Chiave API mancante per {cfg.d.get('provider')} (Impostazioni).")
    if p["kind"] == "anthropic":
        r = _post_retry(AI_URL, model, tries, timeout=timeout,
                        headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                 "content-type": "application/json"},
                        json={"model": model, "max_tokens": max_tokens, "system": system,
                              "messages": [{"role": "user", "content": prompt}]})
        if r.status_code != 200:
            raise (AITransient if r.status_code in TRANSIENT else GitError)(ai_error(cfg, r, model))
        return "".join(b.get("text", "") for b in r.json()["content"]).strip()
    base = (cfg.d.get("ai_base") or p["base"]).rstrip("/")
    if not base or not model:
        raise GitError("Indirizzo API o modello mancanti (Impostazioni).")
    h = {"content-type": "application/json"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    r = _post_retry(base + "/chat/completions", model, tries, headers=h, timeout=timeout,
                    json={"model": model,
                          "messages": [{"role": "system", "content": system},
                                       {"role": "user", "content": prompt}]})
    if r.status_code != 200:
        raise (AITransient if r.status_code in TRANSIENT else GitError)(ai_error(cfg, r, model))
    return r.json()["choices"][0]["message"]["content"].strip()


def ai_commit(cfg, root, only=None):
    s = (f"Sei un assistente per Git. Scrivi in {cfg.d['lang']} un messaggio di commit per le modifiche "
         "date: prima riga breve, semplice e facile da ricordare, max 50 caratteri (es. 'feat: aggiunge il login'), "
         "poi riga vuota e al massimo 4 punti elenco se utili. Rispondi SOLO con il messaggio.")
    return ai_call(cfg, s, change_context(root, only), 500).strip("`").strip()


def ai_repo_meta(cfg, root):
    s = ("Dato un progetto, rispondi SOLO con JSON {\"name\":\"...\",\"description\":\"...\"}. "
         "name: nome del repository corto e facile da ricordare, 1-3 parole in kebab-case, massimo 20 caratteri. "
         f"description: una frase semplice di massimo 100 caratteri in {cfg.d['lang']}.")
    t = ai_call(cfg, s, project_context(root), 300)
    m = re.search(r"\{.*\}", t, re.S)
    d = json.loads(m.group(0))
    return slugify(d.get("name", "")), d.get("description", "")[:300]


def ai_readme(cfg, root, name):
    s = (f"Scrivi in {cfg.d['lang']} un README.md professionale in Markdown per il progetto '{name}': "
         "titolo, descrizione breve, funzionalità, installazione, uso. Basati SOLO sul codice fornito, "
         "non inventare funzioni. Rispondi solo col Markdown.")
    t = ai_call(cfg, s, project_context(root), 2500, timeout=90)
    return re.sub(r"^```(?:markdown|md)?\n|\n```$", "", t.strip())


# ───────────────────────────────── interfaccia ─────────────────────────────────
# ─────────────── integrazione Claude Code (hook "Stop") ───────────────
CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"
LOCK_FILE = APP_DIR / "autopush.lock"


def toast(title, msg):
    """Notifica di Windows; scrive anche un log in AppData."""
    try:
        LOG.info("Notifica: %s | %s", title, msg)
        t, m = title.replace("'", "''"), msg.replace("'", "''").replace("\n", " ")[:220]
        app_id = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
              "ContentType = WindowsRuntime] | Out-Null;"
              "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
              "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
              "$n=$x.GetElementsByTagName('text');"
              f"$n.Item(0).AppendChild($x.CreateTextNode('{t}'))|Out-Null;"
              f"$n.Item(1).AppendChild($x.CreateTextNode('{m}'))|Out-Null;"
              f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app_id}')"
              ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=NO_WINDOW)
    except Exception:
        pass


# ───────────────────────── struttura del progetto e installatori ─────────────────────────
CODE_EXT = {".py", ".pyw", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".java", ".kt", ".cs", ".go", ".rs", ".c", ".cpp",
            ".h", ".hpp", ".rb", ".php", ".swift", ".lua", ".gd"}
DOC_EXT = {".pdf", ".doc", ".docx", ".odt", ".pptx", ".rtf"}
DOC_KEEP = {"readme.md", "changelog.md", "license.md", "contributing.md", "code_of_conduct.md", "security.md",
            "claude.md", "agents.md"}
ASSET_EXT = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".bmp", ".webp", ".mp3", ".wav", ".ogg", ".ttf", ".otf"}
INSTALLER_EXT = {".exe", ".msi"}
# progetti che hanno una struttura loro (motori di gioco, npm, maven, .NET...): non sposto il codice
FRAMEWORK_MARKERS = {"project.godot", "package.json", "pom.xml", "build.gradle", "cargo.toml", "go.mod",
                     "composer.json", "gemfile", "pubspec.yaml", "manage.py", "setup.py", "pyproject.toml"}
CODE_STAY = {"setup.py", "conftest.py", "manage.py", "noxfile.py", "fabfile.py"}
STD_DIRS = {"src", "lib", "app", "source", "sources", "pkg", "cmd", "include"}
SCRIPT_EXT = {".bat", ".cmd", ".sh", ".ps1", ".spec", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".md", ".txt", ".json",
              ".html", ".htm"}


def _root_texts(root):
    """Testo dei file in radice che possono citare altri file per nome (build, readme, configurazioni)."""
    out = {}
    for f in Path(root).iterdir():
        if f.is_file() and (f.suffix.lower() in SCRIPT_EXT or f.name.lower() in ("dockerfile", "makefile")):
            try:
                if f.stat().st_size < 1_000_000:
                    out[f.name] = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                pass
    return out


def organize_project(root, log=lambda m: None):
    """Dà al progetto la forma usuale (src/, docs/, tests/, assets/, releases/) spostando SOLO i file sciolti
    in radice, mai sovrascrivendo e mai toccando ciò che altri file citano per nome (build.bat, README...).
    Ritorna la lista degli installatori trovati in releases/."""
    root = Path(root)
    texts = _root_texts(root)
    names = {f.name.lower() for f in root.iterdir()}
    framework = bool(FRAMEWORK_MARKERS & names) or any(n.endswith(".sln") or n.endswith(".csproj") for n in names)
    has_std = any((root / d).is_dir() for d in STD_DIRS)
    moved = []

    def referenced(f):
        return any(f.name in t for n, t in texts.items() if n != f.name)

    def move(f, folder, why):
        dest = root / folder / f.name
        if dest.exists():
            return False
        if referenced(f):
            log(f"ℹ {f.name} resta in radice: è citato in altri file")
            return False
        dest.parent.mkdir(exist_ok=True)
        shutil.move(str(f), str(dest))
        moved.append((f.name, folder))
        return True

    files = [f for f in root.iterdir() if f.is_file() and not f.name.startswith(".")]
    # il codice si sposta in src/ solo TUTTO insieme (altrimenti gli import tra file si rompono)
    code = [f for f in files if f.suffix.lower() in CODE_EXT and not f.name.lower().startswith("test_")
            and not f.name.lower().endswith("_test.py")]
    src_ok = bool(code) and not framework and not has_std

    def blocked(f):
        if f.name.lower() in CODE_STAY or referenced(f):
            return True
        try:
            return "__file__" in f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return True
    if src_ok and any(blocked(f) for f in code):
        src_ok = False
        log("ℹ Il codice resta in radice: alcuni file sono citati da script/build o usano percorsi relativi")
    for f in sorted(files):
        ext, low = f.suffix.lower(), f.name.lower()
        if ext in INSTALLER_EXT:                      # installatori: cartella apposita, mai nella storia di git
            dest = root / "releases" / f.name
            if not dest.exists():
                dest.parent.mkdir(exist_ok=True)
                shutil.move(str(f), str(dest))
                moved.append((f.name, "releases"))
        elif ext == ".md" and low not in DOC_KEEP or ext in DOC_EXT:
            move(f, "docs", "doc")
        elif ext in CODE_EXT and (low.startswith("test_") or low.endswith("_test.py")):
            move(f, "tests", "test")
        elif ext in CODE_EXT and src_ok:
            move(f, "src", "src")
        elif ext in ASSET_EXT and not framework and low not in ("icon.ico", "logo.png"):
            move(f, "assets", "asset")
    if moved:
        log("📁 Struttura sistemata: " + ", ".join(f"{n} → {d}/" for n, d in moved[:8]) +
            (f" … (+{len(moved) - 8})" if len(moved) > 8 else ""))
    rel = root / "releases"
    return [f for f in rel.iterdir() if f.is_file() and f.suffix.lower() in INSTALLER_EXT] if rel.is_dir() else []


def release_tag(root, installer):
    m = re.search(r"v(\d+)[._](\d+)[._](\d+)", installer.name, re.I)
    if m:
        return "v" + ".".join(m.groups())
    for f in Path(root).rglob("version*.txt"):
        m = re.search(r"FileVersion['\", ]+(\d+)\.(\d+)\.(\d+)", f.read_text(encoding="utf-8", errors="ignore"))
        if m:
            return "v" + ".".join(m.groups())
    return datetime.date.today().strftime("v%Y.%m.%d")


def publish_installers(token, remote, root, files, log):
    """Pubblica gli installatori come GitHub Release (il modo professionale: i binari restano fuori dalla storia git)."""
    m = re.search(r"github\.com[:/](.+?)/(.+?)(?:\.git)?$", remote or "")
    if not m or not files:
        return
    owner, repo = m.groups()
    for f in files:
        tag = release_tag(root, f)
        r = gh("GET", f"/repos/{owner}/{repo}/releases/tags/{tag}", token)
        if r.status_code == 404:
            r = gh("POST", f"/repos/{owner}/{repo}/releases", token,
                   json={"tag_name": tag, "name": f"{repo} {tag}", "generate_release_notes": True})
        if r.status_code not in (200, 201):
            raise GitError(f"Release {tag}: GitHub {r.status_code} (il token ha il permesso 'repo'?)")
        rel = r.json()
        if any(a["name"] == f.name and a["size"] == f.stat().st_size for a in rel.get("assets", [])):
            log(f"→ {f.name} è già nella release {tag}")
            continue
        for a in rel.get("assets", []):
            if a["name"] == f.name:
                gh("DELETE", f"/repos/{owner}/{repo}/releases/assets/{a['id']}", token)
        log(f"→ carico {f.name} ({f.stat().st_size / 1048576:.0f} MB) nella release {tag}…")
        with open(f, "rb") as fh:
            up = requests.post(rel["upload_url"].split("{")[0], params={"name": f.name}, data=fh, timeout=1800,
                               headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"})
        if up.status_code not in (200, 201):
            raise GitError(f"Upload {f.name}: GitHub {up.status_code} {up.text[:150]}")
        log(f"→ installatore pubblicato: {rel['html_url']}")


def headless_push(cfg, root, organize=False, force_ai=False, log=lambda m: None, publish=True, only=None):
    """Commit + pull --rebase + push senza interfaccia. Non crea mai repository."""
    tok = cfg.token
    if not tok:
        raise GitError("Token GitHub mancante: aprilo in GitQuick.")
    if not git(root, "remote", "get-url", "origin", check=False):
        raise GitError("Nessun remote: fai prima il primo push dall'app GitQuick.")
    if not git(root, "config", "user.name", check=False) or not git(root, "config", "user.email", check=False):
        r = gh("GET", "/user", tok)
        if r.status_code != 200:
            raise GitError("Token GitHub non valido o scaduto.")
        u = r.json()
        git(root, "config", "user.name", u.get("name") or u["login"])
        git(root, "config", "user.email", u.get("email") or f"{u['id']}+{u['login']}@users.noreply.github.com")
    gi = Path(root) / ".gitignore"
    if (Path(root) / ".env").exists() and git(root, "check-ignore", ".env", check=False) == "":
        with open(gi, "a", encoding="utf-8") as f:
            f.write("\n.env\n")
    installers = []
    if organize and not only:
        installers = organize_project(root, log)
        if installers and (not gi.exists() or "releases/" not in gi.read_text(encoding="utf-8", errors="ignore")):
            with open(gi, "a", encoding="utf-8") as f:
                f.write("\n# Installatori: vanno nelle Release di GitHub, non nella storia di git\nreleases/\n")
    if only:                                   # commit solo dei file scelti nella finestra delle modifiche
        git(root, "reset", "-q", check=False)
        git(root, "add", "-A", "--", *only)
    else:
        git(root, "add", "-A")
    staged = git(root, "diff", "--cached", "--name-only").splitlines()
    big = [f for f in staged if os.path.exists(os.path.join(root, f))
           and os.path.getsize(os.path.join(root, f)) > 95 * 1024 * 1024]
    if big:
        git(root, "reset", check=False)
        raise GitError("File oltre 95 MB: apri GitQuick per gestirli (" + ", ".join(big[:3]) + ").")
    summary = ""
    if staged:
        body = ""
        if (force_ai or cfg.d.get("ai")) and ai_configured(cfg):
            try:
                summary, _, body = ai_commit(cfg, root, only).partition("\n")
            except Exception:
                summary = ""
        summary = summary.strip()[:72] or (local_commit_message(root, cfg.d.get("lang"), only) if force_ai
                                            else f"Claude Code: aggiorna {len(staged)} file")
        git(root, "commit", "-m", summary, *(["-m", body.strip()] if body.strip() else []))
    else:
        ahead = git(root, "rev-list", "--count", "@{u}..HEAD", check=False)
        if ahead in ("0", ""):
            return None
        summary = f"{ahead} commit locali"
    branch = git(root, "branch", "--show-current") or "main"
    if git(root, "ls-remote", "--heads", "origin", branch, token=tok, check=False):
        try:
            git(root, "pull", "--rebase", "--autostash", "origin", branch, token=tok)
        except GitError as ex:
            git(root, "rebase", "--abort", check=False)
            raise GitError("Conflitto con il remoto: commit salvato in locale, push non fatto. " + str(ex)[:120])
    git(root, "push", "-u", "origin", "HEAD", token=tok)
    if installers and publish:
        try:
            publish_installers(tok, git(root, "remote", "get-url", "origin"), root, installers, log)
        except Exception as ex:
            log(f"⚠ Installatore non pubblicato: {simple_error(ex)}")
    return f"{Path(root).name}: {summary}"


def run_hook():
    """Fine lavoro di un'IA (Claude Code: hook Stop; Codex: notify): commit + push dei progetti con auto-commit attivo.
    La sessione puo' partire anche da una cartella che non e' un repository (es. GESTIONALE): si considerano tutti i
    progetti attivi dentro (o sopra) la cartella di lavoro. L'elenco e' riletto a ogni esecuzione, quindi
    attivare/disattivare l'opzione vale subito, anche mentre l'IA sta ancora lavorando."""
    cfg = Config()
    ai = cfg.d.get("ai_auto") or {}
    args = [a for a in sys.argv[sys.argv.index("--hook") + 1:] if not a.startswith("{")] if "--hook" in sys.argv else []
    tool = args[0] if args else "claude"                    # senza id (vecchio hook) = Claude
    if not ai.get("active") or tool not in ai.get("selected", []):
        LOG.debug("Hook: AI-Auto commit non attivo per %s, esco", tool)
        return
    cwd = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    if len(sys.argv) > 2 and sys.argv[-1].startswith("{"):     # Codex passa un JSON come ultimo argomento
        try:
            cwd = json.loads(sys.argv[-1]).get("cwd") or cwd
        except Exception:
            pass
    norm = lambda x: os.path.normcase(os.path.normpath(x))
    enabled = {norm(x): os.path.normpath(x) for x in cfg.d.get("autopush", [])}
    c = norm(cwd)
    targets = {}
    try:
        top = os.path.normpath(git(cwd, "rev-parse", "--show-toplevel"))
        if norm(top) in enabled:
            targets[norm(top)] = enabled[norm(top)]
    except Exception:
        pass
    for k, v in enabled.items():
        if k == c or k.startswith(c + os.sep) or c.startswith(k + os.sep):
            targets[k] = v
    if not targets:
        LOG.debug("Hook: nessun progetto con auto-commit attivo in %s, esco", cwd)
        return
    APP_DIR.mkdir(parents=True, exist_ok=True)
    try:  # evita esecuzioni parallele (lock vecchio di 5 minuti = ignorato)
        if LOCK_FILE.exists() and time.time() - LOCK_FILE.stat().st_mtime < 300:
            return
        LOCK_FILE.write_text(str(os.getpid()))
    except OSError:
        return
    try:
        for root in targets.values():
            if not can_commit(project_snapshot(root)):
                continue
            LOG.info("Hook: auto-commit per %s", root)
            try:
                msg = headless_push(cfg, root, organize=cfg.d.get("organize", True), force_ai=True,
                                    log=lambda m: LOG.info("Hook> %s", m), publish=False)
                LOG.info("Hook: esito = %s", msg)
                if msg:
                    toast("GitQuick · commit eseguito", msg)
            except Exception as ex:
                toast("GitQuick · commit NON riuscito", f"{Path(root).name}: {simple_error(ex)}")
    finally:
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass


def hook_command(tool="claude"):
    """Comando che lo strumento `tool` lancia a fine lavoro: l'id dice a GitQuick chi lo ha chiamato."""
    if getattr(sys, "frozen", False):
        cmd = f'"{sys.executable}" --hook {tool}'
    else:
        pyw = sys.executable.replace("python.exe", "pythonw.exe")
        cmd = f'"{pyw}" "{Path(__file__).resolve()}" --hook {tool}'
    return cmd.replace("\\", "/")


def _load_claude_settings():
    try:
        return json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _is_ours(h):
    c = h.get("command", "").lower()
    return "gitquick" in c and " --hook" in c


def hook_installed():
    try:
        return any(_is_ours(h) for g in _load_claude_settings().get("hooks", {}).get("Stop", [])
                   for h in g.get("hooks", []))
    except Exception:
        return False


def set_hook(enable):
    data = _load_claude_settings()
    CLAUDE_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    if CLAUDE_SETTINGS.exists():
        shutil.copy2(CLAUDE_SETTINGS, CLAUDE_SETTINGS.with_suffix(".json.bak-gitquick"))
    stop = data.setdefault("hooks", {}).setdefault("Stop", [])
    for g in stop:
        g["hooks"] = [h for h in g.get("hooks", []) if not _is_ours(h)]
    stop[:] = [g for g in stop if g.get("hooks")]
    if enable:
        stop.append({"hooks": [{"type": "command", "command": hook_command(), "timeout": 120}]})
    if not stop:
        data["hooks"].pop("Stop")
    if not data["hooks"]:
        data.pop("hooks")
    CLAUDE_SETTINGS.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# ───────────────────────── stato dei progetti (Home) ─────────────────────────
TILE_COLORS = ["#6c5ce7", "#e8505b", "#d98a0b", "#14a37f", "#2f8fe0", "#d1479a", "#5a6785", "#6fa82a"]


def fmt_date(iso):
    try:
        return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%d/%m/%Y %H:%M")
    except Exception:
        return "—"


def project_snapshot(p, fetch_token=None):
    """Stato locale di una cartella-progetto (solo comandi git, nessuna rete)."""
    d = {"repo": False, "changes": 0, "ahead": 0, "behind": 0, "last": "", "created": "", "remote": "", "full": "",
         "branch": ""}
    try:
        if not os.path.isdir(p) or not is_repo(p):
            return d
        d["repo"] = True
        d["remote"] = git(p, "remote", "get-url", "origin", check=False)
        m = re.search(r"github\.com[:/](.+?)/(.+?)(?:\.git)?$", d["remote"])
        if m:
            d["full"] = f"{m.group(1)}/{m.group(2)}"
        d["branch"] = git(p, "branch", "--show-current", check=False)
        br = d["branch"] or "main"
        if fetch_token and d["remote"]:                    # fetch: scarica lo stato del remoto (nessuna modifica locale)
            try:
                git(p, "fetch", "origin", br, token=fetch_token, check=False, timeout=30)
            except Exception:
                LOG.info("fetch fallito per %s", p)
        if git(p, "rev-parse", "--verify", "-q", f"origin/{br}", check=False):
            b = git(p, "rev-list", "--count", f"HEAD..origin/{br}", check=False)
            d["behind"] = int(b) if b.isdigit() else 0
        lines = [l for l in git(p, "status", "--porcelain", "-uall", check=False).splitlines() if l.strip()]
        d["changes"] = len(lines)
        a = git(p, "rev-list", "--count", "@{u}..HEAD", check=False)
        d["ahead"] = int(a) if a.isdigit() else 0
        d["last"] = git(p, "log", "-1", "--format=%cI", check=False)
        first = git(p, "log", "--max-parents=0", "--format=%cI", check=False).splitlines()
        d["created"] = first[-1] if first else ""
    except Exception:
        LOG.warning("snapshot fallito per %s", p, exc_info=True)
    return d


def can_commit(st):
    return bool(st.get("repo") and st.get("remote") and (st.get("changes") or st.get("ahead")))


def differs(st):
    """Locale e GitHub sono diversi (modifiche, commit da inviare o novita' su GitHub): il pulsante compare."""
    return bool(st.get("repo") and st.get("remote") and (st.get("changes") or st.get("ahead") or st.get("behind")))


# ───────────────────────── AI-Auto commit: IA disponibili e pannello ─────────────────────────
# Si aggiungono solo le IA che hanno un modo affidabile di avvisare a fine lavoro (hook ufficiale).
def _claude_stop_hook():
    set_hook(True)                       # riscrive sempre il comando: aggiorna anche un percorso vecchio
    return "hook Stop in ~/.claude/settings.json"


# Per ogni IA: nome, colore e "install" = TUTTI i metodi con cui avvisa a fine lavoro (si installano insieme).
# Per aggiungere un'IA: una voce qui + le sue funzioni install (ognuna fa lanciare `GitQuick --hook <id>`).
AI_TOOLS = {
    "claude": {"name": "Claude Code", "color": "#d97757", "install": [_claude_stop_hook]},
}


def install_tool_hooks(tools, log=lambda m: None):
    """Installa tutti i metodi di avviso di fine lavoro per le IA scelte. Un errore non blocca gli altri."""
    for t in tools:
        for fn in AI_TOOLS.get(t, {}).get("install", []):
            try:
                log(f"🔗 {AI_TOOLS[t]['name']}: {fn()}")
            except Exception as ex:
                LOG.warning("install hook %s fallito", t, exc_info=True)
                log(f"⚠ {AI_TOOLS[t]['name']}: hook non installato ({simple_error(ex)})")


def ai_logo(tool, size):
    """Logo stilizzato disegnato con Pillow (nessun file esterno)."""
    import math
    from PIL import Image, ImageDraw
    S = 512
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    col = AI_TOOLS[tool]["color"]
    d.rounded_rectangle((0, 0, S - 1, S - 1), radius=120, fill="#26201c")
    cx = cy = S / 2
    for i in range(12):
        ang = math.radians(i * 30 + 8)
        r = 190 if i % 2 == 0 else 145
        x1, y1 = cx + math.cos(ang) * 30, cy + math.sin(ang) * 30
        x2, y2 = cx + math.cos(ang) * r, cy + math.sin(ang) * r
        d.line((x1, y1, x2, y2), fill=col, width=36)
        d.ellipse((x2 - 18, y2 - 18, x2 + 18, y2 + 18), fill=col)
    d.ellipse((cx - 48, cy - 48, cx + 48, cy + 48), fill=col)
    im = im.resize((256, 256), Image.LANCZOS)
    return ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))


class AIAutoPanel(ctk.CTkFrame):
    """4 caselle: '+' per aggiungere un'IA, clic per selezionarla. Salva / Salva e attiva."""

    def __init__(self, parent, app, project=None, on_done=None, full=False, size=140):
        super().__init__(parent, fg_color="transparent")
        self.app, self.project, self.on_done, self.full, self.size = app, project, on_done, full, size
        cfg = app.ai_cfg()
        self.slots = (list(cfg.get("slots", [])) + [None] * 4)[:4]
        self.selected = {t for t in cfg.get("selected", []) if t in self.slots}
        self.imgs = []
        self.grid_f = ctk.CTkFrame(self, fg_color="transparent")
        self.grid_f.pack()
        self.hint = ctk.CTkLabel(self, text="", anchor="w", font=("Segoe UI", 12))
        self.hint.pack(fill="x", pady=(10, 6))
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x")
        self.b_save = app.btn(bar, "Salva", lambda: self.save(False), height=30, width=96)
        self.b_save.pack(side="left")
        self.b_act = app.btn(bar, "Salva e attiva", lambda: self.save(True), "green", height=30, width=130)
        self.b_act.pack(side="left", padx=8)
        if project and app.is_auto(project):
            app.btn(bar, "Disattiva per questo progetto", self.disable, height=30, width=190).pack(side="left")
        if full:
            app.btn(bar, "📋  Progetti con AI-Auto commit", app.show_auto_projects, height=30, width=220).pack(side="right")
        self.draw()

    def draw(self):
        for w in self.grid_f.winfo_children():
            w.destroy()
        self.imgs.clear()
        sz = self.size
        for i, tool in enumerate(self.slots):
            sel = tool in self.selected
            slot = ctk.CTkFrame(self.grid_f, width=sz, height=sz + 34, corner_radius=18,
                                fg_color=C["panel"], border_width=3 if sel else 1,
                                border_color=C["blue"] if sel else C["border"])
            slot.grid(row=0, column=i, padx=7, pady=6)
            slot.pack_propagate(False)
            if tool is None:
                plus = ctk.CTkLabel(slot, text="+", font=("Segoe UI", int(sz * 0.5), "bold"), text_color=C["muted"])
                plus.pack(expand=True)
                for w in (slot, plus):
                    w.bind("<Button-1>", lambda e: self.choose())
                    w.bind("<Enter>", lambda e, s=slot: s.configure(border_color=C["blue"]))
                    w.bind("<Leave>", lambda e, s=slot: s.configure(border_color=C["border"]))
                    w.configure(cursor="hand2")
                continue
            img = ai_logo(tool, int(sz * 0.62))
            self.imgs.append(img)
            lg = ctk.CTkLabel(slot, text="", image=img)
            lg.pack(pady=(int(sz * 0.12), 4))
            nm = ctk.CTkLabel(slot, text=AI_TOOLS[tool]["name"], font=("Segoe UI", 13, "bold"))
            nm.pack()
            for w in (slot, lg, nm):
                w.bind("<Button-1>", lambda e, t=tool: self.toggle(t))
                w.configure(cursor="hand2")
            if sel:
                badge = ctk.CTkFrame(slot, width=24, height=24, corner_radius=12, fg_color=C["blue"])
                badge.pack_propagate(False)
                ctk.CTkLabel(badge, text="✓", text_color="#fff", font=("Segoe UI", 13, "bold"), width=1).pack(expand=True)
                badge.place(x=8, y=8)
            ctk.CTkButton(slot, text="🗑", width=28, height=28, fg_color="transparent", hover_color="#3d1f24",
                          text_color=C["red"], font=("Segoe UI Emoji", 14),
                          command=lambda t=tool: self.remove(t)).place(relx=1, x=-6, y=6, anchor="ne")
        self.refresh_state()

    def refresh_state(self):
        ok = bool(self.selected)
        st = "normal" if ok else "disabled"
        self.b_save.configure(state=st)
        self.b_act.configure(state=st)
        if ok:
            names = ", ".join(AI_TOOLS[t]["name"] for t in self.slots if t in self.selected)
            self.hint.configure(text=f"Commit automatico quando finisce di lavorare: {names}", text_color=C["muted"])
        elif any(self.slots):
            self.hint.configure(text="Tocca una box per selezionare l'IA: serve almeno una scelta.", text_color=C["red"])
        else:
            self.hint.configure(text="Premi + per aggiungere un'IA, poi selezionala.", text_color=C["red"])

    def toggle(self, tool):
        self.selected.symmetric_difference_update({tool})
        self.draw()

    def remove(self, tool):
        self.slots[self.slots.index(tool)] = None
        self.selected.discard(tool)
        self.draw()

    def choose(self):
        free = [t for t in AI_TOOLS if t not in self.slots]
        d = ctk.CTkToplevel(self)
        d.title("Aggiungi un'IA")
        d.configure(fg_color=C["bg"])
        d.transient(self.winfo_toplevel())
        d.resizable(False, False)
        d.after(200, d.focus)
        ctk.CTkLabel(d, text="Scegli l'IA da aggiungere", font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=20, pady=(16, 8))
        row = ctk.CTkFrame(d, fg_color="transparent")
        row.pack(padx=14, pady=(0, 6))
        keep = []
        if not free:
            ctk.CTkLabel(row, text="Hai già aggiunto tutte le IA disponibili.", text_color=C["muted"]).pack(padx=20, pady=20)
        for tool in free:
            card = ctk.CTkFrame(row, width=130, height=160, corner_radius=16, fg_color=C["panel"],
                                border_color=C["border"], border_width=1)
            card.pack(side="left", padx=6, pady=6)
            card.pack_propagate(False)
            img = ai_logo(tool, 84)
            keep.append(img)
            lg = ctk.CTkLabel(card, text="", image=img)
            lg.pack(pady=(14, 6))
            nm = ctk.CTkLabel(card, text=AI_TOOLS[tool]["name"], font=("Segoe UI", 13, "bold"))
            nm.pack()
            for w in (card, lg, nm):
                w.bind("<Button-1>", lambda e, t=tool, dd=d: self.add(t, dd))
                w.bind("<Enter>", lambda e, c=card: c.configure(border_color=C["blue"]))
                w.bind("<Leave>", lambda e, c=card: c.configure(border_color=C["border"]))
                w.configure(cursor="hand2")
        ctk.CTkLabel(d, text="Altre IA arriveranno quando avranno un modo affidabile di avvisare a fine lavoro.",
                     text_color=C["muted"], font=("Segoe UI", 11)).pack(padx=20, pady=(0, 14))
        d._keep = keep

    def add(self, tool, dialog):
        if None in self.slots:
            self.slots[self.slots.index(None)] = tool
        dialog.destroy()
        self.draw()

    def save(self, activate):
        app = self.app
        d = app.ai_cfg()
        d["slots"] = self.slots
        d["selected"] = [t for t in self.slots if t in self.selected]
        if activate:
            d["active"] = True
            install_tool_hooks(d["selected"], app.log)
            if self.project:
                lst = [x for x in app.cfg.d.setdefault("autopush", []) if app.pkey(x) != app.pkey(self.project)]
                lst.append(os.path.normpath(self.project))
                app.cfg.d["autopush"] = lst
        app.cfg.save()
        if getattr(app, "path", None) and self.project and app.pkey(app.path) == app.pkey(self.project):
            app.v_auto.set(app.is_auto(self.project))
        app.refresh_recent()
        app.update_auto_status()
        names = ", ".join(AI_TOOLS[t]["name"] for t in d["selected"])
        if activate:
            n = len(app.cfg.d.get("autopush", []))
            app.log(f"🤖 AI-Auto commit ATTIVO ({names}) su {n} progett{'o' if n == 1 else 'i'}.")
            if not n:
                self.hint.configure(text="Attivo, ma nessun progetto nell'elenco: aggiungili dal menu ⋯ o da "
                                         "«Progetti con AI-Auto commit».", text_color=C["muted"])
        else:
            app.log(f"💾 Preferenze AI-Auto commit salvate ({names}).")
        if self.on_done:
            self.on_done()

    def disable(self):
        self.app.set_listed(self.project, False)
        self.app.log(f"⏸ AI-Auto commit disattivato per «{self.app.pname(self.project)}».")
        if self.on_done:
            self.on_done()


# ───────────────────────── finestra delle modifiche (stile GitHub Desktop) ─────────────────────────
def git_raw(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=NO_WINDOW)
    return r.stdout


def status_entries(p):
    """File modificati: [{xy, path, old, kind}] (kind: mod / new / del / ren)."""
    parts = git_raw(p, "status", "--porcelain", "-z", "-uall").split("\0")
    out, i = [], 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 4:
            continue
        xy, path, old = e[:2], e[3:], None
        if "R" in xy or "C" in xy:
            old = parts[i] if i < len(parts) else None
            i += 1
        kind = "new" if "?" in xy or "A" in xy else "del" if "D" in xy else "ren" if "R" in xy else "mod"
        out.append({"xy": xy, "path": path, "old": old, "kind": kind})
    return out


def parse_diff(text):
    """Diff unificato -> righe (tipo, n_vecchio, n_nuovo, testo)."""
    rows, o, n, inh = [], 0, 0, False
    for line in text.splitlines():
        if line.startswith("diff --git"):
            inh = False
        elif line.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line)
            o, n = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
            inh = True
            rows.append(("hunk", None, None, line))
        elif inh and line.startswith("+"):
            rows.append(("add", None, n, line[1:]))
            n += 1
        elif inh and line.startswith("-"):
            rows.append(("del", o, None, line[1:]))
            o += 1
        elif inh and line.startswith("\\"):
            rows.append(("ctx", None, None, line))
        elif inh:
            rows.append(("ctx", o, n, line[1:] if line.startswith(" ") else line))
            o += 1
            n += 1
    return rows


def file_rows(p, ent):
    """Righe di diff per un file (anche nuovo/binario)."""
    full = os.path.join(p, ent["path"])
    if ent["kind"] != "new":
        text = git_raw(p, "diff", "HEAD", "-M", "--unified=3", "--", *([ent["old"]] if ent.get("old") else []), ent["path"])
        if "Binary files" in text:
            return [("hunk", None, None, "File binario")]
        rows = parse_diff(text)
        if rows or ent["kind"] == "del":
            return rows
    try:
        with open(full, "rb") as f:
            raw = f.read(400_000)
        if b"\0" in raw[:8000]:
            return [("hunk", None, None, f"File binario ({os.path.getsize(full) // 1024} KB)")]
        lines = raw.decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [("hunk", None, None, f"@@ file nuovo, {len(lines)} righe @@")] + [("add", None, i + 1, l) for i, l in enumerate(lines)]


class DiffWindow(ctk.CTkToplevel):
    """File modificati a sinistra (riquadri selezionabili), diff a destra. 'Salva' = commit dei soli file scelti."""
    GLYPH = {"mod": ("●", "#d29922"), "new": ("+", "#3fb950"), "del": ("−", "#f85149"), "ren": ("➜", "#58a6ff")}

    def __init__(self, app, p):
        super().__init__(app)
        self.app, self.p = app, p
        self.title(f"Modifiche · {app.pname(p)}")
        self.geometry("1080x700")
        self.minsize(820, 480)
        self.configure(fg_color=C["bg"])
        self.transient(app)
        self.entries, self.vars, self.rowf, self.current = [], {}, {}, None
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(self, fg_color=C["panel"], corner_radius=0, width=330, border_color=C["border"], border_width=1)
        left.grid(row=0, column=0, sticky="nsew")
        left.grid_propagate(False)
        left.grid_rowconfigure(1, weight=1)
        head = ctk.CTkFrame(left, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        self.v_all = ctk.BooleanVar(value=True)
        self.all_cb = self.square(head, "", self.v_all, self.toggle_all)
        self.all_cb.pack(side="left")
        self.count = ctk.CTkLabel(head, text="", font=("Segoe UI", 13, "bold"), anchor="w")
        self.count.pack(side="left", padx=(8, 0))
        self.lst = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.lst.grid(row=1, column=0, sticky="nsew", padx=4)

        right = ctk.CTkFrame(self, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)
        self.fhead = ctk.CTkLabel(right, text="", anchor="w", font=("Segoe UI", 13, "bold"))
        self.fhead.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        self.tb = ctk.CTkTextbox(right, fg_color="#0d1117", border_color=C["border"], border_width=1,
                                 font=("Consolas", 12), wrap="none", text_color=C["text"])
        self.tb.grid(row=1, column=0, sticky="nsew", padx=(0, 12), pady=(0, 8))
        for tag, kw in (("add", dict(background="#12261e", foreground="#aff5b4")),
                        ("del", dict(background="#301a1f", foreground="#ffdcd7")),
                        ("gadd", dict(background="#1b4332", foreground="#7ee2a8")),
                        ("gdel", dict(background="#4a2229", foreground="#ff9aa2")),
                        ("hunk", dict(background="#161b22", foreground="#79c0ff")),
                        ("gut", dict(foreground="#6e7681"))):
            self.tb.tag_config(tag, **kw)

        bar = ctk.CTkFrame(self, fg_color=C["panel"], corner_radius=0, border_color=C["border"], border_width=1)
        bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.info = ctk.CTkLabel(bar, text="Il commit è scritto dall'IA e inviato a GitHub. Deseleziona i file da lasciare fuori.",
                                 text_color=C["muted"], anchor="w")
        self.info.pack(side="left", padx=14, pady=8)
        self.b_save = app.btn(bar, "Salva", self.save, "green", height=30, width=110)
        self.b_save.pack(side="right", padx=(6, 12), pady=8)
        app.btn(bar, "Chiudi", self.destroy, height=30, width=80).pack(side="right", pady=8)
        self.after(150, self.reload)

    @staticmethod
    def square(parent, text, var, cmd):
        return ctk.CTkCheckBox(parent, text=text, variable=var, command=cmd, width=22, checkbox_width=18,
                               checkbox_height=18, corner_radius=3, border_width=2, fg_color=C["blue"],
                               hover_color="#388bfd", border_color="#6e7681")

    def reload(self):
        self.entries = status_entries(self.p)
        keep = {e["path"]: self.vars[e["path"]].get() for e in self.entries if e["path"] in self.vars}
        for w in self.lst.winfo_children():
            w.destroy()
        self.vars, self.rowf = {}, {}
        for e in self.entries:
            v = ctk.BooleanVar(value=keep.get(e["path"], True))
            self.vars[e["path"]] = v
            row = ctk.CTkFrame(self.lst, fg_color="transparent", corner_radius=6, height=30)
            row.pack(fill="x", pady=1)
            self.square(row, "", v, self.update_state).pack(side="left", padx=(6, 0))
            g, col = self.GLYPH[e["kind"]]
            gl = ctk.CTkLabel(row, text=g, width=18, text_color=col, font=("Segoe UI", 13, "bold"))
            gl.pack(side="left")
            name = os.path.basename(e["path"])
            folder = os.path.dirname(e["path"])
            nl = ctk.CTkLabel(row, text=name + (f"   {folder}" if folder else ""), anchor="w", font=("Segoe UI", 12))
            nl.pack(side="left", fill="x", expand=True, padx=(2, 4))
            for w in (row, gl, nl):
                w.bind("<Button-1>", lambda ev, e=e: self.show(e))
            self.rowf[e["path"]] = row
        self.update_state()
        if self.entries:
            self.show(next((e for e in self.entries if e["path"] == self.current), self.entries[0]))
        else:
            self.current = None
            self.show_commits()

    def update_state(self):
        n = sum(v.get() for v in self.vars.values())
        tot = len(self.entries)
        self.count.configure(text=f"{tot} file modificat{'o' if tot == 1 else 'i'}" if tot else "Nessuna modifica locale")
        self.v_all.set(bool(tot) and n == tot)
        self.b_save.configure(text=f"Salva ({n})" if n else "Salva", state="normal" if n else "disabled")

    def toggle_all(self):
        for v in self.vars.values():
            v.set(self.v_all.get())
        self.update_state()

    def show(self, ent):
        self.current = ent["path"]
        for k, r in self.rowf.items():
            r.configure(fg_color="#21262d" if k == ent["path"] else "transparent")
        rows = file_rows(self.p, ent)
        adds, dels = sum(r[0] == "add" for r in rows), sum(r[0] == "del" for r in rows)
        self.fhead.configure(text=f"{ent['path']}     +{adds}  −{dels}")
        tb = self.tb
        tb.configure(state="normal")
        tb.delete("1.0", "end")
        if not rows:
            tb.insert("end", "Nessuna differenza da mostrare.")
        for kind, o, n, text in rows[:4000]:
            if kind == "hunk":
                tb.insert("end", f"{text}\n", "hunk")
                continue
            gut = f"{'' if o is None else o:>5} {'' if n is None else n:>5}  "
            sign = {"add": "+", "del": "−", "ctx": " "}[kind]
            tb.insert("end", gut, {"add": "gadd", "del": "gdel"}.get(kind, "gut"))
            tb.insert("end", f" {sign} {text}\n", kind if kind != "ctx" else "")
        if len(rows) > 4000:
            tb.insert("end", f"\n… altre {len(rows) - 4000} righe non mostrate")
        tb.configure(state="disabled")

    def show_commits(self):
        """Nessuna modifica locale: mostra i commit da inviare / nuovi su GitHub."""
        st = self.app.st(self.p)
        br = st.get("branch") or "main"
        up = git_raw(self.p, "log", "--format=%h  %s", f"origin/{br}..HEAD").strip()
        down = git_raw(self.p, "log", "--format=%h  %s", f"HEAD..origin/{br}").strip()
        self.fhead.configure(text="Differenze con GitHub")
        self.tb.configure(state="normal")
        self.tb.delete("1.0", "end")
        self.tb.insert("end", "Commit da inviare a GitHub:\n" + (up or "  nessuno") + "\n\n", "hunk")
        self.tb.insert("end", "Commit nuovi su GitHub (usa «Aggiorna»):\n" + (down or "  nessuno") + "\n", "hunk")
        self.tb.configure(state="disabled")

    def save(self):
        files = []
        for e in self.entries:
            if self.vars[e["path"]].get():
                files += [e["path"]] + ([e["old"]] if e.get("old") else [])
        if not files:
            return
        self.b_save.configure(state="disabled", text="Salvo…")
        self.app.commit_selected(self.p, files, cb=lambda: self.winfo_exists() and self.reload())


class App(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self):
        super().__init__()
        self.TkdndVersion = TkinterDnD._require(self)
        ctk.set_appearance_mode("dark")
        self.cfg = Config()
        self.report_callback_exception = lambda t, v, tb: LOG.error("Eccezione nell'interfaccia", exc_info=(t, v, tb))
        AI_HOOKS["notify"] = lambda m: self.log(m)
        self.path = None
        self.user = None
        self.states = {}
        self._refreshing = False
        self.committing = set()
        self.page = 'home'
        self.repos = []
        self.remote = ""
        self._warned = False
        self.busy = False
        self.title("GitQuick")
        self.geometry("1080x780")
        self.minsize(1080, 520)
        self.configure(fg_color=C["bg"])
        ico = Path(getattr(__import__("sys"), "_MEIPASS", Path(__file__).parent)) / "assets" / "icon.ico"
        try:
            self.iconbitmap(str(ico))
        except Exception:
            pass
        self.drop_target_register(DND_FILES)
        self.dnd_bind("<<Drop>>", self.on_drop)
        self.build()
        try:
            sc = self._get_window_scaling()
        except Exception:
            sc = 1.0
        h = max(520, min(780, int(self.winfo_screenheight() / sc) - 110))
        self.geometry(f"1160x{h}+40+10")
        self.refresh_recent()
        self.tick()
        self.after(45000, self.light)
        ai = self.cfg.d.get("ai_auto")
        if ai:                                           # ad ogni sessione l'attivazione va confermata
            ai["active"] = False
            self.cfg.save()
            self.update_auto_status()
            if ai.get("selected"):
                self.after(1300, lambda: self.open_ai_auto(startup=True))
        if not self.cfg.token:
            self.after(900, self.token_dialog)

    def tick(self):  # controlla account, scadenza e notifiche ogni 5 minuti
        threading.Thread(target=self.load_user, daemon=True).start()
        self.refresh_states(api=True)
        self.after(300000, self.tick)

    # ---------- helpers ----------
    def ui(self, fn, *a, **k):
        self.after(0, lambda: fn(*a, **k))

    def log(self, msg):
        LOG.info("UI> %s", msg)
        def w():
            self.logbox.configure(state="normal")
            self.logbox.insert("end", msg + "\n")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        self.ui(w)

    def card(self, parent, **kw):
        return ctk.CTkFrame(parent, fg_color=C["panel"], border_color=C["border"], border_width=1,
                            corner_radius=8, **kw)

    def entry(self, parent, **kw):
        return ctk.CTkEntry(parent, fg_color=C["input"], border_color=C["border"], text_color=C["text"], **kw)

    def btn(self, parent, text, cmd, kind="gray", **kw):
        col = {"gray": ("#21262d", "#30363d"), "green": (C["green"], C["green_h"]),
               "blue": (C["blue"], "#388bfd")}[kind]
        return ctk.CTkButton(parent, text=text, command=cmd, fg_color=col[0], hover_color=col[1],
                             border_width=1 if kind == "gray" else 0, border_color=C["border"],
                             text_color="#fff" if kind != "gray" else C["text"], **kw)

    # ---------- layout ----------
    def build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self.build_topbar()
        self.build_home()
        self.build_auto_page()
        self.edit_page = ctk.CTkFrame(self, fg_color="transparent")
        self.edit_page.grid_columnconfigure(1, weight=1)
        self.edit_page.grid_rowconfigure(0, weight=1)

        side = ctk.CTkFrame(self.edit_page, fg_color=C["panel"], corner_radius=0, width=240,
                            border_color=C["border"], border_width=1)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        side.grid_rowconfigure(2, weight=1)
        th = ctk.CTkFrame(side, fg_color="transparent")
        th.grid(row=0, column=0, sticky="ew", padx=(12, 12), pady=(14, 4))
        ctk.CTkLabel(th, text="GitQuick", font=("Segoe UI", 20, "bold"), text_color=C["text"]).pack(side="left")
        self.logo_side = self.logo(34)
        ctk.CTkLabel(th, text="", image=self.logo_side).pack(side="left", padx=(8, 0))
        sub = ctk.CTkFrame(side, fg_color="transparent")
        sub.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))
        ctk.CTkLabel(sub, text="Doppio click per aprire", font=("Segoe UI", 11), text_color=C["muted"]).pack(side="left")
        self.btn(sub, "+ Nuovo", self.new_project, "green", width=74, height=28).pack(side="right")
        self.recent_frame = ctk.CTkScrollableFrame(side, fg_color="transparent", label_text="Progetti",
                                                   label_text_color=C["muted"], label_fg_color="transparent")
        self.recent_frame.grid(row=2, column=0, sticky="nsew", padx=6)
        self.account = ctk.CTkLabel(side, text="Non connesso", text_color=C["muted"], font=("Segoe UI", 11))
        self.account.grid(row=3, column=0, sticky="w", padx=14, pady=(6, 0))
        self.expiry = ctk.CTkLabel(side, text="", text_color=C["muted"], font=("Segoe UI", 11))
        self.expiry.grid(row=4, column=0, sticky="w", padx=14)
        self.renew_btn = self.btn(side, "🔑  Rinnova token", self.token_dialog, "blue")
        self.renew_btn.grid(row=5, column=0, sticky="ew", padx=12, pady=(6, 0))
        self.renew_btn.grid_remove()
        self.btn(side, "🌐  GitHub · le mie repo", self.open_github).grid(
            row=6, column=0, sticky="ew", padx=12, pady=(8, 0))
        self.notif_btn = self.btn(side, "🔔  Notifiche",
                                  lambda: self.show_notifications())
        self.notif_btn.grid(row=7, column=0, sticky="ew", padx=12, pady=(6, 0))
        self.btn(side, "⚙  Impostazioni", self.open_settings).grid(
            row=8, column=0, sticky="ew", padx=12, pady=(6, 14))

        main = ctk.CTkScrollableFrame(self.edit_page, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=(8, 8), pady=8)
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(6, weight=1)

        # cartella
        c = self.card(main)
        c.grid(row=0, column=0, sticky="ew")
        c.grid_columnconfigure(0, weight=1)
        self.path_lbl = ctk.CTkLabel(c, text="📁  Trascina qui una cartella oppure premi Sfoglia",
                                     font=("Segoe UI", 13), text_color=C["muted"], anchor="w")
        self.path_lbl.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 4))
        self.btn(c, "Sfoglia…", self.browse, width=90, height=28).grid(row=0, column=1, padx=14, pady=(8, 4))
        self.tools = ctk.CTkFrame(c, fg_color="transparent")
        self.tools.grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 6))
        self.status_lbl = ctk.CTkLabel(main, text="", text_color=C["muted"], anchor="w", font=("Segoe UI", 12))
        self.status_lbl.grid(row=1, column=0, sticky="ew", pady=(2, 2))

        # modifiche
        cbox, self.changes = self.with_grip(main, lambda b: ctk.CTkTextbox(
            b, height=76, fg_color=C["panel"], border_color=C["border"], border_width=1,
            text_color=C["text"], font=("Consolas", 12)))
        cbox.grid(row=2, column=0, sticky="ew")
        self.changes.configure(state="disabled")

        # repository
        g = self.card(main)
        g.grid(row=3, column=0, sticky="ew", pady=6)
        g.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(g, text="Repository GitHub", font=("Segoe UI", 13, "bold")).grid(
            row=0, column=0, sticky="w", padx=14, pady=(6, 2))
        self.mode = ctk.CTkSegmentedButton(g, values=["Nuovo", "Esistente", "Già collegato"],
                                           command=self.on_mode, fg_color="#21262d",
                                           selected_color=C["blue"], unselected_color="#21262d")
        self.mode.grid(row=0, column=1, sticky="e", padx=14, pady=(6, 2))
        self.mode.set("Nuovo")
        self.f_new = ctk.CTkFrame(g, fg_color="transparent")
        self.f_new.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self.f_new, text="Nome").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.name_e = self.entry(self.f_new, placeholder_text="Vuoto = lo scelgo io")
        self.name_e.grid(row=0, column=1, sticky="ew", pady=3)
        ctk.CTkLabel(self.f_new, text="Descrizione").grid(row=1, column=0, sticky="w", padx=(0, 10))
        self.desc_e = self.entry(self.f_new, placeholder_text="Vuota = la scrivo io")
        self.desc_e.grid(row=1, column=1, sticky="ew", pady=3)
        self.vis = ctk.CTkSegmentedButton(self.f_new, values=["Privato", "Pubblico"], fg_color="#21262d",
                                          selected_color=C["blue"], unselected_color="#21262d")
        self.vis.grid(row=2, column=1, sticky="w", pady=3)
        self.vis.set("Privato" if self.cfg.d["private"] else "Pubblico")
        self.f_exist = ctk.CTkFrame(g, fg_color="transparent")
        self.f_exist.grid_columnconfigure(0, weight=1)
        self.repo_cb = ctk.CTkComboBox(self.f_exist, values=["(carico…)"], fg_color=C["input"],
                                       border_color=C["border"], button_color="#21262d")
        self.repo_cb.grid(row=0, column=0, sticky="ew")
        self.btn(self.f_exist, "↻", self.reload_repos, width=36).grid(row=0, column=1, padx=(6, 0))
        self.f_link = ctk.CTkFrame(g, fg_color="transparent")
        self.link_lbl = ctk.CTkLabel(self.f_link, text="", text_color=C["muted"])
        self.link_lbl.pack(anchor="w")
        self.on_mode("Nuovo")

        # commit
        k = self.card(main)
        k.grid(row=4, column=0, sticky="ew")
        k.grid_columnconfigure(0, weight=1)
        self.sum_e = self.entry(k, placeholder_text="Messaggio di commit (vuoto = lo scrivo io)")
        self.sum_e.grid(row=0, column=0, columnspan=4, sticky="ew", padx=14, pady=(8, 4))
        self.body_t = ctk.CTkTextbox(k, height=44, fg_color=C["input"], border_color=C["border"], border_width=1)
        self.body_t.grid(row=1, column=0, columnspan=4, sticky="ew", padx=14)
        self.v_ai = ctk.BooleanVar(value=bool(self.cfg.d["ai"]) and ai_configured(self.cfg))
        self.v_readme = ctk.BooleanVar(value=self.cfg.d["readme"])
        self.v_push = ctk.BooleanVar(value=self.cfg.d["push"])
        ai_row = ctk.CTkFrame(k, fg_color="transparent")
        ai_row.grid(row=2, column=0, sticky="w", padx=14, pady=6)
        ctk.CTkSwitch(ai_row, text="✨ Usa IA", variable=self.v_ai, progress_color=C["blue"],
                      command=self.on_ai_switch).pack(side="left")
        self.gen_btn = self.btn(ai_row, "✨ Genera", self.generate_fields, height=28, width=84)
        self.gen_btn.pack(side="left", padx=(10, 0))
        ctk.CTkCheckBox(k, text="README con IA (se manca)", variable=self.v_readme,
                        fg_color=C["blue"]).grid(row=2, column=1, padx=8)
        ctk.CTkCheckBox(k, text="Push su GitHub", variable=self.v_push, fg_color=C["blue"]).grid(
            row=2, column=2, padx=8)
        self.v_auto = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(k, text="AI-Auto commit", variable=self.v_auto,
                        command=self.toggle_auto, fg_color=C["green"]).grid(row=2, column=3, padx=(8, 14))

        self.v_org = ctk.BooleanVar(value=self.cfg.d.get("organize", True))
        ctk.CTkCheckBox(k, text="Sistema la struttura (src, docs, tests) e metti gli installatori in releases/",
                        variable=self.v_org, fg_color=C["blue"]).grid(row=3, column=0, columnspan=4, sticky="w",
                                                                      padx=14, pady=(0, 8))
        # azioni
        a = ctk.CTkFrame(main, fg_color="transparent")
        a.grid(row=5, column=0, sticky="ew", pady=6)
        a.grid_columnconfigure(1, weight=1)
        self.run_btn = self.btn(a, "Commit  &  Push", self.run, "green", height=36,
                                font=("Segoe UI", 14, "bold"))
        self.run_btn.grid(row=0, column=2)

        lbox, self.logbox = self.with_grip(main, lambda b: ctk.CTkTextbox(
            b, height=110, fg_color=C["panel"], border_color=C["border"], border_width=1,
            font=("Consolas", 12), text_color=C["muted"]))
        lbox.grid(row=6, column=0, sticky="nsew")
        self.logbox.configure(state="disabled")
        self.log("Pronto. Trascina una cartella nella finestra per iniziare.")
        self.show_page("home")

    # ---------- eventi ----------
    def on_mode(self, v):
        for f in (self.f_new, self.f_exist, self.f_link):
            f.grid_forget()
        f = {"Nuovo": self.f_new, "Esistente": self.f_exist, "Già collegato": self.f_link}[v]
        f.grid(row=1, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 8))
        if v == "Esistente" and not self.repos:
            self.reload_repos()

    def on_drop(self, e):
        items = self.tk.splitlist(e.data)
        if items:
            p = items[0]
            self.set_folder(p if os.path.isdir(p) else os.path.dirname(p))

    def browse(self):
        p = filedialog.askdirectory(title="Scegli la cartella del progetto")
        if p:
            self.set_folder(p)

    # ---------- stato, ordine, notifiche ----------
    def logo(self, size):
        try:
            from PIL import Image
            ico = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "assets" / "icon.png"
            im = Image.open(ico).convert("RGBA")
            return ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
        except Exception:
            return None

    pkey = staticmethod(lambda p: os.path.normcase(os.path.normpath(p)))

    def st(self, p):
        return self.states.get(self.pkey(p), {})

    def pname(self, p):
        return self.cfg.d["names"].get(self.pkey(p)) or Path(p).name or p

    def is_pinned(self, p):
        return self.pkey(p) in self.cfg.d["pinned"]

    def is_muted(self, p):
        return self.pkey(p) in self.cfg.d["muted"]

    def ordered(self):
        """Fissati in alto, poi quelli con modifiche da salvare, poi gli altri (stesso ordine in Home e Modifica)."""
        paths = [p for p in self.cfg.d["recent"] if os.path.isdir(p)]
        return sorted(paths, key=lambda p: (0 if self.is_pinned(p) else 1, 0 if differs(self.st(p)) else 1))

    def unread(self, p=None):
        if p is not None:
            return 0 if self.is_muted(p) else sum(1 for i in self.cfg.d["notif"].get(self.pkey(p), {}).get("items", [])
                                                  if not i.get("read"))
        return sum(self.unread(x) for x in self.cfg.d["recent"] if os.path.isdir(x))

    def tile_color(self, p):
        k = self.pkey(p)
        return self.cfg.d["colors"].get(k) or TILE_COLORS[sum(map(ord, k)) % len(TILE_COLORS)]

    def refresh_states(self, api=False):
        """Rilegge lo stato dei progetti (e con api=True anche GitHub: data creazione e notifiche)."""
        if self._refreshing:
            return
        self._refreshing = True
        self.ui(self.refresh_btn.configure, text="…")

        def w():
            try:
                paths = [p for p in self.cfg.d["recent"] if os.path.isdir(p)]
                snaps = {}
                for p in paths:
                    k = self.pkey(p)
                    sn = project_snapshot(p, self.cfg.token if api else None)
                    sn["created_api"] = self.states.get(k, {}).get("created_api", "")
                    snaps[k] = sn
                if api and self.cfg.token:
                    self.api_enrich(paths, snaps)
                self.states = snaps
                self.ui(self.refresh_recent)
            except Exception:
                LOG.warning("refresh_states fallito", exc_info=True)
            finally:
                self._refreshing = False
                self.ui(self.refresh_btn.configure, text="⟳")
        threading.Thread(target=w, daemon=True).start()

    def api_enrich(self, paths, snaps):
        tok = self.cfg.token
        me = (self.user or {}).get("login")
        if not me:
            r = gh("GET", "/user", tok)
            me = r.json().get("login") if r.status_code == 200 else None
        changed = False
        for p in paths:
            k = self.pkey(p)
            full = snaps[k].get("full")
            if not full:
                continue
            try:
                if not snaps[k].get("created_api"):        # la data di creazione non cambia: una volta sola
                    r = gh("GET", f"/repos/{full}", tok)
                    if r.status_code == 200:
                        snaps[k]["created_api"] = r.json().get("created_at", "")
                if k in self.cfg.d["muted"]:
                    continue
                n = self.cfg.d["notif"].setdefault(k, {"known": None, "items": []})
                r = gh("GET", f"/repos/{full}/commits?per_page=20", tok,
                       extra={"If-None-Match": n["etag"]} if n.get("etag") and n.get("known") is not None else None)
                if r.status_code != 200:                   # 304 = nessuna novità (e non conta nel limite)
                    continue
                if r.headers.get("ETag"):
                    n["etag"] = r.headers["ETag"]
                    changed = True
                commits = r.json()
                if n["known"] is None:                 # prima volta: ciò che c'è già non è una novità
                    n["known"] = [c["sha"] for c in commits]
                    changed = True
                    continue
                for c in reversed(commits):
                    if c["sha"] in n["known"]:
                        continue
                    n["known"].append(c["sha"])
                    login = (c.get("author") or {}).get("login")
                    changed = True
                    if me and login == me:
                        continue
                    msg = (c["commit"]["message"] or "").splitlines()[0][:120]
                    n["items"].insert(0, {"sha": c["sha"], "msg": msg, "url": c["html_url"], "read": False,
                                          "author": login or c["commit"]["author"]["name"],
                                          "date": c["commit"]["author"]["date"], "repo": full})
                n["known"] = n["known"][-200:]
                n["items"] = n["items"][:60]
            except Exception:
                LOG.warning("api_enrich fallito per %s", full, exc_info=True)
        if changed:
            self.cfg.save()

    def light(self):
        """Ogni 45 s: rilegge solo lo stato locale (modifiche da salvare) senza toccare la rete."""
        if not self.busy and not self.committing:
            self.refresh_states(api=False)
        self.after(45000, self.light)

    # ---------- barra in alto, Home, disegno dei progetti ----------
    def build_topbar(self):
        bar = ctk.CTkFrame(self, fg_color=C["panel"], corner_radius=0, border_color=C["border"], border_width=1)
        bar.grid(row=0, column=0, sticky="ew")
        self.nav = {}
        for key, text in (("home", "🏠  Home"), ("edit", "✎  Modifica"), ("auto", "🤖  AI-Auto commit")):
            b = self.btn(bar, text, lambda k=key: self.show_page(k), height=30, width=104 if key != "auto" else 150)
            b.pack(side="left", padx=(12 if key == "home" else 4, 0), pady=7)
            self.nav[key] = b
        self.bell_btn = self.btn(bar, "🔔", lambda: self.show_notifications(), height=30, width=44)
        self.bell_btn.pack(side="right", padx=(4, 12), pady=7)
        self.refresh_btn = self.btn(bar, "⟳", lambda: self.refresh_states(api=True), height=30, width=36)
        self.refresh_btn.pack(side="right", padx=4, pady=7)
        ctk.CTkLabel(bar, text="aggiorna", text_color=C["muted"], font=("Segoe UI", 10)).pack(side="right")

    def build_home(self):
        self.home_page = ctk.CTkFrame(self, fg_color="transparent")
        head = ctk.CTkFrame(self.home_page, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(16, 4))
        ctk.CTkLabel(head, text="GitQuick", font=("Segoe UI", 24, "bold"), text_color=C["text"]).pack(side="left")
        self.logo_home = self.logo(40)
        ctk.CTkLabel(head, text="", image=self.logo_home).pack(side="left", padx=(10, 0))
        self.btn(head, "+ Nuovo", self.new_project, "green", width=90, height=34).pack(side="right")
        self.home_sub = ctk.CTkLabel(self.home_page, text="", text_color=C["muted"], anchor="w")
        self.home_sub.pack(fill="x", padx=24)
        self.home_sf = ctk.CTkScrollableFrame(self.home_page, fg_color="transparent")
        self.home_sf.pack(fill="both", expand=True, padx=14, pady=(6, 10))
        self._home_cols = 0
        self.home_page.bind("<Configure>", lambda e: self._home_resized())

    def _home_resized(self):
        cols = max(1, (self.home_page.winfo_width() - 60) // 330)
        if cols != self._home_cols and self.page == "home":
            self.refresh_recent()

    def show_page(self, key):
        self.page = key
        self.home_page.grid_remove()
        self.edit_page.grid_remove()
        self.auto_page.grid_remove()
        {"home": self.home_page, "edit": self.edit_page, "auto": self.auto_page}[key].grid(row=1, column=0, sticky="nsew")
        for k, b in self.nav.items():
            b.configure(fg_color=C["blue"] if k == key else "#21262d", text_color="#fff" if k == key else C["text"])
        self.refresh_recent()

    def refresh_recent(self):
        """Ridisegna l'elenco (colonna Modifica) e le box della Home, con lo stesso ordine."""
        paths = self.ordered()
        sig = (self.page, tuple((p, self.is_pinned(p), self.is_muted(p), self.unread(p), self.pname(p),
                                 json.dumps(self.st(p), sort_keys=True), self.pkey(p) in self.committing,
                                 self.is_armed(p),
                                 self.tile_color(p)) for p in paths), self.home_page.winfo_width() // 330)
        if sig == getattr(self, "_sig", None):
            return
        self._sig = sig
        self.draw_sidebar(paths)
        self.draw_home(paths)
        n = self.unread()
        self.bell_btn.configure(text=f"🔔 {n}" if n else "🔔", fg_color=C["red"] if n else "#21262d",
                                hover_color="#f85149" if n else "#30363d", width=60 if n else 44)

    def commit_button(self, parent, p, **kw):
        k = self.pkey(p)
        busy = k in self.committing
        pull = not can_commit(self.st(p))               # solo novita' su GitHub: il pulsante scarica
        label = "⏳ Commit in corso…" if busy else ("⬇ Aggiorna" if pull else "✔ Commit")
        col, hov = (C["blue"], "#388bfd") if pull else (C["green"], C["green_h"])
        return ctk.CTkButton(parent, text=label, fg_color=col, hover_color=hov, text_color="#fff",
                             state="disabled" if busy else "normal", border_width=1, border_color="#d8f3dc",
                             font=("Segoe UI", 12, "bold"), command=lambda p=p: self.quick_commit(p), **kw)

    def action_row(self, parent, p, h):
        """Pulsante Commit + matita (finestra delle modifiche)."""
        row = ctk.CTkFrame(parent, fg_color="transparent")
        ctk.CTkButton(row, text="✎", width=h, height=h, fg_color="#161b22", hover_color="#21262d", text_color="#fff",
                      border_width=1, border_color="#8b949e", font=("Segoe UI", 14),
                      command=lambda p=p: self.open_diff(p)).pack(side="right", padx=(6, 0))
        self.commit_button(row, p, height=h).pack(side="left", fill="x", expand=True)
        return row

    def bell_widget(self, parent, p, **kw):
        n, muted = self.unread(p), self.is_muted(p)
        txt = "🔕" if muted else (f"🔔 {n}" if n else "🔔")
        return ctk.CTkButton(parent, text=txt, width=34 if not n else 48, height=kw.pop("height", 26),
                             fg_color=C["red"] if n else "transparent", hover_color="#f85149" if n else "#30363d",
                             text_color="#fff" if n else (C["muted"] if muted else C["text"]),
                             command=lambda p=p: self.show_notifications(p), **kw)

    def draw_sidebar(self, paths):
        for w in self.recent_frame.winfo_children():
            w.destroy()
        for p in paths:
            st = self.st(p)
            box = ctk.CTkFrame(self.recent_frame, fg_color="transparent")
            box.pack(fill="x", pady=1)
            row = ctk.CTkFrame(box, fg_color="transparent")
            row.pack(fill="x")
            b = ctk.CTkButton(row, text=("📌 " if self.is_pinned(p) else "📁 ") + self.pname(p), anchor="w",
                              fg_color="transparent", hover_color="#21262d", text_color=C["text"],
                              command=lambda p=p: self.set_folder(p))
            b.pack(side="left", fill="x", expand=True)
            b.bind("<Double-Button-1>", lambda e, p=p: self.open_project(p), add="+")
            dots = ctk.CTkButton(row, text="⋯", width=28, fg_color="transparent", hover_color="#30363d",
                                 text_color=C["muted"], font=("Segoe UI", 16, "bold"))
            dots.configure(command=lambda p=p, d=dots: self.project_menu(p, d))
            dots.pack(side="right")
            if self.unread(p) or self.is_muted(p):
                self.bell_widget(row, p, height=24).pack(side="right")
            if differs(st):
                self.action_row(box, p, 26).pack(fill="x", padx=(8, 8), pady=(0, 4))

    def draw_home(self, paths):
        sf = self.home_sf
        for w in sf.winfo_children():
            w.destroy()
        cols = self._home_cols = max(1, (self.home_page.winfo_width() - 60) // 330)
        n = len(paths)
        todo = sum(1 for p in paths if differs(self.st(p)))
        self.home_sub.configure(text=f"{n} progett{'o' if n == 1 else 'i'}"
                                + (f"  ·  {todo} da allineare" if todo else "") + "  ·  doppio clic per aprire")
        if not paths:
            ctk.CTkLabel(sf, text="Nessun progetto, per ora.\nPremi  + Nuovo  per iniziare.", text_color=C["muted"],
                         font=("Segoe UI", 14)).grid(row=0, column=0, pady=80, padx=40)
            return
        for i, p in enumerate(paths):
            self.tile(sf, p).grid(row=i // cols, column=i % cols, padx=8, pady=8, sticky="n")

    def tile(self, parent, p):
        st, col = self.st(p), self.tile_color(p)
        t = ctk.CTkFrame(parent, fg_color=col, corner_radius=16, width=310, height=200)
        t.pack_propagate(False)
        top = ctk.CTkFrame(t, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 0))
        ctk.CTkLabel(top, text=("📌 " if self.is_pinned(p) else "") + self.pname(p), font=("Segoe UI", 16, "bold"),
                     text_color="#fff", anchor="w").pack(side="left", fill="x", expand=True)
        dots = ctk.CTkButton(top, text="⋯", width=30, height=26, fg_color="transparent", hover_color="#2a2a3a",
                             text_color="#fff", font=("Segoe UI", 16, "bold"))
        dots.configure(command=lambda p=p, d=dots: self.project_menu(p, d))
        dots.pack(side="right")
        self.bell_widget(top, p).pack(side="right")
        info = ctk.CTkFrame(t, fg_color="transparent")
        info.pack(fill="x", padx=16, pady=(8, 0))
        created = fmt_date(st.get("created_api") or st.get("created")) if (st.get("created_api") or st.get("created")) else "—"
        last = fmt_date(st["last"]) if st.get("last") else "—"
        for line in (f"Last commit : {last}", f"Data creazione : {created}"):
            ctk.CTkLabel(info, text=line, text_color="#f0f0f0", font=("Segoe UI", 12), anchor="w").pack(fill="x")
        if not st.get("repo"):
            chip = "○ non ancora su GitHub"
        elif not st.get("remote"):
            chip = "● repo locale, senza remote"
        elif differs(st):
            parts = ([f"{st['changes']} file da salvare"] if st.get("changes") else []) \
                + ([f"{st['ahead']} da inviare"] if st.get("ahead") else []) \
                + ([f"{st['behind']} nuovi su GitHub"] if st.get("behind") else [])
            chip = "● " + " · ".join(parts)
        else:
            chip = "● tutto salvato"
        chip += "  ·  🤖 AI-Auto commit" if self.is_armed(p) else ""
        ctk.CTkLabel(info, text=chip, text_color="#fff", font=("Segoe UI", 12, "bold"), anchor="w").pack(fill="x", pady=(4, 0))
        if differs(st):
            self.action_row(t, p, 32).pack(side="bottom", fill="x", padx=14, pady=(0, 14))

        def bind_all(w):
            if isinstance(w, ctk.CTkButton):
                return
            w.bind("<Double-Button-1>", lambda e, p=p: self.open_project(p), add="+")
            for c in w.winfo_children():
                bind_all(c)
        bind_all(t)
        return t

    # ---------- commit automatico (tasto verde) ----------
    def quick_commit(self, p):
        """Tasto Commit: commit automatico (con IA) se ci sono modifiche o commit da inviare; se c'e' solo
        qualcosa di nuovo su GitHub, scarica gli aggiornamenti (pull)."""
        k = self.pkey(p)
        if k in self.committing:
            return
        if not self.cfg.token:
            messagebox.showinfo("GitQuick", "Inserisci il token GitHub nelle Impostazioni.")
            return
        st = self.st(p)
        if can_commit(st):
            self._do_commit(p)
        elif st.get("behind"):
            self.sync_project(p)

    def open_diff(self, p):
        DiffWindow(self, p)

    def commit_selected(self, p, files, cb=None):
        """Commit + push solo dei file scelti nella finestra delle modifiche."""
        k = self.pkey(p)
        if k in self.committing:
            return
        if not self.cfg.token:
            messagebox.showinfo("GitQuick", "Inserisci il token GitHub nelle Impostazioni.")
            return
        self.committing.add(k)
        self.refresh_recent()
        self.log(f"→ salvo {len(files)} file di «{self.pname(p)}»…")

        def w():
            try:
                res = headless_push(self.cfg, p, organize=False, force_ai=True, log=self.log, only=files)
                self.log(f"✅ {res}" if res else "Nessuna modifica da salvare.")
            except Exception as ex:
                self.log(f"❌ {simple_error(ex)}")
            finally:
                self.committing.discard(k)
                self.ui(self.refresh_states, False)
                if cb:
                    self.ui(cb)
        threading.Thread(target=w, daemon=True).start()

    def _do_commit(self, p):
        k = self.pkey(p)
        self.committing.add(k)
        self.refresh_recent()
        self.log(f"→ commit automatico di «{self.pname(p)}»…")

        def w():
            try:
                res = headless_push(self.cfg, p, organize=self.cfg.d.get("organize", True), force_ai=True, log=self.log)
                self.log(f"✅ {res}" if res else "Nessuna modifica da salvare.")
            except Exception as ex:
                self.log(f"❌ {simple_error(ex)}")
            finally:
                self.committing.discard(k)
                self.ui(self.refresh_states, False)
        threading.Thread(target=w, daemon=True).start()

    # ---------- notifiche ----------
    def show_notifications(self, only=None):
        d = ctk.CTkToplevel(self)
        d.title("Notifiche" + (f" · {self.pname(only)}" if only else ""))
        d.geometry("620x540")
        d.configure(fg_color=C["bg"])
        d.transient(self)
        d.after(200, d.focus)
        head = ctk.CTkFrame(d, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(16, 6))
        ctk.CTkLabel(head, text="Modifiche fatte da altri", font=("Segoe UI", 15, "bold")).pack(side="left")
        lst = ctk.CTkScrollableFrame(d, fg_color=C["panel"], border_color=C["border"], border_width=1)
        lst.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        projects = [only] if only else [p for p in self.cfg.d["recent"] if os.path.isdir(p)]

        def draw():
            for w in lst.winfo_children():
                w.destroy()
            shown = 0
            for p in projects:
                if self.is_muted(p):
                    continue
                for it in self.cfg.d["notif"].get(self.pkey(p), {}).get("items", []):
                    shown += 1
                    row = ctk.CTkFrame(lst, fg_color="#21262d" if not it.get("read") else "transparent", corner_radius=8)
                    row.pack(fill="x", pady=3, padx=4)
                    ctk.CTkLabel(row, text=f"{'● ' if not it.get('read') else ''}{self.pname(p)} · {it['author']} · "
                                           f"{fmt_date(it['date'])}", text_color=C["muted"], anchor="w",
                                 font=("Segoe UI", 11)).pack(fill="x", padx=10, pady=(6, 0))
                    ctk.CTkLabel(row, text=it["msg"] or "(senza messaggio)", anchor="w", justify="left",
                                 wraplength=470, font=("Segoe UI", 12, "bold" if not it.get("read") else "normal")
                                 ).pack(side="left", fill="x", expand=True, padx=10, pady=(0, 8))
                    self.btn(row, "Apri commit", lambda it=it: (it.__setitem__("read", True), self.cfg.save(),
                                                                webbrowser.open(it["url"]), draw(), self.refresh_recent()),
                             "blue", width=96, height=26).pack(side="right", padx=10, pady=(0, 8))
            if not shown:
                ctk.CTkLabel(lst, text="Nessuna notifica.\nQui compaiono i commit fatti da altri sui tuoi progetti.",
                             text_color=C["muted"]).pack(pady=60)

        def mark_all():
            for p in projects:
                for it in self.cfg.d["notif"].get(self.pkey(p), {}).get("items", []):
                    it["read"] = True
            self.cfg.save()
            draw()
            self.refresh_recent()
        self.btn(head, "Segna tutte come lette", mark_all, width=150, height=28).pack(side="right")
        draw()

    # ---------- menu e azioni sul progetto ----------
    def popup_menu(self, widget, title, entries):
        """Menu a comparsa nello stile dell'app: scuro, angoli arrotondati, voci grandi con icona."""
        import tkinter as tk
        if getattr(self, "_popup", None) is not None:
            try:
                self._popup.destroy()
            except Exception:
                pass
        KEY = "#010203"                                   # colore reso trasparente: da' gli angoli arrotondati
        top = tk.Toplevel(self, bg=KEY)
        self._popup = top
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        try:
            top.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        frame = ctk.CTkFrame(top, fg_color=C["panel"], border_color=C["border"], border_width=1, corner_radius=14)
        frame.pack(padx=2, pady=2)

        outside = []                                      # id dei bind sulla finestra principale (clic fuori = chiude)

        def close(_e=None):
            if getattr(self, "_popup", None) is top:
                self._popup = None
            for seq, i in outside:
                try:
                    self.unbind(seq, i)
                except Exception:
                    pass
            outside.clear()
            try:
                top.destroy()
            except Exception:
                pass

        def run(cmd):
            close()
            self.after(30, cmd)

        ctk.CTkLabel(frame, text=title, text_color=C["muted"], font=("Segoe UI", 12, "bold"), anchor="w"
                     ).pack(fill="x", padx=18, pady=(14, 4))
        for e in entries:
            if e is None:
                ctk.CTkFrame(frame, height=1, fg_color=C["border"]).pack(fill="x", padx=14, pady=5)
                continue
            icon, label, cmd, *kind = e
            danger = bool(kind and kind[0] == "danger")
            hov, fg = ("#3d1f24" if danger else "#21262d"), (C["red"] if danger else C["text"])
            row = ctk.CTkFrame(frame, height=40, width=290, corner_radius=8, fg_color="transparent")
            row.pack(padx=8, pady=1)
            row.pack_propagate(False)
            li = ctk.CTkLabel(row, text=icon, width=34, font=("Segoe UI Emoji", 15), text_color=fg)
            li.pack(side="left", padx=(8, 0))
            lt = ctk.CTkLabel(row, text=label, anchor="w", font=("Segoe UI", 14), text_color=fg)
            lt.pack(side="left", fill="x", expand=True, padx=(4, 0))
            for w in (row, li, lt):
                w.bind("<Enter>", lambda e, r=row, h=hov: r.configure(fg_color=h))
                w.bind("<Leave>", lambda e, r=row: r.configure(fg_color="transparent"))
                w.bind("<Button-1>", lambda e, c=cmd: run(c))
                w.configure(cursor="hand2")
        ctk.CTkFrame(frame, height=6, fg_color="transparent").pack()

        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        x = widget.winfo_rootx() + widget.winfo_width() - w
        y = widget.winfo_rooty() + widget.winfo_height() + 4
        x = max(8, min(x, self.winfo_screenwidth() - w - 8))
        if y + h > self.winfo_screenheight() - 48:
            y = max(8, widget.winfo_rooty() - h - 4)
        top.geometry(f"+{x}+{y}")
        top.bind("<Escape>", close)
        top.bind("<FocusOut>", lambda e: top.after(120, lambda: close() if top.winfo_exists() and top.focus_get() is None
                                                   else None))
        top.focus_force()

        def arm():  # in ritardo: il clic che ha aperto il menu non deve chiuderlo subito
            if top.winfo_exists():
                for seq in ("<Button-1>", "<Button-3>"):
                    outside.append((seq, self.bind(seq, close, add="+")))
        self.after(150, arm)

    def project_menu(self, p, widget):
        auto = self.is_armed(p)
        self.popup_menu(widget, self.pname(p), [
            ("▶", "Apri programmi", lambda: self.open_project(p)),
            ("✎", "Modifica", lambda: self.edit_project(p)),
            ("✐", "Rinomina", lambda: self.rename_project(p)),
            ("⧉", "Duplica", lambda: self.dup_project(p)),
            None,
            ("📌", "Togli dai fissati" if self.is_pinned(p) else "Fissa in alto", lambda: self.toggle_list("pinned", p)),
            ("🔔" if self.is_muted(p) else "🔕", "Attiva notifiche" if self.is_muted(p) else "Disattiva notifiche",
             lambda: self.toggle_list("muted", p)),
            ("🤖", "AI-Auto commit" + ("  ·  attivo" if auto else ""), lambda: self.open_ai_auto(p)),
            ("🎨", "Cambia colore", lambda: self.next_color(p)),
            ("⟳", "Sincronizza da GitHub", lambda: self.sync_project(p)),
            None,
            ("🗑", "Elimina…", lambda: self.delete_project(p), "danger"),
        ])

    def toggle_list(self, name, p):
        lst, k = self.cfg.d[name], self.pkey(p)
        lst.remove(k) if k in lst else lst.append(k)
        self.cfg.save()
        self.refresh_recent()

    def next_color(self, p):
        cur = self.tile_color(p)
        i = TILE_COLORS.index(cur) if cur in TILE_COLORS else -1
        self.cfg.d["colors"][self.pkey(p)] = TILE_COLORS[(i + 1) % len(TILE_COLORS)]
        self.cfg.save()
        self.refresh_recent()

    def edit_project(self, p):
        self.set_folder(p)
        self.show_page("edit")

    def rename_project(self, p):
        new = ctk.CTkInputDialog(text="Nuovo nome del progetto (solo nell'elenco di GitQuick):",
                                 title="Rinomina").get_input()
        if new and new.strip():
            self.cfg.d["names"][self.pkey(p)] = new.strip()
            self.cfg.save()
            self.refresh_recent()

    def dup_project(self, p):
        new = ctk.CTkInputDialog(text="Titolo del nuovo progetto (la copia diventa una cartella nuova,\n"
                                      "senza il collegamento git dell'originale):", title="Duplica").get_input()
        if not new or not new.strip():
            return
        new = new.strip()
        dest = Path(p).parent / new
        if dest.exists():
            messagebox.showwarning("Duplica", f"Esiste già «{dest}». Scegli un altro titolo.")
            return
        self.log(f"→ duplico «{self.pname(p)}» in «{new}»…")

        def w():
            try:
                shutil.copytree(p, dest, ignore=shutil.ignore_patterns(".git", "node_modules", "__pycache__", ".venv",
                                                                       "venv", "dist", "build", "releases"))
                self.cfg.add_recent(str(dest))
                self.log(f"✅ Progetto «{new}» creato (da pubblicare con Commit & Push).")
                self.ui(self.refresh_states, False)
            except Exception as ex:
                self.log(f"❌ {simple_error(ex)}")
        threading.Thread(target=w, daemon=True).start()

    def delete_project(self, p):
        name = self.pname(p)
        if not messagebox.askyesno("Elimina progetto",
                                   f"Togliere «{name}» dalla lista di GitQuick?\n\n"
                                   "La cartella sul PC e la repository su GitHub NON vengono toccate."):
            return
        k = self.pkey(p)
        self.cfg.remove_recent(p)
        for lst in ("pinned", "muted"):
            if k in self.cfg.d[lst]:
                self.cfg.d[lst].remove(k)
        for dct in ("names", "colors", "notif"):
            self.cfg.d[dct].pop(k, None)
        self.cfg.save()
        if getattr(self, "path", None) and self.pkey(self.path) == k:
            self.path = None
            self.path_lbl.configure(text="📁  Trascina qui una cartella oppure premi Sfoglia", text_color=C["muted"])
        self.refresh_recent()
        self.log(f"Progetto «{name}» tolto dalla lista (nulla è stato cancellato).")

    def sync_project(self, p):
        if not self.cfg.token:
            messagebox.showinfo("GitQuick", "Inserisci il token GitHub nelle Impostazioni.")
            return
        self.log(f"→ sincronizzo «{self.pname(p)}» da GitHub…")

        def w():
            try:
                if not git(p, "remote", "get-url", "origin", check=False):
                    raise GitError("Questa cartella non è collegata a una repository GitHub.")
                branch = git(p, "branch", "--show-current") or "main"
                git(p, "pull", "--ff-only", "origin", branch, token=self.cfg.token)
                self.log("✅ Progetto aggiornato.")
                self.ui(self.refresh_states, False)
            except Exception as ex:
                self.log(f"❌ {simple_error(ex)}")
        threading.Thread(target=w, daemon=True).start()

    # ---------- caselle ridimensionabili ----------
    def with_grip(self, parent, make):
        """Box con un bordo inferiore trascinabile per cambiarne l'altezza."""
        import tkinter as tk
        box = ctk.CTkFrame(parent, fg_color="transparent")
        w = make(box)
        w.pack(fill="x")
        sc = self._get_window_scaling()
        grip = tk.Frame(box, height=max(5, int(6 * sc)), bg=C["border"], cursor="sb_v_double_arrow")
        grip.pack(fill="x", pady=(2, 0))
        st = {}

        def press(e):
            st["y"], st["h"] = e.y_root, w.cget("height")

        def drag(e):
            w.configure(height=max(40, int(st["h"] + (e.y_root - st["y"]) / sc)))
        grip.bind("<Button-1>", press)
        grip.bind("<B1-Motion>", drag)
        return box, w

    def new_project(self):
        """+ Nuovo: crea un progetto da zero oppure carica un repository dal tuo GitHub."""
        d = ctk.CTkToplevel(self)
        d.title("Nuovo progetto")
        d.geometry("380x230")
        d.configure(fg_color=C["bg"])
        d.transient(self)
        d.resizable(False, False)
        d.after(200, d.focus)
        ctk.CTkLabel(d, text="Cosa vuoi fare?", font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=22, pady=(20, 12))

        def fresh():
            d.destroy()
            f = filedialog.askdirectory(title="Scegli la cartella del nuovo progetto")
            if f:
                self.set_folder(f)
                self.mode.set("Nuovo")
                self.on_mode("Nuovo")
                self.show_page("edit")

        def gh_load():
            d.destroy()
            self.github_load_dialog()

        self.btn(d, "✨  Crea un progetto nuovo", fresh, "green", height=40).pack(fill="x", padx=22, pady=4)
        self.btn(d, "🐙  Carica un progetto dal mio GitHub", gh_load, "blue", height=40).pack(fill="x", padx=22, pady=4)
        self.btn(d, "Annulla", d.destroy, height=28).pack(anchor="e", padx=22, pady=(14, 0))

    def github_load_dialog(self):
        if not self.cfg.token:
            messagebox.showinfo("GitQuick", "Inserisci il token GitHub nelle Impostazioni.")
            return
        d = ctk.CTkToplevel(self)
        d.title("Carica da GitHub")
        d.geometry("520x330")
        d.configure(fg_color=C["bg"])
        d.transient(self)
        d.after(200, d.focus)
        ctk.CTkLabel(d, text="Le tue repository GitHub", font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=22, pady=(18, 6))
        info = ctk.CTkLabel(d, text="Richiesta a GitHub in corso…", text_color=C["muted"], anchor="w")
        info.pack(fill="x", padx=22)
        combo = ctk.CTkComboBox(d, values=["…"], state="disabled", fg_color=C["input"], border_color=C["border"])
        combo.pack(fill="x", padx=22, pady=(8, 10))
        ctk.CTkLabel(d, text="Cartella sul PC", text_color=C["muted"], anchor="w").pack(fill="x", padx=22)
        row = ctk.CTkFrame(d, fg_color="transparent")
        row.pack(fill="x", padx=22, pady=(2, 6))
        dest = self.entry(row)
        dest.pack(side="left", fill="x", expand=True)
        repos = []

        def pick_parent():
            f = filedialog.askdirectory(title="Cartella in cui salvare il progetto", parent=d)
            r = current()
            if f and r:
                dest.delete(0, "end")
                dest.insert(0, os.path.join(os.path.normpath(f), r["name"]))
        self.btn(row, "Sfoglia…", pick_parent, width=80, height=28).pack(side="left", padx=(8, 0))

        def current():
            n = combo.get()
            return next((r for r in repos if r["full_name"] == n), None)

        def chosen(_v=None):
            r = current()
            if r:
                dest.delete(0, "end")
                dest.insert(0, os.path.join(str(Path.home()), "GitHub", r["name"]))
        combo.configure(command=chosen)
        go = self.btn(d, "Sincronizza", lambda: sync(), "green", height=34, state="disabled")
        go.pack(side="right", padx=22, pady=(8, 0))

        def loaded(out, err):
            if not d.winfo_exists():
                return
            if err:
                info.configure(text=f"❌ {err}", text_color=C["red"])
                return
            repos.extend(out)
            names = [r["full_name"] for r in out]
            info.configure(text=f"{len(out)} repository trovate." if out else "Nessuna repository trovata.")
            if names:
                combo.configure(values=names, state="readonly")
                combo.set(names[0])
                chosen()
                go.configure(state="normal")

        def fetch():
            try:
                out, page = [], 1
                while page <= 10:
                    r = gh("GET", f"/user/repos?per_page=100&page={page}&sort=updated"
                                  "&affiliation=owner,collaborator,organization_member", self.cfg.token)
                    r.raise_for_status()
                    out += r.json()
                    if len(r.json()) < 100:
                        break
                    page += 1
                self.after(0, lambda: loaded(out, None))
            except Exception as ex:
                msg = simple_error(ex)
                self.after(0, lambda: loaded([], msg))
        threading.Thread(target=fetch, daemon=True).start()

        def sync():
            r, target = current(), dest.get().strip()
            if not r or not target:
                return
            go.configure(state="disabled")
            info.configure(text="Sincronizzazione in corso (clone / pull)…", text_color=C["muted"])

            def w():
                try:
                    if (Path(target) / ".git").is_dir():
                        branch = git(target, "branch", "--show-current") or "main"
                        git(target, "pull", "--ff-only", "origin", branch, token=self.cfg.token)
                    elif Path(target).exists() and any(Path(target).iterdir()):
                        raise GitError("La cartella esiste già e non è vuota.")
                    else:
                        Path(target).parent.mkdir(parents=True, exist_ok=True)
                        git(str(Path(target).parent), "clone", r["clone_url"], target, token=self.cfg.token)
                    def done():
                        d.destroy()
                        self.set_folder(target)
                        self.mode.set("Già collegato")
                        self.on_mode("Già collegato")
                        self.show_page("edit")
                        self.log(f"✅ «{r['full_name']}» sincronizzato in {target}")
                    self.after(0, done)
                except Exception as ex:
                    msg = simple_error(ex)
                    def fail():
                        if d.winfo_exists():
                            info.configure(text=f"❌ {msg}", text_color=C["red"])
                            go.configure(state="normal")
                    self.after(0, fail)
            threading.Thread(target=w, daemon=True).start()

    def token_dialog(self, on_saved=None):
        """Apre GitHub per creare il token e una finestra dove incollarlo (riconosce gli appunti)."""
        webbrowser.open(TOKEN_URL)
        d = ctk.CTkToplevel(self)
        d.title("Inserisci il token GitHub")
        d.geometry("560x400")
        d.configure(fg_color=C["bg"])
        d.attributes("-topmost", True)
        d.after(300, d.focus)
        ctk.CTkLabel(d, text="Crea il token e incollalo qui", font=("Segoe UI", 16, "bold")).pack(
            anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(
            d, justify="left", anchor="w", wraplength=510, text_color=C["muted"],
            text=("1.  Nella pagina GitHub appena aperta accedi, lascia i permessi già selezionati "
                  "(repo, workflow, notifications) e premi il pulsante verde «Generate token» in fondo.\n"
                  "2.  Copia il token con il pulsantino di copia: inizia con  ghp_  o  github_pat_.  "
                  "GitHub lo mostra UNA SOLA VOLTA.\n"
                  "3.  Torna in questa finestra: lo incollo io dagli appunti (o incollalo nel campo qui sotto) "
                  "e premi «Salva e verifica».")).pack(anchor="w", padx=22)
        e = self.entry(d, show="•", placeholder_text="ghp_…  /  github_pat_…")
        e.pack(fill="x", padx=22, pady=(14, 4))
        st = ctk.CTkLabel(d, text="In attesa del token…", text_color=C["muted"], anchor="w")
        st.pack(anchor="w", padx=22)
        pat = re.compile(r"(ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}")

        def poll():
            if not d.winfo_exists():
                return
            try:
                clip = d.clipboard_get().strip()
                if pat.fullmatch(clip) and not e.get():
                    e.insert(0, clip)
                    st.configure(text="✔ Token trovato negli appunti: premi «Salva e verifica»",
                                 text_color=C["green_h"])
            except Exception:
                pass
            d.after(1000, poll)

        def paste():
            try:
                e.delete(0, "end")
                e.insert(0, d.clipboard_get().strip())
            except Exception:
                st.configure(text="Gli appunti sono vuoti: copia prima il token.", text_color=C["red"])

        def save():
            t = e.get().strip()
            if not t:
                st.configure(text="Incolla prima il token.", text_color=C["red"])
                return
            st.configure(text="Verifico con GitHub…", text_color=C["muted"])
            def w():
                try:
                    r = gh("GET", "/user", t)
                except Exception as ex:
                    self.ui(st.configure, text=simple_error(ex), text_color=C["red"])
                    return
                if r.status_code != 200:
                    self.ui(st.configure, text="Token non valido o scaduto: controlla di averlo copiato intero.",
                            text_color=C["red"])
                    return
                self.cfg.token = t
                self.cfg.save()
                self._warned = False
                def ok():
                    st.configure(text=f"✔ Collegato come {r.json()['login']}", text_color=C["green_h"])
                    if on_saved:
                        on_saved(t)
                    d.after(1200, d.destroy)
                    threading.Thread(target=self.load_user, daemon=True).start()
                self.ui(ok)
            threading.Thread(target=w, daemon=True).start()

        row = ctk.CTkFrame(d, fg_color="transparent")
        row.pack(fill="x", padx=22, pady=16)
        self.btn(row, "Riapri la pagina GitHub", lambda: webbrowser.open(TOKEN_URL)).pack(side="left")
        self.btn(row, "Incolla dagli appunti", paste).pack(side="left", padx=8)
        self.btn(row, "Salva e verifica", save, "green").pack(side="right")
        poll()

    def is_auto(self, p):
        """Il progetto e' nell'elenco dell'AI-Auto commit."""
        return self.pkey(p) in [self.pkey(x) for x in self.cfg.d.get("autopush", [])]

    def ai_cfg(self):
        return self.cfg.d.setdefault("ai_auto", {"slots": [None] * 4, "selected": [], "active": False})

    def is_armed(self, p):
        """Nell'elenco E automazione attivata in questa sessione."""
        return self.is_auto(p) and bool(self.ai_cfg().get("active"))

    def set_listed(self, p, on):
        key = self.pkey(p)
        lst = [x for x in self.cfg.d.setdefault("autopush", []) if self.pkey(x) != key]
        if on:
            lst.append(os.path.normpath(p))
        self.cfg.d["autopush"] = lst
        self.cfg.save()
        if getattr(self, "path", None) and self.pkey(self.path) == key:
            self.v_auto.set(on)
        self.refresh_recent()
        self.update_auto_status()

    def toggle_auto(self):  # casella in Modifica: apre il pannello AI-Auto commit
        if not self.path:
            self.v_auto.set(False)
            messagebox.showinfo("GitQuick", "Prima scegli una cartella.")
            return
        self.v_auto.set(self.is_auto(self.path))
        self.open_ai_auto(self.path)

    def open_ai_auto(self, project=None, startup=False):
        """Popup con le preferenze AI-Auto commit (la pagina intera e' nella barra in alto)."""
        d = ctk.CTkToplevel(self)
        d.title("AI-Auto commit")
        d.configure(fg_color=C["bg"])
        d.transient(self)
        d.resizable(False, False)
        d.after(200, d.focus)
        if startup:
            title = "Attivare l'AI-Auto commit per questa sessione?"
        elif project:
            title = f"AI-Auto commit · {self.pname(project)}"
        else:
            title = "AI-Auto commit"
        ctk.CTkLabel(d, text=title, font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=22, pady=(18, 0))
        AIAutoPanel(d, self, project=project, on_done=d.destroy, size=124).pack(padx=18, pady=(4, 16))
        self.update_idletasks()
        d.geometry(f"+{self.winfo_rootx() + max(20, (self.winfo_width() - 640) // 2)}+{self.winfo_rooty() + 90}")

    def update_auto_status(self):
        if hasattr(self, "auto_status"):
            n = len(self.cfg.d.get("autopush", []))
            on = bool(self.ai_cfg().get("active"))
            self.auto_status.configure(
                text=("● ATTIVO in questa sessione" if on else "○ In pausa: premi «Salva e attiva»") + f"   ·   {n} progett{'o' if n == 1 else 'i'} nell'elenco",
                text_color=C["green_h"] if on else C["muted"])

    def build_auto_page(self):
        self.auto_page = ctk.CTkFrame(self, fg_color="transparent")
        head = ctk.CTkFrame(self.auto_page, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 0))
        ctk.CTkLabel(head, text="AI-Auto commit", font=("Segoe UI", 24, "bold")).pack(side="left")
        ctk.CTkLabel(head, text="", image=self.logo(40)).pack(side="left", padx=(10, 0))
        ctk.CTkLabel(self.auto_page, text="Quando una delle IA scelte finisce di lavorare, GitQuick fa commit e push "
                                          "in automatico (messaggio scritto dall'IA).",
                     text_color=C["muted"], anchor="w").pack(fill="x", padx=24, pady=(2, 6))
        self.auto_status = ctk.CTkLabel(self.auto_page, text="", anchor="w", font=("Segoe UI", 12, "bold"))
        self.auto_status.pack(fill="x", padx=24, pady=(0, 10))
        card = self.card(self.auto_page)
        card.pack(padx=22, anchor="w")
        AIAutoPanel(card, self, full=True, size=160, on_done=lambda: self.show_page("home")).pack(padx=18, pady=16)
        self.update_auto_status()

    def show_auto_projects(self):
        d = ctk.CTkToplevel(self)
        d.title("Progetti con AI-Auto commit")
        d.geometry("500x460")
        d.configure(fg_color=C["bg"])
        d.transient(self)
        d.after(200, d.focus)
        ctk.CTkLabel(d, text="Progetti con AI-Auto commit", font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
        ctk.CTkLabel(d, text="Attiva o disattiva il progetto con l'interruttore.", text_color=C["muted"]
                     ).pack(anchor="w", padx=20)
        lst = ctk.CTkScrollableFrame(d, fg_color=C["panel"], border_color=C["border"], border_width=1)
        lst.pack(fill="both", expand=True, padx=14, pady=12)
        paths = [p for p in self.cfg.d["recent"] if os.path.isdir(p)]
        if not paths:
            ctk.CTkLabel(lst, text="Nessun progetto.", text_color=C["muted"]).pack(pady=40)
        for p in paths:
            row = ctk.CTkFrame(lst, fg_color="transparent")
            row.pack(fill="x", pady=3, padx=6)
            ctk.CTkLabel(row, text=self.pname(p), anchor="w").pack(side="left", fill="x", expand=True)
            v = ctk.BooleanVar(value=self.is_auto(p))
            ctk.CTkSwitch(row, text="", variable=v, width=44, progress_color=C["green"],
                          command=lambda p=p, v=v: self.set_listed(p, v.get())).pack(side="right")

    def open_project(self, p):
        self.set_folder(p)
        self.launch_programs(p)

    def set_folder(self, p):
        p = os.path.normpath(p)
        LOG.info("Cartella selezionata: %s", p)
        self.path = p
        self.path_lbl.configure(text=f"📁  {p}", text_color=C["text"])
        self.cfg.add_recent(p)
        self.refresh_recent()
        self.name_e.delete(0, "end")
        threading.Thread(target=self.inspect, args=(p,), daemon=True).start()

    def inspect(self, p):
        try:
            repo = is_repo(p)
            remote = git(p, "remote", "get-url", "origin", check=False) if repo else ""
            branch = git(p, "branch", "--show-current", check=False) if repo else ""
            status = git(p, "status", "--porcelain", "-uall", check=False) if repo else ""
            if not repo:
                files = file_tree(p, 60)
                status = "\n".join("?? " + f for f in files)
            n = len([l for l in status.splitlines() if l.strip()])
            chips = ["● Repo Git" if repo else "○ Non ancora un repository Git",
                     f"ramo: {branch or 'main'}", f"{n} file da salvare",
                     f"origin: {remote}" if remote else "nessun remote"]
            def apply():
                self.status_lbl.configure(text="    ".join(chips))
                self.changes.configure(state="normal")
                self.changes.delete("1.0", "end")
                self.changes.insert("end", status or "Nessuna modifica.")
                self.changes.configure(state="disabled")
                self.remote = remote
                self.v_auto.set(os.path.normcase(os.path.normpath(p)) in
                                [os.path.normcase(os.path.normpath(x)) for x in self.cfg.d.get("autopush", [])])
                self.refresh_tools()
                self.link_lbl.configure(text=f"Remote: {remote}" if remote else "Nessun remote configurato.")
                self.mode.set("Già collegato" if remote else "Nuovo")
                self.on_mode(self.mode.get())
            self.ui(apply)
        except Exception as ex:
            self.log(f"Errore nel leggere la cartella: {simple_error(ex)}")

    # ---------- account ----------
    def show_renew(self, show, text="Rinnova token"):
        if show:
            self.renew_btn.configure(text="🔑  " + text)
            self.renew_btn.grid()
        else:
            self.renew_btn.grid_remove()

    def load_user(self):
        t = self.cfg.token
        if not t:
            self.ui(self.account.configure, text="⚠ Token GitHub mancante")
            self.ui(self.show_renew, True, "Crea token")
            return
        try:
            r = gh("GET", "/user", t)
            if r.status_code == 401:
                self.user = None
                self.ui(self.account.configure, text="⚠ Token scaduto o non valido")
                self.ui(self.expiry.configure, text="")
                self.ui(self.show_renew, True, "Crea nuovo token")
                if not self._warned:
                    self._warned = True
                    self.ui(messagebox.showwarning, "GitQuick",
                            "Il token GitHub è scaduto o non è valido.\n"
                            "Premi «Crea nuovo token» nella barra a sinistra e incollalo nelle Impostazioni.")
                return
            if r.status_code != 200:
                raise GitError(f"HTTP {r.status_code}")
            self.user = r.json()
            self.ui(self.account.configure, text=f"✔ {self.user['login']}")
            exp = r.headers.get("github-authentication-token-expiration", "")
            txt, col, warn = "Token senza scadenza", C["muted"], False
            if exp:
                dt = datetime.datetime.strptime(exp.replace("UTC", "").strip(), "%Y-%m-%d %H:%M:%S")
                dt = dt.replace(tzinfo=datetime.timezone.utc)
                days = (dt - datetime.datetime.now(datetime.timezone.utc)).days
                txt = f"Il token scade tra {days} giorni" if days > 0 else "Il token scade oggi"
                if days <= 7:
                    col, warn = "#d29922", True
                    if not self._warned:
                        self._warned = True
                        self.ui(messagebox.showwarning, "GitQuick",
                                f"{txt}.\nCrea un nuovo token con il pulsante «Rinnova token» e incollalo "
                                "nelle Impostazioni.")
            self.ui(self.expiry.configure, text=txt, text_color=col)
            self.ui(self.show_renew, warn, "Rinnova token")
            scopes = [s.strip() for s in r.headers.get("X-OAuth-Scopes", "").split(",") if s.strip()]
            if scopes:
                missing = [s for s in ("repo", "workflow", "notifications") if s not in scopes]
                if missing and not getattr(self, "_scope_logged", False):
                    self._scope_logged = True
                    self.log("⚠ Al token mancano i permessi: " + ", ".join(missing))
            n = gh("GET", "/notifications?per_page=50", t)
            if n.status_code == 200:
                c = len(n.json())
                label = f"🔔  Notifiche ({'50+' if c >= 50 else c})" if c else "🔔  Notifiche"
                self.ui(self.notif_btn.configure, text=label)
        except Exception as ex:
            self.user = None
            self.ui(self.account.configure, text="⚠ Impossibile contattare GitHub")
            self.log(f"GitHub: {simple_error(ex)}")

    def reload_repos(self):
        def w():
            try:
                out, page = [], 1
                while page <= 5:
                    r = gh("GET", f"/user/repos?per_page=100&page={page}&sort=updated&affiliation=owner,collaborator,organization_member",
                           self.cfg.token)
                    r.raise_for_status()
                    batch = r.json()
                    out += batch
                    if len(batch) < 100:
                        break
                    page += 1
                self.repos = out
                names = [x["full_name"] for x in out] or ["(nessuna repo)"]
                self.ui(self.repo_cb.configure, values=names)
                self.ui(self.repo_cb.set, names[0])
            except Exception as ex:
                self.log(f"Impossibile caricare le repository: {simple_error(ex)}")
        threading.Thread(target=w, daemon=True).start()

    # ---------- programmi e GitHub ----------
    def launch(self, prog, folder):
        try:
            script = prog["path"].lower().endswith((".cmd", ".bat"))
            subprocess.Popen([prog["path"], folder], cwd=folder,
                             creationflags=NO_WINDOW if script else 0)
        except Exception as ex:
            self.log(f"❌ Impossibile avviare {prog['name']}: {ex}")

    @staticmethod
    def pkey(p):
        return os.path.normcase(os.path.normpath(p))

    def project_programs(self, p):
        names = self.cfg.d.setdefault("proj_progs", {}).get(self.pkey(p), [])
        return [x for x in self.cfg.d["programs"] if x["name"] in names]

    def launch_programs(self, folder, only_auto=True):
        progs = self.project_programs(folder)
        for p in progs:
            self.launch(p, folder)
        if progs:
            self.log("▶ Aperti: " + ", ".join(p["name"] for p in progs))

    def refresh_tools(self):
        for w in self.tools.winfo_children():
            w.destroy()
        if not self.path:
            return
        for pr in self.project_programs(self.path):
            self.btn(self.tools, f"▶ {pr['name']}", lambda pr=pr: self.launch(pr, self.path),
                     height=28).pack(side="left", padx=(0, 6))
        self.btn(self.tools, "⚙ Programmi del progetto", self.project_programs_dialog,
                 height=28).pack(side="left", padx=(0, 6))
        if web_url(self.remote):
            self.btn(self.tools, "🌐 Apri su GitHub", lambda: webbrowser.open(web_url(self.remote)),
                     height=28).pack(side="left")

    def program_adder(self, parent, on_added, win):
        """Riga «nome → cerca sul PC» / «Sfoglia» che aggiunge un programma alla libreria."""
        progs = self.cfg.d["programs"]
        arow = ctk.CTkFrame(parent, fg_color="transparent")
        arow.pack(fill="x", padx=14, pady=(8, 0))
        pname = self.entry(arow, placeholder_text="Nome programma, es. code")
        pname.pack(side="left", fill="x", expand=True)
        pstat = ctk.CTkLabel(parent, text="", text_color=C["muted"], wraplength=480, justify="left", anchor="w")

        def add_prog(name, path):
            progs[:] = [x for x in progs if x["name"] != name] + [{"name": name, "path": path}]
            self.cfg.save()
            on_added(name)

        def browse_exe(name=""):
            f = filedialog.askopenfilename(parent=win, title="Scegli l'eseguibile del programma",
                                           filetypes=[("Programmi", "*.exe *.bat *.cmd"), ("Tutti", "*.*")])
            if f:
                add_prog(name or Path(f).stem, f)

        def search():
            n = pname.get().strip()
            if not n:
                return browse_exe()
            pstat.configure(text=f"Cerco «{n}» sul PC…")
            def w():
                path = find_executable(n)
                def done():
                    try:
                        if path:
                            pstat.configure(text=f"Trovato: {path}")
                            pname.delete(0, "end")
                            add_prog(n, path)
                        else:
                            pstat.configure(text="Non trovato: scegli il file a mano.")
                            browse_exe(n)
                    except Exception:
                        pass
                self.ui(done)
            threading.Thread(target=w, daemon=True).start()

        self.btn(arow, "Cerca e aggiungi", search, "blue").pack(side="left", padx=6)
        self.btn(arow, "Sfoglia…", browse_exe).pack(side="left")
        pstat.pack(anchor="w", padx=14, pady=(4, 0))

    def project_programs_dialog(self):
        if not self.path:
            return
        d = ctk.CTkToplevel(self)
        d.title("Programmi del progetto")
        d.geometry("540x520")
        d.configure(fg_color=C["bg"])
        d.transient(self)
        d.after(200, d.focus)
        key = self.pkey(self.path)
        ctk.CTkLabel(d, text=f"Programmi per «{Path(self.path).name}»", font=("Segoe UI", 15, "bold")).pack(
            anchor="w", padx=18, pady=(16, 2))
        ctk.CTkLabel(d, text="Spunta quelli che si aprono con questo progetto (doppio clic nella barra a "
                             "sinistra). Se manca un programma, aggiungilo qui sotto.",
                     text_color=C["muted"], wraplength=490, justify="left", anchor="w").pack(
            anchor="w", padx=18, pady=(0, 6))
        lst = ctk.CTkScrollableFrame(d, fg_color=C["panel"], border_color=C["border"], border_width=1, height=220)
        lst.pack(fill="x", padx=14)

        def sel():
            return self.cfg.d.setdefault("proj_progs", {}).setdefault(key, [])

        def toggle(name, var):
            s = sel()
            if var.get() and name not in s:
                s.append(name)
            elif not var.get() and name in s:
                s.remove(name)
            self.cfg.save()
            self.refresh_tools()

        def draw():
            for w in lst.winfo_children():
                w.destroy()
            if not self.cfg.d["programs"]:
                ctk.CTkLabel(lst, text="Nessun programma: aggiungine uno qui sotto.", text_color=C["muted"]).pack(
                    anchor="w", padx=8, pady=8)
            for pr in self.cfg.d["programs"]:
                v = ctk.BooleanVar(value=pr["name"] in sel())
                ctk.CTkCheckBox(lst, text=pr["name"], variable=v, fg_color=C["blue"],
                                command=lambda n=pr["name"], v=v: toggle(n, v)).pack(anchor="w", padx=8, pady=3)

        def added(name):
            if name not in sel():
                sel().append(name)
            self.cfg.save()
            draw()
            self.refresh_tools()

        draw()
        self.program_adder(d, added, d)
        self.btn(d, "Chiudi", d.destroy, "green", height=34).pack(side="right", padx=18, pady=14)

    def open_github(self):
        webbrowser.open(f"https://github.com/{self.user['login']}?tab=repositories" if self.user
                        else "https://github.com")

    def open_settings(self):
        d = ctk.CTkToplevel(self)
        d.title("Impostazioni")
        d.geometry("600x780")
        d.configure(fg_color=C["bg"])
        d.after(200, d.focus)
        s = ctk.CTkScrollableFrame(d, fg_color="transparent")
        s.pack(fill="both", expand=True, padx=6, pady=(6, 0))

        def lab(t, small=False):
            ctk.CTkLabel(s, text=t, anchor="w", text_color=C["muted"] if small else C["text"],
                         font=("Segoe UI", 11 if small else 13, "normal" if small else "bold"),
                         wraplength=520, justify="left").pack(anchor="w", padx=14, pady=(12, 0))

        lab("Token GitHub (Personal Access Token)")
        tok = self.entry(s, show="•")
        tok.pack(fill="x", padx=14)
        tok.insert(0, self.cfg.token)
        self.btn(s, "Crea e inserisci un token  (repo, workflow, notifications · 90 giorni)",
                 lambda: self.token_dialog(lambda t: (tok.delete(0, "end"), tok.insert(0, t)))).pack(
            anchor="w", padx=14, pady=6)
        lab("La durata si sceglie nella pagina di GitHub. GitQuick legge da solo la scadenza e ti avvisa "
            "7 giorni prima.", small=True)

        lab("Intelligenza artificiale (facoltativa)")
        ai_stat = ctk.CTkLabel(s, text="", anchor="w", wraplength=520, justify="left")
        ai_stat.pack(anchor="w", padx=14)

        def ai_refresh():
            if ai_configured(self.cfg):
                r = self.cfg.d.get("model2")
                ai_stat.configure(text=f"✔ {self.cfg.d['provider']} · {self.cfg.d['model']}"
                                       + (f"  (riserva: {r})" if r else ""), text_color=C["green_h"])
            else:
                ai_stat.configure(text="○ Nessuna IA configurata", text_color=C["muted"])

        def ai_remove():
            self.cfg.api_key = ""
            self.cfg.d.update(ai_set=False, ai=False)
            self.cfg.save()
            self.v_ai.set(False)
            ai_refresh()
        arow = ctk.CTkFrame(s, fg_color="transparent")
        arow.pack(anchor="w", padx=14, pady=6)
        self.btn(arow, "✨  Aggiungi / cambia IA", lambda: self.ai_dialog(ai_refresh), "blue").pack(side="left")
        self.btn(arow, "Rimuovi", ai_remove).pack(side="left", padx=6)
        ai_refresh()

        lab("Libreria programmi")
        lab("Qui elenchi i programmi che usi: scrivi il nome e lo cerco io sul PC (o scegli il file .exe). "
            "Quali aprire con ogni progetto lo scegli per singolo progetto, con «⚙ Programmi del progetto» "
            "sopra la cartella.", small=True)
        progs = self.cfg.d["programs"]
        plist = ctk.CTkFrame(s, fg_color=C["panel"], border_color=C["border"], border_width=1)
        plist.pack(fill="x", padx=14, pady=6)

        def remove_prog(pr):
            progs.remove(pr)
            for names in self.cfg.d.get("proj_progs", {}).values():
                if pr["name"] in names:
                    names.remove(pr["name"])
            self.cfg.save()
            draw()

        def draw():
            for w in plist.winfo_children():
                w.destroy()
            if not progs:
                ctk.CTkLabel(plist, text="Nessun programma in libreria.", text_color=C["muted"]).pack(
                    anchor="w", padx=10, pady=8)
            for pr in progs:
                row = ctk.CTkFrame(plist, fg_color="transparent")
                row.pack(fill="x", padx=6, pady=2)
                ctk.CTkLabel(row, text=pr["name"], width=120, anchor="w").pack(side="left")
                ctk.CTkLabel(row, text=pr["path"], text_color=C["muted"], font=("Segoe UI", 10),
                             anchor="w").pack(side="left", fill="x", expand=True)
                ctk.CTkButton(row, text="✕", width=26, fg_color="transparent", hover_color=C["red"],
                              command=lambda pr=pr: remove_prog(pr)).pack(side="right")
            self.refresh_tools()

        self.program_adder(s, lambda n: draw(), d)
        draw()

        lab("Claude Code · auto-push")
        lab("L'hook fa partire commit + push quando Claude Code finisce una risposta, solo nei progetti con "
            "«Auto-push» spuntato. Vale per Claude Code in qualsiasi programma (terminale, VS Code…).",
            small=True)
        hstat = ctk.CTkLabel(s, text="", anchor="w")
        hstat.pack(anchor="w", padx=14)
        def hook_refresh():
            on = hook_installed()
            hstat.configure(text="✔ Hook attivo" if on else "○ Hook non installato",
                            text_color=C["green_h"] if on else C["muted"])
        def hook_toggle(on):
            try:
                set_hook(on)
            except Exception as ex:
                messagebox.showerror("GitQuick", f"Impossibile modificare settings.json:\n{ex}")
            hook_refresh()
        hrow = ctk.CTkFrame(s, fg_color="transparent")
        hrow.pack(anchor="w", padx=14, pady=4)
        self.btn(hrow, "Installa hook", lambda: hook_toggle(True), "blue").pack(side="left")
        self.btn(hrow, "Rimuovi hook", lambda: hook_toggle(False)).pack(side="left", padx=6)
        hook_refresh()

        lab("Token e chiave sono cifrati con Windows (DPAPI) e salvati solo su questo PC. Con l'IA attiva, "
            "diff e file chiave del progetto vengono inviati al provider scelto; "
            "i file .env sono sempre esclusi.",
            small=True)

        def save():
            if tok.get().strip():
                self.cfg.token = tok.get().strip()
            self.cfg.save()
            LOG.info("Impostazioni salvate: token=%s", bool(self.cfg.token))
            self._warned = False
            d.destroy()
            threading.Thread(target=self.load_user, daemon=True).start()
        self.btn(d, "Salva", save, "green", height=36).pack(side="right", padx=20, pady=12)

    # ---------- azioni ----------
    def need_path(self):
        if not self.path:
            messagebox.showinfo("GitQuick", "Prima scegli o trascina una cartella.")
            return False
        return True

    def set_field(self, w, text):
        def f():
            w.delete(0, "end")
            if text:
                w.insert(0, text)
        self.ui(f)

    def generate_fields(self):
        """Mostra nei campi ciò che scrive l'IA (solo quelli vuoti); non fa commit né push."""
        if self.busy or not self.need_path():
            return
        if not ai_configured(self.cfg):
            self.ai_dialog()
            return
        p = self.path
        name0, desc0, msg0 = self.name_e.get().strip(), self.desc_e.get().strip(), self.sum_e.get().strip()
        need_meta = self.mode.get() == "Nuovo" and (not name0 or not desc0)
        need_msg = not msg0
        if not need_meta and not need_msg:
            self.log("I campi sono già compilati: svuota quello che vuoi far riscrivere all'IA.")
            return
        if need_msg and is_repo(p) and not git(p, "status", "--porcelain", check=False):
            need_msg = False
            if not need_meta:
                self.log("Non ci sono modifiche da descrivere.")
                return
        LOG.info("Genera: meta=%s messaggio=%s cartella=%s", need_meta, need_msg, p)
        self.gen_btn.configure(state="disabled", text="Genero…")
        self.log("✨ Genero…")
        def w():
            try:
                if need_meta:
                    n, d_ = ai_repo_meta(self.cfg, p)
                    if not name0:
                        self.set_field(self.name_e, n)
                    if not desc0:
                        self.set_field(self.desc_e, d_)
                if need_msg:
                    head, _, body = ai_commit(self.cfg, p).partition("\n")
                    self.set_field(self.sum_e, head.strip()[:72])
                    if body.strip():
                        self.ui(lambda b=body.strip(): (self.body_t.delete("1.0", "end"), self.body_t.insert("1.0", b)))
                self.log("✨ Generato: controlla i campi, modificali se vuoi e poi premi Commit & Push.")
            except Exception as ex:
                self.log(f"❌ {simple_error(ex)}")
            finally:
                self.ui(self.gen_btn.configure, state="normal", text="✨ Genera")
        threading.Thread(target=w, daemon=True).start()

    def on_ai_switch(self):
        if self.v_ai.get() and not ai_configured(self.cfg):
            self.v_ai.set(False)
            self.ai_dialog()

    def ai_dialog(self, on_done=None):
        """Scelta guidata dell'IA: provider → pagina per la chiave → chiave dagli appunti → modello."""
        d = ctk.CTkToplevel(self)
        d.title("Aggiungi IA")
        d.geometry("580x660")
        d.configure(fg_color=C["bg"])
        d.transient(self)
        d.attributes("-topmost", True)
        d.after(300, d.focus)
        names = list(PROVIDERS)
        st = {"key": "", "ids": [], "reserve": "", "checked": "", "name": ""}
        STAR = "  ★ consigliato"

        def cur_model():  # nel menu il consigliato ha un'etichetta: qui torno all'id vero
            return model_cb.get().replace(STAR, "").strip()
        cur = self.cfg.d.get("provider") if self.cfg.d.get("provider") in PROVIDERS else names[0]

        ctk.CTkLabel(d, text="Scegli l'IA da usare", font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=22, pady=(18, 0))
        ctk.CTkLabel(d, text="Potrai cambiarla quando vuoi dalle Impostazioni.", text_color=C["muted"]).pack(
            anchor="w", padx=22)
        prov = ctk.CTkComboBox(d, values=names, state="readonly", fg_color=C["input"], border_color=C["border"],
                               button_color="#21262d", command=lambda v: on_prov(v))
        prov.pack(fill="x", padx=22, pady=(10, 6))
        prov.set(cur)
        info = ctk.CTkLabel(d, text="", wraplength=530, justify="left", anchor="w", text_color=C["muted"])
        info.pack(anchor="w", padx=22)
        go = self.btn(d, "", lambda: webbrowser.open(PROVIDERS[prov.get()]["key_url"]), "blue")
        go.pack(anchor="w", padx=22, pady=8)
        keyrow = ctk.CTkFrame(d, fg_color="transparent")
        key_e = self.entry(keyrow, show="•", placeholder_text="Incolla qui la chiave (la prendo io dagli appunti)")
        key_e.pack(side="left", fill="x", expand=True)
        vbtn = self.btn(keyrow, "Verifica", lambda: verify(), width=80)
        vbtn.pack(side="left", padx=(6, 0))
        keyrow.pack(fill="x", padx=22)
        status = ctk.CTkLabel(d, text="", wraplength=530, justify="left", anchor="w", text_color=C["muted"])
        status.pack(anchor="w", padx=22, pady=(6, 0))

        ctk.CTkLabel(d, text="Modello", font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=22, pady=(14, 2))
        model_cb = ctk.CTkComboBox(d, values=["—"], state="disabled", fg_color=C["input"],
                                   border_color=C["border"], button_color="#21262d",
                                   command=lambda v: update_reserve())
        model_cb.pack(fill="x", padx=22)
        model_cb.set("—")
        res_lbl = ctk.CTkLabel(d, text="", wraplength=530, justify="left", anchor="w", text_color=C["muted"])
        res_lbl.pack(anchor="w", padx=22, pady=(4, 0))
        ctk.CTkLabel(d, text="Lingua dei testi", font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=22, pady=(14, 2))
        lang = ctk.CTkSegmentedButton(d, values=["Italiano", "English"], selected_color=C["blue"])
        lang.pack(anchor="w", padx=22)
        lang.set(self.cfg.d.get("lang", "Italiano"))
        save_btn = self.btn(d, "Salva", lambda: save(), "green", height=36, state="disabled")
        save_btn.pack(side="right", padx=22, pady=16)

        def set_status(t, ok=None):
            status.configure(text=t, text_color=C["green_h"] if ok is True else C["red"] if ok is False else C["muted"])

        def reset():
            st.update(key="", ids=[], reserve="", checked="", name="")
            model_cb.configure(values=["—"], state="disabled")
            model_cb.set("—")
            res_lbl.configure(text="")
            save_btn.configure(state="disabled")
            set_status("")

        def on_prov(v):
            reset()
            p = PROVIDERS[v]
            key_e.delete(0, "end")
            info.configure(text=f"Premi il pulsante qui sotto: si aprirà il sito di {p['short']} nel browser. "
                                "Accedi, crea una nuova chiave API (API key) e copiala: appena la copi la "
                                "prendo io dagli appunti.")
            go.configure(text=f"Apri {p['short']} e crea la chiave")
            if v == self.cfg.d.get("provider") and self.cfg.api_key:
                set_status("Chiave già salvata: la verifico…")
                verify(self.cfg.api_key)

        def show_reserve(r):
            st["reserve"] = r
            res_lbl.configure(text=(f"Modello di riserva (verificato): {r}  (si usa se il principale è sovraccarico)"
                                    if r else "Nessun modello di riserva disponibile: se l'IA non risponde "
                                              "scrivo un testo automatico."))

        def update_reserve():  # l'utente ha scelto un altro modello: ricontrollo la riserva
            m, name, k, ids = cur_model(), st["name"], st["key"], st["ids"]
            st["reserve"] = ""
            res_lbl.configure(text="Controllo il modello di riserva…")
            save_btn.configure(state="disabled")
            def w():
                r = choose_reserve(name, k, ids, m)
                def done():
                    if cur_model() == m:
                        show_reserve(r)
                        save_btn.configure(state="normal")
                self.ui(done)
            threading.Thread(target=w, daemon=True).start()

        def ready(name, k, ids, main, reserve):
            if prov.get() != name:
                return
            st.update(key=k, ids=ids, name=name)
            model_cb.configure(values=[main + STAR] + [i for i in ids if i != main], state="readonly")
            model_cb.set(main + STAR)
            show_reserve(reserve)
            save_btn.configure(state="normal")
            set_status(f"✔ Tutto a posto: {len(ids)} modelli disponibili. Scegli il modello (★ = consigliato: leggero, ideale per testi brevi) e premi Salva.", True)

        def verify(key=None):
            name = prov.get()
            k = key if key is not None else key_e.get().strip()
            if not k:
                set_status("Incolla prima la chiave.", False)
                return
            set_status("Verifico la chiave e cerco i modelli disponibili…")
            def w():
                try:
                    ids = list_models(name, k)
                    self.ui(lambda: set_status("Provo i modelli per scegliere quelli che funzionano davvero "
                                               "(qualche secondo)…"))
                    main = choose_main(name, k, ids)
                    reserve = choose_reserve(name, k, ids, main)
                except Exception as ex:
                    msg = simple_error(ex)
                    self.ui(lambda: prov.get() == name and set_status(msg, False))
                    return
                if not ids:
                    self.ui(lambda: set_status("Nessun modello disponibile con questa chiave.", False))
                    return
                self.ui(lambda: ready(name, k, ids, main, reserve))
            threading.Thread(target=w, daemon=True).start()

        def poll():
            if not d.winfo_exists():
                return
            try:
                clip = d.clipboard_get().strip()
                rx = PROVIDERS[prov.get()]["key_re"]
                if rx and clip != st["checked"] and re.fullmatch(rx, clip):
                    st["checked"] = clip
                    key_e.delete(0, "end")
                    key_e.insert(0, clip)
                    verify(clip)
            except Exception:
                pass
            d.after(800, poll)

        def save():
            name, m = prov.get(), cur_model()
            if not st["ids"] or m not in st["ids"]:
                return
            self.cfg.api_key = st["key"]
            self.cfg.d.update(provider=name, model=m, model2=st["reserve"], ai_base="", lang=lang.get(),
                              ai_set=True, ai=True)
            self.cfg.save()
            self.v_ai.set(True)
            LOG.info("IA configurata: provider=%s modello=%s riserva=%s lingua=%s", name, m, st["reserve"],
                     lang.get())
            d.destroy()
            if on_done:
                on_done()

        on_prov(cur)
        poll()

    def run(self):
        if self.busy or not self.need_path():
            return
        if not self.cfg.token:
            messagebox.showinfo("GitQuick", "Inserisci il token GitHub nelle Impostazioni.")
            return
        o = dict(path=self.path, mode=self.mode.get(), name=self.name_e.get().strip(),
                 desc=self.desc_e.get().strip(), private=self.vis.get() == "Privato",
                 existing=self.repo_cb.get(), summary=self.sum_e.get().strip(),
                 body=self.body_t.get("1.0", "end").strip(), ai=self.v_ai.get(),
                 readme=self.v_readme.get(), push=self.v_push.get(), organize=self.v_org.get())
        self.cfg.d.update(ai=o["ai"], readme=o["readme"], push=o["push"], private=o["private"], organize=o["organize"])
        self.cfg.save()
        LOG.info("Avvio operazione: modo=%s nome=%s privato=%s ia=%s readme=%s push=%s cartella=%s", o["mode"],
                 o["name"], o["private"], o["ai"], o["readme"], o["push"], o["path"])
        self.busy = True
        self.run_btn.configure(state="disabled", text="In corso…")
        def w():
            try:
                self.pipeline(o)
                self.log("✅ Fatto!")
            except Exception as ex:
                self.log(f"❌ {simple_error(ex)}")
            finally:
                self.busy = False
                self.ui(self.run_btn.configure, state="normal", text="Commit  &  Push")
                self.inspect(o["path"])
                self.refresh_states(api=False)
        threading.Thread(target=w, daemon=True).start()

    LFS_INFO = (
        "Cos'è Git LFS (Large File Storage)?\n\n"
        "GitHub rifiuta qualsiasi file sopra i 100 MB. Git LFS è un'estensione ufficiale di Git che "
        "risolve il problema: nella repository salva solo un piccolo \"puntatore\" al file, mentre il "
        "file vero viene caricato in uno spazio dedicato di GitHub.\n\n"
        "• Limite per file: 2 GB (account gratuito).\n"
        "• Spazio e banda LFS gratuiti sono limitati (circa 10 GB di archiviazione e 10 GB/mese di "
        "scaricamento); oltre servono pacchetti a pagamento.\n"
        "• Chi clona la repository ha bisogno di Git LFS installato per ottenere i file veri.\n"
        "• Una volta caricato un file con LFS, toglierlo dalla storia è scomodo.\n\n"
        "Alternativa: rifiutare e mettere il file in .gitignore, così non viene caricato.")

    def ask_lfs(self, files):
        """Chiede il permesso (dal thread di lavoro) e attende la risposta."""
        done, result = threading.Event(), {"ok": False}

        def show():
            d = ctk.CTkToplevel(self)
            d.title("Git LFS necessario")
            d.geometry("520x330")
            d.configure(fg_color=C["bg"])
            d.transient(self)
            d.grab_set()
            def close(v):
                result["ok"] = v
                d.destroy()
                done.set()
            d.protocol("WM_DELETE_WINDOW", lambda: close(False))
            head = ctk.CTkFrame(d, fg_color="transparent")
            head.pack(fill="x", padx=20, pady=(18, 6))
            ctk.CTkLabel(head, text="File troppo grandi per GitHub", font=("Segoe UI", 15, "bold")).pack(side="left")
            box = ctk.CTkTextbox(d, height=170, fg_color=C["panel"], border_color=C["border"], border_width=1,
                                 wrap="word", font=("Segoe UI", 12))
            names = "\n".join("• " + f for f in files[:8]) + ("\n…" if len(files) > 8 else "")
            def short():
                box.configure(state="normal"); box.delete("1.0", "end")
                box.insert("end", f"Questi file superano i 100 MB e GitHub non li accetta normalmente:\n\n{names}"
                                  "\n\nVuoi usare Git LFS per caricarli? Premi ⓘ per sapere cos'è.")
                box.configure(state="disabled")
            state = {"info": False}
            def toggle():
                state["info"] = not state["info"]
                if state["info"]:
                    box.configure(state="normal"); box.delete("1.0", "end")
                    box.insert("end", self.LFS_INFO); box.configure(state="disabled")
                else:
                    short()
            ctk.CTkButton(head, text="ⓘ", width=30, height=30, corner_radius=15, fg_color=C["blue"],
                          hover_color="#388bfd", font=("Segoe UI", 16, "bold"), command=toggle).pack(side="right")
            box.pack(fill="both", expand=True, padx=20, pady=6)
            short()
            row = ctk.CTkFrame(d, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=14)
            self.btn(row, "Annulla", lambda: close(False)).pack(side="right", padx=(8, 0))
            self.btn(row, "Usa Git LFS", lambda: close(True), "green").pack(side="right")

        self.ui(show)
        done.wait()
        return result["ok"]

    def pipeline(self, o):
        p, tok, log = o["path"], self.cfg.token, self.log
        o["ai"] = bool(o["ai"]) and ai_configured(self.cfg)
        ai_failed = []
        if not self.user:
            self.load_user()
            if not self.user:
                raise GitError("Token GitHub non valido o rete assente.")
        user = self.user

        if not is_repo(p):
            log("→ git init")
            git(p, "init", "-b", "main")
        if not git(p, "config", "user.name", check=False):
            git(p, "config", "user.name", user.get("name") or user["login"])
        if not git(p, "config", "user.email", check=False):
            git(p, "config", "user.email", user.get("email") or f"{user['id']}+{user['login']}@users.noreply.github.com")

        # .gitignore e protezione segreti
        gi = Path(p) / ".gitignore"
        if not gi.exists():
            gi.write_text(DEFAULT_IGNORE, encoding="utf-8")
            log("→ creato .gitignore")
        for secret in (".env",):
            if (Path(p) / secret).exists() and git(p, "check-ignore", secret, check=False) == "":
                with open(gi, "a", encoding="utf-8") as f:
                    f.write(f"\n{secret}\n")
                log(f"🔒 {secret} aggiunto a .gitignore (contiene segreti)")

        # campi lasciati vuoti: li completo io; quelli scritti dall'utente non si toccano
        mode = o["mode"]
        if mode == "Nuovo":
            n = d_ = ""
            if o["ai"] and (not o["name"] or not o["desc"]):
                try:
                    n, d_ = ai_repo_meta(self.cfg, p)
                except Exception as ex:
                    simple_error(ex)
                    ai_failed.append(1)
            o["name"] = slugify(o["name"] or n or Path(p).name)
            o["desc"] = o["desc"] or d_
            self.set_field(self.name_e, o["name"])
            self.set_field(self.desc_e, o["desc"])
        remote = git(p, "remote", "get-url", "origin", check=False)
        if mode == "Nuovo":
            desc = o["desc"]
            log(f"→ creo repository {o['name']} ({'privato' if o['private'] else 'pubblico'}) su GitHub")
            r = gh("POST", "/user/repos", tok, json={"name": o["name"], "description": desc,
                                                       "private": o["private"], "auto_init": False})
            if r.status_code == 422:
                raise GitError(f"Esiste già una repo chiamata '{o['name']}' (oppure nome non valido). "
                               "Scegli un altro nome o usa 'Esistente'.")
            if r.status_code not in (200, 201):
                raise GitError(f"GitHub {r.status_code}: {r.text[:300]}")
            url = r.json()["clone_url"]
            git(p, "remote", "set-url", "origin", url) if remote else git(p, "remote", "add", "origin", url)
            remote = url
        elif mode == "Esistente":
            full = o["existing"]
            if "/" not in full:
                raise GitError("Seleziona una repository esistente.")
            url = f"https://github.com/{full}.git"
            git(p, "remote", "set-url", "origin", url) if remote else git(p, "remote", "add", "origin", url)
            remote = url
            log(f"→ collegato a {full}")
        elif not remote:
            raise GitError("La cartella non ha un remote: usa 'Nuovo' o 'Esistente'.")

        # README con IA
        if o["ai"] and o["readme"] and not any((Path(p) / n).exists() for n in ("README.md", "readme.md", "README")):
            try:
                (Path(p) / "README.md").write_text(ai_readme(self.cfg, p, o["name"] or Path(p).name),
                                                   encoding="utf-8")
            except Exception as ex:
                simple_error(ex)
                ai_failed.append(1)

        # messaggio di commit: se vuoto lo scrive l'IA; senza IA (o se non risponde) un testo automatico
        summary, body = o["summary"], o["body"]
        if not summary:
            if o["ai"]:
                try:
                    summary, _, body = ai_commit(self.cfg, p).partition("\n")
                except Exception as ex:
                    simple_error(ex)
                    ai_failed.append(1)
            summary = summary.strip()[:72] or local_commit_message(p, self.cfg.d.get("lang"))
            self.set_field(self.sum_e, summary)
            if body.strip():
                self.ui(lambda b=body.strip(): (self.body_t.delete("1.0", "end"), self.body_t.insert("1.0", b)))
        if ai_failed:
            log("ℹ L'IA non è raggiungibile ora: ho usato un testo automatico.")

        # struttura usuale del progetto + installatori in releases/ (fuori da git)
        installers = organize_project(p, log) if o["organize"] else []
        if installers and "releases/" not in gi.read_text(encoding="utf-8", errors="ignore"):
            with open(gi, "a", encoding="utf-8") as f:
                f.write("\n# Installatori: vanno nelle Release di GitHub, non nella storia di git\nreleases/\n")

        # commit
        git(p, "add", "-A")
        staged = git(p, "diff", "--cached", "--name-only").splitlines()
        big = [f for f in staged if os.path.exists(os.path.join(p, f))
               and os.path.getsize(os.path.join(p, f)) > 95 * 1024 * 1024]
        if big:
            toobig = [f for f in big if os.path.getsize(os.path.join(p, f)) > 2 * 1024 ** 3]
            has_lfs = subprocess.run(["git", "lfs", "version"], capture_output=True,
                                     creationflags=NO_WINDOW).returncode == 0
            if toobig or not has_lfs:
                git(p, "reset", check=False)
                raise GitError("File oltre il limite di GitHub (100 MB, 2 GB con LFS): " + ", ".join(big) +
                               ". " + ("Git LFS non è installato. " if not has_lfs else "") +
                               "Aggiungili a .gitignore.")
            if not self.ask_lfs(big):
                git(p, "reset", check=False)
                raise GitError("Operazione annullata: file troppo grandi per GitHub senza Git LFS. "
                               "Puoi aggiungerli a .gitignore oppure riprovare e accettare LFS.")
            log(f"📦 {len(big)} file grandi: li gestisco con Git LFS (autorizzato)")
            git(p, "lfs", "install", "--local")
            git(p, "reset", check=False)
            for f in big:
                git(p, "lfs", "track", f)
            git(p, "add", "-A")
            staged = git(p, "diff", "--cached", "--name-only").splitlines()
        if staged:
            args = ["commit", "-m", summary.strip()] + (["-m", body.strip()] if body.strip() else [])
            git(p, *args)
            log(f"→ commit: {summary.strip()}  ({len(staged)} file)")
        else:
            log("→ nessuna modifica da committare")

        # push
        if o["push"]:
            if subprocess.run(["git", "rev-parse", "HEAD"], cwd=p, capture_output=True,
                              creationflags=NO_WINDOW).returncode != 0:
                raise GitError("Nessun commit da inviare (cartella vuota?).")
            branch = git(p, "branch", "--show-current") or "main"
            remote_has = git(p, "ls-remote", "--heads", "origin", branch, token=tok, check=False)
            if remote_has:
                log("→ scarico le novità dal remoto (pull --rebase)…")
                try:
                    git(p, "pull", "--rebase", "--autostash", "origin", branch, token=tok)
                except GitError as ex:
                    git(p, "rebase", "--abort", check=False)
                    raise GitError("Conflitto con le modifiche sul remoto: ho annullato tutto, i tuoi file "
                                   "non sono stati toccati e il commit locale è salvo.\n" + str(ex))
            log("→ push su GitHub…")
            try:
                git(p, "push", "-u", "origin", "HEAD", token=tok)
            except GitError as ex:
                hint = ""
                if "rejected" in str(ex) or "fetch first" in str(ex):
                    hint = ("\nLa repo remota contiene già commit che qui non ci sono. "
                            "Fai prima un pull oppure scegli un'altra repo.")
                raise GitError(str(ex) + hint)
            log(f"→ inviato a {remote.removesuffix('.git')}")
            if installers:
                try:
                    publish_installers(tok, remote, p, installers, log)
                except Exception as ex:
                    log(f"⚠ Installatore non pubblicato: {simple_error(ex)}")


if __name__ == "__main__":
    init_logging("--hook" in sys.argv)
    if "--hook" in sys.argv:
        run_hook()
    else:
        App().mainloop()
