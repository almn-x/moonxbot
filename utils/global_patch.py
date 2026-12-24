# utils/global_patch.py
"""
Moon-Userbot Global Human-Like Patch (Kurigram compatible)
===========================================================
After apply_patch() is called, ALL modules get:
 - Human-like random delay on every send/forward
 - FloodWait auto-handling (extra layer beyond sleep_threshold)

Safe by design: only patches methods that actually exist on Client.
If a method is missing (e.g. send_file in Kurigram), it is skipped
without raising any error.
"""

import asyncio
import logging
import random

from pyrogram import Client
from pyrogram.errors import FloodWait

logger = logging.getLogger("global_patch")

# ============ CONFIG ============
HUMAN_DELAY_ENABLED = True   # False -> only FloodWait handling
TEXT_DELAY_MIN = 1.8         # seconds, text messages
TEXT_DELAY_MAX = 4.5
MEDIA_DELAY_MIN = 5.0        # seconds, media (files/photos/etc.)
MEDIA_DELAY_MAX = 15.0
FLOODWAIT_MARGIN = 1.3       # wait = value * margin + random
FLOODWAIT_EXTRA_MIN = 5
FLOODWAIT_EXTRA_MAX = 15

# ============ METHODS TO PATCH ============
# Format: (method_name, is_media_send)
# Only methods that exist on Client will be patched; others are skipped.
METHODS_TO_PATCH = [
    ("send_message", False),
    ("send_document", True),
    ("send_photo", True),
    ("send_video", True),
    ("send_audio", True),
    ("send_animation", True),
    ("send_voice", True),
    ("send_video_note", True),
    ("send_sticker", True),
    ("send_media_group", True),
    ("forward_messages", False),
    ("copy_message", False),
    ("copy_media_group", True),
    ("send_file", True),  # optional fallback for other forks
]

_originals = {}
_patched_names = []


async def _human_delay(is_media=False):
    """Random human-like delay before each API call."""
    if not HUMAN_DELAY_ENABLED:
        return
    if is_media:
        delay = random.uniform(MEDIA_DELAY_MIN, MEDIA_DELAY_MAX)
    else:
        delay = random.uniform(TEXT_DELAY_MIN, TEXT_DELAY_MAX)
    await asyncio.sleep(delay)


async def _call_with_floodwait(func, self, *args, **kwargs):
    """Call original method; on FloodWait, sleep and retry once."""
    try:
        return await func(self, *args, **kwargs)
    except FloodWait as e:
        wait = int(e.value * FLOODWAIT_MARGIN) + random.randint(
            FLOODWAIT_EXTRA_MIN, FLOODWAIT_EXTRA_MAX
        )
        logger.warning("FloodWait %ss -> sleeping %ss", e.value, wait)
        await asyncio.sleep(wait)
        return await func(self, *args, **kwargs)


def _make_wrapper(name, is_media):
    """Build an async wrapper for the given method name."""
    original = _originals[name]

    async def wrapper(self, *args, **kwargs):
        await _human_delay(is_media=is_media)
        return await _call_with_floodwait(original, self, *args, **kwargs)

    wrapper.__name__ = f"patched_{name}"
    wrapper.__qualname__ = f"patched_{name}"
    return wrapper


def apply_patch():
    """
    Apply the global patch.
    Safe: skips any method not present on Client (no exception raised).
    Returns the number of patched methods.
    """
    _originals.clear()
    _patched_names.clear()

    for name, is_media in METHODS_TO_PATCH:
        if not hasattr(Client, name):
            logger.debug("Skip %s (not on Client)", name)
            continue
        try:
            _originals[name] = getattr(Client, name)
            setattr(Client, name, _make_wrapper(name, is_media))
            _patched_names.append(name)
        except Exception as e:
            logger.warning("Failed to patch %s: %s", name, e)

    logger.info(
        "Global patch applied: %d methods [%s] | human_delay=%s",
        len(_patched_names),
        ", ".join(_patched_names) if _patched_names else "none",
        HUMAN_DELAY_ENABLED,
    )
    return len(_patched_names)
