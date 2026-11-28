"""Paths and persisted settings for OnlySearch."""

from __future__ import annotations

import json
import os
import shutil

APP_NAME = "onlysearch"

DEFAULTS = {
    "sources": {
        "onlyhaven": True,
        "pawchive": True,
    },
    # Index the first results of every search in the background so opening a
    # profile or post is instant.
    "prefetch": True,
    # Background requests per second while indexing search results.
    "prefetch_rate": 2.5,
}


def config_dir() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, APP_NAME)


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, APP_NAME)


def config_path() -> str:
    return os.path.join(config_dir(), "config.json")


def _merge(base: dict, override: object) -> dict:
    result = dict(base)
    if isinstance(override, dict):
        for key, value in override.items():
            if isinstance(result.get(key), dict) and isinstance(value, dict):
                result[key] = _merge(result[key], value)
            else:
                result[key] = value
    return result


def load() -> dict:
    """Return the persisted settings, falling back to defaults."""
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULTS))
    if not isinstance(data, dict):
        return json.loads(json.dumps(DEFAULTS))
    return _merge(DEFAULTS, data)


def clear_media_cache() -> int:
    """Delete cached thumbnails and downloaded media; returns files removed.

    The metadata index and the Pawchive creator list are kept, so the next
    launch still opens indexed profiles and posts without re-downloading them.
    """
    removed = 0
    for name in ("thumbs", "videos"):
        directory = os.path.join(cache_dir(), name)
        try:
            entries = os.listdir(directory)
        except OSError:
            continue
        for entry in entries:
            path = os.path.join(directory, entry)
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
                    removed += 1
            except OSError:
                continue
    return removed


def save(settings: dict) -> None:
    os.makedirs(config_dir(), exist_ok=True)
    path = config_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
