"""Media handling: normalising API attachments, fetching and GTK loading.

Both catalogues expose media differently:

OnlyHaven   attachments carry ``sha256`` plus ``variants``; files are served from
            ``cdn.cum.st/media/<sha256>/<variant>`` and previews always exist as
            ``img.cum.st/thumbnail/<sha256>/preview.webp``.
Pawchive    attachments carry ``server`` + ``path``; the original lives at
            ``<server>/data<path>`` and the preview at
            ``img.pawchive.pw/thumbnail/data<path without the leading shard digit>``.

Pawchive's download hosts ask clients to keep to one request per second and at
most five concurrent downloads with an identifiable user agent, so :func:`fetch`
enforces exactly that for originals.

Nothing here imports Gtk; the module only needs Gdk/GdkPixbuf for decoding.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Gdk, GdkPixbuf, Gio, GLib  # noqa: E402

from . import config  # noqa: E402

USER_AGENT = "OnlySearch/1.0 (GTK4; +https://github.com/onlysearch)"
TIMEOUT = 30
THUMB_TIMEOUT = 20

# Videos are downloaded whole so replays never re-stream. The cache is capped
# at 2 GiB and single files above 1 GiB are streamed instead of stored.
VIDEO_CACHE_BUDGET = 2 * 1024**3
MAX_CACHED_VIDEO = 1 * 1024**3
_VIDEO_CHUNK = 256 * 1024

ONLYHAVEN_IMG = "https://img.cum.st"
ONLYHAVEN_CDN = "https://cdn.cum.st"
PAWCHIVE_IMG = "https://img.pawchive.pw"

# Pawchive asks for at most one original per second and five at a time.
_PAW_ORIGIN_INTERVAL = 1.0
_PAW_ORIGIN_SLOTS = threading.BoundedSemaphore(5)
_paw_lock = threading.Lock()
_paw_last = 0.0

_IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "avif", "bmp", "jxl"}
_VIDEO_EXTS = {"mp4", "webm", "mov", "m4v", "mkv", "avi", "wmv", "ts"}
_AUDIO_EXTS = {"mp3", "m4a", "ogg", "oga", "opus", "wav", "flac", "aac"}


@dataclass
class Media:
    """One attachment of a post, normalised across both catalogues."""

    kind: str = "file"  # image | gif | video | audio | file
    url: str | None = None  # original; None when the API did not expose one
    thumb: str | None = None  # preview image
    name: str = ""
    mime: str = ""
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    bytes: int | None = None

    @property
    def can_view(self) -> bool:
        return self.url is not None and self.kind in {"image", "gif", "video", "audio"}

    @property
    def badge(self) -> str:
        return {"image": "IMG", "gif": "GIF", "video": "VIDEO", "audio": "AUDIO"}.get(
            self.kind, "FILE"
        )


# --------------------------------------------------------------------------- #
# URLs
# --------------------------------------------------------------------------- #


def onlyhaven_media(attachments) -> list[Media]:
    """Build media entries from OnlyHaven ``attachments``."""
    out: list[Media] = []
    for item in attachments or []:
        sha = item.get("sha256") or item.get("storageKey")
        if not sha:
            continue
        kind = (item.get("kind") or "").lower()
        if kind not in {"image", "gif", "video", "audio"}:
            mime = (item.get("mimeType") or "").lower()
            if mime.startswith("video/"):
                kind = "video"
            elif mime.startswith("audio/"):
                kind = "audio"
            elif mime.startswith("image/"):
                kind = "gif" if mime == "image/gif" else "image"
            else:
                kind = kind or "file"
        variants = item.get("variants") or []
        variant = variants[0].get("name") if variants else None
        url = f"{ONLYHAVEN_CDN}/media/{sha}/{variant}" if variant else None
        thumb = (
            f"{ONLYHAVEN_IMG}/thumbnail/{sha}/preview.webp"
            if kind in {"image", "gif", "video"}
            else None
        )
        out.append(
            Media(
                kind=kind,
                url=url,
                thumb=thumb,
                name=item.get("originalFilename") or "",
                mime=item.get("mimeType") or "",
                width=item.get("width"),
                height=item.get("height"),
                duration_ms=item.get("durationMs"),
                bytes=item.get("bytes"),
            )
        )
    return out


def pawchive_thumb(path: str) -> str | None:
    """Preview URL for a Pawchive file path such as ``/2aa/0c/<hash>.gif``."""
    parts = path.strip("/").split("/")
    if len(parts) < 2 or not parts[0]:
        return None
    if parts[0][:1].isdigit():
        parts[0] = parts[0][1:]
    return PAWCHIVE_IMG + "/thumbnail/data/" + "/".join(parts)


def pawchive_media(item) -> list[Media]:
    """Build media entries from a Pawchive post (``file`` plus ``attachments``)."""
    files = []
    single = item.get("file") or {}
    if single.get("path"):
        files.append(single)
    files.extend(entry for entry in (item.get("attachments") or []) if entry.get("path"))

    out: list[Media] = []
    for entry in files:
        path = entry.get("path") or ""
        server = (entry.get("server") or "").rstrip("/")
        name = entry.get("name") or os.path.basename(path)
        # Full post payloads carry a short-lived signed URL; the plain
        # ``<server>/data<path>`` form also works and is used as a fallback.
        url = entry.get("temp_url") or None
        if not url and path and server:
            url = f"{server}/data{path}"
            if name:
                url += "?f=" + urllib.parse.quote(name)
        if not path or not url:
            continue
        kind = _kind_from_name(name)
        out.append(
            Media(
                kind=kind,
                url=url,
                thumb=pawchive_thumb(path) if kind in {"image", "gif", "video"} else None,
                name=name,
                mime=_mime_from_name(name),
                width=entry.get("width"),
                height=entry.get("height"),
                bytes=entry.get("size") or entry.get("bytes"),
            )
        )
    return out


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lstrip(".").lower()


def _kind_from_name(name: str) -> str:
    ext = _ext(name)
    if ext == "gif":
        return "gif"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _AUDIO_EXTS:
        return "audio"
    return "file"


def _mime_from_name(name: str) -> str:
    ext = _ext(name)
    if ext in _VIDEO_EXTS:
        return "video/mp4" if ext == "mp4" else f"video/{ext}"
    if ext == "gif":
        return "image/gif"
    if ext in _IMAGE_EXTS:
        return "image/jpeg" if ext in {"jpg", "jpeg"} else f"image/{ext}"
    if ext in _AUDIO_EXTS:
        return "audio/mpeg" if ext == "mp3" else f"audio/{ext}"
    return ""


# --------------------------------------------------------------------------- #
# fetching
# --------------------------------------------------------------------------- #


class MediaError(Exception):
    """A preview or media file could not be fetched or decoded."""


def _is_paw_origin(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname or ""
    return host == "pawchive.pw" or host.endswith(".pawchive.pw")


def _paw_throttle() -> None:
    """Keep at least one second between Pawchive original downloads."""
    global _paw_last
    with _paw_lock:
        wait = _paw_last + _PAW_ORIGIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _paw_last = time.monotonic()


def fetch(url: str, timeout: int = TIMEOUT, throttle_origin: bool = False) -> bytes:
    """Download ``url`` and return the raw bytes."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "image/*,video/*,*/*;q=0.8",
        },
    )

    def run() -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise MediaError(
                    "the host refused the request (rate limit or blocked user agent)"
                ) from None
            raise MediaError(f"HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise MediaError(f"network error: {exc.reason}") from None
        except TimeoutError:
            raise MediaError("request timed out") from None

    if not _is_paw_origin(url):
        return run()
    if not throttle_origin:
        return run()
    with _PAW_ORIGIN_SLOTS:
        _paw_throttle()
        return run()


# --------------------------------------------------------------------------- #
# decoding + caching
# --------------------------------------------------------------------------- #


class Loader:
    """Loads previews and originals off the main thread, with modest caching.

    Previews are cached on disk under ``~/.cache/onlysearch/thumbs`` because
    Pawchive rate-limits its download hosts. Originals are kept in memory only
    and are dropped once enough newer ones have been viewed.
    """

    def __init__(self, max_thumbs: int = 300, max_originals: int = 3) -> None:
        self._max_thumbs = max_thumbs
        self._max_originals = max_originals
        self._thumbs: OrderedDict[str, object] = OrderedDict()
        self._originals: OrderedDict[str, object] = OrderedDict()
        self._lock = threading.Lock()

    # -- cache ------------------------------------------------------------ #

    def _cached(self, url: str):
        with self._lock:
            for cache in (self._originals, self._thumbs):
                value = cache.get(url)
                if value is not None:
                    cache.move_to_end(url)
                    return value
            return None

    def _store(self, url: str, value, thumb: bool) -> None:
        with self._lock:
            cache, limit = (
                (self._thumbs, self._max_thumbs) if thumb else (self._originals, self._max_originals)
            )
            cache[url] = value
            cache.move_to_end(url)
            while len(cache) > limit:
                cache.popitem(last=False)

    def cached(self, url: str):
        return self._cached(url)

    # -- disk cache for previews ------------------------------------------ #

    @staticmethod
    def _disk_path(url: str) -> str:
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return os.path.join(config.cache_dir(), "thumbs", digest + ".img")

    def _disk_get(self, url: str) -> bytes | None:
        try:
            with open(self._disk_path(url), "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def _disk_put(self, url: str, data: bytes) -> None:
        path = self._disk_path(url)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except OSError:
            pass

    # -- public ----------------------------------------------------------- #

    def load_texture(
        self, url: str, callback: Callable[[object | None, str | None], None], thumb: bool = True
    ) -> None:
        """Call ``callback(texture, error)`` on the main loop."""
        cached = self._cached(url)
        if isinstance(cached, Gdk.Texture):
            callback(cached, None)
            return
        self._start(url, callback, want="texture", thumb=thumb)

    def load_animation(
        self, url: str, callback: Callable[[object | None, str | None], None]
    ) -> None:
        """Call ``callback(GdkPixbuf.PixbufAnimation, error)`` on the main loop."""
        cached = self._cached(url)
        if isinstance(cached, GdkPixbuf.PixbufAnimation):
            callback(cached, None)
            return
        self._start(url, callback, want="animation", thumb=False)

    def _start(self, url: str, callback, want: str, thumb: bool) -> None:
        def work() -> None:
            try:
                value = self._load(url, want, thumb)
            except MediaError as exc:
                GLib.idle_add(callback, None, str(exc))
                return
            except Exception as exc:  # pragma: no cover - defensive
                GLib.idle_add(callback, None, f"could not decode media: {exc}")
                return
            self._store(url, value, thumb)
            GLib.idle_add(callback, value, None)

        threading.Thread(target=work, daemon=True).start()

    def _load(self, url: str, want: str, thumb: bool):
        data = self._disk_get(url) if thumb else None
        if data is None:
            data = fetch(url, TIMEOUT if not thumb else THUMB_TIMEOUT, throttle_origin=not thumb)
            if thumb:
                self._disk_put(url, data)
        if want == "animation":
            stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
            try:
                return GdkPixbuf.PixbufAnimation.new_from_stream(stream, None)
            except GLib.Error as exc:
                raise MediaError(f"could not decode animation: {exc.message}") from None
        try:
            return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
        except GLib.Error as exc:
            raise MediaError(f"could not decode image: {exc.message}") from None


# --------------------------------------------------------------------------- #
# video cache
# --------------------------------------------------------------------------- #


class VideoCacheError(MediaError):
    """The video could not be stored on disk."""


def video_cache_dir() -> str:
    return os.path.join(config.cache_dir(), "videos")


def _video_path(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
    ext = _ext(urllib.parse.urlparse(url).path)
    if ext not in _VIDEO_EXTS and ext not in _AUDIO_EXTS:
        ext = "mp4"
    return os.path.join(video_cache_dir(), f"{digest}.{ext}")


def cached_video(url: str) -> str | None:
    """Path of an already downloaded video, or ``None``."""
    path = _video_path(url)
    try:
        if os.path.getsize(path) > 0:
            os.utime(path)
            return path
    except OSError:
        pass
    return None


def _evict_videos(keep: str) -> None:
    """Drop least recently played videos until the cache fits the budget."""
    directory = video_cache_dir()
    try:
        names = os.listdir(directory)
    except OSError:
        return
    entries = []
    total = 0
    for name in names:
        path = os.path.join(directory, name)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        if name.endswith(".part"):
            # Left over from an interrupted download.
            if time.time() - stat.st_mtime > 3600:
                try:
                    os.remove(path)
                except OSError:
                    pass
            continue
        entries.append((stat.st_mtime, path, stat.st_size))
        total += stat.st_size
    for _mtime, path, size in sorted(entries):
        if total <= VIDEO_CACHE_BUDGET:
            break
        if path == keep:
            continue
        try:
            os.remove(path)
            total -= size
        except OSError:
            pass


class VideoDownload:
    """Handle for an in-flight video download; cancellable from the main loop."""

    def __init__(self, url: str, known_bytes: int | None) -> None:
        self.url = url
        self.known_bytes = known_bytes
        self.cancelled = False
        self.finished = False
        self._on_progress: Callable[[int, int], None] | None = None
        self._on_done: Callable[[str | None, str | None], None] | None = None

    def attach(
        self,
        on_progress: Callable[[int, int], None],
        on_done: Callable[[str | None, str | None], None],
    ) -> None:
        self._on_progress = on_progress
        self._on_done = on_done

    def cancel(self) -> None:
        self.cancelled = True

    def _progress(self, done: int, total: int) -> None:
        if self._on_progress is not None and not self.cancelled:
            GLib.idle_add(self._on_progress, done, total)

    def _finish(self, path: str | None, error: str | None) -> None:
        with _video_lock:
            if self.finished:
                return
            self.finished = True
            if _video_inflight.get(self.url) is self:
                del _video_inflight[self.url]
        if self._on_done is not None and not self.cancelled:
            GLib.idle_add(self._on_done, path, error)


_video_lock = threading.Lock()
_video_inflight: dict[str, VideoDownload] = {}


def download_media(
    url: str,
    on_progress: Callable[[int, int], None],
    on_done: Callable[[str | None, str | None], None],
    known_bytes: int | None = None,
) -> VideoDownload | None:
    """Store a video or audio file in the cache, then call ``on_done(path, error)``.

    Returns a handle that can be cancelled, or ``None`` when the video is
    already cached (``on_done`` is then invoked from the main loop with the
    cached path) or too big to cache (``on_done`` receives a ``"too-large"``
    error so the caller can fall back to streaming).
    """
    path = cached_video(url)
    if path:
        GLib.idle_add(on_done, path, None)
        return None
    if known_bytes and known_bytes > MAX_CACHED_VIDEO:
        GLib.idle_add(on_done, None, "too-large")
        return None
    with _video_lock:
        job = _video_inflight.get(url)
        if job is not None and not job.cancelled:
            job.attach(on_progress, on_done)
            return job
        job = VideoDownload(url, known_bytes)
        job.attach(on_progress, on_done)
        _video_inflight[url] = job
    threading.Thread(target=_download_video, args=(job, url), daemon=True).start()
    return job


def _download_video(job: VideoDownload, url: str) -> None:
    directory = video_cache_dir()
    dest = _video_path(url)
    tmp = None
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".download-", suffix=".part")
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "video/*,*/*;q=0.8"}
        )

        def run() -> None:
            with os.fdopen(fd, "wb") as fh:
                with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                    length = response.headers.get("Content-Length")
                    total = int(length) if length and length.isdigit() else 0
                    total = total or job.known_bytes or 0
                    if total > MAX_CACHED_VIDEO:
                        raise VideoCacheError("too-large")
                    done = 0
                    last = 0.0
                    while True:
                        if job.cancelled:
                            raise _DownloadCancelled
                        chunk = response.read(_VIDEO_CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        now = time.monotonic()
                        if now - last >= 0.25:
                            last = now
                            job._progress(done, total)
                    if total and done < total:
                        raise MediaError(
                            "the server closed the download early "
                            f"({done} of {total} bytes)"
                        )
                    job._progress(done, total or done)

        if _is_paw_origin(url):
            with _PAW_ORIGIN_SLOTS:
                _paw_throttle()
                run()
        else:
            run()
        os.replace(tmp, dest)
        tmp = None
    except _DownloadCancelled:
        if tmp:
            _remove_quietly(tmp)
        job._finish(None, None)
        return
    except urllib.error.HTTPError as exc:
        if tmp:
            _remove_quietly(tmp)
        message = (
            "the host refused the request (rate limit or blocked user agent)"
            if exc.code == 403
            else f"HTTP {exc.code}"
        )
        job._finish(None, message)
        return
    except urllib.error.URLError as exc:
        if tmp:
            _remove_quietly(tmp)
        job._finish(None, f"network error: {exc.reason}")
        return
    except TimeoutError:
        if tmp:
            _remove_quietly(tmp)
        job._finish(None, "download timed out")
        return
    except (MediaError, OSError) as exc:
        if tmp:
            _remove_quietly(tmp)
        job._finish(None, str(exc) or "could not save the video")
        return
    _evict_videos(dest)
    job._finish(dest, None)


# Kept for callers written before audio support; downloads are kind-agnostic.
download_video = download_media


class _DownloadCancelled(Exception):
    pass


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


loader = Loader()
