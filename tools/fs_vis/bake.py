#!/usr/bin/env python3
"""bake the fullscreen visualizer shaders into src/tide/ui/fs_vis_baked.py.

tide ships no shader compiler. the scenes are written once here, in
vulkan-style glsl, and Qt's ``qsb`` turns each into the glsl, hlsl and
metal the three systems want. the results go into one python module as
text, so no install path has a data file to forget.

run it after touching anything in this folder:

    python tools/fs_vis/bake.py

it needs ``qsb`` (qt6-shadertools; ``pyside6-qsb`` from pip works too).
tests/test_fs_vis.py fails when the baked module is older than these
sources.
"""
from __future__ import annotations

import base64
import hashlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "src" / "tide" / "ui" / "fs_vis_baked.py"
# opengl 2.1 and es 2 up to current, direct3d 11, metal
TARGETS = ["--glsl", "100 es,120,150,300 es,330", "--hlsl", "50", "--msl", "12"]
MAINS = {
    "feed": "void main() {\n    frag = vec4(feed(v_uv), 1.0);\n}\n",
    "show": "void main() {\n    frag = vec4(finish(show(v_uv), v_uv), 1.0);\n}\n",
}


def scene_files() -> list[Path]:
    return sorted(p for p in HERE.glob("*.glsl") if p.name not in ("common.glsl", "vert.glsl"))


def source_hash() -> str:
    """what the baked module was made from: every source and the targets."""
    h = hashlib.sha256()
    for path in [HERE / "common.glsl", HERE / "vert.glsl", *scene_files()]:
        h.update(path.name.encode())
        h.update(path.read_bytes())
    h.update(" ".join(TARGETS).encode())
    return h.hexdigest()


def find_qsb() -> str:
    for name in ("qsb", "qsb6", "pyside6-qsb", "/usr/lib/qt6/bin/qsb", "/usr/lib64/qt6/bin/qsb"):
        found = shutil.which(name)
        if found:
            return found
    sys.exit("qsb not found: install qt6-shadertools, or pip install pyside6 for pyside6-qsb")


def bake(qsb: str, source: str, stage: str, work: Path, name: str) -> bytes:
    src = work / f"{name}.{stage}"
    out = work / f"{name}.{stage}.qsb"
    src.write_text(source)
    done = subprocess.run([qsb, *TARGETS, "-o", str(out), str(src)],
                          capture_output=True, text=True)
    if done.returncode != 0 or not out.exists():
        sys.exit(f"{name}: qsb failed\n{done.stdout}{done.stderr}")
    return out.read_bytes()


def literal(data: bytes) -> str:
    text = base64.b64encode(data).decode()
    lines = textwrap.wrap(text, 96)
    return "(\n" + "".join(f'        "{line}"\n' for line in lines) + "    )"


def main() -> None:
    qsb = find_qsb()
    common = (HERE / "common.glsl").read_text()
    baked: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        baked["vert"] = bake(qsb, (HERE / "vert.glsl").read_text(), "vert", work, "vert")
        for path in scene_files():
            body = path.read_text()
            passes = ["show"] + (["feed"] if "prev_at(" in body else [])
            for which in passes:
                source = "#version 440\n\n" + common + "\n" + body + "\n" + MAINS[which]
                baked[f"{path.stem}.{which}"] = bake(
                    qsb, source, "frag", work, f"{path.stem}_{which}")
    rows = "".join(f'    "{name}": {literal(data)},\n' for name, data in sorted(baked.items()))
    OUT.write_text(
        '"""the fullscreen visualizer shaders, baked. made by tools/fs_vis/bake.py\n'
        'from the glsl beside it: do not edit, bake again."""\n\n'
        f'SOURCE_HASH = "{source_hash()}"\n\n'
        "# name -> a serialized QShader (base64): glsl, hlsl and metal in one\n"
        "SHADERS: dict[str, str] = {\n" + rows + "}\n"
    )
    total = sum(len(d) for d in baked.values())
    print(f"baked {len(baked)} shaders, {total / 1024:.0f} KB -> {OUT}")


if __name__ == "__main__":
    main()
