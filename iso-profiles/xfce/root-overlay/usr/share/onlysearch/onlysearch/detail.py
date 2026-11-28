"""In-app creator profiles and post pages.

The search tabs only show summaries. This module opens a navigation stack with
a full creator profile (stats, tags, links, announcements, similar creators and
the creator's posts) and a full post page (content, media grid, comments,
revisions count and previous/next navigation).
"""

from __future__ import annotations

import re
import threading
from datetime import datetime, timezone
from html.parser import HTMLParser

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .media import loader as media_loader  # noqa: E402
from .prefetch import prefetcher  # noqa: E402
from .sources import SOURCES, PostDetail, Profile, SourceError  # noqa: E402
from .viewer import MediaViewer  # noqa: E402

_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"']+")
_SAFE_SCHEMES = ("http://", "https://", "mailto:")
_LINK_TAGS = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "s": "s"}


_CLOSERS = {")": "(", "]": "[", "}": "{"}


def _trim_url(raw: str) -> str:
    """Drop sentence punctuation and unbalanced closing brackets from a URL."""
    url = raw.rstrip(".,;:!?\"'")
    while url and url[-1] in _CLOSERS and url.count(url[-1]) > url.count(_CLOSERS[url[-1]]):
        url = url[:-1].rstrip(".,;:!?\"'")
    return url


def _linkify(text: str) -> str:
    """Escape ``text`` and turn bare URLs into Pango links."""
    pieces: list[str] = []
    last = 0
    for match in _URL_RE.finditer(text):
        raw = match.group(0)
        url = _trim_url(raw)
        pieces.append(GLib.markup_escape_text(text[last:match.start()]))
        href = url if url.startswith(("http://", "https://")) else "https://" + url
        pieces.append(
            f'<a href="{GLib.markup_escape_text(href)}">{GLib.markup_escape_text(url)}</a>'
        )
        pieces.append(GLib.markup_escape_text(raw[len(url):]))
        last = match.start() + len(raw)
    pieces.append(GLib.markup_escape_text(text[last:]))
    return "".join(pieces)


