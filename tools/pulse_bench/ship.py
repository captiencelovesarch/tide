"""a trained run's weights, written into tide: src/tide/kick_weights.py.

    python tools/pulse_bench/ship.py RUN

half floats in base85, about 190 kb for the small net. tide.kick_net
unpacks them once, the first time a song is analyzed.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import common  # noqa: E402
from tide import kick_net  # noqa: E402

HEAD = '''"""the kick net's weights (see kick_net.py). written by
tools/pulse_bench/ship.py from a training run: do not edit by hand.

{note}
"""

HALF = {half}
DILATIONS = {dil}
LAYOUT = (
{layout}
)
DATA = (
{data}
)
'''


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    run = args[0]
    note = args[1] if len(args) > 1 else f"run {run}"
    w = dict(np.load(common.cache_dir() / "runs" / run / "weights.npz"))
    layout, dil, text = kick_net.pack(w)
    back = kick_net.unpack(layout, dil, text, kick_net.half(w))
    worst = max(float(np.abs(back[k] - w[k]).max()) for k, _shape in layout)
    lines = [text[i:i + 96] for i in range(0, len(text), 96)]
    out = HEAD.format(note=note, half=kick_net.half(w), dil=dil,
                      layout="\n".join(f"    {row!r}," for row in layout),
                      data="\n".join(f'    "{ln}"' for ln in lines))
    path = os.path.join(os.path.dirname(os.path.abspath(kick_net.__file__)), "kick_weights.py")
    with open(path, "w") as f:
        f.write(out)
    count = sum(int(np.prod(shape)) if shape else 1 for _name, shape in layout)
    print(f"{path}: {count} weights, {os.path.getsize(path) // 1024} kb, half-float rounding at most {worst:.5f}")


if __name__ == "__main__":
    main()
