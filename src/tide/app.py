"""Application bootstrap: ensure auth, wire up api + player + window."""
from __future__ import annotations

import argparse
import ctypes
import locale
import os
import sys

# mpv requires LC_NUMERIC=C; set it before anything else can touch locale.
locale.setlocale(locale.LC_NUMERIC, "C")


def _tune_malloc():
    """glibc gives every thread that allocates its own malloc arena and
    never hands a fragmented one back. tide runs ~30 threads (Qt's pool,
    mpv, workers, capture), which left a couple hundred MB of mostly free
    arena resident. Two arenas, set before any thread starts, plus a
    periodic malloc_trim (see run) keep RSS near what is actually live.
    Returns libc for the trim, or None off glibc (musl has no mallopt)."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.mallopt(-8, 2)              # M_ARENA_MAX
        libc.malloc_trim.argtypes = [ctypes.c_size_t]
    except (OSError, AttributeError):
        return None
    return libc


_LIBC = _tune_malloc()
# How often freed heap pages are returned to the system.
_TRIM_INTERVAL_MS = 90_000

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QStyleFactory

from . import audio_fx, auth, auth_spotify, cache, config, perf, qthreads, session as session_module, settings as settings_module, theming, ui_sounds as ui_sounds_module
from .api import Api
from .playback import MpvBackend, PlaybackRouter
from .playback.librespot_backend import LibrespotBackend
from .player import Player
from .sources import registry as source_registry
from .sources.base import NullSource
from .sources.spotify import HAVE_SPOTIPY, SpotifySource
from .sources.subsonic import SubsonicConfig, SubsonicSource
from .sources.ytmusic import YTMusicSource
from .ui.window import MainWindow
from .ui.wizard import SignInDialog

perf.launch("imports done")


DEFAULT_THEME = "brutalist-mono"


def _mac_app_behaviour(app, window) -> None:
    """What a Mac app does that Qt leaves to the app.

    Quit (cmd+Q, the Dock's menu, logging out) asks every window to close
    first, and the main window's "close" hides to the menu bar icon
    instead, which would cancel the quit. So a quit marks the window as
    really closing before the windows are asked.

    Clicking tide in the Dock, or switching to it, while none of its
    windows shows brings the main one back: the Dock icon is how a Mac
    user finds an app that's still running."""
    from PySide6.QtCore import QEvent, QObject, Qt

    class _Quit(QObject):
        def eventFilter(self, obj, ev):  # noqa: N802 - Qt's name
            if ev.type() == QEvent.Quit:
                window._wants_quit = True
            return False

    window._mac_quit_filter = _Quit(app)
    app.installEventFilter(window._mac_quit_filter)

    def on_state(state) -> None:
        if state != Qt.ApplicationActive or getattr(window, "_wants_quit", False):
            return
        shown = [w for w in app.topLevelWidgets()
                 if w.isVisible() and w.isWindow() and not w.inherits("QMenu")]
        if shown:
            return
        if hasattr(window, "present_active"):
            window.present_active()
        else:
            window.showNormal()
            window.raise_()
            window.activateWindow()

    app.applicationStateChanged.connect(on_state)


def ensure_signed_in():
    """Return a valid YTMusic client, prompting via GUI if needed. Used as
    the on-demand sign-in path AFTER onboarding (e.g. user toggles YT
    Music on in Settings → Sources). The first-launch wizard has its own
    embedded sign-in step that calls into the same SignInDialog."""
    if auth.have_auth():
        try:
            return auth.yt_client()
        except Exception:
            # Building the client makes a network call (visitor-id fetch), so
            # this can fail transiently even when the saved cookies are fine.
            # Do NOT delete them here — that used to sign the user out on a
            # network blip with no way back. Leave the file and fall through
            # to the import dialog; a later launch with connectivity just
            # works, and the Sources tab now has an in-app [sign in] button.
            pass

    dlg = SignInDialog()
    if dlg.exec() != dlg.DialogCode.Accepted:
        return None
    try:
        return auth.yt_client()
    except Exception as exc:
        QMessageBox.critical(None, "tide", f"couldn't connect to youtube music:\n\n{exc}")
        return None


def run_onboarding_if_needed(user_settings):
    """Show the OnboardingDialog if this is a first launch. Mutates and
    persists user_settings with the user's choices. Returns True if the
    wizard ran and was accepted (or wasn't needed); False if the user
    cancelled — caller should abort startup in that case."""
    if user_settings.first_launch_complete:
        return True
    from .ui.onboarding import OnboardingDialog
    dlg = OnboardingDialog()
    if dlg.exec() != dlg.DialogCode.Accepted:
        return False
    r = dlg.result_data()
    # Apply everything the user picked.
    user_settings.theme = r.theme_slug
    user_settings.adaptive_accent = bool(r.adaptive_accent)
    # One wizard toggle drives the whole living-background experience;
    # style stays the "field" default — refinable in Settings → appearance.
    user_settings.adaptive_background = bool(r.adaptive_background)
    user_settings.adaptive_pulse = bool(r.adaptive_background)
    user_settings.motion = r.motion
    user_settings.ui_scale = r.ui_scale
    from . import plugin_migrate
    picked = dict(r.sources_enabled)
    # sources that come from store plugins since 3.0: a pick queues its
    # plugin (installed once the store answers); one left unpicked keeps no
    # switch, so installing the plugin later starts it on
    for slug, plugin in plugin_migrate.SOURCE_PLUGINS.items():
        if picked.pop(slug, False):
            picked[slug] = True
            seed = {"folder": r.local_dir} if slug == "local" and r.local_dir else None
            plugin_migrate.queue_install(plugin, seed)
    user_settings.sources_enabled = picked
    user_settings.active_source = r.active_source
    if getattr(r, "subsonic_authed", False) and r.subsonic_url:
        user_settings.subsonic_url = r.subsonic_url
        user_settings.subsonic_user = r.subsonic_user
        user_settings.subsonic_pass = r.subsonic_pass
        user_settings.subsonic_auth_style = r.subsonic_auth_style or "salt"
    # Optional integrations step: discord presence is part of tide again,
    # so the pick is just the setting.
    user_settings.discord_enabled = bool(r.discord_enabled)
    # Play reporting: only persisted when the step was actually answered —
    # a cancelled wizard must not count as a privacy decision.
    if getattr(r, "report_plays_answered", False):
        user_settings.report_plays = bool(r.report_plays)
        user_settings.report_plays_answered = True
    user_settings.first_launch_complete = True
    # v2.0: the aesthetic step's pick IS the personality pick — file the
    # wizard's state under it and re-apply BEFORE MainWindow exists (1.x
    # applied theme+layout pre-wizard only, so a modern pick rendered on
    # brutalist slot variants forever).
    from . import presets
    preset_id = r.aesthetic if r.aesthetic in presets.BUILTINS else "modern"
    # seed slot prefs from the picked theme — the reset a live flip does
    # (window._maybe_apply_theme_slot_prefs), by hand for the unobserved one
    try:
        for t in theming.manager().list_themes():
            if t.slug == r.theme_slug and t.slots:
                user_settings.layout_overrides = dict(t.slots)
                break
    except Exception:
        pass
    # scale before theme (ordering contract) — otherwise the whole first
    # session renders at the pre-wizard scale
    from .ui import scale as scale_module
    scale_module.set_factor(user_settings.ui_scale)
    # drop the pre-wizard adoption's stash (bookkeeping, not a visit) — a
    # later flip should start from builtins, not a phantom snapshot
    if user_settings.preset and user_settings.preset != preset_id:
        user_settings.preset_state.pop(user_settings.preset, None)
    user_settings.preset = preset_id
    presets.stash(user_settings)   # the wizard's picks ARE this preset's stash
    # stamped here too so the full save below carries the answer
    user_settings.preset_chosen = True
    try:
        settings_module.save(user_settings)
    except Exception:
        pass
    # route (b1) hands off to the shared commit; the preset is already
    # active, so apply_preset same-id path — the wizard's stash stands
    commit_personality_choice(user_settings, preset_id, window=None)
    return True


# ---------------------------------------------------------------------------
# "choose your tide" routes (v2.0 phase 4): (b1) fresh install — the
# wizard's aesthetic step, pre-window; (b2) update into 2.0 —
# run_chooser_if_needed(), once, pre-window; (b3) settings re-pick —
# run_chooser() with the live MainWindow (flip via window.switch_preset).
# All commit through commit_personality_choice(); the dialog itself
# writes nothing — this module persists.
# ---------------------------------------------------------------------------


def _seed_first_visit_slots(user_settings, preset_id: str) -> None:
    """Pre-window twin of MainWindow.switch_preset's first-visit seeding:
    a never-visited personality's restore() would land the Settings
    default layout_overrides instead of its builtin theme's ``[slots]``
    prefs. No-op when the preset is active or has a stash (a re-pick
    never resets remembered tweaks)."""
    from . import presets
    if preset_id == user_settings.preset or preset_id in user_settings.preset_state:
        return
    try:
        theme_slug = presets.builtin(preset_id).theme
    except KeyError:
        return
    try:
        for t in theming.manager().list_themes():
            if t.slug == theme_slug and getattr(t, "slots", None):
                user_settings.preset_state[preset_id] = {
                    "layout_overrides": dict(t.slots),
                }
                break
    except Exception:
        pass


def commit_personality_choice(user_settings, preset_id: str, *, window=None) -> bool:
    """Commit an explicit personality pick — the shared tail of all three
    chooser routes. Returns False (changing nothing) for an unknown id.
    ``preset_chosen`` is stamped BEFORE the apply so apply_preset's
    field-scoped save carries it: one write, not two. A live window
    holding this same Settings object routes the flip through
    MainWindow.switch_preset; otherwise plain apply_preset with the
    seeding done here (ordering lives in presets.apply_preset for both).
    """
    from . import presets
    if preset_id not in presets.BUILTINS:
        return False
    # gated on the STAMP, not the id — an answered question makes this a
    # RE-PICK, which keeps every tweak (see presets.claim_builtin). Route
    # (b1) stamps before handing off, so wizard answers are never claimed.
    if not user_settings.preset_chosen and preset_id == user_settings.preset:
        presets.claim_builtin(user_settings, preset_id)
    user_settings.preset_chosen = True
    if (window is not None and hasattr(window, "switch_preset")
            and getattr(window, "_settings", None) is user_settings):
        window.switch_preset(preset_id)
    else:
        _seed_first_visit_slots(user_settings, preset_id)
        presets.apply_preset(user_settings, preset_id, window=None)
    return True


def dismiss_personality_choice(user_settings) -> None:
    """The chooser was waved away. Stamp the question as ASKED and
    change NOTHING else — the adopted preset and every visual field stay
    put (the migration invariant's last mile). Not "maybe later"
    (nagging forever), not a default pick (a silent look change)."""
    if user_settings.preset_chosen:
        return
    user_settings.preset_chosen = True
    try:
        settings_module.save_fields(user_settings, "preset_chosen")
    except Exception:
        # best effort — worst case is being asked once more next launch
        pass


def run_chooser(user_settings, *, parent=None, window=None) -> str:
    """Show "choose your tide" modally and commit the result. Returns
    the chosen id, or "" when dismissed. Shared by (b2) and (b3); the
    only difference is ``window``."""
    from .ui.chooser import ChooserDialog, PANE_ORDER
    initial = (user_settings.preset if user_settings.preset in PANE_ORDER
               else PANE_ORDER[0])
    dlg = ChooserDialog(parent, initial=initial)
    try:
        dlg.exec()
        choice = dlg.choice()
    finally:
        # queue the C++ teardown rather than dropping the local
        # synchronously — the modal-from-click crash family
        dlg.deleteLater()
    if choice:
        commit_personality_choice(user_settings, choice, window=window)
    else:
        dismiss_personality_choice(user_settings)
    return choice


def run_chooser_if_needed(user_settings) -> str:
    """(b2) offer the chooser exactly once: settings exist but nobody
    ever picked. ``preset_chosen`` is stamped either way, so the second
    launch skips past. Exception-guarded — if the chooser can't build,
    the user still gets their player, and the stamp is NOT written: they
    were never asked, so the offer stands next launch."""
    if user_settings.preset_chosen or not user_settings.first_launch_complete:
        return ""
    try:
        return run_chooser(user_settings)
    except Exception:
        return ""


def _reassert_cli_theme(cli_theme: str | None) -> None:
    """Re-apply the run-only ``--theme`` override after the boot
    side-quests: a wizard/chooser commit re-applies the personality's
    theme bundle, so without this ``tide --theme nord`` loses its
    argument exactly when either fires. Otherwise a harmless repeat.
    """
    if not cli_theme:
        return
    theming.manager().apply(cli_theme)


def _bootstrap_preset(user_settings, cli_theme: str | None = None) -> None:
    """Startup preset bootstrap — pre-window, pre-wizard. A pre-2.0
    config (``preset == ""``) is silently filed under the personality its
    theme belongs to; the stash snapshots every field verbatim, so an
    upgrader's first 2.0 frame is identical to their last 1.x one. Then
    the active preset is pushed through the managers in contract order.
    Adoption persists only for real upgraders — a cancelled wizard keeps
    leaving no settings file. ``cli_theme`` applies on top, run-only; it
    never lands in settings or the stash.
    """
    from . import presets
    theming.manager().refresh()
    from . import layout as layout_module
    layout_module.manager().refresh()
    # an unrecognized preset with no stash (hand-edited file, downgrade
    # past a future third preset) must not crash the launch — treat as
    # pre-2.0 and re-adopt. An unknown id WITH a stash keeps working.
    if (user_settings.preset
            and user_settings.preset not in presets.BUILTINS
            and user_settings.preset not in user_settings.preset_state):
        user_settings.preset = ""
    adopted = not user_settings.preset
    if adopted:
        presets.adopt_current(user_settings)
        if user_settings.first_launch_complete:
            # migration invariant, size half: 1.x resized to 1100x720
            # every launch, so seed that as the remembered size — else a
            # focused/dj-deck upgrader's first frame is the layout default
            user_settings.window_sizes.setdefault(
                user_settings.layout or "classic", [1100, 720])
    presets.apply_preset(user_settings, user_settings.preset, window=None,
                         persist=False)
    if adopted and user_settings.first_launch_complete:
        try:
            settings_module.save_fields(user_settings, "preset",
                                        "preset_state", "window_sizes")
        except Exception:
            pass
    if cli_theme:
        theming.manager().apply(cli_theme)
    # an empty/vanished slug falls back — never leave the app unstyled
    if theming.manager().current() is None:
        theming.manager().apply(DEFAULT_THEME)


def _boot_glyph_overrides(user_settings) -> None:
    """Push saved per-glyph overrides into the registry BEFORE the window
    is constructed — transport labels draw through glyphs.glyph() at
    build time. (Personality flips re-apply via apply_preset_visuals.)"""
    from . import glyphs
    glyphs.set_overrides(dict(user_settings.glyph_overrides or {}))


def _attach_settings(window, user_settings) -> None:
    """Bind the live Settings to the window and re-key the shortcuts.
    _wire_shortcuts runs inside MainWindow's constructor, before this
    attach — without the rebind, a saved custom keymap would only apply
    after the first keymap-editor accept."""
    window._settings = user_settings
    window.rebind_shortcuts()


def _instance_message_handler(raise_target: list):
    """Command router for pokes from a second tide launch (instance.py).
    ``raise_target`` is a one-slot list run() fills with the MainWindow;
    earlier commands are dropped. Delivery is mid-signal-emission, so the
    show/raise defers via singleShot(0) — the modal-from-click family."""
    def _on_command(command: str) -> None:
        window = raise_target[0]
        if command != "raise" or window is None:
            return
        QTimer.singleShot(0, window.present_active)
    return _on_command


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="tide", description="a multi-source music player")
    parser.add_argument("--theme", help="theme slug to load (overrides saved preference)")
    parser.add_argument("--list-themes", action="store_true", help="print available themes and exit")
    parser.add_argument("--no-plugins", action="store_true",
                        help="start without any plugins (they stay switched on for next time)")
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> int:
    config.ensure_dirs()
    # Trim art cache on startup so the directory doesn't grow forever.
    try:
        cache.prune_art_cache()
    except Exception:
        pass
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.list_themes:
        # No Qt app needed for a listing.
        for t in theming.discover_themes().values():
            print(f"{t.slug}\t{t.name}")
        return 0

    app = QApplication.instance() or QApplication(sys.argv)
    perf.launch("qt application up")
    if _LIBC is not None:
        trim = QTimer(app)
        trim.setInterval(_TRIM_INTERVAL_MS)
        trim.timeout.connect(lambda: _LIBC.malloc_trim(0))
        trim.start()
    # Pin the widget style: tide is styled entirely by theme QSS, and the
    # platform style underneath is not inert — KDE's Breeze plugin makes
    # QObject::connect calls during every full-app repolish, which deadlocks
    # inside QApplication.setStyleSheet on PySide6 + py3.14. Fusion is the
    # neutral built-in, and it renders the themes identically on every desktop.
    fusion = QStyleFactory.create("Fusion")
    if fusion is not None:
        # Behind a thin proxy whose only job is to let plain-text labels
        # read the backdrop behind them (ui/legibility.py).
        from .ui import legibility
        legibility.install(app, fusion)
    app.setApplicationName("tide")
    app.setOrganizationName("tide")
    # Wayland matches a window to its icon by this name, and the flatpak
    # installs the desktop file under the app id. TIDE_DESKTOP_ID lets a
    # dev launcher use its own name: Plasma matches StartupWMClass before
    # the file name, so two .desktop files claiming "tide" split the
    # running window away from the pinned launcher.
    app.setDesktopFileName(
        config.FLATPAK_ID or os.environ.get("TIDE_DESKTOP_ID") or "tide")

    # One tide per config dir — a second launch pokes the live instance
    # and bows out (else two mpris services, two trays, two captures).
    # Claimed right after QApplication exists; delivery rides the loop.
    from . import instance as instance_module
    raise_target: list = [None]   # filled with the MainWindow once built
    guard = instance_module.acquire(_instance_message_handler(raise_target))
    if guard is None:
        delivered = instance_module.notify_running("raise")
        print("tide is already running"
              + (" — asked it to come forward" if delivered else ""))
        sys.exit(0)

    # 3.0: features that became store plugins take their settings with
    # them, before anything saves settings.toml without those keys
    from . import plugin_migrate
    try:
        plugin_migrate.collect()
    except Exception:
        import logging
        logging.getLogger("tide").exception("couldn't carry moved features' settings over")
    user_settings = settings_module.load()
    # 2.0 downgrade shield: archive the 1.x settings file once, before
    # any 2.0 save stamps preset fields into it (a later 1.x run would
    # drop them). Must precede the adoption persist below.
    settings_module.ensure_v1_backup()

    # Initialize the motion system once, before any UI is built. Reduced-
    # motion detection needs QGuiApplication.instance() (created above) to
    # be live; doing it here means every helper sees the right intensity
    # from the first frame.
    from .ui import motion as motion_module
    motion_module.initialize(user_settings.motion)

    # Lock in the UI scale BEFORE the theme applies. theming.apply() multi-
    # plies the typography size and the QSS @font_size token by scale.factor(),
    # so the first theme application has to see the correct scale or the
    # whole window renders at 1.0× and then snaps when settings are touched.
    from .ui import scale as scale_module
    scale_module.set_factor(user_settings.ui_scale)

    # Apply thumbnail override before any view paints.
    from .ui.track_row import set_thumbnail_override
    set_thumbnail_override(user_settings.show_thumbnails or "theme")

    # Register tide's bundled fonts so they're available regardless of
    # what's installed system-wide. The user's font/size/case overrides
    # ride the preset bootstrap below, before its one theme apply.
    theming.register_bundled_fonts()

    # Readability layer on before the first apply(): the manager defaults
    # it off, and set_text_contrast no-ops its restyle while no theme is
    # current, so flipping it here costs nothing and means the very first
    # frame is already composed with corrected inks.
    theming.manager().set_text_contrast(
        bool(getattr(user_settings, "adaptive_text_contrast", True)))

    # v2.0: theme+layout+motion+corners travel as a preset — applied
    # early so the wizard renders themed with the right variants
    _bootstrap_preset(user_settings, cli_theme=args.theme)
    perf.launch("settings and theme applied")

    # First-launch wizard. Runs once; subsequent launches skip past.
    if not run_onboarding_if_needed(user_settings):
        return 1

    # v2.0 route (b2), once — after the bootstrap (the panes preview real
    # themes), before MainWindow (the pick must be on the first frame)
    run_chooser_if_needed(user_settings)

    # Last thing that can move the theme has now run; put the run-only
    # --theme override back on top (see _reassert_cli_theme).
    _reassert_cli_theme(args.theme)

    # YT Music auth — only attempt if the source is enabled. tide can
    # launch with zero YT auth (another source, or a plugin's, can carry
    # it). Failure here doesn't abort startup; it just
    # leaves YT registered-but-disabled and surfaces a toast.
    yt = None
    if user_settings.sources_enabled.get("ytmusic", False):
        yt = ensure_signed_in()
        if yt is None:
            # User cancelled the sign-in. Auto-disable YT so the rest of
            # the app keeps working; user can re-enable via Settings later.
            user_settings.sources_enabled["ytmusic"] = False
            try:
                settings_module.save(user_settings)
            except Exception:
                pass

    perf.launch("youtube sign-in checked")
    # ---------- source registry (v1.2 multi-source) ----------
    reg = source_registry()
    # Registered even when signed out (yt is None), the same way Subsonic
    # registers without config: the source panel builds its rows from the
    # registry, so an unregistered source has no row — no toggle, no gear,
    # no [sign in]. That made a cancelled sign-in a one-way trip, since the
    # auto-disable above then kept ensure_signed_in() from ever running
    # again and nothing in the UI could undo it. Enabled only with a live
    # client; the row's [sign in] flips it back on via reauth_source().
    yt_source = YTMusicSource(yt)
    reg.register(yt_source, enabled=(yt is not None
                                     and user_settings.sources_enabled.get("ytmusic", False)))
    # v1.2.1 — Spotify. Registers only if (a) spotipy is installed, and
    # (b) the user has completed sign-in. The sources panel surfaces a
    # [connect] button otherwise. saved_tokens() reads the stored grant
    # WITHOUT refreshing: a refresh here would block the GUI thread on
    # the network (up to 15s offline), and a failed one used to drop the
    # source from the panel entirely for the whole session. The access
    # token refreshes lazily on first actual use, off-thread.
    sp_tokens = auth_spotify.saved_tokens() if HAVE_SPOTIPY else None
    if sp_tokens is not None and sp_tokens.refresh_token:
        spotify_source = SpotifySource(
            sp_tokens,
            token_provider=lambda: auth_spotify.current_tokens() or sp_tokens,
            on_token_refresh=auth_spotify.set_cached,
        )
        reg.register(spotify_source,
                     enabled=user_settings.sources_enabled.get("spotify", False))
    else:
        spotify_source = None
    # v1.2.1 — Subsonic / Navidrome. Registered unconditionally so the
    # source panel always shows the row (even when unconfigured), where
    # the gear button opens the connect dialog. SubsonicSource handles
    # the empty-config case gracefully — is_authenticated() returns False
    # without a network round-trip, and search/library calls short-circuit
    # the same way.
    sub_cfg = SubsonicConfig(
        url=user_settings.subsonic_url,
        user=user_settings.subsonic_user,
        password=user_settings.subsonic_pass,
        auth_style=user_settings.subsonic_auth_style or "salt",
    )
    subsonic_source = SubsonicSource(sub_cfg)
    # Auto-disable the source when there's no config, so federated search
    # / active-source picks don't try to talk to an unconfigured server.
    subsonic_enabled = (
        user_settings.sources_enabled.get("subsonic", False) and sub_cfg.is_complete()
    )
    reg.register(subsonic_source, enabled=subsonic_enabled)
    # Pick an active source: respect the user's persisted choice if it's
    # enabled; otherwise fall through to the first enabled source so the
    # main window has something to bind to.
    target_active = user_settings.active_source or "ytmusic"
    if not reg.is_enabled(target_active):
        for fallback in ("ytmusic", "subsonic", "spotify", "soundcloud", "bandcamp", "mixcloud", "local"):
            if reg.is_enabled(fallback):
                target_active = fallback
                break
    reg.set_active(target_active)

    # The active source is what the rest of the UI binds to as "self.api".
    # In the no-source-enabled corner case (user dismissed every source in
    # the wizard), fall back to NullSource so the UI has SOMETHING to bind
    # to and the views don't crash on first paint. A plugin's source takes
    # over through the registry once its plugin starts.
    # yt_source is registered even when signed out, so it only counts as a
    # fallback when it actually has a client behind it.
    api_obj = reg.active or (yt_source if yt is not None else None) or NullSource()

    # ---------- playback router ----------
    router = PlaybackRouter()
    router.register(MpvBackend())
    # v1.2.1 — Spotify via librespot. Registered whenever the user has
    # Spotify enabled; the backend itself no-ops cleanly when called
    # without saved tokens.
    if spotify_source is not None and user_settings.sources_enabled.get("spotify", False):
        librespot = LibrespotBackend(
            token_provider=auth_spotify.current_access_token,
            bitrate=int(user_settings.spotify_bitrate or 320),
            audio_device=user_settings.spotify_audio_device or "",
            connect_enabled=bool(user_settings.spotify_connect_enabled),
        )
        router.register(librespot)
    # v1.2.2+ will append MusicKitBackend here.
    player = router
    # Saved glyph overrides go live before any transport label is built.
    _boot_glyph_overrides(user_settings)
    perf.launch("sources and player ready")
    window = MainWindow(api_obj, player)
    perf.launch("window built")
    # Route second-launch "raise" pokes at the real window from here on,
    # and keep the instance guard alive (and findable) for the app's life.
    raise_target[0] = window
    window._instance_guard = guard

    # Restore last session (queue + paused at last position) before showing.
    saved_session = session_module.load()
    if saved_session is not None and saved_session.tracks:
        window.restore_session(saved_session)

    # tide-drawn titlebar (frameless + themed chrome). MUST precede the
    # first show(): setWindowFlag on a mapped window unmaps it, which used
    # to leave the window invisible at launch (tray icon only) whenever
    # the CSD titlebar was enabled.
    window.set_csd_titlebar(user_settings.csd_titlebar)

    # Settings on the window before the first show: the translucency check
    # below reads corner_style from here, and WA_TranslucentBackground only
    # takes effect on map — deciding it now avoids a native-window rebuild
    # (and its flicker) right after launch. Re-attached further down with
    # the rest of the live-reconfigure refs; both point at the same object.
    _attach_settings(window, user_settings)
    # CSD + rounded corners want an ARGB window so the corner arcs are
    # genuinely transparent instead of a dark bite of QSS bg.
    window._apply_window_translucency(theming.manager().current())

    # "start in mini player": skip showing the main window entirely — the
    # mini opens further down, once settings/adaptive/ambient are attached
    # (set_mini_mode consults all three).
    if not user_settings.mini_mode_default:
        window.show()
    perf.launch("window shown")

    # System integration: MPRIS2 (media keys + KDE/GNOME panel controls).
    # mpris.py needs QtDBus, which the Windows PySide6 wheels don't ship.
    mpris = None
    if sys.platform.startswith("linux"):
        from .mpris import MprisService
        mpris = MprisService(player, window.queue, window)
        if not mpris.start():
            print("tide: MPRIS2 registration failed (no session bus?)", file=sys.stderr)
    elif sys.platform == "win32":
        # Windows' own media controls (media keys, the overlay by the
        # volume flyout), or the bare media keys where those can't be had.
        from .smtc import start_media_controls
        mpris = start_media_controls(player, window.queue, window)
    elif sys.platform == "darwin":
        # macOS's Now Playing: media keys, headphone buttons, Control Center
        from .mac_media import start_media_controls
        mpris = start_media_controls(player, window.queue, window)

    # System tray (KDE/GNOME panel). Falls back silently if no tray host.
    from PySide6.QtWidgets import QSystemTrayIcon
    if QSystemTrayIcon.isSystemTrayAvailable():
        from .ui.tray import TideTray
        window._tray = TideTray(window, player, window.queue, parent=window)
        window.apply_tray_icon()
    else:
        window._tray = None
    if sys.platform == "darwin":
        _mac_app_behaviour(app, window)

    # Adaptive accent driver — shifts theme accent toward album art.
    from .ui.adaptive import AdaptiveDriver
    adaptive = AdaptiveDriver(window.queue)
    # The liquid backdrop draws the cover itself, not just its palette.
    # Connected before the enable calls below so the driver's immediate
    # re-fire for the current track lands in the backdrop too.
    adaptive.art_ready.connect(window.central_bg.set_art)
    adaptive.set_enabled(user_settings.adaptive_accent)
    # Also drive ambient backdrop extraction if the user wants the adaptive
    # background. This is independent of the accent shift.
    adaptive.set_background_enabled(user_settings.adaptive_background)
    window._adaptive = adaptive

    # Apply user's app-backdrop + corner preferences. CentralBg paints the
    # adaptive surface and clips corners; corner radius is also pushed as a sticky
    # theming override so widgets that use @radius (inputs, scrollbars)
    # match.
    from .ui.central_bg import corner_radius as _corner_radius
    window.central_bg.set_enabled(user_settings.adaptive_background)
    window.central_bg.set_style(user_settings.adaptive_background_style or "field")
    window.central_bg.set_motion(user_settings.motion or "lite")
    radius_px = _corner_radius(user_settings.corner_style)
    window.central_bg.set_radius(radius_px)
    # (The sticky @radius theming override is owned by the preset
    # bootstrap above — apply_preset sets or clears it pre-window.)

    # Ambient bass-pulse — drives the central gradient's swell from the audio
    # monitor while playing. App-wide, gated by the adaptive_pulse setting.
    from .ui.ambient import AmbientController
    ambient = AmbientController(
        player, window.central_bg,
        track_provider=lambda: window._current,
        stream_provider=window.current_stream_ref)
    ambient.set_pulse_enabled(
        user_settings.adaptive_pulse and user_settings.adaptive_background
    )
    window._ambient = ambient

    # Nav-rail icons (per the user's nav_icon_set preference).
    window.apply_nav_icons(user_settings.nav_icon_set or "off")

    # v2.0: one window-side push of every preset-owned visual.
    # hasattr-guarded while the method lands in window.py; the wiring
    # above stays — it CONSTRUCTS the drivers the method only re-pushes.
    if hasattr(window, "apply_preset_visuals"):
        window.apply_preset_visuals()

    # Home loads once the probe is back: the session is fresh by then and
    # the greeting has the account's first name. Nothing else loads home at
    # launch (only the nav button did), so it used to sit empty until
    # [refresh]. A hung rotation must not keep it empty, hence the fallback.
    from PySide6.QtCore import QObject as _HQObject, Signal as _HSignal

    class _HomeBridge(_HQObject):
        ready = _HSignal()

    home_started = [False]

    def _load_home_once() -> None:
        if home_started[0]:
            return
        home_started[0] = True
        try:
            window.explore_view.ensure_loaded()
        except Exception:
            pass

    home_bridge = _HomeBridge()
    home_bridge.ready.connect(_load_home_once)
    window._home_bridge = home_bridge

    # Cookie-death probe. Imported YT Music cookies expire silently: every
    # API call starts 401ing and the views above just render empty, so the
    # user's first hint was "the app feels broken". Fire one cheap
    # authenticated round-trip in the background; if it comes back
    # unauthenticated the source reports through the registry and the window
    # raises the "session expired → [sign in]" toast within seconds of
    # launch. Network blips raise non-auth errors and are ignored — never
    # sign anyone out over a dead wifi link.
    #
    # Before probing, freshen the session (the browser rotated it while
    # tide was closed): the stale pair would fail the probe for nothing.
    # Then the keeper keeps it fresh for as long as tide runs.
    from . import yt_session
    if yt is not None and reg.is_enabled("ytmusic"):
        from PySide6.QtCore import QRunnable, QThreadPool

        class _YtAuthProbe(QRunnable):
            def run(self_inner) -> None:
                try:
                    yt_session.freshen()
                except Exception:
                    pass
                try:
                    yt_source.probe_auth()
                except Exception:
                    pass
                home_bridge.ready.emit()

        QThreadPool.globalInstance().start(_YtAuthProbe())
        QTimer.singleShot(4000, _load_home_once)
    else:
        QTimer.singleShot(0, _load_home_once)
    yt_session.start_keeper()
    app.aboutToQuit.connect(yt_session.stop_keeper)

    # Once-a-day update check.
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtCore import QUrl as _QUrl
    from . import __version__, updates
    from .ui.toast import show_toast

    # The update check runs on a plain daemon thread (no Qt event loop), so
    # the old QTimer.singleShot(0, ...) delivery NEVER fired — the "new
    # release" toast was silently dead. Marshal to the GUI thread with a
    # Signal instead: emitting from the worker thread queues the slot onto
    # the window's (GUI) event loop via AutoConnection.
    from PySide6.QtCore import QObject as _QObject, Signal as _Signal

    class _UpdateBridge(_QObject):
        newer = _Signal(str, str)   # tag, url
        ready = _Signal(str)        # tag (windows: installer downloaded)

    def _show_update_toast(tag: str, url: str) -> None:
        # Only wire the "view" action to a validated GitHub URL (updates.py
        # already allowlists it; re-check here so this call site is safe on
        # its own). No URL → informational toast with no clickable action.
        safe_url = url if url.startswith("https://github.com/") else ""
        show_toast(
            window.toast_host(),
            f"new tide release: {tag}",
            action_label="view" if safe_url else None,
            on_action=(lambda: QDesktopServices.openUrl(_QUrl(safe_url))) if safe_url else None,
        )

    update_bridge = _UpdateBridge()
    update_bridge.newer.connect(_show_update_toast)
    window._update_bridge = update_bridge   # keep alive for the app's lifetime
    # flathub delivers updates itself; a toast pointing at github would
    # send flatpak users the wrong way.
    # The Windows build fetches the installer itself and only says when
    # it's ready; restart closes tide and the installer reopens it.
    restart_for_update = [False]

    def _show_update_ready(tag: str) -> None:
        def restart() -> None:
            restart_for_update[0] = True
            window.request_quit()
        show_toast(
            window.toast_host(),
            f"tide {tag.lstrip('v')} is ready. restart to update",
            action_label="restart",
            on_action=restart,
            lifetime_ms=15000,
        )

    update_bridge.ready.connect(_show_update_ready)
    if updates.windows_updates():
        try:
            updates.auto_update_in_background(__version__, update_bridge.ready.emit)
        except Exception:
            pass
    elif not config.in_flatpak() and getattr(user_settings, "check_updates", True):
        try:
            updates.check_in_background(__version__, update_bridge.newer.emit)
        except Exception:
            pass
    _attach_settings(window, user_settings)

    # v1.5 play reporting, upgrader path: the choice lives in the wizard,
    # which existing users will never see again — so point at the setting
    # exactly once. Shown after the window settles, stamped immediately
    # (one mention, not a nag; the toggle keeps existing either way).
    if (reg.is_enabled("ytmusic")
            and not getattr(user_settings, "report_plays_answered", False)):
        from PySide6.QtCore import QTimer as _QTimer

        def _report_plays_pointer() -> None:
            show_toast(
                window.toast_host(),
                "new setting: report plays to youtube music",
                action_label="settings",
                on_action=window.open_settings,
            )
        _QTimer.singleShot(2500, _report_plays_pointer)
        user_settings.report_plays_answered = True
        try:
            settings_module.save(user_settings)
        except Exception:
            pass
    # Prefetch toggles are consulted at fire time (hover/press handlers were
    # wired before settings existed), so pushing the attr here is enough.
    window._prefetch.hover_enabled = bool(user_settings.prefetch_hover)
    # The SourcePanel was constructed with a placeholder Settings; rebind to
    # the real one so toggles persist.
    try:
        window.source_view.bind_settings(user_settings)
    except Exception:
        pass
    window.apply_initial_volume(user_settings.volume)
    window.apply_output_device_setting()
    # Push persisted playback speed + pitch policy. set_pitch_correction
    # MUST come first so the speed change applies under the right filter
    # (toggling pitch-correction while speed != 1.0 can otherwise cause a
    # brief pitch-glitch on the next audio chunk).
    try:
        player.set_pitch_correction(bool(user_settings.preserve_pitch))
        player.set_speed(float(user_settings.playback_speed or 1.0))
        window.speed_btn.set_speed(float(user_settings.playback_speed or 1.0), emit=False)
        player.set_fade_on_pause(bool(user_settings.fade_on_pause))
    except Exception:
        pass

    # Audio FX rack — load persisted state, share ONE AudioFxState
    # instance between the full panel + the now-playing-strip button so
    # mutations stay in sync without extra plumbing. Push the initial
    # filter chain into mpv before the first track loads so a queued
    # track from the resumed session starts with the user's effects.
    try:
        fx_state = audio_fx.AudioFxState.from_json(user_settings.audio_fx_state or "")
        window.audio_fx_view.set_state(fx_state)
        window._fx_last_sound = fx_state.sound
        window.audio_fx_btn.set_state(fx_state, emit=False)
        player.set_audio_filter_chain(audio_fx.build_filter_chain(fx_state))
    except Exception:
        pass

    # UI sounds — short click feedback on nav / modals / toggles. Auto-
    # muted while music is playing so they never compete with the audio
    # the user is actually listening to. Default off; user opts in via
    # Settings → appearance → "ui sounds".
    ui_sounds = ui_sounds_module.UiSoundPlayer(parent=window)
    ui_sounds.set_enabled(bool(user_settings.ui_sounds_enabled))
    window.ui_sounds = ui_sounds
    # apply_preset_visuals above ran before this player existed — land
    # the personality's sound pack now (modern → "modern", else default)
    if hasattr(window, "_apply_sound_pack"):
        window._apply_sound_pack()

    # Everything set_mini_mode needs (window._settings, window._adaptive,
    # window._ambient) is attached above — safe to open the mini now. The
    # never-shown main window stays hidden; its hide() inside is a no-op.
    if user_settings.mini_mode_default:
        window.set_mini_mode(True)

    from .player import PlayState as _PlayState

    def _on_player_state_for_sounds(st):
        ui_sounds.set_muted(st == _PlayState.PLAYING)

    player.state_changed.connect(_on_player_state_for_sounds)
    # Seed mute state from the current player state — without this the
    # first state-change event is needed before the override applies.
    try:
        ui_sounds.set_muted(player.state == _PlayState.PLAYING)
    except Exception:
        pass

    # Discord presence is core. It starts before the plugins so it wins if
    # the old store plugin is also installed (see plugin_host.CORE_OWNED).
    from . import discord_presence, plugin_migrate as _migrate
    try:
        # someone who had the old store plugin set up keeps it, as core settings
        adopted = _migrate.adopt_discord_plugin(user_settings)
        if adopted:
            settings_module.save_fields(user_settings, *adopted)
    except Exception:
        pass
    window._discord = discord_presence.attach(window, player, window.queue, user_settings)

    # Plugins last: everything a ctx reaches for (window controls, queue,
    # volume, toasts) exists by now. A plugin that fails to start is
    # switched off with a toast; one that crashed tide on its last start
    # stays off (the safe-mode stamp in plugin_host).
    from . import plugin_host
    plugins = plugin_host.PluginHost(window, player, window.queue, parent=window)
    plugin_host.set_host(plugins)
    plugins.notice.connect(lambda text: show_toast(window.toast_host(), text))
    plugins.install_hooks()
    window._plugins = plugins
    plugins.paused_run = bool(args.no_plugins)
    if not args.no_plugins:
        plugins.start_enabled()
    window.attach_store(plugins)
    perf.launch("plugins started")
    QTimer.singleShot(0, lambda: perf.launch("first idle"))

    rc = app.exec()
    # release the single-instance name first — a relaunch racing this
    # teardown should get a clean listen, not a probe of a dying server
    try:
        guard.close()
    except Exception:
        pass
    # Best-effort teardown so threads + native handles close cleanly.
    try:
        window.visualizer_view.teardown()
    except Exception:
        pass
    # Force-stop the shared audio capture: the ambient pulse holds a
    # consumer whenever playback is live at quit, and without this the
    # parec child + FFT thread outlive the window (an orphaned parec kept
    # the user's monitor stream open after tide exited).
    try:
        from . import audio_capture
        audio_capture.feed().stop()
    except Exception:
        pass
    try:
        if window._tray is not None:
            window._tray.teardown()
    except Exception:
        pass
    # Quiesce the prefetcher before the MainWindow destructs — otherwise an
    # in-flight resolve thread gets torn down mid-network call and segfaults.
    try:
        window._prefetch.shutdown()
    except Exception:
        pass
    try:
        plugins.shutdown()
    except Exception:
        pass
    try:
        window._discord.shutdown()
    except Exception:
        pass
    if mpris is not None:
        mpris.stop()
    try:
        from . import lyric_timing
        if lyric_timing._service is not None:
            lyric_timing._service.close()
    except Exception:
        pass
    # Wind down every other retained worker thread (search, radio, lyrics,
    # library/album/artist loads, sign-in flows). Destroying a QThread whose
    # OS thread is still running is a Qt fatal abort, so none of them may
    # outlive interpreter teardown. Each wait is capped inside join().
    try:
        qthreads.join(wait_ms=1500)
    except Exception:
        pass
    if updates.windows_updates():
        updates.install_pending(relaunch=restart_for_update[0])
    return rc
