"""the kick net, run in plain numpy.

a small convolutional net reads the band spectrograms beat_map makes
(two views of every 11.6 ms frame) and says, per frame, how sure it is
that a kick drum lands there, a snare, a beat, or a bar's first beat.
three little picture-style layers look at a few frames at a time; a stack
of widening layers on top hears about three seconds either side, enough
to know a drum pattern from one stray thump.

trained by tools/pulse_bench against drum transcriptions of a few thousand
songs; the weights live in kick_weights.py. nothing here learns: it is
matrix products, a few hundred milliseconds a song.
"""
from __future__ import annotations

import numpy as np

HALO = 3            # frames the first three layers read either side
CHUNK = 2048        # frames per pass through them (bounds memory, not results)
OUTPUTS = ("kick", "snare", "beat", "downbeat")


def _dot_blas(a: np.ndarray, w: np.ndarray) -> np.ndarray:
    return a @ w


def _dot_plain(a: np.ndarray, w: np.ndarray) -> np.ndarray:
    return np.einsum("...k,ko->...o", a, w)


_dot = None


def _pick_dot():
    """a fast blas (openblas, accelerate, mkl) multiplies ten times
    quicker than numpy's own loops; the reference blas many linux systems
    ship is half their speed. one small product each way says which."""
    import time
    a = np.ones((1024, 144), np.float32)
    w = np.ones((144, 24), np.float32)
    took = []
    for f in (_dot_blas, _dot_plain):
        best = 1e9
        for _ in range(3):
            t = time.perf_counter()
            f(a, w)
            best = min(best, time.perf_counter() - t)
        took.append(best)
    return _dot_blas if took[0] <= took[1] else _dot_plain


def dot(a: np.ndarray, w: np.ndarray) -> np.ndarray:
    global _dot
    if _dot is None:
        _dot = _pick_dot()
    return _dot(a, w)


def _patches(x: np.ndarray, kt: int, kf: int) -> np.ndarray:
    """[t, f, c] -> [t', f', c * kt * kf]: every kt x kf window, laid flat."""
    win = np.lib.stride_tricks.sliding_window_view(x, (kt, kf), axis=(0, 1))
    return win.reshape(win.shape[0], win.shape[1], -1)


def _conv(x: np.ndarray, w: np.ndarray, b: np.ndarray, kt: int, kf: int,
          pad_f: int) -> np.ndarray:
    """a kt x kf layer over [t, f, c]: no padding in time (the caller
    brings the halo), zeros in frequency. rectified in place."""
    if pad_f:
        x = np.pad(x, ((0, 0), (pad_f, pad_f), (0, 0)))
    out = dot(_patches(x, kt, kf), w)
    out += b
    return np.maximum(out, 0.0, out=out)


