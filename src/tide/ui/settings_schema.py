"""Option descriptors — the settings dialog as data.

Each :class:`OptionDesc` names a Settings field and declares its
tab/section row, widget kind, choice source, per-preset flag, and live
applier. :func:`coverage_report` + its meta-test force every field into
:data:`REGISTRY` or :data:`INTERNAL_FIELDS` (with a written reason).

No Qt at import time — choice providers import lazily so the meta-test
runs without a QApplication.
"""
from __future__ import annotations

from dataclasses import dataclass, fields as _dataclass_fields

from .. import presets
from ..settings import Settings


# bool → toggle, choice → combo fed by ``choices``, int → spin box,
# str → line edit, font → the v1 font picker, custom → a registered
# builder on the dialog side.
KINDS: tuple[str, ...] = ("bool", "choice", "int", "str", "font", "custom")

# Dialog tabs. About / session tools stay hand-built chrome.
TABS: tuple[str, ...] = (
    "appearance",
    "playback",
    "sources",
    "integrations",
    "windows",
)


@dataclass(frozen=True)
class OptionDesc:
    """One user-facing option.

    ``key`` is the Settings field name. ``choices`` is an inline tuple
    of ``(value, label)`` rows or the NAME of a zero-arg provider in
    this module, called at dialog-open so pickers read live registries.
    ``live`` names the MainWindow applier run by the accept-time chain
    (window.LIVE_APPLY_ORDER); None = read fresh where consumed.
    ``preview`` options apply while the dialog is open, with
    snapshot-revert on cancel — previews never commit."""
    key: str
    label: str
    kind: str
    tab: str
    section: str
    choices: tuple[tuple[object, str], ...] | str | None = None
    per_preset: bool = False
    live: str | None = None
    preview: bool = False
    tooltip: str = ""
    advanced: bool = False


# ---------------------------------------------------------------------------
# choice providers — the live registries, resolved at call time
# ---------------------------------------------------------------------------

def _theme_rows() -> tuple[tuple[str, str, str], ...]:
    """(slug, display name, aesthetic) per discovered theme, sorted by
    display name. Aesthetic is "" for a theme that never DECLARED one:
    tide's mono guess picks a QSS dialect, but the picker must not hide
    a theme on a guess (see :func:`theme_choices_for`)."""
    from .. import theming
    themes = theming.discover_themes()
    rows: list[tuple[str, str, str]] = []
    for slug, theme in sorted(themes.items(), key=lambda kv: kv[1].name):
        declared = bool(getattr(theme, "aesthetic_declared", True))
        aesthetic = str(getattr(theme, "aesthetic", "") or "")
        rows.append((slug, theme.name, aesthetic if declared else ""))
    return tuple(rows)


def theme_choices() -> tuple[tuple[str, str], ...]:
    """The full catalog, unfiltered — what the meta-tests and the theme
    editor read. The appearance tab narrows it via
    :func:`theme_choices_for` (a provider takes no arguments)."""
    return tuple((slug, name) for slug, name, _aesthetic in _theme_rows())


def theme_choices_for(preset_id: str, show_all: bool = False,
                      keep: tuple[str, ...] | list[str] | set[str] = (),
                      ) -> tuple[tuple[str, str], ...]:
    """The catalog narrowed to one personality's [meta] aesthetic.

    ``show_all`` or an unknown/absent ``preset_id`` returns the catalog
    verbatim. ``keep`` slugs stay listed whatever their aesthetic: the
    picker passes the theme it opened on and the theme it's showing —
    a picker that can't display the value it holds silently re-writes
    it on the next accept. A theme with no declared aesthetic stays
    listed for BOTH sides: hand-installed themes predate the key, and
    filing them by tide's mono guess would make a brutalist user's own
    themes look deleted (a v1.x regression).
    """
    # Personality ids and theme aesthetics share one vocabulary, so the
    # match is ==.
    rows = _theme_rows()
    if show_all or preset_id not in presets.BUILTINS:
        return tuple((slug, name) for slug, name, _a in rows)
    keep_set = {str(slug) for slug in keep if slug}
    return tuple(
        (slug, name) for slug, name, aesthetic in rows
        if not aesthetic or aesthetic == preset_id or slug in keep_set
    )


def layout_choices() -> tuple[tuple[str, str], ...]:
    """Every discovered layout preset, sorted by display name."""
    from .. import layout as layout_module
    layouts = layout_module.discover_layouts()
    return tuple(
        (lay.slug, lay.name)
        for lay in sorted(layouts.values(), key=lambda l: l.name)
    )


def backdrop_choices() -> tuple[tuple[str, str], ...]:
    """Backdrop styles for the main window, which always paints one."""
    from .. import backdrops
    return tuple(backdrops.choices())


def companion_backdrop_choices() -> tuple[tuple[str, str], ...]:
    """Mini/fullscreen backdrops: "follow" leads, "off" trails."""
    from .. import backdrops
    return (
        *backdrops.choices_with_follow(),
        (backdrops.OFF, backdrops.OFF_LABEL),
    )


def fullscreen_visualizer_choices() -> tuple[tuple[str, str], ...]:
    """Off, then every fullscreen visualizer with what it is."""
    from . import fs_vis
    return tuple(
        (slug, slug if slug == fs_vis.OFF else f"{slug} · {fs_vis.blurb(slug)}")
        for slug in fs_vis.slugs()
    )


