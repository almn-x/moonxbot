# modules/modmanager.py
"""
Moon-Userbot Module Manager v4.0
================================
Smart, automatic, aesthetic module installer.

• No special requirements declaration needed
• Auto-scans imports in the .py file
• Installs only missing third-party packages
• Complete uninstall: handlers + DB + data + auto-installed packages
• MongoDB persistence (survives Render redeploys)
• Kurigram/Pyrogram compatible
"""
import asyncio
import ast
import importlib.util
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime

import pymongo
from pyrogram import Client, filters
from pyrogram.types import Message

try:
    from utils import modules_help, prefix
except ImportError:
    try:
        from utils.misc import modules_help, prefix
    except ImportError:
        prefix, modules_help = ".", {}

logger = logging.getLogger("modmanager")

# ═══════════════════════════════════════════════════════════════
#  CONFIG
# ═══════════════════════════════════════════════════════════════
def _env(key, default=None):
    v = os.getenv(key)
    if v:
        return v
    try:
        from userbot.config import Var
        return getattr(Var, key, default)
    except Exception:
        return default

_DB_URL = _env("DATABASE_URL")
_DB_NAME = _env("DATABASE_NAME", "Moon_Userbot")

_mongo = None
_col = None

if _DB_URL:
    try:
        _mongo = pymongo.MongoClient(_DB_URL, serverSelectionTimeoutMS=5000)
        _col = _mongo[_DB_NAME]["custom_modules"]
        _col.create_index("name", unique=True)
        logger.info("ModuleManager connected to MongoDB")
    except Exception as e:
        logger.warning("MongoDB connect failed: %s", e)

# ═══════════════════════════════════════════════════════════════
#  STATE & CONSTANTS
# ═══════════════════════════════════════════════════════════════
_loaded = {}

# Third-party packages that must NEVER be uninstalled
CORE_PACKAGES = {
    "pyrofork", "kurigram", "pyrogram", "telethon", "tgcrypto",
    "pymongo", "psutil", "pillow", "dnspython", "environs",
    "dulwich", "aiohttp", "aiofiles", "bottle", "humanize",
    "uvloop", "yt-dlp", "bgutil-ytdlp-pot-provider",
    "requests", "httpx", "urllib3", "certifi",
}

# Mapping: import name -> pip package name (for cases where they differ)
IMPORT_TO_PIP = {
    "PIL": "Pillow",
    "bs4": "beautifulsoup4",
    "cv2": "opencv-python",
    "yaml": "PyYAML",
    "sklearn": "scikit-learn",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "git": "GitPython",
    "jwt": "PyJWT",
    "magic": "python-magic",
    "serial": "pyserial",
    "lxml": "lxml",
    "numpy": "numpy",
    "pandas": "pandas",
    "telethon": "Telethon",
}


# ═══════════════════════════════════════════════════════════════
#  BEAUTIFUL OUTPUT HELPERS
# ═══════════════════════════════════════════════════════════════
LINE = "━━━━━━━━━━━━━━━━━━━━━━"

def _box(title: str, body: str, icon: str = "📦") -> str:
    return f"{icon} <b>{title}</b>\n{LINE}\n{body}\n{LINE}"

def _line(icon: str, label: str, value: str = "") -> str:
    if value:
        return f"{icon}  <b>{label}</b>  ➜  <code>{value}</code>"
    return f"{icon}  <b>{label}</b>"

def _progress(step: int, total: int, label: str) -> str:
    filled = "●" * step
    empty = "○" * (total - step)
    return f"<code>[{filled}{empty}]</code>  <b>{label}</b>  <i>({step}/{total})</i>"


# ═══════════════════════════════════════════════════════════════
#  UTILITIES
# ═══════════════════════════════════════════════════════════════
def _sanitize(name: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip()).lower()
    if not name:
        name = "module"
    if name[0].isdigit():
        name = "m_" + name
    return name

def _unique_name(base: str) -> str:
    base = _sanitize(base)
    if _col is None:
        names = set(_loaded.keys())
    else:
        names = {d["name"] for d in _col.find({}, {"name": 1})}
    if base not in names:
        return base
    i = 1
    while f"{base}_{i}" in names:
        i += 1
    return f"{base}_{i}"

