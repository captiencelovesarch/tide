"""the kick net in torch, for training, and its way into tide: the same
layers tide.kick_net runs in numpy, with batch norm folded away on export.

    net = KickNet()                    # ~55k weights
    w = export(net)                    # dict of numpy arrays for kick_net.logits
    check(net)                         # torch and numpy agree
"""
from __future__ import annotations

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

import common  # noqa: F401
from tide import beat_map as bm
from tide import kick_net

DIL = (1, 2, 4, 8, 16, 32, 64)
SIZES = {
    # front channels, dilations, half rate (the layers past the first
    # answer once per two frames, and the outputs give both frames' odds)
    "s": ((16, 24, 32), DIL, False),
    "m": ((24, 32, 48), DIL, False),
    "l": ((32, 48, 64), DIL + (1, 2, 4, 8), False),
    "s2": ((16, 24, 32), DIL, True),
    "m2": ((24, 32, 48), DIL, True),
    "l2": ((32, 48, 64), DIL, True),
    "x2": ((32, 64, 96), DIL, True),
    "w2": ((16, 24, 48), DIL, True),       # the small front, the medium's widening layers
    "f2": ((24, 32, 32), DIL, True),       # the medium's front, the small widening layers
}


class Block(nn.Module):
    def __init__(self, c, d, k=5, drop=0.1):
        super().__init__()
        self.conv = nn.Conv1d(c, c, k, dilation=d, padding=d * (k // 2))
        self.bn = nn.BatchNorm1d(c)
        self.drop = nn.Dropout(drop)
        self.mix = nn.Conv1d(c, c, 1)
        self.d = d

    def forward(self, h):
        return h + self.mix(self.drop(F.relu(self.bn(self.conv(h)))))


class KickNet(nn.Module):
    def __init__(self, size="s", bands=bm.NET_BANDS, n_out=len(kick_net.OUTPUTS), drop=0.1):
        super().__init__()
        (c1, c2, c3), dil, self.half = SIZES[size]
        self.size = size
        self.n_out = n_out
        self.c1 = nn.Conv2d(2, c1, 3, padding=(0, 1))
        self.b1 = nn.BatchNorm2d(c1)
        self.c2 = nn.Conv2d(c1, c2, 3, padding=(0, 1))
        self.b2 = nn.BatchNorm2d(c2)
        self.c3 = nn.Conv2d(c2, c3, (3, bands // 4))
        self.b3 = nn.BatchNorm2d(c3)
        self.drop = nn.Dropout(drop)
        self.blocks = nn.ModuleList(Block(c3, d, drop=drop) for d in dil)
        self.head = nn.Conv1d(c3, n_out * (2 if self.half else 1), 1)

    def forward(self, x):
        """x: [batch, 2, frames, bands] linear band magnitudes. returns
        [batch, n_out, frames] logits."""
        n = x.shape[2]
        h = torch.log1p(x)
        if self.half:
            h = F.pad(h, (0, 0, 5, 5 + n % 2))
        else:
            h = F.pad(h, (0, 0, kick_net.HALO, kick_net.HALO))
        h = F.max_pool2d(F.relu(self.b1(self.c1(h))), (2 if self.half else 1, 2))
        h = F.max_pool2d(F.relu(self.b2(self.c2(h))), (1, 2))
        h = self.drop(F.relu(self.b3(self.c3(h)))).squeeze(3)
        for b in self.blocks:
            h = b(h)
        z = self.head(h)
        if self.half:           # [b, outs * 2, t / 2] -> [b, outs, t]
            b_, _c, t2 = z.shape
            z = z.view(b_, self.n_out, 2, t2).permute(0, 1, 3, 2).reshape(b_, self.n_out, t2 * 2)[:, :, :n]
        return z


def _fold(conv, bn):
    w = conv.weight.detach().double()
    b = conv.bias.detach().double()
    g = bn.weight.detach().double() / torch.sqrt(bn.running_var.double() + bn.eps)
    shape = (-1,) + (1,) * (w.dim() - 1)
    return (w * g.view(shape)).numpy(), ((b - bn.running_mean.double()) * g + bn.bias.detach().double()).numpy()


def export(net) -> dict:
    """the net as kick_net wants it. float32; pack() makes it small."""
    net = net.cpu().eval()
    out = {}
    for name, conv, bn in (("c1", net.c1, net.b1), ("c2", net.c2, net.b2), ("c3", net.c3, net.b3)):
        w, b = _fold(conv, bn)                       # [o, c, kt, kf]
        out[name + "w"] = w.reshape(w.shape[0], -1).T.astype(np.float32)
        out[name + "b"] = b.astype(np.float32)
    for i, blk in enumerate(net.blocks):
        w, b = _fold(blk.conv, blk.bn)               # [o, c, taps]
        out[f"t{i}w"] = w.transpose(2, 1, 0).astype(np.float32).copy()
        out[f"t{i}b"] = b.astype(np.float32)
        out[f"t{i}d"] = np.int32(blk.d)
        out[f"t{i}pw"] = blk.mix.weight.detach().numpy()[:, :, 0].T.astype(np.float32).copy()
        out[f"t{i}pb"] = blk.mix.bias.detach().numpy().astype(np.float32)
    out["hw"] = net.head.weight.detach().numpy()[:, :, 0].T.astype(np.float32).copy()
    out["hb"] = net.head.bias.detach().numpy().astype(np.float32)
    if net.half:
        out["half"] = np.int32(1)
    return out


def count(w: dict) -> int:
    return int(sum(np.asarray(v).size for k, v in w.items() if k != "half" and not k.endswith("d")))


def check(net, frames=5000, seed=0) -> float:
    """largest gap between torch and numpy logits on noise."""
    rng = np.random.default_rng(seed)
    x = np.abs(rng.normal(0, 20, (frames, 2, bm.NET_BANDS))).astype(np.float32)
    net = net.cpu().eval()
    with torch.no_grad():
        a = net(torch.from_numpy(x).permute(1, 0, 2)[None])[0].T.numpy()
    b = kick_net.logits(x, export(net))
    return float(np.abs(a - b).max())
