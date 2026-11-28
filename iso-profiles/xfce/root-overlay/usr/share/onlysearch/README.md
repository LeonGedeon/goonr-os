# OnlySearch

A small GTK4 / libadwaita desktop client that searches two public creator
catalogues:

| Source | Base URL | Creators | Posts | Tags |
|---|---|---|---|---|
| OnlyHaven | `https://cum.st/api/v1` | yes | yes | yes |
| Pawchive | `https://pawchive.pw/api/v1` | yes (cached list) | yes | **no endpoint** |

Tabs: **Creators**, **Posts**, **Tags** — each with its own search bar and a
"Load more" button — plus **Sources**, where you enable or disable each
catalogue. Whatever is enabled there is what the other three tabs query. The
**Posts** tab also has a filter bar for media type (photos, videos, audio, text),
sort order (recent, oldest, most popular, most media), service (OnlyFans,
Fansly, Patreon) and publish date (past week/month/year); with a filter set it
lists posts even without a search term. OnlyHaven applies type, sort and
service in its API, so paging stays correct. Pawchive has no filter parameters,
so there they are applied to each page as it arrives ("most popular" is
unavailable and leaves the order untouched). Neither catalogue filters by date,
so that window is applied to the fetched rows on both.
The post list inside a creator profile also has a search box that narrows within that creator,
and the same type and sort filters plus ones for that creator's tags and publish
date (past week/month/year). The search query and tag are sent to both APIs,
while Pawchive again applies type and sort to each page locally. Neither
catalogue filters by date, so that filter is applied to the fetched rows.
OnlyHaven profiles add a video duration filter (at least 1/5/10/30 minutes),
sent as `min_duration`; Pawchive posts carry no video lengths, so the control is
omitted there.

Post rows carry a preview image; clicking one opens a viewer that pages through
every attachment of that post (photos, animated GIFs, videos and audio).
Clicking a creator row opens that creator's full profile with two tabs —
**Profile** (stats, banner, tags, links, announcements, then **Posts** and
**DMs** sub-tabs) and **Similar creators**. The Posts sub-tab holds the
filterable, paged post list; DMs lists the creator's mass messages, newest
first, with its own search box (full-text, server-side), "Load more" paging and
rows that show the whole message preview instead of a shortened one. Clicking a
DM opens its page with the complete caption, date, attachments and previous/next
DM navigation; the archive is flat, so there are no conversation threads. DMs
exist only on OnlyHaven, so Pawchive profiles show the post list alone.
Clicking a tag row opens a window with every post
carrying that tag, a search box to narrow within the tag, and the same
Type/Sort/Service/Date filters as the Posts tab, and clicking a post row opens
the post page — content, media
grid, tags and comments — all inside the app, with creator strips and
previous/next post navigation.
Links in post text (real anchors from the post HTML as well as bare
`https://` / `www.` URLs) and in comments are clickable and open in the default
browser.

## Running

Requires Python 3.10+, PyGObject, GTK 4.10+ and libadwaita 1.4+
(installed here: GTK 4.24, libadwaita 1.10). No third-party Python packages.

```bash
cd OnlySearch
python3 -m onlysearch
```

Settings live in `~/.config/onlysearch/config.json`; the Pawchive creator cache
lives in `~/.cache/onlysearch/pawchive-creators.json`.

## Windows build

The app is not cross-compiled: PyInstaller has to run on Windows, and PyGObject
is only distributed there as part of the MSYS2 GTK stack. Everything needed is
packaged, so the result is a self-contained folder (no Python or GTK install
required) plus a one-click installer:

```powershell
# Prerequisite: MSYS2 (https://www.msys2.org) and Inno Setup 6 (optional,
# only for the .exe installer).
.\packaging\windows\build.ps1
```