def _get_client() -> Client:
    for mod_name in ("main", "userbot", "__main__"):
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        for attr in ("app", "bot", "client", "userbot"):
            obj = getattr(mod, attr, None)
            if isinstance(obj, Client):
                return obj
    raise RuntimeError("Cannot locate running Client instance")

def _pkg_name(spec: str) -> str:
    return re.split(r"[=<>!~\[]", spec.strip())[0].strip().lower()

def _pip_install(packages) -> tuple:
    if not packages:
        return True, ""
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--quiet", *packages],
            capture_output=True, text=True, timeout=300,
        )
        return r.returncode == 0, (r.stdout + r.stderr)[-800:]
    except subprocess.TimeoutExpired:
        return False, "pip install timed out"
    except Exception as e:
        return False, str(e)

def _pip_uninstall(packages) -> tuple:
    if not packages:
        return True, ""
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pip", "uninstall", "-y", "--quiet", *packages],
            capture_output=True, text=True, timeout=180,
        )
        return r.returncode == 0, (r.stdout + r.stderr)[-800:]
    except subprocess.TimeoutExpired:
        return False, "pip uninstall timed out"
    except Exception as e:
        return False, str(e)

def _get_base_requirements() -> set:
    base = {p.lower() for p in CORE_PACKAGES}
    try:
        with open("requirements.txt", "r") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                base.add(_pkg_name(line))
    except Exception:
        pass
    return base

def _get_other_requirements(exclude_name: str) -> set:
    reqs = set()
    if _col is not None:
        for doc in _col.find({"name": {"$ne": exclude_name}}, {"installed_packages": 1}):
            for pkg in (doc.get("installed_packages") or []):
                reqs.add(_pkg_name(pkg))
    return reqs


# ═══════════════════════════════════════════════════════════════
#  AUTO IMPORT SCANNER
# ═══════════════════════════════════════════════════════════════
def _scan_imports(source: str) -> set:
    """
    Scan a .py source and return a set of top-level import names.
    Uses AST for accuracy; falls back to regex on syntax errors.
    """
    imports = set()
    try:
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.level == 0:
                    imports.add(node.module.split(".")[0])
    except SyntaxError:
        # Fallback: simple regex scan
        for m in re.finditer(r"^\s*(?:from|import)\s+([a-zA-Z_][\w]*)", source, re.MULTILINE):
            imports.add(m.group(1))
    except Exception as e:
        logger.warning("AST parse failed: %s", e)
    return imports

def _is_stdlib(name: str) -> bool:
    """Check if name is part of Python stdlib."""
    stdlib = getattr(sys, "stdlib_module_names", None)
    if stdlib is not None:
        return name in stdlib
    # Fallback for older Python
    return name in sys.builtin_module_names

def _is_installed(name: str) -> bool:
    """Check if a module can be imported (i.e., already installed)."""
    try:
        importlib.util.find_spec(name)
        return True
    except (ImportError, ValueError):
        return False

def _find_missing_packages(source: str) -> list:
    """
    Return a list of pip-installable package names that the source needs
    but which are not currently installed.

    Excludes:
      - Python stdlib
      - Relative imports
      - Modules already installed
    """
    imports = _scan_imports(source)
    missing = []
    for name in imports:
        if not name or name.startswith("_"):
            continue
        if _is_stdlib(name):
            continue
        if _is_installed(name):
            continue
        # Translate import name to pip package name if known
        pip_pkg = IMPORT_TO_PIP.get(name, name)
        if pip_pkg not in missing:
            missing.append(pip_pkg)
    return missing


# ═══════════════════════════════════════════════════════════════
#  HANDLER REGISTRATION (Kurigram)
# ═══════════════════════════════════════════════════════════════
def _snapshot_handlers() -> set:
    snap = set()
    if hasattr(Client, "__handlers__"):
        for group, items in Client.__handlers__.items():
            for h in items:
                snap.add((id(h), group))
    return snap

def _find_handler(hid: int, group: int):
    if hasattr(Client, "__handlers__"):
        for h in Client.__handlers__.get(group, []):
            if id(h) == hid:
                return h
    return None

