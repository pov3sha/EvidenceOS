"""Permission-scoped in-memory LRU caches for query embeddings and retrieval results.

Cache keys ALWAYS include normalized query, model digest, index version, corpus revision,
and a SHA-256 digest of the exact permitted document ID set so results are NEVER shared
across workspaces or permission scopes.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import Any
from uuid import UUID


def normalize_query(q: str) -> str:
    return " ".join(q.strip().lower().split())


def permission_scope_hash(workspace_id: UUID, permitted_doc_ids: list[UUID], scoped_doc_ids: list[UUID] | None) -> str:
    perm_part = ",".join(sorted(str(d) for d in permitted_doc_ids))
    scope_part = ",".join(sorted(str(d) for d in (scoped_doc_ids or [])))
    raw = f"{workspace_id}|{perm_part}|{scope_part}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class BoundedLRUCache:
    def __init__(self, maxsize: int = 512) -> None:
        self._maxsize = maxsize
        self._data: OrderedDict[str, Any] = OrderedDict()

    def get(self, key: str) -> Any | None:
        if key not in self._data:
            return None
        self._data.move_to_end(key)
        return self._data[key]

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()


embedding_cache = BoundedLRUCache(maxsize=1024)
retrieval_cache = BoundedLRUCache(maxsize=512)

