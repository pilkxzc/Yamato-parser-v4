#!/usr/bin/env python3
"""
Патч для інтеграції покращень у основний код бота
"""

# Додавання на початок main.py після імпортів:

from improvements.deduplication import message_deduplicator, process_message_with_deduplication
from improvements.improved_worker import WorkerManager, RateLimitConfig
from improvements.smart_cache import cache_manager, get_cache, CacheConfig

# Заміна глобальних змінних:
# Замість старих кешів використовуємо нові
message_cache = get_cache('messages', CacheConfig(max_size=5000, ttl_seconds=7200))
file_cache = get_cache('files', CacheConfig(max_size=1000, ttl_seconds=3600))
user_cache = get_cache('users', CacheConfig(max_size=2000, ttl_seconds=86400))
route_cache = get_cache('routes', CacheConfig(max_size=1000, ttl_seconds=86400))

# Глобальний менеджер воркерів
worker_manager = None

# Покращена функція обробки повідомлень
async def _process_one_discord_message_improved(message: discord.Message):
    """Покращена обробка повідомлень з захистом від дублювання"""
    # Перевіряємо дублікати
    if not message_deduplicator.mark_processing(message.id):
        logger.debug(f"Message {message.id} already processing or processed")
        return
    
    try:
        # Викликаємо оригінальну функцію
        await _process_one_discord_message_original(message)
        message_deduplicator.mark_completed(message.id)
    except Exception as e:
        message_deduplicator.mark_failed(message.id)
        raise e

# Зберігаємо оригінальну функцію
_process_one_discord_message_original = _process_one_discord_message
_process_one_discord_message = _process_one_discord_message_improved

# Покращена обробка нових повідомлень
@bot.event
async def on_message_improved(message: discord.Message):
    if message.author.bot:
        return
    
    global worker_manager
    if worker_manager is None:
        worker_manager = WorkerManager(_process_one_discord_message, logger)
    
    # Додаємо до воркера з перевіркою дублікатів
    ch_id = message.channel.id
    success = await worker_manager.add_message(ch_id, message, False)
    
    if not success:
        logger.warning(f"Failed to queue message {message.id} for channel {ch_id}")
    
    await bot.process_commands(message)

# Заміна обробника
bot.remove_listener(on_message)
bot.add_listener(on_message_improved, 'on_message')

# Покращена ініціалізація
async def initialize_improved_components():
    """Ініціалізація покращених компонентів"""
    global worker_manager
    
    try:
        # Запускаємо кеш менеджер
        await cache_manager.start_all()
        logger.info("Cache manager started")
        
        # Ініціалізуємо воркер менеджер
        worker_manager = WorkerManager(_process_one_discord_message, logger)
        logger.info("Worker manager initialized")
        
        # Запускаємо воркери для всіх каналів в конфігурації
        for channel_id in DIRECT_MAP.keys():
            await worker_manager.ensure_worker(channel_id)
            logger.info(f"Worker ensured for channel {channel_id}")
        
        logger.info("All improved components initialized successfully")
        
    except Exception as e:
        logger.error(f"Failed to initialize improved components: {e}", exc_info=True)
        raise

# Покращена функція завершення
async def shutdown_improved_components():
    """Завершення роботи покращених компонентів"""
    global worker_manager
    
    try:
        if worker_manager:
            await worker_manager.shutdown_all()
            logger.info("Worker manager shut down")
        
        await cache_manager.stop_all()
        logger.info("Cache manager stopped")
        
    except Exception as e:
        logger.error(f"Error during improved components shutdown: {e}", exc_info=True)