def _exec_source(name: str, source: str):
    mod_name = f"custom_mod_{name}_{int(datetime.now().timestamp())}"
    spec = importlib.util.spec_from_loader(mod_name, loader=None)
    module = importlib.util.module_from_spec(spec)
    module.__file__ = f"<custom:{name}>"
    module.__name__ = mod_name
    sys.modules[mod_name] = module
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return module

def _merge_help(module) -> set:
    keys = set()
    h = getattr(module, "modules_help", None)
    if isinstance(h, dict):
        for k, v in h.items():
            modules_help[k] = v
            keys.add(k)
    return keys

async def _load_module(name: str, source: str):
    client = _get_client()
    before = _snapshot_handlers()
    module = _exec_source(name, source)
    help_keys = _merge_help(module)
    after = _snapshot_handlers()
    new_handlers = after - before

    registered = []
    for hid, group in new_handlers:
        handler = _find_handler(hid, group)
        if handler is None:
            continue
        try:
            client.add_handler(handler, group)
            registered.append((handler, group))
        except Exception as e:
            logger.warning("add_handler %s: %s", name, e)

    _loaded[name] = {"handlers": registered, "help_keys": help_keys}
    return module, registered

def _unload_module(name: str) -> bool:
    entry = _loaded.pop(name, None)
    if not entry:
        return False
    client = _get_client()
    for h, g in entry["handlers"]:
        try:
            client.remove_handler(h, g)
        except Exception:
            pass
    for k in entry["help_keys"]:
        modules_help.pop(k, None)
    return True

def _delete_module_data(name: str) -> list:
    deleted = []
    candidates = [
        f"data/{name}", f"data/{name}.db", f"data/{name}.sqlite3",
        f"data/{name}.json", f"data/{name}.txt",
        f"{name}.db", f"{name}.sqlite3", f"{name}.session",
    ]
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
            deleted.append(path)
        except Exception as e:
            logger.warning("delete %s: %s", path, e)
    return deleted


# ═══════════════════════════════════════════════════════════════
#  COMMANDS
# ═══════════════════════════════════════════════════════════════
@Client.on_message(filters.command("install", prefix) & filters.me)
async def install_cmd(client: Client, message: Message):
    reply = message.reply_to_message
    if not reply or not reply.document:
        await message.edit(_box("Install — Usage",
            _line("❌", "Reply to a <code>.py</code> file"), "🚫"))
        return

    fname = (reply.document.file_name or "").lower()
    if not fname.endswith(".py"):
        await message.edit(_box("Install — Invalid File",
            _line("❌", "File must end with <code>.py</code>"), "🚫"))
        return

    # STEP 1 — Download
    await message.edit(_progress(1, 5, "Downloading file"))
    try:
        bio = await reply.download(in_memory=True)
        source = bio.getvalue().decode("utf-8", errors="ignore")
    except Exception as e:
        await message.edit(_box("Install — Failed",
            _line("❌", "Download error", str(e)[:80]), "🚫"))
        return

    if not source.strip():
        await message.edit(_box("Install — Failed",
            _line("❌", "File is empty"), "🚫"))
        return

    # STEP 2 — Auto-scan imports
    await message.edit(_progress(2, 5, "Scanning imports"))
    missing = _find_missing_packages(source)
    name = _unique_name(fname[:-3])

    # STEP 3 — Install missing packages
    installed_pkgs = []
    if missing:
        await message.edit(_progress(3, 5, f"Installing {len(missing)} missing package(s)"))
        ok, out = await asyncio.to_thread(_pip_install, missing)
        if ok:
            installed_pkgs = missing
            pip_status = _line("✅", f"Auto-installed <b>{len(missing)}</b> package(s)",
                               ", ".join(missing)[:70])
        else:
            pip_status = _line("⚠️", "Partial install", out[:70])
    else:
        await message.edit(_progress(3, 5, "No new packages needed"))
        pip_status = _line("✅", "All imports already available")

    # STEP 4 — Save to DB
    if _col is None:
        await message.edit(_box("Install — Failed",
            _line("❌", "MongoDB not configured", "DATABASE_URL missing"), "🚫"))
        return

    await message.edit(_progress(4, 5, "Saving to database"))
    try:
        _col.insert_one({
            "name": name,
            "source": source,
            "file_name": fname,
            "installed_packages": installed_pkgs,
            "installed_at": datetime.utcnow(),
        })
    except Exception as e:
        await message.edit(_box("Install — Failed",
            _line("❌", "DB save error", str(e)[:80]), "🚫"))
        return

    # STEP 5 — Load module
    await message.edit(_progress(5, 5, "Loading module into bot"))
    try:
        _, handlers = await _load_module(name, source)
        body = "\n".join([
            _line("📄", "Module", name),
            _line("⚙️", "Handlers registered", str(len(handlers))),
            pip_status,
        ])
        await message.edit(_box("Installed Successfully", body, "🎉"))
    except Exception as e:
        body = "\n".join([
            _line("📄", "Module", name),
            _line("⚠️", "Saved but load failed", str(e)[:80]),
            _line("💡", "Try", f".load {name}"),
        ])
        await message.edit(_box("Installed with Warning", body, "⚠️"))


