"""what the kick net is taught, per frame, from what the teachers said
(label.py) or from exact truth (the rendered set, hand-labelled sets).

no teacher is trusted alone. on hand-labelled drums (mdb drums, 23 songs)
the stem rules score f 0.92 on kicks, adtof on the drum stem 0.93, adtof
on the mix 0.85; any two of the three agreeing score precision 0.95. so:

    kick     two of the three agree                  -> 1
             only one says so, or one half says so   -> not graded
             nobody says so                          -> 0
    snare    adtof (stem) is sure / unsure / silent  -> 1 / not graded / 0
    beat, downbeat   beat this

"not graded" frames carry no loss: the student makes up its own mind
there, from everything it learned where the teachers were sure.

two things the teachers cannot do are patched here. kicks laid over a song
by overlay.py are sure (and the bass notes it lays on are a firm "no"). and
an 808: adtof never learned one and demucs
files it as bass, so in a stretch where the teachers hear hats or snares
but no kick at all, a strong low thump is left ungraded instead of being
taught as "not a kick". with no drums around at all it stays a firm no: a
bass note in a drumless song is the pulse nobody wants.
"""
from __future__ import annotations

import numpy as np

import common  # noqa: F401
from tide import beat_map as bm
from tide import kick_net

HEADS = kick_net.OUTPUTS
FPS = bm.SR / bm.HOP
ADTOF_FPS = 100
ADTOF_LAG_S = 0.010          # adtof reads 10 ms early against hand labels
KICK_THR, KICK_LOW = 0.22, 0.10
SNARE_SURE, SNARE_LOW = 0.30, 0.10
AGREE_S = 0.04
GHOST = 0.55                 # of the song's median kick level
WIDTH = 1.5                  # a target's half width, in frames
SKIP = 3                     # frames left ungraded either side of an unsure event


def pick(act: np.ndarray, thr: float, fps: int = ADTOF_FPS) -> np.ndarray:
    """adtof's own peak picking (after madmom's note peak picker): the
    activation against its running mean, local maxima over the threshold."""
    a = np.asarray(act, np.float32)
    if a.size == 0:
        return np.zeros(0)
    pre, post = int(round(0.1 * fps)), int(round(0.01 * fps))
    k = np.ones(pre + 1 + post, np.float32) / (pre + 1 + post)
    proc = np.maximum(0.0, a - np.convolve(np.pad(a, (pre, post), mode="edge"), k, mode="valid"))
    pm, qm = int(round(0.02 * fps)), int(round(0.01 * fps))
    pad = np.pad(proc, (pm, qm), mode="edge")
    mx = np.max(np.stack([pad[i:i + proc.size] for i in range(pm + qm + 1)]), axis=0)
    out: list[int] = []
    for i in np.flatnonzero((proc >= mx) & (proc >= thr)):
        if out and i - out[-1] <= 2:
            if proc[i] > proc[out[-1]]:
                out[-1] = int(i)
            continue
        out.append(int(i))
    return np.array(out) / fps + ADTOF_LAG_S


def _near(a: np.ndarray, b: np.ndarray, tol: float = AGREE_S) -> np.ndarray:
    """per entry of a: is there an entry of b within tol."""
    a = np.asarray(a, float)
    b = np.sort(np.asarray(b, float))
    if a.size == 0 or b.size == 0:
        return np.zeros(a.size, bool)
    j = np.clip(np.searchsorted(b, a), 1, b.size - 1) if b.size > 1 else np.zeros(a.size, int)
    return np.minimum(np.abs(b[j] - a), np.abs(b[j - 1] - a) if b.size > 1 else np.inf) <= tol


def _union(*lists: np.ndarray, tol: float = AGREE_S) -> np.ndarray:
    out = np.zeros(0)
    for x in lists:
        x = np.asarray(x, float)
        out = np.sort(np.concatenate((out, x[~_near(x, out, tol)])))
    return out


THUMP_TOP_BAND = 12           # the net's bands up to ~170 hz
THUMP_SHARE = 0.5            # of the song's full thump
ALONE_S = 4.0


