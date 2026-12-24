# modules/modmanager.py
"""
Moon-Userbot Module Manager (Kurigram-compatible)
================================================
Install .py modules directly from Telegram.
Persists to MongoDB so modules survive Render redeploys.
"""
import asyncio
import importlib.util
import logging
import os
import re
import sys
import types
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

# ============ CONFIG ============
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

# ============ STATE ============
_loaded = {}          # name -> {"handlers": [...], "help_keys": set()}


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
    """Find the running Client instance."""
    # Try common locations in Moon-Userbot
    for mod_name in ("main", "userbot", "__main__"):
        try:
            mod = sys.modules.get(mod_name)
            if mod is None:
                continue
            for attr in ("app", "bot", "client", "userbot"):
                obj = getattr(mod, attr, None)
                if isinstance(obj, Client):
                    return obj
        except Exception:
            continue
    raise RuntimeError("Cannot locate running Client instance")


def _exec_source(name: str, source: str):
    """Execute module source in a fresh namespace. Returns module object."""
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


def _register_module_handlers(module, name: str):
    """
    Register handlers from a module.
    Kurigram stores handlers in Client.__handlers__ class dict when decorators run.
    So after exec, we compare the class dict to find newly-added handlers
    and manually add them to the running client.
    """
    client = _get_client()

    # Snapshot all handlers before
    before = {}
    for group, items in client.dispatcher.groups.items():
        before[group] = list(items)

    # Also snapshot Client class-level handlers
    class_before = set()
    if hasattr(Client, "__handlers__"):
        for group, items in Client.__handlers__.items():
            for h in items:
                class_before.add(id(h))

    # Re-scan: any handler the module added at class level after our exec
    # We need to manually push them into the running client
    added = []
    if hasattr(Client, "__handlers__"):
        for group, items in Client.__handlers__.items():
            for h in items:
                if id(h) not in class_before:
                    try:
                        client.add_handler(h, group)
                        added.append((h, group))
                    except Exception as e:
                        logger.warning("add_handler %s: %s", name, e)

    # Also: module-level handler objects (rare, but possible)
    from pyrogram.handlers import MessageHandler
    for obj in module.__dict__.values():
        if isinstance(obj, MessageHandler):
            try:
                client.add_handler(obj, 0)
                added.append((obj, 0))
            except Exception:
                pass

    return added


def _merge_help(module):
    keys = set()
    h = getattr(module, "modules_help", None)
    if isinstance(h, dict):
        for k, v in h.items():
            modules_help[k] = v
            keys.add(k)
    return keys


async def _load_module(name: str, source: str):
    module = _exec_source(name, source)
    help_keys = _merge_help(module)
    handlers = _register_module_handlers(module, name)
    _loaded[name] = {"handlers": handlers, "help_keys": help_keys}
    return module, handlers


def _unload_module(name: str):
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


def _is_owner(client, message: Message) -> bool:
    if not message.from_user:
        return False
    try:
        me = client.me
        if me and message.from_user.id == me.id:
            return True
    except Exception:
        pass
    return False


# ============ COMMANDS ============
@Client.on_message(filters.command("install", prefix) & filters.me)
async def install_cmd(client: Client, message: Message):
    r = message.reply_to_message
    if not r or not r.document:
        await message.edit("❌ Reply to a `.py` file.")
        return
    fname = (r.document.file_name or "").lower()
    if not fname.endswith(".py"):
        await message.edit("❌ File must be `.py`.")
        return
    status = await message.edit("📥 Downloading...")
    try:
        bio = await r.download(in_memory=True)
        source = bio.getvalue().decode("utf-8", errors="ignore")
    except Exception as e:
        await status.edit(f"❌ Download: `{e}`")
        return
    if not source.strip():
        await status.edit("❌ Empty file.")
        return
    name = _unique_name(fname[:-3])
    if _col is not None:
        try:
            _col.insert_one({
                "name": name, "source": source,
                "file_name": fname,
                "installed_at": datetime.utcnow(),
            })
        except Exception as e:
            await status.edit(f"❌ DB save: `{e}`")
            return
    else:
        await status.edit("❌ MongoDB not configured (DATABASE_URL).")
        return
    try:
        await status.edit(f"⚙️ Loading `{name}`...")
        _, handlers = await _load_module(name, source)
        await status.edit(
            f"✅ Installed & loaded\n"
            f"• Name: `{name}`\n"
            f"• Handlers: `{len(handlers)}`"
        )
    except Exception as e:
        await status.edit(f"⚠️ Saved but load failed: `{e}`\nUse `.load {name}` later.")


@Client.on_message(filters.command("uninstall", prefix) & filters.me)
async def uninstall_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit("Usage: `.uninstall <name>`")
        return
    name = _sanitize(message.command[1])
    ok = _unload_module(name)
    if _col is not None:
        _col.delete_one({"name": name})
    await message.edit(f"✅ Removed `{name}`" if ok else f"❌ `{name}` not loaded")


@Client.on_message(filters.command("load", prefix) & filters.me)
async def load_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit("Usage: `.load <name>`")
        return
    name = _sanitize(message.command[1])
    if name in _loaded:
        await message.edit(f"⚠️ `{name}` already loaded.")
        return
    if _col is None:
        await message.edit("❌ MongoDB not configured.")
        return
    doc = _col.find_one({"name": name})
    if not doc:
        await message.edit(f"❌ `{name}` not in DB.")
        return
    status = await message.edit(f"⚙️ Loading `{name}`...")
    try:
        _, handlers = await _load_module(name, doc["source"])
        await status.edit(f"✅ Loaded `{name}` ({len(handlers)} handlers)")
    except Exception as e:
        await status.edit(f"❌ `{e}`")


@Client.on_message(filters.command("unload", prefix) & filters.me)
async def unload_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.edit("Usage: `.unload <name>`")
        return
    name = _sanitize(message.command[1])
    ok = _unload_module(name)
    await message.edit(f"✅ Unloaded `{name}`" if ok else f"❌ `{name}` not loaded")


@Client.on_message(filters.command("modlist", prefix) & filters.me)
async def modlist_cmd(client: Client, message: Message):
    if _col is None:
        await message.edit("❌ MongoDB not configured.")
        return
    docs = list(_col.find({}, {"name": 1}))
    if not docs:
        await message.edit("📋 No custom modules.")
        return
    lines = ["📋 **Custom Modules**\n"]
    for d in docs:
        n = d["name"]
        lines.append(f"• `{n}` — {'🟢 loaded' if n in _loaded else '⚪ not loaded'}")
    await message.edit("\n".join(lines))


# ============ STARTUP LOADER ============
async def _startup_load():
    """Load all MongoDB-saved modules shortly after bot starts."""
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
        try:
            await _load_module(n, s)
            logger.info("Auto-loaded: %s", n)
        except Exception as e:
            logger.warning("Auto-load %s failed: %s", n, e)


try:
    asyncio.get_event_loop().create_task(_startup_load())
except RuntimeError:
    pass


# ============ HELP ============
modules_help["modmanager"] = {
    "install": "reply to .py file to install",
    "uninstall <name>": "remove module + delete from DB",
    "load <name>": "load from DB",
    "unload <name>": "unload but keep in DB",
    "modlist": "list custom modules",
}

logger.info("ModuleManager loaded")
