"""Finished answer bodies of reads whose result is a function of the request values and of the rows of one DB file.

A page of the web UI asks for the same large answer again at each view (the graph of a knowledge base: two megabytes, some hundred milliseconds to build). ``DbBodyCache`` keeps the finished body with the change token of the DB (``store.db.db_change_token``) that the caller got before its read, and optionally a secondary content fingerprint (``secondary_token``). A later request with the same key gets that body when the primary token is the same, or when the primary token changed (for example due to an unrelated write) and ``get_or_revalidate`` confirms that the secondary fingerprint is unchanged.

The caller makes the key from each value that selects or changes the answer: the knowledge base, each request parameter, each permission result, the account of the viewer, and the locale. A read that also uses another store, a file, or the current time must not use this cache.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import Any


class DbBodyCache:
    """Bodies by key, each with the primary DB change token and an optional secondary content token. The least recently used bodies go when the total is more than ``max_bytes``."""

    def __init__(self, max_bytes: int = 48 * 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[Any, Any, bytes]] = OrderedDict()
        self._bytes = 0

    def peek(self, token: Any, key: Hashable) -> bytes | None:
        """Return the body of ``key`` only when its primary token matches ``token``, without evicting on mismatch."""
        if token is None:
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry[0] != token:
                return None
            self._entries.move_to_end(key)
            return entry[2]

    def get(self, token: Any, key: Hashable) -> bytes | None:
        """The body of ``key`` when its token is ``token``. ``token`` None (the caller cannot tell if the DB changed) gives None."""
        return self.get_or_revalidate(token, key, None)

    def get_or_revalidate(
        self,
        token: Any,
        key: Hashable,
        secondary_token_fn: Callable[[], Any] | None = None,
    ) -> bytes | None:
        """Return the cached body for ``key`` on primary token match, or revalidate via ``secondary_token_fn`` when the primary token changed.

        If ``secondary_token_fn`` returns a non-None value equal to the stored secondary token, the entry is re-stamped with ``token`` and the cached body is returned without rebuilding. Otherwise the stale entry is evicted and None is returned.
        """
        if token is None:
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            entry_token, entry_secondary, body = entry
            if entry_token == token:
                self._entries.move_to_end(key)
                return body
            if secondary_token_fn is None or entry_secondary is None:
                del self._entries[key]
                self._bytes -= len(body)
                return None

        # Run the secondary SQLite check outside the lock so Tier-1 hits do not block.
        current_secondary = secondary_token_fn()

        with self._lock:
            current = self._entries.get(key)
            if current is None:
                return None
            cur_token, cur_secondary, cur_body = current
            if cur_token == token:
                self._entries.move_to_end(key)
                return cur_body
            if cur_token != entry_token or cur_secondary != entry_secondary:
                if current_secondary is not None and cur_secondary is not None and cur_secondary == current_secondary:
                    self._entries.move_to_end(key)
                    return cur_body
                return None
            if current_secondary is not None and current_secondary == entry_secondary:
                self._entries[key] = (token, entry_secondary, body)
                self._entries.move_to_end(key)
                return body
            del self._entries[key]
            self._bytes -= len(body)
            return None

    def put(
        self,
        token: Any,
        key: Hashable,
        body: bytes,
        secondary_token: Any = None,
    ) -> None:
        """Keep ``body`` for ``key`` with ``token`` and optional ``secondary_token``. Nothing is kept for a None token or for a body larger than the limit."""
        if token is None or len(body) > self.max_bytes:
            return
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._bytes -= len(old[2])
            self._entries[key] = (token, secondary_token, body)
            self._bytes += len(body)
            while self._bytes > self.max_bytes:
                _, dropped = self._entries.popitem(last=False)
                self._bytes -= len(dropped[2])

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
