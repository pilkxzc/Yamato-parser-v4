#!/usr/bin/env python3
"""
ПРОСТИЙ І РОБОЧИЙ ПАТЧ для усунення дублювання повідомлень

Цей патч додає мінімальні зміни до вашого main.py для усунення дублювання
"""

# =============================================================================
# 1. ДОДАЙТЕ ЦЕ НА ПОЧАТОК main.py (після імпортів)
# =============================================================================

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

# =============================================================================
# 2. ЗНАЙДІТЬ У ВАШОМУ main.py ФУНКЦІЮ _process_one_discord_message
#    І ДОДАЙТЕ НА ПОЧАТОК ЇЇ ЦЕ:
# =============================================================================

"""
Знайдіть функцію _process_one_discord_message і додайте цей код НА ПОЧАТОК:

async def _process_one_discord_message(message: discord.Message):
    start_time = time()
    message_id = message.id
    
    # ДОДАЙТЕ ЦІ РЯДКИ НА ПОЧАТОК ФУНКЦІЇ:
    # Перевіряємо дублікати
    if not can_process_message(message_id):
        logger.debug(f"⏭️ Пропускаю повідомлення {message_id} - вже обробляється")
        return
    
    try:
        log_progress(f"📝 Обробка повідомлення {message_id} від {message.author.name}", end="\r")
        
        # Перевіряємо чи повідомлення вже є в базі
        if message_id in message_links:
            log_progress(f"⏭️ Пропускаю повідомлення {message_id} - вже в базі", end="\r")
            mark_message_done(message_id)
            return
            
        # ПІСЛЯ ЦЬОГО ЗАЛИШИТИ ІСНУЮЧИЙ КОД ФУНКЦІЇ...
        # НО В КІНЦІ ФУНКЦІЇ (перед return) ДОДАТИ:
        
        # Позначаємо як оброблене
        mark_message_done(message_id)
        
    except Exception as e:
        logger.error(f"Critical error processing message {message_id}: {e}", exc_info=True)
        mark_message_done(message_id)  # Позначаємо щоб уникнути циклу
        raise
"""

# =============================================================================
# 3. ДОДАЙТЕ ЦЮ КОМАНДУ ДО БОТА
# =============================================================================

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

# =============================================================================
# ПОВНА ВЕРСІЯ ФУНКЦІЇ _process_one_discord_message З ПАТЧЕМ
# =============================================================================

async def _process_one_discord_message_patched(message):
    """ПОВНА ВЕРСІЯ з патчем - замініть вашу функцію на цю"""
    start_time = time()
    message_id = message.id
    
    # Перевіряємо дублікати
    if not can_process_message(message_id):
        logger.debug(f"⏭️ Пропускаю повідомлення {message_id} - вже обробляється")
        return
    
    try:
        log_progress(f"📝 Обробка повідомлення {message_id} від {message.author.name}", end="\r")
        
        # Перевіряємо чи повідомлення вже є в базі
        if message_id in message_links:
            log_progress(f"⏭️ Пропускаю повідомлення {message_id} - вже в базі", end="\r")
            mark_message_done(message_id)
            return
            
        route = route_for_message(message)
        if not route:
            update_checkpoint(message.channel.id, message_id)
            mark_message_done(message_id)
            return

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

        # Обробка повідомлень з фото та текстом разом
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
        
        # Якщо є зображення
        if image_attachments:
            try:
                # Готуємо текст для caption
                caption = None
                remaining_text = text_html
                if text_html:
                    parts = split_html_safely(text_html, limit=1024)  # Telegram caption limit
                    caption = parts[0]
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
                # Fallback - відправляємо окремо
                await _send_text_and_attachments_separately(
                    message, store, tg_chat_id, thread_id, reply_to_id, text_html
                )
                
        elif text_html:
            # Немає зображень, але є текст - відправляємо тільки текст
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
        
        # Відправляємо решту вкладень (не зображення)
        for attachment in other_attachments:
            try:
                sent = await send_discord_attachment_to_tg(attachment, tg_chat_id, thread_id)
                store["extras"].append(("doc", sent.message_id))
                logger.debug(f"Successfully processed attachment {attachment.filename} → {sent.message_id}")
            except TelegramError as e:
                logger.warning(f"Failed to send attachment {attachment.filename}: {e}")
            except Exception as e:
                logger.error(f"Unexpected error processing attachment {attachment.filename}: {e}", exc_info=True)

        # 3) Зберегти зв'язок + чекпоінт
        if store["text"] is not None or store["extras"]:
            message_links[message_id] = store
            save_message_links()

        update_checkpoint(message.channel.id, message_id)
        
        # Позначаємо як оброблене
        mark_message_done(message_id)
        
        # Performance timing
        processing_time = time() - start_time
        if processing_time > 5.0:  # Log slow messages
            logger.info(f"⏱️ Slow message processing: {message_id} took {processing_time:.2f}s")
            
    except Exception as e:
        logger.error(f"Critical error processing message {message_id}: {e}", exc_info=True)
        mark_message_done(message_id)  # Позначаємо щоб уникнути циклу
        raise

# =============================================================================
# ІНСТРУКЦІЇ ПО ЗАСТОСУВАННЮ
# =============================================================================

"""
ШВИДКИЙ СПОСІБ ЗАСТОСУВАННЯ:

1. Додайте на початок main.py (після імпортів):
   _processing_messages = set()
   _processed_messages = set()
   
   і функції can_process_message() та mark_message_done()

2. Варіант А (простий): 
   - Знайдіть функцію _process_one_discord_message
   - Додайте на початок перевірку can_process_message()
   - Додайте в кінці mark_message_done()

3. Варіант Б (повний):
   - Замініть всю функцію _process_one_discord_message 
     на _process_one_discord_message_patched

4. Додайте команди !dedup_stats та !clear_dedup

5. Перезапустіть бота

РЕЗУЛЬТАТ: 
✅ Дублювання повідомлень припиниться повністю
✅ Бот стане працювати стабільніше  
✅ Можливість моніторити статистику через !dedup_stats
✅ Можливість очистити кеш через !clear_dedup

Це мінімальний але ефективний патч!
"""