def audio_device_choices() -> tuple[tuple[str, str], ...]:
    """Monitor sources after the "auto" default. Best-effort — a
    machine with no audio server still gets a working picker."""
    rows: list[tuple[str, str]] = [("", "auto (tide's audio only)")]
    try:
        from .. import audio_capture
        rows.extend(
            (name, label) for name, label in audio_capture.list_monitor_sources()
        )
    except Exception:
        pass
    return tuple(rows)


def output_device_rows(
    devices: list[tuple[str, str]], saved: str = "", saved_label: str = "",
) -> tuple[tuple[str, str], ...]:
    """The output picker's rows: the system default, then every device by
    its readable name. Names are mpv's and pass through untouched. Two
    devices that read the same (the same card behind pipewire and pulse,
    say) get their backend tacked on so they can be told apart. A saved
    device that isn't connected stays pickable, so opening the dialog
    never drops the choice."""
    rows: list[tuple[str, str]] = [("", "system default")]
    seen = {name for name, _d in devices}
    counts: dict[str, int] = {}
    for _name, desc in devices:
        counts[desc] = counts.get(desc, 0) + 1
    for name, desc in devices:
        label = desc
        if counts[desc] > 1:
            label = f"{desc} · {name.split('/', 1)[0]}"
        rows.append((name, label))
    labels = [label for _n, label in rows]
    rows = [
        (name, f"{label} · {name}" if labels.count(label) > 1 else label)
        for name, label in rows
    ]
    if saved and saved not in seen:
        rows.append((saved, f"{saved_label or saved} (not connected)"))
    return tuple(rows)


# The sound servers whose own device list is the one a person means, best
# first. mpv lists every route to the same hardware: the server's devices,
# then the same cards again through pulse, then alsa's forty raw entries
# (each card's surround layouts, its converter plugins), then jack, openal,
# sdl and sndio.
_SOUND_SERVERS: tuple[str, ...] = ("pipewire", "pulse", "wasapi", "coreaudio")
# With no sound server, alsa's entries worth showing: a card's default,
# its hdmi outs and its s/pdif.
_ALSA_EVERYDAY: tuple[str, ...] = ("alsa/sysdefault:", "alsa/hdmi:", "alsa/iec958:")


