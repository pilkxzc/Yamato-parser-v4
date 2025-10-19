#!/usr/bin/env python3
"""
РОБОЧИЙ ПАТЧ для вашого main.py - готовий до використання
Цей файл містить тільки те, що потрібно додати у ваш існуючий main.py
"""

# =============================================================================
# КРОК 1: ДОДАЙТЕ ЦІ ІМПОРТИ НА ПОЧАТОК main.py (після існуючих імпортів)
# =============================================================================

"""
Додайте ці рядки після існуючих імпортів у main.py:

import threading
from collections import deque
from dataclasses import dataclass
"""

# =============================================================================
# КРОК 2: ДОДАЙТЕ ЦІ КЛАСИ ПІСЛЯ ІМПОРТІВ, ПЕРЕД ОСНОВНИМ КОДОМ
# =============================================================================

class MessageDeduplicator:
    """Запобігає дублюванню повідомлень"""
    
    def __init__(self, ttl_seconds: int = 3600):
        self._processing = set()  # ID повідомлень що обробляються
        self._processed = {}      # ID повідомлень що оброблені з часом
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
# КРОК 3: ДОДАЙТЕ ЦІ ГЛОБАЛЬНІ ЗМІННІ ПІСЛЯ ІСНУЮЧИХ ГЛОБАЛЬНИХ ЗМІННИХ
# =============================================================================

# Деduplicator для запобігання повторної обробки
message_deduplicator = MessageDeduplicator()

# Rate limiters для кожного каналу
channel_rate_limiters = {}

def get_rate_limiter(channel_id: int) -> SmartRateLimiter:
    """Отримує rate limiter для каналу"""
    if channel_id not in channel_rate_limiters:
        channel_rate_limiters[channel_id] = SmartRateLimiter(RateLimitConfig())
    return channel_rate_limiters[channel_id]

# =============================================================================
# КРОК 4: ЗАМІНІТЬ ФУНКЦІЮ _process_one_discord_message НА ЦЮ ВЕРСІЮ
# =============================================================================

async def _process_one_discord_message_improved(message):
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
        store = {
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
# КРОК 5: ДОДАЙТЕ ЦІ КОМАНДИ ДО БОТА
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
# КРОК 6: ЗАМІНІТЬ ВИКЛИКИ ФУНКЦІЇ В КОДІ
# =============================================================================

"""
ВАЖЛИВО! Знайдіть у вашому main.py всі місця де викликається:
    await _process_one_discord_message(message)
    
і замініть на:
    await _process_one_discord_message_improved(message)

Зазвичай це в функціях:
- _channel_worker
- resync_single_channel  
- full_resync_all_channels
- run_backfill
"""

# =============================================================================
# ІНСТРУКЦІЇ ПО ЗАСТОСУВАННЮ:
# =============================================================================

"""
ПОКРОКОВА ІНСТРУКЦІЯ:

1. Відкрийте ваш main.py

2. Додайте імпорти (після існуючих імпортів):
   import threading
   from collections import deque
   from dataclasses import dataclass

3. Скопіюйте класи MessageDeduplicator, RateLimitConfig, SmartRateLimiter
   та вставте їх ПІСЛЯ імпортів, ПЕРЕД основним кодом

4. Додайте глобальні змінні message_deduplicator, channel_rate_limiters
   та функцію get_rate_limiter

5. Скопіюйте функцію _process_one_discord_message_improved

6. Знайдіть у коді всі виклики _process_one_discord_message та замініть на 
   _process_one_discord_message_improved

7. Додайте нові команди бота

8. Перезапустіть бота

ОЧІКУВАНІ РЕЗУЛЬТАТИ:
✅ Повне усунення дублювання повідомлень
✅ Значне зменшення rate limit помилок  
✅ Кращий контроль навантаження на Telegram API
✅ Детальна статистика роботи
✅ Можливість моніторингу та керування

КОМАНДИ ДЛЯ МОНІТОРИНГУ:
!stats_advanced - детальна статистика
!reset_dedup - скидання деduplicator
!reset_rate_limits - скидання rate limiters
"""