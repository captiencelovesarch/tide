"""the same songs, slowed or sped up, some with reverb: the versions people
actually listen to ("slowed + reverb", nightcore), which no teacher was
trained on. a slowed song is the same recording played at another rate, so
its drums are exactly where they were, times divided by the rate. no
teacher runs again: the labels are the original's, moved.

    python tools/pulse_bench/variants.py CORPUS SONGS... [--limit N] [--seed S]

writes <cache>/lab/variant/<name>.npz (event lists) and
<cache>/feat/variant/<name>.npy. needs soxr (the research venv has it).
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
import targets  # noqa: E402

SR = common.SR


def reverb(rng, x: np.ndarray) -> np.ndarray:
    """a plain hall: decaying noise, darker as it rings, mixed under the song."""
    rt = rng.uniform(0.8, 2.5)
    n = int(rt * SR)
    t = np.arange(n) / SR
    ir = rng.standard_normal(n) * np.exp(-6.9 * t / rt)
    k = int(rng.uniform(4, 24))
    ir = np.convolve(ir, np.ones(k) / k, mode="same")
    ir[: int(0.01 * SR)] = 0.0                     # a little pre-delay
    ir /= np.sqrt((ir ** 2).sum()) + 1e-9
    size = 1 << (x.size + n - 1).bit_length()
    wet = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)[: x.size]
    mix = rng.uniform(0.15, 0.45)
    out = (1.0 - mix) * x + mix * wet
    return (out / max(1.0, float(np.abs(out).max()))).astype(np.float32)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corpus")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    import soxr
    cache = common.cache_dir()
    lab = cache / "lab" / "variant"
    feat = cache / "feat" / "variant"
    lab.mkdir(parents=True, exist_ok=True)
    feat.mkdir(parents=True, exist_ok=True)
    files = [p for p in common.collect(args.paths)
             if (cache / "lab" / args.corpus / (common.key(p) + ".npz")).exists()]
    files.sort(key=lambda p: zlib.crc32((common.key(p) + str(args.seed)).encode()))
    if args.limit:
        files = files[:args.limit]
    made = 0
    for path in files:
        name = f"{common.key(path)}.v{args.seed}"
        if (lab / (name + ".npz")).exists():
            continue
        rng = np.random.default_rng(zlib.crc32(name.encode()))
        slow = rng.random() < 0.6
        rate = float(rng.uniform(0.74, 0.92) if slow else rng.uniform(1.1, 1.35))
        try:
            z = np.load(cache / "lab" / args.corpus / (common.key(path) + ".npz"))
            src = np.load(cache / "feat" / args.corpus / (common.key(path) + ".npy"))
            mix = common.decode(path)
        except Exception as e:
            print(f"FAILED {name}: {e}", flush=True)
            continue
        ev = targets.from_label(z, src)
        out = soxr.resample(mix, SR * rate, SR).astype(np.float32)
        if rng.random() < (0.6 if slow else 0.15):
            out = reverb(rng, out)
        np.save(feat / (name + ".npy"), feats.features(out).astype(np.float16))
        np.savez(lab / (name + ".npz"), rate=np.float32(rate),
                 ev_kick_sure=ev["kick"][0] / rate, ev_kick_unsure=ev["kick"][1] / rate,
                 ev_snare_sure=ev["snare"][0] / rate, ev_snare_unsure=ev["snare"][1] / rate,
                 beats=ev["beat"] / rate, downbeats=ev["downbeat"] / rate)
        made += 1
        if made % 50 == 0:
            print(made, "made", flush=True)
    print(f"DONE variants of {args.corpus}: {made} made", flush=True)


if __name__ == "__main__":
    main()
