#!/usr/bin/env python3
"""look at the fullscreen visualizers without opening tide.

renders the real widget into pictures, driven by a made-up song that
goes through the same analysis as the capture (bands, waveform, bass
pulse). nothing appears on screen: the widget lives in a window that is
never mapped.

    PYTHONPATH=src python tools/fs_vis/preview.py sheet out.png
    PYTHONPATH=src python tools/fs_vis/preview.py strip out.png --scene rush
    PYTHONPATH=src python tools/fs_vis/preview.py bench
    PYTHONPATH=src python tools/fs_vis/preview.py check

sheet: a few frames of every scene, the last with the fullscreen
       window's protected areas in place.
strip: eight frames in a row at the screen's rate, to judge motion.
bench: what a frame costs at 2560x1440.
check: every scene draws something (the test suite runs this).

needs a display server to make a graphics context (x11 or wayland; the
"offscreen" platform has none).
"""
from __future__ import annotations

import argparse
import os
import sys
import time

if os.environ.get("QT_QPA_PLATFORM", "") in ("", "offscreen", "minimal"):
    os.environ["QT_QPA_PLATFORM"] = "xcb"

import numpy as np
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from tide import audio_capture
from tide.ui import fs_vis

RATE = audio_capture.SAMPLE_RATE
CHUNK = audio_capture.CHUNK
BPM = 124.0


def song(seconds: float) -> np.ndarray:
    """kick, bass line, a pad, an arpeggio and hats: enough going on in
    every band to show what each scene does with it."""
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    beat = 60.0 / BPM
    out = np.zeros(n)
    rng = np.random.default_rng(7)
    # kick on every beat: a sine that drops from 120 to 45 Hz
    for k in range(int(seconds / beat) + 1):
        at = int(k * beat * RATE)
        m = min(n - at, int(0.28 * RATE))
        if m <= 0:
            break
        tt = np.arange(m) / RATE
        freq = 45.0 + 75.0 * np.exp(-tt * 28.0)
        out[at: at + m] += 0.85 * np.sin(2 * np.pi * np.cumsum(freq) / RATE) * np.exp(-tt * 13.0)
    # bass line, a note per half beat
    notes = [55.0, 55.0, 65.4, 49.0, 55.0, 73.4, 65.4, 49.0]
    step = beat / 2
    for k in range(int(seconds / step) + 1):
        at = int(k * step * RATE)
        m = min(n - at, int(step * 0.9 * RATE))
        if m <= 0:
            break
        tt = np.arange(m) / RATE
        f = notes[k % len(notes)]
        tone = np.sin(2 * np.pi * f * tt) + 0.4 * np.sin(4 * np.pi * f * tt)
        out[at: at + m] += 0.22 * tone * np.minimum(1.0, tt * 80) * np.exp(-tt * 3.0)
    # a pad that swells over four bars
    for f in (220.0, 277.2, 329.6, 440.0):
        out += 0.045 * np.sin(2 * np.pi * f * t) * (0.5 + 0.5 * np.sin(2 * np.pi * t / (beat * 16)))
    # arpeggio
    arp = [659.3, 880.0, 1108.7, 1318.5, 1108.7, 880.0]
    step = beat / 4
    for k in range(int(seconds / step) + 1):
        at = int(k * step * RATE)
        m = min(n - at, int(step * RATE))
        if m <= 0:
            break
        tt = np.arange(m) / RATE
        out[at: at + m] += 0.07 * np.sin(2 * np.pi * arp[k % len(arp)] * tt) * np.exp(-tt * 16.0)
    # hats on the off beats
    for k in range(int(seconds / beat) + 1):
        at = int((k + 0.5) * beat * RATE)
        m = min(n - at, int(0.05 * RATE))
        if m <= 0:
            break
        tt = np.arange(m) / RATE
        out[at: at + m] += 0.10 * rng.standard_normal(m) * np.exp(-tt * 70.0)
    return np.clip(out, -1.0, 1.0).astype(np.float32)


