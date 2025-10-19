#!/usr/bin/env python3
"""
ШВИДКИЙ ФІКС - додайте цей код у ваш main.py

ІНСТРУКЦІЇ:
1. Знайдіть у вашому main.py функцію _process_one_discord_message
2. Додайте ПЕРЕД НЕЮ цей код:
"""

import threading
from collections import deque
from typing import Set

# =============================================================================
# ШВИДКИЙ ФІКС ПРОТИ ДУБЛЮВАННЯ ПОВІДОМЛЕНЬ
# =============================================================================

class MessageDeduplicator:
    def __init__(self):
        self._processing: Set[int] = set()
        self._processed: Set[int] = set()
        self._lock = threading.RLock()
        
    def can_process(self, message_id: int) -> bool:
        with self._lock:
            if message_id in self._processing or message_id in self._processed:
                return False
            self._processing.add(message_id)
            return True
    
    def mark_done(self, message_id: int):
        with self._lock:
            self._processing.discard(message_id)
            self._processed.add(message_id)
            # Обмежуємо розмір кешу
            if len(self._processed) > 10000:
                # Видаляємо половину старих записів
                to_remove = list(self._processed)[:5000]
                for item in to_remove:
                    self._processed.discard(item)

# Глобальний деduplicator
message_deduplicator = MessageDeduplicator()

# =============================================================================
# ШВИДКИЙ ФІКС RATE LIMITING
# =============================================================================

class SimpleRateLimiter:
    def __init__(self):
        self.last_request = 0
        self.delay = 2.0  # Базова затримка 2 секунди
        
    async def wait(self):
        current_time = time()
        time_since_last = current_time - self.last_request
        if time_since_last < self.delay:
            wait_time = self.delay - time_since_last
            await asyncio.sleep(wait_time)
        self.last_request = time()
    
    def on_error(self):
        # Збільшуємо затримку при помилці
        self.delay = min(30.0, self.delay * 1.5)
    
    def on_success(self):
        # Зменшуємо затримку при успіху
        self.delay = max(2.0, self.delay * 0.9)

# Rate limiter для кожного каналу
channel_limiters = {}

def get_limiter(channel_id: int):
    if channel_id not in channel_limiters:
        channel_limiters[channel_id] = SimpleRateLimiter()
    return channel_limiters[channel_id]

# =============================================================================
# ТЕПЕР ЗАМІНІТЬ ВАШУ ФУНКЦІЮ _process_one_discord_message НА ЦЮ:
# =============================================================================

async def _process_one_discord_message_fixed(message: discord.Message):
    """ВИПРАВЛЕНА версія з захистом від дублювання"""
    message_id = message.id
    
    # 1. Перевіряємо дублікати
    if not message_deduplicator.can_process(message_id):
        logger.debug(f"⏭️ Пропускаю повідомлення {message_id} - вже обробляється")
        return
    
    # 2. Rate limiting
    limiter = get_limiter(message.channel.id)
    
    try:
        await limiter.wait()  # Чекаємо згідно з rate limiting
        
        # 3. Перевіряємо чи повідомлення вже є в базі
        if message_id in message_links:
            logger.debug(f"⏭️ Повідомлення {message_id} вже в базі")
            message_deduplicator.mark_done(message_id)
            return
            
        # 4. Викликаємо оригінальну логіку обробки
        route = route_for_message(message)
        if not route:
            update_checkpoint(message.channel.id, message_id)
            message_deduplicator.mark_done(message_id)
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
        text_html = discord_to_html(message.content or "", message) if message.content else ""
        
        # Розділяємо вкладення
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

                # Відправляємо залишок тексту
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
                logger.error(f"Error processing images: {e}")
                limiter.on_error()
                # Fallback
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
        
        # Відправляємо файли
        for attachment in other_attachments:
            try:
                sent = await send_discord_attachment_to_tg(attachment, tg_chat_id, thread_id)
                store["extras"].append(("doc", sent.message_id))
            except Exception as e:
                logger.warning(f"Failed to send attachment: {e}")
                limiter.on_error()

        # Зберігаємо результат
        if store["text"] is not None or store["extras"]:
            message_links[message_id] = store
            save_message_links()

        update_checkpoint(message.channel.id, message_id)
        limiter.on_success()
        message_deduplicator.mark_done(message_id)
        
    except Exception as e:
        logger.error(f"Error processing message {message_id}: {e}", exc_info=True)
        limiter.on_error()
        message_deduplicator.mark_done(message_id)  # Позначаємо як оброблене щоб уникнути циклу
        raise

# =============================================================================
# ДОДАЙТЕ ЦЮ КОМАНДУ ДО БОТА:
# =============================================================================

@bot.command()
async def quick_stats(ctx):
    """Швидка статистика фіксів"""
    try:
        processing = len(message_deduplicator._processing)
        processed = len(message_deduplicator._processed)
        limiters = len(channel_limiters)
        
        embed = discord.Embed(title="🔧 Quick Fix Statistics", color=discord.Color.green())
        embed.add_field(name="Deduplication", value=f"Processing: {processing}\nProcessed: {processed}", inline=True)
        embed.add_field(name="Rate Limiters", value=f"Active: {limiters}", inline=True)
        embed.add_field(name="Message Links", value=f"{len(message_links)}/{MAX_LINKS}", inline=True)
        
        await ctx.send(embed=embed)
        
    except Exception as e:
        await ctx.send(f"Error: {e}")

# =============================================================================
# ТЕПЕР ЗАМІНІТЬ ВИКЛИК ФУНКЦІЇ:
# =============================================================================

# Знайдіть у коді місця де викликається _process_one_discord_message
# та замініть на _process_one_discord_message_fixed

# Наприклад, у _channel_worker:
# await _process_one_discord_message(msg)  # СТАРА ВЕРСІЯ
# await _process_one_discord_message_fixed(msg)  # НОВА ВЕРСІЯ

# У resync функціях:
# await _process_one_discord_message(m)  # СТАРА ВЕРСІЯ  
# await _process_one_discord_message_fixed(m)  # НОВА ВЕРСІЯ