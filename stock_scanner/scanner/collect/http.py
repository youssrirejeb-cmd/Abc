"""Accès HTTP robuste : limitation de débit, reprises avec backoff exponentiel."""
from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any

import requests

log = logging.getLogger("scanner.http")


class RateLimiter:
    """Limiteur de débit thread-safe (requêtes par seconde)."""

    def __init__(self, per_second: float):
        self.interval = 1.0 / max(per_second, 0.01)
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                time.sleep(self._next - now)
                now = time.monotonic()
            self._next = now + self.interval


class HttpClient:
    def __init__(self, user_agent: str, per_second: float = 5, max_retries: int = 4, timeout: int = 30):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"})
        self.limiter = RateLimiter(per_second)
        self.max_retries = max_retries
        self.timeout = timeout

    def get(self, url: str, **kw) -> requests.Response | None:
        """GET avec reprises. Retourne None si 404 (ressource absente)."""
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.wait()
            try:
                r = self.session.get(url, timeout=self.timeout, **kw)
                if r.status_code == 404:
                    return None
                if r.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
                r.raise_for_status()
                return r
            except (requests.RequestException, ValueError) as exc:  # noqa: PERF203
                last_exc = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status == 403 and attempt >= 1:
                    break
                delay = min(60, (2 ** attempt) + random.random())
                log.debug("GET %s échec (%s), nouvelle tentative dans %.1fs", url, exc, delay)
                time.sleep(delay)
        log.warning("GET %s abandonné après %d tentatives : %s", url, self.max_retries + 1, last_exc)
        return None

    def get_json(self, url: str, **kw) -> Any | None:
        r = self.get(url, **kw)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            log.warning("Réponse JSON invalide pour %s", url)
            return None

    def get_text(self, url: str, **kw) -> str | None:
        r = self.get(url, **kw)
        return r.text if r is not None else None
