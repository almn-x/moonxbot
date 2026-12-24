# modules/modmanager.py
"""
Moon-Userbot Module Manager v3.0
================================
Aesthetic, clean, and complete module installer.

• Requirements declared INSIDE the .py file (__requirements__ = [...])
• Beautiful, step-by-step progress output
• Complete uninstall: handlers + DB + data + pip packages
• MongoDB persistence (survives Render redeploys)
• Kurigram/Pyrogram compatible
"""
import asyncio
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

# Packages that are NEVER uninstalled
CORE_PACKAGES = {
    "pyrofork", "kurigram", "pyrogram", "telethon", "tgcrypto",
    "pymongo", "psutil", "pillow", "dnspython", "environs",
    "dulwich", "aiohttp", "aiofiles", "bottle", "humanize",
    "uvloop", "yt-dlp", "bgutil-ytdlp-pot-provider",
    "requests", "httpx", "urllib3", "certifi",
}


# ═══════════════════════════════════════════════════════════════
#  BEAUTIFUL OUTPUT HELPERS
# ═══════════════════════════════════════════════════════════════
LINE = "━━━━━━━━━━━━━━━━━━━━━━"

def _box(title: str, body: str, icon: str = "📦") -> str:
    """Wrap content in an aesthetic box."""
    return (
        f"{icon} <b>{title}</b>\n"
        f"{LINE}\n"
        f"{body}\n"
        f"{LINE}"
    )


def _status_line(icon: str, label: str, value: str = "") -> str:
    if value:
        return f"{icon}  <b>{label}</b>  ➜  <code>{value}</code>"
    return f"{icon}  <b>{label}</b>"


def _progress(step: int, total: int, label: str) -> str:
    """Render a step-based progress bar."""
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
        for doc in _col.find({"name": {"$ne": exclude_name}}, {"requirements": 1}):
            for pkg in (doc.get("requirements") or []):
                reqs.add(_pkg_name(pkg))
    return reqs


def _extract_requirements(source: str) -> list:
    """
    Extract requirements ONLY from the .py file itself.
    Looks for: __requirements__ = ["pkg1", "pkg2==1.0"]
    """
    try:
        m = re.search(r'__requirements__\s*=\s*\[([^\]]*)\]', source, re.DOTALL)
        if not m:
            return []
        return [p.strip() for p in re.findall(r'["\']([^"\']+)["\']', m.group(1)) if p.strip()]
    except Exception:
        return []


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
        await message.edit(_box(
            "Install — Usage",
            _status_line("❌", "Reply to a <code>.py</code> file"),
            "🚫",
        ))
        return

    fname = (reply.document.file_name or "").lower()
    if not fname.endswith(".py"):
        await message.edit(_box(
            "Install — Invalid File",
            _status_line("❌", "File must end with <code>.py</code>"),
            "🚫",
        ))
        return

    # STEP 1 — Download
    await message.edit(_progress(1, 5, "Downloading file"))
    try:
        bio = await reply.download(in_memory=True)
        source = bio.getvalue().decode("utf-8", errors="ignore")
    except Exception as e:
        await message.edit(_box("Install — Failed",
            _status_line("❌", "Download error", str(e)[:80]), "🚫"))
        return

    if not source.strip():
        await message.edit(_box("Install — Failed",
            _status_line("❌", "File is empty"), "🚫"))
        return

    # STEP 2 — Parse requirements from the .py file
    await message.edit(_progress(2, 5, "Parsing module metadata"))
    requirements = _extract_requirements(source)
    name = _unique_name(fname[:-3])

    # STEP 3 — Install requirements
    req_status = _status_line("⚪", "No requirements declared")
    if requirements:
        await message.edit(_progress(3, 5, f"Installing {len(requirements)} pip package(s)"))
        ok, out = await asyncio.to_thread(_pip_install, requirements)
        if ok:
            req_status = _status_line("✅", f"Installed <b>{len(requirements)}</b> package(s)",
                                      ", ".join(requirements)[:60])
        else:
            req_status = _status_line("⚠️", "Partial install", out[:60])

    # STEP 4 — Save to DB
    if _col is None:
        await message.edit(_box("Install — Failed",
            _status_line("❌", "MongoDB not configured", "DATABASE_URL missing"), "🚫"))
        return

    await message.edit(_progress(4, 5, "Saving to database"))
    try:
        _col.insert_one({
            "name": name,
            "source": source,
            "file_name": fname,
            "requirements": requirements,
            "installed_at": datetime.utcnow(),
        })
    except Exception as e:
        await message.edit(_box("Install — Failed",
            _status_line("❌", "DB save error", str(e)[:80]), "🚫"))
        return

    # STEP 5 — Load module
    await message.edit(_progress(5, 5, "Loading module into bot"))
    try:
        _, handlers = await _load_module(name, source)
        body = "\n".join([
            _status_line("📄", "Module", name),
            _status_line("⚙️", "Handlers registered", str(len(handlers))),
            req_status,
        ])
        await message.edit(_box("Installed Successfully", body, "🎉"))
    except Exception as e:
        body = "\n".join([
            _status_line("📄", "Module", name),
            _status_line("⚠️", "Saved but load failed", str(e)[:80]),
            _status_line("💡", "Try", f".load {name}"),
        ])
        await message.edit(_box("Installed with Warning", body, "⚠️"))


