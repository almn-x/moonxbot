# modules/modmanager.py
"""
Moon-Userbot Module Manager v1.0
=================================
Dynamic install / uninstall / load / unload of custom modules.

Storage: MongoDB Atlas (because Render free tier has no persistent disk).
Commands:
  .install (reply to .py file)  -> save to DB + load
  .uninstall <name>             -> unload + delete from DB
  .load <name>                  -> load a saved module from DB
  .unload <name>                -> unload but keep in DB
  .modlist                      -> list installed/loaded modules
  .reloadmod <name>             -> reload a module (unload + load)

Duplicate names: if "foo" exists, new install becomes "foo_1", "foo_2", etc.
"""

import asyncio
import importlib.util
import inspect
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
        prefix = "."
        modules_help = {}

logger = logging.getLogger("modmanager")

# ═══════════════════════════════════════════════════════════════
# MongoDB setup
# ═══════════════════════════════════════════════════════════════
def _get_config_value(key, default=None):
    """Read config from env or Moon-Userbot config."""
    val = os.getenv(key)
    if val:
        return val
    try:
        from userbot.config import Var
        return getattr(Var, key, default)
    except Exception:
        pass
    try:
        from utils.config import Config
        return getattr(Config, key, default)
    except Exception:
        pass
    return default


_DB_URL = _get_config_value("DATABASE_URL")
_DB_NAME = _get_config_value("DATABASE_NAME", "Moon_Userbot")

_mongo_client = None
_modules_col = None

if _DB_URL:
    try:
        _mongo_client = pymongo.MongoClient(_DB_URL, serverSelectionTimeoutMS=5000)
        _db = _mongo_client[_DB_NAME]
        _modules_col = _db["custom_modules"]
        _modules_col.create_index("name", unique=True)
        logger.info("ModuleManager connected to MongoDB")
    except Exception as e:
        logger.warning("MongoDB connect failed: %s", e)

# ═══════════════════════════════════════════════════════════════
# State
# ═══════════════════════════════════════════════════════════════
# name -> {"module": module_obj, "handlers": [(handler, group), ...], "help_keys": set()}
_loaded = {}


# ═══════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════
def _sanitize_name(name: str) -> str:
    """Allow only letters, digits, underscore."""
    name = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip())
    if not name:
        name = "module"
    if name[0].isdigit():
        name = "m_" + name
    return name.lower()


def _unique_name(base: str) -> str:
    """If name exists in DB, append _1, _2, ..."""
    base = _sanitize_name(base)
    if _modules_col is None:
        # fallback: local check
        names = set(_loaded.keys())
    else:
        names = {d["name"] for d in _modules_col.find({}, {"name": 1})}

    if base not in names:
        return base
    i = 1
    while f"{base}_{i}" in names:
        i += 1
    return f"{base}_{i}"


async def _is_sudo(client, message):
    """Check if sender is owner or sudo."""
    if not message.from_user:
        return False
    uid = message.from_user.id
    try:
        me = await client.get_me()
        if uid == me.id:
            return True
    except Exception:
        pass
    try:
        from userbot import SUDO_USERS
        sudos = SUDO_USERS
        if isinstance(sudos, str):
            sudos = [int(x) for x in sudos.split() if x.strip().isdigit()]
        else:
            sudos = [int(x) for x in sudos]
        return uid in sudos
    except Exception:
        pass
    return False


# ═══════════════════════════════════════════════════════════════
# Module loading
# ═══════════════════════════════════════════════════════════════
def _exec_module_source(name: str, source: str):
    """Execute source code and return module object."""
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


def _collect_handlers(module):
    """
    Find handler references in a module.
    Supports:
      - functions decorated with @Client.on_message (have .handlers attr)
      - explicit `__handlers__` list of (handler, group) tuples
      - MessageHandler objects defined at module level
    """
    found = []

    # 1) explicit list
    if hasattr(module, "__handlers__") and isinstance(module.__handlers__, list):
        for item in module.__handlers__:
            if isinstance(item, tuple) and len(item) == 2:
                found.append(item)

    # 2) decorated functions
    for obj in module.__dict__.values():
        handlers = getattr(obj, "handlers", None)
        if handlers and isinstance(handlers, list):
            for h in handlers:
                if isinstance(h, tuple) and len(h) == 2:
                    found.append(h)

    # 3) MessageHandler instances at module level
    from pyrogram.handlers import MessageHandler
    for obj in module.__dict__.values():
        if isinstance(obj, MessageHandler):
            found.append((obj, 0))

    # deduplicate
    seen = set()
    uniq = []
    for h, g in found:
        key = (id(h), g)
        if key not in seen:
            seen.add(key)
            uniq.append((h, g))
    return uniq


