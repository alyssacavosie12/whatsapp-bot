"""Short-lived per-sender conversation memory for AI replies.

Without memory every message is answered in isolation, so follow-ups like
"yes", "how much?" or "and for lips?" lose their context and the bot cannot
carry a customer from question to booking.

Privacy design:
- Only the last few turns are kept, and only for ``CONVERSATION_TTL_SECONDS``
  (default 6 hours), far inside the inbox retention window.
- Messages classified as sensitive are never written here (the caller skips
  them), matching the Privacy Notice promise that they avoid AI processing.
- Keys are a SHA-256 hash of the sender id, never the raw phone number.
- ``forget`` is called on opt-out and on ARCO deletion.

Backed by Redis when REDIS_URL is set (shared across gunicorn workers),
otherwise a bounded in-memory store for single-process runs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Final

from core.cache import get_redis
from settings import (
    CONVERSATION_MAX_TURNS,
    CONVERSATION_TTL_SECONDS,
    REDIS_URL,
)

logger = logging.getLogger(__name__)

REDIS_KEY_PREFIX: Final = "wa:conv:"
MAX_LOCAL_CONVERSATIONS: Final = 5_000
MAX_STORED_MESSAGE_CHARS: Final = 1_500
USER_ROLE: Final = "user"
ASSISTANT_ROLE: Final = "assistant"

Turn = dict[str, str]

_local_lock = threading.Lock()
_local_store: OrderedDict[str, tuple[float, list[Turn]]] = OrderedDict()


def _enabled() -> bool:
    return CONVERSATION_MAX_TURNS > 0 and CONVERSATION_TTL_SECONDS > 0


def _key(sender_id: str) -> str:
    digest = hashlib.sha256(sender_id.encode("utf-8")).hexdigest()
    return REDIS_KEY_PREFIX + digest


def _max_messages() -> int:
    return CONVERSATION_MAX_TURNS * 2


def _clean(turns: object) -> list[Turn]:
    """Return only well-formed turns from stored data."""
    if not isinstance(turns, list):
        return []

    return [
        {"role": turn["role"], "content": turn["content"]}
        for turn in turns
        if isinstance(turn, dict)
        and turn.get("role") in (USER_ROLE, ASSISTANT_ROLE)
        and isinstance(turn.get("content"), str)
        and turn["content"]
    ]


def get_history(sender_id: str) -> list[Turn]:
    """Return recent turns for a sender, oldest first. Never raises."""
    if not sender_id or not _enabled():
        return []

    key = _key(sender_id)

    if REDIS_URL:
        try:
            raw = get_redis(REDIS_URL).get(key)
            return _clean(json.loads(raw)) if raw else []
        except Exception as exc:
            logger.error("conversation_read_failed error=%s", exc.__class__.__name__)
            return []

    with _local_lock:
        entry = _local_store.get(key)
        if entry is None:
            return []
        expires_at, turns = entry
        if time.time() > expires_at:
            _local_store.pop(key, None)
            return []
        return [dict(turn) for turn in turns]


def remember_exchange(sender_id: str, user_text: str, assistant_text: str) -> None:
    """Append one customer message and the bot's reply. Never raises."""
    if not sender_id or not _enabled() or not user_text or not assistant_text:
        return

    turns = get_history(sender_id)
    turns.append({"role": USER_ROLE, "content": user_text[:MAX_STORED_MESSAGE_CHARS]})
    turns.append({"role": ASSISTANT_ROLE, "content": assistant_text[:MAX_STORED_MESSAGE_CHARS]})
    turns = turns[-_max_messages() :]
    key = _key(sender_id)

    if REDIS_URL:
        try:
            get_redis(REDIS_URL).setex(key, CONVERSATION_TTL_SECONDS, json.dumps(turns))
        except Exception as exc:
            logger.error("conversation_write_failed error=%s", exc.__class__.__name__)
        return

    with _local_lock:
        _local_store[key] = (time.time() + CONVERSATION_TTL_SECONDS, turns)
        _local_store.move_to_end(key)
        while len(_local_store) > MAX_LOCAL_CONVERSATIONS:
            _local_store.popitem(last=False)


def forget(sender_id: str) -> None:
    """Delete a sender's conversation memory (opt-out / ARCO). Never raises."""
    if not sender_id:
        return

    key = _key(sender_id)

    if REDIS_URL:
        try:
            get_redis(REDIS_URL).delete(key)
        except Exception as exc:
            logger.error("conversation_forget_failed error=%s", exc.__class__.__name__)
        return

    with _local_lock:
        _local_store.pop(key, None)


def reset_local_store() -> None:
    """Clear the in-memory store (tests)."""
    with _local_lock:
        _local_store.clear()