@Client.on_message(filters.command("uninstall", prefix) & filters.me)
async def uninstall_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Uninstall — Usage",
            _status_line("❌", "Syntax", ".uninstall <name>"), "🗑"))
        return

    if _col is None:
        await message.edit(_box("Uninstall — Failed",
            _status_line("❌", "MongoDB not configured"), "🚫"))
        return

    name = _sanitize(message.command[1])
    doc = _col.find_one({"name": name})
    if not doc:
        await message.edit(_box("Uninstall — Not Found",
            _status_line("❌", "Module", name), "🚫"))
        return

    reqs = doc.get("requirements") or []
    base = _get_base_requirements()
    other = _get_other_requirements(name)

    to_uninstall = []
    skipped = []
    for pkg in reqs:
        p = _pkg_name(pkg)
        if p in base or p in other:
            skipped.append(p)
        else:
            to_uninstall.append(p)

    # STEP 1 — Unload handlers
    await message.edit(_progress(1, 5, "Removing handlers"))
    was_loaded = _unload_module(name)

    # STEP 2 — Uninstall pip packages
    if to_uninstall:
        await message.edit(_progress(2, 5, f"Removing {len(to_uninstall)} pip package(s)"))
        ok, out = await asyncio.to_thread(_pip_uninstall, to_uninstall)
        pip_status = _status_line("✅" if ok else "⚠️",
            f"Removed {len(to_uninstall)} package(s)",
            ", ".join(to_uninstall)[:60])
    else:
        pip_status = _status_line("⚪", "No pip packages to remove")

    # STEP 3 — Delete DB entry
    await message.edit(_progress(3, 5, "Removing from database"))
    _col.delete_one({"name": name})

    # STEP 4 — Delete data files
    await message.edit(_progress(4, 5, "Cleaning module data"))
    deleted = _delete_module_data(name)
    if deleted:
        data_status = _status_line("✅", f"Deleted {len(deleted)} data file(s)",
                                   ", ".join(os.path.basename(d) for d in deleted)[:60])
    else:
        data_status = _status_line("⚪", "No data files found")

    # STEP 5 — Final summary
    await message.edit(_progress(5, 5, "Finalizing"))
    body_lines = [
        _status_line("📄", "Module", name),
        _status_line("⚙️", "Handlers", "removed" if was_loaded else "was not loaded"),
        _status_line("🗄️", "Database", "deleted"),
        pip_status,
        data_status,
    ]
    if skipped:
        body_lines.append(_status_line("🛡️", "Protected packages (kept)",
                                       ", ".join(skipped)[:60]))

    await message.edit(_box("Uninstalled Successfully", "\n".join(body_lines), "🗑️"))


