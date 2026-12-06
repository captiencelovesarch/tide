"""Artist detail view — header + Top songs + Albums + Singles + Related."""
from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Qt, Signal
from PySide6.QtGui import QAction, QImage, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import smooth_scroll
from .. import api, qthreads, theming
from . import art_cache
from .card import Card, ShelfRow
from .headings import Heading, line_heading as _line_heading
from .track_row import TrackRowDelegate
from .widgets import BracketButton


HEADER_THUMB = 160


class _ArtistWorker(QObject):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, api_obj: api.Api, channel_id: str) -> None:
        super().__init__()
        self.api = api_obj
        self.channel_id = channel_id

    def run(self) -> None:
        try:
            self.done.emit(self.api.get_artist(self.channel_id))
        except Exception as exc:
            self.failed.emit(str(exc))


class _SubscribeWorker(QObject):
    done = Signal(str, bool)        # channel_id, new state
    failed = Signal(str, str)       # channel_id, msg

    def __init__(self, api_obj: api.Api, channel_id: str, subscribe: bool) -> None:
        super().__init__()
        self.api = api_obj
        self.channel_id = channel_id
        self.subscribe = subscribe

    def run(self) -> None:
        try:
            self.api.set_artist_subscribed(self.channel_id, self.subscribe)
            self.done.emit(self.channel_id, self.subscribe)
        except Exception as exc:
            self.failed.emit(self.channel_id, str(exc))


