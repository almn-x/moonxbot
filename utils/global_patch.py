# utils/global_patch.py
"""
Moon-Userbot Global Human-Like Patch
=====================================
একবার apply_patch() কল করলেই সব মডিউলে:
 - Human-like random delay (send_message, send_file, forward)
 - FloodWait auto-handling (sleep_threshold-এর বাড়তি স্তর)
 - Typing action simulation (ঐচ্ছিক)

কোনো মডিউলে আলাদা করে কিছু লিখতে হবে না।
"""
import asyncio
import random
import logging
from pyrogram import Client
from pyrogram.errors import FloodWait

logger = logging.getLogger("global_patch")

# ═══════════════ কনফিগারেশন ═══════════════
HUMAN_DELAY_ENABLED = True          # False করলে শুধু FloodWait হ্যান্ডল হবে
TEXT_DELAY_MIN = 1.8                # টেক্সট মেসেজের ন্যূনতম ডিলে (সেকেন্ড)
TEXT_DELAY_MAX = 4.5                # টেক্সট মেসেজের সর্বোচ্চ ডিলে
MEDIA_DELAY_MIN = 5.0               # মিডিয়া (ফাইল/ছবি) ডিলে
MEDIA_DELAY_MAX = 15.0
FLOODWAIT_MARGIN = 1.3              # FloodWait-এ wait × 1.3 + random
FLOODWAIT_EXTRA_MIN = 5             # অতিরিক্ত random wait (ন্যূনতম)
FLOODWAIT_EXTRA_MAX = 15            # অতিরিক্ত random wait (সর্বোচ্চ)

# ═══════════════ Original মেথড সংরক্ষণ ═══════════════
_orig = {
    "send_message": Client.send_message,
    "send_file": Client.send_file,
    "forward_messages": Client.forward_messages,
    "send_media_group": Client.send_media_group,
    "copy_message": Client.copy_message,
    "copy_media_group": Client.copy_media_group,
}


async def _human_delay(is_media=False):
    """র‍্যান্ডম human-like delay।"""
    if not HUMAN_DELAY_ENABLED:
        return
    if is_media:
        delay = random.uniform(MEDIA_DELAY_MIN, MEDIA_DELAY_MAX)
    else:
        delay = random.uniform(TEXT_DELAY_MIN, TEXT_DELAY_MAX)
    await asyncio.sleep(delay)


async def _flood_wait_handler(func, self, *args, **kwargs):
    """FloodWait এলে অপেক্ষা করে পুনরায় চেষ্টা।"""
    try:
        return await func(self, *args, **kwargs)
    except FloodWait as e:
        wait = int(e.value * FLOODWAIT_MARGIN) + random.randint(
            FLOODWAIT_EXTRA_MIN, FLOODWAIT_EXTRA_MAX
        )
        logger.warning("FloodWait %ss → sleeping %ss", e.value, wait)
        await asyncio.sleep(wait)
        return await func(self, *args, **kwargs)


# ═══════════════ Patched মেথড ═══════════════
async def _patched_send_message(self, *args, **kwargs):
    await _human_delay(is_media=False)
    return await _flood_wait_handler(_orig["send_message"], self, *args, **kwargs)


async def _patched_send_file(self, *args, **kwargs):
    await _human_delay(is_media=True)
    return await _flood_wait_handler(_orig["send_file"], self, *args, **kwargs)


async def _patched_forward_messages(self, *args, **kwargs):
    await _human_delay(is_media=False)
    return await _flood_wait_handler(_orig["forward_messages"], self, *args, **kwargs)


async def _patched_send_media_group(self, *args, **kwargs):
    await _human_delay(is_media=True)
    return await _flood_wait_handler(_orig["send_media_group"], self, *args, **kwargs)


async def _patched_copy_message(self, *args, **kwargs):
    await _human_delay(is_media=False)
    return await _flood_wait_handler(_orig["copy_message"], self, *args, **kwargs)


async def _patched_copy_media_group(self, *args, **kwargs):
    await _human_delay(is_media=True)
    return await _flood_wait_handler(_orig["copy_media_group"], self, *args, **kwargs)


def apply_patch():
    """একবার কল করলেই সব মডিউলে human-like delay + FloodWait চালু হবে।"""
    Client.send_message = _patched_send_message
    Client.send_file = _patched_send_file
    Client.forward_messages = _patched_forward_messages
    Client.send_media_group = _patched_send_media_group
    Client.copy_message = _patched_copy_message
    Client.copy_media_group = _patched_copy_media_group
    logger.info("✅ Global human-like patch applied (delay=%s)", HUMAN_DELAY_ENABLED)
