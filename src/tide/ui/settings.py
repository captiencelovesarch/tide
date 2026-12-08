"""The settings page: a page in the main window's stack (tide 4; it
was a modal dialog before), generated from settings_schema.REGISTRY:
tabs → sections → one widget per descriptor kind. Adding an option:
add the Settings field, its OptionDesc, (maybe) a live applier.

The page reads the LIVE Settings object (the old whole-object save
raced the satellite savers). Edits are diffed against a snapshot taken
when the page opens and after every save; save writes ONLY the changed
fields (save_fields) and emits ``committed`` with the changed-key set,
which the window turns into its preset reconcile + run_live_appliers.
preview=True descriptors apply while they are pending and go back on
revert, so a preview never commits by itself.

Commit model: a bar with [revert] [save] shows while anything is
pending. Esc reverts. Leaving the page (any other view) saves, the
same as pressing save; the window owns that half (_close_settings_page).
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import smooth_scroll
from .. import auth, settings as settings_module, theming
from . import choice_rows, settings_schema
from .headings import Heading, line_heading
from . import scale




# ---------------------------------------------------------------------------
# page-side chrome the schema doesn't carry
# ---------------------------------------------------------------------------

# Generated widgets keep their v1 attribute names (tests and muscle
# memory still find dlg.theme_picker etc.). Every REGISTRY key MUST
# have an entry — pinned by the engine tests.
_WIDGET_ATTRS: dict[str, str] = {
    "theme": "theme_picker",
    "theme_picker_show_all": "theme_show_all_toggle",
    "font_family_override": "font_picker",
    "font_size_override_pt": "font_size_spin",
    "text_case_override": "case_picker",
    "ui_scale": "scale_picker",
    "layout": "layout_picker",
    "corner_style": "corner_picker",
    "nav_icon_set": "nav_icons_picker",
    "icon_set": "icon_set_picker",
    "glyph_pack": "glyph_pack_picker",
    "bar_layout": "bar_editor",
    "font_roles": "type_roles_editor",
    "csd_titlebar": "csd_toggle",
    "app_icon": "app_icon_picker",
    "tray_icon": "tray_icon_picker",
    "show_thumbnails": "thumbnails_picker",
    "loading_indicator_style": "loading_picker",
    "home_layout": "home_layout_picker",
    "adaptive_accent": "adaptive_toggle",
    "adaptive_background": "adaptive_bg_toggle",
    "adaptive_background_style": "adaptive_style_picker",
    "adaptive_pulse": "adaptive_pulse_toggle",
    "adaptive_text_contrast": "adaptive_text_contrast_toggle",
    "motion": "motion_picker",
    "text_transition": "text_transition_picker",
    "art_transition": "art_transition_picker",
    "lyrics_size": "lyrics_size_picker",
    "lyrics_layout": "lyrics_layout_picker",
    "lyrics_sweep": "lyrics_sweep_picker",
    "lyrics_list_sweep": "lyrics_list_sweep_toggle",
    "lyrics_word_timing": "lyrics_word_timing_picker",
    "lyrics_unison": "lyrics_unison_toggle",
    "lyrics_betterlyrics": "lyrics_betterlyrics_toggle",
    "lyrics_netease": "lyrics_netease_toggle",
    "lyrics_offset_ms": "lyrics_offset_spin",
    "ui_sounds_enabled": "ui_sounds_toggle",
    "output_device": "output_device_picker",
    "audio_device": "audio_device_picker",
    "visualizer_layout": "vis_layout_picker",
    "visualizer_tile_1": "vis_tile1_picker",
    "visualizer_tile_2": "vis_tile2_picker",
    "visualizer_tile_3": "vis_tile3_picker",
    "visualizer_tile_4": "vis_tile4_picker",
    "visualizer_classic": "vis_classic_picker",
    "visualizer_look": "vis_look_picker",
    "visualizer_flash": "vis_flash_picker",
    "visualizer_trails": "vis_trails_toggle",
    "visualizer_ripple": "vis_ripple_toggle",
    "visualizer_deck_span": "vis_span_picker",
    "visualizer_bars": "vis_bars_picker",
    "visualizer_caption": "vis_caption_toggle",
    "visualizer_fps": "vis_fps_picker",
    "prefetch_hover": "prefetch_hover_toggle",
    "prefetch_warm_results": "prefetch_warm_picker",
    "radio_mix": "radio_mix_picker",
    "preserve_pitch": "preserve_pitch_toggle",
    "fade_on_pause": "fade_on_pause_toggle",
    "check_updates": "check_updates_toggle",
    "report_plays": "report_plays_toggle",
    "discord_enabled": "discord_enabled_toggle",
    "discord_lyrics_enabled": "discord_lyrics_toggle",
    "discord_censor": "discord_censor_toggle",
    "discord_show_paused": "discord_paused_toggle",
    "discord_show_progress": "discord_progress_toggle",
    "discord_status_display": "discord_status_picker",
    "discord_links": "discord_links_toggle",
    "discord_hide_local": "discord_hide_local_toggle",
    "discord_hidden": "discord_hidden_toggle",
    "discord_activity_type": "discord_activity_picker",
    "discord_details_template": "discord_line1_edit",
    "discord_state_template": "discord_line2_edit",
    "discord_app_id": "discord_app_id_edit",
    "mini_mode_default": "mini_default_toggle",
    "mini_backdrop_style": "mini_backdrop_picker",
    "mini_progress_style": "mini_progress_picker",
    "mini_ticker": "mini_ticker_toggle",
    "mini_zen": "mini_zen_toggle",
    "mini_pulse": "mini_pulse_toggle",
    "mini_pulse_resize": "mini_pulse_resize_toggle",
    "mini_show_visualizer": "mini_vis_toggle",
    "fullscreen_backdrop_style": "fs_backdrop_picker",
    "fullscreen_pulse": "fs_pulse_toggle",
    "fullscreen_visualizer": "fs_vis_picker",
}

# Choice rows that change while the dialog is open (a headset plugged in):
# the combo reads its rows again each time its list drops down.
_REREAD_ON_OPEN: frozenset[str] = frozenset({"output_device"})


# the words a row was written with, kept next to the text it shows so a
# change of text case can say them again
_RAW = Qt.UserRole + 7

# choices whose labels are names, not tide's words: shown as written
_NAME_CHOICES = frozenset({"theme", "layout"})
# choices that mix one of tide's rows ("auto") with names (devices)
_FIRST_ROW_ONLY = frozenset({"output_device", "audio_device"})


def _row_said(key: str, value, label: str) -> bool:
    """Is this choice row tide's words (cased with the theme) or a name?"""
    if key in _NAME_CHOICES:
        return False
    if key in _FIRST_ROW_ONLY or key == "text_case_override":
        # the case modes name themselves ("UPPERCASE"); devices are names
        return value == ""
    return True


def _add_row(combo: QComboBox, value, label: str, said: bool = True,
             *args) -> None:
    """One combo row. tide's words get the case in force and are kept so
    a text-case change re-cases them; a name is shown as written. The
    stored value (item data) is never touched. A label's second line is
    its description, shown under the name in the open list
    (``choice_rows``)."""
    if not said:
        choice_rows.add(combo, label, value)
        return
    i = choice_rows.add(combo, theming.phrase(label, *args), value)
    combo.setItemData(i, (label, args), _RAW)


def _recase_rows(combo: QComboBox) -> None:
    for i in range(combo.count()):
        raw = combo.itemData(i, _RAW)
        if not raw:
            continue
        choice_rows.set_shown(combo, i, theming.phrase(raw[0], *raw[1]))


class _RereadCombo(QComboBox):
    """A combo whose rows come from a provider that is asked again every
    time the list opens. The pick survives; a device that dropped off the
    list stays as the current row until something else is chosen."""

    def __init__(self, rows, key: str = "") -> None:
        super().__init__()
        self._rows = rows
        self._key = key

    def _raw_label(self, i: int) -> str:
        raw = self.itemData(i, _RAW)
        return raw[0] if raw else self.itemText(i)

    def reread(self) -> None:
        rows = list(self._rows())
        current = self.currentData()
        current_label = self._raw_label(self.currentIndex())
        have = [(self.itemData(i), self._raw_label(i))
                for i in range(self.count())]
        if rows == have:
            return
        if current is not None and current not in {v for v, _l in rows}:
            rows.append((current, current_label))
        blocked = self.blockSignals(True)
        try:
            self.clear()
            for value, label in rows:
                _add_row(self, value, label,
                         _row_said(self._key, value, label))
            idx = self.findData(current)
            if idx >= 0:
                self.setCurrentIndex(idx)
        finally:
            self.blockSignals(blocked)

    def showPopup(self) -> None:
        self.reread()
        super().showPopup()