def _merge_help(module, name):
    """Merge module.modules_help into global modules_help."""
    keys = set()
    mod_help = getattr(module, "modules_help", None)
    if isinstance(mod_help, dict):
        for k, v in mod_help.items():
            modules_help[k] = v
            keys.add(k)
    return keys


async def _load_module(name: str, source: str):
    """Load a module: exec, register handlers, merge help."""
    module = _exec_module_source(name, source)
    handlers = _collect_handlers(module)
    help_keys = _merge_help(module, name)

    # add handlers after a tiny delay to avoid deadlock
    await asyncio.sleep(0.2)
    client = _get_client()
    for h, g in handlers:
        try:
            client.add_handler(h, g)
        except Exception as e:
            logger.warning("add_handler %s: %s", name, e)

    _loaded[name] = {
        "module": module,
        "handlers": handlers,
        "help_keys": help_keys,
    }
    return module, handlers


async def _unload_module(name: str, delete_from_db=False):
    """Unload handlers, remove help entries, optionally delete from DB."""
    entry = _loaded.pop(name, None)
    if not entry:
        return False, "not loaded"

    client = _get_client()
    await asyncio.sleep(0.2)
    for h, g in entry["handlers"]:
        try:
            client.remove_handler(h, g)
        except Exception as e:
            logger.warning("remove_handler %s: %s", name, e)

    for k in entry["help_keys"]:
        modules_help.pop(k, None)

    if delete_from_db and _modules_col is not None:
        try:
            _modules_col.delete_one({"name": name})
        except Exception as e:
            logger.warning("DB delete %s: %s", name, e)

    return True, "ok"


def _get_client():
    """Return the running Client instance."""
    try:
        from userbot import bot
        return bot
    except ImportError:
        pass
    try:
        from userbot import app
        return app
    except ImportError:
        pass
    try:
        from main import app
        return app
    except ImportError:
        pass
    raise RuntimeError("Cannot find Moon-Userbot Client instance")


# ═══════════════════════════════════════════════════════════════
# Startup: load all saved modules
# ═══════════════════════════════════════════════════════════════
async def _load_all_on_startup():
    """Load all modules saved in MongoDB."""
    await asyncio.sleep(5)  # wait for client to be ready
    if _modules_col is None:
        logger.warning("No MongoDB collection; skipping auto-load")
        return
    try:
        docs = list(_modules_col.find({}))
    except Exception as e:
        logger.warning("DB find failed: %s", e)
        return
    for doc in docs:
        name = doc.get("name")
        source = doc.get("source")
        if not name or not source:
            continue
        if name in _loaded:
            continue
        try:
            await _load_module(name, source)
            logger.info("Auto-loaded module: %s", name)
        except Exception as e:
            logger.warning("Auto-load %s failed: %s", name, e)


# ═══════════════════════════════════════════════════════════════
# Commands
# ═══════════════════════════════════════════════════════════════
@Client.on_message(filters.command("install", prefix) & filters.me)
async def install_h(client: Client, message: Message):
    if not await _is_sudo(client, message):
        return

    r = message.reply_to_message
    if not r or not r.document:
        await message.edit("❌ Reply to a `.py` file to install.")
        return

    fname = (r.document.file_name or "").lower()
    if not fname.endswith(".py"):
        await message.edit("❌ File must be a `.py` module.")
        return

    status = await message.edit("📥 Downloading module...")

    try:
        bio = await r.download(in_memory=True)
        source = bio.getvalue().decode("utf-8", errors="ignore")
    except Exception as e:
        await status.edit(f"❌ Download failed: `{e}`")
        return

    if not source.strip():
        await status.edit("❌ Empty file.")
        return

    base_name = fname[:-3]  # strip .py
    name = _unique_name(base_name)

    # save to DB
    if _modules_col is not None:
        try:
            _modules_col.insert_one({
                "name": name,
                "source": source,
                "installed_at": datetime.utcnow(),
                "file_name": fname,
            })
        except Exception as e:
            await status.edit(f"❌ DB save failed: `{e}`")
            return
    else:
        await status.edit("❌ MongoDB not configured. Cannot persist module.")
        return

    # load
    try:
        await status.edit(f"⚙️ Loading `{name}`...")
        await _load_module(name, source)
        await status.edit(
            f"✅ **Installed & loaded**\n"
            f"• Name: `{name}`\n"
            f"• File: `{fname}`\n"
            f"• Handlers: `{len(_loaded[name]['handlers'])}`"
        )
    except Exception as e:
        await status.edit(f"⚠️ Saved but load failed: `{e}`\nUse `.load {name}` later.")


