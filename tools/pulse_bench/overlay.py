"""kicks the teachers cannot hear, taught by hand: real songs with a
synthesized kick or 808 line laid over them at known times.

adtof learned from rock band charts and demucs files an 808 as bass, so
neither teacher marks an 808 hit, and both go quiet on a kick buried under
guitars. an 808 is a synthesized sound to begin with (a sine that falls in
pitch, driven a little), so laying one over a real song at a known time is
as good as a recording of one. the song keeps its own labels; the laid-on
kicks are added as sure ones.

the other way round, the thing that is not a kick: a bass note. it thumps
in the same band, and a net taught 808s will take a long ringing note for
one. what tells them apart is the start: a kick's pitch drops as it hits, a
note holds its pitch. --bass lays plain notes over a song, off its kicks,
and marks each "not a kick".

    python tools/pulse_bench/overlay.py CORPUS SONGS... [--limit N] [--seed S] [--bass]

CORPUS names where the songs' labels are (label.py ran on them). writes
<cache>/lab/overlay/<name>.npz and <cache>/feat/overlay/<name>.npy (or
lab/bass and feat/bass).
"""
from __future__ import annotations

import argparse
import os
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import common  # noqa: E402
import feats  # noqa: E402

SR = common.SR


def one_kick(rng, kind: str, pitch_shift: float = 0.0) -> np.ndarray:
    """a kick drum or an 808 with its own random character."""
    if kind == "808":
        f1 = rng.uniform(36.0, 68.0) * 2.0 ** (pitch_shift / 12.0)
        f0 = f1 * rng.uniform(1.3, 4.0)
        sweep = rng.uniform(0.008, 0.05)
        decay = rng.uniform(0.15, 0.9)
        drive = rng.uniform(1.0, 4.0)
        click = rng.uniform(0.0, 0.4)
        seconds = min(1.6, 4.0 * decay)
    else:
        f1 = rng.uniform(40.0, 75.0)
        f0 = rng.uniform(100.0, 260.0)
        sweep = rng.uniform(0.008, 0.04)
        decay = rng.uniform(0.04, 0.22)
        drive = rng.uniform(1.0, 2.5)
        click = rng.uniform(0.1, 0.9)
        seconds = 5.0 * decay + 0.05
    n = int(seconds * SR)
    t = np.arange(n) / SR
    f = f1 + (f0 - f1) * np.exp(-t / sweep)
    body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / decay)
    body = np.tanh(drive * body) / np.tanh(drive)
    body *= np.minimum(1.0, t / rng.uniform(0.0005, 0.004))
    nc = int(rng.uniform(0.003, 0.012) * SR)
    noise = rng.standard_normal(nc)
    noise -= np.convolve(noise, np.ones(8) / 8, mode="same")        # keep the top end
    out = body
    out[:nc] += click * noise * np.exp(-np.arange(nc) / (0.25 * nc)) * 0.6
    fade = int(0.01 * SR)
    out[-fade:] *= np.linspace(1.0, 0.0, fade)
    return out.astype(np.float32)


def one_note(rng, hz: float) -> np.ndarray:
    """a bass note: a held pitch, no drop at the start. a sine, a few
    harmonics on it or a dulled saw; plucked (it rings out) or held."""
    plucked = rng.random() < 0.6
    seconds = float(rng.uniform(0.3, 2.2) if plucked else rng.uniform(0.2, 1.0) + 0.15)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    phase = 2 * np.pi * hz * t
    kind = rng.choice(["sine", "harmonics", "saw"])
    if kind == "sine":
        body = np.sin(phase)
    elif kind == "harmonics":
        body = np.sin(phase) + sum(rng.uniform(0.1, 0.6) / k * np.sin(k * phase + rng.uniform(0, 6.28))
                                   for k in (2, 3, 4))
    else:
        top = int(rng.uniform(4, 14))
        body = sum(np.sin(k * phase) / k for k in range(1, top + 1))
    body = body / (np.abs(body).max() + 1e-9)
    drive = rng.uniform(1.0, 2.5)
    body = np.tanh(drive * body) / np.tanh(drive)
    attack = rng.uniform(0.003, 0.04)
    env = np.minimum(1.0, t / attack)
    if plucked:
        env = env * np.exp(-t / rng.uniform(0.25, 1.6))
    fade = min(n, int(rng.uniform(0.02, 0.12) * SR))
    env[-fade:] *= np.linspace(1.0, 0.0, fade)
    return (body * env).astype(np.float32)


