"""Source panel — the [source] nav view.

Lists every registered MusicSource as a row. Each row shows: status dot
(connected / not configured / disabled), name, brief status string, a
gear button for per-source settings, an enable checkbox, and a "make
active" radio. Disabled sources fade. youtube music is the one built in;
the rest come from store plugins and show here while those run.

Switching the active source emits ``active_changed`` on the registry, which
the window listens to so Search / Library / Explore retarget.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import smooth_scroll
from ..settings import Settings
from ..sources import MusicSource, NotSupportedError, registry as source_registry
from .. import theming
from ..theming import status_color


class _StatusDot(QFrame):
    """Tiny coloured dot. Theme-tinted via objectName for QSS hooks."""

    SIZE = 10

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)
        self._state = "ok"   # "ok" | "warn" | "off"

    def set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        from PySide6.QtGui import QColor
        # ok/warn go through the theme's status tokens; "off" isn't a
        # status — it's the disabled-neutral, flat gray.
        if self._state in ("ok", "warn"):
            c = QColor(status_color(self._state))
        else:
            c = QColor("#555")
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        r = self.rect().adjusted(0, 0, -1, -1)
        p.drawEllipse(r)


class _SourceRow(QFrame):
    """One row in the Source panel."""

    enable_toggled = Signal(str, bool)       # slug, enabled
    activate_requested = Signal(str)         # slug
    gear_clicked = Signal(str)               # slug

    def __init__(self, source: MusicSource, *, enabled: bool, is_active: bool,
                 parent=None) -> None:
        super().__init__(parent)
        self.source = source
        self.slug = source.slug
        self.setObjectName("sourceRow")
        self.setFrameShape(QFrame.NoFrame)

        self.dot = _StatusDot()
        self.name_label = theming.say(QLabel(), source.name)
        self.name_label.setObjectName("sourceName")
        self.status_label = theming.say(QLabel(), source.status_text())
        self.status_label.setObjectName("sourceStatus")
        self.status_label.setMinimumWidth(220)

        self.gear_btn = theming.say(QPushButton(), "[settings]")
        self.gear_btn.setObjectName("sourceGear")
        self.gear_btn.setFlat(False)
        self.gear_btn.setMinimumWidth(96)
        self.gear_btn.setCursor(Qt.PointingHandCursor)
        self.gear_btn.clicked.connect(lambda: self.gear_clicked.emit(self.slug))

        self.enable_box = theming.say(QCheckBox(), "enabled")
        self.enable_box.setChecked(enabled)
        self.enable_box.toggled.connect(
            lambda checked: self.enable_toggled.emit(self.slug, checked)
        )

        self.active_radio = theming.say(QRadioButton(), "make active")
        self.active_radio.setChecked(is_active)
        self.active_radio.toggled.connect(self._on_radio)

        # Two-row layout: top row = dot + name + status + gear,
        # bottom row = enabled + make active.
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        top.addWidget(self.dot, alignment=Qt.AlignVCenter)
        top.addWidget(self.name_label)
        top.addWidget(self.status_label, stretch=1)
        top.addWidget(self.gear_btn)

        bot = QHBoxLayout()
        bot.setContentsMargins(20, 0, 0, 0)
        bot.setSpacing(20)
        bot.addWidget(self.enable_box)
        bot.addWidget(self.active_radio)
        bot.addStretch(1)

        col = QVBoxLayout()
        col.setContentsMargins(12, 10, 12, 12)
        col.setSpacing(4)
        col.addLayout(top)
        col.addLayout(bot)
        self.setLayout(col)
        self._refresh_dot(enabled)

    def _on_radio(self, checked: bool) -> None:
        if checked:
            self.activate_requested.emit(self.slug)

    def set_enabled_state(self, enabled: bool) -> None:
        self.enable_box.blockSignals(True)
        self.enable_box.setChecked(enabled)
        self.enable_box.blockSignals(False)
        self._refresh_dot(enabled)

    def set_active_state(self, is_active: bool) -> None:
        self.active_radio.blockSignals(True)
        self.active_radio.setChecked(is_active)
        self.active_radio.blockSignals(False)

    def refresh_status(self) -> None:
        theming.say(self.status_label, self.source.status_text())

    def _refresh_dot(self, enabled: bool) -> None:
        if not enabled:
            self.dot.set_state("off")
        elif self.source.is_authenticated():
            self.dot.set_state("ok")
        else:
            self.dot.set_state("warn")


class _GenericSourceDialog(QDialog):
    """Per-source [⚙] sub-dialog for sources that don't have richer config.

    Shows: name, status, declared capabilities, and a sign-out button for
    sources that needs_auth. Mostly a confirmation that the gear works and
    a place to surface auth state.
    """

    sign_out_requested = Signal(str)   # slug
    sign_in_requested = Signal(str)    # slug

    def __init__(self, source, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(source.name)
        self._source = source

        heading = theming.say(QLabel(), source.name)
        heading.setObjectName("sectionHeading")

        status_lbl = theming.say(QLabel(), source.status_text())
        status_lbl.setObjectName("sourceStatus")
        status_lbl.setWordWrap(True)

        caps = sorted(source.capabilities) if source.capabilities else ["search only"]
        caps_lbl = theming.say(QLabel(), "capabilities · {}", ", ".join(caps))
        caps_lbl.setObjectName("sourceStatus")
        caps_lbl.setWordWrap(True)

        col = QVBoxLayout()
        col.setContentsMargins(20, 18, 20, 18)
        col.setSpacing(10)
        col.addWidget(heading)
        col.addWidget(status_lbl)
        col.addWidget(caps_lbl)

        if source.needs_auth and source.is_authenticated():
            signout_btn = theming.say(QPushButton(), "[sign out]")
            signout_btn.clicked.connect(self._on_signout)
            col.addWidget(signout_btn)
        elif source.needs_auth and getattr(source, "supports_in_app_auth", False):
            # Signed out (or never signed in) but able to re-import in-app.
            # Without this branch the dialog showed no button at all, so a
            # sign-out left the source permanently unusable until restart.
            signin_btn = theming.say(QPushButton(), "[sign in]")
            signin_btn.clicked.connect(self._on_signin)
            col.addWidget(signin_btn)
        elif not source.needs_auth:
            note = theming.say(QLabel(), "public catalog, nothing to configure")
            note.setObjectName("sourceStatus")
            col.addWidget(note)

        col.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)
        self.setLayout(col)
        self.resize(380, 240)

    def _on_signout(self) -> None:
        self.sign_out_requested.emit(self._source.slug)
        self.accept()

    def _on_signin(self) -> None:
        self.sign_in_requested.emit(self._source.slug)
        self.accept()


class _PlaceholderRow(QFrame):
    """Greyed-out row for sources that ship later in v1.2."""

    def __init__(self, label: str, version_note: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("sourcePlaceholder")
        self.setEnabled(False)
        dot = _StatusDot()
        dot.set_state("off")
        name = theming.say(QLabel(), label)
        name.setObjectName("sourceName")
        note = theming.say(QLabel(), version_note)
        note.setObjectName("sourceStatus")
        row = QHBoxLayout()
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(8)
        row.addWidget(dot, alignment=Qt.AlignVCenter)
        row.addWidget(name)
        row.addStretch(1)
        row.addWidget(note)
        self.setLayout(row)


class SourcePanel(QWidget):
    """The [source] view. Reads/writes settings, drives the registry."""

    active_changed = Signal(str)
    enabled_changed = Signal(str, bool)
    settings_changed = Signal()              # ask host to persist + relayout
    # Emitted from pool threads when a background probe finishes; the queued
    # delivery marshals the row repaint onto the GUI thread. (The previous
    # QTimer.singleShot-from-a-pool-thread approach silently never fires for
    # plain callables — no event loop on QThreadPool threads.)
    _probe_done = Signal(str)                # slug

    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._rows: dict[str, _SourceRow] = {}
        self._active_group = QButtonGroup(self)
        self._active_group.setExclusive(True)
        self._probe_done.connect(self._on_probe_done)

        heading = theming.say(QLabel(), "source")
        heading.setObjectName("sectionHeading")
        sub = theming.say(
            QLabel(),
            "the active source drives search, library, and explore. "
            "enable any to mix into the queue.",
        )
        sub.setObjectName("sectionSub")
        sub.setWordWrap(True)

        # Federated search toggle.
        self.federate_box = theming.say(QCheckBox(), "federated search (all enabled sources)")
        self.federate_box.setChecked(bool(settings.federated_search))
        self.federate_box.toggled.connect(self._on_federate_toggle)

        rows_col = QVBoxLayout()
        rows_col.setContentsMargins(0, 0, 0, 0)
        rows_col.setSpacing(8)
        self._rows_col = rows_col
        self._probed: set[str] = set()     # sources that had their first probe
        self._build_rows()
        # sources from plugins come and go while tide runs
        reg = source_registry()
        reg.listing_changed.connect(self._build_rows)
        reg.active_changed.connect(self._on_registry_active)

        rows_wrap = QWidget()
        rows_wrap.setLayout(rows_col)
        scroll = QScrollArea()
        smooth_scroll.install(scroll)
        scroll.setWidget(rows_wrap)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        col = QVBoxLayout()
        col.setContentsMargins(28, 24, 28, 24)
        col.setSpacing(12)
        col.addWidget(heading)
        col.addWidget(sub)
        col.addWidget(self.federate_box)
        col.addWidget(scroll, stretch=1)
        self.setLayout(col)
        # Fire deferred probes for sources whose status depends on a
        # network round-trip (a plugin's server or account). The row mounts
        # at once with the dot in "unknown" state; the probe runs on a
        # background worker and we refresh statuses once it lands.
        QTimer.singleShot(0, self._probe_async_sources)

    def _build_rows(self) -> None:
        col = self._rows_col
        for row in self._rows.values():
            self._active_group.removeButton(row.active_radio)
        while col.count():
            item = col.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._rows = {}
        reg = source_registry()
        for source in reg.all():
            enabled = reg.is_enabled(source.slug)
            is_active = reg.active_slug == source.slug
            row = _SourceRow(source, enabled=enabled, is_active=is_active)
            self._rows[source.slug] = row
            self._active_group.addButton(row.active_radio)
            row.enable_toggled.connect(self._on_row_enable)
            row.activate_requested.connect(self._on_row_activate)
            row.gear_clicked.connect(self._on_row_gear)
            col.addWidget(row)
        # a plugin's source that just arrived gets its first probe
        QTimer.singleShot(0, lambda: self._probe_async_sources(new_only=True))
        col.addWidget(_PlaceholderRow("apple music", "shelved"))
        # what the store has for more (local files, soundcloud...)
        col.addWidget(_PlaceholderRow("more sources", "in the plugin store"))

    def _on_registry_active(self, slug: str) -> None:
        """the registry moved the active source itself (its plugin left)."""
        row = self._rows.get(slug)
        if row is not None:
            row.active_radio.setChecked(True)

    # ---------- slots ----------

    def _ui_sound(self, key: str) -> None:
        """Walk up the parent chain looking for the top-level window's
        UiSoundPlayer. Silent no-op if it isn't there yet (e.g. during
        construction before app.py attaches it, or in tests)."""
        w = self.window()
        player = getattr(w, "ui_sounds", None) if w is not None else None
        if player is not None:
            try:
                player.play(key)
            except Exception:
                pass

    def _on_row_enable(self, slug: str, enabled: bool) -> None:
        self._ui_sound("toggle_on" if enabled else "toggle_off")
        # Any path that opens a modal (a source's before_enable: a warning,
        # a server form) MUST defer past this toggled emission — opening a QDialog inside a
        # QCheckBox's signal segfaults on PySide6 + py3.14 (the crash the
        # onboarding code already guards against). The checkbox is visually ON
        # for one event-loop tick; the deferred gate rolls it back if the user
        # declines. See [[feedback-pyside-modal]].
        gate = self._before_enable(slug)
        if enabled and gate is not None:
            QTimer.singleShot(0, lambda: self._gate_enable(slug, gate))
            return
        self._commit_enable(slug, enabled)

    def _before_enable(self, slug: str):
        """the source's own check before it goes on (MusicSource.before_enable),
        as a no-argument gate, or None."""
        source = source_registry().get(slug)
        fn = getattr(source, "before_enable", None) if source is not None else None
        if not callable(fn):
            return None

        def gate() -> bool:
            try:
                return bool(fn(self))
            except Exception:
                return False
        return gate

    def _gate_enable(self, slug: str, gate) -> None:
        """Run a (possibly modal) confirmation ``gate`` for enabling ``slug``,
        deferred out of the originating click/toggle. Commit on success; roll
        the row's checkbox back to off on cancel."""
        if gate():
            self._commit_enable(slug, True)
        else:
            row = self._rows.get(slug)
            if row is not None:
                row.set_enabled_state(False)

    def _commit_enable(self, slug: str, enabled: bool) -> None:
        reg = source_registry()
        reg.set_enabled(slug, enabled)
        self._settings.sources_enabled[slug] = enabled
        row = self._rows.get(slug)
        if row is not None:
            row.set_enabled_state(enabled)
        self.enabled_changed.emit(slug, enabled)
        self.settings_changed.emit()

    def _on_row_activate(self, slug: str) -> None:
        reg = source_registry()
        # Make-active also enables, so a switched-off source asks its
        # before_enable first. Same defer-out-of-the-toggle rule as
        # _on_row_enable — the radio is visually selected for one tick and
        # rolled back on cancel.
        gate = self._before_enable(slug) if not reg.is_enabled(slug) else None
        if gate is not None:
            QTimer.singleShot(0, lambda: self._gate_activate(slug, gate))
            return
        self._commit_activate(slug)

    def _gate_activate(self, slug: str, gate) -> None:
        """Deferred (possibly modal) gate for making ``slug`` active; roll the
        row's radio back on cancel."""
        if gate():
            self._commit_activate(slug)
        else:
            row = self._rows.get(slug)
            if row is not None:
                row.set_active_state(False)

    def _commit_activate(self, slug: str) -> None:
        reg = source_registry()
        if not reg.is_enabled(slug):
            reg.set_enabled(slug, True)
            self._settings.sources_enabled[slug] = True
            row = self._rows.get(slug)
            if row is not None:
                row.set_enabled_state(True)
        reg.set_active(slug)
        self._settings.active_source = slug
        for r in self._rows.values():
            r.set_active_state(r.slug == slug)
        self.active_changed.emit(slug)
        self.settings_changed.emit()

    def _on_federate_toggle(self, checked: bool) -> None:
        self._ui_sound("toggle_on" if checked else "toggle_off")
        self._settings.federated_search = checked
        self.settings_changed.emit()

    def _on_row_gear(self, slug: str) -> None:
        # Defer the modal past the gear button's click emission (PySide6 +
        # py3.14 segfault guard, see [[feedback-pyside-modal]]).
        QTimer.singleShot(0, lambda: self._do_row_gear(slug))

    def _do_row_gear(self, slug: str) -> None:
        reg = source_registry()
        source = reg.get(slug)
        if source is None:
            return
        # a plugin's source can bring its own setup (local files: the
        # folder, a server's address and login)
        configure = getattr(source, "configure", None)
        if callable(configure):
            configure(self)
            row = self._rows.get(slug)
            if row is not None:
                row.refresh_status()
                row._refresh_dot(reg.is_enabled(slug))
            self._probe_async_sources(only={slug})
            return
        dlg = _GenericSourceDialog(source, self)
        dlg.sign_out_requested.connect(self._sign_out_source)
        dlg.sign_in_requested.connect(self._sign_in_source)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _sign_out_source(self, slug: str) -> None:
        reg = source_registry()
        source = reg.get(slug)
        if source is None:
            return
        try:
            source.sign_out()
        except Exception:
            pass
        row = self._rows.get(slug)
        if row is not None:
            row.refresh_status()
            row._refresh_dot(reg.is_enabled(slug))

    def _sign_in_source(self, slug: str) -> None:
        """Run the source's in-app auth (the import wizard for YT Music) and,
        on success, re-enable + activate it so it's usable immediately. This
        is the recovery path that was missing — signing out used to be a
        one-way trip with no way back in short of restarting tide.

        Deferred: this fires from the gear dialog's [sign in] button emission,
        so opening the wizard inline would be a nested modal-from-click. The
        singleShot lets the gear dialog finish closing first."""
        QTimer.singleShot(0, lambda: self.reauth_source(slug))

    def reauth_source(self, slug: str) -> bool:
        """Public re-auth entry point: run ``slug``'s in-app sign-in flow and
        rewire enable/persist/row state on success. Shared by the gear
        dialog's [sign in] button and the session-expired toast action.
        Returns True iff auth now exists."""
        reg = source_registry()
        source = reg.get(slug)
        if source is None:
            return False
        try:
            ok = bool(source.begin_auth(self))
        except NotSupportedError:
            # sources with their own setup (a server form) sign in from
            # their gear dialog rather than a generic
            # begin_auth — open that instead so the session-expired
            # toast's [sign in] still lands somewhere useful.
            self._do_row_gear(slug)
            ok = bool(source.is_authenticated())
        except Exception:
            ok = False
        if ok:
            reg.set_enabled(slug, True)
            self._settings.sources_enabled[slug] = True
            self.settings_changed.emit()
        row = self._rows.get(slug)
        if row is not None:
            row.refresh_status()
            row.set_enabled_state(reg.is_enabled(slug))
            row._refresh_dot(reg.is_enabled(slug))
        return ok

    # ---------- probes ----------

    def _probe_async_sources(self, new_only: bool = False, only: set | None = None) -> None:
        """Kick off non-blocking probes for sources whose status line
        depends on a network call (MusicSource.probe(): a server's ping, an
        account's profile), so status_text() itself stays free of blocking
        I/O on the GUI thread. Only switched-on sources that are set up get
        one: a probe can refresh a sign-in, and a dead one raises the
        "session expired" toast."""
        reg = source_registry()
        probed = self._probed
        jobs: list[tuple[str, object]] = []
        for source in reg.all():
            slug = source.slug
            if not callable(getattr(source, "probe", None)) or not reg.is_enabled(slug):
                continue
            if (only is not None and slug not in only) or (new_only and slug in probed):
                continue
            try:
                if not source.is_authenticated():
                    continue
            except Exception:
                continue
            probed.add(slug)
            jobs.append((slug, source))
        if not jobs:
            return

        panel = self

        class _Job(QRunnable):
            def __init__(self_inner, slug: str, source) -> None:
                super().__init__()
                self_inner.slug = slug
                self_inner.source = source

            def run(self_inner):
                try:
                    self_inner.source.probe()
                except Exception:
                    pass
                # Queued signal — the only reliable way to reach the GUI
                # thread from a pool thread.
                panel._probe_done.emit(self_inner.slug)

        for slug, source in jobs:
            QThreadPool.globalInstance().start(_Job(slug, source))

    def _on_probe_done(self, slug: str) -> None:
        self.refresh_statuses()
        self._refresh_dot_for(slug)

    def _refresh_dot_for(self, slug: str) -> None:
        row = self._rows.get(slug)
        if row is not None:
            row._refresh_dot(source_registry().is_enabled(slug))

    def refresh_statuses(self) -> None:
        for row in self._rows.values():
            row.refresh_status()

    def bind_settings(self, settings: Settings) -> None:
        """Adopt a different Settings instance after construction.

        ``MainWindow`` instantiates the panel before ``app.py`` attaches the
        real Settings, so we re-bind once the real one is available.
        """
        self._settings = settings
        # Re-sync the federated toggle to the bound settings state.
        self.federate_box.blockSignals(True)
        self.federate_box.setChecked(bool(settings.federated_search))
        self.federate_box.blockSignals(False)
        # the real settings can switch on sources the first probe skipped
        QTimer.singleShot(0, self._probe_async_sources)
