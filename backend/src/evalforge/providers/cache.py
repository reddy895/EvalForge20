"""Configuration-scoped caching utilities for inference responses and embeddings."""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from copy import deepcopy
from typing import Any


def build_inference_cache_key(
    *,
    provider: str,
    model: str,
    prompt: str | None = None,
    messages: list[dict[str, Any]] | None = None,
    system_prompt: str | None = None,
    temperature: float | None = None,
    top_p: float | None = None,
    seed: int | None = None,
    max_tokens: int | None = None,
    context_length: int | None = None,
    json_schema: dict[str, Any] | None = None,
    stop: list[str] | None = None,
) -> str:
    """Compute a deterministic cache key scoped by provider, model, prompt, and decoding params."""
    payload = {
        "provider": (provider or "").strip().lower(),
        "model": (model or "").strip(),
        "prompt": prompt,
        "messages": messages,
        "system_prompt": system_prompt,
        "temperature": temperature,
        "top_p": top_p,
        "seed": seed,
        "max_tokens": max_tokens,
        "context_length": context_length,
        "json_schema": json_schema,
        "stop": stop,
    }
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ScopedInferenceCache:
    """Bounded FIFO/LRU cache returning deep-copied inference payloads only on exact config match."""

    def __init__(self, max_entries: int = 512) -> None:
        self._max_entries = max(1, max_entries)
        self._store: OrderedDict[str, Any] = OrderedDict()

    def get(self, key: str) -> Any | None:
        if key not in self._store:
            return None
        self._store.move_to_end(key)
        return deepcopy(self._store[key])

    def set(self, key: str, value: Any) -> None:
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = deepcopy(value)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()

    def __len__(self) -> int:
        return len(self._store)


class ScopedEmbeddingCache:
    """Bounded embedding cache keyed by (embedding_model, normalized_text)."""

    def __init__(self, max_entries: int = 1024) -> None:
        self._max_entries = max(1, max_entries)
        self._store: OrderedDict[str, list[float]] = OrderedDict()

    @staticmethod
    def build_key(embedding_model: str, text: str) -> str:
        payload = f"{embedding_model.strip()}\x00{text}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, embedding_model: str, text: str) -> list[float] | None:
        key = self.build_key(embedding_model, text)
        if key not in self._store:
            return None
        self._store.move_to_end(key)
        return list(self._store[key])

    def set(self, embedding_model: str, text: str, vector: list[float]) -> None:
        key = self.build_key(embedding_model, text)
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = list(vector)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()


_global_embedding_cache = ScopedEmbeddingCache()


def get_embedding_cache() -> ScopedEmbeddingCache:
    """Return shared bounded embedding cache scoped by model identifier."""
    return _global_embedding_cache
