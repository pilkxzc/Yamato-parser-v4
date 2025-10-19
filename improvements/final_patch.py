#!/usr/bin/env python3
"""
Патч для покращення main.py - інструкції по впровадженню
"""

# =============================================================================
# ІНСТРУКЦІЇ ПО ВПРОВАДЖЕННЮ ПОКРАЩЕНЬ
# =============================================================================

"""
1. ДОДАЙТЕ ЦІ ІМПОРТИ НА ПОЧАТОК main.py (після існуючих імпортів):

import threading
import asyncio
from collections import deque
from dataclasses import dataclass
from typing import Set, Dict
from pathlib import Path
import pickle
from time import time

2. ДОДАЙТЕ ЦІ КЛАСИ ПЕРЕД ОСНОВНИМ КОДОМ:
"""

# =============================================================================
# КЛАСИ ДЛЯ ПОКРАЩЕННЯ ПРОДУКТИВНОСТІ
# =============================================================================

class MessageDeduplicator:
    """Запобігає дублюванню повідомлень"""
    
    def __init__(self, ttl_seconds: int = 3600):
        self._processing: Set[int] = set()
        self._processed: Dict[int, float] = {}
        self._lock = threading.RLock()
        self._ttl = ttl_seconds
        
    def mark_processing(self, message_id: int) -> bool:
        """Позначає повідомлення як таке що обробляється"""
        with self._lock:
            # Очищуємо старі записи
            self._cleanup_old_entries()
            
            if message_id in self._processing or message_id in self._processed:
                return False
                
            self._processing.add(message_id)
            return True
    
    def mark_completed(self, message_id: int):
        """Позначає повідомлення як оброблене"""
        with self._lock:
            self._processing.discard(message_id)
            self._processed[message_id] = time()
    
    def mark_failed(self, message_id: int):
        """Позначає повідомлення як неуспішно оброблене"""
        with self._lock:
            self._processing.discard(message_id)
    
    def _cleanup_old_entries(self):
        """Очищає старі записи"""
        current_time = time()
        cutoff = current_time - self._ttl
        
        to_remove = [
            msg_id for msg_id, timestamp in self._processed.items()
            if timestamp < cutoff
        ]
        for msg_id in to_remove:
            self._processed.pop(msg_id, None)

@dataclass
class RateLimitConfig:
    """Конфігурація rate limiting"""
    max_requests_per_minute: int = 20  # Зменшено для безпеки
    base_delay: float = 3.0            # Збільшено базову затримку
    max_delay: float = 60.0
    backoff_multiplier: float = 1.5

class SmartRateLimiter:
    """Розумний rate limiter"""
    
    def __init__(self, config: RateLimitConfig):
        self.config = config
        self.requests = deque()
        self.current_delay = config.base_delay
        self.consecutive_errors = 0
        
    async def wait_if_needed(self):
        """Чекає якщо потрібно згідно з rate limiting"""
        current_time = time()
        
        # Очищуємо старі записи
        cutoff = current_time - 60
        while self.requests and self.requests[0] < cutoff:
            self.requests.popleft()
        
        # Перевіряємо ліміт
        if len(self.requests) >= self.config.max_requests_per_minute:
            wait_time = 60 - (current_time - self.requests[0])
            if wait_time > 0:
                await asyncio.sleep(wait_time)
        
        # Базова затримка
        await asyncio.sleep(self.current_delay)
        
        # Записуємо запит
        self.requests.append(time())
    
    def on_success(self):
        """Викликається при успішному запиті"""
        self.consecutive_errors = 0
        self.current_delay = max(
            self.config.base_delay,
            self.current_delay / self.config.backoff_multiplier
        )
    
    def on_error(self, is_rate_limit_error: bool = False):
        """Викликається при помилці"""
        self.consecutive_errors += 1
        
        if is_rate_limit_error:
            self.current_delay = min(
                self.config.max_delay,
                self.current_delay * (self.config.backoff_multiplier ** 2)
            )
        else:
            self.current_delay = min(
                self.config.max_delay,
                self.current_delay * self.config.backoff_multiplier
            )

# =============================================================================
# ГЛОБАЛЬНІ ЗМІННІ (ДОДАЙТЕ ПІСЛЯ ІСНУЮЧИХ)
# =============================================================================

# Деduplicator для запобігання повторної обробки
message_deduplicator = MessageDeduplicator()

# Rate limiters для кожного каналу
channel_rate_limiters: Dict[int, SmartRateLimiter] = {}

def get_rate_limiter(channel_id: int) -> SmartRateLimiter:
    """Отримує rate limiter для каналу"""
    if channel_id not in channel_rate_limiters:
        channel_rate_limiters[channel_id] = SmartRateLimiter(RateLimitConfig())
    return channel_rate_limiters[channel_id]

# =============================================================================
# ЗАМІНІТЬ ФУНКЦІЮ _process_one_discord_message НА ЦЮ:
# =============================================================================

