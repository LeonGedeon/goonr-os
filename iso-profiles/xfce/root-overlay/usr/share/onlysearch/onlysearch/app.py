"""GTK4 / libadwaita front-end for OnlySearch."""

from __future__ import annotations

import sys
import threading
import urllib.parse

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import config  # noqa: E402
from .detail import DetailWindow  # noqa: E402
from .media import loader as media_loader  # noqa: E402
from .prefetch import (  # noqa: E402
    DEFAULT_RATE,
    MAX_RATE,
    MIN_RATE,
    clamp_rate,
    prefetcher,
)
from .sources import PAGE_SIZE, SOURCE_ORDER, SOURCES, SourceError, Unsupported  # noqa: E402
from .store import STORE  # noqa: E402
from .viewer import MediaViewer  # noqa: E402

THUMB_WIDTH = 112
THUMB_HEIGHT = 84

CSS = """
.os-title { font-weight: bold; }
.os-sub { font-size: 0.92em; opacity: 0.8; }
.os-meta { font-size: 0.85em; opacity: 0.6; }
.os-badge { font-size: 0.72em; font-weight: bold; opacity: 0.55; }
.os-status { font-size: 0.88em; opacity: 0.7; }
.os-error { color: #e01b24; opacity: 1; }
.os-row { border-bottom: 1px solid rgba(128, 128, 128, 0.25); }
.os-thumb { border-radius: 8px; background-color: rgba(128, 128, 128, 0.18); }
.os-thumb-badge {
  font-size: 0.66em;
  font-weight: bold;
  color: #ffffff;
  background-color: rgba(0, 0, 0, 0.65);
  border-radius: 6px;
  padding: 1px 5px;
}
.os-media-caption { font-size: 0.85em; opacity: 0.7; }
.os-pill {
  background-color: rgba(128, 128, 128, 0.18);
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 0.85em;
}
.os-pill-button { border-radius: 999px; }
.os-banner { border-radius: 12px; }
.os-avatar { border-radius: 999px; }
.os-card {
  background-color: rgba(128, 128, 128, 0.10);
  border-radius: 12px;
  padding: 12px;
}
.os-card-list {
  background-color: rgba(128, 128, 128, 0.06);
  border-radius: 12px;
}
.os-content { font-size: 1.02em; }
.os-tile { border-radius: 10px; }
.os-comment {
  border-left: 3px solid rgba(128, 128, 128, 0.35);
  padding-left: 12px;
  margin-top: 4px;
}
.os-creator-strip { padding: 6px; border-radius: 10px; }
.os-row-button { border-radius: 10px; }
"""