# Spin-box tuning for int descriptors (range / suffix / zero label).
_INT_SPECS: dict[str, dict] = {
    "font_size_override_pt": {
        "min": 0, "max": 24, "suffix": " pt", "special": "theme default",
    },
    "lyrics_offset_ms": {
        "min": -2000, "max": 2000, "suffix": " ms",
    },
}

# Line-edit tuning for str descriptors (placeholder / secret echo).
_STR_SPECS: dict[str, dict] = {
    "discord_app_id": {"placeholder": "tide's own"},
    "discord_details_template": {"placeholder": "{title}"},
    "discord_state_template": {"placeholder": "{artists} · {album}"},
}

# Controller key → dependent keys enabled only while the controller
# is on.
_ENABLE_RULES: dict[str, tuple[str, ...]] = {
    "adaptive_background": ("adaptive_background_style", "adaptive_pulse"),
    "mini_pulse": ("mini_pulse_resize",),
}

# Keys whose change reshapes the DIALOG, not the app (neither `live`
# nor `preview`): key → niladic method run right after the pending
# diff is recorded.
_CHANGE_HOOKS: dict[str, str] = {
    "theme_picker_show_all": "refresh_theme_choices",
}

# kind == "custom" widget builders: key → callable(dialog) -> QWidget.
# The widget speaks a small contract (2.3): ``value()`` returns the
# storage form, ``set_value(raw)`` loads one, ``normalize(raw)`` maps a
# stored value to the storage form, and a ``changed`` signal fires on
# user edits. Lazy imports keep this module's import light.
def _bar_editor(dialog):
    from .bar_customizer import make_settings_editor
    return make_settings_editor(dialog)


def _type_roles(dialog):
    from .appearance_pickers import build_type_roles_editor
    return build_type_roles_editor(dialog)


def _icon_sets(dialog):
    from .appearance_pickers import build_icon_set_picker
    return build_icon_set_picker(dialog)


CUSTOM_BUILDERS: dict[str, object] = {
    "bar_layout": _bar_editor,
    "font_roles": _type_roles,
    "icon_set": _icon_sets,
}


def _narrow_combo(combo: QComboBox) -> None:
    """Size a combo by a short prototype, not its longest row, so a
    long label never makes the page wider than a narrow window."""
    combo.setSizeAdjustPolicy(
        QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(14)


def _dim(label: QLabel) -> QLabel:
    label.setProperty("class", "dim")
    label.setWordWrap(True)
    return label


# buttons plugins add to the page (ctx.ui.add_settings_button), each
# {"section", "label", "tooltip", "fn"}: tide powertools' editors live in
# "power tools" and "shortcuts". fn(dialog) runs a turn after the click.
PLUGIN_BUTTONS: list[dict] = []


def add_plugin_button(section: str, label: str, fn, tooltip: str = "") -> dict:
    entry = {"section": section, "label": label, "tooltip": tooltip, "fn": fn}
    PLUGIN_BUTTONS.append(entry)
    return entry


def remove_plugin_button(entry: dict) -> None:
    if entry in PLUGIN_BUTTONS:
        PLUGIN_BUTTONS.remove(entry)


def _plugins_moved() -> QLabel:
    label = theming.say(
        QLabel(), "plugins live in the store now: the plugins button in the "
        "rail, above settings. their settings are on each plugin's page.")
    label.setProperty("class", "dim")
    label.setWordWrap(True)
    return label


def _page(*items) -> QScrollArea:
    """One tab page: a scrollable column of widgets/layouts, so no
    section is ever buried a full page-scroll away."""
    content = QWidget()
    col = QVBoxLayout(content)
    col.setContentsMargins(6, 10, 6, 10)
    col.setSpacing(12)
    for item in items:
        if isinstance(item, QWidget):
            col.addWidget(item)
        else:
            col.addLayout(item)
    col.addStretch(1)
    scroll = QScrollArea()
    smooth_scroll.install(scroll)
    scroll.setWidget(content)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.NoFrame)
    # a last resort: the wide editors scroll on their own (_SideScroll),
    # so this only shows at a scale nothing else fits either
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    return scroll


# custom editors that are grids or strips, wider than any other row:
# in a narrow window these scroll sideways on their own instead of
# pushing the whole page wider than the window
_SIDE_SCROLL_KEYS = frozenset({"font_roles", "bar_layout"})