class Rig:
    """the widget in a window nobody sees, a clock moved by hand and the
    song fed in chunk by chunk as that clock passes them."""

    def __init__(self, w: int, h: int) -> None:
        self.host = QWidget()
        self.host.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.host.resize(w, h)
        self.vis = fs_vis.FsVisualizer()
        if API == "vulkan":
            # stores its pictures top row first, like direct3d and metal:
            # the nearest this machine gets to checking those two
            self.vis.setApi(fs_vis.QRhiWidget.Api.Vulkan)
        self.vis.setParent(self.host)
        self.vis.setGeometry(0, 0, w, h)
        self.failed: str | None = None
        self.vis.failed.connect(lambda why: setattr(self, "failed", why))
        self.now = 100.0
        self.vis.clock = lambda: self.now
        self.host.show()
        QApplication.processEvents()
        self.vis.stop()                     # frames come from grab(), not the timer
        self.vis._running = True
        self.vis.audio.set_playing(True)
        self.audio = song(40.0)
        self._fed = 0
        self._bands = None
        self._pulse = None
        self._t0 = self.now

    def restart(self, scene: str) -> None:
        self.vis._swap(scene)
        self.vis._fade = 1.0
        self.vis.audio.reset()
        self.vis.audio.t = self.vis.audio.flow = 0.0
        self._fed = 0
        self._bands = None
        self._pulse = None
        self._t0 = self.now
        self.vis._last = None

    def _feed(self) -> None:
        upto = int((self.now - self._t0) * RATE)
        while self._fed + CHUNK <= upto and self._fed + CHUNK <= self.audio.size:
            chunk = self.audio[self._fed: self._fed + CHUNK]
            at = self._t0 + (self._fed + CHUNK) / RATE
            self._fed += CHUNK
            self._bands = audio_capture._compute_bands(chunk, self._bands)
            self.vis.audio.push_bands(self._bands.copy(), at)
            self.vis.audio.push_wave(chunk, at)
            self._pulse = audio_capture._compute_pulse(chunk, self._pulse)
            if self._pulse is not None:
                self.vis.audio.push_pulse(float(self._pulse.env), at)

    def frame(self, dt: float, grab: bool = True) -> QImage | None:
        # the widget steps its picture in whole screen refreshes: tell it
        # the screen runs at the rate these frames are made at
        self.vis._refresh = lambda: 1.0 / dt
        self.now += dt
        self._feed()
        img = self.vis.grabFramebuffer()
        if self.failed:
            sys.exit(f"the visualizer could not draw: {self.failed}")
        return img if grab else None

    def run(self, seconds: float, fps: float) -> QImage:
        img = None
        for _ in range(max(1, round(seconds * fps))):
            img = self.frame(1.0 / fps)
        return img


API = "default"

COVERS = {
    # (primary, secondary, shadow): stand-ins for what a cover gives
    "wake": ("#39c6ff", "#b46bff", "#0b1430"),
    "pillars": ("#ff5d8f", "#ffb347", "#2a0f1e"),
    "ink": ("#22d3a6", "#3b6cff", "#061a24"),
    "rush": ("#ff8a3d", "#ff3d81", "#1d0a12"),
    "bloom": ("#c86bff", "#42e8ff", "#140a2a"),
}


def dress(rig: Rig, scene: str) -> None:
    a, b, d = (QColor(c) for c in COVERS[scene])
    rig.vis.set_palette(*fs_vis.palette_from(a, b, d), snap=True)


def layout(w: int, h: int):
    """roughly where the fullscreen window puts its parts, lyrics pane up."""
    art = int(h * 0.50)
    pane_w = int(w * 0.40)
    left_w = w - pane_w - 72
    ax = 36 + (left_w - art) // 2
    ay = (h - art - 120) // 2
    cover = (ax, ay, ax + art, ay + art)
    title = (ax, ay + art + 8, ax + art, ay + art + 96)
    pane = (w - 36 - pane_w, ay - 10, w - 36, ay + art + 110)
    return (pane, title, cover), 52.0, 60.0, 1.0


def mean_level(img: QImage) -> float:
    im = img.convertToFormat(QImage.Format_RGBA8888)
    a = np.frombuffer(im.constBits(), dtype=np.uint8, count=im.sizeInBytes())
    a = a.reshape(im.height(), im.bytesPerLine())[:, : im.width() * 4]
    return float(a.reshape(im.height(), im.width(), 4)[..., :3].mean())


def cmd_sheet(args) -> None:
    w, h = 1280, 720
    rig = Rig(w, h)
    stops = (3.0, 0.24, 1.6)            # seconds run before each plain frame
    rows = []
    for scene in fs_vis.SCENES:
        rig.restart(scene.slug)
        dress(rig, scene.slug)
        rig.vis.overlay_provider = None
        shots = [rig.run(s, 120.0).copy() for s in stops]
        rig.vis.overlay_provider = lambda: layout(w, h)
        shots.append(rig.run(0.5, 120.0).copy())
        rows.append((scene, shots))
    tw, th = 640, 360
    pad, label_h = 10, 34
    sheet = QImage(pad + 4 * (tw + pad), pad + len(rows) * (th + label_h + pad),
                   QImage.Format_RGB32)
    sheet.fill(QColor("#101014"))
    p = QPainter(sheet)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    font = QFont("sans-serif")
    font.setPixelSize(18)
    p.setFont(font)
    for r, (scene, shots) in enumerate(rows):
        y = pad + r * (th + label_h + pad)
        p.setPen(QColor("#e8e8ee"))
        p.drawText(pad, y + 23, f"{scene.slug}   {scene.blurb}")
        for c, shot in enumerate(shots):
            x = pad + c * (tw + pad)
            p.drawImage(QRect(x, y + label_h, tw, th), shot)
            if c == 3:
                # where the cover, the title, the lyrics and the bars sit
                (pane, title, cover), top, bottom, _chrome = layout(w, h)
                k = tw / w
                p.setPen(QColor(255, 255, 255, 90))
                for x0, y0, x1, y1 in (pane, title):
                    p.drawRect(QRect(int(x + x0 * k), int(y + label_h + y0 * k),
                                     int((x1 - x0) * k), int((y1 - y0) * k)))
                x0, y0, x1, y1 = cover
                p.fillRect(QRect(int(x + x0 * k), int(y + label_h + y0 * k),
                                 int((x1 - x0) * k), int((y1 - y0) * k)), QColor("#2b2b33"))
                p.setPen(QColor("#f2f2f2"))
                tx0, ty0, tx1, _ty1 = title
                p.drawText(QRect(int(x + tx0 * k), int(y + label_h + ty0 * k),
                                 int((tx1 - tx0) * k), 26), Qt.AlignHCenter, "song title")
                px0, py0, px1, py1 = pane
                for i, line in enumerate(("a line of lyrics that came before",
                                          "the line being sung right now",
                                          "and the one that comes next")):
                    p.setPen(QColor("#f2f2f2") if i == 1 else QColor("#9a9aa6"))
                    p.drawText(QRect(int(x + px0 * k), int(y + label_h + (py0 + 130 + i * 70) * k),
                                     int((px1 - px0) * k), 26), Qt.AlignLeft, line)
    p.end()
    sheet.save(args.out)
    print(f"saved {args.out}")