async def _process_one_discord_message(message: discord.Message):
    """Покращена обробка повідомлень з захистом від дублювання"""
    start_time = time()
    message_id = message.id
    
    # Перевіряємо дублікати
    if not message_deduplicator.mark_processing(message_id):
        logger.debug(f"⏭️ Пропускаю повідомлення {message_id} - вже обробляється або оброблено")
        return
    
    # Rate limiting для каналу
    rate_limiter = get_rate_limiter(message.channel.id)
    
    try:
        log_progress(f"📝 Обробка повідомлення {message_id} від {message.author.name}", end="\r")
        
        # Перевіряємо чи повідомлення вже збережено
        if message_id in message_links:
            log_progress(f"⏭️ Пропускаю повідомлення {message_id} - вже існує в базі", end="\r")
            message_deduplicator.mark_completed(message_id)
            return
            
        route = route_for_message(message)
        if not route:
            update_checkpoint(message.channel.id, message_id)
            message_deduplicator.mark_completed(message_id)
            return

        # Rate limiting
        await rate_limiter.wait_if_needed()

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
        text_html = discord_to_html(message.content or "", message) if message.content else ""
        
        # Розділяємо вкладення на зображення та інші файли
        image_attachments = []
        other_attachments = []
        
        for attachment in message.attachments:
            is_image = (attachment.content_type or "").lower().startswith("image/")
            if is_image:
                image_attachments.append(attachment)
            else:
                other_attachments.append(attachment)
        
        # Обробка зображень з текстом
        if image_attachments:
            try:
                caption = None
                remaining_text = text_html
                if text_html:
                    parts = split_html_safely(text_html, limit=1024)
                    caption = parts[0] if parts else None
                    remaining_text = "\n".join(parts[1:]) if len(parts) > 1 else ""

                # Відправляємо перше зображення з caption
                first_image = image_attachments[0]
                if caption:
                    sent = await send_discord_attachment_to_tg_with_caption(
                        first_image, tg_chat_id, thread_id, caption, reply_to_id
                    )
                    store["text"] = sent.message_id
                else:
                    sent = await send_discord_attachment_to_tg(first_image, tg_chat_id, thread_id)
                    store["extras"].append(("photo", sent.message_id))

                # Відправляємо решту зображень
                for attachment in image_attachments[1:]:
                    sent = await send_discord_attachment_to_tg(attachment, tg_chat_id, thread_id)
                    store["extras"].append(("photo", sent.message_id))

                # Відправляємо залишок тексту якщо є
                if remaining_text:
                    parts = split_html_safely(remaining_text)
                    for chunk in parts:
                        sent = await telegram_bot.send_message(
                            chat_id=tg_chat_id,
                            text=chunk,
                            message_thread_id=thread_id,
                            parse_mode="HTML",
                            disable_web_page_preview=True,
                        )
                        store["extras"].append(("text", sent.message_id))

            except Exception as e:
                logger.error(f"Error processing images for message {message_id}: {e}")
                rate_limiter.on_error("rate" in str(e).lower())
                # Fallback - відправляємо окремо
                await _send_text_and_attachments_separately(
                    message, store, tg_chat_id, thread_id, reply_to_id, text_html
                )
                
        elif text_html:
            # Тільки текст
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
        
        # Відправляємо не-зображення вкладення
        for attachment in other_attachments:
            try:
                sent = await send_discord_attachment_to_tg(attachment, tg_chat_id, thread_id)
                store["extras"].append(("doc", sent.message_id))
                logger.debug(f"Successfully processed attachment {attachment.filename} → {sent.message_id}")
            except TelegramError as e:
                logger.warning(f"Failed to send attachment {attachment.filename}: {e}")
                rate_limiter.on_error("rate" in str(e).lower())
            except Exception as e:
                logger.error(f"Unexpected error processing attachment {attachment.filename}: {e}", exc_info=True)
                rate_limiter.on_error()

        # Зберігаємо зв'язок
        if store["text"] is not None or store["extras"]:
            message_links[message_id] = store
            save_message_links()

        update_checkpoint(message.channel.id, message_id)
        
        # Позначаємо успішну обробку
        rate_limiter.on_success()
        message_deduplicator.mark_completed(message_id)
        
        # Performance timing
        processing_time = time() - start_time
        if processing_time > 5.0:
            logger.info(f"⏱️ Slow message processing: {message_id} took {processing_time:.2f}s")
            
    except Exception as e:
        logger.error(f"Critical error processing message {message_id}: {e}", exc_info=True)
        rate_limiter.on_error("rate" in str(e).lower() or "flood" in str(e).lower())
        message_deduplicator.mark_failed(message_id)
        raise

# =============================================================================
# ЗАМІНІТЬ ФУНКЦІЮ _channel_worker НА ЦЮ:
# =============================================================================