# Покращена команда статистики
@bot.command()
async def stats_improved(ctx):
    """Показує детальну статистику бота"""
    try:
        # Статистика кешів
        cache_stats = cache_manager.get_all_stats()
        
        # Статистика воркерів
        worker_stats = {}
        if worker_manager:
            worker_stats = worker_manager.get_all_stats()
        
        # Статистика дедуплікації
        dedup_stats = {
            'processing_count': len(message_deduplicator._processing),
            'processed_count': len(message_deduplicator._processed)
        }
        
        # Формуємо повідомлення
        embed = discord.Embed(title="🔍 Improved Bot Statistics", color=discord.Color.green())
        
        # Кеші
        cache_text = []
        for name, stats in cache_stats.items():
            cache_text.append(
                f"**{name}**: {stats['size']}/{stats['max_size']} "
                f"({stats['fill_ratio']:.1%}), hits: {stats['total_accesses']}"
            )
        
        if cache_text:
            embed.add_field(
                name="📊 Cache Statistics",
                value="\n".join(cache_text),
                inline=False
            )
        
        # Воркери
        if worker_stats:
            worker_text = []
            for cid, stats in worker_stats.items():
                worker_text.append(
                    f"**Ch {cid}**: {stats['processed']} msg, "
                    f"{stats['messages_per_minute']:.1f}/min, "
                    f"delay: {stats['current_delay']:.1f}s"
                )
            
            embed.add_field(
                name="⚙️ Worker Statistics", 
                value="\n".join(worker_text[:5]),  # Показуємо тільки перші 5
                inline=False
            )
        
        # Дедуплікація
        embed.add_field(
            name="🔄 Deduplication",
            value=f"Processing: {dedup_stats['processing_count']}, "
                  f"Processed: {dedup_stats['processed_count']}",
            inline=False
        )
        
        await ctx.send(embed=embed)
        
    except Exception as e:
        await ctx.send(f"Error getting improved statistics: {e}")
        logger.error(f"Error in stats_improved command: {e}", exc_info=True)

# Заміна основної функції main
async def main_improved():
    """Покращена головна функція"""
    logger.info("🚀 Starting improved bot...")
    
    try:
        # Перевіряємо токени
        if not DISCORD_TOKEN or not TELEGRAM_TOKEN:
            raise RuntimeError("Tokens not configured")
        
        # Ініціалізуємо покращені компоненти
        await initialize_improved_components()
        
        # Налаштовуємо обробники сигналів
        loop = asyncio.get_running_loop()
        
        def signal_handler(signum):
            logger.info(f"Received signal {signum}, shutting down...")
            loop.create_task(graceful_shutdown())
        
        try:
            import signal
            for sig in (signal.SIGINT, signal.SIGTERM):
                if hasattr(signal, sig.name):
                    loop.add_signal_handler(sig, lambda s=sig: signal_handler(s))
        except (ImportError, NotImplementedError):
            logger.info("Signal handlers not available on this platform")
        
        # Запускаємо Discord бота
        try:
            await bot.start(DISCORD_TOKEN)
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received")
        finally:
            await graceful_shutdown()
            
    except Exception as e:
        logger.error(f"Critical error in improved main: {e}", exc_info=True)
    finally:
        # Закриваємо всі handler-и
        for handler in logger.handlers[:]:
            handler.close()
            logger.removeHandler(handler)

async def graceful_shutdown():
    """Грациозне завершення роботи"""
    logger.info("Starting graceful shutdown...")
    
    try:
        # Зупиняємо прийом нових повідомлень
        stop_event.set()
        
        # Завершуємо покращені компоненти
        await shutdown_improved_components()
        
        # Зберігаємо дані
        save_message_links()
        save_checkpoints()
        logger.info("Data saved successfully")
        
        # Закриваємо Discord з'єднання
        if not bot.is_closed():
            await bot.close()
        
        logger.info("Graceful shutdown completed")
        
    except Exception as e:
        logger.error(f"Error during graceful shutdown: {e}", exc_info=True)

# Заміна точки входу
if __name__ == "__main__":
    try:
        asyncio.run(main_improved())
    except KeyboardInterrupt:
        print("\n👋 Bot stopped by user")
    except Exception as e:
        print(f"❌ Fatal error: {e}")
        import traceback
        traceback.print_exc()