@Client.on_message(filters.command("uninstall", prefix) & filters.me)
async def uninstall_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Uninstall — Usage",
            _line("❌", "Syntax", ".uninstall <name>"), "🗑"))
        return

    if _col is None:
        await message.edit(_box("Uninstall — Failed",
            _line("❌", "MongoDB not configured"), "🚫"))
        return

    name = _sanitize(message.command[1])
    doc = _col.find_one({"name": name})
    if not doc:
        await message.edit(_box("Uninstall — Not Found",
            _line("❌", "Module", name), "🚫"))
        return

    # Compute packages to remove (auto-installed ones only)
    auto_pkgs = doc.get("installed_packages") or []
    base = _get_base_requirements()
    other = _get_other_requirements(name)

    to_remove = []
    skipped = []
    for pkg in auto_pkgs:
        p = _pkg_name(pkg)
        if p in base or p in other:
            skipped.append(p)
        else:
            to_remove.append(p)

    # STEP 1 — Unload handlers
    await message.edit(_progress(1, 5, "Removing handlers"))
    was_loaded = _unload_module(name)

    # STEP 2 — Uninstall auto-installed packages
    if to_remove:
        await message.edit(_progress(2, 5, f"Removing {len(to_remove)} package(s)"))
        ok, out = await asyncio.to_thread(_pip_uninstall, to_remove)
        pip_status = _line("✅" if ok else "⚠️",
            f"Removed {len(to_remove)} package(s)",
            ", ".join(to_remove)[:70])
    else:
        pip_status = _line("⚪", "No auto-installed packages to remove")

    # STEP 3 — Delete DB entry
    await message.edit(_progress(3, 5, "Removing from database"))
    _col.delete_one({"name": name})

    # STEP 4 — Delete data files
    await message.edit(_progress(4, 5, "Cleaning module data"))
    deleted = _delete_module_data(name)
    if deleted:
        data_status = _line("✅", f"Deleted {len(deleted)} data file(s)",
                            ", ".join(os.path.basename(d) for d in deleted)[:70])
    else:
        data_status = _line("⚪", "No data files found")

    # STEP 5 — Final summary
    await message.edit(_progress(5, 5, "Finalizing"))
    body_lines = [
        _line("📄", "Module", name),
        _line("⚙️", "Handlers", "removed" if was_loaded else "was not loaded"),
        _line("🗄️", "Database", "deleted"),
        pip_status,
        data_status,
    ]
    if skipped:
        body_lines.append(_line("🛡️", "Protected (in use elsewhere)",
                                ", ".join(skipped)[:70]))

    await message.edit(_box("Uninstalled Successfully", "\n".join(body_lines), "🗑️"))


@Client.on_message(filters.command("load", prefix) & filters.me)
async def load_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Load — Usage",
            _line("❌", "Syntax", ".load <name>"), "📂"))
        return

    name = _sanitize(message.command[1])
    if name in _loaded:
        await message.edit(_box("Load — Already Loaded",
            _line("⚠️", "Module", name), "⚠️"))
        return
    if _col is None:
        await message.edit(_box("Load — Failed",
            _line("❌", "MongoDB not configured"), "🚫"))
        return

    doc = _col.find_one({"name": name})
    if not doc:
        await message.edit(_box("Load — Not Found",
            _line("❌", "Module", name), "🚫"))
        return

    await message.edit(_progress(1, 2, "Fetching from database"))
    await asyncio.sleep(0.3)

    await message.edit(_progress(2, 2, "Loading module"))
    try:
        _, handlers = await _load_module(name, doc["source"])
        body = "\n".join([
            _line("📄", "Module", name),
            _line("⚙️", "Handlers", str(len(handlers))),
        ])
        await message.edit(_box("Loaded Successfully", body, "✅"))
    except Exception as e:
        await message.edit(_box("Load — Failed",
            _line("❌", "Error", str(e)[:80]), "🚫"))


