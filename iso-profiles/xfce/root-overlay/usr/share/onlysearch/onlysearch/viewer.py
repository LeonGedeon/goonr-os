"""Media viewer: photos, animated GIFs, videos, audio and other files.

One :class:`MediaViewer` window shows every attachment of a post as a
swipeable carousel. Images and GIFs are decoded in-process, videos and audio
are downloaded once into the media cache and replayed from disk.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .media import cached_video, download_media  # noqa: E402
from .media import loader as media_loader  # noqa: E402


def format_bytes(count: int | None) -> str:
    if not count:
        return ""
    size = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1000 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return ""


def format_duration(milliseconds: int | None) -> str:
    if not milliseconds:
        return ""
    seconds = int(milliseconds // 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


class _AnimationPlayer:
    """Drives GdkPixbufAnimation frames into a Gtk.Picture by hand.

    GTK 4 no longer renders animations itself, so each frame is turned into a
    texture and swapped onto the picture at the frame's delay.
    """

    def __init__(self, picture: Gtk.Picture, animation) -> None:
        self.picture = picture
        self.animation = animation
        self._iter = animation.get_iter(None)
        self._timeout = 0

    def start(self) -> None:
        if not self._timeout:
            self._tick()

    def stop(self) -> None:
        if self._timeout:
            GLib.source_remove(self._timeout)
            self._timeout = 0

    def _tick(self) -> bool:
        self._timeout = 0
        pixbuf = self._iter.get_pixbuf()
        if pixbuf is not None:
            self.picture.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
        delay = self._iter.get_delay_time()
        if delay < 20:
            delay = 100
        now = GLib.TimeVal()
        stamp = GLib.get_real_time()
        now.tv_sec = stamp // 1_000_000
        now.tv_usec = stamp % 1_000_000
        if not self._iter.advance(now):
            self._iter = self.animation.get_iter(None)
        self._timeout = GLib.timeout_add(delay, self._tick)
        return False


class _MediaPage(Gtk.Box):
    """One attachment: a preview/player plus a caption and an open button."""

    def __init__(self, media) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.media = media
        self._started = False
        self._active = False
        self._player: _AnimationPlayer | None = None
        self._media_file = None
        self._download = None
        self._content: Gtk.Widget | None = None

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)

        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        loading.set_halign(Gtk.Align.CENTER)
        loading.set_valign(Gtk.Align.CENTER)
        self.spinner = Gtk.Spinner()
        self.spinner.set_size_request(40, 40)
        self.spinner.set_halign(Gtk.Align.CENTER)
        loading.append(self.spinner)
        self.download_label = Gtk.Label()
        self.download_label.set_visible(False)
        loading.append(self.download_label)
        self.stack.add_named(loading, "loading")

        self.notice = Gtk.Label(xalign=0.5, wrap=True)
        self.notice.set_justify(Gtk.Justification.CENTER)
        self.notice.add_css_class("os-status")
        self.stack.add_named(self.notice, "notice")
        self.append(self.stack)

        caption = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        caption.set_margin_top(6)
        caption.set_margin_start(6)
        caption.set_margin_end(6)
        caption.set_margin_bottom(6)
        self.caption = Gtk.Label(xalign=0)
        self.caption.set_hexpand(True)
        self.caption.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.caption.add_css_class("os-media-caption")
        caption.append(self.caption)
        if media.url:
            open_button = Gtk.Button(label="Open original")
            open_button.add_css_class("flat")
            open_button.connect("clicked", self._on_open)
            caption.append(open_button)
        self.append(caption)
        self._set_caption()

    # -- captions --------------------------------------------------------- #

    def _set_caption(self) -> None:
        media = self.media
        parts = [media.name or "attachment"]
        if media.width and media.height:
            parts.append(f"{media.width}×{media.height}")
        if media.duration_ms:
            parts.append(format_duration(media.duration_ms))
        if media.bytes:
            parts.append(format_bytes(media.bytes))
        self.caption.set_text(" · ".join(parts))

    def _on_open(self, _button) -> None:
        if self.media.url:
            Gio.AppInfo.launch_default_for_uri(self.media.url, None)

    # -- lifecycle -------------------------------------------------------- #

    def activate(self) -> None:
        self._active = True
        if not self._started:
            self._started = True
            self._load()
        if self._player is not None:
            self._player.start()

    def deactivate(self) -> None:
        self._active = False
        if self._player is not None:
            self._player.stop()
        if self._media_file is not None:
            self._media_file.pause()
        if self._download is not None:
            # Stop paying for bandwidth while this page is not on screen; the
            # next visit starts the download again (or plays a finished file).
            self._download.cancel()
            self._download = None
            self._started = False

    # -- loading ---------------------------------------------------------- #

    def _load(self) -> None:
        media = self.media
        self.spinner.start()
        self.stack.set_visible_child_name("loading")
        if media.kind in {"video", "audio"} and media.url:
            self._start_stream(media.url)
        elif media.kind == "gif" and media.url:
            media_loader.load_animation(media.url, self._on_animation)
        elif media.kind == "image" and media.url:
            media_loader.load_texture(media.url, self._on_texture, thumb=False)
        elif media.thumb and media.kind in {"image", "gif", "video"}:
            media_loader.load_texture(media.thumb, self._on_texture)
        elif media.url:
            self._notice(
                "This attachment cannot be played in the app.\n"
                "Use “Open original” below to view or save it."
            )
        else:
            self._notice("No preview is available for this attachment.")

    def _start_stream(self, url: str) -> None:
        path = cached_video(url)
        if path:
            self._play_file(Gio.File.new_for_path(path))
            return
        noun = "audio" if self.media.kind == "audio" else "video"
        self.download_label.set_text(f"Downloading {noun}…")
        self.download_label.set_visible(True)
        self._download = download_media(
            url, self._on_download_progress, self._on_download_done, self.media.bytes
        )

    def _on_download_progress(self, done: int, total: int) -> bool:
        if self._active:
            noun = "audio" if self.media.kind == "audio" else "video"
            if total:
                self.download_label.set_text(f"Downloading {noun}… {done * 100 // total}%")
            else:
                self.download_label.set_text(f"Downloading {noun}… {format_bytes(done)}")
        return False

    def _on_download_done(self, path: str | None, error: str | None) -> bool:
        self._download = None
        if not self._active:
            # Reload (from the finished cache file) when shown again.
            self._started = False
            return False
        self.download_label.set_visible(False)
        if path:
            self._play_file(Gio.File.new_for_path(path))
        elif error == "too-large":
            # Too big to keep: stream it from the CDN instead.
            self._play_file(Gio.File.new_for_uri(self.media.url))
        elif error:
            self._notice(error)
        return False

    def _play_file(self, gfile: Gio.File) -> None:
        try:
            self._media_file = Gtk.MediaFile.new_for_file(gfile)
            if self.media.kind == "audio":
                self._play_audio()
            else:
                self._play_video()
        except Exception as exc:  # pragma: no cover - missing GStreamer element
            self._notice(f"Playback is unavailable: {exc}")

    def _play_video(self) -> None:
        video = Gtk.Video.new_for_media_stream(self._media_file)
        controls = Gtk.MediaControls(media_stream=self._media_file)
        video.set_vexpand(True)
        video.set_hexpand(True)
        controls.set_halign(Gtk.Align.CENTER)
        controls.set_margin_start(6)
        controls.set_margin_end(6)

        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        holder.append(video)
        holder.append(controls)
        self._set_content(holder)

    def _play_audio(self) -> None:
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        holder.set_valign(Gtk.Align.CENTER)
        holder.set_halign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
        icon.set_pixel_size(96)
        holder.append(icon)
        name = Gtk.Label(label=self.media.name or "Audio attachment")
        name.set_wrap(True)
        name.set_justify(Gtk.Justification.CENTER)
        name.add_css_class("os-media-caption")
        holder.append(name)
        controls = Gtk.MediaControls(media_stream=self._media_file)
        controls.set_halign(Gtk.Align.CENTER)
        holder.append(controls)
        self._set_content(holder)

    def _on_texture(self, texture, error) -> None:
        if texture is None:
            self._notice(error or "Could not load this attachment.")
            return
        self._set_content(self._picture(texture))

    def _on_animation(self, animation, error) -> None:
        if animation is None:
            self._notice(error or "Could not load this animation.")
            return
        picture = Gtk.Picture()
        picture.set_can_shrink(True)
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_vexpand(True)
        picture.set_hexpand(True)
        self._player = _AnimationPlayer(picture, animation)
        self._set_content(picture)
        if self._active:
            self._player.start()

    def _picture(self, texture) -> Gtk.Picture:
        picture = Gtk.Picture.new_for_paintable(texture)
        picture.set_can_shrink(True)
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_vexpand(True)
        picture.set_hexpand(True)
        return picture

    def _notice(self, text: str) -> None:
        self.spinner.stop()
        self.notice.set_text(text)
        self.stack.set_visible_child_name("notice")

    def _set_content(self, widget: Gtk.Widget) -> None:
        if self._content is not None:
            self.stack.remove(self._content)
        self._content = widget
        self.stack.add_named(widget, "content")
        self.spinner.stop()
        self.stack.set_visible_child_name("content")


class MediaViewer(Adw.Window):
    """Window showing every attachment of one post, swipeable one per page."""

    def __init__(
        self,
        parent: Gtk.Window,
        media: list,
        title: str,
        url: str | None = None,
        start: int = 0,
    ) -> None:
        super().__init__(transient_for=parent, title=title)
        self.set_default_size(1080, 760)
        self._url = url

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        count = len(media)
        header.set_title_widget(
            Adw.WindowTitle(
                title=title,
                subtitle=f"{count} attachment{'s' if count != 1 else ''}",
            )
        )
        if url:
            open_post = Gtk.Button.new_from_icon_name("adw-external-link-symbolic")
            open_post.set_tooltip_text("Open the post in your browser")
            open_post.connect("clicked", self._on_open_post)
            header.pack_end(open_post)
        toolbar.add_top_bar(header)

        self.carousel = Adw.Carousel()
        self.carousel.set_allow_mouse_drag(True)
        self.carousel.set_allow_scroll_wheel(True)
        self.carousel.set_spacing(8)
        self.pages: list[_MediaPage] = []
        for item in media:
            page = _MediaPage(item)
            self.pages.append(page)
            self.carousel.append(page)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self.carousel)
        if len(self.pages) > 1:
            dots = Adw.CarouselIndicatorDots(carousel=self.carousel)
            dots.set_margin_top(6)
            dots.set_margin_bottom(12)
            body.append(dots)
        toolbar.set_content(body)
        self.set_content(toolbar)

        self.carousel.connect("notify::position", self._on_position)
        self.connect("close-request", self._on_close)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self._current = -1
        if self.pages:
            self._show(min(max(start, 0), len(self.pages) - 1))
            if start:
                GLib.idle_add(self._scroll_to_start, start)

    def _scroll_to_start(self, start: int) -> bool:
        index = min(max(start, 0), len(self.pages) - 1)
        self.carousel.scroll_to(self.pages[index], False)
        return False

    def _on_open_post(self, _button) -> None:
        if self._url:
            Gio.AppInfo.launch_default_for_uri(self._url, None)

    def _on_position(self, carousel, _param) -> None:
        position = carousel.get_position()
        index = round(position)
        # Only switch once the swipe has settled on a page.
        if abs(position - index) > 0.02:
            return
        self._show(int(index))

    def _show(self, index: int) -> None:
        if index == self._current or not (0 <= index < len(self.pages)):
            return
        self._current = index
        for position, page in enumerate(self.pages):
            if position == index:
                page.activate()
            else:
                page.deactivate()

    def _on_key(self, _controller, keyval, _code, _state) -> bool:
        index = int(round(self.carousel.get_position()))
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Up, Gdk.KEY_BackSpace):
            self.carousel.scroll_to(self.pages[max(index - 1, 0)], True)
            return True
        if keyval in (Gdk.KEY_Right, Gdk.KEY_Down, Gdk.KEY_space):
            self.carousel.scroll_to(self.pages[min(index + 1, len(self.pages) - 1)], True)
            return True
        return False

    def _on_close(self, _window) -> bool:
        for page in self.pages:
            page.deactivate()
        return False
