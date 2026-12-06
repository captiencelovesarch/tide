"""what the kick net reads: two band spectrograms of the same frames, one
from tide's 46 ms window (sharp in time) and one from its 93 ms window
(sharp in pitch, which is what tells a kick's sweep from a bass note).

the lab computes them here in one go; tide computes the same numbers
block by block in beat_map.Analysis. tests pin the two together.
"""
from __future__ import annotations

import numpy as np

import common  # noqa: F401  (puts tide on the path)
from tide import beat_map as bm


def features(pcm: np.ndarray) -> np.ndarray:
    """[frames, 2, bm.NET_BANDS] linear band magnitudes, float32."""
    an = bm.Analysis()
    an.push(pcm)
    return an.net_input()


def frame_times(n: int) -> np.ndarray:
    """the media time each frame's activation speaks for."""
    return (np.arange(n) * bm.HOP + bm.N_FFT / 2.0) / bm.SR