@Client.on_message(filters.command("load", prefix) & filters.me)
async def load_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Load — Usage",
            _status_line("❌", "Syntax", ".load <name>"), "📂"))
        return

    name = _sanitize(message.command[1])
    if name in _loaded:
        await message.edit(_box("Load — Already Loaded",
            _status_line("⚠️", "Module", name), "⚠️"))
        return
    if _col is None:
        await message.edit(_box("Load — Failed",
            _status_line("❌", "MongoDB not configured"), "🚫"))
        return

    doc = _col.find_one({"name": name})
    if not doc:
        await message.edit(_box("Load — Not Found",
            _status_line("❌", "Module", name), "🚫"))
        return

    await message.edit(_progress(1, 2, "Fetching from database"))
    await asyncio.sleep(0.3)

    await message.edit(_progress(2, 2, "Loading module"))
    try:
        _, handlers = await _load_module(name, doc["source"])
        body = "\n".join([
            _status_line("📄", "Module", name),
            _status_line("⚙️", "Handlers", str(len(handlers))),
        ])
        await message.edit(_box("Loaded Successfully", body, "✅"))
    except Exception as e:
        await message.edit(_box("Load — Failed",
            _status_line("❌", "Error", str(e)[:80]), "🚫"))


@Client.on_message(filters.command("unload", prefix) & filters.me)
async def unload_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Unload — Usage",
            _status_line("❌", "Syntax", ".unload <name>"), "📤"))
        return

    name = _sanitize(message.command[1])
    ok = _unload_module(name)
    if ok:
        body = "\n".join([
            _status_line("📄", "Module", name),
            _status_line("⚙️", "Handlers", "removed"),
            _status_line("💡", "Note", "Still saved in database"),
        ])
        await message.edit(_box("Unloaded Successfully", body, "📤"))
    else:
        await message.edit(_box("Unload — Not Loaded",
            _status_line("❌", "Module", name), "🚫"))


@Client.on_message(filters.command("modlist", prefix) & filters.me)
async def modlist_cmd(client: Client, message: Message):
    if _col is None:
        await message.edit(_box("Modlist — Failed",
            _status_line("❌", "MongoDB not configured"), "🚫"))
        return

    docs = list(_col.find({}, {"name": 1, "requirements": 1}))
    if not docs:
        await message.edit(_box("Modlist",
            _status_line("📭", "No custom modules installed"), "📋"))
        return

    lines = [f"{LINE}"]
    for i, d in enumerate(docs, 1):
        n = d["name"]
        loaded_icon = "🟢" if n in _loaded else "⚪"
        req_count = len(d.get("requirements") or [])
        req_badge = f" · 📦 {req_count}" if req_count else ""
        lines.append(f"{loaded_icon}  <code>{n}</code>{req_badge}")
    lines.append(LINE)

    body = "\n".join(lines[1:-1])
    await message.edit(_box(f"Custom Modules ({len(docs)})", body, "📋"))


@Client.on_message(filters.command("modinfo", prefix) & filters.me)
async def modinfo_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Modinfo — Usage",
            _status_line("❌", "Syntax", ".modinfo <name>"), "ℹ️"))
        return

    name = _sanitize(message.command[1])
    if _col is None:
        await message.edit(_box("Modinfo — Failed",
            _status_line("❌", "MongoDB not configured"), "🚫"))
        return

    doc = _col.find_one({"name": name})
    if not doc:
        await message.edit(_box("Modinfo — Not Found",
            _status_line("❌", "Module", name), "🚫"))
        return

    reqs = doc.get("requirements") or []
    loaded = name in _loaded
    handlers_count = len(_loaded[name]["handlers"]) if loaded else 0
    size_kb = len(doc.get("source", "")) / 1024

    body_lines = [
        _status_line("📄", "Name", name),
        _status_line("📁", "File", doc.get("file_name", "?")),
        _status_line("🟢" if loaded else "⚪", "Status",
                     "loaded" if loaded else "not loaded"),
        _status_line("⚙️", "Handlers", str(handlers_count)),
        _status_line("📏", "Size", f"{size_kb:.1f} KB"),
    ]
    if reqs:
        body_lines.append(_status_line("📦", "Requirements", str(len(reqs))))
        body_lines.append(f"      <code>{', '.join(reqs)[:100]}</code>")
    else:
        body_lines.append(_status_line("📦", "Requirements", "none"))

    installed = doc.get("installed_at")
    if installed:
        body_lines.append(_status_line("🕒", "Installed",
                                       installed.strftime("%Y-%m-%d %H:%M")))

    await message.edit(_box("Module Info", "\n".join(body_lines), "ℹ️"))


