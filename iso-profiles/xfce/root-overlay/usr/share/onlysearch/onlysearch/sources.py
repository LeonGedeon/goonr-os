"""API adapters for the two catalogues OnlySearch can query.

OnlyHaven  https://cum.st/api/v1          public, no auth, GET only
Pawchive   https://pawchive.pw/api/v1     cookie auth only for favourites/flagging;
                                          everything used here is public

Both adapters normalise their results into :class:`Row`, :class:`Creator`,
:class:`Profile` and :class:`PostDetail` objects so the GTK front-end does not
care where the data came from.

OnlyHaven's public documentation only describes ``/creators``, ``/posts`` and
``/tags``. The public ``/posts`` endpoint also accepts an undocumented
``tag=<slug>`` filter, which is how the tag windows list every post carrying a
tag. The website also uses a richer per-creator API which is not in the docs
but is public and needs no auth::

    GET /api/v1/<service>/user/<creator>/profile
    GET /api/v1/<service>/user/<creator>/posts?o=&q=&tag=
    GET /api/v1/<service>/user/<creator>/dms?o=&n=&q=
    GET /api/v1/<service>/user/<creator>/dm/<dm>
    GET /api/v1/<service>/user/<creator>/post/<post>
    GET /api/v1/<service>/user/<creator>/tags
    GET /api/v1/<service>/user/<creator>/similar?o=&n=

Pawchive exposes the same shape as Kemono: ``/<service>/user/<creator>`` for
posts, ``.../post/<post>`` for one post, plus ``/profile``, ``/links``,
``/announcements``, ``/tags`` and ``/comments``.
"""

from __future__ import annotations

import gzip
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser

from . import config
from .media import ONLYHAVEN_IMG, Media, onlyhaven_media, pawchive_media
from .tagscrape import ScrapeError, scrape_tag_posts

USER_AGENT = "OnlySearch/1.0 (GTK4)"
TIMEOUT = 30
PAGE_SIZE = 50
CACHE_TTL = 7 * 24 * 3600  # seconds; Pawchive creator dump

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class SourceError(Exception):
    """A request to a source failed (network, HTTP or malformed payload)."""


class Unsupported(Exception):
    """The source does not offer this kind of search."""


@dataclass
class Row:
    title: str
    subtitle: str = ""
    meta: str = ""
    url: str | None = None
    media: list[Media] = field(default_factory=list)
    # Identity used by the detail windows.
    source: str = ""
    service: str = ""
    creator_id: str = ""
    post_id: str = ""
    creator_name: str = ""
    # Post publication time, used for local sorting where the API cannot sort.
    published: float | None = None
    # Set on tag rows so clicking one can list every post carrying that tag.
    tag: str = ""


@dataclass
class Page:
    rows: list[Row]
    total: int | None = None
    has_more: bool = False
    approximate: bool = False
    # How many raw source rows this page consumed. Filters applied locally can
    # shrink ``rows`` below that, so paging must advance by this when set.
    advance: int | None = None


@dataclass
class Creator:
    source: str
    service: str
    creator_id: str
    name: str
    display_name: str = ""
    avatar: str | None = None
    banner: str | None = None
    url: str | None = None
    posts: int = 0
    videos: int = 0
    images: int = 0
    dms: int = 0
    bookmarks: int = 0
    gender: str = ""
    indexed: float | None = None
    updated: float | None = None
    tags: list[tuple[str, int]] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.display_name or self.name or self.creator_id


@dataclass
class Comment:
    author: str
    content: str
    published: float | None = None


@dataclass
class Profile:
    creator: Creator
    posts: list[Row]
    total: int = 0
    has_more: bool = False
    tags: list[tuple[str, int]] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)
    announcements: list[str] = field(default_factory=list)
    similar: list[Creator] = field(default_factory=list)
    similar_has_more: bool = False
    fancards: int = 0
    # (slug, label) of the tags on this creator's posts, used by the tag filter.
    tag_filters: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class PostDetail:
    source: str
    service: str
    creator_id: str
    post_id: str
    title: str = ""
    content: str = ""
    content_html: str = ""
    published: float | None = None
    edited: float | None = None
    tags: list[str] = field(default_factory=list)
    comments: list[Comment] = field(default_factory=list)
    media: list[Media] = field(default_factory=list)
    creator: Creator | None = None
    url: str | None = None
    prev_id: str | None = None
    next_id: str | None = None
    revisions: int = 0


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


# The catalogues rate-limit bursts (the background indexer issues many
# requests), so a transient 429/503 must not kill a user's search.
RETRY_STATUSES = frozenset({429, 503})
MAX_RETRIES = 2

_retry_lock = threading.Lock()
_retry_until = 0.0
_rate_limit_listeners: list = []


def add_rate_limit_listener(listener) -> None:
    """Call ``listener(status)`` whenever a catalogue rate-limits a request.

    The background indexer registers itself here so it can slow down before
    the catalogue starts refusing whole searches.
    """
    with _retry_lock:
        if listener not in _rate_limit_listeners:
            _rate_limit_listeners.append(listener)


def _note_rate_limit(status: int) -> None:
    with _retry_lock:
        listeners = list(_rate_limit_listeners)
    for listener in listeners:
        try:
            listener(status)
        except Exception:  # pragma: no cover - a listener must not break a search
            continue


def _error_body(exc: urllib.error.HTTPError) -> bytes:
    """Read an error response body, transparently un-gzipping it."""
    try:
        raw = exc.read(64 * 1024)
    except Exception:  # pragma: no cover - body already consumed
        return b""
    encoding = ""
    headers = getattr(exc, "headers", None)
    if headers is not None:
        encoding = (headers.get("Content-Encoding") or "").lower()
    if encoding == "gzip" and raw:
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError):
            # The body is compressed (and possibly truncated): decoding it as
            # text would only produce garbage.
            return b""
    return raw


def _error_message(exc: urllib.error.HTTPError) -> str:
    if exc.code in RETRY_STATUSES:
        return (
            f"the catalogue is rate limiting requests (HTTP {exc.code}) — "
            "wait a moment and try again"
        )
    raw = _error_body(exc)
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("error"):
            return str(data["error"])
    except ValueError:
        pass
    text = raw.decode("utf-8", "replace").strip()
    if text.startswith("<"):
        return "server returned an HTML error page (blocked or rate limited)"
    return text[:200] or str(exc.reason or exc.code)


def _retry_delay(exc: urllib.error.HTTPError, attempt: int) -> float:
    """How long to wait before retrying a rate-limited request."""
    headers = getattr(exc, "headers", None)
    retry_after = (headers.get("Retry-After") if headers is not None else "") or ""
    retry_after = retry_after.strip()
    if retry_after.isdigit():
        return min(float(retry_after), 10.0)
    return min(1.5 * (attempt + 1), 6.0)


