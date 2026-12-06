"""train the kick net on everything label.py has labelled, and say how it
does on songs it never saw. research venv, gpu if there is one.

    <venv>/bin/python tools/pulse_bench/fit.py --name try1 [--size s] [--steps 20000]
        [--train library fma rendered] [--test bench mdb] [--final]
        [--teach RUN ...]

a tenth of every training corpus is held back by song (a full mix and its
instrumental stay together) and graded with the test corpora. --final
trains on all of it, for the weights that ship. --teach names earlier
runs: the new net also learns from the vote of their nets, which is
righter than any one of them. results land in <cache>/runs/NAME:
weights.npz for kick_net, and a log.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
import torch  # noqa: E402
import torch.nn.functional as F  # noqa: E402

import common  # noqa: E402
import net as netlib  # noqa: E402
import targets  # noqa: E402
from tide import beat_map as bm  # noqa: E402
from tide import kick_net  # noqa: E402

CROP = 1536                  # frames per training crop (17.8 s)
MARGIN = 128                 # frames at each end of a crop that carry no loss
HEAD_WEIGHT = (1.0, 0.5, 0.5, 0.25)
POS_WEIGHT = (3.0, 3.0, 4.0, 8.0)
MDB_ROOT = "data/mdb/MDBDrums/MDB Drums"


class Song:
    __slots__ = ("corpus", "name", "x", "y", "w", "events", "held")

    def __init__(self, corpus, name, x, events, held=False):
        self.corpus, self.name, self.x, self.events, self.held = corpus, name, x, events, held
        self.y, self.w = targets.frames(x.shape[0], events)


def _held(name: str, share: float = 0.1) -> bool:
    """a song and every copy made of it (slowed, laid over, remixed) are
    held back together."""
    base = re.sub(r"\.[svrb]\d+$", "", name)
    return zlib.crc32(base.encode()) % 1000 < share * 1000


def load_corpus(corpus: str, limit: int = 0, until: float = 0.0) -> list[Song]:
    """every labelled song of a corpus, with its features. `until`: only
    the ones labelled before then (so two runs can learn from one set
    while the labellers are still at work)."""
    cache = common.cache_dir()
    out = []
    if corpus == "rendered":
        for p in sorted((cache / "rendered").glob("*.json")):
            npy = p.with_suffix(".npy")
            if not npy.exists():
                continue
            truth = json.loads(p.read_text())
            beats = cache / "ref" / (p.stem + ".beats.json")
            if beats.exists():
                truth.update(json.loads(beats.read_text()))
            import feats
            out.append(Song(corpus, p.stem, feats.features(np.load(npy)).astype(np.float16),
                            targets.from_exact(truth)))
        return out
    files = sorted(glob.glob(str(cache / "lab" / corpus / "*.npz")))
    if until:
        files = [f for f in files if os.path.getmtime(f) <= until]
    if limit:
        files = files[:limit]
    for f in files:
        name = os.path.basename(f)[:-4]
        feat = cache / "feat" / corpus / (name + ".npy")
        if not feat.exists():
            continue
        try:                    # a labeller may be writing this one right now
            z = np.load(f)
            x = np.load(feat)
            events = targets.from_label(z, x)
        except Exception:
            continue
        if corpus == "mdb":
            ann = cache / MDB_ROOT / "annotations" / "class" / name.replace("_MIX.wav", "_class.txt")
            rows = [ln.split() for ln in open(ann) if ln.split()]
            events["gold_kick"] = np.array([float(t) for t, c in rows if c == "KD"])
            events["gold_snare"] = np.array([float(t) for t, c in rows if c == "SD"])
        out.append(Song(corpus, name, x, events))
    return out


def mark_held(train: list[Song], test: list[Song]) -> None:
    """hold back a tenth of the training songs, and any training song
    that shares its name's words with a test song (the same song from
    another source)."""
    words = {id(s): common._words(s.name) for s in train + test}
    titles = _library_titles()
    test_words = [words[id(s)] for s in test if words[id(s)]]
    for s in train:
        w = common._words(titles.get(s.name.split(".")[0], s.name))
        s.held = _held(s.name) or any(tw and len(tw) >= 2 and tw <= w for tw in test_words)


def _library_titles() -> dict[str, str]:
    p = common.cache_dir() / "lab" / "library.tsv"
    out = {}
    if p.exists():
        for ln in p.read_text().splitlines():
            c = ln.split("\t")
            if len(c) >= 5:
                out[c[0]] = c[3] + " " + c[4]
    return out


def _give_back() -> None:
    """hand freed memory back to the system: glibc keeps a few gb of
    freed song arrays in its heap otherwise, and the run sits at twice
    the size of its data."""
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except OSError:
        pass


class Pool:
    """all training songs end to end on the device, for fast random crops."""

    def __init__(self, songs: list[Song], device, mix: dict[str, float]):
        self.device = device
        usable = [s for s in songs if s.x.shape[0] >= CROP]
        length = np.array([s.x.shape[0] for s in usable])
        total = int(length.sum())
        # one copy of every song, not two: each song's own arrays are
        # let go as they move in (50 hours is 3 gb of features)
        x = np.empty((total,) + usable[0].x.shape[1:], np.float16)
        y = np.empty((total, len(targets.HEADS)), np.float16)
        w = np.empty((total, len(targets.HEADS)), np.float16)
        at = 0
        for s in usable:
            n = s.x.shape[0]
            x[at:at + n], y[at:at + n], w[at:at + n] = s.x, s.y, s.w
            s.x = s.y = s.w = None
            at += n
        self.x = torch.from_numpy(x).to(device)
        self.y = torch.from_numpy(y).to(device)
        self.w = torch.from_numpy(w).to(device)
        start = np.concatenate(([0], np.cumsum(length)))[:-1]
        corpora = sorted({s.corpus for s in usable})
        share = np.array([mix.get(c, 1.0) for c in corpora], float)
        per_corpus = share / share.sum()
        count = {c: sum(1 for s in usable if s.corpus == c) for c in corpora}
        # each song of a corpus is as likely as another, long or short
        self.p = torch.tensor([per_corpus[corpora.index(s.corpus)] / count[s.corpus] for s in usable],
                              dtype=torch.float32, device=device)
        self.start = torch.from_numpy(start).to(device)
        self.length = torch.from_numpy(length).to(device)
        self.songs = usable
        self.frames = int(length.sum())
        self.soft = None

    @torch.no_grad()
    def teach(self, models: list, device) -> None:
        """a second target for every frame: the mean of what nets trained
        earlier say there. several nets voting are righter than any one
        of them (kick f 0.939 on the bench against 0.928 to 0.933), and a
        net taught their vote keeps a good part of that at its own size."""
        soft = torch.zeros((self.frames, len(targets.HEADS)), dtype=torch.float16)
        for start, n in zip(self.start.tolist(), self.length.tolist()):
            x = self.x[start:start + n].to(device).float().permute(1, 0, 2)[None]
            with torch.autocast("cuda", dtype=torch.float16, enabled=device == "cuda"):
                p = sum(torch.sigmoid(m(x).float()) for m in models) / len(models)
            soft[start:start + n] = p[0].T.half().cpu()
        self.soft = soft.to(self.device)

    def batch(self, n: int, gen: torch.Generator):
        song = torch.multinomial(self.p, n, replacement=True, generator=gen)
        room = (self.length[song] - CROP).float()
        at = self.start[song] + (torch.rand(n, device=self.device, generator=gen) * room).long()
        idx = at[:, None] + torch.arange(CROP, device=self.device)[None, :]
        soft = self.soft[idx].float() if self.soft is not None else None
        return self.x[idx].float(), self.y[idx].float(), self.w[idx].float(), soft


def augment(x: torch.Tensor, gen: torch.Generator) -> torch.Tensor:
    """x: [b, t, 2, bands] linear magnitudes. a random level (-14..+6 db),
    a random tilt (-6..+6 db end to end) and a gentle random eq: what a
    different master of the same song would look like."""
    b, _t, _c, bands = x.shape
    dev = x.device

    def rand(*shape):
        return torch.rand(*shape, device=dev, generator=gen)
    gain = rand(b, 1) * 20.0 - 14.0
    ramp = torch.linspace(-0.5, 0.5, bands, device=dev)[None, :]
    tilt = (rand(b, 1) * 12.0 - 6.0) * ramp
    knots = (rand(b, 1, 6) * 6.0 - 3.0)
    eq = F.interpolate(knots, size=bands, mode="linear", align_corners=True)[:, 0]
    return x * (10.0 ** ((gain + tilt + eq) / 20.0))[:, None, None, :]


def loss_fn(logit, y, w, head_w, pos_w):
    """logit: [b, heads, t]; y, w: [b, t, heads]. margins carry no loss."""
    y = y.permute(0, 2, 1)
    w = w.permute(0, 2, 1).clone()
    w[:, :, :MARGIN] = 0
    w[:, :, -MARGIN:] = 0
    raw = F.binary_cross_entropy_with_logits(logit, y, reduction="none")
    raw = raw * (1.0 + (pos_w[None, :, None] - 1.0) * y) * w * head_w[None, :, None]
    return raw.sum() / w.sum().clamp(min=1.0)


def soft_loss(logit, soft, head_w):
    """the teachers' vote as the target, on every frame the hard labels
    grade or not. logit: [b, heads, t]; soft: [b, t, heads]."""
    raw = F.binary_cross_entropy_with_logits(logit, soft.permute(0, 2, 1), reduction="none")
    return (raw[:, :, MARGIN:-MARGIN] * head_w[None, :, None]).mean()


def _teachers(names: list[str], device) -> list:
    """the nets of earlier runs, ready to vote."""
    out = []
    for name in names:
        run = common.cache_dir() / "runs" / name
        size = re.search(r"size (\w+)", (run / "log.txt").read_text()).group(1)
        m = netlib.KickNet(size, drop=0.0).to(device)
        m.load_state_dict(torch.load(run / "model.pt", map_location=device))
        out.append(m.eval())
    return out


@torch.no_grad()
def predict(model, song: Song, device) -> np.ndarray:
    """[frames, heads] odds for a whole song."""
    x = torch.from_numpy(song.x.astype(np.float32)).to(device).permute(1, 0, 2)[None]
    return torch.sigmoid(model(x))[0].T.float().cpu().numpy()


THRESHOLDS = (0.2, 0.3, 0.4, 0.5, 0.6, 0.7)


def evaluate(model, songs: list[Song], device) -> dict:
    """per group: kick hits/found/wanted at each threshold against the
    teachers' sure kicks, and against hand labels where a song has them."""
    model.eval()
    out: dict[str, dict] = {}
    for s in songs:
        p = predict(model, s, device)
        groups = [(s.corpus + ("-held" if s.held else ""), "kick", s.events["kick"][0], s.events["kick"][1], 0)]
        if "snare" in s.events:
            groups.append((s.corpus + ("-held" if s.held else "") + " snare", "snare", *s.events["snare"], 1))
        if "gold_kick" in s.events:
            groups.append((s.corpus + " hand-labelled", "kick", s.events["gold_kick"], np.zeros(0), 0))
            groups.append((s.corpus + " hand-labelled snare", "snare", s.events["gold_snare"], np.zeros(0), 1))
        for key, _head, sure, unsure, col in groups:
            g = out.setdefault(key, {t: [0, 0, 0] for t in THRESHOLDS})
            for thr in THRESHOLDS:
                t, _v = targets.peaks(p[:, col], thr)
                tp, found, wanted = targets.grade(t, sure, unsure)
                g[thr][0] += tp
                g[thr][1] += found
                g[thr][2] += wanted
    return out


