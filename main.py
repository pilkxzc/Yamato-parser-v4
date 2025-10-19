#!/usr/bin/env python3
"""
Discord to Telegram Bridge Bot

This bot synchronizes messages between Discord channels and Telegram chats.

Required dependencies (install with pip):
    discord.py>=2.3.0
    python-telegram-bot>=20.0
    python-dotenv>=1.0.0
    pyyaml>=6.0
    aiohttp>=3.8.0
    httpx>=0.24.0

Optional dependencies for enhanced features:
    cachetools>=5.0.0  # For improved caching performance
    pillow>=10.0.0     # For better image processing
    psutil>=5.9.0      # For system monitoring in !info command

To install all required dependencies:
    pip install discord.py python-telegram-bot python-dotenv pyyaml aiohttp httpx

To install with optional dependencies:
    pip install discord.py python-telegram-bot python-dotenv pyyaml aiohttp httpx cachetools pillow psutil

Environment variables required:
    DISCORD_TOKEN=your_discord_bot_token
    TELEGRAM_TOKEN=your_telegram_bot_token
    
Optional environment variables:
    FORCE_FULL_RESYNC=1  # Force full resync on startup
"""

import os
import re
import html
import yaml
import json
import asyncio
import signal
import random
import discord
import datetime
import logging
import traceback
import platform
import hashlib
from collections import defaultdict
from time import time
from typing import Any, Dict, Optional, Tuple, List
from discord.ext import commands
from logging.handlers import RotatingFileHandler

# Глобальні мапи для емодзі
EMOJI_MAP = {
    "smile": "😄", "laugh": "😆", "grin": "😁", "joy": "😂",
    "wink": "😉", "blush": "😊", "heart": "❤️", "thumbsup": "👍",
    "thumbsdown": "👎", "clap": "👏", "fire": "🔥", "star": "⭐",
    "rocket": "🚀", "warning": "⚠️", "check": "✅", "x": "❌",
}

# Простий захист від дублювання повідомлень
_processing_messages = set()
_processed_messages = set()

def can_process_message(message_id: int) -> bool:
    """Перевіряє чи можна обробляти повідомлення"""
    if message_id in _processing_messages or message_id in _processed_messages:
        return False
    _processing_messages.add(message_id)
    return True

def mark_message_done(message_id: int):
    """Позначає повідомлення як оброблене"""
    _processing_messages.discard(message_id)
    _processed_messages.add(message_id)
    
    # Обмежуємо розмір кешу
    if len(_processed_messages) > 10000:
        # Видаляємо старі записи
        to_remove = list(_processed_messages)[:5000]
        for msg_id in to_remove:
            _processed_messages.discard(msg_id)

# Налаштування логування
LOG_PATH = os.path.join(os.path.dirname(__file__), "bot_log.log")
logger = logging.getLogger('bot')
logger.setLevel(logging.INFO)

# File handler for all logs
file_handler = RotatingFileHandler(LOG_PATH, maxBytes=5*1024*1024, backupCount=5, encoding='utf-8')
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)

# Console handler for progress updates
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(logging.Formatter('%(message)s'))
logger.addHandler(console_handler)

def log_progress(message: str, end: str = "\n"):
    """Logs progress to both console and file"""
    if end == "\r":
        print(message, end="\r")
    else:
        logger.info(message)

# Optional caching dependencies
try:
    from cachetools import TTLCache, LRUCache
    # Оптимізовані кеші з більшими розмірами
    message_cache = TTLCache(maxsize=5000, ttl=7200)   # Кеш повідомлень на 2 години
    file_cache = TTLCache(maxsize=1000, ttl=3600)      # Кеш файлів на 1 годину
    user_cache = LRUCache(maxsize=2000)                # Збільшений кеш користувачів
    
    # Новий кеш для оптимізації маршрутизації
    route_cache = LRUCache(maxsize=1000)               # Кешування результатів route_for_message
    CACHING_ENABLED = True
    print("✅ Caching enabled with cachetools")
except ImportError:
    print("⚠️ cachetools not installed. Using basic dictionaries for caching.")
    print("   Install with: pip install cachetools")
    # Fallback to basic dictionaries
    message_cache = {}
    file_cache = {}
    user_cache = {}
    route_cache = {}
    CACHING_ENABLED = False

# Cache utility functions
def cache_get(cache_dict, key, default=None):
    """Safely get value from cache"""
    return cache_dict.get(key, default)

def cache_set(cache_dict, key, value):
    """Safely set value in cache"""
    try:
        cache_dict[key] = value
        # For basic dict, implement simple size limiting
        if not CACHING_ENABLED and len(cache_dict) > 1000:
            # Remove oldest items (simple FIFO)
            for _ in range(100):
                if cache_dict:
                    cache_dict.pop(next(iter(cache_dict)))
    except Exception as e:
        logger.warning(f"Cache set error: {e}")

def cache_clear_all():
    """Clear all caches"""
    try:
        message_cache.clear()
        file_cache.clear() 
        user_cache.clear()
        route_cache.clear()
    except Exception as e:
        logger.warning(f"Cache clear error: {e}")
from dotenv import load_dotenv
import telegram
from telegram import Bot
from telegram.error import TelegramError, RetryAfter, TimedOut
from io import BytesIO

def clear_last_line():
    """Очищує останній рядок в консолі"""
    print('\033[1A\033[K', end='')

def progress_bar(current: int, total: int, prefix: str = "", width: int = 30) -> str:
    """Створює інтерактивний текстовий прогрес-бар"""
    if total == 0:
        return f"\r{prefix}[{'░' * width}] 0.0% (0/0)"
    filled = int(width * current / total)
    bar = "█" * filled + "░" * (width - filled)
    percent = current / total * 100
    return f"\r{prefix}[{bar}] {percent:.1f}% ({current}/{total})"
try:
    from PIL import Image  # pip install pillow
except ImportError:
    Image = None

# ========================
# .env
# ========================
load_dotenv()
DISCORD_TOKEN = (os.getenv("DISCORD_TOKEN") or "").strip()
TELEGRAM_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "").strip()
if not DISCORD_TOKEN or not TELEGRAM_TOKEN:
    raise RuntimeError("DISCORD_TOKEN/TELEGRAM_TOKEN не задані в оточенні (.env)")

# ========================
# .env-configured options
# ========================
def get_backfill_days(default: int = 5) -> int:
    """Reads BACKFILL_DAYS from environment (via .env), falling back to STARTUP_BACKFILL_DAYS.

    Clamps to a sane range [0, 30]. 0 disables startup backfill.
    """
    raw = os.getenv("BACKFILL_DAYS")
    if raw is None:
        raw = os.getenv("STARTUP_BACKFILL_DAYS")
    if raw is None:
        return default
    try:
        n = int(str(raw).strip())
    except Exception:
        return default
    # clamp to [0, 30]
    if n < 0:
        n = 0
    if n > 30:
        n = 30
    return n

def strict_no_resend_enabled() -> bool:
    """If STRICT_NO_RESEND=1 in env, never resend already-linked messages."""
    val = os.getenv("STRICT_NO_RESEND", "0").strip().lower()
    return val in ("1", "true", "yes", "on")

# ========================
# config.yaml
# ========================
CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")

# Після патчу ми тримаємо дві мапи:
#  - DIRECT_MAP: {discord_channel_or_thread_id: (tg_chat_id, tg_thread_id)}
#  - PARENT_MAP: {discord_parent_channel_id: (tg_chat_id, tg_thread_id)}  # ВСІ гілки цього каналу
DIRECT_MAP: Dict[int, Tuple[int, Optional[int]]] = {}
PARENT_MAP: Dict[int, Tuple[int, Optional[int]]] = {}

def _parse_pair(v) -> Tuple[int, Optional[int]]:
    """Парсить пару значень (tg_chat_id, thread_id) з конфігурації"""
    if not isinstance(v, (list, tuple)) or len(v) < 1:
        raise ValueError(f"Invalid value format: {v}. Expected list/tuple with at least one element")
    
    try:
        tg_chat = int(v[0])
    except (ValueError, TypeError) as e:
        raise ValueError(f"Invalid Telegram chat ID: {v[0]}") from e
        
    thread = None
    if len(v) > 1 and v[1] is not None:
        try:
            thread = int(v[1])
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid thread ID: {v[1]}") from e
            
    return (tg_chat, thread)

def validate_config_entry(key: str, value) -> bool:
    """Валідує окремий запис конфігурації"""
    try:
        # Перевіряємо формат ключа
        if isinstance(key, str) and key.startswith("parent:"):
            key_id = int(key.split(":", 1)[1])
        else:
            key_id = int(key)
            
        # Перевіряємо формат значення
        _parse_pair(value)
        return True
    except Exception as e:
        logger.error(f"Config validation failed for '{key}': {e}")
        return False

def load_config() -> Tuple[Dict[int, Tuple[int, Optional[int]]], Dict[int, Tuple[int, Optional[int]]]]:
    """Завантажує конфігурацію каналів з YAML файлу"""
    direct: Dict[int, Tuple[int, Optional[int]]] = {}
    parent: Dict[int, Tuple[int, Optional[int]]] = {}
    
    try:
        if not os.path.exists(CONFIG_PATH):
            logger.warning(f"Config file not found: {CONFIG_PATH}")
            return direct, parent
            
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
            
        logger.info(f"Loaded config from {CONFIG_PATH}")
    except FileNotFoundError:
        logger.warning(f"Config file not found: {CONFIG_PATH}")
        return direct, parent
    except yaml.YAMLError as e:
        logger.error(f"Error parsing YAML config: {e}")
        return direct, parent
    except Exception as e:
        logger.error(f"Unexpected error loading config: {e}", exc_info=True)
        return direct, parent

    mapping = data.get("CHANNEL_MAP", {}) or {}
    
    if not mapping:
        logger.warning("No CHANNEL_MAP found in config")
        return direct, parent
        
    for k, v in mapping.items():
        try:
            # parent:<id> — мапимо всі гілки цього каналу
            if isinstance(k, str) and k.startswith("parent:"):
                pid = int(k.split(":", 1)[1])
                parent[pid] = _parse_pair(v)
                logger.debug(f"Loaded parent mapping: {pid} → {parent[pid]}")
            else:
                # звичайний канал/гілка
                dch = int(k)
                direct[dch] = _parse_pair(v)
                logger.debug(f"Loaded direct mapping: {dch} → {direct[dch]}")
        except ValueError as e:
            logger.error(f"Invalid ID format in config key '{k}': {e}")
            continue
        except Exception as e:
            logger.error(f"Error processing config entry '{k}': {e}")
            continue
            
    logger.info(f"Loaded {len(direct)} direct mappings and {len(parent)} parent mappings")
    return direct, parent

DIRECT_MAP, PARENT_MAP = load_config()

# ========================
# Telegram / Discord
# ========================
from telegram.request import HTTPXRequest
request = HTTPXRequest(
    connection_pool_size=16,
    connect_timeout=60.0,
    read_timeout=60.0,
    write_timeout=60.0,
    pool_timeout=3.0
)
telegram_bot = Bot(TELEGRAM_TOKEN, request=request)
intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

# ========================
# Minimal Telegram helper functions used by processing/backfill
# ========================
async def send_to_tg_simple(
    chat_id: int,
    filename: str,
    data: bytes,
    thread_id: Optional[int] = None,
    reply_to_id: Optional[int] = None,
):
    """Send a single file to Telegram; images as photo, others as document.

    Uses message_thread_id to target a specific forum topic when provided.
    """
    try:
        lower = (filename or "").lower()
        is_image = lower.endswith((".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"))
        if is_image:
            return await telegram_bot.send_photo(
                chat_id=chat_id,
                photo=data,
                message_thread_id=thread_id,
                reply_to_message_id=reply_to_id,
            )
        else:
            return await telegram_bot.send_document(
                chat_id=chat_id,
                document=data,
                filename=filename or "file",
                message_thread_id=thread_id,
                reply_to_message_id=reply_to_id,
            )
    except Exception as e:
        logger.error(f"Error sending {filename} to Telegram: {e}")
        raise


async def send_text_to_tg(
    chat_id: int,
    text: str,
    thread_id: Optional[int] = None,
    reply_to_id: Optional[int] = None,
):
    """Send a text message to Telegram using HTML parse mode into a specific topic when provided."""
    try:
        return await telegram_bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            message_thread_id=thread_id,
            reply_to_message_id=reply_to_id,
        )
    except Exception as e:
        logger.error(f"Error sending text to Telegram: {e}")
        raise

# ========================
# Глобальні змінні для черг та воркерів
# ========================
from typing import Tuple as _Tuple
QueueItem = _Tuple[discord.Message, bool]  # (message, is_backfill)
send_queues: Dict[int, asyncio.Queue] = {}
workers_started: Dict[int, bool] = defaultdict(lambda: False)
last_processed_id: Dict[int, Optional[int]] = defaultdict(lambda: None)
stop_event = asyncio.Event()
startup_backfill_done = False

# ========================
# Персистентні зв’язки Discord→Telegram
# ========================
LINKS_PATH = os.path.join(os.path.dirname(__file__), "message_links.json")
LINKS_VERSION = 1
MAX_LINKS = 50000