@Client.on_message(filters.command("reinstall", prefix) & filters.me)
async def reinstall_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("Reinstall — Usage",
            _status_line("❌", "Syntax", ".reinstall <name> (reply to new .py)"), "♻️"))
        return

    reply = message.reply_to_message
    if not reply or not reply.document:
        await message.edit(_box("Reinstall — Failed",
            _status_line("❌", "Reply to the new <code>.py</code> file"), "🚫"))
        return

    fname = (reply.document.file_name or "").lower()
    if not fname.endswith(".py"):
        await message.edit(_box("Reinstall — Failed",
            _status_line("❌", "File must end with <code>.py</code>"), "🚫"))
        return

    name = _sanitize(message.command[1])
    if _col is None:
        await message.edit(_box("Reinstall — Failed",
            _status_line("❌", "MongoDB not configured"), "🚫"))
        return
    if not _col.find_one({"name": name}):
        await message.edit(_box("Reinstall — Not Found",
            _status_line("❌", "Module", name), "🚫"))
        return

    await message.edit(_progress(1, 4, "Downloading new version"))
    try:
        bio = await reply.download(in_memory=True)
        source = bio.getvalue().decode("utf-8", errors="ignore")
    except Exception as e:
        await message.edit(_box("Reinstall — Failed",
            _status_line("❌", "Download error", str(e)[:80]), "🚫"))
        return

    await message.edit(_progress(2, 4, "Unloading old version"))
    _unload_module(name)

    requirements = _extract_requirements(source)
    pip_line = _status_line("⚪", "No requirements declared")
    if requirements:
        await message.edit(_progress(3, 4, f"Installing {len(requirements)} package(s)"))
        ok, out = await asyncio.to_thread(_pip_install, requirements)
        pip_line = _status_line("✅" if ok else "⚠️",
            f"Pip packages ({len(requirements)})",
            ", ".join(requirements)[:60])

    _col.update_one(
        {"name": name},
        {"$set": {
            "source": source,
            "requirements": requirements,
            "installed_at": datetime.utcnow(),
        }},
    )

    await message.edit(_progress(4, 4, "Loading new version"))
    try:
        _, handlers = await _load_module(name, source)
        body = "\n".join([
            _status_line("📄", "Module", name),
            _status_line("⚙️", "Handlers", str(len(handlers))),
            pip_line,
        ])
        await message.edit(_box("Reinstalled Successfully", body, "♻️"))
    except Exception as e:
        await message.edit(_box("Reinstall — Load Failed",
            _status_line("❌", "Error", str(e)[:80]), "🚫"))


@Client.on_message(filters.command("cleanmoddata", prefix) & filters.me)
async def cleanmoddata_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit(_box("CleanModData — Usage",
            _status_line("❌", "Syntax", ".cleanmoddata <name>"), "🧹"))
        return

    name = _sanitize(message.command[1])
    deleted = _delete_module_data(name)
    if deleted:
        files_str = "\n".join(f"  • <code>{p}</code>" for p in deleted)
        body = "\n".join([
            _status_line("📄", "Module", name),
            _status_line("🧹", "Deleted files", str(len(deleted))),
            files_str,
        ])
        await message.edit(_box("Data Cleaned", body, "🧹"))
    else:
        await message.edit(_box("CleanModData",
            _status_line("📭", "No data files found for", name), "📋"))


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
        reqs = d.get("requirements") or []
        if reqs:
            try:
                await asyncio.to_thread(_pip_install, reqs)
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
    "install": "reply to .py file to install",
    "uninstall <name>": "full removal (handlers + DB + data + pip)",
    "load <name>": "load module from database",
    "unload <name>": "unload but keep in database",
    "modlist": "list all custom modules",
    "modinfo <name>": "show module details",
    "reinstall <name>": "reply to new .py to update module",
    "cleanmoddata <name>": "delete module data files only",
}

logger.info("ModuleManager v3.0 loaded")
