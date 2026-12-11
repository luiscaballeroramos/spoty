"""Process-wide admission and cooldown for outbound Spotify requests."""

import math
import time
from collections import deque
from threading import Condition
from typing import Callable
from urllib.parse import urlsplit

from requests import Response

from spotifyapi import retry_after_seconds


class SpotifyError(RuntimeError):
    def __init__(self, message: str, *, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


class RateLimited(SpotifyError):
    def __init__(self, seconds: int, *, quota_exceeded: bool, reported: bool = True):
        reason = "Se agotó la cuota de Spotify." if quota_exceeded else "Spotify limita las consultas."
        wait = f"Retry-After: {seconds} s." if reported else f"Espera local: {seconds} s."
        super().__init__(f"{reason} (HTTP 429). {wait}", retry_after=seconds)
        self.quota_exceeded = quota_exceeded


class AdmissionLimited(SpotifyError):
    def __init__(self, reason: str, delay: float):
        seconds = max(1, math.ceil(delay))
        super().__init__(
            f"Límite preventivo de Spoty ({reason}). Vuelve a intentarlo en {seconds} s.",
            retry_after=seconds,
        )


class RequestPolicy:
    def __init__(self, *, min_interval: float = 1, clock: Callable[[], float] | None = None):
        self._clock = clock or (lambda: time.monotonic())
        self._condition = Condition()
        self._starts: deque[float] = deque()
        self._cooldowns: dict[str, tuple[float, bool]] = {}
        self._in_flight = False
        self._min_interval = min_interval

    def _admit(self, host: str) -> None:
        with self._condition:
            deadline = self._clock() + 2
            while True:
                now = self._clock()
                until, quota = self._cooldowns.get(host, (0, False))
                if now < until:
                    raise RateLimited(math.ceil(until - now), quota_exceeded=quota, reported=False)
                self._cooldowns.pop(host, None)
                while self._starts and self._starts[0] <= now - 3600:
                    self._starts.popleft()
                waits = []
                for count, window in ((15, 30), (240, 3600)):
                    if len(self._starts) >= count:
                        delay = self._starts[-count] + window - now
                        if delay > 0:
                            waits.append((delay, f"{count} peticiones en {window} s"))
                if waits:
                    delay, reason = max(waits)
                    raise AdmissionLimited(reason, delay)
                spacing = self._starts[-1] + self._min_interval - now if self._starts else 0
                if now <= deadline and not self._in_flight and spacing <= 0:
                    self._starts.append(now)
                    self._in_flight = True
                    return
                remaining = deadline - now
                if remaining <= 0 or spacing > remaining:
                    raise AdmissionLimited("concurrencia o separación mínima", spacing)
                self._condition.wait(remaining if self._in_flight else spacing)

    def send(self, url: str, fetch: Callable[[], Response]) -> Response:
        host = urlsplit(url).netloc
        self._admit(host)
        try:
            response = fetch()
            if response.status_code == 429:
                delay = retry_after_seconds(response.headers.get("Retry-After", ""))
                try:
                    body = response.json()
                except ValueError:
                    body = None
                error = body.get("error") if isinstance(body, dict) else None
                quota = isinstance(error, dict) and error.get("reason") == "QUOTA_EXCEEDED"
                seconds = delay if delay is not None else (3600 if quota else 60)
                with self._condition:
                    self._cooldowns[host] = (self._clock() + seconds, quota)
                raise RateLimited(seconds, quota_exceeded=quota, reported=delay is not None)
            return response
        finally:
            with self._condition:
                self._in_flight = False
                self._condition.notify_all()


policy = RequestPolicy()


def send(url: str, fetch: Callable[[], Response]) -> Response:
    return policy.send(url, fetch)