# value:
# {
#   "discord_channel_id": int,
#   "tg_chat_id": int,
#   "thread_id": Optional[int],
#   "text": Optional[int],
#   "extras": List[Tuple[str,int]]
# }
message_links: Dict[int, Dict[str, object]] = {}

# ========================
# Текстовий дедуп по темах (Telegram topics)
# ========================
# Ключ індексу: (tg_chat_id, thread_id_or_0) → множина хешів повідомлень
text_dedup_index: Dict[Tuple[int, int], set] = defaultdict(set)

def _normalize_text_for_dedup(s: str) -> str:
    """Нормалізує HTML-текст перед хешуванням для стабільного порівняння."""
    if not s:
        return ""
    # Уніфікуємо переноси рядків
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    # Прибираємо невидимі/спеціальні пробільні символи
    s = re.sub(r"[\t\x0b\x0c\u200b\u200c\u200d\u2060\ufeff]+", " ", s)
    # Стискаємо серії пробілів
    s = re.sub(r" {2,}", " ", s)
    return s.strip()

def _text_hash(text: str) -> str:
    norm = _normalize_text_for_dedup(text)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()

def _index_key(tg_chat_id: int, thread_id: Optional[int]) -> Tuple[int, int]:
    return (int(tg_chat_id), int(thread_id) if thread_id is not None else 0)

def build_text_dedup_index_from_links() -> None:
    """Створює індекс хешів текстів з уже збережених зв'язків (message_links)."""
    try:
        text_dedup_index.clear()
        for _mid, link in message_links.items():
            try:
                tg_chat_id = int(link.get("tg_chat_id"))  # type: ignore
                thread_id = link.get("thread_id")
                key = _index_key(tg_chat_id, thread_id)  # type: ignore
                hashes = link.get("text_hashes") or []
                if isinstance(hashes, list):
                    for h in hashes:
                        if isinstance(h, str) and h:
                            text_dedup_index[key].add(h)
            except Exception:
                continue
    except Exception as e:
        logger.warning(f"Failed to build text dedup index: {e}")

def load_message_links() -> Dict[int, Dict[str, object]]:
    try:
        with open(LINKS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("_v") != LINKS_VERSION:
            return {}
            
        links: Dict[int, Dict[str, object]] = {}
        for k, v in data.get("links", {}).items():
            try:
                discord_id = int(k)
                tg_chat_id = int(v["tg_chat_id"])
                if v.get("text"):
                    msg_id = int(v["text"])
                    v["text"] = msg_id  # Ensure msg_id is stored as int
                if v.get("text") or v.get("extras") or v.get("text_hashes"):
                    # ensure optional list has correct type
                    if "text_hashes" in v and not isinstance(v.get("text_hashes"), list):
                        try:
                            v["text_hashes"] = list(v.get("text_hashes") or [])
                        except Exception:
                            v["text_hashes"] = []
                    links[discord_id] = v
            except (ValueError, TypeError, KeyError):
                continue
                
        return links
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def prune_links_if_needed():
    """Видаляє старі записи, якщо досягнуто ліміту"""
    if len(message_links) <= MAX_LINKS:
        return
        
    # Сортуємо за часом (старіші видаляємо першими)
    sorted_links = sorted(
        message_links.items(),
        key=lambda x: x[1].get("timestamp", 0)
    )
    
    to_remove = len(message_links) - MAX_LINKS
    for k, _ in sorted_links[:to_remove]:
        message_links.pop(k, None)

def get_performance_stats() -> Dict[str, Any]:
    """Повертає статистику продуктивності"""
    stats = {
        "message_rate": len(message_links) / 3600,  # приблизна оцінка
        "memory_usage": len(message_links),
        "active_workers": len(workers_started)
    }
    
    # Додаємо метрики кешу, якщо він доступний
    if hasattr(message_cache, "currsize") and hasattr(message_cache, "maxsize"):
        if message_cache.maxsize > 0:
            stats["cache_fill_ratio"] = message_cache.currsize / message_cache.maxsize
        else:
            stats["cache_fill_ratio"] = 0.0
    
    return stats

def save_message_links():
    prune_links_if_needed()
    tmp = LINKS_PATH + ".tmp"
    payload = {"_v": LINKS_VERSION, "links": {str(k): v for k, v in message_links.items()}}
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, LINKS_PATH)

message_links.update(load_message_links())
build_text_dedup_index_from_links()

# ========================
# Checkpoints для backfill
# ========================
CHECKPOINTS_PATH = os.path.join(os.path.dirname(__file__), "checkpoints.json")
# структура: {"<discord_channel_id>": <last_msg_id>}
checkpoints: Dict[str, int] = {}

