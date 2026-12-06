"""pulse bench: measure the beat map against drum truth, and teach its
kick net. tools/pulse_lab.py draws what the analyzer did; this says how
right it was.

measuring (tide's own python is enough):

    python tools/pulse_bench render [--midi a.mid ...] [--voice speech.mp3]
        build the rendered set: generated genre arrangements and any midi
        files with a drum part, mixed and put through opus, with exact
        kick times. --voice adds a "hard" set with speech over the top.
    python tools/pulse_bench refcheck
        the stem reference against the rendered set's exact truth.
    python tools/pulse_bench score SONGS... [--skip NAME ...] [--no-rendered]
            [--agreed] [--net RUN] [--set NET_KICK=0.3 ...]
        how the analyzer does: kicks shown, pulses with no drum. --agreed
        grades against what the teachers agree on (label.py ran on the
        songs as corpus "bench"); --net tries a training run's weights.
        the soft pulses of drumless stretches are left out, so the numbers
        are about drums alone (--set SOFT_TOP=0.4 puts them back).

teaching (a research venv with torch, demucs, beat this, adtof and soxr):

    label.py CORPUS SONGS...     the teachers' say on every song
    overlay.py, variants.py, remix.py
                                 more songs made from those: 808s and bass
                                 notes laid on, slowed and sped copies, the
                                 drums turned down
    fit.py --name RUN ...        train, and grade on songs it never saw
    ship.py RUN                  write the weights into src/tide/kick_weights.py

SONGS are files or folders. results cache in ~/.cache/tide-pulse-bench
(TIDE_PULSE_BENCH moves it). the corpus stays out of git. --skip leaves out
songs whose stem reference can't be trusted: 808-driven songs (demucs files
808s as bass) and murky mixes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import common  # noqa: E402
import score  # noqa: E402
import truth  # noqa: E402
from tide import beat_map as bm  # noqa: E402


def rendered_dir():
    d = common.cache_dir() / "rendered"
    d.mkdir(exist_ok=True)
    return d


def rendered_items():
    """(name, pcm, truth) for every cached rendered song."""
    out = []
    for p in sorted(rendered_dir().glob("*.json")):
        npy = p.with_suffix(".npy")
        if npy.exists():
            out.append((p.stem, np.load(npy), json.loads(p.read_text())))
    return out


def real_items(paths, skip, agreed=False):
    out = []
    for p in common.collect(paths):
        if any(s.lower() in common.key(p).lower() for s in skip):
            continue
        mix = common.load(p)
        t = truth.agreed_for(common.key(p)) if agreed else truth.truth_for(common.key(p), mix)
        if t is None:
            print(f"no reference for {common.key(p)}: run refs.py on it first", file=sys.stderr)
            continue
        out.append((p, mix, t))
    return out


def cmd_render(args):
    import rendered
    import synth
    sets = rendered.bench(args.midi) + (rendered.hard_bench(args.midi) if args.voice else [])
    for song in sets:
        npy = rendered_dir() / (song.name + ".npy")
        if not npy.exists():
            pcm = synth.render(song.events, song.seconds, song.style,
                               seed=zlib.crc32(song.name.encode()) % 1000, voice_path=args.voice)
            np.save(npy, synth.through_opus(pcm))
            print("rendered", song.name, flush=True)
        (rendered_dir() / (song.name + ".json")).write_text(json.dumps(
            dict(kicks=song.kicks, others=song.others, drumless=song.drumless)))


def cmd_refcheck(args):
    truth.check(rendered_items())


def _pick_model(args):
    """--net RUN scores a trained run's weights in place of the shipped
    ones. soft pulses are off unless --set turns them on: they are not
    drums, and would all count as wrong."""
    from tide import kick_net
    bm.SOFT_TOP = 0.0
    for item in getattr(args, "set", None) or []:
        name, value = item.split("=")
        setattr(bm, name, type(getattr(bm, name))(float(value)))
    if getattr(args, "net", None):
        kick_net.use(dict(np.load(common.cache_dir() / "runs" / args.net / "weights.npz")))


def cmd_score(args):
    _pick_model(args)
    rows = []
    items = [(common.key(p), mix, t) for p, mix, t in real_items(args.paths, args.skip, args.agreed)]
    if not args.no_rendered:
        items += rendered_items()
    for name, mix, t in items:
        r = score.score(bm.analyze(mix), t)
        rows.append(r)
        print(score.line(name, r), flush=True)
    print(score.total(rows))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("--midi", nargs="*", default=[])
    r.add_argument("--voice")
    sub.add_parser("refcheck")
    s = sub.add_parser("score")
    s.add_argument("paths", nargs="*")
    s.add_argument("--skip", nargs="*", default=[])
    s.add_argument("--no-rendered", action="store_true")
    s.add_argument("--net", help="a fit.py run whose weights to score")
    s.add_argument("--set", nargs="*", help="beat_map constants to try, e.g. NET_KICK=0.3")
    s.add_argument("--agreed", action="store_true",
                   help="grade against what the three teachers agree on, not the stem rules alone")
    args = ap.parse_args(argv)
    {"render": cmd_render, "refcheck": cmd_refcheck, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    main()