async def _channel_worker(channel_id: int):
    """Покращений воркер каналу з rate limiting"""
    q = _get_queue(channel_id)
    batch = []
    batch_timeout = 1.0  # Збільшено для кращого батчингу
    batch_size = 5       # Зменшено для безпеки
    
    # Семафор для контролю конкурентності
    semaphore = asyncio.Semaphore(2)  # Максимум 2 паралельні операції
    
    logger.info(f"🔧 Воркер для каналу {channel_id} запущено")
    
    while True:
        try:
            # Перевірка зупинки
            if stop_event.is_set():
                logger.info(f"🛑 Воркер для каналу {channel_id} зупиняється")
                break
                
            batch = []
            try:
                # Отримуємо перше повідомлення
                first = await asyncio.wait_for(q.get(), timeout=batch_timeout)
                batch.append(first)

                # Збираємо додаткові повідомлення для батчу
                while len(batch) < batch_size:
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=0.2)
                        batch.append(item)
                    except asyncio.TimeoutError:
                        break
                        
            except asyncio.TimeoutError:
                continue

            # Обробляємо кожне повідомлення в батчі
            for msg, _is_backfill in batch:
                try:
                    async with semaphore:  # Обмежуємо конкурентність
                        max_retries = 3
                        retry_delay = 2.0
                        
                        for attempt in range(max_retries):
                            try:
                                await _process_one_discord_message(msg)
                                break  # Успішно оброблено
                                
                            except telegram.error.TimedOut:
                                if attempt == max_retries - 1:
                                    raise
                                await asyncio.sleep(retry_delay * (attempt + 1))
                                
                            except RetryAfter as e:
                                retry_after = e.retry_after if hasattr(e, 'retry_after') else 30
                                logger.warning(f"Rate limit для каналу {channel_id}, чекаємо {retry_after}с")
                                await asyncio.sleep(retry_after)
                                if attempt == max_retries - 1:
                                    raise
                                    
                            except Exception as e:
                                if attempt == max_retries - 1:
                                    raise
                                await asyncio.sleep(retry_delay)
                                
                except Exception as e:
                    error_msg = f"Error processing message {msg.id} in channel {channel_id}: {e}"
                    logger.error(error_msg, exc_info=True)
                    
                finally:
                    # Позначаємо завершення
                    try:
                        q.task_done()
                    except ValueError:
                        pass
                        
                # Затримка між повідомленнями в батчі
                await asyncio.sleep(0.5)
                        
        except Exception as e:
            logger.error(f"Critical error in worker for channel {channel_id}: {e}", exc_info=True)
            await asyncio.sleep(5)

# =============================================================================
# ДОДАЙТЕ ЦІ КОМАНДИ ДО БОТА:
# =============================================================================

@bot.command()
async def stats_advanced(ctx):
    """Показує розширену статистику бота"""
    try:
        # Статистика дедуплікації
        processing_count = len(message_deduplicator._processing)
        processed_count = len(message_deduplicator._processed)
        
        # Статистика rate limiting
        rate_stats = []
        for ch_id, limiter in channel_rate_limiters.items():
            rate_stats.append(f"Ch {ch_id}: delay {limiter.current_delay:.1f}s, errors {limiter.consecutive_errors}")
        
        embed = discord.Embed(title="📊 Advanced Bot Statistics", color=discord.Color.blue())
        
        embed.add_field(
            name="🔄 Deduplication",
            value=f"Processing: {processing_count}\nProcessed: {processed_count}",
            inline=True
        )
        
        embed.add_field(
            name="⚡ Rate Limiting",
            value="\n".join(rate_stats[:5]) or "No active limiters",
            inline=True
        )
        
        embed.add_field(
            name="💾 Memory",
            value=f"Links: {len(message_links)}/{MAX_LINKS}\nWorkers: {len(workers_started)}",
            inline=True
        )
        
        await ctx.send(embed=embed)
        
    except Exception as e:
        await ctx.send(f"Error: {e}")

@bot.command()
async def reset_dedup(ctx):
    """Скидає деduplicator (використовувати обережно!)"""
    try:
        message_deduplicator._processing.clear()
        message_deduplicator._processed.clear()
        await ctx.send("✅ Deduplicator скинуто")
        logger.info("Deduplicator reset by admin command")
    except Exception as e:
        await ctx.send(f"❌ Помилка: {e}")

@bot.command()
async def reset_rate_limits(ctx):
    """Скидає rate limiters"""
    try:
        channel_rate_limiters.clear()
        await ctx.send("✅ Rate limiters скинуто")
        logger.info("Rate limiters reset by admin command")
    except Exception as e:
        await ctx.send(f"❌ Помилка: {e}")

# =============================================================================
# ІНСТРУКЦІЇ ПО ЗАСТОСУВАННЮ:
# =============================================================================

"""
1. Скопіюйте всі класи та функції вище в ваш main.py
2. Замініть існуючі функції _process_one_discord_message та _channel_worker
3. Додайте нові команди до бота
4. Перезапустіть бота

ОЧІКУВАНІ ПОКРАЩЕННЯ:
- Усунення дублювання повідомлень
- Кращий rate limiting і менше блокувань від Telegram
- Покращена обробка помилок
- Детальніша статистика
- Кращий контроль пам'яті

РЕКОМЕНДАЦІЇ:
- Стежте за логами на предмет помилок
- Використовуйте !stats_advanced для моніторингу
- При необхідності коригуйте RateLimitConfig
- Регулярно робіть резервні копії з !backup_links
"""