class ResultPage(Gtk.Box):
    """A search bar plus a paged result list, shared by creators/posts/tags."""

    def __init__(
        self,
        window: "MainWindow",
        kind: str,
        placeholder: str,
        tag: str = "",
        source_id: str = "",
        tag_label: str = "",
    ):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window_ref = window
        self.kind = kind
        # When ``tag`` is set this page lists every post carrying that tag
        # instead of running a free-text search.
        self.tag = tag
        self.tag_source_id = source_id
        self.tag_label = tag_label or tag
        self._gen = 0
        self._offset = 0
        # Raw rows consumed so far on a tag page; local filters can hide rows,
        # so paging has to advance by the unfiltered span.
        self._tag_offset = 0
        self._exhausted: set[str] = set()
        self._busy = False
        self._count = 0
        self._total: int | None = None
        self._notes: list[str] = []
        self._has_error = False
        self._approximate = False
        self._debounce = 0
        # Filters for the Posts tab, forwarded to the source adapters; empty
        # means "no filter".
        self._filters: dict[str, str] = {}
        # Row data kept parallel to the listbox children; GObject wrappers can
        # be recreated by PyGObject, so keying on the widget itself is unsafe.
        self._row_data: list = []

        self.entry = Gtk.SearchEntry()
        self.entry.set_placeholder_text(placeholder)
        self.entry.set_hexpand(True)
        self.entry.connect("search-changed", self._on_changed)
        self.entry.connect("activate", self._on_activate)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        header.set_margin_top(12)
        header.set_margin_bottom(8)
        header.set_margin_start(14)
        header.set_margin_end(14)
        header.append(self.entry)
        if kind == "posts":
            header.append(self._build_filters())
        self.append(header)

        self.status = Gtk.Label(xalign=0)
        self.status.add_css_class("os-status")
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.set_margin_start(16)
        self.status.set_margin_end(16)
        self.append(self.status)

        self.message = Gtk.Label(xalign=0)
        self.message.set_wrap(True)
        self.message.add_css_class("os-status")
        self.message.set_margin_top(4)
        self.message.set_margin_start(16)
        self.message.set_margin_end(16)
        self.message.set_visible(False)
        self.append(self.message)

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.listbox.set_valign(Gtk.Align.START)
        self.listbox.connect("row-activated", self._on_row_activated)

        self.load_more = Gtk.Button(label="Load more")
        self.load_more.set_halign(Gtk.Align.CENTER)
        self.load_more.set_margin_top(10)
        self.load_more.set_margin_bottom(18)
        self.load_more.set_visible(False)
        self.load_more.connect("clicked", self._on_load_more)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner.append(self.listbox)
        inner.append(self.load_more)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(860)
        clamp.set_child(inner)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(clamp)
        self.append(scroller)

    # -- searching ---------------------------------------------------------- #

    def refresh(self) -> None:
        if self.entry.get_text().strip() or (self.kind == "posts" and self._filters):
            self.search(reset=True)

    # -- filters ------------------------------------------------------------ #

    def _build_filters(self) -> Gtk.Widget:
        """The post filter bar: media type, sort order, service and date."""
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        bar.set_halign(Gtk.Align.START)
        self._add_filter(
            bar,
            "Type",
            ["Any type", "Photos", "Videos", "Audio", "Text"],
            ["", "photos", "videos", "audio", "text"],
            "type",
        )
        self._add_filter(
            bar,
            "Sort",
            ["Recent", "Oldest", "Most popular", "Most media"],
            ["recent", "oldest", "popular", "attachments"],
            "sort",
        )
        self._add_filter(
            bar,
            "Service",
            ["All services", "OnlyFans", "Fansly", "Patreon"],
            ["", "onlyfans", "fansly", "patreon"],
            "service",
        )
        self._add_filter(
            bar,
            "Date",
            ["Any time", "Past week", "Past month", "Past year"],
            ["", "week", "month", "year"],
            "date",
        )
        return bar

    def _add_filter(self, bar: Gtk.Box, label: str, labels: list[str], values: list[str], key: str) -> None:
        holder = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        caption = Gtk.Label(label=label)
        caption.add_css_class("os-meta")
        holder.append(caption)
        dropdown = Gtk.DropDown.new_from_strings(labels)
        dropdown.set_selected(0)
        dropdown.connect("notify::selected", self._on_filter_selected, key, values)
        holder.append(dropdown)
        bar.append(holder)

    def _on_filter_selected(self, dropdown: Gtk.DropDown, _param, key: str, values: list[str]) -> None:
        index = dropdown.get_selected()
        value = values[index] if 0 <= index < len(values) else ""
        if value:
            self._filters[key] = value
        else:
            self._filters.pop(key, None)
        if self._debounce:
            GLib.source_remove(self._debounce)
            self._debounce = 0
        self.search(reset=True)

    def _on_changed(self, _entry) -> None:
        if self._debounce:
            GLib.source_remove(self._debounce)
        self._debounce = GLib.timeout_add(350, self._debounce_expired)

    def _debounce_expired(self) -> bool:
        self._debounce = 0
        self.search(reset=True)
        return False

    def _on_activate(self, _entry) -> None:
        if self._debounce:
            GLib.source_remove(self._debounce)
            self._debounce = 0
        self.search(reset=True)

    def search(self, reset: bool) -> None:
        if self.tag:
            source = SOURCES.get(self.tag_source_id)
            sources = [source] if source is not None else []
            # The tag itself is the listing; the search box narrows within it.
            query = self.entry.get_text().strip()
        else:
            sources = self.window_ref.active_sources()
            query = self.entry.get_text().strip()

        if reset:
            self._gen += 1
            # Results on screen are about to be replaced, so indexing them
            # would only spend requests on rows the user cannot see.
            prefetcher.cancel_background()
            self._offset = 0
            self._tag_offset = 0
            self._exhausted.clear()
            self._count = 0
            self._total = None
            self._notes.clear()
            self._has_error = False
            self._approximate = False
            self._clear_rows()
            self.load_more.set_visible(False)
            self._set_message("")

        # The Posts tab can browse by filter alone, and a tag page lists the
        # whole tag; the other tabs need a query.
        if not query and not self.tag and not (self.kind == "posts" and self._filters):
            self._busy = False
            self._set_status("")
            return
        if not sources:
            self._busy = False
            self._set_status("")
            self._set_message("No sources enabled — choose one in the Sources tab.", error=True)
            return

        generation = self._gen
        self._busy = True
        if self.tag:
            self._set_status(f"Loading posts tagged #{self.tag_label}…")
        else:
            self._set_status("Searching " + ", ".join(source.label for source in sources) + "…")
        filters = dict(self._filters) if self.kind == "posts" else None
        threading.Thread(
            target=self._worker,
            args=(generation, query, self._offset, sources, set(self._exhausted), filters),
            daemon=True,
        ).start()

    def _worker(
        self,
        generation: int,
        query: str,
        offset: int,
        sources: list,
        exhausted: set[str],
        filters: dict[str, str] | None = None,
    ) -> None:
        more = False
        for source in sources:
            if generation != self._gen:
                return
            if source.id in exhausted:
                continue
            try:
                if self.tag:
                    if not hasattr(source, "tag_posts"):
                        GLib.idle_add(
                            self._note,
                            generation,
                            f"{source.label}: tag post lists are not supported.",
                            False,
                        )
                        continue
                    page = source.tag_posts(
                        self.tag, offset, PAGE_SIZE, filters=filters, query=query
                    )
                else:
                    page = source.search(
                        self.kind,
                        query,
                        offset,
                        PAGE_SIZE,
                        progress=self._progress_reporter(generation, source),
                        filters=filters,
                    )
            except Unsupported as exc:
                GLib.idle_add(self._note, generation, f"{source.label}: {exc}", False)
                continue
            except SourceError as exc:
                GLib.idle_add(self._note, generation, f"{source.label}: {exc}", True)
                continue
            except Exception as exc:  # pragma: no cover - defensive
                GLib.idle_add(self._note, generation, f"{source.label}: {exc}", True)
                continue
            if generation != self._gen:
                return
            GLib.idle_add(self._append, generation, source.label, page)
            if page.has_more:
                more = True
            else:
                GLib.idle_add(self._mark_exhausted, generation, source.id)
        GLib.idle_add(self._finish, generation, more)

    def _progress_reporter(self, generation: int, source):
        def report(read: int, expected: int) -> None:
            if generation != self._gen:
                return
            text = f"Downloading {source.label} creator list… {read / 1e6:.1f} MB"
            if expected:
                text += f" of {expected / 1e6:.1f} MB"
            GLib.idle_add(self._set_status, text)

        return report

    # -- rendering ---------------------------------------------------------- #

    def _append(self, generation: int, label: str, page) -> None:
        if generation != self._gen:
            return
        self._count += len(page.rows)
        if self.tag:
            span = getattr(page, "advance", None)
            self._tag_offset += span if span is not None else len(page.rows)
        if getattr(page, "total", None) is not None:
            try:
                self._total = int(page.total)
            except (TypeError, ValueError):
                self._total = None
        if getattr(page, "approximate", False):
            self._approximate = True
        for row in page.rows:
            self.listbox.append(self._make_row(label, row))
            self._row_data.append(row)
        # Scrape every result of the search into the local index, so profiles
        # and posts (with their media descriptors) open without another round
        # trip. The prefetcher deduplicates and throttles this work.
        prefetcher.enqueue_rows(page.rows, limit=len(page.rows))
        suffix = "…" if self._busy else ""
        noun = "post" if self.tag else "result"
        self._set_status(f"{self._count} {noun}{'s' if self._count != 1 else ''}{suffix}")

    def _finish(self, generation: int, more: bool) -> None:
        if generation != self._gen:
            return
        self._busy = False
        self.load_more.set_visible(more)
        self.status.set_tooltip_text(
            "Some results were scraped from the public site because the search API was "
            "unavailable; they may be incomplete or unordered."
            if self._approximate
            else None
        )
        if self._count == 0:
            if self._has_error:
                self._set_status(
                    "Could not load posts for this tag."
                    if self.tag
                    else "Search failed — see the message above."
                )
            elif self.tag:
                needle = self.entry.get_text().strip()
                if needle:
                    self._set_status(
                        f"No posts tagged #{self.tag_label} match “{needle}”."
                    )
                else:
                    self._set_status("No posts found for this tag.")
            else:
                self._set_status("No results.")
            return
        if self.tag:
            source = SOURCES.get(self.tag_source_id)
            labels = source.label if source is not None else ""
            if self._total is not None and self._total > self._count:
                status = (
                    f"{self._count} of {self._total} posts tagged #{self.tag_label}"
                )
            else:
                status = (
                    f"{self._count} post{'s' if self._count != 1 else ''} "
                    f"tagged #{self.tag_label}"
                )
            if labels:
                status += f" from {labels}"
        else:
            labels = ", ".join(source.label for source in self.window_ref.active_sources())
            status = f"{self._count} result{'s' if self._count != 1 else ''} from {labels}"
        if self._approximate:
            status += " · approximate — scraped results"
        self._set_status(status)

    def _mark_exhausted(self, generation: int, source_id: str) -> None:
        if generation == self._gen:
            self._exhausted.add(source_id)

    def _note(self, generation: int, text: str, error: bool) -> None:
        if generation != self._gen:
            return
        self._notes.append(text)
        self._has_error = self._has_error or error
        self.message.set_text("\n".join(self._notes))
        if self._has_error:
            self.message.add_css_class("os-error")
        self.message.set_visible(True)

    def _set_status(self, text: str) -> None:
        self.status.set_text(text)

    def _set_message(self, text: str, error: bool = False) -> None:
        self.message.set_text(text)
        self.message.set_visible(bool(text))
        if error:
            self.message.add_css_class("os-error")
        else:
            self.message.remove_css_class("os-error")

    def _make_row(self, label: str, row) -> Gtk.ListBoxRow:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(14)
        box.set_margin_end(14)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label=row.title, xalign=0)
        title.set_hexpand(True)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.add_css_class("os-title")
        top.append(title)

        badge = Gtk.Label(label=label.upper(), xalign=1)
        badge.add_css_class("os-badge")
        top.append(badge)

        if row.url:
            link = Gtk.Button.new_from_icon_name("adw-external-link-symbolic")
            link.set_valign(Gtk.Align.CENTER)
            link.add_css_class("flat")
            link.set_tooltip_text(row.url)
            link.connect("clicked", self._on_open_url, row.url)
            top.append(link)
        box.append(top)

        if row.subtitle:
            subtitle = Gtk.Label(label=row.subtitle, xalign=0)
            subtitle.set_wrap(True)
            subtitle.set_lines(2)
            subtitle.set_ellipsize(Pango.EllipsizeMode.END)
            subtitle.add_css_class("os-sub")
            box.append(subtitle)

        if row.meta:
            meta = Gtk.Label(label=row.meta, xalign=0)
            meta.set_ellipsize(Pango.EllipsizeMode.END)
            meta.add_css_class("os-meta")
            box.append(meta)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        content.append(box)
        box.set_hexpand(True)
        if row.media:
            content.prepend(self._make_thumb(row))

        list_row = Gtk.ListBoxRow()
        list_row.set_child(content)
        list_row.add_css_class("os-row")
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda _c, _x, _y, r=row: prefetcher.enqueue_row(r))
        list_row.add_controller(motion)
        if row.post_id or row.creator_id or row.tag or row.media or row.url:
            list_row.set_activatable(True)
        if row.tag:
            list_row.set_tooltip_text(f"Show all posts tagged #{row.tag}")
        elif row.post_id:
            list_row.set_tooltip_text("Open this post in the app")
        elif row.creator_id:
            list_row.set_tooltip_text("Open this creator's profile in the app")
        elif row.media:
            count = len(row.media)
            list_row.set_tooltip_text(
                f"{count} attachment{'s' if count != 1 else ''} — click to view"
            )
        elif row.url:
            list_row.set_tooltip_text(row.url)
        return list_row

    def _make_thumb(self, row) -> Gtk.Widget:
        picture = Gtk.Picture()
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_size_request(THUMB_WIDTH, THUMB_HEIGHT)
        picture.set_can_shrink(True)
        picture.set_overflow(Gtk.Overflow.HIDDEN)
        picture.add_css_class("os-thumb")

        overlay = Gtk.Overlay()
        overlay.set_child(picture)
        overlay.set_size_request(THUMB_WIDTH, THUMB_HEIGHT)
        overlay.set_valign(Gtk.Align.CENTER)

        first = next((item for item in row.media if item.thumb), None)
        primary = next((item for item in row.media if item.can_view), row.media[0])
        extra = len(row.media) - 1
        badge = Gtk.Label(label=primary.badge if not extra else f"{primary.badge} +{extra}")
        badge.add_css_class("os-thumb-badge")
        badge.set_halign(Gtk.Align.START)
        badge.set_valign(Gtk.Align.END)
        badge.set_margin_start(5)
        badge.set_margin_bottom(5)
        overlay.add_overlay(badge)

        if first is not None and first.thumb:
            media_loader.load_texture(first.thumb, lambda texture, _error: _paint(picture, texture))
        return overlay

    def _clear_rows(self) -> None:
        child = self.listbox.get_first_child()
        while child is not None:
            self.listbox.remove(child)
            child = self.listbox.get_first_child()
        self._row_data.clear()

    # -- interaction -------------------------------------------------------- #

    def _on_open_url(self, _button, url: str) -> None:
        Gio.AppInfo.launch_default_for_uri(url, None)

    def _on_row_activated(self, _listbox, list_row) -> None:
        index = list_row.get_index()
        if not 0 <= index < len(self._row_data):
            return
        row = self._row_data[index]
        if row.tag:
            TagWindow(
                self.window_ref,
                row.source,
                row.tag,
                row.title,
            ).present()
        elif row.post_id:
            DetailWindow(
                self.window_ref,
                row.source,
                row.service,
                row.creator_id,
                row.post_id,
                row.title,
                row.creator_name,
            ).present()
        elif row.creator_id:
            DetailWindow(
                self.window_ref,
                row.source,
                row.service,
                row.creator_id,
                None,
                row.title,
                row.title,
            ).present()
        elif row.media:
            MediaViewer(self.window_ref, row.media, row.title, row.url).present()
        elif row.url:
            Gio.AppInfo.launch_default_for_uri(row.url, None)

    def _on_load_more(self, _button) -> None:
        if self._busy:
            return
        if self.tag:
            # A tag page has exactly one source; advance by the raw page spans
            # already consumed so local filters cannot duplicate or skip rows.
            self._offset = self._tag_offset
        else:
            self._offset += PAGE_SIZE
        self.search(reset=False)

    def stop(self) -> None:
        """Invalidate in-flight work (used when the window goes away)."""
        self._gen += 1
        if self._debounce:
            GLib.source_remove(self._debounce)
            self._debounce = 0


