"""The menus at the top of a mac's screen.

Every mac program has them, and tide had the one macOS makes by itself: its
name, with quit in it ("it just says 'tide'", 2026-12-07). These are tide's
own actions, from the same table the shortcuts and the keymap editor use
(window.ACTIONS), so a menu item and its key can't come apart.

The items carry no keys of their own. The window's shortcuts already
answer those keys, and a menu item with the same key would make it two
answers for one press: Qt then gives it to neither. A bare key (space is
play / pause) in a mac menu would also be taken before the search box saw
it. Quit is the one exception: cmd+q is the system's, and nothing else has it.
"""
from __future__ import annotations

import sys

from PySide6.QtCore import QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import QMenuBar

from .. import theming

REPO = "https://github.com/captiencelovesarch/tide"

# menu -> the ids of window.ACTIONS in it, None for a line between
PLAYBACK = ("play_pause", "next_track", "prev_track", None, "shuffle", "repeat", "like", None,
            "volume_up", "volume_down", None, "speed_slower", "speed_faster", "speed_reset", None,
            "sleep_timer")
VIEW = ("view_home", "view_library", "view_queue", "view_lyrics", "view_history", "view_visualizer",
        "view_source", "view_audio_fx", None, "search", "toggle_rail", None, "fullscreen", "mini_mode")


def wanted() -> bool:
    return sys.platform == "darwin"


def _say(text: str) -> str:
    try:
        return theming.phrase(text)
    except Exception:
        return text


def install(window) -> QMenuBar | None:
    """Give ``window`` its menus. They stay the program's while it runs
    (a menu bar with no parent is the whole program's on a mac)."""
    if not wanted():
        return None
    from .window import ACTIONS
    by_id = {a.id: a for a in ACTIONS}
    bar = QMenuBar(None)
    said: list[tuple[object, str]] = []          # what to say again when the text case changes

    def item(menu, label: str, run, role=None) -> QAction:
        act = QAction(_say(label), bar)
        if role is not None:
            act.setMenuRole(role)
        act.triggered.connect(lambda _checked=False: run())
        menu.addAction(act)
        said.append((act, label))
        return act

    def menu_of(title: str, ids=()) -> object:
        menu = bar.addMenu(_say(title))
        said.append((menu, title))
        for i in ids:
            if i is None:
                menu.addSeparator()
            elif i in by_id:
                a = by_id[i]
                item(menu, a.label, lambda a=a: a.run(window), QAction.NoRole)
        return menu

    # macOS moves these three into the menu with the program's name
    app_menu = menu_of("tide")
    item(app_menu, "about tide", window.open_settings, QAction.AboutRole)
    item(app_menu, "settings…", window.open_settings, QAction.PreferencesRole)
    quit_ = item(app_menu, "quit tide", window.request_quit, QAction.QuitRole)
    quit_.setShortcut(QKeySequence(QKeySequence.Quit))

    menu_of("playback", PLAYBACK)
    menu_of("view", VIEW)

    win = menu_of("window")
    item(win, "minimize", window.showMinimized, QAction.NoRole)
    item(win, "zoom", lambda: window.showNormal() if window.isMaximized() else window.showMaximized(),
         QAction.NoRole)

    help_ = menu_of("help")
    item(help_, "tide on github", lambda: QDesktopServices.openUrl(QUrl(REPO)), QAction.NoRole)
    item(help_, "report a bug", lambda: QDesktopServices.openUrl(QUrl(REPO + "/issues")), QAction.NoRole)

    def resay(*_a) -> None:
        for thing, text in said:
            try:
                (thing.setTitle if hasattr(thing, "setTitle") else thing.setText)(_say(text))
            except RuntimeError:
                pass

    theming.manager().theme_changed.connect(resay)
    bar._said = said                             # (for whoever wants to look: the tests)
    window._mac_menu = bar                       # nobody else holds on to it
    return bar