def everyday_output_devices(
    devices: list[tuple[str, str]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(the devices to offer first, the rest). The first list is one
    sound server's own devices: the speakers, headsets and screens that
    are really plugged in, each once. The rest is every other route mpv
    knows, kept reachable but out of the way."""
    devices = [(n, d) for n, d in devices if n and n != "auto"]
    main: list[tuple[str, str]] = []
    for server in _SOUND_SERVERS:
        main = [(n, d) for n, d in devices if n.startswith(server + "/")]
        if main:
            break
    if not main:
        main = [(n, d) for n, d in devices if n.startswith(_ALSA_EVERYDAY)]
    if not main:
        return devices, []
    chosen = {n for n, _d in main}
    return main, [(n, d) for n, d in devices if n not in chosen]


def output_device_choices() -> tuple[tuple[str, str], ...]:
    """Where music can play, read from mpv each time it's asked."""
    devices: list[tuple[str, str]] = []
    saved = label = ""
    try:
        from .. import plugin_host
        window = getattr(plugin_host.host(), "window", None)
        devices = list(window.player.list_output_devices())
        saved = str(window._settings.output_device or "")
        label = str(window._settings.output_device_label or "")
    except Exception:
        pass
    return output_device_rows(devices, saved, label)


def visualizer_layout_choices() -> tuple[tuple[str, str], ...]:
    from .vis_play import LAYOUT_LABELS
    return LAYOUT_LABELS


def visualizer_tile_choices() -> tuple[tuple[str, str], ...]:
    """what a slot can show, plus a store tile a slot already shows while
    its plugin is off (so saving the dialog keeps the pick)."""
    from .vis_play import SLOT_KEYS, tile_choices
    from .. import plugin_host
    host = plugin_host.host()
    s = getattr(getattr(host, "window", None), "_settings", None) if host is not None else None
    picks = tuple(str(getattr(s, k, "")) for k in SLOT_KEYS) if s is not None else ()
    return tile_choices(keep=picks)


def visualizer_classic_choices() -> tuple[tuple[str, str], ...]:
    """The theme's own pick, then every pre-2.3 renderer."""
    from .visualizer import renderer_slugs
    return (("theme", "the theme's own"),) + tuple((s, s) for s in renderer_slugs())


def glyph_pack_choices() -> tuple[tuple[str, str], ...]:
    """Every registered glyph pack, labelled with a preview of its faces."""
    from .. import glyphs
    return tuple(
        (name, f"{glyphs.PACK_LABELS.get(name, name)} · {glyphs.sample(name)}")
        for name in glyphs.packs()
    )


def nav_icon_choices() -> tuple[tuple[str, str], ...]:
    """Nav-rail icon sets; glyph-set labels embed the actual glyphs."""
    from . import nav_icons
    rows: list[tuple[str, str]] = []
    for set_name in nav_icons.VALID_SETS:
        if set_name == "off":
            rows.append(("off", "off · text only"))
        elif set_name == "svg":
            rows.append(("svg", "svg · line-art icons"))
        else:
            bag = nav_icons.NAV_ICON_SETS[set_name]
            rows.append((set_name, f"{set_name} · {' '.join(bag.values())}"))
    return tuple(rows)


def corner_choices() -> tuple[tuple[str, str], ...]:
    """Corner styles labelled with their radii, read straight from
    central_bg.CORNER_RADII."""
    from .central_bg import CORNER_RADII
    return tuple(
        (style, f"{style} · {px}px") for style, px in CORNER_RADII.items()
    )


# Indexed (not .get) on purpose: a new registry value without a blurb
# fails the schema meta-test instead of KeyError-ing at picker-open.
_MOTION_BLURBS: dict[str, str] = {
    "off": "off · instant transitions",
    "lite": "lite · signature + everyday",
    "full": "full · everything including ambient",
}

_LOADING_BLURBS: dict[str, str] = {
    "off": "off",
    "numbers": "numbers · 42%",
    "blocks": "blocks · █████░░░░░",
    "dots": "dots · ●●●●●○○○○○",
    "ascii": "ascii · [#####-----]",
}

_CASE_BLURBS: dict[str, str] = {
    "lower": "lowercase",
    "upper": "UPPERCASE",
    "normal": "As Written",
    "leet": "l33t · L1K3 TH1Z",
    "zalgo": "zalgo · c̛u̅rsed",
}


def motion_choices() -> tuple[tuple[str, str], ...]:
    """Motion tiers from the Intensity enum, in order."""
    from . import motion as motion_module
    return tuple(
        (tier.value, _MOTION_BLURBS[tier.value])
        for tier in motion_module.Intensity
    )


def text_transition_choices() -> tuple[tuple[str, str], ...]:
    """Track-change text styles, in text_fx's order."""
    from . import text_fx
    return text_fx.choices()


def art_transition_choices() -> tuple[tuple[str, str], ...]:
    """Track-change album-art styles, in art_fx's order."""
    from . import art_fx
    return art_fx.choices()


def lyrics_sweep_choices() -> tuple[tuple[str, str], ...]:
    """Karaoke word-highlight styles."""
    from . import karaoke_line
    return karaoke_line.style_choices()


def lyrics_size_choices() -> tuple[tuple[str, str], ...]:
    """Lyric size steps, smallest first."""
    from . import lyrics
    return lyrics.size_choices()


def lyrics_layout_choices() -> tuple[tuple[str, str], ...]:
    """The lyrics tab's layouts, the theme's own pick first."""
    from . import lyrics
    return lyrics.layout_choices()


def scale_choices() -> tuple[tuple[str, str], ...]:
    """Scale presets; the multiplier labels read off the factor table."""
    from . import scale as scale_module
    factors = getattr(scale_module, "_FACTORS")
    return tuple(
        (s.value, f"{s.value} · {factors[s]:.2f}×") for s in scale_module.Scale
    )


def loading_choices() -> tuple[tuple[str, str], ...]:
    """Loading-indicator styles, each labelled with a sample."""
    from .loading_indicator import VALID_STYLES
    return tuple((style, _LOADING_BLURBS[style]) for style in VALID_STYLES)


def case_choices() -> tuple[tuple[str, str], ...]:
    """theming.CASE_MODES after the follow-the-theme empty default."""
    from .. import theming
    return (
        ("", "from theme"),
        *((mode, _CASE_BLURBS[mode]) for mode in theming.CASE_MODES),
    )


# ---------------------------------------------------------------------------
# live-apply vocabulary
# ---------------------------------------------------------------------------

# Applier names the meta-test accepts before they exist on MainWindow —
# lets a schema entry land ahead of its window.py work. Empty now.
PENDING_LIVE_APPLIERS: dict[str, str] = {}


# ---------------------------------------------------------------------------
# the registry
# ---------------------------------------------------------------------------

REGISTRY: tuple[OptionDesc, ...] = (
    # ---- appearance · theme ----
    OptionDesc(
        key="theme", label="theme", kind="choice",
        tab="appearance", section="theme",
        choices="theme_choices", per_preset=True,
        live="apply_theme_bundle_setting", preview=True,
        tooltip="themes hot-swap while you browse. cancel puts the old "
                "one back. some themes bring a whole look with them "
                "(corners, backdrop, type, the bar). saving on one of "
                "those puts it all on.",
    ),
    OptionDesc(
        key="theme_picker_show_all",
        label="show all themes · including the other personality's",
        kind="bool", tab="appearance", section="theme",
        # No live applier: this reshapes the PICKER above it, not the
        # app — the dialog rebuilds the theme rows on the spot via
        # _CHANGE_HOOKS → refresh_theme_choices.
        tooltip="the list above shows the themes built for the "
                "personality you're wearing. tick this to see all of "
                "them — picking one from the other side takes you to "
                "that tide, with everything it remembers.",
    ),
    # ---- appearance · typography ----
    OptionDesc(
        key="font_family_override", label="font", kind="font",
        tab="appearance", section="typography",
        per_preset=True, live="apply_theme_bundle_setting", preview=True,
        tooltip="overrides the active theme's font. empty = use whatever "
                "the theme says.",
    ),
    OptionDesc(
        key="font_size_override_pt", label="size", kind="int",
        tab="appearance", section="typography",
        per_preset=True, live="apply_theme_bundle_setting", preview=True,
        tooltip="0 pt = follow the theme. ui scale still multiplies "
                "whichever base wins.",
    ),
    OptionDesc(
        key="text_case_override", label="text case", kind="choice",
        tab="appearance", section="typography",
        choices="case_choices", per_preset=True,
        live="apply_theme_bundle_setting", preview=True,
        tooltip="beats the theme's typography.case everywhere chrome text "
                "routes through styled_case (nav, buttons, toasts, …).",
    ),
    OptionDesc(
        key="font_roles", label="type roles", kind="custom",
        tab="appearance", section="typography",
        per_preset=True, live="apply_font_roles_setting",
        tooltip="a face, weight, size and tracking for titles and for "
                "numbers, and weight + tracking for the body. pairings set "
                "them all at once.",
    ),
    OptionDesc(
        key="ui_scale", label="ui scale", kind="choice",
        tab="appearance", section="typography",
        choices="scale_choices", live="apply_ui_scale_setting",
        tooltip="multiplies the theme's type size, which cascades to "
                "every widget. applied before the theme restyle.",
    ),
    OptionDesc(
        key="lyrics_size", label="lyrics size", kind="choice",
        tab="appearance", section="typography",
        choices="lyrics_size_choices", live="apply_lyrics_size_setting",
        tooltip="lyric lines, measured against the rest of the text. "
                "fullscreen makes them bigger again, the mini smaller.",
    ),
    OptionDesc(
        key="lyrics_layout", label="lyrics layout", kind="choice",
        tab="appearance", section="typography",
        choices="lyrics_layout_choices", live="apply_lyrics_layout_setting",
        tooltip="how the lyrics tab lays out. the theme's: whatever the "
                "theme picks, the list unless it says otherwise. beside "
                "the cover needs a wide window, narrower ones get the list.",
    ),
    # ---- playback · output ----
    OptionDesc(
        key="output_device", label="output device", kind="choice",
        tab="playback", section="output",
        choices="output_device_choices", live="apply_output_device_setting",
        tooltip="where music plays. the list is read when you open it. if "
                "the device is unplugged, music plays on the system "
                "default and comes back when it does.",
    ),
    # ---- playback · lyrics (2.3 word timing) ----
    OptionDesc(
        key="lyrics_sweep", label="karaoke highlight", kind="choice",
        tab="playback", section="lyrics",
        choices="lyrics_sweep_choices", live="apply_lyrics_timing_setting",
        tooltip="how karaoke lights the words. modern sweeps with a soft "
                "edge, brutalist a letter at a time.",
    ),
    OptionDesc(
        key="lyrics_list_sweep", label="sweep lines that have no word timing",
        kind="bool", tab="playback", section="lyrics",
        live="apply_lyrics_timing_setting",
        tooltip="songs with word timing always light up word by word. the "
                "rest can spread each line's words by length (on) or light "
                "the line whole (off).",
    ),
    OptionDesc(
        key="lyrics_word_timing", label="word timing", kind="choice",
        tab="playback", section="lyrics",
        choices=(
            ("sources", "word-synced lyrics when they exist"),
            ("lines", "estimate from the line timing"),
        ),
        live="apply_lyrics_timing_setting",
        tooltip="word-synced lyrics come from lrclib, unison, better lyrics "
                "or netease and are lined up with this video's own timing. "
                "songs without them spread each line's words by length.",
    ),
    OptionDesc(
        key="lyrics_unison", label="ask unison for word-synced lyrics",
        kind="bool", tab="playback", section="lyrics",
        live="apply_lyrics_timing_setting",
        tooltip="unison is better lyrics' community lyrics, timed by people "
                "against the exact youtube video. it has fewer songs than "
                "the others. the lookup sends the video id, title, artist, "
                "album and length to unison.betterlyrics.org.",
    ),
    OptionDesc(
        key="lyrics_betterlyrics", label="ask better lyrics for word-synced lyrics",
        kind="bool", tab="playback", section="lyrics",
        live="apply_lyrics_timing_setting",
        tooltip="better lyrics has word timing for most well-known songs. "
                "the lookup sends the title, artist, album, length and "
                "video id to api.betterlyrics.org.",
    ),
    OptionDesc(
        key="lyrics_netease", label="ask netease for word-synced lyrics",
        kind="bool", tab="playback", section="lyrics",
        live="apply_lyrics_timing_setting",
        tooltip="netease cloud music has word timing for many songs. the "
                "lookup sends the title and artist to music.163.com "
                "(china-hosted).",
    ),
    OptionDesc(
        key="lyrics_offset_ms", label="lyrics offset", kind="int",
        tab="playback", section="lyrics",
        live="apply_lyrics_timing_setting",
        tooltip="nudges every lyric surface against the playhead. positive "
                "shows the lyrics later.",
    ),
    # ---- appearance · layout ----
    OptionDesc(
        key="layout", label="layout", kind="choice",
        tab="appearance", section="layout",
        choices="layout_choices", per_preset=True,
        live="apply_layout_setting", preview=True,
        tooltip="the arrangement of the player strip and panes. per-slot "
                "variants live in the strip builder.",
    ),
    # ---- appearance · chrome ----
    OptionDesc(
        key="corner_style", label="corners", kind="choice",
        tab="appearance", section="chrome",
        choices="corner_choices", per_preset=True,
        live="apply_corner_setting",
        tooltip="a sticky @radius override on the theming manager — every "
                "widget that reads @radius matches the chosen softness.",
    ),
    OptionDesc(
        key="nav_icon_set", label="nav icons", kind="choice",
        tab="appearance", section="chrome",
        choices="nav_icon_choices", per_preset=True,
        live="apply_nav_icons_setting",
        tooltip="a small glyph rendered before each nav label.",
    ),
    OptionDesc(
        key="icon_set", label="icons", kind="custom",
        tab="appearance", section="chrome",
        per_preset=True, live="apply_icon_set_setting",
        tooltip="modern's icons everywhere: the bar, the rail, the mini "
                "and fullscreen players. brutalist draws text glyphs "
                "(see glyphs below).",
    ),
    OptionDesc(
        key="glyph_pack", label="glyphs", kind="choice",
        tab="appearance", section="chrome",
        choices="glyph_pack_choices", per_preset=True,
        live="apply_glyph_pack_setting",
        tooltip="brutalist's transport glyphs, as a set. the glyph editor's "
                "one-key swaps still win on top.",
    ),
    # ---- appearance · player bar ----
    OptionDesc(
        key="bar_layout", label="bar", kind="custom",
        tab="appearance", section="player bar",
        per_preset=True, live="apply_bar_layout_setting",
        tooltip="which controls show, their order and size, what the info "
                "lines say. also: long-press any empty spot on the bar.",
    ),
    OptionDesc(
        key="app_icon", label="app icon", kind="choice",
        tab="appearance", section="chrome",
        choices=(
            ("theme", "follow the theme"),
            ("classic", "classic · the launcher's icon"),
        ),
        live="apply_app_icon_setting",
        tooltip="the window icon, and the tray's when tray icon is set to "
                "the app icon. the launcher keeps the classic one, it's "
                "read before tide starts.",
    ),
    OptionDesc(
        key="tray_icon", label="tray icon", kind="choice",
        tab="appearance", section="chrome",
        choices=(
            ("mono", "one colour, like the rest of the tray"),
            ("app", "the app icon"),
        ),
        live="apply_app_icon_setting",
        tooltip="one colour is white on a dark panel and black on a light "
                "one, going by your system's light or dark setting.",
    ),
    OptionDesc(
        key="csd_titlebar",
        label="tide titlebar (themed window chrome — matches the active "
              "theme)",
        kind="bool", tab="appearance", section="chrome",
        live="apply_csd_setting",
        tooltip="off = the compositor's native decoration.",
    ),
    OptionDesc(
        key="show_thumbnails", label="thumbnails", kind="choice",
        tab="appearance", section="chrome",
        choices=(
            ("theme", "from theme"),
            ("on", "always show"),
            ("off", "never show"),
        ),
        per_preset=True, live="apply_thumbnails_setting", preview=True,
        tooltip="whether track rows show cover thumbnails.",
    ),
    OptionDesc(
        key="loading_indicator_style", label="loading bar", kind="choice",
        tab="appearance", section="chrome",
        choices="loading_choices", live="apply_loading_setting",
        tooltip="the status-bar loading indicator's rendering.",
    ),
    OptionDesc(
        key="home_layout", label="home layout", kind="choice",
        tab="appearance", section="chrome",
        choices=(
            ("patterns", "patterns · hero, grids, mosaics, charts, moods"),
            ("shelves", "plain shelves · the classic rows"),
        ),
        tooltip="picked up the next time the home page rebuilds.",
    ),
    # ---- appearance · backdrop ----
    OptionDesc(
        key="adaptive_accent", label="shift accent to album art",
        kind="bool", tab="appearance", section="backdrop",
        per_preset=True, live="apply_adaptive_setting",
        tooltip="the accent color follows the playing album's palette.",
    ),
    OptionDesc(
        key="adaptive_background",
        label="tint central area with album-derived gradient",
        kind="bool", tab="appearance", section="backdrop",
        per_preset=True, live="apply_adaptive_setting",
        tooltip="independent of the accent shift — either can be on "
                "without the other.",
    ),
    OptionDesc(
        key="adaptive_background_style", label="style", kind="choice",
        tab="appearance", section="backdrop",
        choices="backdrop_choices", per_preset=True,
        live="apply_adaptive_setting",
    ),
    OptionDesc(
        key="adaptive_pulse", label="pulse the gradient on heavy bass",
        kind="bool", tab="appearance", section="backdrop",
        per_preset=True, live="apply_adaptive_setting",
        tooltip="needs the monitor capture running, so it costs a little "
                "constant cpu during playback.",
    ),
    OptionDesc(
        key="adaptive_text_contrast", label="keep text readable over the backdrop",
        kind="bool", tab="appearance", section="backdrop",
        per_preset=True, live="apply_text_contrast_setting",
        tooltip="each line of text checks the backdrop right behind it "
                "and shifts lighter or darker where it would be hard to "
                "read. text that already reads keeps the theme's colour.",
    ),
    # ---- appearance · motion & sound ----
    OptionDesc(
        key="motion", label="motion", kind="choice",
        tab="appearance", section="motion & sound",
        choices="motion_choices", per_preset=True,
        live="apply_motion_setting",
        tooltip="gates every animation in the app.",
    ),
    OptionDesc(
        key="text_transition", label="text transition", kind="choice",
        tab="appearance", section="motion & sound",
        choices="text_transition_choices",
        live="apply_text_transition_setting",
        tooltip="how the title changes when the track does. motion off makes it instant.",
    ),
    OptionDesc(
        key="art_transition", label="art transition", kind="choice",
        tab="appearance", section="motion & sound",
        choices="art_transition_choices",
        live="apply_art_transition_setting",
        tooltip="how the album art changes when the track does. motion off makes it instant.",
    ),
    OptionDesc(
        key="ui_sounds_enabled",
        label="ui sounds (nav · modals · toggles · auto-mutes during "
              "playback)",
        kind="bool", tab="appearance", section="motion & sound",
        per_preset=True, live="apply_ui_sounds_setting",
    ),
    # ---- appearance · visualizer ----
    OptionDesc(
        key="audio_device", label="visualizer audio", kind="choice",
        tab="appearance", section="visualizer",
        choices="audio_device_choices", live="apply_audio_device_setting",
        tooltip="which monitor source the visualizer captures. also in "
                "the visualizer's own [style] menu; auto = tide's audio only.",
    ),
    OptionDesc(
        key="visualizer_layout", label="layout", kind="choice",
        tab="appearance", section="visualizer",
        choices="visualizer_layout_choices",
        live="apply_visualizer_setting",
        tooltip='how many tiles share the tab and how they sit. hover a tile and hit [edit] to change it.',
    ),
    OptionDesc(
        key="visualizer_tile_1", label="tile 1", kind="choice",
        tab="appearance", section="visualizer",
        choices="visualizer_tile_choices",
        live="apply_visualizer_setting",
        tooltip="the big / top-left / only tile. tiles beyond the layout's count are remembered for when it grows.",
    ),
    OptionDesc(
        key="visualizer_tile_2", label="tile 2", kind="choice",
        tab="appearance", section="visualizer",
        choices="visualizer_tile_choices",
        live="apply_visualizer_setting",
        tooltip="second tile. tiles beyond the layout's count are remembered for when it grows.",
    ),
    OptionDesc(
        key="visualizer_tile_3", label="tile 3", kind="choice",
        tab="appearance", section="visualizer",
        choices="visualizer_tile_choices",
        live="apply_visualizer_setting",
        tooltip="third tile. tiles beyond the layout's count are remembered for when it grows.",
    ),
    OptionDesc(
        key="visualizer_tile_4", label="tile 4", kind="choice",
        tab="appearance", section="visualizer",
        choices="visualizer_tile_choices",
        live="apply_visualizer_setting",
        tooltip="fourth tile (quad only). tiles beyond the layout's count are remembered for when it grows.",
    ),
    OptionDesc(
        key="visualizer_look", label="look", kind="choice",
        tab="appearance", section="visualizer",
        choices=(("auto", "auto (follow the personality)"),
                 ("blocks", "blocks"), ("glow", "glow")),
        live="apply_visualizer_setting",
        tooltip='blocks: hard cells and an inverse flash. glow: soft bars, bloom and rings off every kick.',
    ),
    OptionDesc(
        key="visualizer_flash", label="kick flash", kind="choice",
        tab="appearance", section="visualizer",
        choices=(("off", "off"), ("soft", "soft"), ("hard", "hard")),
        live="apply_visualizer_setting",
        tooltip='how hard a kick lands on the scenes. hard also flashes the whole scene, on downbeats and big hits only.',
    ),
    OptionDesc(
        key="visualizer_trails", label="strobe trails", kind="bool",
        tab="appearance", section="visualizer",
        live="apply_visualizer_setting",
        tooltip='each kick leaves a fading ghost of the bars (or the scope line) behind the live ones.',
    ),
    OptionDesc(
        key="visualizer_ripple", label="outline ripple", kind="bool",
        tab="appearance", section="visualizer",
        live="apply_visualizer_setting",
        tooltip='each kick sends a light running round the tile outlines, out from the middle of the grid.',
    ),
    OptionDesc(
        key="visualizer_bars", label="bars", kind="choice",
        tab="appearance", section="visualizer",
        choices=((16, "16"), (32, "32"), (48, "48"), (64, "64")),
        live="apply_visualizer_setting",
    ),
    OptionDesc(
        key="visualizer_deck_span", label="deck span", kind="choice",
        tab="appearance", section="visualizer",
        choices=((8, "8 seconds"), (16, "16 seconds"), (32, "32 seconds")),
        live="apply_visualizer_setting",
        tooltip='how much of the song the beat deck shows at once.',
    ),
    OptionDesc(
        key="visualizer_classic", label="classic renderer", kind="choice",
        tab="appearance", section="visualizer",
        choices="visualizer_classic_choices",
        live="apply_visualizer_setting",
        tooltip="what a 'classic renderer' tile draws: the pre-2.3 styles.",
    ),
    OptionDesc(
        key="visualizer_caption", label="title over the scene", kind="bool",
        tab="appearance", section="visualizer",
        live="apply_visualizer_setting",
        tooltip='title and artist over the first spectrum, mirror or scope tile.',
    ),
    OptionDesc(
        key="visualizer_fps", label="frame rate", kind="choice",
        tab="appearance", section="visualizer",
        choices=((60, "60 fps"), (30, "30 fps (lighter)")),
        live="apply_visualizer_setting", advanced=True,
        tooltip='repaint rate while the visualizer is on screen. 60 drops to 30 by itself while frames are expensive (a huge window); either way it stops repainting when paused.',
    ),

    # ---- playback · instant play ----
    OptionDesc(
        key="prefetch_hover", label="pre-resolve stream on hover",
        kind="bool", tab="playback", section="instant play",
        live="apply_prefetch_setting",
        tooltip="resolves stream urls before you click so playback starts "
                "faster.",
    ),
    OptionDesc(
        key="prefetch_warm_results", label="warm results", kind="choice",
        tab="playback", section="instant play",
        choices=((0, "off"), (2, "top 2"), (3, "top 3"), (5, "top 5")),
        tooltip="how many top search hits to resolve in the background. "
                "read per-search — no restart needed.",
    ),
    # ---- playback · radio ----
    OptionDesc(
        key="radio_mix", label="radio mix", kind="choice",
        tab="playback", section="radio",
        choices=(
            ("balanced", "balanced · songs you know + new finds"),
            ("familiar", "familiar · mostly songs you know"),
            ("discover", "discover · mostly new to you"),
            ("all", "all · youtube's plain radio"),
        ),
        tooltip="youtube music only. a radio that's already playing "
                "switches on its next refill.",
    ),
    # ---- playback · speed ----
    OptionDesc(
        key="preserve_pitch", label="preserve pitch when changing speed",
        kind="bool", tab="playback", section="speed",
        live="apply_pitch_setting",
        tooltip="mpv's scaletempo keeps pitch steady as speed changes. "
                "default off — the tide aesthetic is the slowed / "
                "sped-with-pitch one.",
    ),
    # ---- playback · pause ----
    OptionDesc(
        key="fade_on_pause", label="fade on pause and resume", kind="bool",
        tab="playback", section="pause",
        live="apply_fade_setting",
        tooltip="a quarter-second fade out on pause, back in on resume. "
                "off cuts straight to silence. motion off skips the fade.",
    ),

    # ---- integrations · play reporting ----
    OptionDesc(
        key="report_plays", label="report plays to youtube music",
        kind="bool", tab="integrations", section="play reporting",
        tooltip="on: tide sends the same play event the yt music web "
                "player sends, to your own account and nowhere else, so "
                "your recommendations learn from tide plays. read at "
                "play time — no push needed. (the accept path must still "
                "stamp report_plays_answered when this is touched.)",
    ),

    # ---- integrations · discord presence ----
    OptionDesc(
        key="discord_enabled", label="show what i'm playing on discord", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        tooltip="on: your discord profile shows the song, artist and cover "
                "while tide plays. off: tide sends discord nothing. only "
                "works while the discord app is running.",
    ),
    OptionDesc(
        key="discord_lyrics_enabled", label="show the live lyric", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        tooltip="the current synced line replaces artist · album on your "
                "profile. fast lines show two at a time so none get "
                "skipped, and a long instrumental break shows three dots. "
                "everyone can see it, and lyrics can be explicit.",
    ),
    OptionDesc(
        key="discord_censor", label="censor explicit words", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        tooltip="swear words in the live lyric show as f***, first letter "
                "kept. only matters with the live lyric on. the word list "
                "is short, so some will slip through.",
    ),
    OptionDesc(
        key="discord_show_paused", label="keep a '⏸ paused' presence instead of clearing it", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
    ),
    OptionDesc(
        key="discord_show_progress", label="show the elapsed / total progress bar", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
    ),
    OptionDesc(
        key="discord_status_display", label="member list shows", kind="choice",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        choices=(
            ("song", "the song"),
            ("app", "the app name"),
        ),
        tooltip="what people see next to your name in a server: "
                "\"listening to <song>\" or \"listening to <application "
                "name>\".",
    ),
    OptionDesc(
        key="discord_links", label="link the song and add a listen button", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        tooltip="title, artist and cover open the track on its service. "
                "the button shows for everyone else, not on your own "
                "profile. local files never get links.",
    ),
    OptionDesc(
        key="discord_hide_local", label="don't share local files", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
    ),
    OptionDesc(
        key="discord_hidden", label="hide from discord for now", kind="bool",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        tooltip="clears your presence until you switch it back. the tray "
                "menu has the same switch.",
    ),
    OptionDesc(
        key="discord_activity_type", label="activity verb", kind="choice",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        choices=(
            ("listening", "listening to …"),
            ("playing", "playing …"),
            ("watching", "watching …"),
        ),
        advanced=True,
    ),
    OptionDesc(
        key="discord_details_template", label="line 1", kind="str",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        advanced=True,
        tooltip="takes {title} {artists} {album} {source}. empty is "
                "{title}.",
    ),
    OptionDesc(
        key="discord_state_template", label="line 2", kind="str",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        advanced=True,
        tooltip="takes {title} {artists} {album} {source}. empty is "
                "{artists} · {album}. a live lyric still takes over while "
                "one plays.",
    ),
    OptionDesc(
        key="discord_app_id", label="use my own application id", kind="str",
        tab="integrations", section="discord",
        live="apply_discord_setting",
        advanced=True,
        tooltip="optional. tide has its own discord application, so you "
                "don't need one. paste the id of an application you made "
                "(discord.com/developers/applications) and discord shows "
                "its name and pictures instead. empty uses tide's.",
    ),

    # ---- integrations · updates ----
    OptionDesc(
        key="check_updates", label="tell me when a new tide is out",
        kind="bool", tab="integrations", section="updates",
        tooltip="once at launch, tide asks github for its latest release. "
                "nothing about you goes with it. takes effect next launch. "
                "flatpak builds never ask, flathub tells you itself.",
    ),

    # ---- windows · mini player ----
    OptionDesc(
        key="mini_mode_default", label="start in mini player",
        kind="bool", tab="windows", section="mini player",
        tooltip="startup-only — the next launch opens straight into the "
                "mini.",
    ),
    OptionDesc(
        key="mini_backdrop_style", label="backdrop", kind="choice",
        tab="windows", section="mini player",
        choices="companion_backdrop_choices", per_preset=True,
        live="apply_mini_setting",
    ),
    OptionDesc(
        key="mini_progress_style", label="progress", kind="choice",
        tab="windows", section="mini player",
        choices=(
            ("ring", "border ring · the window edge fills"),
            ("thin", "thin bar"),
        ),
        live="apply_mini_setting",
    ),
    OptionDesc(
        key="mini_ticker", label="live synced-lyric ticker line",
        kind="bool", tab="windows", section="mini player",
        live="apply_mini_setting",
    ),
    OptionDesc(
        key="mini_zen", label="auto-hide controls when idle",
        kind="bool", tab="windows", section="mini player",
        live="apply_mini_setting",
    ),
    OptionDesc(
        key="mini_pulse", label="backdrop breathes with the bass",
        kind="bool", tab="windows", section="mini player",
        per_preset=True, live="apply_mini_setting",
    ),
    OptionDesc(
        key="mini_pulse_resize",
        label="window breathes too · resizes on bass",
        kind="bool", tab="windows", section="mini player",
        live="apply_mini_setting",
        tooltip="the card physically swells from its center on bass — "
                "rides the pulse envelope, so it needs the pulse on.",
    ),
    OptionDesc(
        key="mini_show_visualizer", label="visualizer instead of album art",
        kind="bool", tab="windows", section="mini player",
        live="apply_mini_setting",
        tooltip="the capture only runs while the vis page is on screen "
                "and something is playing.",
    ),
    # ---- windows · fullscreen ----
    OptionDesc(
        key="fullscreen_backdrop_style", label="backdrop", kind="choice",
        tab="windows", section="fullscreen",
        choices="companion_backdrop_choices", per_preset=True,
        live="apply_fullscreen_setting",
        # No hotkey named on purpose: this layer can't read the live
        # keymap, and a hardcoded "f11" goes stale on rebind. The [⤢]
        # button's tooltip advertises the live binding.
        tooltip="the lean-back now-playing window (the [⤢] button on "
                "the strip).",
    ),
    OptionDesc(
        key="fullscreen_pulse", label="backdrop swells with the bass",
        kind="bool", tab="windows", section="fullscreen",
        per_preset=True, live="apply_fullscreen_setting",
        tooltip="shares the mini's capture consumer; only runs while the "
                "window is up.",
    ),
    OptionDesc(
        key="fullscreen_visualizer", label="visualizer", kind="choice",
        tab="windows", section="fullscreen",
        choices="fullscreen_visualizer_choices",
        live="apply_fullscreen_setting",
        tooltip="a moving picture behind the cover and the lyrics, in "
                "the cover's colours. it takes the backdrop's place. in "
                "fullscreen, v goes to the next one.",
    ),
)


# ---------------------------------------------------------------------------
# fields with no descriptor — each with its reason
# ---------------------------------------------------------------------------

# Every Settings field NOT in the registry, with why: another GUI
# surface owns it, or it's bookkeeping no user sets.
INTERNAL_FIELDS: frozenset[str] = frozenset({
    # bookkeeping — stamped by the app, never chosen by the user
    "first_launch_complete",    # onboarding-completion stamp
    "preset",                   # active personality id — chooser/switcher owns it
    "preset_chosen",            # explicit-pick stamp for the chooser
    "preset_state",             # per-personality stash — presets.py owns it
    "window_sizes",             # per-layout size memory — resize/close record it
    "report_plays_answered",    # one-time upgrade-pointer stamp
    # remembered widget state — the surface that shows it owns it
    "mini_lyrics_open",         # the mini's lyrics panel remembers itself
    "lyrics_romanized",         # the lyrics' right-click menu owns it
    "nav_rail_collapsed",       # the rail's own chevron (and Ctrl+B) owns it
    "mini_pin",                 # the mini's own right-click menu owns pinning
    "fullscreen_pane",          # the fullscreen window's pane toggles own it
    "volume",                   # the player bar's volume control owns it
    "output_device_label",      # the output picker's remembered name for its device
    "sleep_preset_minutes",     # the sleep popover remembers its last pick
    "playback_speed",           # the speed button owns it (debounced save)
    # owned by a dedicated tool / panel
    "audio_fx_state",           # the fx rack owns it (json blob, own panel)
    "layout_overrides",         # the strip builder owns per-slot variants
    "keymap",                   # the keymap editor owns bindings
    "glyph_overrides",          # the glyph editor owns per-glyph swaps
    # owned by the source panel (its gears do creds, dirs, toggles)
    "sources_enabled",          # per-source on/off lives on the source page
    "active_source",            # picked by using the source page
    "federated_search",         # the source page's federate checkbox
})


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def resolve_choices(desc: OptionDesc) -> tuple[tuple[object, str], ...]:
    """Concrete (value, label) rows — inline tuples pass through,
    provider names get called. Raises on missing choices or a dangling
    provider (the meta-test catches both)."""
    if desc.choices is None:
        raise ValueError(f"{desc.key} has no choices (kind={desc.kind})")
    if isinstance(desc.choices, str):
        provider = globals().get(desc.choices)
        if provider is None or not callable(provider):
            raise KeyError(
                f"{desc.key}: choices provider {desc.choices!r} is not a "
                f"function in settings_schema"
            )
        return tuple((value, label) for value, label in provider())
    return tuple(desc.choices)


def by_key() -> dict[str, OptionDesc]:
    """{field name: descriptor} for engine-side lookups."""
    return {desc.key: desc for desc in REGISTRY}


def coverage_report() -> tuple[list[str], list[str]]:
    """Returns ``(missing, orphaned)``: Settings fields covered by
    neither REGISTRY nor INTERNAL_FIELDS, and registry keys that aren't
    dataclass fields. The meta-test asserts both empty."""
    field_names = {f.name for f in _dataclass_fields(Settings)}
    registry_keys = [desc.key for desc in REGISTRY]
    covered = set(registry_keys) | INTERNAL_FIELDS
    missing = sorted(field_names - covered)
    orphaned = sorted(key for key in registry_keys if key not in field_names)
    return missing, orphaned


def stash_membership_consistent() -> list[str]:
    """Registry keys whose per_preset flag disagrees with
    presets.STASH_FIELDS — the dialog's per-preset row markers lie
    unless this comes back empty."""
    stashed = set(presets.STASH_FIELDS)
    return sorted(
        desc.key for desc in REGISTRY
        if desc.per_preset != (desc.key in stashed)
    )
