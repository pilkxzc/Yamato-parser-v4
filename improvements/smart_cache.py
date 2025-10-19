#!/usr/bin/env python3
"""
Покращена система кешування з автоматичним очищенням
"""
import asyncio
import threading
import pickle
import os
from typing import Any, Dict, Optional, Set
from time import time
from dataclasses import dataclass
from pathlib import Path

@dataclass
class CacheConfig:
    """Конфігурація кешу"""
    max_size: int = 10000
    ttl_seconds: int = 3600
    cleanup_interval: int = 300  # 5 хвилин
    persist_to_disk: bool = True
    disk_sync_interval: int = 60  # 1 хвилина

class SmartCache:
    """Розумний кеш з TTL та персистентністю"""
    
    def __init__(self, name: str, config: CacheConfig):
        self.name = name
        self.config = config
        self._data: Dict[Any, Any] = {}
        self._timestamps: Dict[Any, float] = {}
        self._access_count: Dict[Any, int] = {}
        self._lock = threading.RLock()
        self._cleanup_task: Optional[asyncio.Task] = None
        self._sync_task: Optional[asyncio.Task] = None
        self._disk_path = Path(f"cache_{name}.pkl")
        
        # Завантажуємо з диску якщо потрібно
        if config.persist_to_disk:
            self._load_from_disk()
    
    def get(self, key: Any, default: Any = None) -> Any:
        """Отримує значення з кешу"""
        with self._lock:
            current_time = time()
            
            if key not in self._data:
                return default
            
            # Перевіряємо TTL
            if current_time - self._timestamps[key] > self.config.ttl_seconds:
                self._remove_key(key)
                return default
            
            # Оновлюємо статистику доступу
            self._access_count[key] = self._access_count.get(key, 0) + 1
            
            return self._data[key]
    
    def set(self, key: Any, value: Any) -> None:
        """Встановлює значення в кеші"""
        with self._lock:
            current_time = time()
            
            # Очищуємо місце якщо потрібно
            if len(self._data) >= self.config.max_size and key not in self._data:
                self._evict_lru()
            
            self._data[key] = value
            self._timestamps[key] = current_time
            self._access_count[key] = self._access_count.get(key, 0) + 1
    
    def delete(self, key: Any) -> bool:
        """Видаляє ключ з кешу"""
        with self._lock:
            if key in self._data:
                self._remove_key(key)
                return True
            return False
    
    def clear(self) -> None:
        """Очищує весь кеш"""
        with self._lock:
            self._data.clear()
            self._timestamps.clear()
            self._access_count.clear()
    
    def _remove_key(self, key: Any) -> None:
        """Видаляє ключ з усіх структур даних"""
        self._data.pop(key, None)
        self._timestamps.pop(key, None)
        self._access_count.pop(key, None)
    
    def _evict_lru(self) -> None:
        """Видаляє найменш використовувані елементи"""
        if not self._data:
            return
        
        # Сортуємо за кількістю доступів і часом
        items = sorted(
            self._access_count.items(),
            key=lambda x: (x[1], self._timestamps.get(x[0], 0))
        )
        
        # Видаляємо 10% найменш використовуваних
        to_remove = max(1, len(items) // 10)
        for key, _ in items[:to_remove]:
            self._remove_key(key)
    
    def cleanup_expired(self) -> int:
        """Очищує прострочені записи"""
        with self._lock:
            current_time = time()
            expired_keys = []
            
            for key, timestamp in self._timestamps.items():
                if current_time - timestamp > self.config.ttl_seconds:
                    expired_keys.append(key)
            
            for key in expired_keys:
                self._remove_key(key)
            
            return len(expired_keys)
    
    def get_stats(self) -> Dict[str, Any]:
        """Повертає статистику кешу"""
        with self._lock:
            total_access = sum(self._access_count.values())
            return {
                'name': self.name,
                'size': len(self._data),
                'max_size': self.config.max_size,
                'fill_ratio': len(self._data) / self.config.max_size,
                'total_accesses': total_access,
                'hit_rate': total_access / max(1, len(self._access_count))
            }
    
    def _load_from_disk(self) -> None:
        """Завантажує кеш з диску"""
        try:
            if self._disk_path.exists():
                with open(self._disk_path, 'rb') as f:
                    data = pickle.load(f)
                    self._data = data.get('data', {})
                    self._timestamps = data.get('timestamps', {})
                    self._access_count = data.get('access_count', {})
                    
                # Очищуємо прострочені записи після завантаження
                self.cleanup_expired()
        except Exception as e:
            print(f"Error loading cache {self.name} from disk: {e}")
    
    def _save_to_disk(self) -> None:
        """Зберігає кеш на диск"""
        try:
            if self.config.persist_to_disk:
                data = {
                    'data': self._data,
                    'timestamps': self._timestamps,
                    'access_count': self._access_count
                }
                
                # Атомарний запис
                temp_path = self._disk_path.with_suffix('.tmp')
                with open(temp_path, 'wb') as f:
                    pickle.dump(data, f)
                
                temp_path.replace(self._disk_path)
        except Exception as e:
            print(f"Error saving cache {self.name} to disk: {e}")
    
    async def start_background_tasks(self):
        """Запускає фонові задачі"""
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
        
        if self.config.persist_to_disk and self._sync_task is None:
            self._sync_task = asyncio.create_task(self._sync_loop())
    
    async def stop_background_tasks(self):
        """Зупиняє фонові задачі"""
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None
        
        if self._sync_task:
            self._sync_task.cancel()
            try:
                await self._sync_task
            except asyncio.CancelledError:
                pass
            self._sync_task = None
        
        # Фінальне збереження
        if self.config.persist_to_disk:
            self._save_to_disk()
    
    async def _cleanup_loop(self):
        """Фонове очищення прострочених записів"""
        while True:
            try:
                await asyncio.sleep(self.config.cleanup_interval)
                removed = self.cleanup_expired()
                if removed > 0:
                    print(f"Cache {self.name}: cleaned {removed} expired entries")
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"Error in cleanup loop for cache {self.name}: {e}")
    
    async def _sync_loop(self):
        """Фонова синхронізація з диском"""
        while True:
            try:
                await asyncio.sleep(self.config.disk_sync_interval)
                self._save_to_disk()
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"Error in sync loop for cache {self.name}: {e}")

