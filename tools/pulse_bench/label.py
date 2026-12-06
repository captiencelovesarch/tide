"""the teachers: for each song, what three big models hear in it. run in the
research venv, on a gpu when there is one (see refs.py for the venv, plus
`git clone https://github.com/xavriley/ADTOF-pytorch` into <cache>/src and
`uv pip install librosa pretty_midi`).

    <venv>/bin/python tools/pulse_bench/label.py CORPUS SONGS... [--limit N] [--stems]

per song it writes <cache>/lab/CORPUS/<name>.npz:
    act_mix, act_stem   adtof's drum activations (kick, snare, tom, hi-hat,
                        cymbal; 100 a second) heard in the mix and in the
                        demucs drum stem
    stem_kicks          [time, level] kicks read off the stem (truth.py)
    others, drumless    other drum hits; stretches with no drums
    beats, downbeats    beat this
and <cache>/feat/CORPUS/<name>.npy: what the kick net will read (feats.py).
nothing here ships with tide; the student in kick_net.py learns from it.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import common  # noqa: E402
import feats  # noqa: E402
import truth  # noqa: E402

ADTOF_FPS = 100


def lab_dir(corpus: str):
    d = common.cache_dir() / "lab" / corpus
    d.mkdir(parents=True, exist_ok=True)
    return d


def feat_dir(corpus: str):
    d = common.cache_dir() / "feat" / corpus
    d.mkdir(parents=True, exist_ok=True)
    return d


class Teachers:
    def __init__(self, device: str | None = None):
        import torch
        from beat_this.inference import Audio2Beats
        from demucs.pretrained import get_model
        sys.path.insert(0, str(common.cache_dir() / "src" / "ADTOF-pytorch" / "src"))
        import adtof_pytorch as adt
        from adtof_pytorch.audio import create_adtof_processor
        self.torch = torch
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.sep = get_model("htdemucs").eval().to(self.device)
        self.drums_i = self.sep.sources.index("drums")
        self.tracker = Audio2Beats(checkpoint_path="final0", device=self.device, dbn=False)
        self.adt_proc = create_adtof_processor()
        model = adt.create_frame_rnn_model(self.adt_proc.get_n_bins()).eval()
        with open(os.devnull, "w") as quiet:
            out, sys.stdout = sys.stdout, quiet
            try:
                adt.load_pytorch_weights(model, adt.get_default_weights_path(), strict=False)
            finally:
                sys.stdout = out
        self.adt = model.to(self.device)

    def drums(self, wav: np.ndarray) -> np.ndarray:
        """the drum stem of a [2, n] 44.1 khz song, mono."""
        from demucs.apply import apply_model
        torch = self.torch
        x = torch.from_numpy(np.ascontiguousarray(wav)).to(self.device)
        ref = x.mean(0)
        mu, sd = ref.mean(), ref.std() + 1e-8
        with torch.inference_mode():
            out = apply_model(self.sep, ((x - mu) / sd)[None], shifts=1, split=True,
                              overlap=0.25, progress=False, device=self.device)[0]
        return (out[self.drums_i] * sd + mu).mean(0).cpu().numpy()

    def adtof(self, *signals: np.ndarray) -> list[np.ndarray]:
        """[frames, 5] activations per 44.1 khz mono signal, ADTOF_FPS a
        second. every signal is cut into half minutes (five seconds of
        overlap either side for the rnn to settle) and all the pieces go
        through in one batch: the rnn's cost is the length, not the count."""
        torch = self.torch
        step, lap = 30 * ADTOF_FPS, 5 * ADTOF_FPS
        bank = torch.from_numpy(self.adt_proc.filterbank).to(self.device)
        window = torch.from_numpy(np.hanning(self.adt_proc.n_fft).astype(np.float32)).to(self.device)
        pieces, where = [], []
        with torch.inference_mode():
            for k, sig in enumerate(signals):
                x = torch.from_numpy(np.ascontiguousarray(sig, np.float32)).to(self.device)
                mag = torch.stft(x, self.adt_proc.n_fft, self.adt_proc.hop_length, window=window,
                                 center=True, pad_mode="constant", return_complex=True).abs()
                spec = torch.log10(1.0 + bank @ mag[: self.adt_proc.n_fft // 2]).T
                for s0 in range(0, spec.shape[0], step):
                    a0 = max(0, s0 - lap)
                    piece = spec[a0:s0 + step + lap]
                    pieces.append(torch.nn.functional.pad(piece, (0, 0, 0, step + 2 * lap - piece.shape[0])))
                    where.append((k, s0 - a0, min(step, spec.shape[0] - s0)))
            outs = [[] for _ in signals]
            for i in range(0, len(pieces), 32):
                y = self.adt(torch.stack(pieces[i:i + 32])[..., None]).float().cpu().numpy()
                for (k, off, n), row in zip(where[i:i + 32], y):
                    outs[k].append(row[off:off + n])
        return [np.concatenate(o) if o else np.zeros((0, 5), np.float32) for o in outs]

    def beats(self, mono44: np.ndarray):
        b, d = self.tracker(mono44, 44100)
        return np.asarray(b, float), np.asarray(d, float)


def label_song(teach: Teachers, path: str, mix22: np.ndarray | None = None,
               keep_stem=None) -> tuple[dict, np.ndarray]:
    """every teacher's answer for one file, and the song as the net reads it."""
    import soxr
    wav = common.decode(path, 44100, channels=2)
    if mix22 is None:
        mix22 = common.decode(path)
    mono = wav.mean(0)
    stem44 = teach.drums(wav)
    stem22 = soxr.resample(stem44, 44100, common.SR).astype(np.float32)
    n = min(stem22.size, mix22.size)
    kt, amp = truth.kicks(stem22[:n], mix22[:n])
    beats, downbeats = teach.beats(mono)
    act_mix, act_stem = teach.adtof(mono, stem44)
    out = dict(
        seconds=np.float32(mix22.size / common.SR),
        act_mix=act_mix.astype(np.float16), act_stem=act_stem.astype(np.float16),
        stem_kicks=np.stack((kt, amp), axis=1).astype(np.float32) if kt.size else np.zeros((0, 2), np.float32),
        others=np.asarray(truth.other_hits(stem22[:n], mix22[:n]), np.float32),
        drumless=np.asarray(truth.drumless(stem22[:n], mix22[:n]), np.float32).reshape(-1, 2),
        beats=beats.astype(np.float32), downbeats=downbeats.astype(np.float32))
    if keep_stem is not None:
        np.save(keep_stem, stem22)
    return out, feats.features(mix22).astype(np.float16)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corpus")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--limit", type=int, default=0, help="only this many songs, picked evenly by name hash")
    ap.add_argument("--stems", action="store_true", help="keep each drum stem beside its labels")
    ap.add_argument("--shard", default="0/1", help="i/n: this process takes every n-th song, starting at i")
    args = ap.parse_args(argv)
    files = common.collect(args.paths)
    if args.limit and len(files) > args.limit:
        files = sorted(files, key=lambda p: zlib.crc32(common.key(p).encode()))[:args.limit]
    shard, of = (int(v) for v in args.shard.split("/"))
    files = [p for k, p in enumerate(files) if k % of == shard]
    teach = Teachers()
    done = failed = 0
    t_all = time.monotonic()
    for path in files:
        name = common.key(path)
        dst = lab_dir(args.corpus) / (name + ".npz")
        fdst = feat_dir(args.corpus) / (name + ".npy")
        if dst.exists() and fdst.exists():
            continue
        # several of these may run side by side: whoever makes the claim
        # file labels the song. a claim older than a quarter of an hour
        # was left by a run that died.
        claim = lab_dir(args.corpus) / (name + ".claim")
        try:
            if claim.exists() and time.time() - claim.stat().st_mtime > 900:
                claim.unlink()
            os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except OSError:
            continue
        t0 = time.monotonic()
        try:
            out, feat = label_song(teach, path, keep_stem=(lab_dir(args.corpus) / (name + ".stem.npy"))
                                   if args.stems else None)
        except Exception as e:      # one unreadable file should not end a night's run
            failed += 1
            print(f"FAILED {name}: {type(e).__name__}: {e}", flush=True)
            claim.unlink(missing_ok=True)
            continue
        np.save(fdst, feat)
        np.savez(dst, **out)
        claim.unlink(missing_ok=True)
        if teach.device == "cuda":      # hand back what the last song needed
            teach.torch.cuda.empty_cache()
        done += 1
        if done <= 5 or done % 50 == 0:
            print(f"{done:5d} {name[:44]:44s} {float(out['seconds']):6.1f}s audio in "
                  f"{time.monotonic() - t0:5.1f}s  (total {(time.monotonic() - t_all) / 60:5.1f} min)", flush=True)
    print(f"DONE {args.corpus}: {done} labelled, {failed} failed, {(time.monotonic() - t_all) / 60:.1f} min", flush=True)


if __name__ == "__main__":
    main()
