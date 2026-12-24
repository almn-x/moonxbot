# utils/global_patch.py
import asyncio, random, logging
from pyrogram import Client
from pyrogram.errors import FloodWait

logger = logging.getLogger("global_patch")

# --- original মেথডগুলো সংরক্ষণ ---
_orig_send_message = Client.send_message
_orig_send_file    = Client.send_file
_orig_forward      = Client.forward_messages

async def _human_delay(is_media=False):
    """র‍্যান্ডম human-like delay"""
    delay = random.uniform(5, 15) if is_media else random.uniform(1.8, 4.5)
    await asyncio.sleep(delay)

async def _patched_send_message(self, *args, **kwargs):
    await _human_delay(is_media=False)
    try:
        return await _orig_send_message(self, *args, **kwargs)
    except FloodWait as e:
        wait = int(e.value * 1.3) + random.randint(5, 15)
        logger.warning(f"FloodWait {e.value}s → sleeping {wait}s")
        await asyncio.sleep(wait)
        return await _orig_send_message(self, *args, **kwargs)

async def _patched_send_file(self, *args, **kwargs):
    await _human_delay(is_media=True)
    try:
        return await _orig_send_file(self, *args, **kwargs)
    except FloodWait as e:
        wait = int(e.value * 1.3) + random.randint(5, 15)
        await asyncio.sleep(wait)
        return await _orig_send_file(self, *args, **kwargs)

async def _patched_forward(self, *args, **kwargs):
    await _human_delay(is_media=False)
    try:
        return await _orig_forward(self, *args, **kwargs)
    except FloodWait as e:
        wait = int(e.value * 1.3) + random.randint(5, 15)
        await asyncio.sleep(wait)
        return await _orig_forward(self, *args, **kwargs)

def apply_patch():
    """একবার কল করলেই সব মডিউলে human-like delay চালু হবে"""
    Client.send_message    = _patched_send_message
    Client.send_file       = _patched_send_file
    Client.forward_messages = _patched_forward
    logger.info("Global human-like patch applied")