class ArtistView(QWidget):
    back_requested = Signal()
    play_now_requested = Signal(object, bool)
    queue_add_requested = Signal(object)
    queue_next_requested = Signal(object)
    radio_requested = Signal(object)
    play_all_requested = Signal(list)
    album_requested = Signal(object)        # AlbumEntry
    artist_requested = Signal(object)       # ArtistEntry (related)
    status_message = Signal(str)

    def __init__(self, api_obj: api.Api, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.api = api_obj
        self._theme = theming.manager().current_effective()
        theming.manager().theme_changed.connect(self._on_theme)
        self._thread: QThread | None = None
        self._worker: _ArtistWorker | None = None
        self._current: api.ArtistDetail | None = None
        self._current_cid: str | None = None
        self._art_for_cid: str | None = None
        self._build_ui()

    # ---------- layout ----------

    def _build_ui(self) -> None:
        self.back_btn = BracketButton("back")
        self.back_btn.setIconKey("back")
        self.back_btn.setRole("pill")
        self.back_btn.clicked.connect(self.back_requested.emit)
        self.heading = Heading("artist")
        self.heading.setProperty("class", "dim")
        self.heading.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        top_bar = QHBoxLayout()
        top_bar.addWidget(self.back_btn)
        top_bar.addWidget(self.heading, stretch=1)

        # ---- header ----
        from . import scale as _scale
        self.avatar = QLabel()
        self._avatar_size = _scale.px(HEADER_THUMB)
        self.avatar.setFixedSize(self._avatar_size, self._avatar_size)
        self.avatar.setStyleSheet(
            "QLabel { border: 1px solid palette(mid); border-radius: %dpx; }"
            % (self._avatar_size // 2)
        )
        self.avatar.setAlignment(Qt.AlignCenter)

        self.name_label = QLabel("")
        self.name_label.setStyleSheet("font-weight: 600; font-size: 16pt;")
        self.name_label.setWordWrap(True)

        self.subs_label = QLabel("")
        self.subs_label.setProperty("class", "dim")

        self.description_label = QLabel("")
        self.description_label.setProperty("class", "dim")
        self.description_label.setWordWrap(True)
        self.description_label.setMaximumHeight(96)

        # Remote artist metadata (name + description) — force PlainText so a
        # crafted name/bio can't inject HTML/rich text or a file:// image
        # probe into these AutoText labels. The heading also embeds the
        # remote artist name (see _line_heading calls below).
        for _lbl in (self.heading, self.name_label, self.subs_label, self.description_label):
            _lbl.setTextFormat(Qt.PlainText)

        # v1.5 — follow the artist on the source (library subscription).
        # Shown only when the source supports it; the label carries state.
        self.subscribe_btn = BracketButton("subscribe")
        self.subscribe_btn.clicked.connect(self._on_subscribe_clicked)
        self.subscribe_btn.hide()
        sub_row = QHBoxLayout()
        sub_row.setSpacing(2)
        sub_row.addWidget(self.subscribe_btn)
        sub_row.addStretch(1)

        meta = QVBoxLayout()
        meta.setSpacing(4)
        meta.addWidget(self.name_label)
        meta.addWidget(self.subs_label)
        meta.addLayout(sub_row)
        meta.addSpacing(6)
        meta.addWidget(self.description_label)
        meta.addStretch(1)

        header_row = QHBoxLayout()
        header_row.setSpacing(18)
        header_row.addWidget(self.avatar, alignment=Qt.AlignTop)
        header_row.addLayout(meta, stretch=1)

        # ---- top songs ----
        self.songs_heading = Heading("top songs")
        self.songs_heading.setProperty("class", "dim")
        self.songs = QListWidget()
        self.songs.setUniformItemSizes(True)
        self.songs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.songs.customContextMenuRequested.connect(self._on_song_menu)
        self.songs.itemActivated.connect(self._on_song_activated)
        self._delegate = TrackRowDelegate(self)
        self._delegate.attach(self.songs)
        self.songs.setItemDelegate(self._delegate)
        self.songs.setMaximumHeight(280)

        # ---- albums / singles / related (shelves) ----
        self.albums_heading = Heading("albums")
        self.albums_heading.setProperty("class", "dim")
        self.albums_row = ShelfRow()

        self.singles_heading = Heading("singles")
        self.singles_heading.setProperty("class", "dim")
        self.singles_row = ShelfRow()

        self.related_heading = Heading("related artists")
        self.related_heading.setProperty("class", "dim")
        self.related_row = ShelfRow()

        # ---- assemble (scrollable since content can be long) ----
        content = QWidget()
        content_col = QVBoxLayout(content)
        content_col.setContentsMargins(0, 0, 0, 0)
        content_col.setSpacing(8)
        content_col.addLayout(header_row)
        content_col.addSpacing(8)
        content_col.addWidget(self.songs_heading)
        content_col.addWidget(self.songs)
        content_col.addWidget(self.albums_heading)
        content_col.addWidget(self.albums_row)
        content_col.addWidget(self.singles_heading)
        content_col.addWidget(self.singles_row)
        content_col.addWidget(self.related_heading)
        content_col.addWidget(self.related_row)
        content_col.addStretch(1)

        scroll = QScrollArea()
        smooth_scroll.install(scroll)
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)

        from . import scale as _scale
        root = QVBoxLayout(self)
        root.setContentsMargins(*_scale.margins(16, 14, 16, 8))
        root.setSpacing(_scale.px(10))
        root.addLayout(top_bar)
        root.addWidget(scroll, stretch=1)

    # ---------- subscribe (v1.5) ----------

    def _refresh_subscribe_button(self) -> None:
        self.subscribe_btn.setLabel(
            "subscribed ✓" if getattr(self, "_subscribed", False) else "subscribe")
        self.subscribe_btn.setActiveState(getattr(self, "_subscribed", False))

    def _on_subscribe_clicked(self) -> None:
        cid = self._current_cid
        if not cid:
            return
        target = not getattr(self, "_subscribed", False)
        # Optimistic flip; failure reverts.
        self._subscribed = target
        self._refresh_subscribe_button()
        self.subscribe_btn.setEnabled(False)
        thread = QThread()
        worker = _SubscribeWorker(self.api, cid, target)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_subscribe_done)
        worker.failed.connect(self._on_subscribe_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._sub_thread = thread
        self._sub_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_subscribe_done(self, channel_id: str, subscribed: bool) -> None:
        if channel_id == self._current_cid:
            self.subscribe_btn.setEnabled(True)
            self.status_message.emit(theming.phrase(
                "subscribed" if subscribed else "unsubscribed"))

    def _on_subscribe_failed(self, channel_id: str, msg: str) -> None:
        if channel_id == self._current_cid:
            self._subscribed = not self._subscribed
            self._refresh_subscribe_button()
            self.subscribe_btn.setEnabled(True)
        self.status_message.emit(
            theming.phrase("couldn't update subscription: {}", msg))

    # ---------- loading ----------

    def open_artist(self, channel_id: str, *, name_hint: str = "", thumbnail_hint: str = "") -> None:
        if not channel_id:
            return
        self._current = None
        self._current_cid = channel_id
        self._art_for_cid = channel_id
        self.heading.set_label("artist", detail="loading…")
        self.name_label.setText(theming.styled_case(name_hint) if name_hint
                                else theming.phrase("loading…"))
        self.subscribe_btn.hide()
        self.subs_label.setText("")
        self.description_label.setText("")
        self.songs.clear()
        self.albums_row.clear()
        self.singles_row.clear()
        self.related_row.clear()
        if thumbnail_hint:
            self._fetch_avatar(channel_id, thumbnail_hint)
        else:
            self._set_avatar_placeholder()
        self.status_message.emit(theming.phrase("loading artist…"))

        thread = QThread()
        worker = _ArtistWorker(self.api, channel_id)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_done)
        worker.failed.connect(self._on_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._thread = thread
        self._worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_done(self, detail: api.ArtistDetail | None) -> None:
        if detail is None:
            self._on_failed(theming.phrase("artist not found"))
            return
        if self._current_cid != detail.channel_id:
            return
        self._current = detail

        self.heading.set_label("artist", detail=("{}", detail.name))
        self.name_label.setText(theming.styled_case(detail.name))
        meta_parts = [p for p in (
            theming.phrase("{} subscribers", detail.subscribers) if detail.subscribers else "",
            theming.phrase("{} monthly listeners", detail.monthly_listeners)
            if detail.monthly_listeners else "",
        ) if p]
        self.subs_label.setText(", ".join(meta_parts))
        self.description_label.setText(theming.styled_case(detail.description or ""))
        self.description_label.setVisible(bool(detail.description))

        # Subscribe button: only for sources that can, and only once the
        # detail told us the current state.
        can_sub = bool(hasattr(self.api, "supports")
                       and self.api.supports("subscribe")
                       and detail.subscribed is not None)
        self._subscribed = bool(detail.subscribed)
        self._refresh_subscribe_button()
        self.subscribe_btn.setVisible(can_sub)

        if detail.thumbnail:
            self._fetch_avatar(detail.channel_id, detail.thumbnail)

        # Top songs
        for tr in detail.top_songs:
            item = QListWidgetItem(theming.styled_case(f"{tr.artists or ''} — {tr.title or ''}"))
            item.setData(Qt.UserRole, tr)
            self.songs.addItem(item)

        # Albums + singles + related as card shelves
        for ent in detail.albums:
            self._add_card(self.albums_row, ent.title, ent.year or theming.phrase("album"),
                           ent.thumbnail, ent, on_click=self.album_requested.emit)
        self.albums_row.end_with_stretch()

        for ent in detail.singles:
            self._add_card(self.singles_row, ent.title, ent.year or theming.phrase("single"),
                           ent.thumbnail, ent, on_click=self.album_requested.emit)
        self.singles_row.end_with_stretch()

        for art in detail.related:
            self._add_card(self.related_row, art.name, theming.phrase("artist"),
                           art.thumbnail, art, on_click=self.artist_requested.emit,
                           circular=True)
        self.related_row.end_with_stretch()

        self.status_message.emit(theming.styled_case(detail.name))

    def _on_failed(self, msg: str) -> None:
        self.heading.set_label("artist load failed")
        self.status_message.emit(theming.phrase("artist: {}", msg))

    def _add_card(self, row: ShelfRow, title: str, subtitle: str, thumb: str, payload, *, on_click, circular: bool = False) -> None:
        c = Card(title, subtitle, thumb, payload, circular=circular)
        c.clicked.connect(on_click)
        row.add_card(c)

    # ---------- avatar ----------

    def _set_avatar_placeholder(self) -> None:
        self.avatar.setPixmap(QPixmap())
        self.avatar.setText(theming.styled_case("·"))

    def _fetch_avatar(self, cid: str, url: str) -> None:
        if not url:
            self._set_avatar_placeholder()
            return
        img = art_cache.cache().get(url)
        if img is not None:
            self._show_avatar(img)
            return

        def on_loaded(loaded: QImage | None) -> None:
            if self._art_for_cid != cid:
                return
            if loaded is not None:
                self._show_avatar(loaded)
        art_cache.cache().request(url, on_loaded)
        self._set_avatar_placeholder()

    def _show_avatar(self, img: QImage) -> None:
        # Scale per the active ui_scale to match the avatar QLabel's size.
        pix = QPixmap.fromImage(img).scaled(
            self._avatar_size, self._avatar_size,
            Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation,
        )
        self.avatar.setText("")
        self.avatar.setPixmap(pix)

    # ---------- track interactions ----------

    def _on_song_activated(self, item: QListWidgetItem) -> None:
        tr: api.Track = item.data(Qt.UserRole)
        if tr:
            self.play_now_requested.emit(tr, True)

    def _on_song_menu(self, pos) -> None:
        item = self.songs.itemAt(pos)
        if not item:
            return
        tr: api.Track = item.data(Qt.UserRole)
        if not tr:
            return
        menu = QMenu(self.songs)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        a_play = QAction(theming.phrase("play now"), menu)
        a_next = QAction(theming.phrase("play next"), menu)
        a_add = QAction(theming.phrase("add to queue"), menu)
        a_radio = QAction(theming.phrase("start radio from here"), menu)
        for a in (a_play, a_next, a_add, a_radio):
            menu.addAction(a)
        a_play.triggered.connect(lambda: self.play_now_requested.emit(tr, False))
        a_next.triggered.connect(lambda: self.queue_next_requested.emit(tr))
        a_add.triggered.connect(lambda: self.queue_add_requested.emit(tr))
        a_radio.triggered.connect(lambda: self.radio_requested.emit(tr))
        menu.exec(self.songs.viewport().mapToGlobal(pos))

    # ---------- theme ----------

    def _on_theme(self, theme) -> None:
        self._theme = theme
