"""Test isolation: NO test may touch the real ~/.config/tide or ~/.cache/tide.

This existed as a polite convention and it failed silently for a long
time: every Qt test that called ``_play_track`` with fixture tracks
("t0" by "a") appended them to the REAL history.jsonl — by v1.5 that was
964 junk entries, and the home hero greeted the user with
"keep listening: a — t0". (Settings/session escaped only by luck of
which code paths the tests exercised.)

tide.config derives every path from XDG env vars at import time, so the
redirect must happen before anything imports tide — which is exactly
what a root conftest's module body guarantees under pytest. One temp
tree per test run; the OS reaps /tmp.
"""
import os
import tempfile

import pytest

_SANDBOX = tempfile.mkdtemp(prefix="tide-tests-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SANDBOX, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SANDBOX, "cache")

# Import AFTER the redirect and pin the sandbox, so a stray earlier import
# of tide.config in the same interpreter can't leave real paths behind.
from tide import config as _config  # noqa: E402

assert str(_config.CACHE_DIR).startswith(_SANDBOX), (
    "tide.config was imported before the test sandbox took effect — "
    "real user data is at risk; refusing to run"
)


@pytest.fixture(autouse=True)
def _no_live_capture(monkeypatch):
    # showing the visualizer starts capture even offscreen. processing tests
    # use finite fake pipes; ui tests must never open the user's monitor.
    from tide.audio_capture import AudioVisualizerFeed
    monkeypatch.setattr(AudioVisualizerFeed, "start", lambda self, source=None: False)


@pytest.fixture(autouse=True)
def _no_unison_network(monkeypatch):
    # every youtube track's word timing would ask unison.betterlyrics.org.
    # tests that want an answer patch lyrics_unison._get themselves.
    from tide import lyrics_betterlyrics, lyrics_unison
    monkeypatch.setattr(lyrics_unison, "_get", lambda params: (0, None))
    # and every song's word timing would ask api.betterlyrics.org
    monkeypatch.setattr(lyrics_betterlyrics, "_get", lambda params: (0, None, {}))


@pytest.fixture(autouse=True)
def _nothing_scrolling():
    # a scroll area that moved in the test before leaves "the page is
    # moving" on for a moment (smooth_scroll): text keeps the ink it had
    # and tiles skip their hover. real, and 120 ms long, so the next test
    # would pass or fail by how fast the machine is.
    from tide.ui import legibility, smooth_scroll
    legibility.coast(0)
    smooth_scroll._moving_until[0] = 0.0


@pytest.fixture(autouse=True, scope="module")
def _no_theme_from_the_file_before():
    # the theme is the process's. a file that ends on one that writes
    # tide's words in sentence case would fail the next file that expects
    # them lowercase, and which file is next changes from run to run.
    from tide import theming
    theming._CASE_OVERRIDE = ""
    theming.manager()._current = None
    theming.manager()._dynamic_overrides.clear()