That produces, under `dist\`:

| Output | What it is |
|---|---|
| `OnlySearch\OnlySearch.exe` | frozen application directory; run it as-is |
| `OnlySearch-1.0.0-windows-x64.zip` | the same directory, portable |
| `installer\OnlySearch-Setup-1.0.0.exe` | Inno Setup installer, per-user, no admin prompt |

`packaging\windows\build.ps1` drives `build.sh`, which installs the UCRT64
packages (GTK 4, libadwaita, GStreamer, PyGObject, PyInstaller), freezes the app
with `onlysearch.spec`, and then checks the bundle for the pieces that only fail
at run time: the GTK and Adw typelibs, the gdk-pixbuf loader cache (it must use
relative paths, or WebP previews break on other machines), the compiled
GSettings schemas, the Adwaita icon theme, the GTK GStreamer media backend and
its plugins. The frozen launcher (`packaging/windows/launcher.py`) points GTK,
GIO and GStreamer at those bundled copies before `gi` is imported, and shows a
dialog with a crash log (`%LOCALAPPDATA%\OnlySearch\onlysearch-crash.log`) if
startup fails.

`.github/workflows/windows-installer.yml` runs the same build on
`windows-latest`, smoke-tests the frozen exe for 20 seconds, and uploads the zip
and installer. Trigger it from the Actions tab, or push a `v*` tag.

Notes: the bundle is around 200–300 MB because it carries GTK, GStreamer and
their codecs; video/audio playback needs those plugins, which is why
`gst-plugins-good`, `-bad` and `-libav` are installed. To give the exe and
installer an icon, drop `onlysearch.ico` next to `onlysearch.spec`.

## How it queries

- **OnlyHaven** is used directly: `/api/v1/creators?q=`, `/api/v1/posts?q=
  &compact=0` (non-compact, because the media `mimeType`/`variants` live there),
  `/api/v1/tags?q=`. No auth, 50-item pages. The creator and post search
  endpoints ignore queries shorter than three characters, so such terms are
  wrapped in SQL-LIKE wildcards (`%ai%`) — otherwise searches like "AI", "3D"
  or "VR" would silently return nothing. Rate-limited requests (HTTP 429/503)
  are retried with backoff instead of failing the search outright.
- **OnlyHaven DMs** use `/api/v1/<service>/user/<creator>/dms?o=&n=&q=`, which
  returns `{total, dms}` with the same attachment shape as posts. `q` is a
  full-text search on DM content (short terms are matched too). The list
  endpoint caps `contentText` near 300 characters, so each DM also has a page
  backed by `/api/v1/<service>/user/<creator>/dm/<dmId>` (full caption, date,
  attachments, previous/next).
- **OnlyHaven tag posts** use `/api/v1/posts?tag=<slug>&q=<query>&compact=0`,
  so the tag window pages through the complete result set with "Load more" and
  its search box narrows within the tag server-side. If that call
  fails (blocked, rate limited or otherwise broken), the rendered
  `https://cum.st/posts?ptag=<slug>` page is scraped instead. That page only
  embeds its first 50 posts, so the fallback is marked approximate and cannot
  page further. The scraper also runs on its own:

  ```bash
  python3 onlysearch/tagscrape.py femboy
  python3 onlysearch/tagscrape.py femboy --json --limit 10
  ```
- **Pawchive posts** use `/posts?q=` (fixed 50-item pages, offsets must be
  multiples of 50, so paging is snapped). If that endpoint fails (blocked,
  rate limited or otherwise broken) — or answers a real query with nothing —
  the app scrapes the site's server-rendered `/posts?q=&o=` page instead, using
  the same cards for post ID, creator, timestamp, attachment count and
  thumbnail. Creator post lists and profile first pages fall back to the
  rendered `/<service>/user/<creator>` page the same way.
- **Pawchive creators** have no search parameter — the API ignores `q` and
  returns a single ~16 MB array. The app downloads that list once, caches it for
  seven days, then filters and sorts locally by bookmark count. The status line
  shows download progress. If that dump cannot be fetched, creator search falls
  back to scraping: matching posts come from `/posts?q=`, unique creators are
  collected in order, and each name is read from the rendered creator page. The
  fallback has no bookmark counts, so its ordering is by appearance rather than
  popularity, and the status line marks such results as approximate (with a
  tooltip explaining why).
- **Pawchive tags** are not exposed globally (only per creator), so the Tags tab
  reports that instead of pretending to search.

Searches are debounced (350 ms), run on a background thread, and stale
responses are discarded with a generation counter, so fast typing cannot mix
results from different queries. Results from each source are appended as they
arrive.

## Automatic indexing

