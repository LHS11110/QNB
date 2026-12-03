"""In-memory sliding-window limits for guessable secrets (passwords, one-time codes) and signups.

The app runs as one gunicorn worker, so process memory is the shared view of every request; a
restart clears the counters, which only ever makes the limits more lenient.
"""
import threading
import time
from collections import deque

from .runtime import RequestError


class Limiter:
    def __init__(self, limit, window, message):
        self.limit, self.window, self.message = limit, float(window), message
        self._hits = {}
        self._lock = threading.Lock()

    def _recent(self, key, now):
        hits = self._hits.get(key)
        if hits is None:
            return None
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if not hits:
            del self._hits[key]
            return None
        return hits

    def check(self, *keys):
        """Raise 429 when any key has used up its allowance."""
        now = time.monotonic()
        with self._lock:
            for key in keys:
                hits = self._recent(key, now)
                if hits is not None and len(hits) >= self.limit:
                    wait = int(self.window - (now - hits[0])) + 1
                    raise RequestError(f"{self.message} {wait}초 후에 다시 시도하세요.", 429)

    def hit(self, *keys):
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 50_000:  # bound memory under a flood of distinct keys
                for key in list(self._hits):
                    self._recent(key, now)
            for key in keys:
                self._hits.setdefault(key, deque()).append(now)

    def clear(self, *keys):
        with self._lock:
            for key in keys:
                self._hits.pop(key, None)

    def reset_for_tests(self):
        with self._lock:
            self._hits.clear()


# Failed password logins: per client address and per targeted account.
login_failures = Limiter(30, 900, "로그인 실패가 너무 많습니다.")
# Wrong TOTP / recovery codes (MFA login, enable, disable) and email codes, per account and per address.
code_failures = Limiter(10, 900, "인증 코드를 너무 많이 틀렸습니다.")
# New accounts per client address (each one reserves a VM workspace).
signups = Limiter(5, 3600, "가입 요청이 너무 많습니다.")


def reset_for_tests():
    for limiter in (login_failures, code_failures, signups):
        limiter.reset_for_tests()