class _SideScroll(QScrollArea):
    """A wide editor that scrolls sideways when the page is narrower
    than it. Always as tall as the editor (plus the scrollbar while
    one shows), never taller."""

    def __init__(self, inner: QWidget) -> None:
        super().__init__()
        self.setWidget(inner)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(),
                           self.sizePolicy().Policy.Fixed)
        self._narrow = False

    def _height(self) -> int:
        inner = self.widget()
        h = max(inner.minimumSizeHint().height(), inner.sizeHint().height())
        if self._narrow:
            h += self.horizontalScrollBar().sizeHint().height()
        return h

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.widget().sizeHint().width(), self._height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(min(160, self.widget().minimumSizeHint().width()),
                     self._height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        narrow = event.size().width() < self.widget().minimumSizeHint().width()
        if narrow != self._narrow:
            self._narrow = narrow
            self.updateGeometry()
        super().resizeEvent(event)


class _WrapRow(QWidget):
    """A field and its extras (a browse button, the ·per personality·
    marker): one line when it fits, the extras under the field when it
    doesn't. Its minimum width is the narrow form, so a marker never
    makes the page wider than the window."""

    def __init__(self, field: QWidget, extras: list[QWidget]) -> None:
        super().__init__()
        self._field = field
        self._box = QBoxLayout(QBoxLayout.LeftToRight, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(8)
        self._box.addWidget(field, stretch=1)
        self._extras = QHBoxLayout()
        self._extras.setSpacing(8)
        for extra in extras:
            self._extras.addWidget(extra)
        self._box.addLayout(self._extras)
        self._box.setAlignment(self._extras, Qt.AlignLeft)

    def _wide_width(self) -> int:
        # the field's preferred width: a wide editor (_SideScroll) gets
        # its whole grid before a marker may sit beside it
        return (self._field.sizeHint().width() + self._box.spacing()
                + self._extras.sizeHint().width())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = super().minimumSizeHint()
        narrow = max(self._field.minimumSizeHint().width(),
                     self._extras.minimumSize().width())
        return QSize(narrow, hint.height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        want = (QBoxLayout.LeftToRight
                if event.size().width() >= self._wide_width()
                else QBoxLayout.TopToBottom)
        if self._box.direction() != want:
            self._box.setDirection(want)
            self.updateGeometry()
        super().resizeEvent(event)


class SettingsPage(QWidget):
    """Every option on one page, generated from the descriptor table.
    Saves the field-diff on save (or when you leave the page); previews
    go back on revert."""

    # The changed-key tuple of a save, for the window's live-apply
    # chain. Emitted on every save, even an empty one.
    committed = Signal(tuple)
    # True while something is pending (the bar is up).
    dirty_changed = Signal(bool)

    # The descriptors that live-preview while pending, pinned against
    # schema preview flags in tests. Everything here must have a branch
    # in _apply_preview AND a revert in _revert_previews.
    PREVIEW_KEYS = frozenset({
        "theme",
        "font_family_override",
        "font_size_override_pt",
        "text_case_override",
        "show_thumbnails",
        "layout",
    })

    def __init__(self, current_settings: settings_module.Settings, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")

        # The LIVE settings object; save writes changed fields onto it.
        self._settings = current_settings
        self._defaults = settings_module.Settings()
        self._descs = settings_schema.REGISTRY
        self._by_key = settings_schema.by_key()

        self._widgets: dict[str, QWidget] = {}
        self._preset_markers: dict[str, QLabel] = {}
        self._pending: dict[str, object] = {}
        self._originals: dict[str, object] = {}
        self._accepted_changes: tuple[str, ...] = ()
        self._populating = False
        self._dirty = False
        # A strip-builder pick made while the LAYOUT is only a preview
        # parks here — save lands layout + bar together, revert drops
        # both.
        self._pending_strip_overrides: dict | None = None
        self._pending_strip_base = ""

        # Preview snapshot — what revert puts back.
        self._take_snapshot()

        self._build_ui()
        self._populate()
        self._update_bar()

        # Manual session refresh reports through a window signal (worker
        # + dedup live on MainWindow). Qt drops the connection with the
        # page — no teardown bookkeeping.
        win = self._find_main_window()
        if win is not None:
            win.session_refresh_finished.connect(self._on_refresh_session_finished)

    # ---------- generated build ----------

    def _build_ui(self) -> None:
        section_order: dict[str, list[str]] = {
            tab: [] for tab in settings_schema.TABS
        }
        forms: dict[tuple[str, str], QFormLayout] = {}
        # tab index -> the words it was written with, re-said on a case change
        self._tab_words: dict[int, str] = {}
        for desc in self._descs:
            widget = self._make_widget(desc)
            self._widgets[desc.key] = widget
            setattr(self, _WIDGET_ATTRS[desc.key], widget)
            slot = (desc.tab, desc.section)
            form = forms.get(slot)
            if form is None:
                form = QFormLayout()
                # a narrow window puts the widget under its label
                # instead of pushing the page wider than the window
                form.setRowWrapPolicy(QFormLayout.WrapLongRows)
                forms[slot] = form
                section_order[desc.tab].append(desc.section)
            row = self._compose_row(desc, widget)
            if desc.kind == "bool":
                form.addRow("", row)     # the toggle carries its own label
            else:
                form.addRow(theming.say(QLabel(), f"{desc.label}:"), row)

        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        # documentMode's tab-bar base line is drawn by Fusion from the
        # unthemed palette — a pure-white hairline on dark themes.
        tabs.tabBar().setDrawBase(False)
        for tab in settings_schema.TABS:
            items: list = list(self._tab_prelude(tab))
            for section in section_order[tab]:
                items.append(Heading(section, 34))
                items.extend(self._section_prelude(tab, section))
                items.append(forms[(tab, section)])
                items.extend(self._section_chrome(tab, section))
            items.extend(self._tab_chrome(tab))
            tabs.addTab(_page(*items), theming.phrase(tab))
            self._tab_words[tabs.count() - 1] = tab
        # Plugins moved to the store page in 3.0 (ui/store_view.py), their
        # settings with them. The tab stays one line long so people who
        # look here find them.
        tabs.addTab(_page(_plugins_moved()), theming.phrase("plugins"))
        self._tab_words[tabs.count() - 1] = "plugins"
        # About is page chrome, not options — its own quiet tab.
        tabs.addTab(_page(*self._about_items()), theming.phrase("about"))
        self._tab_words[tabs.count() - 1] = "about"
        tabs.tabBar().setUsesScrollButtons(True)
        tabs.tabBar().setExpanding(False)
        # a narrow window scrolls the tabs; the themes style tool buttons
        # in a way that drops Qt's arrows, so the scrollers say it in text
        for btn in tabs.tabBar().findChildren(QToolButton):
            arrow = {"ScrollLeftButton": "‹",
                     "ScrollRightButton": "›"}.get(btn.objectName())
            if arrow:
                btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
                btn.setText(arrow)
                # Qt gives a scroller 16px; the themes' button padding
                # would leave no room for the arrow
                btn.setStyleSheet("padding: 0px;")
        # no torn-tab zigzag on a scrolled bar (Qt's default, unthemed)
        tabs.tabBar().setStyleSheet("QTabBar::tear { width: 0px; border: none; }")
        self._tabs = tabs

        self.heading = Heading("settings")

        # The pending bar: up while something differs from the last
        # save. Buttons are deferred out of the click emission: a save
        # can restyle the whole window (a personality flip).
        self.save_btn = theming.say(QPushButton(), "save")
        self.save_btn.clicked.connect(
            lambda: QTimer.singleShot(0, self._on_save))
        self.revert_btn = theming.say(QPushButton(), "revert")
        theming.say(self.revert_btn,
                    "put back everything since the last save (esc)",
                    setter="setToolTip")
        self.revert_btn.clicked.connect(
            lambda: QTimer.singleShot(0, self.revert))
        self.bar_label = _dim(theming.say(
            QLabel(), "unsaved changes. leaving settings saves them."))
        bar = QFrame()
        bar.setObjectName("settingsBar")
        bar_row = QHBoxLayout(bar)
        # a filled strip now (_base.qss), so its text needs room from the edge
        bar_row.setContentsMargins(12, 6, 6, 6)
        bar_row.setSpacing(8)
        bar_row.addWidget(self.bar_label, stretch=1)
        bar_row.addWidget(self.revert_btn)
        bar_row.addWidget(self.save_btn)
        self.pending_bar = bar

        root = QVBoxLayout(self)
        self._root = root
        root.setContentsMargins(24, 18, 24, 14)
        root.setSpacing(10)
        root.addWidget(self.heading)
        root.addWidget(tabs, stretch=1)
        root.addWidget(bar)
        # tab names and combo rows aren't widgets say() can follow
        theming.manager().theme_changed.connect(self._recase_chrome)

    def _recase_chrome(self, _theme=None) -> None:
        for index, word in self._tab_words.items():
            now = theming.phrase(word)
            if self._tabs.tabText(index) != now:
                self._tabs.setTabText(index, now)
        for combo in self.findChildren(QComboBox):
            _recase_rows(combo)

    def _make_widget(self, desc: settings_schema.OptionDesc) -> QWidget:
        kind = desc.kind
        if kind == "bool":
            w: QWidget = theming.say(QCheckBox(), desc.label)
            w.toggled.connect(
                lambda _on=False, k=desc.key: self._on_option_changed(k))
        elif kind == "choice":
            if desc.key in _REREAD_ON_OPEN:
                w = _RereadCombo(lambda d=desc: self._choice_rows(d), desc.key)
            else:
                w = QComboBox()
            smooth_scroll.leave_wheel(w)
            _narrow_combo(w)
            for value, label in self._choice_rows(desc):
                _add_row(w, value, label, _row_said(desc.key, value, label))
            w.currentIndexChanged.connect(
                lambda _i=0, k=desc.key: self._on_option_changed(k))
        elif kind == "int":
            spec = _INT_SPECS.get(desc.key, {})
            w = smooth_scroll.leave_wheel(QSpinBox())
            w.setRange(int(spec.get("min", 0)), int(spec.get("max", 9999)))
            if spec.get("special"):
                theming.say(w, spec["special"], setter="setSpecialValueText")
            if spec.get("suffix"):
                w.setSuffix(spec["suffix"])
            w.valueChanged.connect(
                lambda _v=0, k=desc.key: self._on_option_changed(k))
        elif kind == "str":
            spec = _STR_SPECS.get(desc.key, {})
            w = QLineEdit()
            if spec.get("placeholder"):
                theming.say(w, spec["placeholder"],
                            setter="setPlaceholderText")
            if spec.get("password"):
                w.setEchoMode(QLineEdit.Password)
            w.textChanged.connect(
                lambda _t="", k=desc.key: self._on_option_changed(k))
        elif kind == "font":
            w = self._build_font_picker(desc)
        elif kind == "custom":
            builder = CUSTOM_BUILDERS.get(desc.key)
            if builder is None:
                raise KeyError(
                    f"{desc.key}: custom kind with no registered builder")
            w = builder(self)
            sig = getattr(w, "changed", None)
            if sig is not None:
                sig.connect(lambda *_a, k=desc.key: self._on_option_changed(k))
        else:
            raise ValueError(f"{desc.key}: unknown kind {kind!r}")
        if desc.tooltip:
            theming.say(w, desc.tooltip, setter="setToolTip")
        return w

    # ---------- personality-aware theme picking ----------

    def _choice_rows(self, desc: settings_schema.OptionDesc):
        """``settings_schema.resolve_choices`` for every descriptor but
        ``theme``, which is narrowed to the active personality (the
        schema keeps the whole catalog; the narrowing needs a Settings
        object it doesn't have)."""
        if desc.key == "theme":
            return self._theme_rows()
        return settings_schema.resolve_choices(desc)

    def _show_all_themes(self) -> bool:
        """The checkbox once it exists; the stored preference while the
        theme combo is being built (theme comes first in registry
        order)."""
        w = self._widgets.get("theme_picker_show_all")
        if w is not None:
            return bool(w.isChecked())
        return bool(getattr(self._settings, "theme_picker_show_all", False))

    def _theme_rows(self, selected: str = ""):
        """The theme combo's rows for the current personality +
        show-all state. Kept whatever their aesthetic: the opening
        theme and the pick in flight (see theme_choices_for for why).
        The pick is read from the pending diff, not the combo, so a
        mid-dialog personality flip — which clears the diff and
        re-bases the snapshot — doesn't drag the outgoing theme into
        the incoming list.
        """
        return settings_schema.theme_choices_for(
            str(getattr(self._settings, "preset", "") or ""),
            show_all=self._show_all_themes(),
            keep=(self._initial_theme,
                  str(self._pending.get("theme") or ""),
                  selected),
        )

    def refresh_theme_choices(self, select: str = "") -> None:
        """Rebuild the theme combo in place — the show-all hook, and
        how a freshly saved theme joins the list. ``select`` names a
        slug to land on; otherwise the current pick is kept. Runs under
        the populate guard so re-adding rows can never fire a theme
        preview."""
        combo = self._widgets.get("theme")
        if combo is None:
            return
        pending = str(self._pending.get("theme") or "")
        rows = self._theme_rows(selected=select)
        self._populating = True
        try:
            combo.clear()
            for value, label in rows:
                _add_row(combo, value, label, False)    # theme names
            # Requested slug, else the pick in flight, else the opening
            # theme — landing anywhere else would turn a list rebuild
            # into a theme change nobody asked for.
            idx = -1
            for candidate in (select, pending, self._initial_theme):
                idx = combo.findData(candidate) if candidate else -1
                if idx >= 0:
                    break
            if idx >= 0:
                combo.setCurrentIndex(idx)
        finally:
            self._populating = False

    def _compose_row(self, desc: settings_schema.OptionDesc,
                     widget: QWidget) -> QWidget:
        """The widget plus its row chrome: per-key extras (help buttons)
        and the ·per personality· marker for STASH_FIELDS descriptors."""
        if desc.key in _SIDE_SCROLL_KEYS:
            widget = _SideScroll(widget)
        extras: list[QWidget] = []
        if desc.key == "font_family_override":
            # 2.3: the live browser — search, each face in itself, a sample.
            self.font_browse_btn = theming.say(QPushButton(), "browse  →")
            self.font_browse_btn.setFlat(True)
            theming.say(self.font_browse_btn,
                        "search every font, each drawn in its own face, "
                        "with a sample line", setter="setToolTip")
            self.font_browse_btn.clicked.connect(
                lambda: QTimer.singleShot(0, self._open_font_browser))
            extras.append(self.font_browse_btn)
        marker: QLabel | None = None
        if desc.per_preset:
            marker = theming.say(QLabel(), "per personality")
            marker.setProperty("class", "dim")
            theming.say(marker,
                        "each personality keeps its own value", setter="setToolTip")
            self._preset_markers[desc.key] = marker
        if not extras and marker is None:
            return widget
        if marker is not None:
            extras.append(marker)
        return _WrapRow(widget, extras)

    def _open_font_browser(self) -> None:
        from .appearance_pickers import FontBrowser
        desc = self._by_key["font_family_override"]
        current = str(self._read_value(desc) or "")
        browser = FontBrowser(current, parent=self)
        browser.picked.connect(lambda fam: self._set_widget_value(desc, fam))
        self._font_browser = browser
        browser.show_under(self.font_browse_btn)

    def _build_font_picker(self, desc: settings_schema.OptionDesc) -> QComboBox:
        """The v1 full-family font picker: every system family in its
        own face, bundled fonts pinned up top, editable."""
        picker = smooth_scroll.leave_wheel(QComboBox())
        _narrow_combo(picker)
        _add_row(picker, "", "from theme")
        for f in ("IBM Plex Mono", "JetBrains Mono", "Inter"):
            _add_row(picker, f, "{} (bundled)", True, f)
        try:
            from PySide6.QtGui import QFont, QFontDatabase
            from PySide6.QtWidgets import QListView

            def _preview_font(family: str) -> QFont:
                # Pin the size so a display face can't blow up row heights.
                font = QFont(family)
                font.setPointSize(10)
                return font

            existing = {picker.itemData(i) for i in range(picker.count())}
            for i in range(1, picker.count()):
                picker.setItemData(
                    i, _preview_font(picker.itemData(i)), Qt.FontRole
                )
            latin = QFontDatabase.WritingSystem.Latin
            for f in sorted(QFontDatabase.families()):
                if f in existing or f.startswith("."):
                    continue    # dupes + private system faces
                systems = QFontDatabase.writingSystems(f)
                if systems and latin not in systems:
                    # Symbol/emoji/CJK-only faces are useless as a UI
                    # font, and rendering their names in themselves is a
                    # fallback stress test Qt has been seen to lose.
                    continue
                picker.addItem(f, f)
                picker.setItemData(
                    picker.count() - 1, _preview_font(f), Qt.FontRole
                )
            # One prototype row sizes the whole popup. Without this,
            # every app restyle re-measured EVERY row in its own font —
            # the layout storm a real session died inside.
            view = picker.view()
            if isinstance(view, QListView):
                view.setUniformItemSizes(True)
        except Exception:
            pass
        # Editable so any family can be pasted. Typed names apply on
        # save; picked rows apply live.
        picker.setEditable(True)
        picker.setInsertPolicy(QComboBox.NoInsert)
        picker.currentIndexChanged.connect(
            lambda _i=0, k=desc.key: self._on_option_changed(k))
        # a typed family name applies on save; the bar has to show it's
        # pending all the same
        picker.editTextChanged.connect(lambda _t="": self._update_bar())
        return picker

    # ---------- page chrome (hand-built, non-descriptor surfaces) ----------

    def _tab_prelude(self, tab: str) -> list:
        if tab == "appearance":
            # Personality leads — everything below is a detail of it.
            return self._personality_chrome()
        if tab == "sources":
            return [_dim(theming.say(
                QLabel(),
                "sign-ins, folders and per-source on/off switches live "
                "on the sources page (the nav rail's [source] tab). a "
                "plugin's sources keep their knobs on its plugin page."
            ))]
        return []

    def _section_prelude(self, tab: str, section: str) -> list[QWidget]:
        if (tab, section) == ("windows", "mini player"):
            mini_key = self._binding_text("mini_mode", "ctrl+m")
            # key names go in the text (not as arguments) so "normal"
            # writes them as keys: Ctrl+M
            opener = ("clicking the now-playing art"
                      + (f" or {mini_key}" if mini_key else ""))
            self.mini_blurb = _dim(theming.say(
                QLabel(),
                f"the small frameless window. open it by {opener}. "
                "everything here is also on the mini's own right-click menu."
            ))
            return [self.mini_blurb]
        return []

    def _section_chrome(self, tab: str, section: str) -> list:
        if (tab, section) == ("integrations", "play reporting"):
            report_explainer = _dim(theming.say(
                QLabel(),
                "on: when a song starts, tide sends the same play event the "
                "yt music web player sends. it goes to your own account and "
                "nowhere else, and your history and recommendations pick up "
                "what you play in tide. off: tide reports nothing, and the "
                "only traffic is fetching the music."
            ))
            self.taste_btn = theming.say(QPushButton(),
                                         "tune recommendations  →")
            self.taste_btn.setFlat(True)
            self.taste_btn.clicked.connect(self._on_open_taste)
            taste_blurb = _dim(theming.say(
                QLabel(),
                "pick the artists youtube music should treat as your taste. "
                "this steers home shelves and radio."
            ))
            col = QVBoxLayout()
            col.setSpacing(6)
            col.addWidget(report_explainer)
            col.addSpacing(8)
            col.addWidget(self.taste_btn, alignment=Qt.AlignLeft)
            col.addWidget(taste_blurb)
            return [col]
        return []

    def _tab_chrome(self, tab: str) -> list:
        if tab == "appearance":
            return self._power_tool_chrome()
        if tab == "playback":
            fx_heading = Heading("audio fx", 34)
            fx_key = self._binding_text("view_audio_fx", "ctrl+8")
            fx_open = (f"open the full panel with {fx_key} (or the [fx] nav "
                       "tab)" if fx_key
                       else "open the full panel from the [fx] nav tab")
            self.fx_blurb = _dim(theming.say(
                QLabel(),
                "10-band eq + reverb + loudness norm + the rest of the rack.\n"
                f"{fx_open}, or use the [fx] popover on the now-playing strip."
            ))
            self.audio_fx_open_btn = theming.say(QPushButton(),
                                                 "open audio fx panel  →")
            self.audio_fx_open_btn.clicked.connect(self._on_open_audio_fx)
            col = QVBoxLayout()
            col.setSpacing(6)
            col.addWidget(self.fx_blurb)
            col.addWidget(self.audio_fx_open_btn, alignment=Qt.AlignLeft)
            return [fx_heading, col]
        if tab == "sources":
            session_heading = Heading("youtube music session", 34)
            self.refresh_session_btn = theming.say(QPushButton(),
                                                   "refresh session")
            self.refresh_session_btn.clicked.connect(self._on_refresh_session)
            # Inline state row: at rest → "checking browsers…" → outcome.
            # The window also toasts; the row keeps the answer next to
            # the button that asked.
            self.refresh_session_status = _dim(QLabel(self._session_state_text()))
            refresh_key = self._binding_text("refresh_session", "ctrl+shift+r")
            key_line = (f" {refresh_key} does the same thing without opening "
                        "settings." if refresh_key else "")
            self.session_blurb = _dim(theming.say(
                QLabel(),
                "pulls fresh cookies from whichever browser is still signed "
                "in to youtube music. use it when tide shows signed-out "
                "results because the saved session expired."
                f"{key_line}"
            ))
            self.sign_out_btn = theming.say(QPushButton(),
                                            "sign out + re-import session")
            self.sign_out_btn.clicked.connect(self._on_sign_out)
            session_row = QHBoxLayout()
            session_row.addWidget(self.refresh_session_btn)
            session_row.addWidget(self.refresh_session_status, stretch=1)
            col = QVBoxLayout()
            col.setSpacing(6)
            col.addLayout(session_row)
            col.addWidget(self.session_blurb)
            col.addSpacing(8)
            col.addWidget(self.sign_out_btn, alignment=Qt.AlignLeft)
            return [session_heading, col]
        return []

    def _power_tool_chrome(self) -> list:
        """Power-tool launchers + the shortcuts section: the strip builder,
        and whatever plugins add (tide powertools: the theme, glyph and
        keymap editors). Every open is DEFERRED out of the click emission:
        plugin buttons through _run_plugin_button's singleShot,
        open_strip_builder internally."""
        tools_heading = Heading("power tools", 34)
        tools_blurb = _dim(theming.say(
            QLabel(),
            "the strip builder, and any editors your plugins add. they "
            "preview as you go, no config files needed."
        ))
        self.strip_builder_btn = theming.say(QPushButton(), "strip builder  →")
        theming.say(self.strip_builder_btn,
                    "build your player bar: pick a variant per slot with a "
                    "live miniature preview", setter="setToolTip")
        self.strip_builder_btn.clicked.connect(self._on_open_strip_builder)
        self.plugin_buttons: dict[str, QPushButton] = {}
        tools_row = QHBoxLayout()
        tools_row.setSpacing(8)
        tools_row.addWidget(self.strip_builder_btn)
        for btn in self._plugin_buttons("power tools"):
            tools_row.addWidget(btn)
        tools_row.addStretch(1)
        tools_col = QVBoxLayout()
        tools_col.setSpacing(6)
        tools_col.addWidget(tools_blurb)
        tools_col.addLayout(tools_row)
        if not any(e["section"] == "power tools" for e in PLUGIN_BUTTONS):
            tools_col.addWidget(_dim(theming.say(
                QLabel(),
                "the theme, glyph and keymap editors come with the tide "
                "powertools plugin, in the store.")))

        shortcuts_heading = Heading("shortcuts", 34)
        shortcuts_blurb = _dim(theming.say(
            QLabel(),
            "every keyboard shortcut can be rebound. both personalities "
            "use the same keys."
        ))
        sc_col = QVBoxLayout()
        sc_col.setSpacing(6)
        sc_col.addWidget(shortcuts_blurb)
        for btn in self._plugin_buttons("shortcuts"):
            sc_col.addWidget(btn, alignment=Qt.AlignLeft)
        return [tools_heading, tools_col, shortcuts_heading, sc_col]

    def _plugin_buttons(self, section: str) -> list[QPushButton]:
        out = []
        for entry in PLUGIN_BUTTONS:
            if entry["section"] != section:
                continue
            btn = theming.say(QPushButton(), f"{entry['label']}  →")
            if entry["tooltip"]:
                theming.say(btn, entry["tooltip"], setter="setToolTip")
            # deferred past the click emission ([[feedback-pyside-modal]])
            btn.clicked.connect(lambda _c=False, e=entry: self._run_plugin_button(e))
            self.plugin_buttons[entry["label"]] = btn
            out.append(btn)
        return out

    def _run_plugin_button(self, entry: dict) -> None:
        self._tool_sound("modal_open")
        QTimer.singleShot(0, lambda: entry["fn"](self))

    # ---------- personality (v2.0 phase 4 — the settings re-pick route) ----

    def _personality_chrome(self) -> list:
        """The "personality" section: a quick flip and the door back
        to the chooser. Deliberately NOT a descriptor: ``preset`` may
        only move through presets.apply_preset (stash outgoing,
        restore incoming, managers in contract order) — the accept
        diff's generic setattr would leave ``settings.preset`` naming
        a personality nothing ever applied, holding the other one's
        stash. So: dialog chrome, committing through the same
        app.commit_personality_choice as the wizard and chooser."""
        heading = Heading("personality", 34)
        blurb = _dim(theming.say(
            QLabel(),
            "tide is two players sharing one library. each side keeps "
            "its own theme, layout, glyphs and tweaks, so switching "
            "back finds them as you left them."
        ))
        self.personality_picker = smooth_scroll.leave_wheel(QComboBox())
        _narrow_combo(self.personality_picker)
        theming.say(self.personality_picker,
                    "flips the whole look at once: theme, layout, motion, "
                    "corners, nav icons, backdrops, sounds and glyphs.",
                    setter="setToolTip")
        self.personality_picker.activated.connect(self._on_personality_picked)
        self._sync_personality_picker()
        self.chooser_btn = theming.say(QPushButton(), "choose your tide  →")
        theming.say(self.chooser_btn,
                    "opens the full-screen chooser, both looks side by "
                    "side.", setter="setToolTip")
        self.chooser_btn.clicked.connect(self._on_open_chooser)
        row = QHBoxLayout()
        row.setSpacing(8)
        # stretches, so the blurb in each row shows whole when there's
        # room and shortens only in a narrow window
        row.addWidget(self.personality_picker, stretch=1)
        row.addWidget(self.chooser_btn)
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(blurb)
        col.addLayout(row)
        return [heading, col]

    def _sync_personality_picker(self) -> None:
        """(Re)build the flip picker's rows, signals blocked — only a
        user activation may start a flip."""
        from .. import presets
        from .chooser import PANE_ORDER
        picker = self.personality_picker
        blocked = picker.blockSignals(True)
        try:
            picker.clear()
            for preset_id in PANE_ORDER:
                definition = presets.BUILTINS[preset_id]
                _add_row(picker, preset_id,
                         f"{definition.label}\n{definition.blurb}")
            active = str(getattr(self._settings, "preset", "") or "")
            idx = picker.findData(active)
            if idx < 0:
                # Pre-adoption / hand-edited config: don't claim a
                # personality the app never applied. The row goes away
                # on the first real pick.
                picker.insertItem(0, theming.phrase("— not picked yet —"), "")
                picker.setItemData(0, ("— not picked yet —", ()), _RAW)
                idx = 0
            picker.setCurrentIndex(idx)
        finally:
            picker.blockSignals(blocked)

    def _on_personality_picked(self, index: int) -> None:
        preset_id = str(self.personality_picker.itemData(index) or "")
        if not preset_id or preset_id == str(
                getattr(self._settings, "preset", "") or ""):
            return      # re-picking what's already on is not a flip
        # A flip restyles and rebuilds slots — get off the combo's
        # activated emission first, like every restyle/modal path here.
        QTimer.singleShot(0, lambda: self._flip_personality(preset_id))

    def _flip_personality(self, preset_id: str) -> None:
        """Commit a flip from the settings page, through
        app.commit_personality_choice — the ONE commit path the wizard
        and chooser take too, so stamp / slot seeding / manager order /
        field-scoped save are identical whichever door the user came
        through. With the MainWindow in reach it lands live via
        switch_preset."""
        from .. import app as app_module
        win = self._find_main_window()
        if not app_module.commit_personality_choice(
                self._settings, preset_id, window=win):
            self._sync_personality_picker()     # unknown id: put it back
            return
        self._tool_sound("toggle_on")
        self._rebase_after_personality_flip()

    def _on_open_chooser(self) -> None:
        # Deferred out of the click emission — a modal opened
        # synchronously from a click inside an already-modal dialog is
        # the PySide6 + py3.14 segfault pattern ([[feedback-pyside-modal]]).
        self._tool_sound("modal_open")
        QTimer.singleShot(0, self._do_open_chooser)

    def _do_open_chooser(self) -> None:
        """Reopen "choose your tide" over the window.
        app.run_chooser owns the modal and the commit; a dismissal
        resolves to nothing and leaves the personality untouched."""
        from .. import app as app_module
        win = self._find_main_window()
        choice = app_module.run_chooser(self._settings, parent=self,
                                        window=win)
        self._tool_sound("modal_close")
        if choice:
            # Even a re-pick of the current personality re-applies the
            # preset (dropping any open theme preview) — re-base so the
            # dialog and the app agree.
            self._rebase_after_personality_flip()

    def _take_snapshot(self) -> None:
        """What revert puts back: the live values as of opening, or of
        the last save / personality flip."""
        s = self._settings
        self._initial_theme = s.theme
        self._initial_thumbnails = s.show_thumbnails or "theme"
        self._initial_font = s.font_family_override or ""
        self._initial_font_size = int(s.font_size_override_pt or 0)
        self._initial_case = s.text_case_override or ""
        self._initial_layout = s.layout or "classic"
        self._initial_overrides = dict(s.layout_overrides or {})

    def resync(self) -> None:
        """Re-base the whole page on the live settings: a new snapshot,
        nothing pending, every widget re-read. Runs after a save, a
        revert and a personality flip; the window calls it after its
        commit chain, which can move settings again (a cross-personality
        theme flips, a theme's [look] lands)."""
        self._pending.clear()
        self._pending_strip_overrides = None
        self._pending_strip_base = ""
        self._take_snapshot()
        # Rebuild the theme rows BEFORE _populate re-selects: the combo
        # may still hold the other personality's catalog, and _populate
        # would fall back to a theme the user never picked. The cleared
        # _pending / re-based _initial_theme above keep a stale pick out
        # of the keeper rows.
        self.refresh_theme_choices()
        self._populate()
        self._sync_personality_picker()
        self._update_bar()

    def _rebase_after_personality_flip(self) -> None:
        """Re-open this page onto the personality that just landed.
        A flip is a COMMIT — every snapshot here was taken against the
        OUTGOING personality, so without a re-base save would write
        the outgoing look back over the flip and revert would "revert"
        a commit. Per-personality pending edits are dropped (the flip
        replaced them); shared ones are re-staged so a half-typed
        token survives. The WINDOW's snapshot gets the same re-base
        (rebase_settings_snapshot) — skipping it handed the outgoing
        personality's theme to the incoming one."""
        keep = {
            key: value for key, value in self._pending.items()
            if key in self._by_key and not self._by_key[key].per_preset
        }
        # (a parked strip pick describes the OUTGOING personality's
        # layout; resync drops it)
        self.resync()
        win = self._find_main_window()
        if win is not None and hasattr(win, "rebase_settings_snapshot"):
            win.rebase_settings_snapshot(self._settings)
        for key, value in keep.items():
            # Through the widgets, so the normal change handler rebuilds
            # the diff. Nothing previews: every preview descriptor is
            # per-personality and was dropped.
            self._set_widget_value(self._by_key[key], value)

    def _set_widget_value(self, desc: settings_schema.OptionDesc,
                          value) -> None:
        """Push one value into its widget — _populate_widget's twin for
        the re-stage half of a personality re-base."""
        w = self._widgets.get(desc.key)
        if w is None:
            return
        if desc.kind == "bool":
            w.setChecked(bool(value))
        elif desc.kind == "choice":
            idx = w.findData(value)
            if idx >= 0:
                w.setCurrentIndex(idx)
        elif desc.kind == "int":
            w.setValue(int(value or 0))
        elif desc.kind == "str":
            w.setText(str(value or ""))
        elif desc.kind == "font":
            idx = w.findData(str(value or ""))
            if idx >= 0:
                w.setCurrentIndex(idx)
            else:
                w.setCurrentText(str(value or ""))
        elif desc.kind == "custom" and hasattr(w, "set_value"):
            w.set_value(value)

    def _about_items(self) -> list:
        from .. import __version__
        title = theming.say(QLabel(), "tide  v{}", __version__)
        title.setStyleSheet("font-weight: 600;")
        tagline = theming.say(QLabel(), "a youtube music client.")
        tagline.setProperty("class", "dim")
        credits = theming.say(
            QLabel(),
            "built on:  pyside6, mpv, ytmusicapi, yt-dlp, cryptography\n"
            "fonts:     ibm plex mono, ibm plex sans  (ofl)\n"
            "licensed:  gpl-3.0-or-later"
        )
        credits.setProperty("class", "dim")
        credits.setWordWrap(True)
        credits.setStyleSheet("font-family: monospace;")
        credits.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.repo_btn = theming.say(QPushButton(), "github  →")
        self.repo_btn.setFlat(True)
        self.repo_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl("https://github.com/captiencelovesarch/tide"))
        )
        self.issues_btn = theming.say(QPushButton(), "report a bug  →")
        self.issues_btn.setFlat(True)
        self.issues_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl("https://github.com/captiencelovesarch/tide/issues"))
        )
        about_links = QHBoxLayout()
        about_links.addWidget(self.repo_btn)
        about_links.addWidget(self.issues_btn)
        about_links.addStretch(1)
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addWidget(title)
        col.addWidget(tagline)
        col.addSpacing(6)
        col.addWidget(credits)
        col.addLayout(about_links)
        heading = Heading("about", 34)
        return [heading, col]

    # ---------- populate / read / diff ----------

    def _populate(self) -> None:
        """Load the live settings into the widgets, change handling
        suppressed — loading saved values must not fire previews."""
        self._populating = True
        try:
            for desc in self._descs:
                self._originals[desc.key] = self._normalize(
                    desc, getattr(self._settings, desc.key))
                self._populate_widget(desc)
            for controller in _ENABLE_RULES:
                self._apply_enable_rule(controller)
        finally:
            self._populating = False

    def _populate_widget(self, desc: settings_schema.OptionDesc) -> None:
        w = self._widgets[desc.key]
        raw = getattr(self._settings, desc.key)
        if desc.kind == "bool":
            w.setChecked(bool(raw))
        elif desc.kind == "choice":
            idx = w.findData(raw)
            if idx < 0:
                # Stored value isn't pickable (stale slug) — fall back to
                # the dataclass default, which the meta-test guarantees
                # is a row.
                idx = w.findData(getattr(self._defaults, desc.key))
            if idx >= 0:
                w.setCurrentIndex(idx)
        elif desc.kind == "int":
            w.setValue(int(raw or 0))
        elif desc.kind == "str":
            w.setText(str(raw or ""))
        elif desc.kind == "font":
            value = str(raw or "")
            idx = w.findData(value)
            if idx >= 0:
                w.setCurrentIndex(idx)
            else:
                # Custom family not in the list — show it as free text.
                w.setCurrentText(value)
        elif desc.kind == "custom" and hasattr(w, "set_value"):
            w.set_value(raw)

    def _normalize(self, desc: settings_schema.OptionDesc, raw) -> object:
        """The opening value through the same lens _read_value uses, so
        an untouched widget can never register as a phantom diff."""
        if desc.kind == "bool":
            return bool(raw)
        if desc.kind == "int":
            return int(raw or 0)
        if desc.kind in ("str", "font"):
            return str(raw or "").strip()
        if desc.kind == "custom":
            w = self._widgets.get(desc.key)
            if w is not None and hasattr(w, "normalize"):
                return w.normalize(raw)
        return raw

    def _read_value(self, desc: settings_schema.OptionDesc):
        w = self._widgets[desc.key]
        if desc.kind == "bool":
            return bool(w.isChecked())
        if desc.kind == "choice":
            data = w.currentData()
            return self._originals.get(desc.key) if data is None else data
        if desc.kind == "int":
            return int(w.value())
        if desc.kind == "str":
            return w.text().strip()
        if desc.kind == "font":
            # A picked row's data wins — INCLUDING "from theme" (data
            # ""). Free text counts only when it differs from the row's
            # label, i.e. the user actually typed a family name (the
            # "from theme"-as-a-font regression).
            data = w.currentData()
            text = w.currentText().strip()
            row_label = w.itemText(w.currentIndex()).strip()
            value = data if text == row_label else text
            return value or ""
        if desc.kind == "custom" and hasattr(w, "value"):
            return w.value()
        return self._originals.get(desc.key)   # custom: widget owns state

    def widget_for(self, key: str) -> QWidget | None:
        return self._widgets.get(key)

    # ---------- change handling / previews ----------

    def _on_option_changed(self, key: str) -> None:
        if self._populating:
            return
        desc = self._by_key[key]
        value = self._read_value(desc)
        self._pending[key] = value
        if key in _ENABLE_RULES:
            self._apply_enable_rule(key)
        hook = _CHANGE_HOOKS.get(key)
        if hook is not None:
            getattr(self, hook)()
        if desc.preview:
            self._apply_preview(key, value)
        self._update_bar()

    def _apply_enable_rule(self, controller: str) -> None:
        on = bool(self._read_value(self._by_key[controller]))
        for dep in _ENABLE_RULES[controller]:
            w = self._widgets.get(dep)
            if w is not None:
                w.setEnabled(on)

    def _apply_preview(self, key: str, value) -> None:
        """Live-preview one option through the managers. Never persists
        — revert goes back to the snapshot, and the managers no-op on
        same-value pushes."""
        if key == "theme":
            if value:
                theming.manager().apply(str(value))
        elif key == "font_family_override":
            theming.manager().set_user_font(str(value or ""))
        elif key == "font_size_override_pt":
            theming.manager().set_user_font_size(int(value or 0))
        elif key == "text_case_override":
            theming.set_case_override(str(value or ""))
        elif key == "show_thumbnails":
            self._push_thumbnails(str(value or "theme"))
        elif key == "layout":
            self._preview_layout(str(value or ""))

    def _push_thumbnails(self, value: str) -> None:
        from .track_row import set_thumbnail_override
        set_thumbnail_override(value)
        # Force the live theme to re-emit so attached delegates repaint.
        current = theming.manager().current()
        if current is not None:
            theming.manager().theme_changed.emit(current)

    def _preview_layout(self, slug: str) -> None:
        """Live-apply a layout pick through the parent MainWindow;
        per-slot overrides ride along unchanged (the strip builder owns
        editing those)."""
        if not slug:
            return
        win = self._layout_host()
        if win is None:
            return
        from .. import layout as layout_module
        effective = layout_module.manager().apply(
            slug, dict(self._settings.layout_overrides or {}))
        if effective is not None:
            win.apply_layout(effective)

    # ---------- pending state / save / revert ----------

    def _diff(self) -> list[str]:
        """Keys whose widget value differs from the snapshot."""
        out = []
        for desc in self._descs:
            value = self._read_value(desc)
            if value is not None and value != self._originals.get(desc.key):
                out.append(desc.key)
        return out

    def is_dirty(self) -> bool:
        return bool(self._diff()) or self._pending_strip_overrides is not None

    def _update_bar(self) -> None:
        if self._populating:
            return
        dirty = self.is_dirty()
        self.pending_bar.setVisible(dirty)
        if dirty != self._dirty:
            self._dirty = dirty
            self.dirty_changed.emit(dirty)

    def _on_save(self) -> None:
        """Write ONLY the fields whose widget value differs from the
        snapshot, save exactly those via save_fields, re-base the page
        on the result, and emit ``committed`` for the live-apply
        chain."""
        s = self._settings
        changed: list[str] = []
        for key in self._diff():
            setattr(s, key, self._read_value(self._by_key[key]))
            changed.append(key)
        # A parked strip pick commits only if the saved layout is still
        # the one it was diffed against; otherwise it's dropped — its
        # diff describes another layout's slots.
        parked = self._pending_strip_overrides
        if parked is not None:
            self._pending_strip_overrides = None
            if (s.layout or "classic") == self._pending_strip_base:
                self._commit_strip_overrides(parked)
        # Flipping the play-reporting toggle (or having it on) answers
        # the one-time question and stops the upgrade pointer.
        # Untouched-and-off doesn't — we can't know the user looked.
        if ((bool(s.report_plays) or "report_plays" in changed)
                and not s.report_plays_answered):
            s.report_plays_answered = True
            changed.append("report_plays_answered")
        self._accepted_changes = tuple(changed)
        if changed:
            settings_module.save_fields(s, *changed)
        self.resync()
        self.committed.emit(tuple(changed))

    def changed_keys(self) -> tuple[str, ...]:
        """The last save's diff, the one the live-apply chain ran on;
        empty until a save happens."""
        return self._accepted_changes

    def revert(self) -> None:
        """Put back every preview and every widget to the snapshot.
        Safe to call twice: the second finds nothing to undo."""
        self._revert_previews()
        self.resync()

    def resizeEvent(self, event) -> None:  # noqa: N802
        # a narrow window gets the side margins back for the rows
        side = 24 if event.size().width() >= 640 else 12
        if self._root.contentsMargins().left() != side:
            self._root.setContentsMargins(side, 18, side, 14)
        super().resizeEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape and self.is_dirty():
            self.revert()
            event.accept()
            return
        super().keyPressEvent(event)

    def _revert_previews(self) -> None:
        # Put back the snapshot (no-ops when untouched).
        theming.manager().set_user_font(self._initial_font)
        theming.manager().set_user_font_size(self._initial_font_size)
        theming.set_case_override(self._initial_case)
        theme_now = self._widgets["theme"].currentData()
        if self._initial_theme and self._initial_theme != theme_now:
            theming.manager().apply(self._initial_theme)
        thumbs_now = self._widgets["show_thumbnails"].currentData() or "theme"
        if self._initial_thumbnails != thumbs_now:
            self._push_thumbnails(self._initial_thumbnails)
        layout_now = self._widgets["layout"].currentData() or "classic"
        if (self._initial_layout != layout_now
                or self._pending_strip_overrides is not None):
            # A parked strip pick is pixels-only — re-applying the
            # snapshot's layout+overrides erases it.
            self._pending_strip_overrides = None
            self._revert_layout_preview()

    def _revert_layout_preview(self) -> None:
        win = self._layout_host()
        if win is None:
            return
        from .. import layout as layout_module
        effective = layout_module.manager().apply(
            self._initial_layout, dict(self._initial_overrides))
        if effective is not None:
            win.apply_layout(effective)

    # ---------- session / advanced chrome handlers ----------

    def _on_sign_out(self) -> None:
        # Defer the message boxes past the click emission
        # ([[feedback-pyside-modal]] segfault pattern).
        QTimer.singleShot(0, self._do_sign_out)

    def _do_sign_out(self) -> None:
        ok = QMessageBox.question(
            self, theming.phrase("tide"),
            theming.phrase(
                "this will sign out of youtube music. you can sign back in "
                "any time from settings → sources → the youtube music gear. "
                "continue?"),
            QMessageBox.Yes | QMessageBox.No,
        )
        if ok != QMessageBox.Yes:
            return
        auth.clear_saved_auth()
        QMessageBox.information(
            self, theming.phrase("tide"),
            theming.phrase("signed out. re-import from settings → sources "
                           "whenever you like."),
        )

    def _find_main_window(self):
        """Walk up to the MainWindow — it owns the refresh worker, the
        dedup flags and the completion signal."""
        win = self.parent()
        while win is not None and not hasattr(win, "refresh_session_manual"):
            win = win.parent()
        return win

    def _layout_host(self):
        """The window that previews layouts (apply_layout), or None
        when the page has no window (tests)."""
        win = self.parent()
        while win is not None and not hasattr(win, "apply_layout"):
            win = win.parent()
        return win

    def _binding_text(self, action_id: str, fallback: str) -> str:
        """A live key binding for dialog blurbs (binding_display), so a
        rebind can't orphan the copy. Parentless dialogs (tests) fall
        back to the shipped default; a deliberately unbound action
        resolves to "" so callers drop the mention."""
        win = self._find_main_window()
        if win is not None and hasattr(win, "binding_display"):
            return win.binding_display(action_id)
        return fallback

    def _tool_sound(self, key: str) -> None:
        """Click feedback via the main window's UiSoundPlayer; silently
        absent when the dialog is parentless."""
        win = self._find_main_window()
        if win is not None and hasattr(win, "_ui_sound"):
            win._ui_sound(key)

    def _session_state_text(self) -> str:
        """The yt session at rest. Expiry is best effort — imports from
        before tide recorded it show plain "signed in", which must not
        read as a problem."""
        if not auth.have_auth():
            return theming.phrase("not signed in")
        remaining = auth.seconds_until_expiry()
        if remaining is None:
            return theming.phrase("signed in")
        if remaining <= 0:
            return theming.phrase("signed in, but the session expired")
        days = int(remaining // 86400)
        hours = int(remaining // 3600)
        if days >= 1:
            when = f"{days}d"
        elif hours >= 1:
            when = f"{hours}h"
        else:
            # Under an hour "0h" reads like a bug — count minutes, and
            # round anything under one up so it never says "0m".
            when = f"{max(1, int(remaining // 60))}m"
        return theming.phrase("signed in (expires in {})", when)

    def _on_refresh_session(self) -> None:
        win = self._find_main_window()
        if win is None:
            # No MainWindow parent (tests) — nothing to delegate to,
            # nothing will emit completion.
            self.refresh_session_status.setText(
                theming.phrase("couldn't reach the main window"))
            return
        self.refresh_session_btn.setEnabled(False)
        self.refresh_session_status.setText(
            theming.phrase("checking browsers…"))
        win.refresh_session_manual()

    def _on_refresh_session_finished(self, ok: bool, message: str) -> None:
        self.refresh_session_btn.setEnabled(True)
        # the window sends tide's words as written in the source; a
        # browser's name in them gets its capital from phrase
        self.refresh_session_status.setText(theming.phrase(message))

    def _on_open_taste(self) -> None:
        # Deferred past the click emission ([[feedback-pyside-modal]]).
        QTimer.singleShot(0, self._do_open_taste)

    def _do_open_taste(self) -> None:
        """Taste-profile editor. Talks to the live YT source from the
        registry; reports when there isn't one."""
        from ..sources import registry
        src = registry().get("ytmusic")
        if src is None or not src.supports("taste"):
            QMessageBox.information(
                self, theming.phrase("tune recommendations"),
                theming.phrase(
                    "youtube music isn't signed in, so there's nothing to "
                    "tune."))
            return
        dlg = _TasteProfileDialog(src, self)
        dlg.exec()

    def _on_open_audio_fx(self) -> None:
        """Save, then jump to the full audio FX panel (which mutates
        state without this page)."""
        self._on_save()
        win = self.parent()
        while win is not None and not hasattr(win, "_switch_view"):
            win = win.parent()
        if win is not None:
            try:
                win._switch_view("audio_fx")
            except Exception:
                pass

    # ---------- power tools ----------

    def _on_theme_saved(self, slug: str) -> None:
        """A theme was just written AND applied by the editor (registry
        already refreshed). Persisting ``settings.theme`` is OUR job:
        rebuild the combo (via refresh_theme_choices, so the slug is
        listed even across the aesthetic filter) and select it, so the
        pick rides the normal pending-diff + save path. Revert still
        puts the old theme back — previews never commit; the saved
        theme dir just stays on disk."""
        combo = self._widgets.get("theme")
        if combo is None:
            return
        self.refresh_theme_choices(select=slug)
        if combo.currentData() != slug:
            return      # not in the registry after all — nothing staged
        # The rebuild ran under the populate guard (no signal fired) —
        # file the pending change and its preview by hand.
        self._on_option_changed("theme")

    def _on_open_strip_builder(self) -> None:
        """open_strip_builder defers construction internally. A parked
        pick re-opens as the builder's starting state, not the stale
        saved dict."""
        self._tool_sound("modal_open")
        from .strip_builder import open_strip_builder
        overrides = (dict(self._pending_strip_overrides)
                     if self._pending_strip_overrides is not None
                     else dict(self._settings.layout_overrides or {}))
        open_strip_builder(
            parent=self,
            overrides=overrides,
            on_chosen=self._on_strip_overrides,
        )

    def _layout_preview_pending(self) -> bool:
        """True while the layout combo shows an unaccepted preview — a
        strip diff made now describes a layout settings doesn't hold
        yet."""
        layout_now = self._widgets["layout"].currentData() or "classic"
        return layout_now != self._initial_layout

    def _on_strip_overrides(self, payload: dict) -> None:
        """The strip builder's accepted diff: committed immediately
        when no layout preview is pending, otherwise PARKED — previewed
        on the window, committed only when save commits the layout it
        was diffed against, dropped on revert. An empty dict means
        "clear to layout defaults" and MUST still apply."""
        if self._layout_preview_pending():
            self._pending_strip_overrides = dict(payload)
            self._pending_strip_base = (
                self._widgets["layout"].currentData() or "classic")
            self._preview_parked_strip()
            self._update_bar()
            return
        self._commit_strip_overrides(payload)

    def _commit_strip_overrides(self, payload: dict) -> None:
        """update_overrides → apply_layout's keep-list path + a
        field-scoped save — the ONE sanctioned persist route."""
        win = self._find_main_window()
        if win is not None and hasattr(win, "apply_strip_overrides"):
            win.apply_strip_overrides(dict(payload))
        else:
            # Parentless (tests): keep settings + layout manager
            # truthful with no window strip to rebuild.
            from .. import layout as layout_module
            self._settings.layout_overrides = dict(payload)
            layout_module.manager().update_overrides(dict(payload))
            settings_module.save_fields(self._settings, "layout_overrides")
        # The committed bar is a COMMIT — a later revert must go back
        # onto these overrides, not the opening snapshot.
        self._initial_overrides = dict(self._settings.layout_overrides or {})

    def _preview_parked_strip(self) -> None:
        """Show the parked bar on the previewed layout — pixels only;
        nothing persists, revert re-applies the snapshot."""
        win = self._layout_host()
        if win is None:
            return
        from .. import layout as layout_module
        effective = layout_module.manager().apply(
            self._pending_strip_base,
            dict(self._pending_strip_overrides or {}))
        if effective is not None:
            win.apply_layout(effective)

    # ---------- result ----------

    def updated_settings(self) -> settings_module.Settings:
        return self._settings


# The old name. tide powertools and branches cut before tide 4 still
# say SettingsDialog; it is the page.
SettingsDialog = SettingsPage


class _TasteProfileDialog(QDialog):
    """Pick the artists the source's recommender should treat as
    taste. Write-only by API design: YT returns the tunable list but
    not the current selection, so this is "select and apply", not an
    editor."""

    def __init__(self, source, parent=None) -> None:
        super().__init__(parent)
        from PySide6.QtCore import QObject, QThread, Signal as _Signal
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        from .. import qthreads
        self.setWindowTitle(theming.phrase("tune recommendations"))
        self.setModal(True)
        scale.fit_dialog(self, 420, 520)
        self._source = source

        blurb = theming.say(
            QLabel(),
            "check the artists you actually listen to and hit apply. "
            "youtube music rebuilds its recommendations from the "
            "selection. the api doesn't report what's currently selected, "
            "so this always applies fresh."
        )
        blurb.setWordWrap(True)
        blurb.setProperty("class", "dim")

        self._filter = QLineEdit()
        theming.say(self._filter, "filter artists…",
                    setter="setPlaceholderText")
        self._filter.textChanged.connect(self._apply_filter)

        self._list = QListWidget()
        self._list.setUniformItemSizes(True)

        self._status = theming.say(QLabel(), "loading artists…")
        self._status.setProperty("class", "dim")

        self._apply_btn = theming.say(QPushButton(), "apply")
        self._apply_btn.setEnabled(False)
        self._apply_btn.clicked.connect(self._on_apply)
        close_btn = theming.say(QPushButton(), "close")
        close_btn.clicked.connect(self.reject)
        btns = QHBoxLayout()
        btns.addWidget(self._status, stretch=1)
        btns.addWidget(self._apply_btn)
        btns.addWidget(close_btn)

        col = QVBoxLayout(self)
        col.addWidget(blurb)
        col.addWidget(self._filter)
        col.addWidget(self._list, stretch=1)
        col.addLayout(btns)

        class _Loader(QObject):
            done = _Signal(list)

            def run(self_inner) -> None:
                try:
                    self_inner.done.emit(source.get_taste_profile())
                except Exception:
                    self_inner.done.emit([])

        thread = QThread()
        worker = _Loader()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_loaded)
        worker.done.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._load_thread = thread
        self._load_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_loaded(self, artists: list) -> None:
        from PySide6.QtWidgets import QListWidgetItem
        if not artists:
            self._status.setText(theming.phrase("couldn't load the artist list"))
            return
        for name in artists:
            item = QListWidgetItem(str(name))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
            self._list.addItem(item)
        self._status.setText(theming.phrase("{} artists", len(artists)))
        self._apply_btn.setEnabled(True)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self._list.count()):
            item = self._list.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _on_apply(self) -> None:
        from PySide6.QtCore import QObject, QThread, Signal as _Signal
        from .. import qthreads
        picked = [self._list.item(i).text()
                  for i in range(self._list.count())
                  if self._list.item(i).checkState() == Qt.Checked]
        if not picked:
            self._status.setText(theming.phrase("nothing checked, nothing sent"))
            return
        self._apply_btn.setEnabled(False)
        self._status.setText(theming.phrase("applying…"))
        source = self._source

        class _Applier(QObject):
            done = _Signal(bool)

            def run(self_inner) -> None:
                try:
                    self_inner.done.emit(bool(source.set_taste_profile(picked)))
                except Exception:
                    self_inner.done.emit(False)

        thread = QThread()
        worker = _Applier()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_applied)
        worker.done.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._apply_thread = thread
        self._apply_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_applied(self, ok: bool) -> None:
        self._apply_btn.setEnabled(True)
        self._status.setText(theming.phrase(
            "applied. recommendations will update" if ok
            else "youtube refused, try again later"))