Every result page a search returns (and every page added by "Load more") is
scraped in the background: each creator row is resolved through the full
profile endpoint and each post row through the post-detail endpoint, then
written to a local JSON index under `~/.cache/onlysearch/index`. Hovering a row
queues it too, and detail windows request through the same index.

That means a profile or post you already saw in a search opens immediately,
even after a restart, and its media can be played straight away. Fetching is
deduplicated and paced at one request every 0.4 s (two workers, but a shared
rate gate), and a new search drops indexing queued for the results it just
replaced, so the catalogues never get a burst. The index keeps at
most 5,000 entries (12 h for profiles, 24 h for posts). The **Sources** tab has
a switch to turn automatic indexing off, a control for the background request
rate (0.5–5 requests per second, default 2.5), and a button to clear the index;
it also shows how many items and how much disk space it currently holds. The
rate only paces indexing — opening a profile or post is never throttled. If a
catalogue answers 429/503 anyway, indexing halves its pace (down to a quarter
of the configured rate) and returns to normal after a minute without refusals. Only
metadata is indexed — no image or video bytes are stored there.

## Media

Media comes from each catalogue's own CDN; nothing is mirrored, and the only
files written to disk are the preview and video caches.

| | Preview | Original |
|---|---|---|
| OnlyHaven | `img.cum.st/thumbnail/<sha256>/preview.webp` | `cdn.cum.st/media/<sha256>/<variant>` |
| Pawchive | `img.pawchive.pw/thumbnail/data<path minus leading shard digit>` | `<server>/data<path>?f=<name>` |

Clicking a post row opens a viewer window: images and GIFs are decoded into
`GdkTexture`s (`GdkPixbuf` frames are driven manually because GTK 4 no longer
animates them), videos play from disk through `GtkMediaFile` with
`GtkMediaControls`, and every page has an "Open original" button. Arrow keys,
scrolling and dragging move between attachments. Previews load on a background
thread, are cached in memory and on disk (`~/.cache/onlysearch/thumbs`), and
full images only load for the page you are looking at.

Videos are downloaded once into `~/.cache/onlysearch/videos` and replayed from
local disk, so reopening a post in the same session does not re-stream
anything. The cache keeps at most 2 GiB and drops the least recently played
files; downloads show their progress and are cancelled when you swipe to
another page. A single file above 1 GiB is streamed over HTTP instead of being
stored.

That media cache (previews and downloaded videos/audio) only lives for one
session: it is deleted automatically when the app closes. The metadata index
and the Pawchive creator list are kept, so indexed profiles still open
instantly on the next launch.

Pawchive's download hosts ask for an identifiable user agent, at most one
original per second and at most five at a time; `media.py` enforces exactly
that for originals (previews go to the separate image host).

## Deliberate limits

- OnlyHaven rows link to their public `cum.st` creator, post and tag pages
  through the ↗ button (verified 2026-11-25); Pawchive rows open the matching
  `pawchive.pw` page the same way.
- Nothing is mirrored: preview images and videos viewed in the app live only in
  `~/.cache/onlysearch` for the duration of the session and are cleared on exit;
  original files stay on the catalogues' CDNs.
- Both catalogues are adult archives of creator content redistributed from
  Patreon/Fanbox/OnlyFans/Fansly. Use responsibly and respect creator rights.

## Layout

```
onlysearch/
  app.py       window, four tabs, debounced threaded search, rows, auto-indexing
  sources.py   OnlyHaven and Pawchive adapters, caching, error mapping
  tagscrape.py rendered tag-page scraper (fallback when the tag API fails)
  media.py     attachment normalisation, rate-limited fetching, video cache
  detail.py    in-app creator profile and post pages
  viewer.py    media carousel: photos, GIFs, videos, audio
  prefetch.py  background scraping of search results into the index
  store.py     persistent JSON index of profiles and posts
  config.py    XDG paths and persisted settings
  __main__.py  python3 -m onlysearch
tests/
  test_index_rate.py     rate setting, pacing of background requests, cancellation
  test_index_backoff.py  indexer slow-down after 429/503, and its recovery
```

Run the tests with `python3 -m unittest discover -s tests -v` (they use only the
standard library and never touch the network or your real index).
