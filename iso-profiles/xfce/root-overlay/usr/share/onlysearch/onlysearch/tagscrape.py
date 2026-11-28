"""Scrape OnlyHaven posts for a tag from the rendered tag page.

This is the fallback used when ``https://cum.st/api/v1/posts?tag=<slug>``
cannot be reached. The site is a SvelteKit app: ``/posts?ptag=<slug>`` renders
the first page on the server and embeds the fetched payload in a
``data-sveltekit-fetched`` JSON script. That payload is what gets parsed here.

The rendered page always asks for ``o=0``, so only the first page (up to 50
posts) can be scraped. Callers should mark these results as approximate.

The module only uses the standard library, so it can also be run directly::

    python3 onlysearch/tagscrape.py femboy
    python3 onlysearch/tagscrape.py femboy --json --limit 10
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

SITE = "https://cum.st"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
TIMEOUT = 30


class ScrapeError(Exception):
    """The rendered tag page could not be fetched or contained no posts."""


def _fetch(url: str, timeout: int = TIMEOUT) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            encoding = (response.headers.get("Content-Encoding") or "").lower()
            charset = response.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as exc:
        raise ScrapeError(f"HTTP {exc.code} from {url}") from None
    except urllib.error.URLError as exc:
        raise ScrapeError(f"network error: {exc.reason}") from None
    except TimeoutError:
        raise ScrapeError("request timed out") from None
    except OSError as exc:
        raise ScrapeError(f"network error: {exc}") from None
    if encoding == "gzip":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError):
            pass
    return raw.decode(charset, "replace")


class _FetchedScriptParser(HTMLParser):
    """Collect ``<script type="application/json" data-sveltekit-fetched>`` blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[tuple[dict, str]] = []
        self._attrs: dict | None = None
        self._buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        attributes = dict(attrs)
        if (
            attributes.get("type") == "application/json"
            and "data-sveltekit-fetched" in attributes
        ):
            self._attrs = attributes
            self._buffer = []

    def handle_data(self, data):
        if self._attrs is not None:
            self._buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._attrs is not None:
            self.scripts.append((self._attrs, "".join(self._buffer)))
            self._attrs = None
            self._buffer = []


def _payloads(document: str):
    parser = _FetchedScriptParser()
    parser.feed(document)
    parser.close()
    for attributes, raw in parser.scripts:
        try:
            envelope = json.loads(raw)
        except ValueError:
            continue
        body = envelope.get("body") if isinstance(envelope, dict) else None
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                continue
        if isinstance(body, dict) and isinstance(body.get("posts"), list):
            yield str(attributes.get("data-url") or ""), body


def _query_tag(data_url: str) -> str | None:
    """Read the ``tag`` parameter from a SvelteKit ``data-url``."""
    parsed = urllib.parse.urlsplit(html.unescape(data_url))
    values = urllib.parse.parse_qs(parsed.query).get("tag") or []
    return values[0] if values else None


_POST_LINK_RE = re.compile(
    r'href="(?:https?://cum\.st)?/creators/([^/"?]+)/([^/"?]+)/post/([^/"?]+)"'
)


def _posts_from_links(document: str) -> list[dict]:
    """Last-resort extraction: post links rendered in the page."""
    posts: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for service, creator_id, post_id in _POST_LINK_RE.findall(document):
        key = (service, creator_id, post_id)
        if key in seen:
            continue
        seen.add(key)
        posts.append(
            {
                "id": post_id,
                "service": service,
                "creatorId": creator_id,
                "creatorName": creator_id,
                "title": None,
                "captionText": None,
                "attachments": [],
            }
        )
    return posts


def scrape_tag_posts(slug: str, timeout: int = TIMEOUT) -> dict:
    """Return ``{"total": int, "posts": [...]}`` scraped from the tag page."""
    slug = (slug or "").strip()
    if not slug:
        raise ScrapeError("empty tag")
    url = f"{SITE}/posts?" + urllib.parse.urlencode({"ptag": slug})
    document = _fetch(url, timeout=timeout)
    empty: dict | None = None
    for data_url, body in _payloads(document):
        if "/api/v1/posts" not in data_url:
            continue
        found = _query_tag(data_url)
        if not found or found.casefold() != slug.casefold():
            continue
        if body.get("posts"):
            return body
        empty = empty or body
    if empty is not None:
        return empty
    # The embedded payload may be absent if the server-side fetch failed; fall
    # back to whatever post links the document still contains.
    posts = _posts_from_links(document)
    if posts:
        return {"total": len(posts), "posts": posts, "scraped": True}
    raise ScrapeError(
        "the tag page contained no posts — the site may be rate limiting or "
        "the tag may not exist"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scrape OnlyHaven posts for one tag from the rendered /posts?ptag= page."
    )
    parser.add_argument("tag", help="tag slug, e.g. femboy")
    parser.add_argument("--json", action="store_true", help="print the raw payload as JSON")
    parser.add_argument("--limit", type=int, default=50, help="maximum rows to print (default 50)")
    args = parser.parse_args(argv)

    try:
        data = scrape_tag_posts(args.tag)
    except ScrapeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    posts = (data.get("posts") or [])[: max(args.limit, 0)]
    if args.json:
        print(
            json.dumps(
                {"total": data.get("total"), "posts": posts},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    for post in posts:
        title = (post.get("title") or post.get("captionText") or "").strip()
        title = re.sub(r"\s+", " ", title)[:90]
        print(
            "\t".join(
                [
                    str(post.get("id") or ""),
                    str(post.get("service") or ""),
                    str(post.get("creatorName") or post.get("creatorId") or ""),
                    title,
                ]
            )
        )
    print(
        f"# {len(posts)} of {data.get('total', '?')} posts scraped from "
        f"{SITE}/posts?ptag={args.tag}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