def _paint(picture: Gtk.Picture, texture) -> None:
    if texture is not None:
        picture.set_paintable(texture)


class TagWindow(Adw.Window):
    """Every post carrying one tag, paged through the source API."""

    def __init__(self, parent: Gtk.Window, source_id: str, tag: str, label: str = ""):
        label = label or tag
        super().__init__(transient_for=parent, title=f"#{label}")
        self.set_default_size(940, 800)
        self.page = ResultPage(
            self,
            "posts",
            "Search this tag…",
            tag=tag,
            source_id=source_id,
            tag_label=label,
        )

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title=f"#{label}", subtitle=f"posts tagged {label}")
        )
        source = SOURCES.get(source_id)
        if source is not None and source_id == "onlyhaven":
            url = f"{source.site}/posts?ptag={urllib.parse.quote(tag)}"
            link = Gtk.Button.new_from_icon_name("adw-external-link-symbolic")
            link.set_tooltip_text(url)
            link.connect(
                "clicked", lambda _button, uri=url: Gio.AppInfo.launch_default_for_uri(uri, None)
            )
            header.pack_end(link)
        toolbar.add_top_bar(header)
        toolbar.set_content(self.page)
        self.set_content(toolbar)
        self.connect("close-request", self._on_close)
        self.page.search(reset=True)

    def _on_close(self, _window) -> bool:
        self.page.stop()
        return False


