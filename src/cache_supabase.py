from typing import Any, Optional, Dict
from datetime import datetime, timedelta
from supabase import Client
import json
import hashlib
import logfire
from collections import OrderedDict

from .cache import SimpleCache


class SupabaseCache:
    def __init__(self, client: Client, ttl: int = 3600):
        self.client = client
        self.ttl = ttl
        self.table = 'cache_entries'
        
        self.memory_cache = LRUCache(maxsize=100)
        
        logfire.info("SupabaseCache initialized with TTL: {ttl}s", ttl=ttl)
    
    def _generate_key(self, key: str) -> str:
        if len(key) > 255:
            return hashlib.sha256(key.encode()).hexdigest()
        return key
    
    async def get(self, key: str) -> Optional[Any]:
        hashed_key = self._generate_key(key)
        
        value = self.memory_cache.get(hashed_key)
        if value is not None:
            logfire.debug("Cache hit (memory): {key}", key=key[:50])
            return value
        
        try:
            response = self.client.table(self.table).select("*").eq('cache_key', hashed_key).execute()
            
            if response.data and len(response.data) > 0:
                entry = response.data[0]
                expires_at = datetime.fromisoformat(entry['expires_at'].replace('Z', '+00:00'))
                
                if datetime.now(expires_at.tzinfo) < expires_at:
                    value = entry['cache_value']
                    self.memory_cache.put(hashed_key, value)
                    logfire.debug("Cache hit (Supabase): {key}", key=key[:50])
                    return value
                else:
                    self.client.table(self.table).delete().eq('cache_key', hashed_key).execute()
                    logfire.debug("Cache expired: {key}", key=key[:50])
            else:
                logfire.debug("Cache miss: {key}", key=key[:50])
            
            return None
            
        except Exception as e:
            logfire.error("Cache get error: {error}", error=str(e))
            return None
    
    async def set(self, key: str, value: Any) -> None:
        hashed_key = self._generate_key(key)
        
        try:
            expires_at = datetime.now() + timedelta(seconds=self.ttl)
            
            data = {
                'cache_key': hashed_key,
                'cache_value': value,
                'expires_at': expires_at.isoformat()
            }
            
            self.client.table(self.table).upsert(data).execute()
            
            self.memory_cache.put(hashed_key, value)
            
            logfire.debug("Cache set: {key}", key=key[:50])
            
        except Exception as e:
            logfire.error("Cache set error: {error}", error=str(e))
    
    async def clear_expired(self) -> int:
        try:
            response = self.client.table(self.table).delete().lt('expires_at', datetime.now().isoformat()).execute()
            count = len(response.data) if response.data else 0
            logfire.info("Cleared {count} expired cache entries", count=count)
            return count
        except Exception as e:
            logfire.error("Failed to clear expired cache: {error}", error=str(e))
            return 0


class LRUCache:
    def __init__(self, maxsize: int = 128):
        self.maxsize = maxsize
        self.cache = OrderedDict()
    
    def get(self, key: str) -> Optional[Any]:
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        return None
    
    def put(self, key: str, value: Any) -> None:
        if key in self.cache:
            self.cache.move_to_end(key)
        self.cache[key] = value
        
        if len(self.cache) > self.maxsize:
            self.cache.popitem(last=False)


class HybridCache:
    def __init__(self, supabase_client: Client, memory_ttl: int = 300, persistent_ttl: int = 3600):
        self.memory_cache = SimpleCache(ttl=memory_ttl)
        self.supabase_cache = SupabaseCache(supabase_client, ttl=persistent_ttl)
    
    async def get(self, key: str, use_persistent: bool = True) -> Optional[Any]:
        value = await self.memory_cache.get(key)
        if value is not None:
            return value
        
        if use_persistent:
            value = await self.supabase_cache.get(key)
            if value is not None:
                await self.memory_cache.set(key, value)
                return value
        
        return None
    
    async def set(self, key: str, value: Any, use_persistent: bool = True) -> None:
        await self.memory_cache.set(key, value)
        
        if use_persistent:
            await self.supabase_cache.set(key, value)
    
    async def clear_expired(self) -> None:
        await self.memory_cache.clear_expired()
        await self.supabase_cache.clear_expired()
