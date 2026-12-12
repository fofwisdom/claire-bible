"""Finished answer bodies of reads whose result is a function of the request values and of the rows of one DB file.

A page of the web UI asks for the same large answer again at each view (the graph of a knowledge base: two megabytes, some hundred milliseconds to build). ``DbBodyCache`` keeps the finished body with the change token of the DB (``store.db.db_change_token``) that the caller got before its read. A later request with the same key gets that body only while the token is the same: after each commit that changes the DB, the answer is built again.

The caller makes the key from each value that selects or changes the answer: the knowledge base, each request parameter, each permission result, the account of the viewer, and the locale. A read that also uses another store, a file, or the current time must not use this cache.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Hashable
from typing import Any


class DbBodyCache:
    """Bodies by key, each with the change token of its read. The least recently used bodies go when the total is more than ``max_bytes``."""

    def __init__(self, max_bytes: int = 48 * 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[Any, bytes]] = OrderedDict()
        self._bytes = 0

    def get(self, token: Any, key: Hashable) -> bytes | None:
        """The body of ``key`` when its token is ``token``. ``token`` None (the caller cannot tell if the DB changed) gives None."""
        if token is None:
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry[0] != token:
                del self._entries[key]
                self._bytes -= len(entry[1])
                return None
            self._entries.move_to_end(key)
            return entry[1]

    def put(self, token: Any, key: Hashable, body: bytes) -> None:
        """Keep ``body`` for ``key``. ``token`` is the token that the caller got before it read the DB. Nothing is kept for a None token or for a body larger than the limit."""
        if token is None or len(body) > self.max_bytes:
            return
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._bytes -= len(old[1])
            self._entries[key] = (token, body)
            self._bytes += len(body)
            while self._bytes > self.max_bytes:
                _, dropped = self._entries.popitem(last=False)
                self._bytes -= len(dropped[1])

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