@Client.on_message(filters.command("uninstall", prefix) & filters.me)
async def uninstall_h(client: Client, message: Message):
    if not await _is_sudo(client, message):
        return

    if len(message.command) < 2:
        await message.edit("Usage: `.uninstall <name>`\nSee `.modlist`")
        return

    name = _sanitize_name(message.command[1])
    ok, msg = await _unload_module(name, delete_from_db=True)
    if ok:
        await message.edit(f"✅ **Uninstalled & deleted** `{name}`")
    else:
        await message.edit(f"❌ `{name}`: {msg}")


@Client.on_message(filters.command("load", prefix) & filters.me)
async def load_h(client: Client, message: Message):
    if not await _is_sudo(client, message):
        return

    if len(message.command) < 2:
        await message.edit("Usage: `.load <name>`")
        return

    name = _sanitize_name(message.command[1])
    if name in _loaded:
        await message.edit(f"⚠️ `{name}` already loaded.")
        return

    if _modules_col is None:
        await message.edit("❌ MongoDB not configured.")
        return

    doc = _modules_col.find_one({"name": name})
    if not doc:
        await message.edit(f"❌ `{name}` not found in DB.")
        return

    status = await message.edit(f"⚙️ Loading `{name}`...")
    try:
        await _load_module(name, doc["source"])
        await status.edit(
            f"✅ **Loaded** `{name}`\n"
            f"• Handlers: `{len(_loaded[name]['handlers'])}`"
        )
    except Exception as e:
        await status.edit(f"❌ Load failed: `{e}`")


@Client.on_message(filters.command("unload", prefix) & filters.me)
async def unload_h(client: Client, message: Message):
    if not await _is_sudo(client, message):
        return

    if len(message.command) < 2:
        await message.edit("Usage: `.unload <name>`")
        return

    name = _sanitize_name(message.command[1])
    ok, msg = await _unload_module(name, delete_from_db=False)
    if ok:
        await message.edit(f"✅ **Unloaded** `{name}` (still in DB)")
    else:
        await message.edit(f"❌ `{name}`: {msg}")


@Client.on_message(filters.command("reloadmod", prefix) & filters.me)
async def reload_h(client: Client, message: Message):
    if not await _is_sudo(client, message):
        return

    if len(message.command) < 2:
        await message.edit("Usage: `.reloadmod <name>`")
        return

    name = _sanitize_name(message.command[1])
    if name not in _loaded:
        await message.edit(f"❌ `{name}` not loaded.")
        return

    if _modules_col is None:
        await message.edit("❌ MongoDB not configured.")
        return

    doc = _modules_col.find_one({"name": name})
    if not doc:
        await message.edit(f"❌ `{name}` not in DB.")
        return

    status = await message.edit(f"♻️ Reloading `{name}`...")
    await _unload_module(name, delete_from_db=False)
    try:
        await _load_module(name, doc["source"])
        await status.edit(f"✅ **Reloaded** `{name}`")
    except Exception as e:
        await status.edit(f"❌ Reload failed: `{e}`")


@Client.on_message(filters.command("modlist", prefix) & filters.me)
async def modlist_h(client: Client, message: Message):
    if not await _is_sudo(client, message):
        return

    if _modules_col is None:
        await message.edit("❌ MongoDB not configured.")
        return

    try:
        docs = list(_modules_col.find({}, {"name": 1, "installed_at": 1}))
    except Exception as e:
        await message.edit(f"❌ DB error: `{e}`")
        return

    if not docs:
        await message.edit("📋 No custom modules installed.")
        return

    lines = ["📋 **Custom Modules**\n"]
    for d in docs:
        name = d["name"]
        loaded = "🟢 loaded" if name in _loaded else "⚪ not loaded"
        lines.append(f"• `{name}` — {loaded}")
    await message.edit("\n".join(lines))


# ═══════════════════════════════════════════════════════════════
# Startup loader
# ═══════════════════════════════════════════════════════════════
try:
    _loop = asyncio.get_event_loop()
    if _loop.is_running():
        _loop.create_task(_load_all_on_startup())
    else:
        # schedule when loop starts
        async def _delayed():
            await _load_all_on_startup()
        _loop.run_until_complete(_delayed())
except Exception as e:
    logger.warning("startup loader: %s", e)


# ═══════════════════════════════════════════════════════════════
# Help registration
# ═══════════════════════════════════════════════════════════════
modules_help["modmanager"] = {
    "install": "reply to .py file to install",
    "uninstall <name>": "unload + delete module",
    "load <name>": "load saved module from DB",
    "unload <name>": "unload but keep in DB",
    "reloadmod <name>": "reload a loaded module",
    "modlist": "list installed modules",
}

logger.info("ModuleManager v1.0 loaded")
