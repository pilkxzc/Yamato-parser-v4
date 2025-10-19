#!/usr/bin/env python3
"""
Покращення для запобігання дублювання повідомлень
"""
import asyncio
import threading
from typing import Set, Dict, Optional
from time import time

class MessageDeduplicator:
    """Клас для запобігання дублювання повідомлень"""
    
    def __init__(self, ttl_seconds: int = 3600):
        self._processing: Set[int] = set()
        self._processed: Dict[int, float] = {}
        self._lock = threading.RLock()
        self._ttl = ttl_seconds
        
    def is_processing_or_processed(self, message_id: int) -> bool:
        """Перевіряє чи повідомлення вже обробляється або оброблено"""
        with self._lock:
            # Очищуємо старі записи
            self._cleanup_old_entries()
            
            # Перевіряємо чи повідомлення вже обробляється
            if message_id in self._processing:
                return True
                
            # Перевіряємо чи повідомлення вже оброблено
            if message_id in self._processed:
                return True
                
            return False
    
    def mark_processing(self, message_id: int) -> bool:
        """Позначає повідомлення як таке що обробляється. Повертає True якщо успішно"""
        with self._lock:
            if self.is_processing_or_processed(message_id):
                return False
                
            self._processing.add(message_id)
            return True
    
    def mark_completed(self, message_id: int):
        """Позначає повідомлення як оброблене"""
        with self._lock:
            self._processing.discard(message_id)
            self._processed[message_id] = time()
    
    def mark_failed(self, message_id: int):
        """Позначає повідомлення як неуспішно оброблене (можна повторити)"""
        with self._lock:
            self._processing.discard(message_id)
    
    def _cleanup_old_entries(self):
        """Очищає старі записи"""
        current_time = time()
        cutoff = current_time - self._ttl
        
        # Видаляємо старі оброблені повідомлення
        to_remove = [
            msg_id for msg_id, timestamp in self._processed.items()
            if timestamp < cutoff
        ]
        for msg_id in to_remove:
            self._processed.pop(msg_id, None)

# Глобальний деduplicator
message_deduplicator = MessageDeduplicator()

async def process_message_with_deduplication(message, process_func):
    """Wrapper для обробки повідомлень з захистом від дублювання"""
    message_id = message.id
    
    # Перевіряємо чи можемо обробляти
    if not message_deduplicator.mark_processing(message_id):
        return False  # Вже обробляється або оброблено
    
    try:
        await process_func(message)
        message_deduplicator.mark_completed(message_id)
        return True
    except Exception as e:
        message_deduplicator.mark_failed(message_id)
        raise e