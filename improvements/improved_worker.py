#!/usr/bin/env python3
"""
Покращений воркер з proper rate limiting та error handling
"""
import asyncio
import logging
from typing import Dict, Optional
from time import time
from collections import deque
from dataclasses import dataclass

@dataclass
class RateLimitConfig:
    """Конфігурація rate limiting"""
    max_requests_per_minute: int = 30
    max_requests_per_hour: int = 1000
    base_delay: float = 2.0
    max_delay: float = 60.0
    backoff_multiplier: float = 1.5

class SmartRateLimiter:
    """Розумний rate limiter з адаптивним контролем"""
    
    def __init__(self, config: RateLimitConfig):
        self.config = config
        self.requests_minute = deque()
        self.requests_hour = deque()
        self.current_delay = config.base_delay
        self.consecutive_errors = 0
        
    async def wait_if_needed(self):
        """Чекає якщо потрібно згідно з rate limiting"""
        current_time = time()
        
        # Очищуємо старі записи
        cutoff_minute = current_time - 60
        cutoff_hour = current_time - 3600
        
        while self.requests_minute and self.requests_minute[0] < cutoff_minute:
            self.requests_minute.popleft()
            
        while self.requests_hour and self.requests_hour[0] < cutoff_hour:
            self.requests_hour.popleft()
        
        # Перевіряємо ліміти
        delay_needed = 0
        
        if len(self.requests_minute) >= self.config.max_requests_per_minute:
            delay_needed = max(delay_needed, 60 - (current_time - self.requests_minute[0]))
            
        if len(self.requests_hour) >= self.config.max_requests_per_hour:
            delay_needed = max(delay_needed, 3600 - (current_time - self.requests_hour[0]))
        
        # Додаємо базову затримку
        delay_needed = max(delay_needed, self.current_delay)
        
        if delay_needed > 0:
            await asyncio.sleep(delay_needed)
        
        # Записуємо запит
        current_time = time()
        self.requests_minute.append(current_time)
        self.requests_hour.append(current_time)
    
    def on_success(self):
        """Викликається при успішному запиті"""
        self.consecutive_errors = 0
        # Зменшуємо затримку
        self.current_delay = max(
            self.config.base_delay,
            self.current_delay / self.config.backoff_multiplier
        )
    
    def on_error(self, is_rate_limit_error: bool = False):
        """Викликається при помилці"""
        self.consecutive_errors += 1
        
        if is_rate_limit_error:
            # Агресивне збільшення затримки для rate limit помилок
            self.current_delay = min(
                self.config.max_delay,
                self.current_delay * (self.config.backoff_multiplier ** 2)
            )
        else:
            # Помірне збільшення для інших помилок
            self.current_delay = min(
                self.config.max_delay,
                self.current_delay * self.config.backoff_multiplier
            )