def thumps(x: np.ndarray) -> np.ndarray:
    """times of the strong low-band rises in a song's net input."""
    if x.shape[0] < 16:
        return np.zeros(0)
    sq = np.sqrt(x[:, 1, :THUMP_TOP_BAND].astype(np.float32))
    rise = np.zeros(x.shape[0], np.float32)
    rise[1:] = np.maximum(sq[1:] - sq[:-1], 0.0).sum(axis=1)
    rise[1:] += rise[:-1].copy()         # a rise split across two frames reads as one
    pad = np.pad(rise, 3, mode="edge")
    top = np.max(np.stack([pad[i:i + rise.size] for i in range(7)]), axis=0)
    idx = np.flatnonzero((rise >= top) & (rise > 0))
    if idx.size == 0:
        return np.zeros(0)
    v = rise[idx]
    ref = float(np.percentile(v[v > 0.05 * v.max()], 95))
    return (idx[v >= THUMP_SHARE * ref] * bm.HOP + bm.N_FFT / 2.0) / bm.SR


def kick_events(z, x: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(sure kick times, unsure times) from a label.py file; x is the
    song's net input, when the 808 patch should be applied."""
    sure, unsure = _teacher_kicks(z)
    if "extra_kicks" in z:
        sure = _union(sure, z["extra_kicks"].astype(float))
        unsure = unsure[~_near(unsure, sure)]
    if x is not None:
        t = thumps(x)
        others = _union(pick(z["act_stem"][:, 1], 0.24), pick(z["act_stem"][:, 3], 0.22),
                        pick(z["act_stem"][:, 4], 0.30))
        alone = ~_near(t, np.concatenate((sure, unsure)), ALONE_S) & _near(t, others, ALONE_S)
        if "bass_notes" in z:        # a note laid on by overlay.py --bass is a firm no
            alone &= ~_near(t, z["bass_notes"].astype(float), 0.08)
        unsure = np.sort(np.concatenate((unsure, t[alone])))
    return sure, unsure


def _teacher_kicks(z) -> tuple[np.ndarray, np.ndarray]:
    sk = z["stem_kicks"]
    rules_all = sk[:, 0].astype(float)
    solid = sk[:, 1] >= GHOST * np.median(sk[:, 1]) if sk.shape[0] else np.zeros(0, bool)
    rules = rules_all[solid]
    stem = pick(z["act_stem"][:, 0], KICK_THR)
    mix = pick(z["act_mix"][:, 0], KICK_THR)
    # the stem rules time a kick best (3 ms steps); adtof steps by 10 ms
    cand = _union(rules, stem, mix)
    votes = _near(cand, rules).astype(int) + _near(cand, stem) + _near(cand, mix)
    sure = cand[votes >= 2]
    maybe = _union(rules_all, stem, mix, pick(z["act_stem"][:, 0], KICK_LOW), pick(z["act_mix"][:, 0], KICK_LOW))
    return sure, maybe[~_near(maybe, sure)]


def snare_events(z) -> tuple[np.ndarray, np.ndarray]:
    sure = pick(z["act_stem"][:, 1], SNARE_SURE)
    maybe = _union(pick(z["act_stem"][:, 1], SNARE_LOW), pick(z["act_mix"][:, 1], SNARE_LOW))
    return sure, maybe[~_near(maybe, sure)]


def _paint(n: int, times: np.ndarray, width: float = WIDTH) -> np.ndarray:
    """a triangle of half width `width` frames around every time."""
    out = np.zeros(n, np.float32)
    pos = (np.asarray(times, float) * bm.SR - bm.N_FFT / 2.0) / bm.HOP
    reach = int(np.ceil(width))
    for p in pos:
        c = int(round(p))
        for i in range(max(0, c - reach), min(n, c + reach + 1)):
            out[i] = max(out[i], 1.0 - abs(i - p) / width)
    return np.clip(out, 0.0, 1.0)


def _mask(n: int, times: np.ndarray, skip: int = SKIP) -> np.ndarray:
    w = np.ones(n, np.float32)
    pos = np.round((np.asarray(times, float) * bm.SR - bm.N_FFT / 2.0) / bm.HOP).astype(int)
    for c in pos:
        w[max(0, c - skip):max(0, c + skip + 1)] = 0.0
    return w


def frames(n: int, events: dict) -> tuple[np.ndarray, np.ndarray]:
    """[n, heads] targets and loss weights from event lists:
    {"kick": (sure, unsure), "snare": ..., "beat": times, "downbeat": times};
    a head missing from the dict is not graded at all."""
    y = np.zeros((n, len(HEADS)), np.float32)
    w = np.zeros((n, len(HEADS)), np.float32)
    for k, head in enumerate(HEADS):
        if head not in events:
            continue
        ev = events[head]
        if isinstance(ev, tuple):
            sure, unsure = ev
            y[:, k] = _paint(n, sure)
            w[:, k] = np.maximum(_mask(n, unsure), (y[:, k] > 0).astype(np.float32))
        else:
            y[:, k] = _paint(n, ev, 2.0 if head in ("beat", "downbeat") else WIDTH)
            w[:, k] = 1.0
    return y, w


def from_label(z, x: np.ndarray | None = None) -> dict:
    """event lists from a label.py file (and the song's net input), or
    straight from a file that already holds them (variants.py)."""
    if "ev_kick_sure" in z:
        return dict(kick=(z["ev_kick_sure"].astype(float), z["ev_kick_unsure"].astype(float)),
                    snare=(z["ev_snare_sure"].astype(float), z["ev_snare_unsure"].astype(float)),
                    beat=z["beats"].astype(float), downbeat=z["downbeats"].astype(float))
    return dict(kick=kick_events(z, x), snare=snare_events(z),
                beat=z["beats"].astype(float), downbeat=z["downbeats"].astype(float))


def from_exact(truth: dict) -> dict:
    """event lists from exact truth ({"kicks": [[t, vel]], maybe "beats"}):
    soft kicks are not graded, snares are unknown."""
    pairs = sorted((float(t), float(v)) for t, v in truth["kicks"])
    t = np.array([p[0] for p in pairs])
    v = np.array([p[1] for p in pairs])
    solid = v >= GHOST * np.median(v) if v.size else np.zeros(0, bool)
    out = dict(kick=(t[solid], t[~solid]))
    if truth.get("beats"):
        out["beat"] = np.array(truth["beats"], float)
        out["downbeat"] = np.array(truth.get("downbeats", []), float)
    return out


def peaks(p: np.ndarray, thr: float, reach: int = 2) -> tuple[np.ndarray, np.ndarray]:
    """the student's events: (times, odds) at local maxima over thr, timed
    between frames by the peak's shape."""
    p = np.asarray(p, np.float32)
    if p.size < 3:
        return np.zeros(0), np.zeros(0)
    pad = np.pad(p, reach, mode="edge")
    mx = np.max(np.stack([pad[i:i + p.size] for i in range(2 * reach + 1)]), axis=0)
    idx = np.flatnonzero((p >= mx) & (p >= thr))
    idx = idx[(idx > 0) & (idx < p.size - 1)]
    if idx.size:
        idx = idx[np.concatenate(([True], np.diff(idx) > reach))]
    a, b, c = p[idx - 1], p[idx], p[idx + 1]
    shift = 0.5 * (a - c) / np.minimum(a - 2 * b + c, -1e-6)
    t = ((idx + np.clip(shift, -0.5, 0.5)) * bm.HOP + bm.N_FFT / 2.0) / bm.SR
    return t, b


def grade(pred: np.ndarray, sure: np.ndarray, unsure: np.ndarray = (), tol: float = 0.05):
    """(hits, found, wanted): one-to-one matches within tol. a find on an
    unsure event counts for nothing either way."""
    pred = np.sort(np.asarray(pred, float))
    sure = np.sort(np.asarray(sure, float))
    used = np.zeros(sure.size, bool)
    tp = 0
    free = []
    for t in pred:
        lo, hi = np.searchsorted(sure, t - tol), np.searchsorted(sure, t + tol)
        cand = [k for k in range(lo, hi) if not used[k]]
        if cand:
            used[min(cand, key=lambda k: abs(sure[k] - t))] = True
            tp += 1
        else:
            free.append(t)
    free = np.array(free)
    extra = int((~_near(free, np.concatenate((np.asarray(unsure, float), sure)), tol)).sum()) if free.size else 0
    return tp, tp + extra, int(sure.size)


def f_measure(tp: int, found: int, wanted: int) -> tuple[float, float, float]:
    p, r = tp / max(1, found), tp / max(1, wanted)
    return p, r, 2 * p * r / max(1e-9, p + r)
