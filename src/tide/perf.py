"""Lightweight play-latency diagnostics.

The window prints one always-on summary line per play (see
``MainWindow._play_track`` / ``_on_state``); the finer-grained marks inside
the resolve pipeline are gated behind ``TIDE_PERF=1`` so normal runs stay
quiet. Developer plumbing only — nothing here is user configuration, so an
env var (not a settings field) is the right switch.
"""
from __future__ import annotations

import os
import sys
import time
from functools import lru_cache


@lru_cache(maxsize=1)
def enabled() -> bool:
    return os.environ.get("TIDE_PERF") == "1"


def mark(msg: str) -> None:
    """Print a timestamped diagnostic line to stderr when TIDE_PERF=1.

    Safe from any thread — a single print call, no shared state.
    """
    if enabled():
        print(f"tide-perf [{time.monotonic():10.3f}] {msg}", file=sys.stderr)


def _since_exec_ms() -> float | None:
    """ms since the kernel started this process, interpreter startup and
    imports included. Linux only; None elsewhere."""
    try:
        with open("/proc/self/stat", encoding="ascii") as fh:
            # field 22 (starttime, in clock ticks since boot); the fields
            # are counted from after the ")" that closes the process name
            start_ticks = int(fh.read().rsplit(")", 1)[1].split()[19])
        started = start_ticks / os.sysconf("SC_CLK_TCK")
        return (time.clock_gettime(time.CLOCK_BOOTTIME) - started) * 1000.0
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def launch(stage: str) -> None:
    """TIDE_PERF=1: how long after the process started ``stage`` was
    reached. app.run() calls it at each step of the launch."""
    if enabled():
        ms = _since_exec_ms()
        mark(f"launch {stage}" if ms is None else f"launch +{ms:.0f}ms {stage}")