class SourcesPage(Adw.PreferencesPage):
    def __init__(self, window: "MainWindow", settings: dict):
        super().__init__()
        self.window_ref = window

        group = Adw.PreferencesGroup()
        group.set_title("Sources")
        group.set_description("OnlySearch searches the catalogues you enable here.")
        for source_id in SOURCE_ORDER:
            source = SOURCES[source_id]
            row = Adw.SwitchRow(title=source.label, subtitle=source.describe())
            row.set_active(bool(settings["sources"].get(source_id)))
            row.connect("notify::active", self._on_toggle, source_id)
            group.add(row)
        self.add(group)

        support = Adw.PreferencesGroup()
        support.set_title("What each source supports")
        for source_id in SOURCE_ORDER:
            source = SOURCES[source_id]
            kinds = ["Creators", "Posts", "Tags"]
            available = [kind for kind in kinds if kind.lower() in source.supports]
            missing = [kind for kind in kinds if kind.lower() not in source.supports]
            subtitle = " · ".join(available)
            if missing:
                subtitle += " — no " + ", ".join(k.lower() for k in missing) + " search"
            row = Adw.ActionRow(title=source.label, subtitle=subtitle)
            row.set_sensitive(False)
            support.add(row)
        self.add(support)

        index = Adw.PreferencesGroup()
        index.set_title("Index")
        index.set_description(
            "Every search scrapes its results into a local index, so profiles and posts "
            "open instantly — including media playback."
        )
        self.index_switch = Adw.SwitchRow(
            title="Index search results automatically",
            subtitle="Fetch each result's full profile or post in the background as it appears.",
        )
        self.index_switch.set_active(bool(settings.get("prefetch", True)))
        self.index_switch.connect("notify::active", self._on_prefetch_toggle)
        index.add(self.index_switch)
        self.index_rate = Adw.SpinRow.new_with_range(MIN_RATE, MAX_RATE, 0.5)
        self.index_rate.set_title("Background requests per second")
        self.index_rate.set_subtitle(
            "Lower this if a catalogue starts refusing requests. Opening a profile or "
            "post is never throttled by it."
        )
        self.index_rate.set_digits(1)
        self.index_rate.set_value(clamp_rate(settings.get("prefetch_rate", DEFAULT_RATE)))
        self.index_rate.set_sensitive(self.index_switch.get_active())
        self.index_rate.connect("notify::value", self._on_rate_changed)
        index.add(self.index_rate)
        self.index_row = Adw.ActionRow(title="Indexed items")
        clear_button = Gtk.Button(label="Clear")
        clear_button.set_valign(Gtk.Align.CENTER)
        clear_button.add_css_class("destructive-action")
        clear_button.connect("clicked", self._on_clear_index)
        self.index_row.add_suffix(clear_button)
        index.add(self.index_row)
        self.add(index)
        self._refresh_index_row()

        notes = Adw.PreferencesGroup()
        notes.set_title("Notes")
        cache_row = Adw.ActionRow(
            title="Pawchive creator list",
            subtitle="Downloaded once from pawchive.pw (about 16 MB) and cached for 7 days.",
        )
        notes.add(cache_row)
        content_row = Adw.ActionRow(
            title="Content notice",
            subtitle="Both catalogues are adult archives of creator content. OnlySearch indexes "
            "metadata only, and downloads media only for playback.",
        )
        notes.add(content_row)
        self.add(notes)

    def _refresh_index_row(self) -> None:
        entries, size = STORE.stats()
        self.index_row.set_subtitle(
            f"{entries} item{'s' if entries != 1 else ''} · {size / 1e6:.1f} MB on disk"
        )

    def _on_prefetch_toggle(self, row: Adw.SwitchRow, _param) -> None:
        enabled = row.get_active()
        self.window_ref.settings["prefetch"] = enabled
        config.save(self.window_ref.settings)
        prefetcher.set_enabled(enabled)
        self.index_rate.set_sensitive(enabled)

    def _on_rate_changed(self, row: Adw.SpinRow, _param) -> None:
        rate = clamp_rate(row.get_value())
        self.window_ref.settings["prefetch_rate"] = rate
        config.save(self.window_ref.settings)
        prefetcher.set_rate(rate)

    def _on_clear_index(self, _button) -> None:
        STORE.clear()
        self._refresh_index_row()

    def _on_toggle(self, row: Adw.SwitchRow, _param, source_id: str) -> None:
        self.window_ref.settings["sources"][source_id] = row.get_active()
        config.save(self.window_ref.settings)
        self.window_ref.on_sources_changed()


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, settings: dict):
        super().__init__(application=app, title="OnlySearch")
        self.settings = settings
        self.set_default_size(980, 720)
        prefetcher.set_enabled(bool(settings.get("prefetch", True)))
        prefetcher.set_rate(clamp_rate(settings.get("prefetch_rate", DEFAULT_RATE)))

        self.view_stack = Adw.ViewStack()
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self.switcher_title = Adw.ViewSwitcherTitle(stack=self.view_stack)
        header.set_title_widget(self.switcher_title)
        toolbar.add_top_bar(header)

        self.result_pages: list[ResultPage] = []
        for kind, title, icon, placeholder in (
            ("creators", "Creators", "system-users-symbolic", "Search creators…"),
            ("posts", "Posts", "text-x-generic-symbolic", "Search posts…"),
            ("tags", "Tags", "onlysearch-tag-symbolic", "Search tags…"),
        ):
            page = ResultPage(self, kind, placeholder)
            view_page = self.view_stack.add_titled(page, kind, title)
            view_page.set_icon_name(icon)
            self.result_pages.append(page)

        sources_page = SourcesPage(self, settings)
        view_page = self.view_stack.add_titled(sources_page, "sources", "Sources")
        view_page.set_icon_name("preferences-system-symbolic")

        switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        self.switcher_title.connect(
            "notify::title-visible",
            lambda widget, _param: switcher_bar.set_reveal(widget.get_title_visible()),
        )
        toolbar.add_bottom_bar(switcher_bar)
        toolbar.set_content(self.view_stack)
        self.set_content(toolbar)

        self.connect("close-request", self._on_close)

    def active_sources(self) -> list:
        enabled = self.settings.get("sources", {})
        return [SOURCES[source_id] for source_id in SOURCE_ORDER if enabled.get(source_id)]

    def on_sources_changed(self) -> None:
        for page in self.result_pages:
            page.refresh()

    def _on_close(self, _window) -> bool:
        for page in self.result_pages:
            page.stop()
        return False


class OnlySearchApp(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="io.github.onlysearch.OnlySearch",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )

    def do_startup(self):
        Adw.Application.do_startup(self)
        # libadwaita ignores gtk-application-prefer-dark-theme, and XFCE sets
        # no portal color-scheme, so ask for dark explicitly (an explicit
        # "prefer light" from the system still wins).
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.PREFER_DARK)
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_shutdown(self):
        prefetcher.shutdown()
        # Media is cached only for the lifetime of a session; reclaim the disk
        # (thumbnails and downloaded videos/audio) when the app closes.
        config.clear_media_cache()
        Adw.Application.do_shutdown(self)

    def do_activate(self):
        window = self.props.active_window
        if window is None:
            window = MainWindow(self, config.load())
        window.present()


def main(argv: list[str] | None = None) -> int:
    return OnlySearchApp().run(argv if argv is not None else sys.argv)
