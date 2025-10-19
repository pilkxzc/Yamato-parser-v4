#!/usr/bin/env python3
"""
Мінімальний патч для виправлення синтаксичних помилок
"""

def fix_function():
    with open('main.py', 'r', encoding='utf-8') as f:
        content = f.read()
    
    # Знаходимо початок функції _process_one_discord_message
    func_start = content.find('async def _process_one_discord_message(message: discord.Message):')
    if func_start == -1:
        print("Функція не знайдена!")
        return
    
    # Знаходимо наступну функцію
    next_func = content.find('\n@bot.event\nasync def on_ready():', func_start)
    if next_func == -1:
        next_func = content.find('\nasync def ', func_start + 100)
    
    if next_func == -1:
        print("Кінець функції не знайдено!")
        return
    
    print(f"Функція знайдена з {func_start} до {next_func}")
    
    # Витягуємо функцію
    before = content[:func_start]
    function_body = content[func_start:next_func]
    after = content[next_func:]
    
    # Проста заміна функції на мінімальну версію
    new_function = '''async def _process_one_discord_message(message: discord.Message):
    start_time = time()
    message_id = message.id
    
    # Перевіряємо дублікати
    if not can_process_message(message_id):
        logger.debug(f"⏭️ Пропускаю повідомлення {message_id} - вже обробляється")
        return
    
    try:
        log_progress(f"📝 Обробка повідомлення {message_id} від {message.author.name}", end="\\r")
        if message_id in message_links:
            log_progress(f"⏭️ Пропускаю повідомлення {message_id} - вже існує", end="\\r")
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
        image_attachments = []
        other_attachments = []
        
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
                        await send_to_tg_simple(tg_chat_id, attachment.filename, data, reply_to_id)
                    except Exception as e:
                        logger.error(f"Failed to send image {attachment.filename}: {e}")
            except Exception as e:
                logger.error(f"Error processing images: {e}")
        
        # Обробляємо інші файли
        for attachment in other_attachments:
            try:
                data = await attachment.read()
                await send_to_tg_simple(tg_chat_id, attachment.filename, data, reply_to_id)
            except Exception as e:
                logger.error(f"Failed to send attachment {attachment.filename}: {e}")
        
        # Відправляємо текст якщо є
        if text_html:
            try:
                await send_text_to_tg(tg_chat_id, text_html, reply_to_id)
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

'''
    
    # Створюємо новий файл
    new_content = before + new_function + after
    
    with open('main.py', 'w', encoding='utf-8') as f:
        f.write(new_content)
    
    print("Функція замінена на спрощену версію!")

# Простий хелпер для відправки до Telegram
def add_helper_functions():
    with open('main.py', 'r', encoding='utf-8') as f:
        content = f.read()
    
    # Додаємо helper функції якщо їх немає
    helper_code = '''

async def send_to_tg_simple(chat_id, filename, data, reply_to_id=None):
    """Простий хелпер для відправки файлів до Telegram"""
    try:
        if filename.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp')):
            await tg_app.send_photo(chat_id, data, reply_to_message_id=reply_to_id)
        else:
            await tg_app.send_document(chat_id, data, filename=filename, reply_to_message_id=reply_to_id)
    except Exception as e:
        logger.error(f"Error sending {filename}: {e}")
        raise

async def send_text_to_tg(chat_id, text, reply_to_id=None):
    """Простий хелпер для відправки тексту до Telegram"""
    try:
        await tg_app.send_message(chat_id, text, reply_to_message_id=reply_to_id, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error sending text: {e}")
        raise

'''
    
    if 'send_to_tg_simple' not in content:
        # Додаємо перед функцією _process_one_discord_message
        func_pos = content.find('async def _process_one_discord_message')
        if func_pos != -1:
            new_content = content[:func_pos] + helper_code + content[func_pos:]
            with open('main.py', 'w', encoding='utf-8') as f:
                f.write(new_content)
            print("Helper функції додано!")
        else:
            print("Не знайдено місце для helper функцій")
    else:
        print("Helper функції вже існують")

if __name__ == '__main__':
    fix_function()
    add_helper_functions()