def _wait_for_retry() -> None:
    """Honour a cooldown shared by every request after a rate limit."""
    with _retry_lock:
        wait = _retry_until - time.monotonic()
    if wait > 0:
        time.sleep(min(wait, 6.0))


def _start_cooldown(seconds: float) -> None:
    global _retry_until
    with _retry_lock:
        _retry_until = max(_retry_until, time.monotonic() + seconds)


def _fetch_bytes(request: urllib.request.Request, timeout: int) -> tuple[bytes, str, str]:
    """Fetch a response body, retrying rate limits.

    Returns ``(raw, content_encoding, charset)``. Rate limits are retried a
    couple of times with backoff; other HTTP errors become ``SourceError``.
    """
    attempt = 0
    while True:
        _wait_for_retry()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                encoding = (response.headers.get("Content-Encoding") or "").lower()
                charset = response.headers.get_content_charset() or "utf-8"
                return raw, encoding, charset
        except urllib.error.HTTPError as exc:
            if exc.code in RETRY_STATUSES:
                _note_rate_limit(exc.code)
            if exc.code in RETRY_STATUSES and attempt < MAX_RETRIES:
                delay = _retry_delay(exc, attempt)
                _start_cooldown(delay)
                exc.close()
                time.sleep(delay)
                attempt += 1
                continue
            message = _error_message(exc)
            exc.close()
            raise SourceError(message) from None
        except urllib.error.URLError as exc:
            raise SourceError(f"network error: {exc.reason}") from None
        except TimeoutError:
            raise SourceError("request timed out") from None
        except OSError as exc:
            raise SourceError(f"network error: {exc}") from None


def _decode_body(raw: bytes, encoding: str) -> bytes:
    if encoding == "gzip":
        try:
            return gzip.decompress(raw)
        except (OSError, EOFError):
            return raw
    return raw


def _get_json(url: str, timeout: int = TIMEOUT):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    raw, encoding, _charset = _fetch_bytes(request, timeout)
    try:
        return json.loads(_decode_body(raw, encoding))
    except ValueError:
        raise SourceError("response was not JSON") from None


