"""Background prefetcher for search results.

Every time a result page arrives, its rows are pushed through the full
endpoints (creator profile or post detail) and written to
:data:`onlysearch.store.STORE`. Hovering a row also queues it. Opening a
profile or post then reads from the index, so the content is already there.

Background jobs run on a small pool and are deduplicated so the catalogues are
not hammered. They are also paced: background requests leave at most one every
``MIN_INTERVAL`` seconds, and queued work for results the user has already
replaced is cancelled, so a burst of typing cannot flood the catalogues with
requests that only served stale queries. Requests made while the user is
waiting (a detail window is open) run on a separate pool and skip the pacing,
so they never queue behind indexing work.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from gi.repository import GLib

from .sources import SOURCES, SourceError, add_rate_limit_listener
from .store import STORE

PER_PAGE = 12
MAX_WORKERS = 2
MAX_INTERACTIVE = 2
# Background requests per second, no matter how many rows a search produced.
# The catalogues rate limit bursts rather than volume, so this is paced.
DEFAULT_RATE = 2.5
MIN_RATE = 0.5
MAX_RATE = 5.0
DEFAULT_INTERVAL = 1.0 / DEFAULT_RATE
# When a catalogue pushes back with 429/503, background indexing slows down by
# this factor (up to 4x slower) and only returns to the configured rate after
# this many seconds without another refusal.
RATE_LIMIT_FACTOR = 4.0
RATE_LIMIT_CALM = 60.0


def clamp_rate(rate) -> float:
    """Clamp a requests-per-second setting into the supported range."""
    try:
        value = float(rate)
    except (TypeError, ValueError):
        return DEFAULT_RATE
    if value != value:  # NaN
        return DEFAULT_RATE
    return min(MAX_RATE, max(MIN_RATE, value))


class Prefetcher:
    def __init__(
        self,
        per_page: int = PER_PAGE,
        workers: int = MAX_WORKERS,
        interactive: int = MAX_INTERACTIVE,
        interval: float = DEFAULT_INTERVAL,
    ) -> None:
        self._per_page = per_page
        self._interval = max(0.0, float(interval))
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="os-prefetch")
        # User-initiated loads get their own workers so they stay responsive
        # while a search result page is being indexed.
        self._quick = ThreadPoolExecutor(
            max_workers=interactive, thread_name_prefix="os-detail"
        )
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._futures: dict[str, object] = {}
        self._pace = threading.Lock()
        self._next_at = 0.0
        self._penalty = 1.0
        self._calm_until = 0.0
        self._enabled = True
        self._stopped = False

    # -- configuration ------------------------------------------------------ #

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def set_rate(self, rate: float) -> None:
        """Set how many background requests may leave per second."""
        self._interval = 1.0 / clamp_rate(rate)

    def rate(self) -> float:
        return 1.0 / self._interval if self._interval > 0 else 0.0

    def _on_rate_limit(self, status: int) -> None:
        """Slow background indexing after the catalogue refused a request."""
        with self._pace:
            self._penalty = min(self._penalty * 2.0, RATE_LIMIT_FACTOR)
            self._calm_until = time.monotonic() + RATE_LIMIT_CALM

    def _current_interval(self) -> float:
        """The paced interval, stretched while the catalogue is refusing."""
        if self._penalty <= 1.0:
            return self._interval
        if time.monotonic() >= self._calm_until:
            self._penalty = 1.0
            return self._interval
        return self._interval * self._penalty

    def enabled(self) -> bool:
        return self._enabled

    def shutdown(self) -> None:
        self._stopped = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._quick.shutdown(wait=False, cancel_futures=True)

    def cancel_background(self) -> int:
        """Drop indexing that has not started yet.

        Called when a new search replaces the results on screen: work queued for
        the previous query would otherwise keep hitting the catalogues for rows
        nobody is looking at any more. Returns how many jobs were dropped.
        """
        with self._lock:
            entries = list(self._futures.items())
        cancelled = 0
        for key, future in entries:
            if not future.cancel():
                continue
            cancelled += 1
            with self._lock:
                self._futures.pop(key, None)
                self._pending.discard(key)
        return cancelled

    # -- public API --------------------------------------------------------- #

    def enqueue_row(self, row) -> None:
        if not self._enabled or self._stopped or not row.source:
            return
        if row.post_id:
            self.request_post(row.source, row.service, row.creator_id, row.post_id)
        elif row.creator_id:
            self.request_profile(row.source, row.service, row.creator_id)

    def enqueue_rows(self, rows, limit: int | None = None) -> None:
        if not self._enabled:
            return
        limit = self._per_page if limit is None else limit
        for row in rows[:limit]:
            self.enqueue_row(row)

    def request_profile(self, source_id: str, service: str, creator_id: str, callback=None):
        source = SOURCES.get(source_id)
        if source is None:
            if callback:
                GLib.idle_add(callback, None, f"Unknown source “{source_id}”.")
            return
        cached = STORE.get_profile(source_id, service, creator_id)
        if cached is not None:
            if callback:
                GLib.idle_add(callback, cached, None)
            return
        key = f"{source_id}:{service}:{creator_id}"
        if callback is not None:
            self._submit_interactive("profile", source, service, creator_id, None, callback)
            return
        self._submit_background(key, "profile", source, service, creator_id, None)

    def request_post(
        self,
        source_id: str,
        service: str,
        creator_id: str,
        post_id: str,
        callback=None,
    ):
        source = SOURCES.get(source_id)
        if source is None:
            if callback:
                GLib.idle_add(callback, None, f"Unknown source “{source_id}”.")
            return
        cached = STORE.get_post(source_id, service, creator_id, post_id)
        if cached is not None:
            if callback:
                GLib.idle_add(callback, cached, None)
            return
        key = f"{source_id}:{service}:{creator_id}:post:{post_id}"
        if callback is not None:
            self._submit_interactive("post", source, service, creator_id, post_id, callback)
            return
        self._submit_background(key, "post", source, service, creator_id, post_id)

    # -- workers ------------------------------------------------------------ #

    def _begin(self, key: str) -> bool:
        with self._lock:
            if key in self._pending:
                return False
            self._pending.add(key)
        return True

    def _submit_background(self, key, kind, source, service, creator_id, post_id) -> None:
        if self._stopped or not self._begin(key):
            return
        future = self._pool.submit(
            self._background, key, kind, source, service, creator_id, post_id
        )
        with self._lock:
            self._futures[key] = future
        if future.done():
            with self._lock:
                if self._futures.get(key) is future:
                    self._futures.pop(key, None)

    def _take_slot(self) -> float:
        """Reserve the next background request slot; return seconds to wait."""
        if self._interval <= 0:
            return 0.0
        with self._pace:
            now = time.monotonic()
            start = max(now, self._next_at)
            self._next_at = start + self._current_interval()
        return start - now

    def _submit_interactive(self, kind, source, service, creator_id, post_id, callback) -> None:
        if self._stopped:
            GLib.idle_add(callback, None, "The application is shutting down.")
            return
        self._quick.submit(self._interactive, kind, source, service, creator_id, post_id, callback)

    def _fetch(self, kind, source, service, creator_id, post_id=None):
        """Resolve one profile or post and store it. Returns ``(value, error)``."""
        try:
            if kind == "profile":
                value = source.profile(service, creator_id)
                STORE.put_profile(value)
            else:
                value = source.post(service, creator_id, post_id)
                STORE.put_post(value)
        except SourceError as exc:
            return None, str(exc)
        except Exception as exc:  # pragma: no cover - defensive
            return None, str(exc)
        return value, None

    def _background(self, key, kind, source, service, creator_id, post_id) -> None:
        try:
            delay = self._take_slot()
            if delay > 0:
                time.sleep(delay)
            if self._stopped:
                return
            self._fetch(kind, source, service, creator_id, post_id)
        finally:
            with self._lock:
                self._pending.discard(key)
                self._futures.pop(key, None)

    def _interactive(self, kind, source, service, creator_id, post_id, callback) -> None:
        value, error = self._fetch(kind, source, service, creator_id, post_id)
        GLib.idle_add(callback, value, error)


prefetcher = Prefetcher()
add_rate_limit_listener(prefetcher._on_rate_limit)