class _ContentMarkup(HTMLParser):
    """Turn post HTML into the small subset of Pango markup GtkLabel accepts.

    Anchors become real links, paragraphs and line breaks become newlines,
    basic emphasis is preserved and every other tag is dropped. Bare URLs in
    the text are linkified as well.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._href: str | None = None

    def _break(self) -> None:
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a":
            href = (values.get("href") or "").strip()
            if href.startswith(_SAFE_SCHEMES):
                self.parts.append(f'<a href="{GLib.markup_escape_text(href)}">')
                self._href = href
            else:
                self._href = None
        elif tag == "br":
            self._break()
        elif tag in {"p", "div", "li"}:
            self._break()
        elif tag in _LINK_TAGS:
            self.parts.append(f"<{_LINK_TAGS[tag]}>")

    def handle_endtag(self, tag):
        if tag == "a":
            if self._href is not None:
                self.parts.append("</a>")
            self._href = None
        elif tag in {"p", "div", "li"}:
            self._break()
        elif tag in _LINK_TAGS:
            self.parts.append(f"</{_LINK_TAGS[tag]}>")

    def handle_data(self, data):
        if self._href is not None:
            self.parts.append(GLib.markup_escape_text(data))
        else:
            self.parts.append(_linkify(data))


def _content_markup(text: str, content_html: str = "") -> str:
    """Markup for a post body, preferring the HTML when it carries anchors."""
    if content_html:
        parser = _ContentMarkup()
        try:
            parser.feed(content_html)
            parser.close()
        except Exception:  # pragma: no cover - malformed HTML must not break the page
            parser.parts = []
        markup = "".join(parser.parts)
        if "<a " in markup:
            return re.sub(r"\n{3,}", "\n\n", markup).strip()
    return _linkify(text.strip())


def _open_link(_label, uri: str) -> bool:
    if uri.startswith(_SAFE_SCHEMES):
        Gio.AppInfo.launch_default_for_uri(uri, None)
    return True


def _date(seconds: float | None, with_time: bool = False) -> str:
    if not seconds:
        return ""
    try:
        stamp = datetime.fromtimestamp(seconds, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return ""
    return stamp.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def _count(value: int, noun: str) -> str:
    return f"{value:,} {noun}{'' if value == 1 else 's'}"


def _clear(box: Gtk.Box) -> None:
    child = box.get_first_child()
    while child is not None:
        box.remove(child)
        child = box.get_first_child()


def _pill(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class("os-pill")
    return label


def _external_button(url: str | None, label: str = "Open in browser") -> Gtk.Button:
    button = Gtk.Button(label=label)
    button.set_sensitive(bool(url))
    if url:
        button.connect("clicked", lambda _b: Gio.AppInfo.launch_default_for_uri(url, None))
    return button


def _flow_child(widget: Gtk.Widget) -> Gtk.FlowBoxChild:
    child = Gtk.FlowBoxChild()
    child.set_child(widget)
    return child


class DetailWindow(Adw.Window):
    """A small navigation stack for creator profiles and post pages."""

    def __init__(
        self,
        parent: Gtk.Window,
        source_id: str,
        service: str,
        creator_id: str,
        post_id: str | None = None,
        title: str = "",
        creator_name: str = "",
    ) -> None:
        super().__init__(transient_for=parent, title=title or "Details")
        self.set_default_size(1040, 820)
        self.nav = Adw.NavigationView()
        self.set_content(self.nav)
        if post_id:
            self.open_post(source_id, service, creator_id, post_id, creator_name)
        else:
            self.open_creator(source_id, service, creator_id, creator_name)

    def open_creator(self, source_id: str, service: str, creator_id: str, name: str = "") -> None:
        self.nav.push(CreatorPage(self, source_id, service, creator_id, name))

    def open_post(
        self,
        source_id: str,
        service: str,
        creator_id: str,
        post_id: str,
        creator_name: str = "",
    ) -> None:
        self.nav.push(PostPage(self, source_id, service, creator_id, post_id, creator_name))

    def open_dm(
        self,
        source_id: str,
        service: str,
        creator_id: str,
        dm_id: str,
        creator_name: str = "",
    ) -> None:
        self.nav.push(DmPage(self, source_id, service, creator_id, dm_id, creator_name))


class _LoadingPage(Adw.NavigationPage):
    """Shared scaffolding: toolbar, scroller, clamp and a loading state."""

    def __init__(self, title: str, subtitle: str = "") -> None:
        super().__init__(title=title or "Details")
        self.toolbar = Adw.ToolbarView()
        self.header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title=title or "Details", subtitle=subtitle)
        self.header.set_title_widget(self.title_widget)
        self.toolbar.add_top_bar(self.header)

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_vexpand(True)
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.clamp = Adw.Clamp()
        self.clamp.set_maximum_size(920)
        self.clamp.set_tightening_threshold(700)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.body.set_margin_top(18)
        self.body.set_margin_bottom(28)
        self.body.set_margin_start(18)
        self.body.set_margin_end(18)
        self.clamp.set_child(self.body)
        self.scroller.set_child(self.clamp)
        self.toolbar.set_content(self.scroller)
        self.set_child(self.toolbar)
        self._show_loading()

    def _show_loading(self, text: str = "Loading…") -> None:
        _clear(self.body)
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        holder.set_valign(Gtk.Align.CENTER)
        holder.set_halign(Gtk.Align.CENTER)
        holder.set_margin_top(80)
        spinner = Gtk.Spinner()
        spinner.set_size_request(42, 42)
        spinner.start()
        holder.append(spinner)
        label = Gtk.Label(label=text)
        label.add_css_class("dim-label")
        holder.append(label)
        self.body.append(holder)

    def _show_error(self, message: str, retry) -> None:
        _clear(self.body)
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        holder.set_valign(Gtk.Align.CENTER)
        holder.set_halign(Gtk.Align.CENTER)
        holder.set_margin_top(80)
        icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        icon.set_pixel_size(48)
        holder.append(icon)
        label = Gtk.Label(label=message, wrap=True)
        label.set_justify(Gtk.Justification.CENTER)
        label.set_max_width_chars(60)
        holder.append(label)
        button = Gtk.Button(label="Try again")
        button.set_halign(Gtk.Align.CENTER)
        button.connect("clicked", lambda _b: (self._show_loading(), retry()))
        holder.append(button)
        self.body.append(holder)


class CreatorPage(_LoadingPage):
    def __init__(
        self,
        window: DetailWindow,
        source_id: str,
        service: str,
        creator_id: str,
        name: str = "",
    ) -> None:
        super().__init__(name or "Creator", f"{service} · {creator_id}")
        self.window_ref = window
        self.source_id = source_id
        self.service = service
        self.creator_id = creator_id
        self._name = name
        self._profile: Profile | None = None
        self._offset = 0
        self._busy = False
        self._posts_box: Gtk.Box | None = None
        self._load_more_button: Gtk.Button | None = None
        self._posts_count = 0
        self._posts_heading: Gtk.Label | None = None
        self._posts_message: Gtk.Label | None = None
        # Filters for the post list: type, sort, tag and date (plus duration on
        # OnlyHaven), and a free-text query narrowed within the creator.
        self._post_filters: dict[str, str] = {}
        self._post_query = ""
        self._posts_debounce = 0
        self._post_search: Gtk.SearchEntry | None = None
        self._posts_gen = 0
        # DMs: OnlyHaven exposes them; loaded lazily the first time the tab is
        # opened so a profile visit does not cost an extra request.
        self._list_stack: Adw.ViewStack | None = None
        self._dms_page: Gtk.Box | None = None
        self._dms_box: Gtk.Box | None = None
        self._dms_message: Gtk.Label | None = None
        self._dms_heading: Gtk.Label | None = None
        self._dms_load_more: Gtk.Button | None = None
        self._dms_offset = 0
        self._dms_busy = False
        self._dms_loaded = False
        self._dms_gen = 0
        # DMs are searched server-side; the term is debounced like post search.
        self._dm_query = ""
        self._dm_debounce = 0
        self._dm_search: Gtk.SearchEntry | None = None

        # Profile details and the similar-creator list each get their own tab.
        self._profile_body = self.body
        self._similar_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self._similar_body.set_margin_top(18)
        self._similar_body.set_margin_bottom(28)
        self._similar_body.set_margin_start(18)
        self._similar_body.set_margin_end(18)

        similar_scroller = Gtk.ScrolledWindow()
        similar_scroller.set_vexpand(True)
        similar_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        similar_clamp = Adw.Clamp()
        similar_clamp.set_maximum_size(920)
        similar_clamp.set_tightening_threshold(700)
        similar_clamp.set_child(self._similar_body)
        similar_scroller.set_child(similar_clamp)

        # The base class already handed the profile scroller to the toolbar.
        # Clear that content to detach it cleanly: plain unparent() leaves
        # Adw.ToolbarView tracking the widget, which later breaks snapshotting
        # (gtk_widget_snapshot_child parent assertions).
        self.toolbar.set_content(None)

        self.view_stack = Adw.ViewStack()
        # Titles alone leave Adw.ViewSwitcherButton's icon unset, and GTK then
        # draws its image-missing fallback (a red no-entry glyph) in both tabs.
        self.view_stack.add_titled_with_icon(
            self.scroller, "profile", "Profile", "avatar-default-symbolic"
        )
        self.view_stack.add_titled_with_icon(
            similar_scroller, "similar", "Similar creators", "system-users-symbolic"
        )
        self.toolbar.set_content(self.view_stack)
        self.switcher = Adw.ViewSwitcher(stack=self.view_stack)
        self.switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        self.switcher.set_visible(False)
        self.header.pack_end(self.switcher)
        GLib.idle_add(self._load)

    # -- loading states ----------------------------------------------------- #

    def _show_loading(self, text: str = "Loading…") -> None:
        super()._show_loading(text)
        if getattr(self, "_similar_body", None) is not None:
            _clear(self._similar_body)
            self._similar_body.append(self._placeholder(text))

    def _show_error(self, message: str, retry) -> None:
        super()._show_error(message, retry)
        if getattr(self, "_similar_body", None) is not None:
            _clear(self._similar_body)
            self._similar_body.append(self._placeholder("Could not load similar creators."))

    def _placeholder(self, text: str) -> Gtk.Widget:
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        holder.set_valign(Gtk.Align.CENTER)
        holder.set_halign(Gtk.Align.CENTER)
        holder.set_margin_top(80)
        label = Gtk.Label(label=text)
        label.add_css_class("dim-label")
        holder.append(label)
        return holder

    # -- loading ------------------------------------------------------------ #

    def _load(self) -> bool:
        self._show_loading("Loading profile…")
        prefetcher.request_profile(
            self.source_id, self.service, self.creator_id, self._on_profile
        )
        return False

    def _on_profile(self, profile, error: str | None) -> None:
        if error or profile is None:
            self._show_error(error or "Could not load this profile.", self._load)
            return
        self._fill(profile)

    def _fill(self, profile: Profile) -> None:
        self._profile = profile
        creator = profile.creator
        self._name = creator.label
        self.title_widget.set_title(creator.label)
        self.title_widget.set_subtitle(
            f"@{creator.name} · {creator.service}" if creator.name else creator.service
        )
        self.header.pack_end(_external_button(creator.url, "Open in browser"))
        _clear(self._profile_body)
        _clear(self._similar_body)
        self.switcher.set_visible(True)

        if creator.banner:
            banner = Gtk.Picture()
            banner.set_content_fit(Gtk.ContentFit.COVER)
            banner.set_can_shrink(True)
            banner.set_size_request(-1, 160)
            banner.set_overflow(Gtk.Overflow.HIDDEN)
            banner.add_css_class("os-banner")
            media_loader.load_texture(
                creator.banner,
                lambda texture, _err: banner.set_paintable(texture) if texture else None,
            )
            self.body.append(banner)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        avatar = Adw.Avatar.new(88, creator.label, True)
        if creator.avatar:
            media_loader.load_texture(
                creator.avatar,
                lambda texture, _err: avatar.set_custom_image(texture) if texture else None,
            )
        head.append(avatar)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        info.set_hexpand(True)
        name = Gtk.Label(label=creator.label, xalign=0)
        name.set_wrap(True)
        name.add_css_class("title-1")
        info.append(name)
        handle = Gtk.Label(label=f"@{creator.name} · {creator.service}", xalign=0)
        handle.add_css_class("dim-label")
        info.append(handle)

        stats = []
        if creator.posts:
            stats.append(_count(creator.posts, "post"))
        if creator.videos:
            stats.append(_count(creator.videos, "video"))
        if creator.images:
            stats.append(_count(creator.images, "image"))
        if creator.dms:
            stats.append(_count(creator.dms, "DM"))
        if creator.bookmarks:
            stats.append(_count(creator.bookmarks, "bookmark"))
        if creator.updated:
            stats.append(f"updated {_date(creator.updated)}")
        if stats:
            label = Gtk.Label(label=" · ".join(stats), xalign=0)
            label.set_wrap(True)
            label.add_css_class("os-meta")
            info.append(label)
        if profile.fancards:
            cards = Gtk.Label(label=_count(profile.fancards, "fancard"), xalign=0)
            cards.add_css_class("os-meta")
            info.append(cards)
        head.append(info)
        self.body.append(head)

        tags = profile.tags or creator.tags
        if tags:
            self.body.append(self._section_label("Tags"))
            flow = self._flow()
            for label, _score in tags[:30]:
                flow.append(_flow_child(_pill(label)))
            self.body.append(flow)

        if profile.links:
            self.body.append(self._section_label("Links"))
            links = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            for label, url in profile.links:
                button = Gtk.Button(label=label or url)
                button.set_halign(Gtk.Align.START)
                button.add_css_class("flat")
                button.set_tooltip_text(url)
                button.connect("clicked", lambda _b, target=url: Gio.AppInfo.launch_default_for_uri(target, None))
                links.append(button)
            self.body.append(links)

        if profile.announcements:
            self.body.append(self._section_label("Announcements"))
            for text in profile.announcements[:5]:
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                card.add_css_class("os-card")
                label = Gtk.Label(label=text, xalign=0)
                label.set_wrap(True)
                label.set_selectable(True)
                card.append(label)
                self.body.append(card)

        self._fill_similar(profile)

        # Posts and DMs share the profile tab as sub-tabs; the switcher only
        # appears when the source can supply DMs.
        self._posts_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._posts_heading = self._section_label(self._posts_heading_text(profile.total))
        self._posts_page.append(self._posts_heading)
        self._posts_page.append(self._build_post_filters(profile))

        self._posts_message = Gtk.Label(xalign=0)
        self._posts_message.set_wrap(True)
        self._posts_message.add_css_class("os-status")
        self._posts_message.set_visible(False)
        self._posts_page.append(self._posts_message)

        self._posts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._posts_box.add_css_class("os-card-list")
        self._posts_count = 0
        for row in profile.posts:
            self._append_post(row)
        self._posts_page.append(self._posts_box)

        self._load_more_button = Gtk.Button(label="Load more posts")
        self._load_more_button.set_halign(Gtk.Align.CENTER)
        self._load_more_button.set_margin_top(10)
        self._load_more_button.connect("clicked", self._on_load_more)
        self._load_more_button.set_visible(profile.has_more)
        self._posts_page.append(self._load_more_button)
        self._offset = len(profile.posts)

        self._dms_gen += 1
        self._dms_offset = 0
        self._dms_busy = False
        self._dms_loaded = False
        self._list_stack = Adw.ViewStack()
        self._list_stack.set_hhomogeneous(False)
        self._list_stack.set_vhomogeneous(False)
        self._list_stack.add_titled_with_icon(
            self._posts_page, "posts", "Posts", "text-x-generic-symbolic"
        )
        if self.source_id == "onlyhaven":
            self._build_dms_page(creator)
            self._list_stack.add_titled_with_icon(
                self._dms_page, "dms", "DMs", "mail-unread-symbolic"
            )
            list_switcher = Adw.ViewSwitcher(stack=self._list_stack)
            list_switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
            list_switcher.set_halign(Gtk.Align.START)
            list_switcher.set_margin_top(10)
            list_switcher.set_margin_bottom(6)
            self._profile_body.append(list_switcher)
            self._list_stack.connect("notify::visible-child-name", self._on_list_tab_changed)
        self._profile_body.append(self._list_stack)

    def _fill_similar(self, profile: Profile) -> None:
        similar = profile.similar[:24]
        if not similar:
            self._similar_body.append(
                self._placeholder("No similar creators found for this creator.")
            )
            return
        heading = Gtk.Label(label=_count(len(similar), "similar creator"), xalign=0)
        heading.add_css_class("title-4")
        self._similar_body.append(heading)
        hint = Gtk.Label(
            label="Based on shared tags, mentions and co-bookmarks.",
            xalign=0,
        )
        hint.add_css_class("os-meta")
        self._similar_body.append(hint)
        flow = self._flow()
        for creator_ref in similar:
            button = Gtk.Button(label=creator_ref.label)
            button.add_css_class("os-pill-button")
            button.set_tooltip_text(f"{creator_ref.service} · {creator_ref.posts} posts")
            button.connect(
                "clicked",
                lambda _b, ref=creator_ref: self.window_ref.open_creator(
                    ref.source, ref.service, ref.creator_id, ref.label
                ),
            )
            flow.append(_flow_child(button))
        self._similar_body.append(flow)

    # -- post filters ------------------------------------------------------- #

    def _posts_heading_text(self, total: int | None) -> str:
        return "Posts" + (f" · {_count(int(total), 'post')}" if total else "")

    def _build_post_filters(self, profile: Profile) -> Gtk.Widget:
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        search = Gtk.SearchEntry()
        search.set_placeholder_text("Search this creator's posts…")
        search.set_max_width_chars(40)
        search.set_hexpand(True)
        search.set_halign(Gtk.Align.START)
        search.connect("search-changed", self._on_post_search_changed)
        self._post_search = search
        wrapper.append(search)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        bar.set_halign(Gtk.Align.START)
        self._add_post_filter(
            bar,
            "Type",
            ["Any type", "Photos", "Videos", "Audio", "Text"],
            ["", "photos", "videos", "audio", "text"],
            "type",
        )
        self._add_post_filter(
            bar,
            "Sort",
            ["Recent", "Oldest", "Most popular", "Most media"],
            ["recent", "oldest", "popular", "attachments"],
            "sort",
        )
        tag_labels = ["Any tag"] + [label for _slug, label in profile.tag_filters]
        tag_slugs = [""] + [slug for slug, _label in profile.tag_filters]
        self._add_post_filter(bar, "Tag", tag_labels, tag_slugs, "tag")
        self._add_post_filter(
            bar,
            "Date",
            ["Any time", "Past week", "Past month", "Past year"],
            ["", "week", "month", "year"],
            "date",
        )
        # Only OnlyHaven exposes video lengths; Pawchive posts carry none, so
        # the control would only ever hide every row there.
        if self.source_id == "onlyhaven":
            self._add_post_filter(
                bar,
                "Duration",
                ["Any length", "≥ 1 min", "≥ 5 min", "≥ 10 min", "≥ 30 min"],
                ["", "60", "300", "600", "1800"],
                "duration",
            )
        wrapper.append(bar)
        return wrapper

    def _add_post_filter(
        self,
        bar: Gtk.Box,
        label: str,
        labels: list[str],
        values: list[str],
        key: str,
    ) -> None:
        holder = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        caption = Gtk.Label(label=label)
        caption.add_css_class("os-meta")
        holder.append(caption)
        dropdown = Gtk.DropDown.new_from_strings(labels)
        dropdown.set_selected(0)
        dropdown.connect("notify::selected", self._on_post_filter_selected, key, values)
        holder.append(dropdown)
        bar.append(holder)

    def _on_post_filter_selected(
        self,
        dropdown: Gtk.DropDown,
        _param,
        key: str,
        values: list[str],
    ) -> None:
        index = dropdown.get_selected()
        value = values[index] if 0 <= index < len(values) else ""
        if value:
            self._post_filters[key] = value
        else:
            self._post_filters.pop(key, None)
        self._reload_posts()

    def _on_post_search_changed(self, _entry) -> None:
        if self._posts_debounce:
            GLib.source_remove(self._posts_debounce)
        self._posts_debounce = GLib.timeout_add(350, self._apply_post_search)

    def _apply_post_search(self) -> bool:
        self._posts_debounce = 0
        query = self._post_search.get_text().strip() if self._post_search else ""
        if query == self._post_query:
            return False
        self._post_query = query
        self._reload_posts()
        return False

    def _set_posts_message(self, text: str, error: bool = False) -> None:
        if self._posts_message is None:
            return
        self._posts_message.set_text(text)
        self._posts_message.set_visible(bool(text))
        if error:
            self._posts_message.add_css_class("os-error")
        else:
            self._posts_message.remove_css_class("os-error")

    def _reload_posts(self) -> None:
        """Refetch the post list from offset 0 with the current filters."""
        if self._profile is None:
            return
        source = SOURCES.get(self.source_id)
        if source is None:
            return
        self._posts_gen += 1
        generation = self._posts_gen
        self._busy = True
        self._offset = 0
        if self._load_more_button is not None:
            self._load_more_button.set_visible(False)
        self._set_posts_message("Loading posts…")
        filters = dict(self._post_filters)

        def work() -> None:
            try:
                page = source.creator_posts(
                    self.service,
                    self.creator_id,
                    offset=0,
                    query=self._post_query,
                    filters=filters,
                )
            except SourceError as exc:
                GLib.idle_add(self._posts_reload_failed, generation, str(exc))
                return
            except Exception as exc:  # pragma: no cover - defensive
                GLib.idle_add(self._posts_reload_failed, generation, str(exc))
                return
            GLib.idle_add(self._replace_posts, generation, page)

        threading.Thread(target=work, daemon=True).start()

    def _replace_posts(self, generation: int, page) -> None:
        if generation != self._posts_gen:
            return
        self._busy = False
        if self._posts_box is None:
            return
        _clear(self._posts_box)
        self._posts_count = 0
        for row in page.rows:
            self._append_post(row)
        self._offset = page.advance if page.advance is not None else len(page.rows)
        if self._posts_heading is not None:
            self._posts_heading.set_text(self._posts_heading_text(page.total))
        if page.rows:
            self._set_posts_message("")
        elif self._has_post_filters():
            self._set_posts_message("No posts match these filters.")
        else:
            self._set_posts_message("No posts found.")
        if self._load_more_button is not None:
            self._load_more_button.set_sensitive(True)
            self._load_more_button.set_label("Load more posts")
            self._load_more_button.set_visible(bool(page.has_more) and bool(page.rows))

    def _posts_reload_failed(self, generation: int, message: str) -> None:
        if generation != self._posts_gen:
            return
        self._busy = False
        if self._posts_box is not None:
            _clear(self._posts_box)
            self._posts_count = 0
        self._offset = 0
        if self._load_more_button is not None:
            self._load_more_button.set_visible(False)
        self._set_posts_message(f"Could not load posts: {message}", error=True)

    def _has_post_filters(self) -> bool:
        return bool(self._post_filters) or bool(self._post_query)

    # -- posts -------------------------------------------------------------- #

    def _section_label(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("title-4")
        label.set_margin_top(6)
        return label

    def _flow(self) -> Gtk.FlowBox:
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(12)
        flow.set_min_children_per_line(1)
        flow.set_row_spacing(6)
        flow.set_column_spacing(6)
        flow.set_homogeneous(False)
        return flow

    def _post_entry(self, row) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)

        first = next((item for item in row.media if item.thumb), None)
        if first is not None and first.thumb:
            picture = Gtk.Picture()
            picture.set_content_fit(Gtk.ContentFit.COVER)
            picture.set_can_shrink(True)
            picture.set_size_request(96, 72)
            picture.set_overflow(Gtk.Overflow.HIDDEN)
            picture.add_css_class("os-thumb")
            media_loader.load_texture(
                first.thumb,
                lambda texture, _err, target=picture: target.set_paintable(texture) if texture else None,
            )
            box.append(picture)
        else:
            icon = Gtk.Image.new_from_icon_name("text-x-generic-symbolic")
            icon.set_pixel_size(28)
            icon.set_size_request(96, 72)
            box.append(icon)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        title = Gtk.Label(label=row.title, xalign=0)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.add_css_class("os-title")
        text.append(title)
        if row.subtitle:
            subtitle = Gtk.Label(label=row.subtitle, xalign=0)
            subtitle.set_wrap(True)
            subtitle.set_lines(2)
            subtitle.set_ellipsize(Pango.EllipsizeMode.END)
            subtitle.add_css_class("os-sub")
            text.append(subtitle)
        if row.meta:
            meta = Gtk.Label(label=row.meta, xalign=0)
            meta.set_ellipsize(Pango.EllipsizeMode.END)
            meta.add_css_class("os-meta")
            text.append(meta)
        box.append(text)
        return box

    def _append_post(self, row) -> None:
        if self._posts_box is None:
            return
        button = Gtk.Button()
        button.set_child(self._post_entry(row))
        button.set_has_frame(False)
        button.add_css_class("os-row-button")
        button.connect("clicked", self._on_open_post, row)
        self._posts_box.append(button)
        self._posts_count += 1

    def _append_dm(self, row) -> None:
        if self._dms_box is None:
            return
        button = Gtk.Button()
        button.set_child(self._dm_entry(row))
        button.set_has_frame(False)
        button.add_css_class("os-row-button")
        button.set_tooltip_text("Open this DM")
        button.connect(
            "clicked",
            lambda _b, target=row: self.window_ref.open_dm(
                target.source or self.source_id,
                target.service or self.service,
                target.creator_id or self.creator_id,
                target.post_id,
                self._name,
            ),
        )
        self._dms_box.append(button)

    def _dm_entry(self, row) -> Gtk.Box:
        """A DM row that wraps the whole preview instead of clipping it."""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)

        first = next((item for item in row.media if item.thumb), None)
        if first is not None and first.thumb:
            picture = Gtk.Picture()
            picture.set_content_fit(Gtk.ContentFit.COVER)
            picture.set_can_shrink(True)
            picture.set_size_request(96, 72)
            picture.set_overflow(Gtk.Overflow.HIDDEN)
            picture.add_css_class("os-thumb")
            media_loader.load_texture(
                first.thumb,
                lambda texture, _err, target=picture: target.set_paintable(texture) if texture else None,
            )
            box.append(picture)
        else:
            icon = Gtk.Image.new_from_icon_name("mail-unread-symbolic")
            icon.set_pixel_size(28)
            icon.set_size_request(96, 72)
            box.append(icon)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        body = Gtk.Label(label=row.title, xalign=0)
        body.set_wrap(True)
        body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        body.set_max_width_chars(90)
        text.append(body)
        if row.meta:
            meta = Gtk.Label(label=row.meta, xalign=0)
            meta.set_ellipsize(Pango.EllipsizeMode.END)
            meta.add_css_class("os-meta")
            text.append(meta)
        box.append(text)
        return box

    def _on_open_post(self, _button, row) -> None:
        if row.post_id:
            # Post rows may come from an older cached profile without the
            # creator identity; this page already knows it.
            self.window_ref.open_post(
                row.source or self.source_id,
                row.service or self.service,
                row.creator_id or self.creator_id,
                row.post_id,
                row.creator_name or self._name,
            )

    def _on_load_more(self, _button) -> None:
        if self._busy or self._profile is None:
            return
        source = SOURCES.get(self.source_id)
        if source is None:
            return
        self._busy = True
        if self._load_more_button is not None:
            self._load_more_button.set_sensitive(False)
            self._load_more_button.set_label("Loading…")
        generation = self._posts_gen
        filters = dict(self._post_filters)

        def work() -> None:
            try:
                page = source.creator_posts(
                    self.service,
                    self.creator_id,
                    offset=self._offset,
                    query=self._post_query,
                    filters=filters,
                )
            except SourceError as exc:
                GLib.idle_add(self._load_more_failed, generation, str(exc))
                return
            except Exception as exc:  # pragma: no cover - defensive
                GLib.idle_add(self._load_more_failed, generation, str(exc))
                return
            GLib.idle_add(self._append_page, generation, page)

        threading.Thread(target=work, daemon=True).start()

    def _append_page(self, generation: int, page) -> None:
        if generation != self._posts_gen:
            return
        self._busy = False
        for row in page.rows:
            self._append_post(row)
        # Locally filtered pages can be shorter than the source page they came
        # from; paging must advance by the raw span, not the visible rows.
        self._offset += page.advance if page.advance is not None else len(page.rows)
        if self._load_more_button is not None:
            self._load_more_button.set_sensitive(True)
            self._load_more_button.set_label("Load more posts")
            self._load_more_button.set_visible(bool(page.has_more) and bool(page.rows))

    def _load_more_failed(self, generation: int, message: str) -> None:
        if generation != self._posts_gen:
            return
        self._busy = False
        if self._load_more_button is not None:
            self._load_more_button.set_sensitive(True)
            self._load_more_button.set_label(f"Retry loading more ({message})")

    # -- DMs ---------------------------------------------------------------- #

    def _build_dms_page(self, creator) -> None:
        self._dms_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._dms_heading = self._section_label(
            _count(creator.dms, "DM") if creator.dms else "DMs"
        )
        self._dms_page.append(self._dms_heading)

        search = Gtk.SearchEntry()
        search.set_placeholder_text("Search this creator's DMs…")
        search.set_max_width_chars(40)
        search.set_hexpand(True)
        search.set_halign(Gtk.Align.START)
        search.set_margin_top(6)
        search.set_margin_bottom(6)
        search.connect("search-changed", self._on_dm_search_changed)
        self._dm_search = search
        self._dms_page.append(search)

        self._dms_message = Gtk.Label(xalign=0)
        self._dms_message.set_wrap(True)
        self._dms_message.add_css_class("os-status")
        self._dms_message.set_visible(False)
        self._dms_page.append(self._dms_message)

        self._dms_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._dms_box.add_css_class("os-card-list")
        self._dms_page.append(self._dms_box)

        self._dms_load_more = Gtk.Button(label="Load more DMs")
        self._dms_load_more.set_halign(Gtk.Align.CENTER)
        self._dms_load_more.set_margin_top(10)
        self._dms_load_more.set_visible(False)
        self._dms_load_more.connect("clicked", self._on_load_more_dms)
        self._dms_page.append(self._dms_load_more)

    def _on_list_tab_changed(self, stack, _param) -> None:
        # DMs cost an extra request, so they are fetched on first view only.
        if stack.get_visible_child_name() == "dms" and not self._dms_loaded:
            self._request_dms(reset=True)

    def _set_dms_message(self, text: str, error: bool = False) -> None:
        if self._dms_message is None:
            return
        self._dms_message.set_text(text)
        self._dms_message.set_visible(bool(text))
        if error:
            self._dms_message.add_css_class("os-error")
        else:
            self._dms_message.remove_css_class("os-error")

    def _on_dm_search_changed(self, _entry) -> None:
        if self._dm_debounce:
            GLib.source_remove(self._dm_debounce)
        self._dm_debounce = GLib.timeout_add(350, self._apply_dm_search)

    def _apply_dm_search(self) -> bool:
        self._dm_debounce = 0
        query = self._dm_search.get_text().strip() if self._dm_search else ""
        if query == self._dm_query:
            return False
        self._dm_query = query
        self._request_dms(reset=True)
        return False

    def _request_dms(self, reset: bool) -> None:
        if self._dms_box is None or self._profile is None:
            return
        # A new search supersedes an in-flight page; paging does not.
        if self._dms_busy and not reset:
            return
        source = SOURCES.get(self.source_id)
        if source is None or not hasattr(source, "dms"):
            self._set_dms_message("DMs are not available for this source.", error=True)
            return
        self._dms_gen += 1
        generation = self._dms_gen
        self._dms_busy = True
        if reset:
            self._dms_offset = 0
            _clear(self._dms_box)
            if self._dms_load_more is not None:
                self._dms_load_more.set_visible(False)
        if self._dms_load_more is not None:
            self._dms_load_more.set_sensitive(False)
            self._dms_load_more.set_label("Loading…")
        self._set_dms_message("Loading DMs…")
        offset = self._dms_offset
        query = self._dm_query

        def work() -> None:
            try:
                page = source.dms(
                    self.service, self.creator_id, offset=offset, query=query
                )
            except SourceError as exc:
                GLib.idle_add(self._dms_failed, generation, str(exc))
                return
            except Exception as exc:  # pragma: no cover - defensive
                GLib.idle_add(self._dms_failed, generation, str(exc))
                return
            GLib.idle_add(self._append_dms, generation, page)

        threading.Thread(target=work, daemon=True).start()

    def _append_dms(self, generation: int, page) -> None:
        if generation != self._dms_gen:
            return
        self._dms_busy = False
        if self._dms_box is None:
            return
        for row in page.rows:
            self._append_dm(row)
        self._dms_offset += page.advance if page.advance is not None else len(page.rows)
        if not page.rows and self._dms_box.get_first_child() is None:
            if self._dm_query:
                self._set_dms_message("No DMs match this search.")
            else:
                self._set_dms_message("No DMs from this creator.")
        else:
            self._set_dms_message("")
        self._dms_loaded = True
        if self._dms_heading is not None:
            count = page.total if page.total is not None else self._dms_offset
            self._dms_heading.set_text(_count(int(count), "DM") if count else "DMs")
        if self._dms_load_more is not None:
            self._dms_load_more.set_sensitive(True)
            self._dms_load_more.set_label("Load more DMs")
            self._dms_load_more.set_visible(bool(page.has_more) and bool(page.rows))

    def _dms_failed(self, generation: int, message: str) -> None:
        if generation != self._dms_gen:
            return
        self._dms_busy = False
        if self._dms_load_more is not None:
            self._dms_load_more.set_sensitive(True)
            self._dms_load_more.set_label("Retry loading DMs")
            self._dms_load_more.set_visible(True)
        self._set_dms_message(f"Could not load DMs: {message}", error=True)

    def _on_load_more_dms(self, _button) -> None:
        if self._dms_busy:
            return
        self._request_dms(reset=False)


class PostPage(_LoadingPage):
    # A DM page reuses this page; only the wording and the nav target differ.
    _detail_label = "Post"
    _nav_labels = ("← Previous post", "Next post →")

    def __init__(
        self,
        window: DetailWindow,
        source_id: str,
        service: str,
        creator_id: str,
        post_id: str,
        creator_name: str = "",
    ) -> None:
        super().__init__("Post", f"{service} · {creator_id}")
        self.window_ref = window
        self.source_id = source_id
        self.service = service
        self.creator_id = creator_id
        self.post_id = post_id
        self.creator_name = creator_name
        self._detail: PostDetail | None = None
        GLib.idle_add(self._load)

    # -- loading ------------------------------------------------------------ #

    def _load(self) -> bool:
        self._show_loading("Loading post…")
        prefetcher.request_post(
            self.source_id, self.service, self.creator_id, self.post_id, self._on_post
        )
        return False

    def _on_post(self, detail, error: str | None) -> None:
        if error or detail is None:
            self._show_error(error or "Could not load this post.", self._load)
            return
        self._fill(detail)

    def _fill(self, detail: PostDetail) -> None:
        self._detail = detail
        creator = detail.creator
        name = creator.label if creator else (self.creator_name or detail.creator_id)
        self.title_widget.set_title(detail.title or self._detail_label)
        self.title_widget.set_subtitle(f"{name} · {detail.service}")
        if detail.url:
            self.header.pack_end(_external_button(detail.url, "Open in browser"))
        _clear(self.body)

        # Creator strip
        if creator is not None:
            strip = Gtk.Button()
            strip.set_has_frame(False)
            strip.add_css_class("os-creator-strip")
            strip.set_tooltip_text("Open this creator's profile")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            avatar = Adw.Avatar.new(40, creator.label, True)
            if creator.avatar:
                media_loader.load_texture(
                    creator.avatar,
                    lambda texture, _err: avatar.set_custom_image(texture) if texture else None,
                )
            inner.append(avatar)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            title = Gtk.Label(label=creator.label, xalign=0)
            title.add_css_class("heading")
            labels.append(title)
            sub = Gtk.Label(label=f"@{creator.name} · {creator.service}", xalign=0)
            sub.add_css_class("os-meta")
            labels.append(sub)
            inner.append(labels)
            arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
            arrow.set_halign(Gtk.Align.END)
            arrow.set_hexpand(True)
            inner.append(arrow)
            strip.set_child(inner)
            strip.connect(
                "clicked",
                lambda _b: self.window_ref.open_creator(
                    creator.source, creator.service, creator.creator_id, creator.label
                ),
            )
            self.body.append(strip)

        # Title and metadata
        title = Gtk.Label(label=detail.title or self._detail_label, xalign=0)
        title.set_wrap(True)
        title.set_selectable(True)
        title.add_css_class("title-1")
        self.body.append(title)

        meta = []
        if detail.published:
            meta.append(_date(detail.published, True))
        if detail.edited and detail.edited != detail.published:
            meta.append(f"edited {_date(detail.edited, True)}")
        if detail.revisions:
            meta.append(_count(detail.revisions, "revision"))
        if meta:
            label = Gtk.Label(label=" · ".join(meta), xalign=0)
            label.set_wrap(True)
            label.add_css_class("os-meta")
            self.body.append(label)

        if detail.tags:
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(12)
            flow.set_row_spacing(6)
            flow.set_column_spacing(6)
            for tag in detail.tags:
                flow.append(_flow_child(_pill(tag)))
            self.body.append(flow)

        if detail.content or detail.content_html:
            content = Gtk.Label(xalign=0)
            content.set_markup(_content_markup(detail.content, detail.content_html))
            content.set_wrap(True)
            content.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            content.set_selectable(True)
            content.add_css_class("os-content")
            content.connect("activate-link", _open_link)
            self.body.append(content)

        if detail.media:
            heading = f"Media · {_count(len(detail.media), 'attachment')}"
            label = Gtk.Label(label=heading, xalign=0)
            label.add_css_class("title-4")
            label.set_margin_top(6)
            self.body.append(label)
            grid = Gtk.FlowBox()
            grid.set_selection_mode(Gtk.SelectionMode.NONE)
            grid.set_max_children_per_line(4)
            grid.set_min_children_per_line(1)
            grid.set_row_spacing(8)
            grid.set_column_spacing(8)
            grid.set_homogeneous(True)
            for index, media in enumerate(detail.media):
                grid.append(self._media_tile(detail, media, index))
            self.body.append(grid)

        if detail.comments:
            label = Gtk.Label(label=f"Comments · {_count(len(detail.comments), 'comment')}", xalign=0)
            label.add_css_class("title-4")
            label.set_margin_top(8)
            self.body.append(label)
            for comment in detail.comments:
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                card.add_css_class("os-comment")
                author = Gtk.Label(label=comment.author, xalign=0)
                author.add_css_class("heading")
                card.append(author)
                if comment.published:
                    when = Gtk.Label(label=_date(comment.published, True), xalign=0)
                    when.add_css_class("os-meta")
                    card.append(when)
                text = Gtk.Label(xalign=0)
                text.set_markup(_linkify(comment.content))
                text.set_wrap(True)
                text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                text.set_selectable(True)
                text.connect("activate-link", _open_link)
                card.append(text)
                self.body.append(card)

        # Previous / next post
        if detail.prev_id or detail.next_id:
            nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            nav.set_margin_top(10)
            if detail.prev_id:
                prev = Gtk.Button(label=self._nav_labels[0])
                prev.connect("clicked", self._on_nav, detail.prev_id)
                nav.append(prev)
            if detail.next_id:
                nxt = Gtk.Button(label=self._nav_labels[1])
                nxt.set_halign(Gtk.Align.END)
                nxt.set_hexpand(True)
                nxt.connect("clicked", self._on_nav, detail.next_id)
                nav.append(nxt)
            self.body.append(nav)

    # -- media -------------------------------------------------------------- #

    def _media_tile(self, detail: PostDetail, media, index: int) -> Gtk.FlowBoxChild:
        button = Gtk.Button()
        button.set_has_frame(False)
        button.add_css_class("os-tile")
        button.set_tooltip_text(media.name or media.kind)

        overlay = Gtk.Overlay()
        picture = Gtk.Picture()
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_can_shrink(True)
        picture.set_size_request(200, 150)
        picture.set_overflow(Gtk.Overflow.HIDDEN)
        picture.add_css_class("os-thumb")
        if media.thumb:
            media_loader.load_texture(
                media.thumb,
                lambda texture, _err, target=picture: target.set_paintable(texture) if texture else None,
            )
        overlay.set_child(picture)

        badge = Gtk.Label(label=media.badge)
        badge.add_css_class("os-thumb-badge")
        badge.set_halign(Gtk.Align.START)
        badge.set_valign(Gtk.Align.START)
        badge.set_margin_start(5)
        badge.set_margin_top(5)
        overlay.add_overlay(badge)
        button.set_child(overlay)
        button.connect("clicked", self._on_media, detail, media, index)

        child = Gtk.FlowBoxChild()
        child.set_child(button)
        return child

    def _on_media(self, _button, detail: PostDetail, media, index: int) -> None:
        if media.can_view:
            MediaViewer(
                self.window_ref,
                detail.media,
                detail.title or self._detail_label,
                detail.url,
                index,
            ).present()
        elif media.url:
            Gio.AppInfo.launch_default_for_uri(media.url, None)

    def _on_nav(self, _button, post_id: str) -> None:
        if self._detail is None:
            return
        self.window_ref.open_post(
            self._detail.source,
            self._detail.service,
            self._detail.creator_id,
            post_id,
            self._detail.creator.label if self._detail.creator else "",
        )


class DmPage(PostPage):
    """A single mass DM: full text, its attachments and neighbour navigation.

    The DM archive is flat (the API has no conversation threads), so this page
    is the message-level view: it shows the complete caption instead of the
    list preview, and Previous/Next walk the same DM archive as the list.
    """

    _detail_label = "DM"
    _nav_labels = ("← Previous DM", "Next DM →")

    def __init__(
        self,
        window: DetailWindow,
        source_id: str,
        service: str,
        creator_id: str,
        dm_id: str,
        creator_name: str = "",
    ) -> None:
        self.dm_id = dm_id
        super().__init__(window, source_id, service, creator_id, dm_id, creator_name)
        self.title_widget.set_title("DM")

    def _load(self) -> bool:
        self._show_loading("Loading DM…")
        source = SOURCES.get(self.source_id)
        if source is None or not hasattr(source, "dm"):
            self._show_error("DMs are not available for this source.", self._load)
            return False

        def work() -> None:
            try:
                detail = source.dm(self.service, self.creator_id, self.dm_id)
            except SourceError as exc:
                GLib.idle_add(self._on_post, None, str(exc))
                return
            except Exception as exc:  # pragma: no cover - defensive
                GLib.idle_add(self._on_post, None, str(exc))
                return
            GLib.idle_add(self._on_post, detail, None)

        threading.Thread(target=work, daemon=True).start()
        return False

    def _on_nav(self, _button, dm_id: str) -> None:
        if self._detail is None:
            return
        self.window_ref.open_dm(
            self._detail.source,
            self._detail.service,
            self._detail.creator_id,
            dm_id,
            self._detail.creator.label if self._detail.creator else "",
        )