def cmd_strip(args) -> None:
    w, h = 1280, 720
    rig = Rig(w, h)
    rig.restart(args.scene)
    dress(rig, args.scene)
    rig.run(3.0, args.fps)
    shots = [rig.frame(1.0 / args.fps).copy() for _ in range(8)]
    crop = QRect(w // 2 - 240, h // 2 - 180, 480, 360)
    sheet = QImage(4 * 484, 2 * 364, QImage.Format_RGB32)
    sheet.fill(QColor("#101014"))
    p = QPainter(sheet)
    for i, shot in enumerate(shots):
        p.drawImage(2 + (i % 4) * 484, 2 + (i // 4) * 364, shot.copy(crop))
    p.end()
    sheet.save(args.out)
    print(f"saved {args.out}: eight frames in a row at {args.fps:g} fps, the middle of the screen")


def cmd_bench(args) -> None:
    w, h = args.width, args.height
    rig = Rig(w, h)
    print(f"{w}x{h}, milliseconds a frame")
    print("  card: drawing one frame, measured as the extra time of drawing it")
    print("        five times in one go (so copying the picture back, which a")
    print("        real window never does, cancels out)")
    print("  python: tide's own share, on the gui thread")
    vis = rig.vis
    once = vis._render
    repeat = [1]

    def many(cb) -> None:
        for _ in range(repeat[0]):
            once(cb)

    vis._render = many
    for scene in fs_vis.SCENES:
        rig.restart(scene.slug)
        dress(rig, scene.slug)
        rig.run(0.5, 240.0)
        took = {}
        for k in (1, 5):
            repeat[0] = k
            n = 160
            t0 = time.perf_counter()
            for _ in range(n):
                rig.frame(1.0 / 240.0, grab=False)
            took[k] = (time.perf_counter() - t0) * 1000.0 / n
        repeat[0] = 1
        for _ in range(200):
            rig.frame(1.0 / 240.0, grab=False)
        card = (took[5] - took[1]) / 4.0
        print(f"  {scene.slug:8s} card {card:5.2f}   python {vis.cost_ms():5.3f}")


def cmd_check(args) -> None:
    rig = Rig(480, 270)
    bad = []
    for scene in fs_vis.SCENES:
        rig.restart(scene.slug)
        dress(rig, scene.slug)
        img = rig.run(1.0, 60.0)
        level = mean_level(img)
        print(f"{scene.slug}: mean {level:.1f}")
        if args.save:
            img.save(f"{args.save}-{scene.slug}.png")
        if not 1.0 < level < 200.0:
            bad.append(scene.slug)
    if bad:
        sys.exit(f"nothing sensible drawn by: {', '.join(bad)}")
    print("ok")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--api", choices=("default", "vulkan"), default="default",
                    help="vulkan keeps pictures the way direct3d and metal do")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sheet")
    s.add_argument("out")
    s.set_defaults(fn=cmd_sheet)
    s = sub.add_parser("strip")
    s.add_argument("out")
    s.add_argument("--scene", default="rush", choices=[x.slug for x in fs_vis.SCENES])
    s.add_argument("--fps", type=float, default=240.0)
    s.set_defaults(fn=cmd_strip)
    s = sub.add_parser("bench")
    s.add_argument("--width", type=int, default=2560)
    s.add_argument("--height", type=int, default=1440)
    s.set_defaults(fn=cmd_bench)
    s = sub.add_parser("check")
    s.add_argument("--save", default="", help="also save each frame as <this>-<scene>.png")
    s.set_defaults(fn=cmd_check)
    args = ap.parse_args()
    global API
    API = args.api
    app = QApplication(sys.argv[:1])
    if app.platformName() in ("offscreen", "minimal"):
        sys.exit("needs a display server (x11 or wayland) for a graphics context")
    args.fn(args)


if __name__ == "__main__":
    main()