class CacheManager:
    """Менеджер для всіх кешів"""
    
    def __init__(self):
        self.caches: Dict[str, SmartCache] = {}
    
    def get_cache(self, name: str, config: Optional[CacheConfig] = None) -> SmartCache:
        """Отримує або створює кеш"""
        if name not in self.caches:
            if config is None:
                config = CacheConfig()
            self.caches[name] = SmartCache(name, config)
        
        return self.caches[name]
    
    async def start_all(self):
        """Запускає всі фонові задачі"""
        for cache in self.caches.values():
            await cache.start_background_tasks()
    
    async def stop_all(self):
        """Зупиняє всі фонові задачі"""
        for cache in self.caches.values():
            await cache.stop_background_tasks()
    
    def get_all_stats(self) -> Dict[str, Dict[str, Any]]:
        """Повертає статистику всіх кешів"""
        return {
            name: cache.get_stats()
            for name, cache in self.caches.items()
        }
    
    def clear_all(self):
        """Очищує всі кеші"""
        for cache in self.caches.values():
            cache.clear()

# Глобальний менеджер кешів
cache_manager = CacheManager()

# Допоміжні функції для сумісності
def get_cache(name: str, config: Optional[CacheConfig] = None) -> SmartCache:
    return cache_manager.get_cache(name, config)

def cache_get(cache_name: str, key: Any, default: Any = None) -> Any:
    cache = cache_manager.get_cache(cache_name)
    return cache.get(key, default)

def cache_set(cache_name: str, key: Any, value: Any) -> None:
    cache = cache_manager.get_cache(cache_name)
    cache.set(key, value)