@Client.on_message(filters.command("unload", prefix) & filters.me)
async def unload_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Unload — Usage",
            _line("❌", "Syntax", ".unload <name>"), "📤"))
        return

    name = _sanitize(message.command[1])
    ok = _unload_module(name)
    if ok:
        body = "\n".join([
            _line("📄", "Module", name),
            _line("⚙️", "Handlers", "removed"),
            _line("💡", "Note", "Still saved in database"),
        ])
        await message.edit(_box("Unloaded Successfully", body, "📤"))
    else:
        await message.edit(_box("Unload — Not Loaded",
            _line("❌", "Module", name), "🚫"))


@Client.on_message(filters.command("modlist", prefix) & filters.me)
async def modlist_cmd(client: Client, message: Message):
    if _col is None:
        await message.edit(_box("Modlist — Failed",
            _line("❌", "MongoDB not configured"), "🚫"))
        return

    docs = list(_col.find({}, {"name": 1, "installed_packages": 1}))
    if not docs:
        await message.edit(_box("Modlist",
            _line("📭", "No custom modules installed"), "📋"))
        return

    lines = []
    for d in docs:
        n = d["name"]
        icon = "🟢" if n in _loaded else "⚪"
        pkgs = len(d.get("installed_packages") or [])
        badge = f" · 📦 {pkgs}" if pkgs else ""
        lines.append(f"{icon}  <code>{n}</code>{badge}")

    await message.edit(_box(f"Custom Modules ({len(docs)})", "\n".join(lines), "📋"))


@Client.on_message(filters.command("modinfo", prefix) & filters.me)
async def modinfo_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Modinfo — Usage",
            _line("❌", "Syntax", ".modinfo <name>"), "ℹ️"))
        return

    name = _sanitize(message.command[1])
    if _col is None:
        await message.edit(_box("Modinfo — Failed",
            _line("❌", "MongoDB not configured"), "🚫"))
        return

    doc = _col.find_one({"name": name})
    if not doc:
        await message.edit(_box("Modinfo — Not Found",
            _line("❌", "Module", name), "🚫"))
        return

    pkgs = doc.get("installed_packages") or []
    loaded = name in _loaded
    handlers_count = len(_loaded[name]["handlers"]) if loaded else 0
    size_kb = len(doc.get("source", "")) / 1024

    body_lines = [
        _line("📄", "Name", name),
        _line("📁", "File", doc.get("file_name", "?")),
        _line("🟢" if loaded else "⚪", "Status",
              "loaded" if loaded else "not loaded"),
        _line("⚙️", "Handlers", str(handlers_count)),
        _line("📏", "Size", f"{size_kb:.1f} KB"),
    ]
    if pkgs:
        body_lines.append(_line("📦", "Auto-installed packages", str(len(pkgs))))
        body_lines.append(f"      <code>{', '.join(pkgs)[:100]}</code>")
    else:
        body_lines.append(_line("📦", "Auto-installed packages", "none"))

    installed = doc.get("installed_at")
    if installed:
        body_lines.append(_line("🕒", "Installed",
                                installed.strftime("%Y-%m-%d %H:%M")))

    await message.edit(_box("Module Info", "\n".join(body_lines), "ℹ️"))


