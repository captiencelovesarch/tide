"""the same songs with their drums turned down: a soft kick under a bass
note, a drummer mixed low under guitars. the teachers hear those kicks
only once the drums are pulled apart from the rest; a net that reads the
mix has to learn them from songs where they are that quiet. so: pull the
drums out (demucs), put them back a few db lower, keep the labels.

    <venv>/bin/python tools/pulse_bench/remix.py CORPUS SONGS... [--limit N] [--seed S]

writes <cache>/lab/remix/<name>.npz (event lists) and
<cache>/feat/remix/<name>.npy. research venv (demucs, soxr).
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
DOWN_DB = (3.0, 10.0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corpus")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    import soxr
    import label
    cache = common.cache_dir()
    lab = cache / "lab" / "remix"
    feat = cache / "feat" / "remix"
    lab.mkdir(parents=True, exist_ok=True)
    feat.mkdir(parents=True, exist_ok=True)
    files = [p for p in common.collect(args.paths)
             if (cache / "lab" / args.corpus / (common.key(p) + ".npz")).exists()]
    files.sort(key=lambda p: zlib.crc32((common.key(p) + "r" + str(args.seed)).encode()))
    if args.limit:
        files = files[:args.limit]
    teach = label.Teachers()
    made = 0
    for path in files:
        name = f"{common.key(path)}.r{args.seed}"
        if (lab / (name + ".npz")).exists():
            continue
        rng = np.random.default_rng(zlib.crc32(name.encode()))
        try:
            z = np.load(cache / "lab" / args.corpus / (common.key(path) + ".npz"))
            src = np.load(cache / "feat" / args.corpus / (common.key(path) + ".npy"))
            wav = common.decode(path, 44100, 2)
            drums = teach.drums(wav)
        except Exception as e:
            print(f"FAILED {name}: {e}", flush=True)
            continue
        ev = targets.from_label(z, src)
        if ev["kick"][0].size < 8:
            continue
        down = float(rng.uniform(*DOWN_DB))
        mix = wav.mean(0)
        out = mix - drums * (1.0 - 10.0 ** (-down / 20.0))
        out = soxr.resample(out, 44100, SR).astype(np.float32)
        np.save(feat / (name + ".npy"), feats.features(out).astype(np.float16))
        np.savez(lab / (name + ".npz"), down_db=np.float32(down),
                 ev_kick_sure=ev["kick"][0], ev_kick_unsure=ev["kick"][1],
                 ev_snare_sure=ev["snare"][0], ev_snare_unsure=ev["snare"][1],
                 beats=ev["beat"], downbeats=ev["downbeat"])
        made += 1
        teach.torch.cuda.empty_cache() if teach.device == "cuda" else None
        if made % 10 == 0:
            print(made, "made", flush=True)
    print(f"DONE remix of {args.corpus}: {made} made", flush=True)


if __name__ == "__main__":
    main()