def load_checkpoints() -> Dict[str, int]:
    try:
        with open(CHECKPOINTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        out = {}
        if isinstance(data, dict):
            for k, v in data.items():
                try:
                    out[str(int(k))] = int(v)
                except Exception:
                    continue
        return out
    except FileNotFoundError:
        return {}
    except Exception:
        return {}

def save_checkpoints():
    tmp = CHECKPOINTS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(checkpoints, f, ensure_ascii=False)
    os.replace(tmp, CHECKPOINTS_PATH)

def update_checkpoint(channel_id: int, msg_id: int):
    key = str(channel_id)
    prev = checkpoints.get(key, 0)
    if msg_id > prev:
        checkpoints[key] = msg_id
        save_checkpoints()

checkpoints.update(load_checkpoints())

# ========================
# Форматування Discord → Telegram HTML
# ========================
# Кешовані регулярні вирази для швидкої обробки
try:
    from functools import lru_cache
    @lru_cache(maxsize=128)
    def get_compiled_regex(pattern: str) -> re.Pattern:
        return re.compile(pattern)
        
    RE_HEADER = get_compiled_regex(r'^(#{1,6})\s+(.+)')
    RE_UL_MARK = get_compiled_regex(r'^([*\-•])\s+(.+)')
    RE_OL_MARK = get_compiled_regex(r'^(\d+)\.\s+(.+)')
    RE_CODEBLOCK = get_compiled_regex(r"```(?:([a-zA-Z0-9_+\-]+)\n)?([\s\S]*?)```")
    RE_INLINE_CODE = get_compiled_regex(r"`([^`\n]+)`")
    RE_BOLD = get_compiled_regex(r'\*\*(.+?)\*\*')
    RE_ITALIC_STAR = get_compiled_regex(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)')
    RE_ITALIC_UND = get_compiled_regex(r'_(.+?)_')
    RE_UNDER = get_compiled_regex(r'__([^_]+?)__')
    RE_STRIKE = get_compiled_regex(r'~~(.*?)~~')
    RE_QUOTE_LINE = get_compiled_regex(r'^&gt;\s?(.*)$')
except ImportError:
    RE_HEADER = re.compile(r'^(#{1,6})\s+(.+)')
    RE_UL_MARK = re.compile(r'^([*\-•])\s+(.+)')
    RE_OL_MARK = re.compile(r'^(\d+)\.\s+(.+)')
    RE_CODEBLOCK = re.compile(r"```(?:([a-zA-Z0-9_+\-]+)\n)?([\s\S]*?)```")
    RE_INLINE_CODE = re.compile(r"`([^`\n]+)`")
    RE_BOLD = re.compile(r'\*\*(.+?)\*\*')
    RE_ITALIC_STAR = re.compile(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)')
    RE_ITALIC_UND = re.compile(r'_(.+?)_')
    RE_UNDER = re.compile(r'__([^_]+?)__')
    RE_STRIKE = re.compile(r'~~(.*?)~~')
    RE_QUOTE_LINE = re.compile(r'^&gt;\s?(.*)$')

def _merge_quotes(lines: List[str]) -> List[str]:
    out: List[str] = []
    buf: List[str] = []
    for s in lines:
        m = RE_QUOTE_LINE.match(s)
        if m:
            buf.append(m.group(1))
        else:
            if buf:
                joined = "\n".join(buf)
                out.append(f"<blockquote>{joined}</blockquote>")
                buf = []
            out.append(s)
    if buf:
        joined = "\n".join(buf)
        out.append(f"<blockquote>{joined}</blockquote>")
    return out

# --- Санітайзер HTML-тегів для валідного вкладення ---
def sanitize_html_tags(s: str) -> str:
    """
    Вирівнює вкладення й закриття тегів для <b>,<i>,<u>,<s>,<blockquote>,<code>,<pre>,<a>.
    Закриває пропущені теги та ігнорує зайві закриття.
    """
    SIMPLE = {"b","i","u","s","blockquote","code","pre"}
    token_re = re.compile(
        r'(?P<open_simple><(?P<otag>b|i|u|s|blockquote|code|pre)>)|'
        r'(?P<close_simple></(?P<ctag>b|i|u|s|blockquote|code|pre)>)|'
        r'(?P<open_a><a\b[^>]*>)|'
        r'(?P<close_a></a>)'
    )
    out = []
    stack: List[str] = []
    i = 0
    n = len(s)
    for m in token_re.finditer(s):
        if m.start() > i:
            out.append(s[i:m.start()])

        if m.group("open_simple"):
            tag = m.group("otag")
            out.append(m.group("open_simple"))
            stack.append(tag)

        elif m.group("close_simple"):
            tag = m.group("ctag")
            if stack and stack[-1] == tag:
                out.append(m.group("close_simple"))
                stack.pop()
            else:
                if tag in stack:
                    # закриваємо проміжні
                    while stack and stack[-1] != tag:
                        out.append(f"</{stack.pop()}>")
                    out.append(f"</{tag}>")
                    stack.pop()
                else:
                    # зайвий закриваючий — ігноруємо
                    pass

        elif m.group("open_a"):
            out.append(m.group("open_a"))
            stack.append("a")

        elif m.group("close_a"):
            if stack and stack[-1] == "a":
                out.append(m.group("close_a"))
                stack.pop()
            else:
                if "a" in stack:
                    while stack and stack[-1] != "a":
                        out.append(f"</{stack.pop()}>")
                    out.append("</a>")
                    stack.pop()
                else:
                    pass

        i = m.end()

    if i < n:
        out.append(s[i:])

    while stack:
        out.append(f"</{stack.pop()}>")

    return "".join(out)

def process_spoilers(text: str) -> str:
    """Обробляє Discord спойлери ||text|| в Telegram формат"""
    return re.sub(r'\|\|(.*?)\|\|', r'<tg-spoiler>\1</tg-spoiler>', text)

def store_message_time(discord_id: int, timestamp: float) -> None:
    """Зберігає час відправки повідомлення"""
    if discord_id in message_links:
        message_links[discord_id]["timestamp"] = timestamp
        save_message_links()

def discord_to_html(content: str, message: Optional[discord.Message] = None) -> str:
    if not content:
        return ""
    
    # Обробка спойлерів
    content = process_spoilers(content)

    # Обробка згадок (юзерів, ролей, каналів)
    if message:
        # Users
        for u in message.mentions:
            content = content.replace(f"<@{u.id}>", f"@{u.display_name}")
            content = content.replace(f"<@!{u.id}>", f"@{u.display_name}")  # іноді з "!
        # Roles
        for r in message.role_mentions:
            content = content.replace(f"<@&{r.id}>", f"@{r.name}")
        # Channels
        for c in message.channel_mentions:
            content = content.replace(f"<#{c.id}>", f"#{c.name}")

    # Обробка кастомних емодзі
    def _custom_emoji_sub(m):
        name = m.group(1)
        return EMOJI_MAP.get(name.lower(), f":{name}:")
    content = re.sub(r'<a?:([A-Za-z0-9_~]+):\d+>', _custom_emoji_sub, content)

    # Обеззброїти мас-mentions
    content = content.replace('@everyone', '(everyone)').replace('@here', '(here)')

    # 1) Код-блоки → плейсхолдери
    code_blocks: List[Tuple[str, str]] = []
    def _block_sub(m):
        code = m.group(2)
        ph = f"@@CODEBLOCK{len(code_blocks)}@@"
        code_blocks.append((ph, f"<pre><code>{html.escape(code)}</code></pre>"))
        return ph
    content = RE_CODEBLOCK.sub(_block_sub, content)

    # 2) Інлайн-код → плейсхолдери
    inline_codes: List[Tuple[str, str]] = []
    def _inline_sub(m):
        ph = f"@@CODEINLINE{len(inline_codes)}@@"
        inline_codes.append((ph, f"<code>{html.escape(m.group(1))}</code>"))
        return ph
    content = RE_INLINE_CODE.sub(_inline_sub, content)

    # 3) Markdown-посилання → плейсхолдери з <a>
    link_ph: List[Tuple[str, str]] = []
    def _md_link_sub(m):
        text_part = m.group(1)
        url_part = m.group(2)
        if not re.match(r'^https?://', url_part, flags=re.I):
            return text_part
        ph = f"@@LINK{len(link_ph)}@@"
        link_ph.append((ph, f'<a href="{html.escape(url_part, quote=True)}">{html.escape(text_part)}</a>'))
        return ph
    content = re.sub(r'\[([^\]]+)\]\(([^)\s]+)\)', _md_link_sub, content)

    # 4) Екранувати решту
    content = html.escape(content)

    # 5) По рядках: заголовки/списки/цитати
    lines_out: List[str] = []
    for raw in content.splitlines():
        s = raw.strip()
        m = RE_HEADER.match(s)
        if m:
            lines_out.append(f"<b>{m.group(2)}</b>")
            continue
        m = RE_UL_MARK.match(s)
        if m:
            lines_out.append(f"• {m.group(2)}")
            continue
        m = RE_OL_MARK.match(s)
        if m:
            lines_out.append(f"{m.group(1)}. {m.group(2)}")
            continue
        if s.startswith("&gt;"):
            lines_out.append(s)
            continue
        lines_out.append(s)

    lines_out = _merge_quotes(lines_out)
    content = "\n".join(lines_out)

    # 6) Інлайнове форматування
    content = RE_UNDER.sub(r'<u>\1</u>', content)
    content = RE_BOLD.sub(r'<b>\1</b>', content)
    content = RE_STRIKE.sub(r'<s>\1</s>', content)
    content = RE_ITALIC_UND.sub(r'<i>\1</i>', content)
    content = RE_ITALIC_STAR.sub(r'<i>\1</i>', content)
    content = re.sub(r'(?m)^\s*-{3,}\s*$', '—', content)

    # 7) Повертаємо плейсхолдери
    for ph, html_block in code_blocks:
        content = content.replace(ph, html_block)
    for ph, html_inline in inline_codes:
        content = content.replace(ph, html_inline)
    for ph, a_tag in link_ph:
        content = content.replace(ph, a_tag)

    # Прибираємо br-теги
    content = content.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")

    # Санітуємо вкладення/закриття тегів
    return sanitize_html_tags(content)

# ========================
# Розбиття довгих HTML (бережемо <pre><code>)
# ========================
def split_html_safely(text: str, limit: int = 4096) -> List[str]:
    if len(text) <= limit:
        return [text]
    chunks: List[str] = []
    i = 0
    inside_code = 0
    last_cut = 0
    while i < len(text):
        if text.startswith("<pre><code>", i):
            inside_code += 1
            i += len("<pre><code>")
            continue
        if text.startswith("</code></pre>", i):
            inside_code = max(0, inside_code - 1)
            i += len("</code></pre>")
            continue
        if i - last_cut >= limit:
            cut = i
            if not inside_code:
                window = text[last_cut:i]
                k = window.rfind("\n\n")
                if k != -1 and (last_cut + k) > last_cut:
                    cut = last_cut + k + 2
                else:
                    k = window.rfind("\n")
                    if k != -1 and (last_cut + k) > last_cut:
                        cut = last_cut + k + 1
            chunks.append(text[last_cut:cut])
            last_cut = cut
        i += 1
    if last_cut < len(text):
        chunks.append(text[last_cut:])
    return chunks

# ========================
# Роутинг: канал/гілка → (tg_chat, tg_thread)
# ========================
def route_for_message(msg: discord.Message) -> Optional[Tuple[int, Optional[int]]]:
    # Перевіряємо кеш маршрутизації
    ch_id = msg.channel.id
    cached_route = cache_get(route_cache, ch_id)
    if cached_route is not None:
        return cached_route
        
    ch = msg.channel
    # 1) пряме попадання (канал або конкретна гілка)
    direct = DIRECT_MAP.get(ch.id)
    if direct:
        cache_set(route_cache, ch_id, direct)
        return direct
        
    # 2) якщо це гілка — дивимось батьківський канал
    parent_id = getattr(ch, "parent_id", None)
    if parent_id:
        pr = PARENT_MAP.get(parent_id)
        if pr:
            cache_set(route_cache, ch_id, pr)
            return pr
            
    cache_set(route_cache, ch_id, None)
    return None

# ========================
# Вкладення як байти
# ========================
async def send_discord_attachment_to_tg(attachment: discord.Attachment, tg_chat_id: int, thread_id: Optional[int]):
    """Надсилає вкладення з Discord в Telegram з обробкою помилок та кешуванням"""
    # Перевіряємо кеш
    cache_key = f"{attachment.id}_{attachment.filename}"
    cached_result = cache_get(file_cache, cache_key)
    if cached_result is not None:
        return cached_result
    
    try:    
        # Validate file size before downloading
        max_size = 50 * 1024 * 1024  # 50MB Telegram limit
        if attachment.size and attachment.size > max_size:
            logger.warning(f"Attachment {attachment.filename} is too large ({attachment.size} bytes), skipping")
            raise ValueError(f"File too large: {attachment.size} bytes")
            
        data = await attachment.read()
        ctype = (attachment.content_type or "").lower()
        is_image = ctype.startswith("image/")
        size = attachment.size or len(data)

        # евристика: чи відправляти як документ
        send_as_document = False

        if is_image:
            if size > 48 * 1024 * 1024:
                send_as_document = True
                logger.info(f"Large image attachment will be sent as document: {attachment.filename} ({size/1024/1024:.1f} MB)")
            else:
                if Image is not None:
                    try:
                        with Image.open(BytesIO(data)) as im:
                            w, h = im.size
                            ratio = (w / h) if h else 1.0
                            has_alpha_band = ('A' in im.getbands())
                            has_transparency = bool(im.info.get("transparency"))
                            if has_alpha_band:
                                ext = im.getextrema()
                                if isinstance(ext[-1], tuple):
                                    has_transparency = has_transparency or (ext[-1][0] < 255)
                            if ratio > 2.5 or ratio < 0.4 or has_transparency:
                                send_as_document = True
                                logger.info(f"Image with ratio {ratio:.1f} or transparency will be sent as document: {attachment.filename}")
                    except Exception as e:
                        logger.warning(f"Error analyzing image: {e}")
                        if ctype.endswith("png"):
                            send_as_document = True
                else:
                    if ctype.endswith("png"):
                        send_as_document = True

        max_retries = 3
        retry_count = 0
        while retry_count < max_retries:
            try:
                if is_image and not send_as_document:
                    sent = await telegram_bot.send_photo(
                        chat_id=tg_chat_id,
                        photo=data,
                        message_thread_id=thread_id,
                        caption=None,
                    )
                else:
                    sent = await telegram_bot.send_document(
                        chat_id=tg_chat_id,
                        document=data,
                        filename=attachment.filename or "file",
                        message_thread_id=thread_id,
                        caption=None,
                    )
                    
                # Cache the successful result
                try:
                    cache_set(file_cache, cache_key, sent)
                except Exception as e:
                    logger.warning(f"Failed to cache attachment {cache_key}: {e}")
                    
                return sent
            except RetryAfter as e:
                logger.info(f"Rate limit hit sending attachment {attachment.filename}, retry after {e.retry_after}s")
                await asyncio.sleep(e.retry_after)
                retry_count += 1
            except TimedOut:
                logger.warning(f"Timeout sending attachment {attachment.filename}, retrying...")
                await asyncio.sleep(5)
                retry_count += 1
            except Exception as e:
                logger.error(f"Failed to send attachment {attachment.filename}: {e}", exc_info=True)
                raise
        
        # If we've exhausted all retries
        logger.error(f"Failed to send attachment {attachment.filename} after {max_retries} retries")
        raise TelegramError(f"Max retries exceeded for attachment {attachment.filename}")
    
    except Exception as e:
        logger.error(f"Critical error processing attachment {attachment.filename}: {e}", exc_info=True)
        raise

# ========================
# Helper functions for combined photo+text sending
# ========================
async def send_discord_attachment_to_tg_with_caption(
    attachment: discord.Attachment, 
    tg_chat_id: int, 
    thread_id: Optional[int],
    caption: str,
    reply_to_id: Optional[int] = None
):
    """Відправляє Discord attachment як фото з caption в Telegram"""
    try:
        data = await attachment.read()
        cache_key = f"attachment_{attachment.id}_{attachment.size}"
        
        # Check cache first
        cached = cache_get(file_cache, cache_key)
        if cached:
            return cached
            
        is_image = (attachment.content_type or "").lower().startswith("image/")
        if not is_image:
            raise ValueError("Attachment is not an image")
            
        max_retries = 3
        retry_count = 0
        while retry_count < max_retries:
            try:
                sent = await telegram_bot.send_photo(
                    chat_id=tg_chat_id,
                    photo=data,
                    message_thread_id=thread_id,
                    caption=caption,
                    parse_mode="HTML",
                    reply_to_message_id=reply_to_id,
                )
                
                # Cache the successful result
                try:
                    cache_set(file_cache, cache_key, sent)
                except Exception as e:
                    logger.warning(f"Failed to cache attachment {cache_key}: {e}")
                    
                return sent
            except RetryAfter as e:
                logger.info(f"Rate limit hit sending photo with caption, retry after {e.retry_after}s")
                await asyncio.sleep(e.retry_after)
                retry_count += 1
            except TimedOut:
                logger.warning(f"Timeout sending photo with caption, retrying...")
                await asyncio.sleep(5)
                retry_count += 1
            except Exception as e:
                logger.error(f"Failed to send photo with caption: {e}", exc_info=True)
                raise
        
        logger.error(f"Failed to send photo with caption after {max_retries} retries")
        raise TelegramError(f"Max retries exceeded for photo with caption")
    
    except Exception as e:
        logger.error(f"Critical error sending photo with caption: {e}", exc_info=True)
        raise

async def _send_text_and_attachments_separately(
    message: discord.Message,
    store: Dict[str, object],
    tg_chat_id: int,
    thread_id: Optional[int],
    reply_to_id: Optional[int],
    text_html: str
):
    """Fallback function to send text and attachments separately (old method)"""
    # Send text first
    if text_html:
        parts = split_html_safely(text_html)
        for i, chunk in enumerate(parts):
            sent = await telegram_bot.send_message(
                chat_id=tg_chat_id,
                text=chunk,
                message_thread_id=thread_id,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_to_message_id=reply_to_id if i == 0 else None,
            )
            if store["text"] is None:
                store["text"] = sent.message_id
            else:
                store["extras"].append(("text", sent.message_id))

    # Send all attachments separately
    for attachment in message.attachments:
        try:
            sent = await send_discord_attachment_to_tg(attachment, tg_chat_id, thread_id)
            kind = "photo" if (attachment.content_type or "").lower().startswith("image/") else "doc"
            store["extras"].append((kind, sent.message_id))
            logger.debug(f"Successfully processed attachment {attachment.filename} → {sent.message_id}")
        except TelegramError as e:
            logger.warning(f"Failed to send attachment {attachment.filename}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error processing attachment {attachment.filename}: {e}", exc_info=True)

# ========================
# Forward declarations for worker-related variables
# ========================
# ========================
# Редагування з дебаунсом + retry/backoff
# ========================
edit_locks = defaultdict(lambda: asyncio.Lock())
last_edit_at: Dict[int, float] = {}
DEBOUNCE_SEC = 1.0

async def safe_edit_text(chat_id: int, msg_id: int, text: str, parse_mode: str = "HTML"):
    lock = edit_locks[msg_id]
    async with lock:
        loop = asyncio.get_running_loop()
        now = loop.time()
        t0 = last_edit_at.get(msg_id, 0.0)
        if now - t0 < DEBOUNCE_SEC:
            await asyncio.sleep(DEBOUNCE_SEC - (now - t0))
        attempts = 0
        while attempts < 3:
            try:
                res = await telegram_bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg_id,
                    text=text,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
                last_edit_at[msg_id] = loop.time()
                return res
            except RetryAfter as ra:
                wait_s = int(getattr(ra, "retry_after", 1)) or 1
                await asyncio.sleep(wait_s)
            except TelegramError as e:
                s = str(e).lower()
                if "message is not modified" in s:
                    last_edit_at[msg_id] = loop.time()
                    return None
                if "locked" in s or "423" in s:
                    await asyncio.sleep(1.0 + attempts * 0.75)
                    attempts += 1
                    continue
                raise
            attempts += 1
        raise TelegramError("edit failed after retries")

# ========================
# Healthcheck і авторестарт
# ========================
async def bot_health_check() -> bool:
    """Перевіряє стан бота"""
    try:
        # Перевірка з'єднання з Telegram з timeout
        try:
            await asyncio.wait_for(telegram_bot.get_me(), timeout=10.0)
        except asyncio.TimeoutError:
            logger.warning("Telegram connection timeout")
            return False
        except Exception as e:
            logger.warning(f"Telegram connection failed: {e}")
            return False
        
        # Перевірка з'єднання з Discord
        if not bot.is_ready():
            logger.warning("Discord bot is not ready")
            return False
            
        # Перевірка активних воркерів
        if not workers_started:
            logger.warning("No active workers")
            return False
            
        # Перевірка черг
        for queue_id, queue in send_queues.items():
            if hasattr(queue, 'qsize'):
                queue_size = queue.qsize()
                if queue_size > 100:  # Якщо черга повідомлень завелика
                    logger.warning(f"Queue {queue_id} size exceeds 100: {queue_size}")
                    return False
                
        # Перевірка використання пам'яті
        memory_usage_ratio = len(message_links) / MAX_LINKS
        if memory_usage_ratio > 0.9:  # Якщо майже вичерпано ліміт
            logger.warning(f"Message links usage high: {len(message_links)}/{MAX_LINKS} ({memory_usage_ratio:.1%})")
            return False
            
        return True
    except Exception as e:
        logger.error(f"Health check failed: {e}", exc_info=True)
        return False

async def health_check_loop():
    """Періодично перевіряє стан бота і перезапускає при потребі"""
    while not stop_event.is_set():
        try:
            await asyncio.sleep(6 * 3600)  # Чекаємо 6 годин
            
            # Перевіряємо чи не зупинено бота
            if stop_event.is_set():
                break
                
            try:
                health_status = await bot_health_check()
                if not health_status:
                    logger.warning("❌ Виявлено проблеми зі станом бота, виконую перезапуск...")
                    stop_event.set()  # Тригеримо перезапуск
                    return
            except Exception as e:
                logger.error(f"❌ Помилка при перевірці стану: {e}", exc_info=True)
                stop_event.set()
                return
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Unexpected error in health check loop: {e}", exc_info=True)
            await asyncio.sleep(300)  # Чекаємо 5 хвилин перед наступною спробою

# ========================
# Команди
# ========================
@bot.command()
async def dedup_stats(ctx):
    """Показує статистику дедуплікації"""
    try:
        processing = len(_processing_messages)
        processed = len(_processed_messages)
        
        embed = discord.Embed(title="🔄 Deduplication Stats", color=discord.Color.green())
        embed.add_field(name="Currently Processing", value=processing, inline=True)
        embed.add_field(name="Total Processed", value=processed, inline=True)
        embed.add_field(name="Message Links", value=len(message_links), inline=True)
        
        await ctx.send(embed=embed)
        
    except Exception as e:
        await ctx.send(f"Error: {e}")

@bot.command()
async def clear_dedup(ctx):
    """Очищає дедуплікатор"""
    try:
        _processing_messages.clear()
        _processed_messages.clear()
        await ctx.send("✅ Дедуплікатор очищено")
        logger.info("Deduplicator cleared by admin command")
    except Exception as e:
        await ctx.send(f"❌ Помилка: {e}")

@bot.command()
async def reload_config(ctx):
    global DIRECT_MAP, PARENT_MAP
    try:
        DIRECT_MAP, PARENT_MAP = load_config()
        await ctx.send(f"✅ Конфіг оновлено! Прямих мапінгів: {len(DIRECT_MAP)}, parent: {len(PARENT_MAP)}")
    except Exception as e:
        await ctx.send(f"❌ Помилка при завантаженні конфігу: {e}")

@bot.command()
async def info(ctx):
    """Показує інформацію про бота"""
    try:
        # Отримуємо статистику про дискорд
        guild_count = len(bot.guilds)
        channel_count = sum(len(guild.channels) for guild in bot.guilds)
        
        # Статистика бота
        bot_info = {
            "Discord Status": "Online" if bot.is_ready() else "Connecting",
            "Guilds": guild_count,
            "Channels": channel_count,
            "Active Workers": len(workers_started),
            "Message Links": len(message_links),
            "Sync Channels": len(DIRECT_MAP)
        }
        
        # Статистика системи
        sys_info = {"Platform": platform.system(), "Python": platform.python_version()}
        
        # Додаємо розширену системну статистику, якщо доступно
        try:
            import psutil  # type: ignore
            process = psutil.Process()
            mem_info = process.memory_info()
            sys_info.update({
                "Memory Usage": f"{mem_info.rss / (1024*1024):.1f} MB",
                "CPU Usage": f"{process.cpu_percent()}%",
                "Uptime": f"{(time() - process.create_time()) / 3600:.1f} hours"
            })
            PSUTIL_AVAILABLE = True
        except ImportError:
            # psutil не встановлено, використовуємо обмежену інформацію
            sys_info["Note"] = "Install psutil for detailed system stats"
            PSUTIL_AVAILABLE = False
        except Exception as e:
            sys_info["System Error"] = str(e)
            PSUTIL_AVAILABLE = False
        
        # Форматуємо повідомлення
        bot_stats = "\n".join(f"**{k}**: {v}" for k, v in bot_info.items())
        sys_stats = "\n".join(f"**{k}**: {v}" for k, v in sys_info.items())
        
        # Додаємо інформацію про Telegram
        try:
            me = await telegram_bot.get_me()
            tg_info = f"**Telegram Bot**: @{me.username} ({me.first_name})"
        except Exception as e:
            tg_info = f"**Telegram Status**: Error ({str(e)})"
        
        # Відправляємо повідомлення з форматуванням
        embed = discord.Embed(title="Bot Information", color=discord.Color.blue())
        embed.add_field(name="Bot Status", value=bot_stats, inline=False)
        embed.add_field(name="Telegram", value=tg_info, inline=False)
        embed.add_field(name="System", value=sys_stats, inline=False)
        embed.set_footer(text=f"Generated at {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        
        await ctx.send(embed=embed)
    except Exception as e:
        await ctx.send(f"Error retrieving bot information: {str(e)}")
        logger.error(f"Error in info command: {e}", exc_info=True)

@bot.command()
async def check_health(ctx):
    """Перевіряє стан бота та з'єднання"""
    result = await bot_health_check()
    if result:
        await ctx.send("✅ Бот функціонує нормально, всі системи онлайн")
    else:
        await ctx.send("⚠️ Виявлено проблеми зі станом бота")
        
    # Додаткова інформація про з'єднання
    try:
        me = await telegram_bot.get_me()
        await ctx.send(f"✅ З'єднання з Telegram активне (бот {me.full_name})")
    except Exception as e:
        await ctx.send(f"❌ Помилка з'єднання з Telegram: {e}")

@bot.command()
async def clean_invalid(ctx):
    """Очищує недійсні зв'язки"""
    count = 0
    for k, v in list(message_links.items()):
        try:
            tg_chat_id = int(v["tg_chat_id"])
            if v.get("text"):
                msg_id = int(v["text"])
            if not (v.get("text") or v.get("extras")):
                message_links.pop(k)
                count += 1
        except (ValueError, KeyError):
            message_links.pop(k)
            count += 1
    save_message_links()
    await ctx.send(f"✅ Очищено {count} недійсних зв'язків")

@bot.command()
async def backup_links(ctx):
    """Створює резервну копію зв'язків"""
    try:
        backup_file = LINKS_PATH + f".backup-{int(time())}"
        with open(LINKS_PATH, "r", encoding="utf-8") as f:
            data = f.read()
        with open(backup_file, "w", encoding="utf-8") as f:
            f.write(data)
        await ctx.send(f"✅ Створено резервну копію: {backup_file}")
    except Exception as e:
        await ctx.send(f"❌ Помилка створення резервної копії: {e}")

@bot.command()
async def filter_messages(ctx, channel_id: str, days: int = 7):
    """Фільтрує повідомлення за останні N днів"""
    try:
        ch_id = int(channel_id)
        ch = bot.get_channel(ch_id)
        if not ch:
            await ctx.send("❌ Канал не знайдено")
            return
            
        start_time = discord.utils.utcnow() - datetime.timedelta(days=days)
        count = 0
        async for msg in ch.history(after=start_time):
            if msg.id in message_links:
                count += 1
                
        await ctx.send(f"📊 Знайдено {count} повідомлень за останні {days} днів")
    except ValueError:
        await ctx.send("❌ Неправильний формат ID каналу")
    except Exception as e:
        await ctx.send(f"❌ Помилка: {e}")

@bot.command()
async def check_permissions(ctx):
    """Перевіряє права бота в Telegram чатах"""
    results = []
    for ch_id, (tg_chat_id, _) in DIRECT_MAP.items():
        try:
            member = await telegram_bot.get_chat_member(tg_chat_id, telegram_bot.id)
            perms = []
            if member.can_delete_messages:
                perms.append("видалення")
            if member.can_post_messages:
                perms.append("відправка")
            if member.can_edit_messages:
                perms.append("редагування")
            results.append(f"Chat {tg_chat_id}: {', '.join(perms)}")
        except Exception as e:
            results.append(f"Chat {tg_chat_id}: ❌ {e}")
    
    await ctx.send("📊 Права бота:\n" + "\n".join(results))

@bot.command()
async def monitor(ctx, duration: int = 60):
    """Відображає моніторинг бота в реальному часі"""
    if duration < 10 or duration > 600:
        await ctx.send("❌ Тривалість моніторингу має бути від 10 до 600 секунд")
        return
        
    await ctx.send(f"📊 Початок моніторингу на {duration} секунд...")
    
    start_time = time()
    start_messages = len(message_links)
    new_messages = 0  # Initialize counter
    
    # Створюємо початкове повідомлення статистики
    embed = discord.Embed(title="🔍 Real-time Bot Monitoring", color=discord.Color.green())
    status_message = await ctx.send(embed=embed)
    
    try:
        while time() - start_time < duration:
            current_time = time() - start_time
            current_messages = len(message_links)
            new_messages = current_messages - start_messages
            
            # Статистика черг
            queue_stats = []
            for ch_id, queue in send_queues.items():
                if queue.qsize() > 0:
                    queue_stats.append(f"CH {ch_id}: {queue.qsize()}")
            
            queue_info = ", ".join(queue_stats) if queue_stats else "Empty"
            
            # Статистика кешу
            cache_stats = {
                "Messages": len(message_cache) if hasattr(message_cache, '__len__') else 0,
                "Files": len(file_cache) if hasattr(file_cache, '__len__') else 0,
                "Users": len(user_cache) if hasattr(user_cache, '__len__') else 0,
                "Routes": len(route_cache) if hasattr(route_cache, '__len__') else 0
            }
            
            # Оновлюємо embed
            embed = discord.Embed(title="🔍 Real-time Bot Monitoring", color=discord.Color.green())
            embed.add_field(name="⏱️ Runtime", value=f"{current_time:.1f}s / {duration}s", inline=True)
            embed.add_field(name="📨 New Messages", value=f"{new_messages}", inline=True)
            embed.add_field(name="👥 Active Workers", value=f"{len(workers_started)}", inline=True)
            embed.add_field(name="📋 Queue Status", value=queue_info[:100], inline=False)
            
            cache_info = " | ".join(f"{k}: {v}" for k, v in cache_stats.items())
            embed.add_field(name="💾 Cache Stats", value=cache_info, inline=False)
            
            # Статистика продуктивності
            messages_per_sec = new_messages / current_time if current_time > 0 else 0
            embed.add_field(name="⚡ Performance", value=f"{messages_per_sec:.2f} msg/s", inline=True)
            
            embed.set_footer(text=f"Updated: {datetime.datetime.now().strftime('%H:%M:%S')}")
            
            await status_message.edit(embed=embed)
            await asyncio.sleep(5)  # Оновлюємо кожні 5 секунд
            
    except Exception as e:
        await ctx.send(f"❌ Помилка під час моніторингу: {e}")
        logger.error(f"Monitoring error: {e}", exc_info=True)
    finally:
        # Фінальна статистика
        final_embed = discord.Embed(title="📊 Monitoring Complete", color=discord.Color.blue())
        final_embed.add_field(name="Duration", value=f"{duration}s", inline=True)
        final_embed.add_field(name="Messages Processed", value=f"{new_messages}", inline=True)
        avg_rate = new_messages/duration if duration > 0 else 0
        final_embed.add_field(name="Average Rate", value=f"{avg_rate:.2f} msg/s", inline=True)
        await status_message.edit(embed=final_embed)

@bot.command()
async def clear_cache(ctx):
    """Очищує кеші бота"""
    try:
        # Збираємо статистику перед очищенням
        before_stats = {
            "Messages": len(message_cache) if hasattr(message_cache, '__len__') else 0,
            "Files": len(file_cache) if hasattr(file_cache, '__len__') else 0,
            "Users": len(user_cache) if hasattr(user_cache, '__len__') else 0,
            "Routes": len(route_cache) if hasattr(route_cache, '__len__') else 0
        }
        
        # Очищуємо кеші
        cache_clear_all()
        
        # Повідомляємо про результат
        stats_text = " | ".join(f"{k}: {v}" for k, v in before_stats.items())
        await ctx.send(f"✅ Кеші очищено\n📊 Було очищено: {stats_text}")
        logger.info(f"Caches cleared by user command: {before_stats}")
    except Exception as e:
        await ctx.send(f"❌ Помилка очищення кешу: {e}")
@bot.command()
async def emergency_stop(ctx):
    """Аварійна зупинка бота"""
    await ctx.send("🚨 Ініціюю аварійну зупинку бота...")
    
    try:
        # Зберігаємо дані перед зупинкою
        save_message_links()
        save_checkpoints()
        
        await ctx.send("💾 Дані збережено")
        
        # Зупиняємо всі воркери
        for channel_id in list(workers_started.keys()):
            workers_started[channel_id] = False
            
        await ctx.send("🛑 Воркери зупинено")
        
        # Тригеримо зупинку
        stop_event.set()
        
        await ctx.send("✅ Аварійна зупинка ініційована. Бот вимкнеться через кілька секунд.")
        logger.warning("Emergency stop initiated by user command")
    except Exception as e:
        await ctx.send(f"❌ Помилка при аварійній зупинці: {e}")
        logger.error(f"Error during emergency stop: {e}", exc_info=True)

@bot.command()
async def save_data(ctx):
    """Зберігає всі дані бота"""
    try:
        # Зберігаємо лінки повідомлень
        save_message_links()
        links_count = len(message_links)
        
        # Зберігаємо чекпоінти
        save_checkpoints()
        checkpoints_count = len(checkpoints)
        
        await ctx.send(f"✅ Дані збережено:\n📨 Message links: {links_count}\n📍 Checkpoints: {checkpoints_count}")
        logger.info(f"Data saved by user command: {links_count} links, {checkpoints_count} checkpoints")
    except Exception as e:
        await ctx.send(f"❌ Помилка збереження даних: {e}")
@bot.command()
async def help_setup(ctx):
    """Показує інформацію про налаштування бота"""
    embed = discord.Embed(title="🔧 Bot Setup Information", color=discord.Color.blue())
    
    # Required dependencies
    required_deps = [
        "discord.py>=2.3.0",
        "python-telegram-bot>=20.0", 
        "python-dotenv>=1.0.0",
        "pyyaml>=6.0",
        "aiohttp>=3.8.0",
        "httpx>=0.24.0"
    ]
    
    # Optional dependencies
    optional_deps = [
        "cachetools>=5.0.0  # Better caching performance",
        "pillow>=10.0.0     # Enhanced image processing", 
        "psutil>=5.9.0      # System monitoring in !info"
    ]
    
    embed.add_field(
        name="📦 Required Dependencies", 
        value="```\n" + "\n".join(required_deps) + "\n```",
        inline=False
    )
    
    embed.add_field(
        name="🎯 Optional Dependencies",
        value="```\n" + "\n".join(optional_deps) + "\n```", 
        inline=False
    )
    
    # Installation commands
    install_required = "pip install discord.py python-telegram-bot python-dotenv pyyaml aiohttp httpx"
    install_all = install_required + " cachetools pillow psutil"
    
    embed.add_field(
        name="⚡ Install Required Only",
        value=f"```bash\n{install_required}\n```",
        inline=False
    )
    
    embed.add_field(
        name="🚀 Install All (Recommended)",
        value=f"```bash\n{install_all}\n```",
        inline=False
    )
    
    # Current status
    status_info = []
    status_info.append(f"Caching: {'✅ Enabled' if CACHING_ENABLED else '❌ Basic (install cachetools)'}")
    
    try:
        import psutil  # type: ignore
        status_info.append("System Monitoring: ✅ Available")
    except ImportError:
        status_info.append("System Monitoring: ❌ Limited (install psutil)")
        
    try:
        from PIL import Image  # type: ignore
        status_info.append("Image Processing: ✅ Enhanced")
    except ImportError:
        status_info.append("Image Processing: ❌ Basic (install pillow)")
    
    embed.add_field(
        name="📊 Current Status",
        value="\n".join(status_info),
        inline=False
    )
    
    embed.set_footer(text="Use !info to see detailed bot information")
    await ctx.send(embed=embed)

@bot.command()
async def clear_links(ctx):
    """Очищає всі зв'язки між повідомленнями Discord і Telegram"""
    global message_links
    message_links.clear()
    save_message_links()
    await ctx.send("✅ Всі зв'язки очищено. Тепер можна запустити !resync_channel для створення нових зв'язків")

@bot.command()
async def cleanup(ctx, days: int = 7):
    """Очищує старі повідомлення з кешу"""
    try:
        current_time = time()
        cutoff = current_time - (days * 24 * 3600)
        removed = 0
        for msg_id, data in list(message_links.items()):
            if data.get("timestamp", current_time) < cutoff:
                message_links.pop(msg_id, None)
                removed += 1
        save_message_links()
        await ctx.send(f"✅ Видалено {removed} старих повідомлень з кешу")
    except Exception as e:
        await ctx.send(f"❌ Помилка очищення: {e}")

@bot.command()
async def resync(ctx, channel_id: str = ""):
    """Виконує синхронізацію заданого каналу або всіх каналів"""
    await ctx.send("🔄 Запуск синхронізації...")
    
    if not channel_id or channel_id.lower() == "all":
        # Запускаємо синхронізацію всіх каналів
        await ctx.send("🔍 Почато синхронізацію всіх каналів")
        asyncio.create_task(resync_and_report(ctx, None))
    else:
        try:
            discord_channel_id = int(channel_id)
            if discord_channel_id not in DIRECT_MAP:
                await ctx.send(f"❌ Канал {discord_channel_id} не знайдено в конфігурації")
                return
            await ctx.send(f"🔍 Почато синхронізацію каналу {discord_channel_id}")
            asyncio.create_task(resync_and_report(ctx, discord_channel_id))
        except ValueError:
            await ctx.send("❌ Неправильний формат ID каналу. Використовуйте числовий ID або 'all'")

async def resync_and_report(ctx, channel_id: Optional[int] = None):
    """Виконує синхронізацію та звітує про результати"""
    try:
        if channel_id is None:
            # Синхронізуємо всі канали
            channels_to_sync = [(ch_id, route) for ch_id, route in DIRECT_MAP.items()]
            await ctx.send(f"Почато синхронізацію {len(channels_to_sync)} каналів")
            total_msgs = 0
            
            for discord_channel_id, route in channels_to_sync:
                msg_count = await resync_single_channel(ctx, discord_channel_id)
                if msg_count > 0:
                    total_msgs += msg_count
                    
            await ctx.send(f"✅ Синхронізацію всіх каналів завершено! Всього оброблено: {total_msgs} повідомлень")
        else:
            # Синхронізуємо один канал
            msg_count = await resync_single_channel(ctx, channel_id)
            await ctx.send(f"✅ Синхронізацію каналу завершено! Оброблено: {msg_count} повідомлень")
    except Exception as e:
        await ctx.send(f"❌ Помилка при синхронізації: {e}")
        logger.error(f"Error during resync: {e}", exc_info=True)

async def resync_single_channel(ctx, discord_channel_id: int) -> int:
    """Синхронізує один канал і повертає кількість оброблених повідомлень"""
    ch = bot.get_channel(discord_channel_id)
    if not isinstance(ch, (discord.TextChannel, discord.Thread)):
        await ctx.send(f"⚠️ Пропускаю {discord_channel_id}: неправильний тип каналу")
        return 0
        
    await ctx.send(f"🔄 Почато синхронізацію каналу {ch.name}")
    
    messages = []
    try:
        async for m in ch.history(limit=None, oldest_first=True):
            if not m.author.bot:
                messages.append(m)
                
        total = len(messages)
        await ctx.send(f"Знайдено {total} повідомлень для синхронізації")
        
        # Звітуємо про прогрес кожні 10%
        progress_points = max(1, total // 10)
        
        for idx, m in enumerate(messages, 1):
            try:
                if m.id not in message_links:  # Синхронізуємо тільки нові повідомлення
                    route = route_for_message(m)
                    if route:
                        await _process_one_discord_message(m)
                        
                # Звітуємо про прогрес
                if idx % progress_points == 0:
                    progress = idx / total * 100
                    await ctx.send(f"⏳ Прогрес: {progress:.1f}% ({idx}/{total})")
                    
            except telegram.error.RetryAfter as e:
                retry_after = e.retry_after if hasattr(e, 'retry_after') else 30
                await ctx.send(f"⚠️ Досягнуто ліміт запитів, чекаємо {retry_after} секунд...")
                await asyncio.sleep(retry_after)
                # Повторна спроба
                if m.id not in message_links:
                    route = route_for_message(m)
                    if route:
                        await _process_one_discord_message(m)
            except Exception as e:
                logger.error(f"Error processing message {m.id}: {e}", exc_info=True)
                
        return total
    except Exception as e:
        await ctx.send(f"❌ Помилка при синхронізації каналу {ch.name}: {e}")
        logger.error(f"Error syncing channel {discord_channel_id}: {e}", exc_info=True)
        return 0

@bot.command()
async def resync_channel(ctx, channel_id: str, force: bool = False):
    """
    Синхронізує всі повідомлення з Discord в Telegram у хронологічному порядку.
    Використання:
        !resync_channel <discord_channel_id> - синхронізувати конкретний канал
        !resync_channel all - синхронізувати всі канали з конфігу
        !resync_channel <channel_id> true - примусова повна синхронізація (навіть для існуючих повідомлень)
    """
    channels_to_sync = []
    if channel_id.lower() == "all":
        channels_to_sync = [(ch_id, route) for ch_id, route in DIRECT_MAP.items()]
        if not channels_to_sync:
            await ctx.send("❌ Немає каналів для синхронізації у конфігу")
            return
    else:
        try:
            discord_channel_id = int(channel_id)
            route = DIRECT_MAP.get(discord_channel_id)
            if not route:
                await ctx.send("❌ Канал не знайдено у конфігу")
                return
            channels_to_sync = [(discord_channel_id, route)]
        except ValueError:
            await ctx.send("❌ Неправильний формат ID каналу")
            return

    # Apply strict no-resend policy if enabled
    effective_force = False if strict_no_resend_enabled() else force

    for discord_channel_id, (tg_chat_id, thread_id) in channels_to_sync:
        ch = bot.get_channel(discord_channel_id)
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            await ctx.send(f"⚠️ Пропускаю {discord_channel_id}: неправильний тип каналу")
            continue

        await ctx.send(f"🔄 Починаю синхронізацію каналу {ch.name} → TG {tg_chat_id}")
        try:
            msg_count = 0
            messages = []
            async for m in ch.history(limit=None, oldest_first=True):
                if not m.author.bot:
                    messages.append(m)
            
            total = len(messages)
            await ctx.send(f"Знайдено {total} повідомлень для синхронізації")

            # Track messages we've processed in this session
            processed_ids = set()
            
            # Відправляємо всі повідомлення по черзі
            for m in messages:
                if m.id in processed_ids:
                    print(f"⏭️ Пропускаю дублікат повідомлення {m.id}")
                    continue
                    
                processed_ids.add(m.id)
                # Захист від повторного надсилання: якщо вже є лінк і не force — пропускаємо
                if m.id in message_links and not effective_force:
                    continue
                # Якщо force=True — видаляємо старі TG-повідомлення і відправляємо заново
                if m.id in message_links and effective_force:
                    try:
                        link = message_links[m.id]
                        if link.get("text"):
                            try:
                                await telegram_bot.delete_message(
                                    chat_id=int(link["tg_chat_id"]), 
                                    message_id=int(link["text"])
                                )
                            except Exception:
                                pass
                        for _, msg_id in link.get("extras", []):
                            try:
                                await telegram_bot.delete_message(
                                    chat_id=int(link["tg_chat_id"]), 
                                    message_id=int(msg_id)
                                )
                            except Exception:
                                pass
                        message_links.pop(m.id, None)
                    except Exception as e:
                        print(f"⚠️ Помилка видалення старого повідомлення {m.id}: {e}")

                route = route_for_message(m)
                if route:
                    tg_chat_id, thread_id = route
                    # Відправка тексту
                    if m.content:
                        text_html = discord_to_html(m.content, m)
                        parts = split_html_safely(text_html)
                        for chunk in parts:
                            try:
                                sent = await telegram_bot.send_message(
                                    chat_id=tg_chat_id,
                                    text=chunk,
                                    message_thread_id=thread_id,
                                    parse_mode="HTML",
                                    disable_web_page_preview=True
                                )
                                print(f"✅ Переслано текстове повідомлення {m.id} → {sent.message_id}")
                                await asyncio.sleep(2.0)  # Затримка між повідомленнями щоб уникнути спам-контролю
                            except telegram.error.RetryAfter as e:
                                retry_after = e.retry_after if hasattr(e, 'retry_after') else 30
                                print(f"⚠️ Спам-контроль, чекаємо {retry_after} секунд...")
                                await asyncio.sleep(retry_after)
                                # Повторна спроба
                                sent = await telegram_bot.send_message(
                                    chat_id=tg_chat_id,
                                    text=chunk,
                                    message_thread_id=thread_id,
                                    parse_mode="HTML",
                                    disable_web_page_preview=True
                                )
                                print(f"✅ Переслано текстове повідомлення {m.id} → {sent.message_id}")
                            except Exception as e:
                                print(f"❌ Помилка відправки тексту: {e}")
                    
                    # Відправка вкладень
                    for attachment in m.attachments:
                        try:
                            sent = await send_discord_attachment_to_tg(attachment, tg_chat_id, thread_id)
                            print(f"✅ Переслано вкладення {attachment.filename} → {sent.message_id}")
                            await asyncio.sleep(2.0)  # Затримка між вкладеннями
                        except telegram.error.RetryAfter as e:
                            retry_after = e.retry_after if hasattr(e, 'retry_after') else 30
                            print(f"⚠️ Спам-контроль для вкладення, чекаємо {retry_after} секунд...")
                            await asyncio.sleep(retry_after)
                            # Повторна спроба
                            sent = await send_discord_attachment_to_tg(attachment, tg_chat_id, thread_id)
                            print(f"✅ Переслано вкладення {attachment.filename} → {sent.message_id}")
                        except Exception as e:
                            print(f"❌ Помилка відправки вкладення {attachment.filename}: {e}")
                
                msg_count += 1
                progress = progress_bar(msg_count, total)
                print(f"\r📊 Прогрес: {progress}", end="", flush=True)
                if msg_count % 10 == 0:  # Оновлюємо статус кожні 10 повідомлень
                    await ctx.send(f"⏳ Прогрес: {progress}")

            await ctx.send(f"✅ Синхронізацію каналу {ch.name} завершено! Всього відправлено: {msg_count}")
        except Exception as e:
            await ctx.send(f"⚠️ Помилка синхронізації каналу {ch.name}: {e}")
            continue

    if channel_id.lower() == "all":
        await ctx.send("🎉 Синхронізацію всіх каналів завершено!")

# ========================
# Reply target у TG
# ========================
def _resolve_reply_to_tg_id(message: discord.Message) -> Optional[int]:
    ref = message.reference
    if not ref or not isinstance(ref.resolved, discord.Message):
        return None
    parent = ref.resolved
    link = message_links.get(parent.id)
    if not link:
        return None
    return link.get("text") or (link["extras"][0][1] if link.get("extras") else None)  # type: ignore

# ========================
# Черги та воркери по каналах
# ========================
def _get_queue(channel_id: int) -> asyncio.Queue:
    q = send_queues.get(channel_id)
    if q is None:
        q = asyncio.Queue()
        send_queues[channel_id] = q
    return q

async def _channel_worker(channel_id: int):
    q = _get_queue(channel_id)
    batch = []
    batch_timeout = 0.5  # Зменшений таймаут для швидшої обробки
    batch_size = 10  # Збільшений розмір батчу для кращої продуктивності
    
    # Створюємо пул семафорів для контролю конкурентності
    semaphore = asyncio.Semaphore(3)  # Максимум 3 паралельних операції
    
    while True:
        try:
            # Перевірка чи зупинено бота
            if stop_event.is_set():
                break
                
            batch = []
            try:
                # Отримуємо перше повідомлення
                first = await asyncio.wait_for(q.get(), timeout=batch_timeout)
                batch.append(first)  # (msg, is_backfill)

                # Збираємо додаткові повідомлення для батчу
                while len(batch) < batch_size:
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=0.1)
                        batch.append(item)
                    except asyncio.TimeoutError:
                        break
                        
            except asyncio.TimeoutError:
                if not batch:  # Якщо батч пустий - продовжуємо чекати
                    continue

            # Обробляємо кожне повідомлення в батчі окремо
            for msg, _is_backfill in batch:
                prev_id = last_processed_id.get(channel_id)
                if prev_id is not None and prev_id != msg.id:
                    waited = 0.0
                    while prev_id not in message_links and waited < 3.0:
                        await asyncio.sleep(0.5)
                        waited += 0.5
                    
                flood_control_count = 0

                try:
                    async with semaphore:  # Використовуємо семафор для обмеження паралельності
                        max_retries = 3
                        retry_delay = 1.0
                        for attempt in range(max_retries):
                            try:
                                await _process_one_discord_message(msg)
                                flood_control_count = 0  # Reset counter on success
                                break
                            except telegram.error.TimedOut:
                                if attempt == max_retries - 1:
                                    raise
                                await asyncio.sleep(retry_delay * (attempt + 1))
                            except RetryAfter as e:
                                flood_control_count += 1
                                if flood_control_count >= 3:  # If hit flood control 3 times
                                    print("Flood control limit reached, restarting in 30 seconds...")
                                    await asyncio.sleep(30)
                                    # Trigger restart
                                    stop_event.set()
                                    return
                                retry_after = e.retry_after if hasattr(e, 'retry_after') else 30
                                await asyncio.sleep(retry_after)
                                continue
                    last_processed_id[channel_id] = msg.id
                except Exception as e:
                    error_msg = f"Error processing message {msg.id} in channel {channel_id}: {e}"
                    print(error_msg)
                    logger.error(error_msg, exc_info=True)
                finally:
                    # Позначаємо завершення для цього повідомлення
                    try:
                        q.task_done()
                    except ValueError as e:
                        # task_done() викликано більше разів ніж було отримано завдань
                        logger.warning(f"Task done called too many times for channel {channel_id}: {e}")
                    except Exception as e:
                        logger.error(f"Unexpected error in task_done for channel {channel_id}: {e}")
        except Exception as e:
            logger.error(f"Critical error in channel worker {channel_id}: {e}", exc_info=True)
            await asyncio.sleep(5)  # Avoid tight loop on persistent errors

async def ensure_worker_for_channel(channel_id: int):
    """Запускає воркер для каналу, якщо він ще не запущений"""
    if not workers_started[channel_id]:
        workers_started[channel_id] = True
        task = asyncio.create_task(_channel_worker(channel_id))
        # Додаємо обробку виключень для таску
        task.add_done_callback(lambda t: handle_worker_exception(t, channel_id))
        logger.info(f"Started worker for channel {channel_id}")
        
def handle_worker_exception(task, channel_id):
    """Обробляє виключення в завершених тасках воркерів"""
    try:
        task.result()  # Перевіряємо чи воркер завершився з помилкою
    except asyncio.CancelledError:
        logger.info(f"Worker for channel {channel_id} was cancelled")
    except Exception as e:
        logger.error(f"Worker for channel {channel_id} crashed with error: {e}", exc_info=True)
        # Позначаємо воркер як зупинений
        workers_started[channel_id] = False
        
        # Якщо бот не зупиняється, перезапускаємо воркер
        if not stop_event.is_set():
            logger.info(f"Attempting to restart worker for channel {channel_id}")
            # Встановлюємо затримку перед перезапуском
            asyncio.create_task(delay_and_restart_worker(channel_id))
            
async def delay_and_restart_worker(channel_id: int):
    """Очікує деякий час і перезапускає воркер"""
    await asyncio.sleep(5)  # Затримка перед перезапуском
    if not stop_event.is_set():
        await ensure_worker_for_channel(channel_id)

# ========================
# Обробка одного Discord-повідомлення
# ========================
async def _process_one_discord_message(message: discord.Message):
    start_time = time()
    message_id = message.id
    
    # Перевіряємо дублікати
    if message_id in message_links:
        # Вже збережений як відправлений – не пересилаємо
        return
    if not can_process_message(message_id):
        logger.debug(f"⏭️ Пропускаю повідомлення {message_id} - вже обробляється")
        return
    
    try:
        log_progress(f"📝 Обробка повідомлення {message_id} від {message.author.name}", end="\r")
        if message_id in message_links:
            log_progress(f"⏭️ Пропускаю повідомлення {message_id} - вже існує", end="\r")
            mark_message_done(message_id)
            return
            
        route = route_for_message(message)
        if not route:
            update_checkpoint(message.channel.id, message_id)
            mark_message_done(message_id)
            return

        tg_chat_id, thread_id = route
        store: Dict[str, object] = {
            "discord_channel_id": message.channel.id,
            "tg_chat_id": tg_chat_id,
            "thread_id": thread_id,
            "text": None,
            "extras": [],
            "timestamp": time()
        }

        reply_to_id = _resolve_reply_to_tg_id(message)

        # Обробка повідомлень з фото та текстом разом
        text_html = discord_to_html(message.content or "", message) if message.content else ""
        
        # Розділяємо вкладення на зображення та інші файли
        image_attachments: List[discord.Attachment] = []
        other_attachments: List[discord.Attachment] = []
        
        for attachment in message.attachments:
            is_image = (attachment.content_type or "").lower().startswith("image/")
            if is_image:
                image_attachments.append(attachment)
            else:
                other_attachments.append(attachment)
        
        # Якщо є зображення - обробляємо їх
        if image_attachments:
            try:
                # Простий варіант - відправляємо кожне зображення окремо
                for attachment in image_attachments:
                    try:
                        data = await attachment.read()
                        sent = await send_to_tg_simple(tg_chat_id, attachment.filename, data, thread_id, reply_to_id)
                        if sent:
                            store["extras"].append(("photo", sent.message_id))
                    except Exception as e:
                        logger.error(f"Failed to send image {attachment.filename}: {e}")
            except Exception as e:
                logger.error(f"Error processing images: {e}")
        
        # Обробляємо інші файли
        for attachment in other_attachments:
            try:
                data = await attachment.read()
                sent = await send_to_tg_simple(tg_chat_id, attachment.filename, data, thread_id, reply_to_id)
                if sent:
                    kind = "photo" if (attachment.content_type or "").lower().startswith("image/") else "doc"
                    store["extras"].append((kind, sent.message_id))
            except Exception as e:
                logger.error(f"Failed to send attachment {attachment.filename}: {e}")
        
        # Відправляємо текст якщо є
        if text_html:
            try:
                # Текстовий дедуп по темі: якщо такий текст вже був у цій темі – пропускаємо
                hashes = store.setdefault("text_hashes", [])  # type: ignore
                if not isinstance(hashes, list):
                    hashes = []
                    store["text_hashes"] = hashes  # type: ignore

                thash = _text_hash(text_html)
                key = _index_key(tg_chat_id, thread_id)
                if thash in text_dedup_index[key]:
                    logger.info(f"⏭️ Text duplicate detected in topic {key}, skipping send for Discord {message_id}")
                else:
                    sent = await send_text_to_tg(tg_chat_id, text_html, thread_id, reply_to_id)
                    if sent:
                        store["text"] = sent.message_id
                        text_dedup_index[key].add(thash)
                        hashes.append(thash)
            except Exception as e:
                logger.error(f"Failed to send text: {e}")
        
        # Зберігаємо результат
        if text_html or image_attachments or other_attachments:
            message_links[message_id] = store
            save_message_links()

        update_checkpoint(message.channel.id, message_id)
        mark_message_done(message_id)
        
        # Performance timing
        processing_time = time() - start_time
        if processing_time > 5.0:
            logger.info(f"⏱️ Slow message processing: {message_id} took {processing_time:.2f}s")

    except Exception as e:
        logger.error(f"Critical error processing message {message_id}: {e}", exc_info=True)
        mark_message_done(message_id)
        raise


@bot.event
async def on_ready():
    logger.info("🚀 Бот запущено, починаю ініціалізацію...")
    
    try:
        # Clear cache on startup
        cache_clear_all()
        
        # Initialize workers for each channel in the config
        for ch_id in DIRECT_MAP.keys():
            try:
                await ensure_worker_for_channel(ch_id)
                logger.info(f"Started worker for channel {ch_id}")
            except Exception as e:
                logger.error(f"Failed to start worker for channel {ch_id}: {e}", exc_info=True)
        
        # Check if we should do a full resync (only on first run or with environment flag)
        do_full_resync = os.environ.get("FORCE_FULL_RESYNC", "").lower() in ("1", "true", "yes")
        
        if do_full_resync:
            logger.info("Starting full automatic resync of all channels")
            asyncio.create_task(full_resync_all_channels())
        else:
            logger.info("Skipping full automatic resync (set FORCE_FULL_RESYNC=1 to enable)")
            # Run conditional backfill once on startup
            days = get_backfill_days(default=5)
            asyncio.create_task(startup_backfill_if_needed(days))
            
        logger.info("Bot initialization complete")
    except Exception as e:
        logger.error(f"Error during on_ready initialization: {e}", exc_info=True)
        
async def startup_backfill_if_needed(days: int = 5):
    """On startup, for each mapped channel, check if we have recent links within the
    last `days` days; if not, backfill that time window in chronological order.

    Note: Telegram Bot API does not allow reading arbitrary chat history, so we use our
    local `message_links` timestamps as the source of truth to detect prior sync.
    """
    global startup_backfill_done
    if startup_backfill_done:
        return
    startup_backfill_done = True

    try:
        threshold_ts = time() - days * 24 * 3600
        logger.info(f"🕘 Startup backfill check: window = last {days} days")

        for discord_channel_id, (tg_chat_id, thread_id) in DIRECT_MAP.items():
            try:
                # Check if we already have recent links for this mapping
                has_recent = False
                for _dmsg_id, link in message_links.items():
                    if (
                        link.get("discord_channel_id") == discord_channel_id
                        and link.get("tg_chat_id") == tg_chat_id
                        and float(link.get("timestamp", 0)) >= threshold_ts
                    ):
                        has_recent = True
                        break

                if has_recent:
                    logger.info(f"⏭️ Backfill skip for channel {discord_channel_id}: recent links found")
                    continue

                ch = bot.get_channel(discord_channel_id)
                if not isinstance(ch, (discord.TextChannel, discord.Thread)):
                    logger.warning(f"⚠️ Skipping backfill: {discord_channel_id} is not a text channel/thread")
                    continue

                logger.info(f"🔄 Backfilling last {days} days for channel {discord_channel_id} → TG {tg_chat_id}")

                # Collect Discord messages from the time window in chronological order
                start_time = discord.utils.utcnow() - datetime.timedelta(days=days)
                messages: List[discord.Message] = []
                async for m in ch.history(after=start_time, oldest_first=True):
                    if not m.author.bot:
                        messages.append(m)

                total = len(messages)
                if total == 0:
                    logger.info(f"✅ No messages to backfill for channel {discord_channel_id}")
                    continue

                logger.info(f"📥 Will backfill {total} messages for channel {discord_channel_id}")
                for idx, m in enumerate(messages, 1):
                    try:
                        # Якщо вже відправлено раніше – пропускаємо
                        if m.id in message_links:
                            continue
                        # Process using existing pipeline
                        await _process_one_discord_message(m)
                        if idx % 20 == 0:
                            logger.info(f"Progress: {idx}/{total} for channel {discord_channel_id}")
                        # Gentle pacing to avoid rate limits
                        await asyncio.sleep(1.0)
                    except telegram.error.RetryAfter as e:
                        wait_s = getattr(e, "retry_after", 30) or 30
                        logger.info(f"⏳ Rate limited during backfill, waiting {wait_s}s...")
                        await asyncio.sleep(wait_s)
                        if m.id not in message_links:
                            await _process_one_discord_message(m)
                    except Exception as e:
                        logger.error(f"❌ Backfill error on message {m.id} in channel {discord_channel_id}: {e}", exc_info=True)

                logger.info(f"✅ Backfill complete for channel {discord_channel_id}")
            except Exception as e:
                logger.error(f"❌ Backfill failed for channel {discord_channel_id}: {e}", exc_info=True)

        logger.info("🎉 Startup backfill check completed")
    except Exception as e:
        logger.error(f"Critical error in startup backfill: {e}", exc_info=True)
        
async def full_resync_all_channels():
    """Виконує повну синхронізацію всіх каналів"""
    try:
        # Get channels to sync from config
        channels_to_sync = [(ch_id, route) for ch_id, route in DIRECT_MAP.items()]
        logger.info(f"Starting full resync of {len(channels_to_sync)} channels")
        
        for discord_channel_id, (tg_chat_id, thread_id) in channels_to_sync:
            try:
                ch = bot.get_channel(discord_channel_id)
                if not isinstance(ch, (discord.TextChannel, discord.Thread)):
                    logger.warning(f"⚠️ Skipping {discord_channel_id}: not a text channel or thread")
                    continue
                
                logger.info(f"🔄 Starting sync of channel {ch.name} → TG {tg_chat_id}")
                messages = []
                msg_count = 0
                
                # Collect messages
                logger.info("📥 Collecting messages from Discord...")
                async for m in ch.history(limit=None, oldest_first=True):
                    if not m.author.bot:
                        messages.append(m)
                        msg_count += 1
                        if msg_count % 100 == 0:
                            log_progress(f"📥 Collected {msg_count} messages...", end="\r")
                            
                total = len(messages)
                logger.info(f"✅ Found {total} messages in channel {ch.name}")
                
                # Process messages with rate limiting
                processed_ids = set()
                for idx, m in enumerate(messages, 1):
                    try:
                        # Захист від повторної відправки
                        if m.id in processed_ids or m.id in message_links:
                            continue
                            
                        processed_ids.add(m.id)
                        
                        route = route_for_message(m)
                        if not route:
                            continue
                            
                        await _process_one_discord_message(m)
                        
                        # Log progress
                        if idx % 10 == 0:
                            progress = idx / total * 100
                            logger.info(f"Progress: {progress:.1f}% ({idx}/{total})")
                        
                        # Prevent rate limiting
                        await asyncio.sleep(2.0)
                        
                    except telegram.error.RetryAfter as e:
                        retry_after = e.retry_after if hasattr(e, 'retry_after') else 30
                        logger.warning(f"⚠️ Rate limit reached, waiting {retry_after} seconds...")
                        await asyncio.sleep(retry_after)
                        # Retry the message
                        if m.id not in message_links:
                            await _process_one_discord_message(m)
                    except Exception as e:
                        logger.error(f"❌ Error processing message {m.id}: {e}", exc_info=True)
                        
                logger.info(f"✅ Channel {ch.name} sync completed!")
                
            except Exception as e:
                logger.error(f"❌ Error syncing channel {discord_channel_id}: {e}", exc_info=True)
                
        logger.info("🎉 Full automatic sync of all channels completed!")
    except Exception as e:
        logger.error(f"❌ Critical error during full resync: {e}", exc_info=True)

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    ch_id = message.channel.id
    await ensure_worker_for_channel(ch_id)
    q = _get_queue(ch_id)
    await q.put((message, False))
    await bot.process_commands(message)

@bot.event
async def on_message_delete(message: discord.Message):
    """Обробляє видалення повідомлень в Discord і синхронізує з Telegram"""
    link = message_links.get(message.id)
    if not link:
        return
        
    tg_chat_id = link.get("tg_chat_id")
    if tg_chat_id is None:
        logger.warning(f"No Telegram chat ID found for deleted Discord message {message.id}")
        return

    # Track deletion status
    deletion_success = True
    failed_ids = []

    # Delete main message
    if link.get("text"):
        try:
            await telegram_bot.delete_message(chat_id=int(tg_chat_id), message_id=int(link["text"]))  # type: ignore
            logger.debug(f"Successfully deleted main message {link['text']}")
        except TelegramError as e:
            error_msg = str(e).lower()
            if "message to delete not found" in error_msg or "message can't be deleted" in error_msg:
                # Message already deleted or not found, consider it a success
                logger.info(f"Message {link['text']} already deleted or not found")
            else:
                deletion_success = False
                failed_ids.append(int(link["text"]))  # type: ignore
                logger.error(f"Failed to delete main message {link['text']}: {e}")

    # Delete all extra messages with retries
    for _kind, tg_msg_id in link.get("extras", []):
        max_retries = 3
        for attempt in range(max_retries):
            try:
                await telegram_bot.delete_message(chat_id=int(tg_chat_id), message_id=int(tg_msg_id))
                logger.debug(f"Successfully deleted extra message {tg_msg_id}")
                break
            except telegram.error.RetryAfter as e:
                if attempt < max_retries - 1:
                    logger.info(f"Rate limit hit deleting message {tg_msg_id}, retrying in {e.retry_after}s")
                    await asyncio.sleep(e.retry_after)
                    continue
                deletion_success = False
                failed_ids.append(tg_msg_id)
                logger.error(f"Failed to delete extra message {tg_msg_id} after rate limit retries")
            except TelegramError as e:
                error_msg = str(e).lower()
                if "message to delete not found" in error_msg or "message can't be deleted" in error_msg:
                    logger.info(f"Extra message {tg_msg_id} already deleted or not found")
                    break
                deletion_success = False
                failed_ids.append(tg_msg_id)
                logger.error(f"Failed to delete extra message {tg_msg_id}: {e}")
                break

    # Only remove from links if all deletions were successful
    if deletion_success:
        message_links.pop(message.id, None)
        save_message_links()
    else:
        # Update the link to keep track of failed deletions
        remaining_extras = [(k, msg_id) for k, msg_id in link.get("extras", []) if msg_id in failed_ids]
        if link.get("text") in failed_ids:
            link["extras"] = remaining_extras
        else:
            link["text"] = None
            link["extras"] = remaining_extras
        if not remaining_extras and not link.get("text"):
            message_links.pop(message.id, None)
        save_message_links()

@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if before.content == after.content:
        return
    await _process_message_edit(after)

# ---- Спільний процесор редагування ----
async def _process_message_edit(discord_message: discord.Message):
    """Обробляє редагування повідомлень в Discord і відображає зміни в Telegram"""
    link = message_links.get(discord_message.id)
    if not link:
        return

    tg_chat_id = link.get("tg_chat_id")
    thread_id = link.get("thread_id")
    if tg_chat_id is None:
        route = route_for_message(discord_message)
        if not route:
            return
        tg_chat_id, thread_id = route

    try:
        # Оновлюємо HTML-контент
        new_html = discord_to_html(discord_message.content or "", discord_message)
        chunks = split_html_safely(new_html)

        first_tg_id = link.get("text")
        edited_ok = False
        
        # Редагуємо основне повідомлення
        if first_tg_id:
            try:
                await safe_edit_text(int(tg_chat_id), int(first_tg_id), chunks[0], parse_mode="HTML")  # type: ignore
                edited_ok = True
                logger.info(f"Successfully edited message {discord_message.id} → {first_tg_id}")
            except TelegramError as e:
                logger.warning(f"Failed to edit message {first_tg_id}: {e}")
                # Спроба відправити нове повідомлення, якщо редагування не вдалося
                try:
                    sent = await telegram_bot.send_message(
                        chat_id=int(tg_chat_id),
                        text=chunks[0],
                        message_thread_id=(int(thread_id) if thread_id is not None else None),
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                    )
                    try:
                        await telegram_bot.delete_message(chat_id=int(tg_chat_id), message_id=int(first_tg_id))  # type: ignore
                    except TelegramError as e:
                        logger.warning(f"Failed to delete old message {first_tg_id}: {e}")
                    link["text"] = sent.message_id
                    edited_ok = True
                    save_message_links()
                except TelegramError as e:
                    logger.error(f"Failed to send replacement message: {e}")
        # Якщо першого повідомлення немає, створюємо його
        else:
            try:
                sent = await telegram_bot.send_message(
                    chat_id=int(tg_chat_id),
                    text=chunks[0],
                    message_thread_id=(int(thread_id) if thread_id is not None else None),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                link["text"] = sent.message_id
                edited_ok = True
                save_message_links()
            except TelegramError as e:
                logger.error(f"Failed to create new message: {e}")

        # Якщо редагування основного повідомлення вдалося, оновлюємо хеш тексту і обробляємо додаткові чанки
        if edited_ok:
            try:
                # Оновити хеш тексту для дедупа
                key = _index_key(int(tg_chat_id), thread_id)  # type: ignore
                thash = _text_hash(chunks[0] if chunks else "")
                if thash:
                    text_dedup_index[key].add(thash)
                    hashes = link.get("text_hashes") or []
                    if not isinstance(hashes, list):
                        hashes = []
                    if thash not in hashes:
                        hashes.append(thash)
                    link["text_hashes"] = hashes
                    save_message_links()
            except Exception as e:
                logger.warning(f"Failed to update text hash on edit: {e}")
            new_extras: List[Tuple[str, int]] = []
            # Видаляємо старі текстові повідомлення, але залишаємо прикріплення
            for kind, tg_id in link.get("extras", []):
                if kind == "text":
                    try:
                        await telegram_bot.delete_message(chat_id=int(tg_chat_id), message_id=int(tg_id))
                    except TelegramError as e:
                        logger.warning(f"Failed to delete extra message {tg_id}: {e}")
                else:
                    new_extras.append((kind, tg_id))
                    
            # Відправляємо нові чанки
            for extra in chunks[1:]:
                try:
                    sent = await telegram_bot.send_message(
                        chat_id=int(tg_chat_id),
                        text=extra,
                        message_thread_id=(int(thread_id) if thread_id is not None else None),
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                    )
                    new_extras.append(("text", sent.message_id))
                except TelegramError as e:
                    logger.error(f"Failed to send extra chunk: {e}")
                    
            # Оновлюємо запис і зберігаємо зміни
            link["extras"] = new_extras
            save_message_links()
    except Exception as e:
        logger.error(f"Critical error processing edit for message {discord_message.id}: {e}", exc_info=True)

# ========================
# RAW-події (не залежать від кешу)
# ========================
@bot.event
async def on_raw_message_delete(payload: discord.RawMessageDeleteEvent):
    mid = payload.message_id
    link = message_links.get(mid)
    if not link:
        return
    tg_chat_id = link.get("tg_chat_id")
    if tg_chat_id is None:
        return
    if link.get("text"):
        try:
            await telegram_bot.delete_message(chat_id=int(tg_chat_id), message_id=int(link["text"]))  # type: ignore
        except TelegramError as e:
            if not "message to delete not found" in str(e).lower():
                print(f"Failed to delete message {link['text']}: {e}")
    for _kind, tg_msg_id in link.get("extras", []):
        try:
            await telegram_bot.delete_message(chat_id=int(tg_chat_id), message_id=int(tg_msg_id))
        except TelegramError as e:
            if not "message to delete not found" in str(e).lower():
                print(f"Failed to delete message {tg_msg_id}: {e}")
    message_links.pop(mid, None)
    save_message_links()

@bot.event
async def on_raw_message_edit(payload: discord.RawMessageUpdateEvent):
    try:
        channel = bot.get_channel(payload.channel_id)
        if channel is None:
            return
        msg = await channel.fetch_message(payload.message_id)
    except Exception:
        return
    await _process_message_edit(msg)

# ========================
# Backfill з чергою (доганяємо пропущені для DIRECT_MAP)
# ========================
async def run_backfill():
    max_retries = 3
    retry_delay = 5.0
    MAX_CONCURRENT_CHANNELS = 3  # Максимум паралельних каналів

    async def process_channel(channel):
        try:
            messages = []
            async for m in channel.history(limit=None, oldest_first=True):
                if not m.author.bot:
                    messages.append(m)
            
            total = len(messages)
            print(f"✅ Знайдено {total} повідомлень в каналі {channel.name}")
            
            # Групуємо повідомлення по 5 для пакетної обробки
            batch_size = 5
            for i in range(0, len(messages), batch_size):
                batch = messages[i:i + batch_size]
                await asyncio.gather(
                    *[_process_one_discord_message(m) for m in batch],
                    return_exceptions=True
                )
                await asyncio.sleep(2.0)  # Затримка між групами
        except Exception as e:
            print(f"❌ Помилка обробки каналу {channel.name}: {e}")

    async def with_retry(func, *args, **kwargs):
        for attempt in range(max_retries):
            try:
                return await func(*args, **kwargs)
            except (TelegramError, discord.ConnectionClosed) as e:
                if attempt == max_retries - 1:
                    raise
                print(f"Помилка з'єднання (спроба {attempt + 1}/{max_retries}): {e}")
                await asyncio.sleep(retry_delay * (attempt + 1))
        return None

    for dch_id, (_tg_chat, _thread_id) in DIRECT_MAP.items():
        key = str(dch_id)
        if key in checkpoints:
            continue
        ch = bot.get_channel(dch_id)
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            continue
        try:
            async for m in ch.history(limit=1, oldest_first=False):
                checkpoints[key] = m.id
                break
            checkpoints.setdefault(key, 0)
            save_checkpoints()
        except Exception:
            continue

    # 2) Для кожного прямого каналу — поставити в чергу всі повідомлення після checkpoint
    for dch_id in DIRECT_MAP.keys():
        ch = bot.get_channel(dch_id)
        print(f"📝 Починаю обробку каналу {dch_id}...")
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            print(f"❌ Канал {dch_id} не є текстовим каналом або гілкою")
            continue

        try:
            print(f"🔍 Шукаю повідомлення в каналі {ch.name}...")
            messages = []
            async for m in ch.history(limit=None, oldest_first=True):
                if not m.author.bot:  # Пропускаємо тільки повідомлення від ботів
                    messages.append(m)
            
            total = len(messages)
            print(f"✅ Знайдено {total} повідомлень в каналі {ch.name}")
            
            if total > 0:
                print(f"⏳ Починаю відправку повідомлень для каналу {ch.name}...")
                for idx, m in enumerate(messages, 1):
                    try:
                        await _process_one_discord_message(m)
                        progress = progress_bar(idx, total, f"📊 Обробка каналу {ch.name}: ")
                        print(f"\r{progress}", end="", flush=True)
                        if idx % 10 == 0:
                            clear_last_line()  # Очищуємо попередній рядок
                        await asyncio.sleep(3.0)  # Затримка між повідомленнями
                    except telegram.error.RetryAfter as e:
                        retry_after = e.retry_after if hasattr(e, 'retry_after') else 30
                        print(f"⚠️ Спам-контроль, чекаємо {retry_after} секунд...")
                        await asyncio.sleep(retry_after)
                        await _process_one_discord_message(m)  # Повторна спроба
                    except Exception as e:
                        print(f"❌ Помилка обробки повідомлення {m.id}: {e}")
                print(f"🎉 Завершено обробку каналу {ch.name}")
            else:
                print(f"ℹ️ Канал {ch.name} не містить повідомлень для обробки")

        except Exception as e:
            print(f"❌ Помилка при обробці каналу {ch.name}: {e}")
            continue

async def initialize_components():
    """Асинхронна ініціалізація всіх компонентів бота"""
    try:
        # Завантажуємо локальні дані перед стартом бота
        await asyncio.gather(
            load_message_links_async(),
            load_checkpoints_async()
        )
        # Запускаємо Discord-клієнт у фоновому таску (не чекаємо блокуючого bot.start тут)
        asyncio.create_task(bot.start(DISCORD_TOKEN))
        logger.info("Bot components initialized successfully")
    except Exception as e:
        logger.error(f"Failed to initialize components: {e}", exc_info=True)
        # Якщо ініціалізація не вдалася, встановлюємо прапорець зупинки
        stop_event.set()

async def load_message_links_async():
    """Асинхронне завантаження лінків з обробкою помилок"""
    try:
        if not os.path.exists(LINKS_PATH):
            logger.info(f"Message links file not found: {LINKS_PATH}")
            return
            
        with open(LINKS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            
        if data.get("_v") != LINKS_VERSION:
            logger.warning(f"Message links version mismatch. Expected {LINKS_VERSION}, got {data.get('_v')}")
            return
            
        links_data = data.get("links", {})
        loaded_count = 0
        
        for k, v in links_data.items():
            try:
                discord_id = int(k)
                if v.get("text") or v.get("extras") or v.get("text_hashes"):
                    # normalize text_hashes to list if present
                    if "text_hashes" in v and not isinstance(v.get("text_hashes"), list):
                        try:
                            v["text_hashes"] = list(v.get("text_hashes") or [])
                        except Exception:
                            v["text_hashes"] = []
                    message_links[discord_id] = v
                    loaded_count += 1
            except (ValueError, TypeError) as e:
                logger.warning(f"Invalid message link entry {k}: {e}")
                continue
                
        logger.info(f"Loaded {loaded_count} message links")
        # Rebuild text dedup index after async load
        try:
            build_text_dedup_index_from_links()
        except Exception as e:
            logger.warning(f"Failed to rebuild text dedup index: {e}")
    except (FileNotFoundError, json.JSONDecodeError) as e:
        logger.warning(f"Could not load message links: {e}")
    except Exception as e:
        logger.error(f"Unexpected error loading message links: {e}", exc_info=True)

async def load_checkpoints_async():
    """Асинхронне завантаження чекпоінтів з обробкою помилок"""
    try:
        if not os.path.exists(CHECKPOINTS_PATH):
            logger.info(f"Checkpoints file not found: {CHECKPOINTS_PATH}")
            return
            
        with open(CHECKPOINTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            
        loaded_count = 0
        for k, v in data.items():
            try:
                channel_id = str(int(k))
                checkpoint_id = int(v)
                checkpoints[channel_id] = checkpoint_id
                loaded_count += 1
            except (ValueError, TypeError) as e:
                logger.warning(f"Invalid checkpoint entry {k}: {e}")
                continue
                
        logger.info(f"Loaded {loaded_count} checkpoints")
    except (FileNotFoundError, json.JSONDecodeError) as e:
        logger.warning(f"Could not load checkpoints: {e}")
    except Exception as e:
        logger.error(f"Unexpected error loading checkpoints: {e}", exc_info=True)

async def memory_cleanup_task():
    """Періодично очищає кеші та виконує збирання сміття"""
    while not stop_event.is_set():
        try:
            await asyncio.sleep(3600)  # Кожну годину
            
            # Очистити кеші якщо вони стали занадто великими
            if not CACHING_ENABLED:
                if len(file_cache) > 1000:
                    # Очистити 20% найстарших записів
                    to_remove = len(file_cache) // 5
                    for _ in range(to_remove):
                        if file_cache:
                            file_cache.pop(next(iter(file_cache)))
                    logger.info(f"Cleaned file cache, size now: {len(file_cache)}")
                
                if len(route_cache) > 500:
                    route_cache.clear()
                    logger.info("Cleared route cache")
            
            # Принудове прибирання старих посилань
            prune_links_if_needed()
            
            # Python garbage collection
            import gc
            collected = gc.collect()
            if collected > 0:
                logger.debug(f"Garbage collector freed {collected} objects")
                
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Memory cleanup error: {e}", exc_info=True)
            await asyncio.sleep(300)

async def main():
    """Головна функція бота з поліпшеною обробкою помилок"""
    logger.info("🚀 Starting bot initialization...")
    
    try:
        # Перевіряємо наявність необхідних модулів
        missing_modules = []
        
        try:
            import discord
            import telegram
            import yaml
        except ImportError as e:
            missing_modules.append(str(e))
            
        if missing_modules:
            logger.error("❌ Missing required dependencies:")
            for module in missing_modules:
                logger.error(f"   - {module}")
            logger.error("Please install missing dependencies with:")
            logger.error("pip install discord.py python-telegram-bot pyyaml")
            return
            
        # Перевіряємо наявність необхідних токенів
        if not DISCORD_TOKEN or not TELEGRAM_TOKEN:
            logger.error("❌ Missing required tokens in environment")
            logger.error("Please set DISCORD_TOKEN and TELEGRAM_TOKEN in your .env file")
            return
            
        # Перевіряємо конфігурацію
        if not DIRECT_MAP and not PARENT_MAP:
            logger.warning("⚠️ No channel mappings found in configuration")
            logger.warning("Please configure channel mappings in config.yaml")
            
        # Відображаємо інформацію про опціональні модулі
        if not CACHING_ENABLED:
            logger.info("💡 For better performance, install cachetools: pip install cachetools")
            
        # Get the event loop and setup signal handlers properly
        loop = asyncio.get_running_loop()
        
        # Setup signal handlers with error handling
        def signal_handler(signum):
            logger.info(f"Received signal {signum}, initiating shutdown...")
            loop.call_soon_threadsafe(stop_event.set)
            
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, lambda s=sig: signal_handler(s))
                logger.debug(f"Signal handler registered for {sig}")
            except NotImplementedError:
                # Windows doesn't support add_signal_handler
                signal.signal(sig, lambda s, _: signal_handler(s))
                logger.debug(f"Signal handler registered for {sig} (Windows)")
        
        # Асинхронна ініціалізація з обробкою помилок
        try:
            await initialize_components()
            logger.info("✅ Bot components initialized successfully")
        except Exception as e:
            logger.error(f"❌ Failed to initialize components: {e}", exc_info=True)
            return
        
        # Запускаємо перевірку здоров'я
        health_check_task = asyncio.create_task(health_check_loop())
        logger.info("🔍 Health check loop started")
        
        # Запускаємо задачу очищення пам'яті
        memory_cleanup_task_handle = asyncio.create_task(memory_cleanup_task())
        logger.info("🧹 Memory cleanup task started")
        
        try:
            # Чекаємо сигналу зупинки
            await stop_event.wait()
            logger.info("🛑 Shutdown signal received")
        finally:
            # Cleanup
            logger.info("🧹 Starting cleanup...")
            
            # Зупиняємо health check
            health_check_task.cancel()
            try:
                await health_check_task
            except asyncio.CancelledError:
                pass
                
            # Зупиняємо memory cleanup task
            memory_cleanup_task_handle.cancel()
            try:
                await memory_cleanup_task_handle
            except asyncio.CancelledError:
                pass
                
            # Зупиняємо воркери
            for channel_id in list(workers_started.keys()):
                workers_started[channel_id] = False
                
            # Закриваємо Discord клієнт
            try:
                await bot.close()
                logger.info("✅ Discord client closed")
            except Exception as e:
                logger.error(f"Error closing Discord client: {e}")
                
            # Зберігаємо дані
            try:
                save_message_links()
                save_checkpoints()
                logger.info("💾 Data saved successfully")
            except Exception as e:
                logger.error(f"Error saving data: {e}")
                
            logger.info("🏁 Bot shutdown complete")
            
    except Exception as e:
        logger.error(f"❌ Critical error in main: {e}", exc_info=True)
    finally:
        # Гарантуємо, що всі handler-и закриті
        for handler in logger.handlers[:]:
            handler.close()
            logger.removeHandler(handler)

if __name__ == "__main__":
    """
    Main entry point with dependency checking.
    
    This will check for missing dependencies and provide helpful installation instructions.
    """
    
    # Check for critical dependencies first
    missing_critical = []
    try:
        import discord
    except ImportError:
        missing_critical.append("discord.py")
        
    try:
        import telegram
    except ImportError:
        missing_critical.append("python-telegram-bot")
        
    try:
        import yaml
    except ImportError:
        missing_critical.append("pyyaml")
        
    try:
        from dotenv import load_dotenv
    except ImportError:
        missing_critical.append("python-dotenv")
    
    if missing_critical:
        print("❌ Critical dependencies missing:")
        for dep in missing_critical:
            print(f"   - {dep}")
        print("\n📦 Install missing dependencies with:")
        print("pip install discord.py python-telegram-bot pyyaml python-dotenv")
        print("\n🚀 Or install everything (recommended):")
        print("pip install discord.py python-telegram-bot pyyaml python-dotenv cachetools pillow psutil")
        exit(1)
    
    # Show optional dependency status
    optional_status = []
    if not CACHING_ENABLED:
        optional_status.append("cachetools (for better performance)")
    
    try:
        import psutil  # type: ignore
    except ImportError:
        optional_status.append("psutil (for system monitoring)")
        
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        optional_status.append("pillow (for enhanced image processing)")
    
    if optional_status:
        print("💡 Optional dependencies not installed:")
        for dep in optional_status:
            print(f"   - {dep}")
        print("Install with: pip install " + " ".join(dep.split()[0] for dep in optional_status))
        print()
    
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n👋 Bot stopped by user")
    except Exception as e:
        print(f"❌ Fatal error: {e}")
        traceback.print_exc()
