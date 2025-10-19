# ШВИДКИЙ ФІКС ДУБЛЮВАННЯ ПОВІДОМЛЕНЬ
# Копіюйте цей код в ваш main.py

# =============================================================================
# КРОК 1: Додайте ці рядки ПІСЛЯ всіх імпортів, але ПЕРЕД основним кодом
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
# КРОК 2: Додайте ці команди в розділ з командами бота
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
# КРОК 3: Знайдіть функцію _process_one_discord_message і замініть її повністю
# =============================================================================