@Client.on_message(filters.command("reinstall", prefix) & filters.me)
async def reinstall_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Reinstall — Usage",
            _line("❌", "Syntax", ".reinstall <name> (reply to new .py)"), "♻️"))
        return

    reply = message.reply_to_message
    if not reply or not reply.document:
        await message.edit(_box("Reinstall — Failed",
            _line("❌", "Reply to the new <code>.py</code> file"), "🚫"))
        return

    fname = (reply.document.file_name or "").lower()
    if not fname.endswith(".py"):
        await message.edit(_box("Reinstall — Failed",
            _line("❌", "File must end with <code>.py</code>"), "🚫"))
        return

    name = _sanitize(message.command[1])
    if _col is None:
        await message.edit(_box("Reinstall — Failed",
            _line("❌", "MongoDB not configured"), "🚫"))
        return

    old_doc = _col.find_one({"name": name})
    if not old_doc:
        await message.edit(_box("Reinstall — Not Found",
            _line("❌", "Module", name), "🚫"))
        return

    await message.edit(_progress(1, 4, "Downloading new version"))
    try:
        bio = await reply.download(in_memory=True)
        source = bio.getvalue().decode("utf-8", errors="ignore")
    except Exception as e:
        await message.edit(_box("Reinstall — Failed",
            _line("❌", "Download error", str(e)[:80]), "🚫"))
        return

    await message.edit(_progress(2, 4, "Unloading old version"))
    _unload_module(name)

    # Auto-detect missing imports
    missing = _find_missing_packages(source)
    all_pkgs = set(old_doc.get("installed_packages") or []) | set(missing)

    pip_line = _line("⚪", "No new packages needed")
    if missing:
        await message.edit(_progress(3, 4, f"Installing {len(missing)} package(s)"))
        ok, out = await asyncio.to_thread(_pip_install, missing)
        pip_line = _line("✅" if ok else "⚠️",
            f"Installed {len(missing)} new package(s)",
            ", ".join(missing)[:70])

    _col.update_one(
        {"name": name},
        {"$set": {
            "source": source,
            "installed_packages": list(all_pkgs),
            "installed_at": datetime.utcnow(),
        }},
    )

    await message.edit(_progress(4, 4, "Loading new version"))
    try:
        _, handlers = await _load_module(name, source)
        body = "\n".join([
            _line("📄", "Module", name),
            _line("⚙️", "Handlers", str(len(handlers))),
            pip_line,
        ])
        await message.edit(_box("Reinstalled Successfully", body, "♻️"))
    except Exception as e:
        await message.edit(_box("Reinstall — Load Failed",
            _line("❌", "Error", str(e)[:80]), "🚫"))


@Client.on_message(filters.command("cleanmoddata", prefix) & filters.me)
async def cleanmoddata_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("CleanModData — Usage",
            _line("❌", "Syntax", ".cleanmoddata <name>"), "🧹"))
        return

    name = _sanitize(message.command[1])
    deleted = _delete_module_data(name)
    if deleted:
        files_str = "\n".join(f"  • <code>{p}</code>" for p in deleted)
        body = "\n".join([
            _line("📄", "Module", name),
            _line("🧹", "Deleted files", str(len(deleted))),
            files_str,
        ])
        await message.edit(_box("Data Cleaned", body, "🧹"))
    else:
        await message.edit(_box("CleanModData",
            _line("📭", "No data files found for", name), "📋"))


# ═══════════════════════════════════════════════════════════════
#  STARTUP LOADER
# ═══════════════════════════════════════════════════════════════
async def _startup_load():
    await asyncio.sleep(6)
    if _col is None:
        logger.warning("No MongoDB; skipping auto-load")
        return
    docs = list(_col.find({}))
    for d in docs:
        n = d.get("name")
        s = d.get("source")
        if not n or not s or n in _loaded:
            continue
        # Auto-install missing imports if any
        try:
            missing = _find_missing_packages(s)
            if missing:
                await asyncio.to_thread(_pip_install, missing)
        except Exception:
            pass
        try:
            await _load_module(n, s)
            logger.info("Auto-loaded: %s", n)
        except Exception as e:
            logger.warning("Auto-load %s failed: %s", n, e)


try:
    asyncio.get_event_loop().create_task(_startup_load())
except RuntimeError:
    pass


# ═══════════════════════════════════════════════════════════════
#  HELP
# ═══════════════════════════════════════════════════════════════
modules_help["modmanager"] = {
    "install": "reply to .py file to install (auto-detects imports)",
    "uninstall <name>": "full removal (handlers + DB + data + pip)",
    "load <name>": "load module from database",
    "unload <name>": "unload but keep in database",
    "modlist": "list all custom modules",
    "modinfo <name>": "show module details",
    "reinstall <name>": "reply to new .py to update module",
    "cleanmoddata <name>": "delete module data files only",
}

logger.info("ModuleManager v4.0 loaded")