def report(res: dict) -> str:
    lines = []
    for key in sorted(res):
        best = max(THRESHOLDS, key=lambda t: targets.f_measure(*res[key][t])[2])
        p, r, f = targets.f_measure(*res[key][best])
        p5, r5, f5 = targets.f_measure(*res[key][0.5])
        lines.append(f"  {key:32s} F {f:.3f} (P {p:.3f} R {r:.3f}) at {best}   | at 0.5: F {f5:.3f} P {p5:.3f} R {r5:.3f}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--size", default="s", choices=sorted(netlib.SIZES))
    ap.add_argument("--steps", type=int, default=20000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-3)
    ap.add_argument("--train", nargs="+", default=["library", "rendered"])
    ap.add_argument("--test", nargs="*", default=["bench", "mdb"])
    ap.add_argument("--mix", nargs="*", default=[], help="corpus=share, e.g. fma=2 rendered=0.3")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--cpu-data", action="store_true", help="keep the songs in ram, not on the gpu")
    ap.add_argument("--no-amp", action="store_true", help="full precision on the gpu (about 4x slower)")
    ap.add_argument("--drop", type=float, default=0.1)
    ap.add_argument("--until", type=float, default=0.0, help="only songs labelled before this (epoch seconds)")
    ap.add_argument("--teach", nargs="*", default=[], help="earlier runs whose vote this one also learns from")
    ap.add_argument("--teach-weight", type=float, default=0.7, help="the vote's share of the loss")
    args = ap.parse_args(argv)
    run = common.cache_dir() / "runs" / args.name
    run.mkdir(parents=True, exist_ok=True)
    log = open(run / "log.txt", "a")

    def say(*a):
        line = " ".join(str(v) for v in a)
        print(line, flush=True)
        log.write(line + "\n")
        log.flush()
    device = "cuda" if torch.cuda.is_available() else "cpu"
    torch.manual_seed(args.seed)
    t0 = time.monotonic()
    train = [s for c in args.train for s in load_corpus(c, until=args.until)]
    test = [s for c in args.test for s in load_corpus(c)]
    if args.final:
        train += [s for s in test if s.corpus != "mdb"]
    else:
        mark_held(train, test)
    fit_on = [s for s in train if not s.held]
    graded = test + [s for s in train if s.held]
    mix = {k: float(v) for k, v in (m.split("=") for m in args.mix)}
    pool = Pool(fit_on, "cpu" if args.cpu_data else device, mix)
    _give_back()
    say(f"{args.name}: size {args.size}, {len(pool.songs)} songs to learn from "
        f"({pool.frames / targets.FPS / 3600:.1f} h), {len(graded)} graded, loaded in {time.monotonic() - t0:.0f}s")
    by = {}
    for s in pool.songs:
        by[s.corpus] = by.get(s.corpus, 0) + 1
    say("  corpora:", by, "| kick frames", f"{float((pool.y[:, 0] > 0.5).float().mean()) * 100:.2f}%",
        "| graded kick frames", f"{float(pool.w[:, 0].float().mean()) * 100:.1f}%")
    if args.teach:
        t1 = time.monotonic()
        pool.teach(_teachers(args.teach, device), device)
        _give_back()
        say(f"  taught by {' '.join(args.teach)} (their vote's share {args.teach_weight}), {time.monotonic() - t1:.0f}s")
    model = netlib.KickNet(args.size, drop=args.drop).to(device)
    amp = device == "cuda" and not args.no_amp
    scaler = torch.amp.GradScaler(enabled=amp)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=args.lr, total_steps=args.steps, pct_start=0.05)
    head_w = torch.tensor(HEAD_WEIGHT, device=device)
    pos_w = torch.tensor(POS_WEIGHT, device=device)
    gen = torch.Generator(device=pool.device).manual_seed(args.seed)
    aug_gen = torch.Generator(device=device).manual_seed(args.seed + 1)
    running, t0 = 0.0, time.monotonic()
    every = max(500, args.steps // 8)
    for step in range(1, args.steps + 1):
        model.train()
        x, y, w, soft = pool.batch(args.batch, gen)
        x, y, w = x.to(device), y.to(device), w.to(device)
        x = augment(x, aug_gen).permute(0, 2, 1, 3)
        with torch.autocast("cuda", dtype=torch.float16, enabled=amp):
            logit = model(x)
        loss = loss_fn(logit.float(), y, w, head_w, pos_w)
        if soft is not None:
            loss = (1.0 - args.teach_weight) * loss + args.teach_weight * soft_loss(logit.float(), soft.to(device), head_w)
        opt.zero_grad(set_to_none=True)
        scaler.scale(loss).backward()
        scaler.unscale_(opt)
        torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
        scaler.step(opt)
        scaler.update()
        sched.step()
        running += float(loss)
        if step % every == 0 or step == args.steps:
            say(f"step {step:6d}  loss {running / every:.4f}  {(time.monotonic() - t0) / 60:.1f} min")
            running = 0.0
            if graded:
                say(report(evaluate(model, graded, device)))
            torch.save(model.state_dict(), run / "model.pt")     # a crash loses minutes, not the run
    w = netlib.export(model)
    np.savez(run / "weights.npz", **w)
    torch.save(model.state_dict(), run / "model.pt")
    say(f"saved {run / 'weights.npz'}: {netlib.count(w)} weights, torch vs numpy gap {netlib.check(model):.5f}")


if __name__ == "__main__":
    main()