def _get_text(url: str, timeout: int = TIMEOUT) -> str:
    """Fetch a server-rendered HTML page (used when a JSON API fails)."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Encoding": "gzip",
        },
    )
    raw, encoding, charset = _fetch_bytes(request, timeout)
    return _decode_body(raw, encoding).decode(charset, "replace")


def _optional_json(url: str, default, timeout: int = TIMEOUT):
    """Fetch a secondary endpoint; failures never break the main view."""
    try:
        return _get_json(url, timeout=timeout)
    except SourceError:
        return default


def _clean_text(value: str) -> str:
    """Make text safe for GTK.

    Some archived posts contain HTML numeric entities for UTF-16 surrogate
    halves (``&#55357;``). ``html.unescape`` turns those into lone surrogates,
    which Python cannot encode to UTF-8 and GTK then rejects.
    """
    if not value:
        return ""
    try:
        # Re-combine valid surrogate pairs (they are real emoji halves).
        value = value.encode("utf-16", "surrogatepass").decode("utf-16")
    except UnicodeError:
        pass
    return value.encode("utf-8", "replace").decode("utf-8")


def _strip_html(value: str | None) -> str:
    if not value:
        return ""
    text = _TAG_RE.sub(" ", value)
    return _clean_text(_WS_RE.sub(" ", html.unescape(text)).strip())


def _api_query(query: str) -> str | None:
    """Return the ``q`` value to send to an OnlyHaven search endpoint.

    The catalogue silently matches nothing when the raw query is shorter than
    three characters, so terms such as "AI", "3D" or "VR" would return an
    empty page even though plenty of content matches them. The endpoints use
    SQL-LIKE matching, so wrapping a short term in ``%`` keeps the request
    above that limit while still matching the term as a substring.
    """
    text = (query or "").strip()
    if not text:
        return None
    if len(text) < 3:
        return f"%{text}%"
    return text


def _date(seconds: float | None) -> str:
    if not seconds:
        return "unknown date"
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "unknown date"


def _iso_seconds(value) -> float | None:
    """Pawchive returns naive ISO timestamps; treat them as UTC.

    A few records carry epoch numbers instead of strings.
    """
    if not value:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        # Python 3.10 does not accept the trailing "Z" used by some records.
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _join(*parts: object) -> str:
    return " · ".join(str(p) for p in parts if p not in (None, "", False))


_POST_SORT_KEYS = {
    "recent": lambda row: -(row.published or 0.0),
    "oldest": lambda row: row.published or 0.0,
    "attachments": lambda row: -len(row.media),
}

# Local date windows. The catalogues have no date parameter, so post rows are
# filtered by their publication time after they arrive.
_DATE_WINDOWS = {
    "week": 7 * 24 * 3600,
    "month": 30 * 24 * 3600,
    "year": 365 * 24 * 3600,
}


def _row_matches_type(row, post_type: str) -> bool:
    kinds = {media.kind for media in row.media}
    if post_type == "photos":
        return bool(kinds & {"image", "gif"})
    if post_type == "videos":
        return "video" in kinds
    if post_type == "audio":
        return "audio" in kinds
    if post_type == "text":
        return not row.media
    return True


def _row_matches_query(row, query: str) -> bool:
    """Case-insensitive text match over the fields a row displays."""
    needle = (query or "").strip().lower()
    if not needle:
        return True
    haystack = " ".join(
        part for part in (row.title, row.subtitle, row.meta, row.creator_name) if part
    ).lower()
    return needle in haystack


def _filter_page(page: Page, filters: dict[str, str] | None) -> Page:
    """Apply post filters locally, for sources without server-side filtering."""
    filters = filters or {}
    raw_count = page.advance if page.advance is not None else len(page.rows)
    rows = page.rows
    if filters.get("service"):
        rows = [row for row in rows if row.service == filters["service"]]
    if filters.get("type"):
        rows = [row for row in rows if _row_matches_type(row, filters["type"])]
    window = _DATE_WINDOWS.get(filters.get("date") or "")
    if window is not None:
        cutoff = time.time() - window
        rows = [
            row for row in rows
            if row.published is not None and row.published >= cutoff
        ]
    sort_key = _POST_SORT_KEYS.get(filters.get("sort") or "")
    if sort_key is not None:
        rows = sorted(rows, key=sort_key)
    return Page(
        rows=rows,
        # A local date filter invalidates the source's unfiltered total.
        total=None if window is not None else page.total,
        has_more=page.has_more,
        approximate=page.approximate,
        advance=raw_count,
    )


def _first(*values):
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def _rel_id(value) -> str | None:
    """Previous/next links are sometimes ``{"id": ...}`` and sometimes a bare id."""
    if isinstance(value, dict):
        value = value.get("id")
    if value in (None, "", 0):
        return None
    return str(value)


def _tags(value) -> list[str]:
    """Normalise the tag formats used by both catalogues."""
    if not value:
        return []
    if isinstance(value, str):
        # Pawchive returns a stringified Postgres array: "{a,b}".
        text = value.strip()
        if text.startswith("{") and text.endswith("}"):
            text = text[1:-1]
        return [_clean_text(part.strip().strip('"')) for part in text.split(",") if part.strip()]
    out = []
    for item in value:
        if isinstance(item, str):
            out.append(_clean_text(item))
        elif isinstance(item, dict):
            label = item.get("label") or item.get("tag") or item.get("slug")
            if label:
                out.append(_clean_text(str(label)))
    return out


def _comment_from(item, author_keys=("author", "commenter_name", "name", "user")) -> Comment:
    author = _first(*(item.get(key) for key in author_keys)) or "anonymous"
    content = _first(item.get("content"), item.get("body"), item.get("text")) or ""
    published = _first(item.get("published"), item.get("added"), item.get("created"))
    if isinstance(published, str):
        published = _iso_seconds(published)
    return Comment(author=str(author), content=_strip_html(str(content)), published=published)


# --------------------------------------------------------------------------- #
# OnlyHaven
# --------------------------------------------------------------------------- #


class OnlyHaven:
    id = "onlyhaven"
    label = "OnlyHaven"
    base = "https://cum.st"
    site = "https://cum.st"
    supports = frozenset({"creators", "posts", "tags"})

    def describe(self) -> str:
        return "cum.st — creators, posts, tags, full profiles and post comments. No account needed."

    def search(
        self,
        kind: str,
        query: str,
        offset: int = 0,
        limit: int = PAGE_SIZE,
        progress=None,
        filters: dict[str, str] | None = None,
    ) -> Page:
        if kind == "creators":
            return self._creators(query, offset, limit)
        if kind == "posts":
            return self._posts(query, offset, limit, filters)
        if kind == "tags":
            return self._tags(query, offset, limit)
        raise Unsupported(f"OnlyHaven has no {kind} endpoint.")

    def _get(self, path: str, **params):
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return _get_json(f"{self.base}{path}?{query}" if query else f"{self.base}{path}")

    # -- normalisation ------------------------------------------------------ #

    def _creator(self, item: dict) -> Creator:
        service = str(item.get("service") or "unknown")
        creator_id = str(item.get("id") or "")
        updated = _first(item.get("updated"), item.get("contentUpdated"))
        avatar = f"{ONLYHAVEN_IMG}/creator/{service}/{creator_id}/avatar.webp"
        banner = f"{ONLYHAVEN_IMG}/creator/{service}/{creator_id}/header.webp"
        if updated:
            avatar += f"?v={int(updated)}"
            banner += f"?v={int(updated)}"
        tags = []
        for tag in item.get("communityTags") or []:
            if isinstance(tag, dict):
                label = tag.get("label") or tag.get("slug")
                if label:
                    tags.append((str(label), int(tag.get("score") or 0)))
        return Creator(
            source=self.id,
            service=service,
            creator_id=creator_id,
            name=_clean_text(str(item.get("name") or creator_id)),
            display_name=_clean_text(str(item.get("displayName") or "")),
            avatar=avatar,
            banner=banner,
            url=f"{self.site}/creators/{service}/{creator_id}",
            posts=int(item.get("postCount") or 0),
            videos=int(item.get("videoCount") or 0),
            images=int(item.get("imageCount") or 0),
            dms=int(item.get("dmCount") or 0),
            bookmarks=int(item.get("bookmarked") or 0),
            gender=str(item.get("gender") or ""),
            indexed=float(item["indexed"]) if item.get("indexed") else None,
            updated=float(updated) if updated else None,
            tags=tags,
        )

    def _post_row(self, item: dict, service: str | None = None, creator_id: str | None = None) -> Row:
        # Per-creator payloads omit ``creatorId`` (it comes from the URL), so
        # the caller passes the identity it already knows.
        service = str(item.get("service") or service or "unknown")
        creator_id = str(item.get("creatorId") or item.get("creator_id") or creator_id or "")
        post_id = str(item.get("id") or "")
        media = onlyhaven_media(item.get("attachments") or [])
        preview = _strip_html(item.get("captionText") or item.get("caption"))
        title = _clean_text((item.get("title") or "").strip()) or (
            preview[:80] if preview else f"Post {post_id}"
        )
        creator_name = _clean_text(str(item.get("creatorName") or ""))
        return Row(
            title=title,
            subtitle=preview,
            meta=_join(
                service,
                creator_name or (f"creator {creator_id}" if creator_id else None),
                f"{len(media)} media" if media else None,
                f"{item.get('bookmarked', 0)} bookmarks" if item.get("bookmarked") else None,
                _date(item.get("published")),
            ),
            url=f"{self.site}/creators/{service}/{creator_id}/post/{post_id}",
            media=media,
            source=self.id,
            service=service,
            creator_id=creator_id,
            post_id=post_id,
            creator_name=creator_name,
            published=float(item["published"]) if item.get("published") else None,
        )

    # -- search ------------------------------------------------------------- #

    def _creators(self, query: str, offset: int, limit: int) -> Page:
        data = self._get(
            "/api/v1/creators",
            o=offset,
            n=max(1, min(limit, 50)),
            q=_api_query(query),
        )
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for the creator search")
        creators = data.get("creators") or []
        rows = []
        for item in creators:
            creator = self._creator(item)
            tags = [label for label, _score in creator.tags]
            subtitle_parts = []
            if creator.display_name and creator.display_name.lower() != creator.name.lower():
                subtitle_parts.append(creator.display_name)
            if tags:
                subtitle_parts.append(", ".join(tags))
            rows.append(
                Row(
                    title=creator.name,
                    subtitle=" · ".join(subtitle_parts),
                    meta=_join(
                        creator.service,
                        f"{creator.posts} posts",
                        f"{creator.dms} DMs" if creator.dms else None,
                        creator.gender,
                        f"{creator.bookmarks} bookmarks",
                        f"updated {_date(creator.updated)}",
                    ),
                    url=creator.url,
                    source=self.id,
                    service=creator.service,
                    creator_id=creator.creator_id,
                    creator_name=creator.name,
                )
            )
        total = data.get("total")
        return Page(
            rows=rows,
            total=total,
            has_more=bool(rows) and (total is None or offset + len(rows) < total),
            approximate=bool(data.get("approximate")),
        )

    def _posts(
        self,
        query: str,
        offset: int,
        limit: int,
        filters: dict[str, str] | None = None,
    ) -> Page:
        filters = filters or {}
        data = self._get(
            "/api/v1/posts",
            o=offset,
            n=max(1, min(limit, 50)),
            q=_api_query(query),
            # The API understands the same values the filter bar offers.
            sort=filters.get("sort") or "recent",
            type=filters.get("type") or None,
            service=filters.get("service") or None,
            compact=0,
        )
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for the post search")
        posts = data.get("posts") or []
        rows = [self._post_row(item) for item in posts]
        total = data.get("total")
        # type/sort/service are server-side here; the date window is local.
        return _filter_page(
            Page(
                rows=rows,
                total=total,
                has_more=bool(rows) and (total is None or offset + len(rows) < total),
                approximate=bool(data.get("approximate")),
            ),
            filters,
        )

    def _tags(self, query: str, offset: int, limit: int) -> Page:
        data = self._get(
            "/api/v1/tags",
            o=offset,
            n=max(1, min(limit, 500)),
            q=query or None,
        )
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for the tag search")
        tags = data.get("tags") or []
        rows = []
        for item in tags:
            slug = str(item.get("slug") or "")
            label = str(item.get("label") or slug)
            rows.append(
                Row(
                    title=label,
                    subtitle=slug if label.lower() != slug.lower() else "",
                    meta=f"{item.get('posts') or 0} posts",
                    url=f"{self.site}/posts?ptag={urllib.parse.quote(slug)}" if slug else None,
                    source=self.id,
                    tag=slug,
                )
            )
        total = data.get("total")
        return Page(
            rows=rows,
            total=total,
            has_more=bool(rows) and (total is None or offset + len(rows) < total),
        )

    def tag_posts(
        self,
        slug: str,
        offset: int = 0,
        limit: int = PAGE_SIZE,
        filters: dict[str, str] | None = None,
        query: str = "",
    ) -> Page:
        """Every post carrying one tag, optionally narrowed by a text query.

        The public ``/posts`` endpoint accepts ``tag`` plus the same ``q`` and
        type/sort/service filters as the post search, so this is a normal paged
        API query. If it fails (blocked, rate limited or broken) the
        server-rendered ``/posts?ptag=`` page is scraped instead. That page only
        embeds its first page of results, so the fallback is marked approximate
        and cannot be paged further; its query and filters are applied locally.
        """
        slug = (slug or "").strip()
        if not slug:
            return Page(rows=[])
        try:
            return self._tag_posts_api(slug, offset, limit, filters, query)
        except (SourceError, OSError) as exc:
            if offset:
                raise SourceError(
                    f"{exc} — the scraped tag page only exposes its first page"
                ) from None
            try:
                return self._tag_posts_scraped(slug, filters, query)
            except ScrapeError as scrape_exc:
                raise SourceError(
                    f"{exc}; scraping the tag page also failed: {scrape_exc}"
                ) from None

    def _tag_posts_api(
        self,
        slug: str,
        offset: int,
        limit: int,
        filters: dict[str, str] | None = None,
        query: str = "",
    ) -> Page:
        filters = filters or {}
        params = {
            "o": max(offset, 0),
            "n": max(1, min(limit, 50)),
            "tag": slug,
            "sort": filters.get("sort") or "recent",
            "compact": 0,
        }
        needle = _api_query(query)
        if needle:
            params["q"] = needle
        if filters.get("type"):
            params["type"] = filters["type"]
        if filters.get("service"):
            params["service"] = filters["service"]
        data = self._get("/api/v1/posts", **params)
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for the tag post list")
        posts = data.get("posts") or []
        rows = [self._post_row(item) for item in posts]
        total = data.get("total")
        # The date window has no API parameter, so it is applied to the page.
        return _filter_page(
            Page(
                rows=rows,
                total=total,
                has_more=bool(rows) and (total is None or offset + len(rows) < total),
                approximate=bool(data.get("approximate")),
            ),
            filters,
        )

    def _tag_posts_scraped(
        self,
        slug: str,
        filters: dict[str, str] | None = None,
        query: str = "",
    ) -> Page:
        data = scrape_tag_posts(slug)
        rows = [
            self._post_row(item)
            for item in data.get("posts") or []
        ]
        rows = [row for row in rows if _row_matches_query(row, query)]
        return _filter_page(
            Page(
                rows=rows,
                total=data.get("total"),
                has_more=False,
                approximate=True,
            ),
            filters,
        )

    # -- profiles and posts ------------------------------------------------- #

    def creator_posts(
        self,
        service: str,
        creator_id: str,
        offset: int = 0,
        query: str = "",
        tag: str | None = None,
        filters: dict[str, str] | None = None,
    ) -> Page:
        filters = filters or {}
        params = {"o": max(offset, 0)}
        needle = _api_query(query)
        if needle:
            params["q"] = needle
        tag = tag or filters.get("tag")
        if tag:
            params["tag"] = tag
        if filters.get("type"):
            params["type"] = filters["type"]
        if filters.get("sort"):
            params["sort"] = filters["sort"]
        # Seconds; the API only returns posts with a video at least this long.
        if filters.get("duration"):
            params["min_duration"] = filters["duration"]
        url = (
            f"{self.base}/api/v1/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}/posts?"
            + urllib.parse.urlencode(params)
        )
        data = _get_json(url)
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for the creator post list")
        rows = [
            self._post_row(item, service=service, creator_id=creator_id)
            for item in data.get("posts") or []
        ]
        total = data.get("total")
        return _filter_page(
            Page(
                rows=rows,
                total=total,
                has_more=bool(rows) and (total is None or offset + len(rows) < total),
            ),
            filters,
        )

    def dms(
        self,
        service: str,
        creator_id: str,
        offset: int = 0,
        limit: int = PAGE_SIZE,
        query: str = "",
    ) -> Page:
        """The creator's mass DMs, newest first and paged like posts.

        ``q`` is a server-side full-text search over DM content; unlike the
        global feeds, the per-creator endpoint also matches 1–2 character
        queries, so the raw term is sent as-is.
        """
        params = {"o": max(offset, 0), "n": max(1, min(limit, 50))}
        needle = (query or "").strip()
        if needle:
            params["q"] = needle
        url = (
            f"{self.base}/api/v1/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}/dms?"
            + urllib.parse.urlencode(params)
        )
        data = _get_json(url)
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for the DM list")
        rows = [
            self._dm_row(item, service, creator_id)
            for item in data.get("dms") or []
        ]
        total = data.get("total")
        return Page(
            rows=rows,
            total=total,
            has_more=bool(rows) and (total is None or offset + len(rows) < total),
        )

    def _dm_row(self, item: dict, service: str, creator_id: str) -> Row:
        # ``contentText`` is the complete message (``compact=1`` is never sent),
        # so the row keeps the whole text instead of splitting it into a
        # truncated preview.
        text = _clean_text(item.get("contentText") or "")
        # The list endpoint caps the preview near 300 characters; mark previews
        # that hit the cap so the row does not look like the whole message
        # (the DM page shows the full caption).
        if len(text) >= 300:
            text = text.rstrip() + "…"
        media = onlyhaven_media(item.get("attachments") or [])
        return Row(
            title=(text or "DM with no text"),
            meta=_join(
                service,
                f"{len(media)} media" if media else None,
                "bookmarked" if item.get("bookmarked") else None,
            ),
            media=media,
            source=self.id,
            service=service,
            creator_id=creator_id,
            post_id=str(item.get("id") or ""),
        )

    def dm(self, service: str, creator_id: str, dm_id: str) -> PostDetail:
        """One DM with its full caption, attachments and neighbours."""
        url = (
            f"{self.base}/api/v1/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}/dm/{urllib.parse.quote(dm_id)}"
        )
        data = _get_json(url)
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for this DM")
        raw_creator = data.get("creator") or {}
        creator = self._creator(
            {
                "id": creator_id,
                "service": service,
                "name": raw_creator.get("name") or "",
                "displayName": raw_creator.get("displayName") or "",
            }
        )
        content = _clean_text((data.get("caption") or "").strip())
        content_html = data.get("captionHtml") or ""
        if not content and content_html:
            content = _strip_html(content_html)
        return PostDetail(
            source=self.id,
            service=service,
            creator_id=creator_id,
            post_id=dm_id,
            content=content,
            content_html=content_html,
            published=float(data["published"]) if data.get("published") else None,
            media=onlyhaven_media(data.get("attachments") or []),
            creator=creator,
            prev_id=_rel_id(data.get("prev")),
            next_id=_rel_id(data.get("next")),
        )

    def profile(self, service: str, creator_id: str, progress=None) -> Profile:
        base = (
            f"{self.base}/api/v1/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}"
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_profile = pool.submit(_get_json, f"{base}/profile")
            f_posts = pool.submit(_optional_json, f"{base}/posts?o=0", {"posts": [], "total": 0})
            f_tags = pool.submit(_optional_json, f"{base}/tags", {"tags": []})
            f_similar = pool.submit(_optional_json, f"{base}/similar?o=0&n=24", {"creators": []})
            data = f_profile.result()
            posts_data = f_posts.result()
            tags_data = f_tags.result()
            similar_data = f_similar.result()

        creator = self._creator(data)
        tags = list(creator.tags)
        seen = {label.lower() for label, _score in tags}
        for tag in tags_data.get("tags") or []:
            if isinstance(tag, dict):
                label = tag.get("label") or tag.get("slug")
                if label and str(label).lower() not in seen:
                    seen.add(str(label).lower())
                    tags.append((str(label), int(tag.get("score") or tag.get("posts") or 0)))
        creator.tags = tags

        tag_filters: list[tuple[str, str]] = []
        for tag in tags_data.get("tags") or []:
            if not isinstance(tag, dict):
                continue
            slug = tag.get("slug") or tag.get("tag")
            label = tag.get("label") or slug
            if slug:
                tag_filters.append((str(slug), str(label)))

        rows = [
            self._post_row(item, service=service, creator_id=creator_id)
            for item in posts_data.get("posts") or []
        ]
        total = int(posts_data.get("total") or 0)
        similar = [self._creator(item) for item in similar_data.get("creators") or []]
        return Profile(
            creator=creator,
            posts=rows,
            total=total,
            has_more=total > len(rows),
            tags=tags,
            links=[],
            announcements=[],
            similar=similar,
            similar_has_more=bool(similar_data.get("hasMore")),
            tag_filters=tag_filters,
        )

    def post(self, service: str, creator_id: str, post_id: str) -> PostDetail:
        base = (
            f"{self.base}/api/v1/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}"
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_post = pool.submit(_get_json, f"{base}/post/{urllib.parse.quote(post_id)}")
            f_profile = pool.submit(_optional_json, f"{base}/profile", {})
            data = f_post.result()
            profile_data = f_profile.result()
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for this post")

        creator = None
        if profile_data:
            creator = self._creator(profile_data)
        else:
            raw_creator = data.get("creator") or {}
            creator = self._creator(
                {
                    "id": creator_id,
                    "service": service,
                    "name": raw_creator.get("name") or "",
                    "displayName": raw_creator.get("displayName") or "",
                }
            )

        comments = []
        for item in data.get("comments") or []:
            if isinstance(item, dict):
                comments.append(_comment_from(item))
        revisions = data.get("revisions") or []

        title = _clean_text((data.get("title") or "").strip())
        content = _clean_text((data.get("caption") or "").strip())
        content_html = data.get("captionHtml") or ""
        if not content and content_html:
            content = _strip_html(content_html)
        if not title:
            title = content[:90] if content else f"Post {post_id}"

        return PostDetail(
            source=self.id,
            service=service,
            creator_id=creator_id,
            post_id=post_id,
            title=title,
            content=content,
            content_html=content_html,
            published=float(data["published"]) if data.get("published") else None,
            edited=float(data["edited"]) if data.get("edited") else None,
            tags=_tags(data.get("tags")),
            comments=comments,
            media=onlyhaven_media(data.get("attachments") or []),
            creator=creator,
            url=f"{self.site}/creators/{service}/{creator_id}/post/{post_id}",
            prev_id=_rel_id(data.get("prev")),
            next_id=_rel_id(data.get("next")),
            revisions=len(revisions) if isinstance(revisions, list) else 0,
        )


# --------------------------------------------------------------------------- #
# Pawchive
# --------------------------------------------------------------------------- #


_ATTACHMENTS_RE = re.compile(r"(\d+)\s+attachments?", re.IGNORECASE)


class _PawchiveCardParser(HTMLParser):
    """Extract post cards from a server-rendered Pawchive listing page.

    The site's ``/posts?q=`` page is rendered on the server and each result is
    an ``<article class="post-card">`` carrying ``data-id``/``data-service``/
    ``data-user`` plus a title, timestamp, attachment count and thumbnail. This
    is the fallback when the JSON search endpoint is unavailable.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict] = []
        self._card: dict | None = None
        self._in_header = False
        self._in_footer = False
        self._header: list[str] = []
        self._footer: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        classes = values.get("class") or ""
        if tag == "article" and "post-card" in classes:
            self._card = {
                "id": values.get("data-id") or "",
                "service": values.get("data-service") or "",
                "user": values.get("data-user") or "",
                "title": "",
                "thumb": None,
                "datetime": None,
                "attachments": None,
            }
            self._in_header = False
            self._in_footer = False
            self._header = []
            self._footer = []
            return
        if self._card is None:
            return
        if tag == "header" and "post-card__header" in classes:
            self._in_header = True
        elif tag == "footer" and "post-card__footer" in classes:
            self._in_footer = True
        elif tag == "time" and self._card["datetime"] is None:
            self._card["datetime"] = values.get("datetime")
        elif tag == "img" and "post-card__image" in classes:
            self._card["thumb"] = values.get("src")

    def handle_endtag(self, tag):
        if self._card is None:
            return
        if tag == "header":
            self._in_header = False
        elif tag == "footer":
            self._in_footer = False
        elif tag == "article":
            self._card["title"] = _WS_RE.sub(" ", "".join(self._header)).strip()
            footer = _WS_RE.sub(" ", "".join(self._footer))
            match = _ATTACHMENTS_RE.search(footer)
            self._card["attachments"] = int(match.group(1)) if match else 0
            self.cards.append(self._card)
            self._card = None

    def handle_data(self, data):
        if self._card is None:
            return
        if self._in_header:
            self._header.append(data)
        if self._in_footer:
            self._footer.append(data)