class ImprovedChannelWorker:
    """Покращений воркер каналу"""
    
    def __init__(self, channel_id: int, process_func, logger: logging.Logger):
        self.channel_id = channel_id
        self.process_func = process_func
        self.logger = logger
        self.queue = asyncio.Queue(maxsize=1000)  # Обмежуємо розмір черги
        self.rate_limiter = SmartRateLimiter(RateLimitConfig())
        self.is_running = False
        self.stats = {
            'processed': 0,
            'errors': 0,
            'start_time': None
        }
    
    async def add_message(self, message, is_backfill: bool = False):
        """Додає повідомлення до черги"""
        try:
            # Не блокуємо якщо черга повна
            self.queue.put_nowait((message, is_backfill))
        except asyncio.QueueFull:
            self.logger.warning(f"Queue full for channel {self.channel_id}, dropping message {message.id}")
            return False
        return True
    
    async def start(self):
        """Запускає воркер"""
        if self.is_running:
            return
            
        self.is_running = True
        self.stats['start_time'] = time()
        self.logger.info(f"Starting improved worker for channel {self.channel_id}")
        
        while self.is_running:
            try:
                # Отримуємо повідомлення з таймаутом
                try:
                    message, is_backfill = await asyncio.wait_for(
                        self.queue.get(), 
                        timeout=30.0
                    )
                except asyncio.TimeoutError:
                    # Періодична перевірка стану
                    continue
                
                # Rate limiting
                await self.rate_limiter.wait_if_needed()
                
                # Обробляємо повідомлення
                try:
                    await self.process_func(message)
                    self.rate_limiter.on_success()
                    self.stats['processed'] += 1
                    
                except Exception as e:
                    self.stats['errors'] += 1
                    is_rate_limit = 'rate' in str(e).lower() or 'flood' in str(e).lower()
                    self.rate_limiter.on_error(is_rate_limit)
                    
                    if is_rate_limit:
                        self.logger.warning(f"Rate limit hit for channel {self.channel_id}: {e}")
                        # Додаткова затримка для rate limit помилок
                        await asyncio.sleep(30)
                    else:
                        self.logger.error(f"Error processing message in channel {self.channel_id}: {e}")
                
                finally:
                    self.queue.task_done()
                    
            except Exception as e:
                self.logger.error(f"Critical error in worker for channel {self.channel_id}: {e}")
                await asyncio.sleep(5)
    
    def stop(self):
        """Зупиняє воркер"""
        self.is_running = False
    
    def get_stats(self) -> Dict:
        """Повертає статистику воркера"""
        runtime = time() - (self.stats['start_time'] or time())
        return {
            'channel_id': self.channel_id,
            'processed': self.stats['processed'],
            'errors': self.stats['errors'],
            'queue_size': self.queue.qsize(),
            'runtime_seconds': runtime,
            'messages_per_minute': (self.stats['processed'] / max(1, runtime)) * 60,
            'current_delay': self.rate_limiter.current_delay
        }

# Глобальний менеджер воркерів
class WorkerManager:
    """Менеджер для всіх воркерів"""
    
    def __init__(self, process_func, logger: logging.Logger):
        self.process_func = process_func
        self.logger = logger
        self.workers: Dict[int, ImprovedChannelWorker] = {}
        self.worker_tasks: Dict[int, asyncio.Task] = {}
    
    async def ensure_worker(self, channel_id: int):
        """Забезпечує наявність воркера для каналу"""
        if channel_id not in self.workers:
            worker = ImprovedChannelWorker(channel_id, self.process_func, self.logger)
            self.workers[channel_id] = worker
            
            # Запускаємо воркер
            task = asyncio.create_task(worker.start())
            self.worker_tasks[channel_id] = task
            
            # Додаємо обробник завершення
            task.add_done_callback(
                lambda t, cid=channel_id: self._on_worker_done(t, cid)
            )
    
    async def add_message(self, channel_id: int, message, is_backfill: bool = False):
        """Додає повідомлення до воркера каналу"""
        await self.ensure_worker(channel_id)
        worker = self.workers[channel_id]
        return await worker.add_message(message, is_backfill)
    
    def _on_worker_done(self, task: asyncio.Task, channel_id: int):
        """Обробляє завершення воркера"""
        try:
            task.result()
        except Exception as e:
            self.logger.error(f"Worker for channel {channel_id} crashed: {e}")
        
        # Очищуємо записи
        self.workers.pop(channel_id, None)
        self.worker_tasks.pop(channel_id, None)
    
    def get_all_stats(self) -> Dict:
        """Повертає статистику всіх воркерів"""
        return {
            cid: worker.get_stats() 
            for cid, worker in self.workers.items()
        }
    
    async def shutdown_all(self):
        """Зупиняє всіх воркерів"""
        for worker in self.workers.values():
            worker.stop()
        
        # Чекаємо завершення всіх задач
        if self.worker_tasks:
            await asyncio.gather(
                *self.worker_tasks.values(),
                return_exceptions=True
            )
        
        self.workers.clear()
        self.worker_tasks.clear()