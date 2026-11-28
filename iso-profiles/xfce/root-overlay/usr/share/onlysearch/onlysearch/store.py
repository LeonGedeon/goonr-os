"""Persistent index of scraped profiles and posts.

Search results arrive as light rows. The prefetcher (see :mod:`prefetch`) uses
the full endpoints to turn each result into a :class:`~onlysearch.sources.Profile`
or :class:`~onlysearch.sources.PostDetail` and stores it here. The detail
windows read from this store first, so clicking a result that was already
indexed opens immediately, even after restarting the app.

Only metadata is cached (text, tags, URLs, media descriptors); no image or
video bytes are stored. Everything lives under
``~/.cache/onlysearch/index`` and can be deleted at any time.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import asdict

from . import config
from .media import Media
from .sources import Comment, Creator, PostDetail, Profile, Row

PROFILE_TTL = 12 * 3600
POST_TTL = 24 * 3600
MAX_FILES = 5000


def _key(source: str, service: str, creator_id: str, post_id: str | None = None) -> str:
    parts = [source, service, creator_id]
    if post_id:
        parts.extend(["post", post_id])
    return ":".join(parts)


def _media_from(data: dict) -> Media:
    return Media(**data)


def _row_to(row: Row) -> dict:
    return asdict(row)


def _row_from(data: dict) -> Row:
    data = dict(data)
    data["media"] = [_media_from(item) for item in data.get("media") or []]
    return Row(**data)


def _creator_to(creator: Creator) -> dict:
    return asdict(creator)


def _creator_from(data: dict) -> Creator:
    data = dict(data)
    data["tags"] = [tuple(item) for item in data.get("tags") or []]
    return Creator(**data)


def _profile_to(profile: Profile) -> dict:
    return {
        "creator": _creator_to(profile.creator),
        "posts": [_row_to(row) for row in profile.posts],
        "total": profile.total,
        "has_more": profile.has_more,
        "tags": [list(item) for item in profile.tags],
        "links": [list(item) for item in profile.links],
        "announcements": list(profile.announcements),
        "similar": [_creator_to(item) for item in profile.similar],
        "similar_has_more": profile.similar_has_more,
        "fancards": profile.fancards,
        "tag_filters": [list(item) for item in profile.tag_filters],
    }


def _profile_from(data: dict) -> Profile:
    creator = _creator_from(data["creator"])
    posts = [_row_from(item) for item in data.get("posts") or []]
    # Older entries (and per-creator API payloads) omit the creator identity on
    # post rows; without it the post page cannot be built. Backfill it.
    for row in posts:
        if not row.creator_id:
            row.creator_id = creator.creator_id
        if not row.service:
            row.service = creator.service
    return Profile(
        creator=creator,
        posts=posts,
        total=int(data.get("total") or 0),
        has_more=bool(data.get("has_more")),
        tags=[tuple(item) for item in data.get("tags") or []],
        links=[tuple(item) for item in data.get("links") or []],
        announcements=list(data.get("announcements") or []),
        similar=[_creator_from(item) for item in data.get("similar") or []],
        similar_has_more=bool(data.get("similar_has_more")),
        fancards=int(data.get("fancards") or 0),
        tag_filters=[tuple(item) for item in data.get("tag_filters") or []],
    )


def _post_to(post: PostDetail) -> dict:
    data = asdict(post)
    data["creator"] = _creator_to(post.creator) if post.creator else None
    return data


def _post_from(data: dict) -> PostDetail:
    data = dict(data)
    data["media"] = [_media_from(item) for item in data.get("media") or []]
    data["comments"] = [Comment(**item) for item in data.get("comments") or []]
    data["creator"] = _creator_from(data["creator"]) if data.get("creator") else None
    data["tags"] = list(data.get("tags") or [])
    creator = data["creator"]
    if creator is not None:
        if not data.get("creator_id"):
            data["creator_id"] = creator.creator_id
        if not data.get("service"):
            data["service"] = creator.service
    return PostDetail(**data)


class DetailStore:
    """Small JSON store for profiles and posts, with in-memory caching."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._memory: dict[str, tuple[float, object]] = {}
        self._writes = 0

    # -- paths -------------------------------------------------------------- #

    @staticmethod
    def _directory() -> str:
        return os.path.join(config.cache_dir(), "index")

    def _path(self, key: str) -> str:
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
        return os.path.join(self._directory(), digest + ".json")

    # -- public ------------------------------------------------------------- #

    def get_profile(self, source: str, service: str, creator_id: str) -> Profile | None:
        return self._get(_key(source, service, creator_id), "profile", PROFILE_TTL)

    def put_profile(self, profile: Profile) -> None:
        creator = profile.creator
        self._put(
            _key(creator.source, creator.service, creator.creator_id),
            "profile",
            _profile_to(profile),
        )

    def get_post(self, source: str, service: str, creator_id: str, post_id: str) -> PostDetail | None:
        return self._get(_key(source, service, creator_id, post_id), "post", POST_TTL)

    def put_post(self, post: PostDetail) -> None:
        self._put(
            _key(post.source, post.service, post.creator_id, post.post_id),
            "post",
            _post_to(post),
        )

    def stats(self) -> tuple[int, int]:
        """Return ``(entries, bytes)`` for the on-disk cache."""
        directory = self._directory()
        count = 0
        size = 0
        try:
            names = os.listdir(directory)
        except OSError:
            return (0, 0)
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                size += os.path.getsize(os.path.join(directory, name))
                count += 1
            except OSError:
                pass
        return (count, size)

    def clear(self) -> int:
        with self._lock:
            self._memory.clear()
        directory = self._directory()
        removed = 0
        try:
            names = os.listdir(directory)
        except OSError:
            return 0
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                os.remove(os.path.join(directory, name))
                removed += 1
            except OSError:
                pass
        return removed

    # -- internals ---------------------------------------------------------- #

    def _get(self, key: str, kind: str, ttl: int):
        now = time.time()
        with self._lock:
            hit = self._memory.get(key)
        if hit is not None and now - hit[0] < ttl:
            return hit[1]
        try:
            with open(self._path(key), "r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, ValueError):
            return None
        saved = float(payload.get("saved") or 0)
        if now - saved >= ttl or payload.get("kind") != kind:
            return None
        data = payload.get("data")
        # Profiles cached before tag filtering existed cannot feed the profile's
        # tag dropdown. Treat them as misses so they are fetched once more.
        if kind == "profile" and isinstance(data, dict) and "tag_filters" not in data:
            return None
        try:
            if kind == "profile":
                value = _profile_from(data)
            else:
                value = _post_from(data)
        except (KeyError, TypeError, ValueError):
            return None
        with self._lock:
            self._memory[key] = (saved, value)
        return value

    def _put(self, key: str, kind: str, data: dict) -> None:
        saved = time.time()
        payload = {"saved": saved, "kind": kind, "data": data}
        directory = self._directory()
        try:
            os.makedirs(directory, exist_ok=True)
            path = self._path(key)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            return
        with self._lock:
            self._memory[key] = (saved, _profile_from(data) if kind == "profile" else _post_from(data))
            self._writes += 1
            should_prune = self._writes % 100 == 0
        if should_prune:
            self._prune()

    def _prune(self) -> None:
        directory = self._directory()
        try:
            entries = []
            for name in os.listdir(directory):
                if not name.endswith(".json"):
                    continue
                path = os.path.join(directory, name)
                try:
                    entries.append((os.path.getmtime(path), path))
                except OSError:
                    continue
        except OSError:
            return
        if len(entries) <= MAX_FILES:
            return
        for _mtime, path in sorted(entries)[: len(entries) - MAX_FILES]:
            try:
                os.remove(path)
            except OSError:
                pass


STORE = DetailStore()