class _PawchiveCreatorMetaParser(HTMLParser):
    """Read the display name from a rendered Pawchive creator page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.name = ""

    def handle_starttag(self, tag, attrs):
        if self.name or tag != "meta":
            return
        values = dict(attrs)
        if values.get("name") == "artist_name":
            self.name = _clean_text(values.get("content") or "")


class Pawchive:
    id = "pawchive"
    label = "Pawchive"
    base = "https://pawchive.pw/api/v1"
    site = "https://pawchive.pw"
    supports = frozenset({"creators", "posts"})
    _cache_lock = threading.Lock()

    def describe(self) -> str:
        return "pawchive.pw — creators (full list, one 16 MB download, cached), posts, profiles and comments."

    def search(
        self,
        kind: str,
        query: str,
        offset: int = 0,
        limit: int = PAGE_SIZE,
        progress=None,
        filters: dict[str, str] | None = None,
    ) -> Page:
        if kind == "creators":
            return self._creators(query, offset, limit, progress)
        if kind == "posts":
            return self._posts(query, offset, filters)
        if kind == "tags":
            raise Unsupported("Pawchive has no global tag endpoint — tags exist per creator only.")
        raise Unsupported(f"Pawchive has no {kind} endpoint.")

    # -- normalisation ------------------------------------------------------ #

    def _creator(self, item: dict) -> Creator:
        service = str(item.get("service") or "unknown")
        creator_id = str(item.get("id") or "")
        updated = _iso_seconds(item.get("updated"))
        return Creator(
            source=self.id,
            service=service,
            creator_id=creator_id,
            name=_clean_text(str(item.get("name") or creator_id)),
            display_name=_clean_text(str(item.get("public_id") or "")),
            avatar=f"{self.site}/icons/{service}/{creator_id}",
            banner=f"{self.site}/banners/{service}/{creator_id}",
            url=f"{self.site}/{service}/user/{creator_id}",
            bookmarks=int(item.get("favorited") or 0),
            indexed=_iso_seconds(item.get("indexed")),
            updated=updated,
        )

    def _post_row(self, item: dict, service: str | None = None, creator_id: str | None = None) -> Row:
        service = str(item.get("service") or service or "unknown")
        creator_id = str(item.get("user") or creator_id or "")
        post_id = str(item.get("id") or "")
        media = pawchive_media(item)
        preview = _strip_html(item.get("substring") or item.get("content"))
        published = _iso_seconds(item.get("published"))
        title = _clean_text((item.get("title") or "").strip()) or (
            preview[:80] if preview else f"Post {post_id}"
        )
        return Row(
            title=title,
            subtitle=preview,
            meta=_join(
                service,
                f"creator {creator_id}" if creator_id else None,
                f"{len(media)} media" if media else None,
                _date(published),
            ),
            url=f"{self.site}/{service}/user/{creator_id}/post/{post_id}",
            media=media,
            source=self.id,
            service=service,
            creator_id=creator_id,
            post_id=post_id,
            published=_iso_seconds(item.get("published")),
        )

    # -- posts ------------------------------------------------------------- #

    def _posts(self, query: str, offset: int, filters: dict[str, str] | None = None) -> Page:
        # The API only accepts offsets that are multiples of its fixed page size.
        page_offset = (max(offset, 0) // PAGE_SIZE) * PAGE_SIZE
        try:
            page = self._posts_api(query, page_offset)
        except SourceError:
            # The JSON search may be blocked, rate limited or broken; the public
            # listing page is server-rendered and can be scraped instead.
            return _filter_page(self._posts_scraped(query, page_offset), filters)
        if page.rows or not query:
            return _filter_page(page, filters)
        # An empty answer for a real query can also mean the search parameter
        # is being ignored, so give the listing page a chance to answer it.
        try:
            scraped = self._posts_scraped(query, page_offset)
        except SourceError:
            return _filter_page(page, filters)
        return _filter_page(scraped if scraped.rows else page, filters)

    def _posts_api(self, query: str, page_offset: int) -> Page:
        params = {"o": page_offset}
        if query:
            params["q"] = query
        url = f"{self.base}/posts?" + urllib.parse.urlencode(params)
        data = _get_json(url)
        if not isinstance(data, list):
            raise SourceError("unexpected payload for /posts")
        rows = [self._post_row(item) for item in data]
        return Page(rows=rows, has_more=len(data) >= PAGE_SIZE)

    def _scrape_cards(self, url: str) -> tuple[list[Row], str]:
        document = _get_text(url)
        parser = _PawchiveCardParser()
        parser.feed(document)
        parser.close()
        return [self._row_from_card(card) for card in parser.cards], document

    def _posts_scraped(self, query: str, page_offset: int) -> Page:
        params = {"o": page_offset}
        if query:
            params["q"] = query
        url = f"{self.site}/posts?" + urllib.parse.urlencode(params)
        rows, document = self._scrape_cards(url)
        return Page(rows=rows, has_more=bool(rows) and 'class="next"' in document)

    def _row_from_card(self, card: dict) -> Row:
        service = card.get("service") or "unknown"
        creator_id = str(card.get("user") or "")
        post_id = str(card.get("id") or "")
        title = _clean_text(card.get("title") or f"Post {post_id}")
        published = _iso_seconds(card.get("datetime"))
        count = int(card.get("attachments") or 0)
        thumb = card.get("thumb")
        if thumb and thumb.startswith("/"):
            thumb = self.site + thumb
        media = [Media(kind="image", thumb=thumb) for _ in range(count)] if thumb and count else []
        return Row(
            title=title,
            meta=_join(
                service,
                f"{count} media" if count else None,
                _date(published),
            ),
            url=f"{self.site}/{service}/user/{creator_id}/post/{post_id}",
            media=media,
            source=self.id,
            service=service,
            creator_id=creator_id,
            post_id=post_id,
            published=published,
        )

    # -- creators (local filter over a cached dump) ------------------------ #

    def _creators(self, query: str, offset: int, limit: int, progress) -> Page:
        try:
            creators = self._creator_list(progress)
        except SourceError:
            return self._creators_scraped(query, offset, limit)
        needle = query.strip().lower()
        if needle:
            matches = [
                c
                for c in creators
                if needle in str(c.get("name") or "").lower()
                or needle in str(c.get("public_id") or "").lower()
            ]
        else:
            matches = list(creators)
        matches.sort(key=lambda c: c.get("favorited") or 0, reverse=True)
        total = len(matches)
        window = matches[offset : offset + limit]
        rows = []
        for item in window:
            creator = self._creator(item)
            rows.append(
                Row(
                    title=creator.name,
                    subtitle=creator.display_name if creator.display_name and creator.display_name.lower() != creator.name.lower() else "",
                    meta=_join(
                        creator.service,
                        f"{creator.bookmarks} bookmarks",
                        "imported" if item.get("ever_imported") else "not imported",
                        f"updated {_date(creator.updated)}",
                    ),
                    url=creator.url,
                    source=self.id,
                    service=creator.service,
                    creator_id=creator.creator_id,
                    creator_name=creator.name,
                )
            )
        return Page(rows=rows, total=total, has_more=offset + len(rows) < total)

    def _creators_scraped(self, query: str, offset: int, limit: int) -> Page:
        """Creator search without the API dump.

        The site has no server-rendered creator search (``/artists?q=` ignores
        the query), so matching posts are scraped and their creators collected
        in order of appearance. Names come from each creator's rendered page.
        """
        page_offset = (max(offset, 0) // PAGE_SIZE) * PAGE_SIZE
        params = {"o": page_offset}
        if query:
            params["q"] = query
        url = f"{self.site}/posts?" + urllib.parse.urlencode(params)
        rows, document = self._scrape_cards(url)

        seen: list[tuple[str, str]] = []
        known: set[tuple[str, str]] = set()
        for row in rows:
            if not row.creator_id:
                continue
            key = (row.service, row.creator_id)
            if key in known:
                continue
            known.add(key)
            seen.append(key)
        window = seen[: max(1, limit)]
        identities = self._creator_names(window)

        out: list[Row] = []
        for service, creator_id in window:
            name, public_id = identities.get((service, creator_id), ("", ""))
            creator = self._creator(
                {
                    "id": creator_id,
                    "service": service,
                    "name": name or creator_id,
                    "public_id": public_id,
                }
            )
            out.append(
                Row(
                    title=creator.name,
                    subtitle=creator.display_name
                    if creator.display_name and creator.display_name.lower() != creator.name.lower()
                    else "",
                    meta=_join(service, f"creator {creator_id}", "scraped result"),
                    url=creator.url,
                    source=self.id,
                    service=service,
                    creator_id=creator_id,
                    creator_name=creator.name,
                )
            )
        return Page(
            rows=out,
            total=len(seen),
            has_more=bool(out) and 'class="next"' in document,
            approximate=True,
        )

    def _creator_names(self, window: list[tuple[str, str]]) -> dict[tuple[str, str], tuple[str, str]]:
        resolved: dict[tuple[str, str], tuple[str, str]] = {}
        if not window:
            return resolved
        with ThreadPoolExecutor(max_workers=min(8, len(window))) as pool:
            futures = {
                pool.submit(self._creator_identity, service, creator_id): (service, creator_id)
                for service, creator_id in window
            }
            for future, key in futures.items():
                try:
                    resolved[key] = future.result()
                except Exception:  # pragma: no cover - one bad page must not break search
                    resolved[key] = ("", "")
        # Parallel page fetches can hit the site's rate limit; retry the gaps
        # one at a time, which the server accepts. If nothing resolved at all,
        # the site is unavailable — do not spend time on a retry storm.
        if not any(resolved.get(key, ("", ""))[0] for key in window):
            return resolved
        retry = [key for key in window if not resolved.get(key, ("", ""))[0]]
        for index, (service, creator_id) in enumerate(retry[:15]):
            if index:
                time.sleep(0.2)
            name, public_id = self._creator_identity(service, creator_id)
            if name:
                resolved[(service, creator_id)] = (name, public_id)
        return resolved

    def _creator_identity(self, service: str, creator_id: str) -> tuple[str, str]:
        url = (
            f"{self.site}/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}"
        )
        try:
            document = _get_text(url, timeout=10)
        except SourceError:
            return ("", "")
        parser = _PawchiveCreatorMetaParser()
        parser.feed(document)
        parser.close()
        return (parser.name, "")

    # -- profiles and posts ------------------------------------------------- #

    def creator_posts(
        self,
        service: str,
        creator_id: str,
        offset: int = 0,
        query: str = "",
        tag: str | None = None,
        filters: dict[str, str] | None = None,
    ) -> Page:
        filters = filters or {}
        page_offset = (max(offset, 0) // PAGE_SIZE) * PAGE_SIZE
        tag = tag or filters.get("tag")
        try:
            page = self._creator_posts_api(
                service, creator_id, page_offset, query, tag
            )
        except SourceError:
            page = self._creator_posts_scraped(
                service, creator_id, page_offset, query, tag
            )
        return _filter_page(page, filters)

    def _creator_posts_api(
        self,
        service: str,
        creator_id: str,
        page_offset: int,
        query: str,
        tag: str | None,
    ) -> Page:
        params = {"o": page_offset}
        if query:
            params["q"] = query
        if tag:
            params["tag"] = tag
        url = (
            f"{self.base}/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}?"
            + urllib.parse.urlencode(params)
        )
        data = _get_json(url)
        if not isinstance(data, list):
            raise SourceError("unexpected payload for the creator post list")
        rows = [
            self._post_row(item, service=service, creator_id=creator_id)
            for item in data
        ]
        return Page(rows=rows, has_more=len(data) >= PAGE_SIZE)

    def _creator_posts_scraped(
        self,
        service: str,
        creator_id: str,
        page_offset: int,
        query: str,
        tag: str | None,
    ) -> Page:
        params = {"o": page_offset}
        if query:
            params["q"] = query
        if tag:
            params["tag"] = tag
        url = (
            f"{self.site}/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}?"
            + urllib.parse.urlencode(params)
        )
        rows, document = self._scrape_cards(url)
        return Page(rows=rows, has_more=bool(rows) and 'class="next"' in document)

    def profile(self, service: str, creator_id: str, progress=None) -> Profile:
        base = (
            f"{self.base}/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}"
        )
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_profile = pool.submit(_get_json, f"{base}/profile")
            f_posts = pool.submit(_optional_json, f"{base}?o=0", None)
            f_tags = pool.submit(_optional_json, f"{base}/tags", [])
            f_links = pool.submit(_optional_json, f"{base}/links", [])
            f_ann = pool.submit(_optional_json, f"{base}/announcements", [])
            f_cards = pool.submit(_optional_json, f"{base}/fancards", [])
            data = f_profile.result()
            posts_data = f_posts.result()
            tags_data = f_tags.result()
            links_data = f_links.result()
            announcements_data = f_ann.result()
            fancards_data = f_cards.result()

        creator = self._creator(data)
        tags = []
        tag_filters: list[tuple[str, str]] = []
        for tag in tags_data or []:
            if isinstance(tag, dict):
                label = tag.get("tag") or tag.get("label")
                if label:
                    tags.append((str(label), int(tag.get("post_count") or 0)))
                    tag_filters.append((str(label), str(label)))
        creator.tags = tags

        links = []
        for link in links_data or []:
            if isinstance(link, dict):
                url = link.get("url") or link.get("link")
                label = link.get("name") or link.get("title") or url
                if url:
                    links.append((str(label), str(url)))
            elif isinstance(link, str) and link.startswith("http"):
                links.append((link, link))

        announcements = []
        for item in announcements_data or []:
            if isinstance(item, dict):
                text = _strip_html(item.get("content") or item.get("text") or "")
                if text:
                    announcements.append(text)
            elif isinstance(item, str) and item.strip():
                announcements.append(item.strip())

        if posts_data is None:
            # The list endpoint failed; the rendered creator page carries the
            # same cards and can be scraped instead.
            try:
                rows, _document = self._scrape_cards(
                    f"{self.site}/{urllib.parse.quote(service)}/user/"
                    f"{urllib.parse.quote(creator_id)}?o=0"
                )
            except SourceError:
                rows = []
        else:
            rows = [
                self._post_row(item, service=service, creator_id=creator_id)
                for item in posts_data or []
            ]
        return Profile(
            creator=creator,
            posts=rows,
            total=0,
            has_more=len(rows) >= PAGE_SIZE,
            tags=tags,
            links=links,
            announcements=announcements,
            fancards=len(fancards_data) if isinstance(fancards_data, list) else 0,
            tag_filters=tag_filters,
        )

    def post(self, service: str, creator_id: str, post_id: str) -> PostDetail:
        base = (
            f"{self.base}/{urllib.parse.quote(service)}/user/"
            f"{urllib.parse.quote(creator_id)}"
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_post = pool.submit(_get_json, f"{base}/post/{urllib.parse.quote(post_id)}")
            f_profile = pool.submit(_optional_json, f"{base}/profile", {})
            f_comments = pool.submit(_optional_json, f"{base}/post/{urllib.parse.quote(post_id)}/comments", [])
            f_revisions = pool.submit(_optional_json, f"{base}/post/{urllib.parse.quote(post_id)}/revisions", [])
            data = f_post.result()
            profile_data = f_profile.result()
            comments_data = f_comments.result()
            revisions_data = f_revisions.result()
        if not isinstance(data, dict):
            raise SourceError("unexpected payload for this post")

        creator = None
        if profile_data:
            creator = self._creator(profile_data)
        else:
            creator = self._creator(
                {
                    "id": creator_id,
                    "service": service,
                    "name": data.get("user") or creator_id,
                }
            )

        comments = []
        if isinstance(comments_data, list):
            for item in comments_data:
                if isinstance(item, dict):
                    comments.append(_comment_from(item))

        title = _clean_text((data.get("title") or "").strip())
        content_html = data.get("content") or ""
        content = _strip_html(content_html)
        if not title:
            title = content[:90] if content else f"Post {post_id}"

        return PostDetail(
            source=self.id,
            service=service,
            creator_id=creator_id,
            post_id=post_id,
            title=title,
            content=content,
            content_html=content_html,
            published=_iso_seconds(data.get("published")),
            edited=_iso_seconds(data.get("edited")),
            tags=_tags(data.get("tags")),
            comments=comments,
            media=pawchive_media(data),
            creator=creator,
            url=f"{self.site}/{service}/user/{creator_id}/post/{post_id}",
            prev_id=_rel_id(data.get("prev")),
            next_id=_rel_id(data.get("next")),
            revisions=len(revisions_data) if isinstance(revisions_data, list) else 0,
        )

    # -- cached creator dump ------------------------------------------------ #

    def _creator_list(self, progress) -> list:
        path = os.path.join(config.cache_dir(), "pawchive-creators.json")
        fresh = os.path.exists(path) and (time.time() - os.path.getmtime(path) < CACHE_TTL)
        if not fresh:
            with self._cache_lock:
                fresh = os.path.exists(path) and (time.time() - os.path.getmtime(path) < CACHE_TTL)
                if not fresh:
                    self._download_creators(path, progress)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise SourceError(f"could not read cached creator list: {exc}") from None
        if not isinstance(data, list):
            raise SourceError("cached creator list is not a list")
        return data

    def _download_creators(self, path: str, progress) -> None:
        request = urllib.request.Request(
            f"{self.base}/creators",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                expected = int(response.headers.get("Content-Length") or 0)
                chunks = []
                read = 0
                while True:
                    chunk = response.read(1 << 16)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    read += len(chunk)
                    if progress:
                        progress(read, expected)
                raw = b"".join(chunks)
                encoding = (response.headers.get("Content-Encoding") or "").lower()
        except urllib.error.HTTPError as exc:
            raise SourceError(_error_message(exc)) from None
        except urllib.error.URLError as exc:
            raise SourceError(f"network error: {exc.reason}") from None
        except TimeoutError:
            raise SourceError("downloading the creator list timed out") from None
        if encoding == "gzip":
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        try:
            data = json.loads(raw)
        except ValueError:
            raise SourceError("creator list was not JSON") from None
        if not isinstance(data, list):
            raise SourceError("creator list had an unexpected shape")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)


SOURCE_ORDER = ("onlyhaven", "pawchive")
SOURCES = {source.id: source for source in (OnlyHaven(), Pawchive())}
