"""Per-caller rate limit (plan 2.2): a sliding one-minute window kept in memory (one server process)."""
import threading
import time
from collections import defaultdict, deque

from kb import config
from kb.services.errors import KbError

_hits: dict[str, deque] = defaultdict(deque)
_lock = threading.Lock()
WINDOW = 60.0


def check(key: str) -> None:
    limit = int(config.get("auth", "rate_limit_per_minute", default=120))
    now = time.monotonic()
    with _lock:
        q = _hits[key]
        while q and q[0] <= now - WINDOW:
            q.popleft()
        if len(q) >= limit:
            wait = max(1, int(q[0] + WINDOW - now) + 1)
            e = KbError("rate_limited", f"more than {limit} requests in a minute", f"retry in {wait} s")
            e.retry_after = wait
            raise e
        q.append(now)


def reset() -> None:
    with _lock:
        _hits.clear()