def lay_notes(rng, mix: np.ndarray, beats: np.ndarray, kicks: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the new mix, the note times): a bass line of its own on the song's
    beats, each note clear of every kick the teachers heard or half heard."""
    seconds = mix.size / SR
    if beats.size < 8 or rng.random() < 0.15:
        period = 60.0 / rng.uniform(70.0, 170.0)
        beats = np.arange(rng.uniform(0.0, period), seconds, period)
    step = np.diff(beats)
    step = np.concatenate((step, step[-1:]))
    root = rng.uniform(36.0, 82.0)
    scale = [0, 0, 0, 3, 5, 7, 10, 12, -2, -5]
    slots = [int(v) for v in rng.choice(8, size=int(rng.integers(1, 4)), replace=False)]   # eighths of a two-beat cell
    out = []
    on = True
    for cell in range(0, beats.size - 1, 2):
        if cell % 16 == 0:
            on = rng.random() < 0.75
        if not on:
            continue
        for sl in slots:
            if rng.random() < 0.15:
                continue
            k = cell + sl // 4
            if k >= beats.size:
                continue
            out.append(beats[k] + (sl % 4) / 4.0 * step[k] + rng.normal(0.0, 0.004))
    t = np.unique(np.round(np.array(out), 4)) if out else np.zeros(0)
    t = t[(t > 0.05) & (t < seconds - 0.3)]
    if t.size:
        t = t[np.concatenate(([True], np.diff(t) > 0.12))]
    if kicks.size and t.size:
        j = np.clip(np.searchsorted(kicks, t), 1, kicks.size - 1) if kicks.size > 1 else np.zeros(t.size, int)
        gap = np.minimum(np.abs(kicks[j] - t), np.abs(kicks[j - 1] - t)) if kicks.size > 1 else np.abs(kicks[0] - t)
        t = t[gap > 0.09]
    if t.size == 0:
        return mix, t
    level = float(np.sqrt(np.mean(mix ** 2)) + 1e-6)
    gain = level * 10.0 ** (rng.uniform(0.0, 12.0) / 20.0)
    lay = np.zeros(mix.size + SR * 3, np.float32)
    for at in t:
        v = one_note(rng, root * 2.0 ** (float(rng.choice(scale)) / 12.0)) * 10.0 ** (rng.normal(0.0, 1.5) / 20.0)
        i = int(round(at * SR))
        lay[i:i + v.size] += gain * v
    out_mix = mix + lay[:mix.size]
    peak = float(np.abs(out_mix).max())
    if peak > 0.98:
        out_mix = np.tanh(out_mix / peak * 1.5) / np.tanh(1.5) * 0.98 if rng.random() < 0.5 else out_mix * (0.98 / peak)
    return out_mix.astype(np.float32), t


PATTERNS = {
    # sixteenth steps of a four-beat bar
    "four": (0, 4, 8, 12),
    "half": (0, 8),
    "boom": (0, 7, 8),
    "boom2": (0, 3, 8, 10),
    "trap": (0, 6, 10),
    "trap2": (0, 3, 6, 11, 14),
    "break": (0, 2, 10, 11),
    "double": (0, 2, 4, 6, 8, 10, 12, 14),
}


def lay_times(rng, beats: np.ndarray, seconds: float) -> np.ndarray:
    """where the laid-on kicks go: a pattern on the song's own beats (or
    on a tempo of its own when the song has none), in sections, a little
    loose, with a few dropped and a few strays."""
    if beats.size < 8 or rng.random() < 0.15:
        period = 60.0 / rng.uniform(70.0, 170.0)
        beats = np.arange(rng.uniform(0.0, period), seconds, period)
    step = np.diff(beats)
    step = np.concatenate((step, step[-1:]))
    name = rng.choice(list(PATTERNS))
    out = []
    on = rng.random() < 0.7
    for bar in range(0, beats.size, 4):
        if bar % 16 == 0:
            on = rng.random() < 0.7
            if rng.random() < 0.3:
                name = rng.choice(list(PATTERNS))
        if not on:
            continue
        for s in PATTERNS[name]:
            k = bar + s // 4
            if k >= beats.size or rng.random() < 0.08:
                continue
            out.append(beats[k] + (s % 4) / 4.0 * step[k] + rng.normal(0.0, 0.004))
        if rng.random() < 0.12:
            k = min(beats.size - 1, bar + int(rng.integers(0, 4)))
            out.append(beats[k] + rng.integers(0, 4) / 4.0 * step[k])
    t = np.unique(np.round(np.array(out), 4))
    t = t[(t > 0.05) & (t < seconds - 0.3)]
    return t[np.concatenate(([True], np.diff(t) > 0.06))] if t.size else t


def overlay(rng, mix: np.ndarray, beats: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the new mix, the laid-on kick times)."""
    seconds = mix.size / SR
    times = lay_times(rng, beats, seconds)
    if times.size == 0:
        return mix, times
    kind = "808" if rng.random() < 0.55 else "kick"
    notes = rng.choice([0, 0, 0, 3, 5, 7, -2], size=4) if kind == "808" and rng.random() < 0.5 else [0]
    voices = [one_kick(rng, kind, float(n)) for n in notes]
    if kind == "kick" or rng.random() < 0.5:
        voices = [voices[0]] * len(voices) if rng.random() < 0.6 else voices
    level = float(np.sqrt(np.mean(mix ** 2)) + 1e-6)
    # from half buried to on top of the mix
    gain = level * 10.0 ** (rng.uniform(1.0, 13.0) / 20.0)
    lay = np.zeros(mix.size + SR * 2, np.float32)
    duck = np.ones(mix.size, np.float32)
    depth = 10.0 ** (-rng.uniform(0.0, 6.0) / 20.0) if rng.random() < 0.5 else 1.0
    release = int(rng.uniform(0.08, 0.25) * SR)
    dip = (1.0 - (1.0 - depth) * np.exp(-np.arange(release) / (release / 4.0))).astype(np.float32)
    for k, t in enumerate(times):
        v = voices[k % len(voices)] * 10.0 ** (rng.normal(0.0, 1.5) / 20.0)
        i = int(round(t * SR))
        lay[i:i + v.size] += gain * v
        seg = duck[i:i + release]
        np.minimum(seg, dip[:seg.size], out=seg)
    out = mix * duck + lay[:mix.size]
    peak = float(np.abs(out).max())
    if peak > 0.98:                    # a master would not let it clip: limit, softly
        out = np.tanh(out / peak * 1.5) / np.tanh(1.5) * 0.98 if rng.random() < 0.5 else out * (0.98 / peak)
    return out.astype(np.float32), times


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corpus")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--bass", action="store_true", help="lay bass notes (not kicks) instead")
    args = ap.parse_args(argv)
    cache = common.cache_dir()
    out_corpus = "bass" if args.bass else "overlay"
    lab = cache / "lab" / out_corpus
    feat = cache / "feat" / out_corpus
    lab.mkdir(parents=True, exist_ok=True)
    feat.mkdir(parents=True, exist_ok=True)
    files = [p for p in common.collect(args.paths)
             if (cache / "lab" / args.corpus / (common.key(p) + ".npz")).exists()]
    files.sort(key=lambda p: zlib.crc32((common.key(p) + str(args.seed)).encode()))
    if args.limit:
        files = files[:args.limit]
    made = 0
    for path in files:
        name = f"{common.key(path)}.{'b' if args.bass else 's'}{args.seed}"
        if (lab / (name + ".npz")).exists():
            continue
        z = dict(np.load(cache / "lab" / args.corpus / (common.key(path) + ".npz")))
        rng = np.random.default_rng(zlib.crc32(name.encode()))
        try:
            mix = common.decode(path)
        except Exception as e:
            print(f"FAILED {name}: {e}", flush=True)
            continue
        if args.bass:
            import targets
            sure, unsure = targets._teacher_kicks(z)
            out, times = lay_notes(rng, mix, z["beats"].astype(float), np.sort(np.concatenate((sure, unsure))))
            if times.size < 4:
                continue
            z["bass_notes"] = times.astype(np.float32)
        else:
            out, times = overlay(rng, mix, z["beats"].astype(float))
            if times.size < 4:
                continue
            z["extra_kicks"] = times.astype(np.float32)
        np.save(feat / (name + ".npy"), feats.features(out).astype(np.float16))
        np.savez(lab / (name + ".npz"), **z)
        made += 1
        if made % 50 == 0:
            print(made, "made", flush=True)
    print(f"DONE {out_corpus} from {args.corpus}: {made} made", flush=True)


if __name__ == "__main__":
    main()