def _pool(x: np.ndarray, time: bool = False) -> np.ndarray:
    """the larger of every two neighbours in frequency (and in time)."""
    t, f, c = x.shape
    x = x[:, :f - f % 2].reshape(t, f // 2, 2, c).max(axis=2)
    if time:
        x = x[:t - t % 2].reshape(t // 2, 2, f // 2, c).max(axis=1)
    return x


def half(w: dict) -> bool:
    """a half-rate net: one answer of the first three layers per two frames."""
    return bool(w.get("half", 0))


def _reach(w: dict) -> tuple[int, int, int]:
    """(step, left, right): the front's answer `u` reads frames
    step * u - left .. step * u + right."""
    return (2, 5, 6) if half(w) else (1, HALO, HALO)


def _front(x: np.ndarray, w: dict) -> np.ndarray:
    """the first three layers over [frames + halo, bands, 2] -> [t, c]."""
    h = _conv(x, w["c1w"], w["c1b"], 3, 3, 1)
    h = _pool(h, time=half(w))
    h = _conv(h, w["c2w"], w["c2b"], 3, 3, 1)
    h = _pool(h)
    h = _conv(h, w["c3w"], w["c3b"], 3, h.shape[1], 0)
    return h[:, 0, :]


def _wide(h: np.ndarray, w: dict) -> np.ndarray:
    """the widening layers: each reads five frames spread `d` apart and
    adds what it found back onto the running picture."""
    n = h.shape[0]
    i = 0
    while f"t{i}w" in w:
        k = w[f"t{i}w"]                      # [taps, c_in, c_mid]
        d = int(w[f"t{i}d"])
        reach = d * (k.shape[0] // 2)
        padded = np.pad(h, ((reach, reach), (0, 0)))
        y = dot(padded[0:n], k[0])
        for j in range(1, k.shape[0]):
            y += dot(padded[j * d:j * d + n], k[j])
        y += w[f"t{i}b"]
        np.maximum(y, 0.0, out=y)
        h = h + dot(y, w[f"t{i}pw"]) + w[f"t{i}pb"]
        i += 1
    return h


def _log(x: np.ndarray) -> np.ndarray:
    """[frames, 2, bands] magnitudes -> [frames, bands, 2], log scaled."""
    return np.log1p(np.asarray(x, np.float32)).transpose(0, 2, 1)


def _front_span(logx: np.ndarray, off: int, n: int, w: dict, lo: int, hi: int) -> np.ndarray:
    """the first three layers' answers lo..hi for a song of n frames,
    silence beyond either end of it. logx holds the log-scaled frames
    from `off` on (the ones before it are done and not read here)."""
    step, left, right = _reach(w)
    a, b = step * lo - left, step * (hi - 1) + right + 1
    seg = logx[max(0, a) - off:max(0, min(n, b) - off)]
    if a < 0 or b > n:
        seg = np.pad(seg, ((max(0, -a), max(0, b - n)), (0, 0), (0, 0)))
    m = hi - lo
    return np.concatenate([_front(seg[step * s:step * (min(m, s + CHUNK) - 1) + left + right + 1], w)
                           for s in range(0, m, CHUNK)])


def _answers(n: int, w: dict) -> int:
    """how many answers the first three layers give for n frames."""
    step = _reach(w)[0]
    return -(-n // step)


class Front:
    """the first three layers, kept as a song arrives. they only read
    HALO frames either side, so a frame far enough behind the frontier is
    done for good; only the widening layers on top are run again for
    every partial map, and those are cheap."""

    def __init__(self) -> None:
        self._done: list[np.ndarray] = []
        self.frames = 0

    def update(self, x: np.ndarray, w: dict, settled: int | None = None) -> np.ndarray:
        """x: every frame so far, [frames, 2, bands]. `settled`: how many
        of them will not change when more audio arrives (all, if not said).
        returns the layers' answer for all of x."""
        n = x.shape[0]
        step, left, right = _reach(w)
        total = _answers(n, w)
        sure = min(n if settled is None else settled, n)
        keep = max(self.frames, min(total, (sure - 1 - right) // step + 1))
        off = max(0, step * self.frames - left)
        logx = _log(x[off:])
        if keep > self.frames:
            self._done.append(_front_span(logx, off, n, w, self.frames, keep))
            self.frames = keep
        parts = list(self._done)
        if total > self.frames:
            parts.append(_front_span(logx, off, n, w, self.frames, total))
        return np.concatenate(parts) if parts else np.zeros((0, w["c3b"].size), np.float32)


def _heads(h: np.ndarray, w: dict, n: int) -> np.ndarray:
    """the widening layers and the outputs, one row per frame."""
    z = dot(_wide(h, w), w["hw"]) + w["hb"]
    if half(w):                     # two frames' answers per row, side by side
        outs = z.shape[1] // 2
        z = z.reshape(z.shape[0], outs, 2).transpose(0, 2, 1).reshape(-1, outs)
    return z[:n]


def _odds(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -40.0, 40.0)))


def finish(h: np.ndarray, w: dict, n: int) -> np.ndarray:
    """the widening layers and the outputs for a song of n frames, as
    odds 0..1: [frames, outputs]."""
    if h.shape[0] == 0:
        return np.zeros((0, len(OUTPUTS)), np.float32)
    return _odds(_heads(h, w, n))


def logits(x: np.ndarray, w: dict) -> np.ndarray:
    """[frames, 2, bands] band magnitudes -> [frames, len(OUTPUTS)] logits."""
    n = x.shape[0]
    if n == 0:
        return np.zeros((0, len(OUTPUTS)), np.float32)
    return _heads(_front_span(_log(x), 0, n, w, 0, _answers(n, w)), w, n)


def odds(x: np.ndarray, w: dict) -> np.ndarray:
    """the same as probabilities, 0..1."""
    return _odds(logits(x, w))


# ---------- the weights ----------

def pack(w: dict) -> tuple[tuple, tuple, str]:
    """(layout, dilations, text) for kick_weights.py: every array as half
    floats, end to end, in base85."""
    import base64
    names = [k for k in w if k != "half" and not k.endswith("d")]
    layout = tuple((k, tuple(int(v) for v in np.shape(w[k]))) for k in names)
    dil = []
    while f"t{len(dil)}d" in w:
        dil.append(int(w[f"t{len(dil)}d"]))
    raw = b"".join(np.asarray(w[k], "<f2").tobytes() for k in names)
    return layout, tuple(dil), base64.b85encode(raw).decode("ascii")


def unpack(layout, dilations, text: str, half_rate: bool = False) -> dict:
    import base64
    raw = np.frombuffer(base64.b85decode(text), "<f2").astype(np.float32)
    out, at = {}, 0
    for name, shape in layout:
        size = int(np.prod(shape)) if shape else 1
        out[name] = raw[at:at + size].reshape(shape).copy()
        at += size
    for i, d in enumerate(dilations):
        out[f"t{i}d"] = int(d)
    if half_rate:
        out["half"] = 1
    return out


_weights: dict | None = None


def weights() -> dict:
    """the shipped weights, unpacked once."""
    global _weights
    if _weights is None:
        from . import kick_weights
        _weights = unpack(kick_weights.LAYOUT, kick_weights.DILATIONS, kick_weights.DATA,
                          getattr(kick_weights, "HALF", False))
    return _weights


def use(w: dict | None) -> None:
    """swap the weights (the bench does, to try a new set)."""
    global _weights
    _weights = w
