"""Audio capture on Windows: what ``parec`` is on Linux.

Runs as its own process, ``tide.exe --capture <mode> ...`` (or ``python -m
tide --capture ...``), and writes raw mono PCM to stdout. The parent
(``audio_capture`` for the visualizer and the bass pulse, ``plugin_host``
for voice) reads that pipe exactly as it reads parec's. A process of its
own for the same reasons parec is one: the ctypes calls into WASAPI can't
take tide down, and killing the child is the whole stop path.

Modes:

  loopback --pid N      what process N and its children play, nothing else
                        (WASAPI process loopback, Windows 10 2004 and up).
                        This is Linux's "tide's own stream only".
  loopback --device ID  everything an output device plays. "default" for
                        the default one. The fallback when --pid can't be
                        opened, and what a device picked in settings uses.
  mic                   the default microphone.
  list                  one JSON line: [[id, name], ...] of output devices.

Exit codes: 0 stopped (the parent went away), 3 the stream couldn't be
opened, 4 the stream died (device unplugged, default device changed).

Everything above ``# ---- windows only`` is plain numpy and runs anywhere,
which is what the tests cover. The rest needs ``ctypes.windll``.
"""
from __future__ import annotations

import json
import os
import struct
import sys
import uuid

import numpy as np

FLAG = "--capture"
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_OPEN_FAILED = 3
EXIT_STREAM_DIED = 4

# Windows 10 2004. Process loopback is documented from build 20348, but it
# shipped in 19041 and OBS has used it there since its "application audio
# capture" source.
PROCESS_LOOPBACK_MIN_BUILD = 19041

_FORMAT_PCM = 1
_FORMAT_FLOAT = 3
_FORMAT_EXTENSIBLE = 0xFFFE


# ---------- format handling (portable) ----------

def parse_wave_format(raw: bytes) -> tuple[int, int, str]:
    """(sample rate, channels, sample kind) out of a WAVEFORMATEX or
    WAVEFORMATEXTENSIBLE. Kind is one of f32, s16, s24, s32."""
    if len(raw) < 16:
        raise ValueError("wave format too short")
    tag, channels, rate, _avg, _align, bits = struct.unpack_from("<HHIIHH", raw, 0)
    if tag == _FORMAT_EXTENSIBLE:
        if len(raw) < 40:
            raise ValueError("extensible wave format too short")
        # SubFormat is a GUID whose first field is the plain format tag
        tag = struct.unpack_from("<I", raw, 24)[0]
    if channels < 1 or rate < 1:
        raise ValueError("wave format has no channels or no rate")
    if tag == _FORMAT_FLOAT and bits == 32:
        return rate, channels, "f32"
    if tag == _FORMAT_PCM and bits in (16, 24, 32):
        return rate, channels, f"s{bits}"
    raise ValueError(f"unsupported wave format (tag {tag}, {bits} bit)")


def wave_format(rate: int, channels: int, kind: str, extensible: bool = False) -> bytes:
    """A WAVEFORMATEX for float32 or 16-bit PCM: the plain 18 bytes, or
    the 40-byte WAVEFORMATEXTENSIBLE some drivers want instead."""
    tag, bits = {"f32": (_FORMAT_FLOAT, 32), "s16": (_FORMAT_PCM, 16)}[kind]
    align = channels * bits // 8
    if not extensible:
        return struct.pack("<HHIIHHH", tag, channels, rate, rate * align, align, bits, 0)
    mask = {1: 0x4, 2: 0x3}.get(channels, 0)        # centre, or front left + right
    sub = uuid.UUID(f"{tag:08x}-0000-0010-8000-00aa00389b71").bytes_le
    return struct.pack("<HHIIHHHHI", _FORMAT_EXTENSIBLE, channels, rate, rate * align,
                       align, bits, 22, bits, mask) + sub


def _decode(raw: bytes, channels: int, kind: str) -> np.ndarray:
    """Interleaved device samples to mono float32 in -1..1."""
    if kind == "f32":
        x = np.frombuffer(raw, dtype="<f4")
    elif kind == "s16":
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif kind == "s32":
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif kind == "s24":
        b = np.frombuffer(raw, dtype=np.uint8)
        b = b[: len(b) - len(b) % 3].reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v & 0x800000, v - 0x1000000, v)
        x = v.astype(np.float32) / 8388608.0
    else:
        raise ValueError(kind)
    if channels > 1:
        x = x[: len(x) - len(x) % channels].reshape(-1, channels).mean(axis=1)
    return x.astype(np.float32, copy=False)


class Converter:
    """Device audio in, the parent's format out: mono, ``out_rate``, f32
    or s16. Streaming, so a block boundary is never audible: the
    resampler carries its phase and the last sample from block to block.

    Linear interpolation, with a short moving average first when the rate
    drops a lot (48 kHz to whisper's 16 kHz). Plenty for a visualizer and
    for speech; this is not a hi-fi path."""

    def __init__(self, src_rate: int, channels: int, kind: str,
                 out_rate: int, out_kind: str = "f32") -> None:
        if out_kind not in ("f32", "s16"):
            raise ValueError(out_kind)
        self._channels = channels
        self._kind = kind
        self._frame = channels * {"f32": 4, "s16": 2, "s24": 3, "s32": 4}[kind]
        self._out_kind = out_kind
        self._step = src_rate / float(out_rate)
        self._pos = 1.0                 # next output, in samples of [last, block...]
        self._last: float | None = None
        width = int(round(self._step))
        self._smooth = width if self._step >= 1.5 and width >= 2 else 0
        self._tail = np.zeros(max(0, self._smooth - 1), dtype=np.float32)
        self._rest = b""

    @property
    def frame_bytes(self) -> int:
        return self._frame

    def feed(self, raw: bytes, silent: bool = False) -> bytes:
        """``silent`` is WASAPI's "this packet is silence" flag: the
        bytes may be garbage, the frame count is still real time."""
        raw = self._rest + raw
        cut = len(raw) - len(raw) % self._frame
        raw, self._rest = raw[:cut], raw[cut:]
        if not raw:
            return b""
        if silent:
            mono = np.zeros(len(raw) // self._frame, dtype=np.float32)
        else:
            mono = _decode(raw, self._channels, self._kind)
        out = self._resample(self._lowpass(mono))
        if self._out_kind == "s16":
            return (np.clip(out, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        return out.astype("<f4", copy=False).tobytes()

    def _lowpass(self, x: np.ndarray) -> np.ndarray:
        n = self._smooth
        if not n:
            return x
        padded = np.concatenate((self._tail, x))
        self._tail = padded[len(padded) - (n - 1):]
        sums = np.cumsum(np.concatenate(([0.0], padded.astype(np.float64))))
        return ((sums[n:] - sums[:-n]) / n).astype(np.float32)

    def _resample(self, x: np.ndarray) -> np.ndarray:
        if self._step == 1.0 or not len(x):
            return x
        if self._last is None:
            self._last = float(x[0])
        buf = np.concatenate(([self._last], x))
        top = len(buf) - 1
        if self._pos > top:
            count = 0
        else:
            count = int((top - self._pos) / self._step) + 1
        t = self._pos + self._step * np.arange(count)
        out = np.interp(t, np.arange(len(buf)), buf).astype(np.float32)
        self._pos = self._pos + count * self._step - top
        self._last = float(buf[-1])
        return out


# ---------- the parent's side (portable) ----------

def command(*args: str) -> list[str]:
    """The command that runs this module as a child: this exe when
    frozen, else this python on the tide package."""
    if getattr(sys, "frozen", False):
        return [sys.executable, FLAG, *args]
    return [sys.executable, "-m", "tide", FLAG, *args]


def loopback_command(rate: int, kind: str, *, pid: int | None = None,
                     device: str | None = None) -> list[str]:
    args = ["loopback", "--rate", str(rate), "--format", kind,
            "--parent", str(os.getpid())]
    if pid is not None:
        args += ["--pid", str(pid)]
    else:
        args += ["--device", device or "default"]
    return command(*args)


def mic_command(rate: int, kind: str) -> list[str]:
    return command("mic", "--rate", str(rate), "--format", kind,
                   "--parent", str(os.getpid()))


def windows_build() -> int:
    """The running Windows build number, 0 anywhere else."""
    try:
        return int(sys.getwindowsversion().build)
    except (AttributeError, ValueError):
        return 0


def process_loopback_supported() -> bool:
    return windows_build() >= PROCESS_LOOPBACK_MIN_BUILD


def list_outputs(timeout: float = 4.0, *, run=None) -> list[tuple[str, str]]:
    """[(device id, name), ...] of the active output devices, asked of a
    child so the COM calls stay out of tide's own process."""
    import subprocess
    run = run or subprocess.run
    try:
        out = run(command("list"), capture_output=True, timeout=timeout,
                  stdin=subprocess.DEVNULL)
        rows = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
    except Exception:
        return []
    result = []
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, list) and len(row) == 2
                and all(isinstance(v, str) and v for v in row)):
            result.append((row[0], row[1]))
    return result


def parse_args(argv: list[str]) -> dict | None:
    """The child's arguments as a dict, or None when they make no sense."""
    if not argv or argv[0] not in ("loopback", "mic", "list"):
        return None
    opts = {"mode": argv[0], "rate": 44100, "format": "f32",
            "pid": None, "device": None, "parent": None}
    rest = argv[1:]
    if len(rest) % 2:
        return None
    for key, value in zip(rest[::2], rest[1::2]):
        if key in ("--rate", "--pid", "--parent"):
            try:
                opts[key[2:]] = int(value)
            except ValueError:
                return None
        elif key == "--format" and value in ("f32", "s16"):
            opts["format"] = value
        elif key == "--device":
            opts["device"] = value
        else:
            return None
    if not 8000 <= opts["rate"] <= 192000:
        return None
    return opts


# ---- windows only ----------------------------------------------------
#
# Hand-rolled COM through ctypes: no extra package to bundle, and the
# calls are few. Every interface is used through its vtable by index; the
# indexes below come from mmdeviceapi.h and audioclient.h.

_CLSCTX_ALL = 23
_E_NOINTERFACE = -2147467262          # 0x80004002
_STREAM_LOOPBACK = 0x00020000
_STREAM_EVENTS = 0x00040000
_STREAM_AUTOCONVERT = 0x80000000
_STREAM_SRC_QUALITY = 0x08000000
_BUFFER_SILENT = 0x2
_BUFFER_HNS = 2_000_000               # 200 ms, in 100 ns units
_WAIT_MS = 20
_VT_LPWSTR = 31
_VT_BLOB = 65

_IID_IUNKNOWN = "00000000-0000-0000-C000-000000000046"
_IID_AGILE = "94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"
_CLSID_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
_IID_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
_IID_AUDIO_CLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
_IID_CAPTURE_CLIENT = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
_IID_ACTIVATE_HANDLER = "41D949AB-9862-444A-80F6-C261334DA5EB"
_PKEY_FRIENDLY_NAME = ("A45C254E-DF1C-4EFD-8020-67D146A850E0", 14)
_PROCESS_LOOPBACK_PATH = "VAD\\Process_Loopback"


def _guid_bytes(text: str) -> bytes:
    return uuid.UUID(text).bytes_le


class _Failed(Exception):
    """A WASAPI call said no. ``died`` marks a stream that was running."""


_win_cache: tuple | None = None


def _win():
    """ctypes, the dlls and the few struct types, built once on first
    use (ctypes checks arguments by class identity, so the struct types
    must not be made twice)."""
    global _win_cache
    if _win_cache is None:
        _win_cache = _win_build()
    return _win_cache


def _win_build():
    import ctypes
    from ctypes import POINTER, Structure, c_long, c_ubyte, c_uint32, c_ushort, c_void_p, c_wchar_p

    class GUID(Structure):
        _fields_ = [("b", c_ubyte * 16)]

    class PROPVARIANT(Structure):
        # vt, three reserved words, then a 16-byte union. a/b cover the
        # two shapes used here: an LPWSTR in a, or a BLOB (size in a's
        # low half, pointer in b).
        _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort),
                    ("r3", c_ushort), ("a", c_void_p), ("b", c_void_p)]

    class PROPERTYKEY(Structure):
        _fields_ = [("fmtid", GUID), ("pid", c_uint32)]

    ole32 = ctypes.windll.ole32
    kernel32 = ctypes.windll.kernel32
    ole32.CoInitializeEx.argtypes = [c_void_p, c_uint32]
    ole32.CoInitializeEx.restype = c_long
    ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint32,
                                       POINTER(GUID), POINTER(c_void_p)]
    ole32.CoCreateInstance.restype = c_long
    ole32.CoTaskMemFree.argtypes = [c_void_p]
    ole32.CoTaskMemFree.restype = None
    ole32.PropVariantClear.argtypes = [POINTER(PROPVARIANT)]
    ole32.PropVariantClear.restype = c_long
    kernel32.CreateEventW.argtypes = [c_void_p, c_uint32, c_uint32, c_wchar_p]
    kernel32.CreateEventW.restype = c_void_p
    kernel32.WaitForSingleObject.argtypes = [c_void_p, c_uint32]
    kernel32.WaitForSingleObject.restype = c_uint32
    kernel32.OpenProcess.argtypes = [c_uint32, c_uint32, c_uint32]
    kernel32.OpenProcess.restype = c_void_p
    kernel32.GetStdHandle.argtypes = [c_uint32]
    kernel32.GetStdHandle.restype = c_void_p

    def guid(text: str) -> GUID:
        return GUID.from_buffer_copy(_guid_bytes(text))

    return ctypes, ole32, kernel32, GUID, PROPVARIANT, PROPERTYKEY, guid


class _Com:
    """One COM interface pointer, called by vtable index."""

    def __init__(self, ptr) -> None:
        import ctypes
        self.ptr = ptr if isinstance(ptr, ctypes.c_void_p) else ctypes.c_void_p(ptr)
        if not self.ptr.value:
            raise _Failed("null interface")

    def call(self, index: int, argtypes: tuple, *args, check: bool = True) -> int:
        import ctypes
        vtable = ctypes.cast(self.ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
        hr = proto(vtable[index])(self.ptr, *args)
        if check and hr < 0:
            raise _Failed(f"call {index} failed: 0x{hr & 0xFFFFFFFF:08X}")
        return hr

    def query(self, iid) -> "_Com":
        import ctypes
        out = ctypes.c_void_p()
        self.call(0, (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                  ctypes.byref(iid), ctypes.byref(out))
        return _Com(out)

    def release(self) -> None:
        try:
            self.call(2, (), check=False)
        except Exception:
            pass


def _enumerator() -> _Com:
    ctypes, ole32, _k, _G, _PV, _PK, guid = _win()
    out = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(guid(_CLSID_ENUMERATOR)), None, _CLSCTX_ALL,
                                ctypes.byref(guid(_IID_ENUMERATOR)), ctypes.byref(out))
    if hr < 0:
        raise _Failed(f"no audio device enumerator: 0x{hr & 0xFFFFFFFF:08X}")
    return _Com(out)


def _device_id(device: _Com) -> str:
    ctypes, ole32, *_ = _win()
    out = ctypes.c_void_p()
    device.call(5, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(out))    # GetId
    try:
        return ctypes.wstring_at(out.value)
    finally:
        ole32.CoTaskMemFree(out)


def _device_name(device: _Com) -> str:
    ctypes, ole32, _k, _G, PROPVARIANT, PROPERTYKEY, guid = _win()
    store_ptr = ctypes.c_void_p()
    device.call(4, (ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)),       # OpenPropertyStore
                0, ctypes.byref(store_ptr))
    store = _Com(store_ptr)
    try:
        key = PROPERTYKEY(guid(_PKEY_FRIENDLY_NAME[0]), _PKEY_FRIENDLY_NAME[1])
        value = PROPVARIANT()
        store.call(5, (ctypes.c_void_p, ctypes.POINTER(PROPVARIANT)),        # GetValue
                   ctypes.byref(key), ctypes.byref(value))
        try:
            if value.vt == _VT_LPWSTR and value.a:
                return ctypes.wstring_at(value.a)
            return ""
        finally:
            ole32.PropVariantClear(ctypes.byref(value))
    finally:
        store.release()


def _default_device(enumerator: _Com, capture: bool) -> _Com:
    import ctypes
    out = ctypes.c_void_p()
    enumerator.call(4, (ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)),
                    1 if capture else 0, 0, ctypes.byref(out))   # GetDefaultAudioEndpoint
    return _Com(out)


def _device_by_id(enumerator: _Com, device_id: str) -> _Com:
    import ctypes
    out = ctypes.c_void_p()
    enumerator.call(5, (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)),  # GetDevice
                    device_id, ctypes.byref(out))
    return _Com(out)


def _list_outputs() -> list[list[str]]:
    import ctypes
    enumerator = _enumerator()
    coll_ptr = ctypes.c_void_p()
    enumerator.call(3, (ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)),
                    0, 1, ctypes.byref(coll_ptr))                 # EnumAudioEndpoints(render, active)
    coll = _Com(coll_ptr)
    count = ctypes.c_uint32()
    coll.call(3, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(count))
    rows = []
    for i in range(count.value):
        dev_ptr = ctypes.c_void_p()
        coll.call(4, (ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)), i, ctypes.byref(dev_ptr))
        device = _Com(dev_ptr)
        try:
            ident = _device_id(device)
            try:
                name = _device_name(device)
            except Exception:
                name = ""
            rows.append([ident, name or ident])
        finally:
            device.release()
    coll.release()
    enumerator.release()
    return rows


def _activate_on_device(device: _Com) -> _Com:
    ctypes, _o, _k, _G, _PV, _PK, guid = _win()
    out = ctypes.c_void_p()
    device.call(3, (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,        # Activate
                    ctypes.POINTER(ctypes.c_void_p)),
                ctypes.byref(guid(_IID_AUDIO_CLIENT)), _CLSCTX_ALL, None, ctypes.byref(out))
    return _Com(out)


_keep_alive: list = []     # completion handlers COM may still hold a pointer to


def _completion_handler():
    """A COM object for ActivateAudioInterfaceAsync to call back: the
    three IUnknown methods and ActivateCompleted. It also answers to
    IAgileObject, which the call insists on. Lives until the process
    exits, so the reference counts are make-believe."""
    import threading
    ctypes, _o, _k, GUID, *_ = _win()
    c_void_p, c_long, c_ulong = ctypes.c_void_p, ctypes.c_long, ctypes.c_ulong
    known = {_guid_bytes(_IID_IUNKNOWN), _guid_bytes(_IID_AGILE),
             _guid_bytes(_IID_ACTIVATE_HANDLER)}
    done = threading.Event()

    QI = ctypes.WINFUNCTYPE(c_long, c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(c_void_p))
    REF = ctypes.WINFUNCTYPE(c_ulong, c_void_p)
    DONE = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p)

    def query(this, riid, out):
        if bytes(riid.contents.b) in known:
            out[0] = this
            return 0
        out[0] = None
        return _E_NOINTERFACE

    def completed(_this, _operation):
        done.set()
        return 0

    class Vtable(ctypes.Structure):
        _fields_ = [("qi", QI), ("add", REF), ("rel", REF), ("done", DONE)]

    class Object(ctypes.Structure):
        _fields_ = [("vtable", ctypes.POINTER(Vtable))]

    thunks = (QI(query), REF(lambda _this: 2), REF(lambda _this: 1), DONE(completed))
    vtable = Vtable(*thunks)
    obj = Object(ctypes.pointer(vtable))
    _keep_alive.append((thunks, vtable, obj))
    return obj, done


def _activate_async(path: str, params=None, timeout: float = 5.0) -> _Com:
    """ActivateAudioInterfaceAsync, waited on. ``params`` is the
    PROPVARIANT that asks for process loopback (None for a plain device)."""
    ctypes, _o, _k, GUID, PROPVARIANT, _PK, guid = _win()
    c_void_p, c_long = ctypes.c_void_p, ctypes.c_long
    fn = ctypes.windll.mmdevapi.ActivateAudioInterfaceAsync
    fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT),
                   c_void_p, ctypes.POINTER(c_void_p)]
    fn.restype = c_long
    handler, done = _completion_handler()
    op_ptr = c_void_p()
    hr = fn(path, ctypes.byref(guid(_IID_AUDIO_CLIENT)),
            ctypes.byref(params) if params is not None else None,
            ctypes.addressof(handler), ctypes.byref(op_ptr))
    if hr < 0:
        raise _Failed(f"activate failed: 0x{hr & 0xFFFFFFFF:08X}")
    if not done.wait(timeout):
        raise _Failed("activate never finished")
    operation = _Com(op_ptr)
    result = c_long()
    unknown = c_void_p()
    operation.call(3, (ctypes.POINTER(c_long), ctypes.POINTER(c_void_p)),   # GetActivateResult
                   ctypes.byref(result), ctypes.byref(unknown))
    operation.release()
    if result.value < 0:
        raise _Failed(f"activate result: 0x{result.value & 0xFFFFFFFF:08X}")
    activated = _Com(unknown)
    try:
        return activated.query(guid(_IID_AUDIO_CLIENT))
    finally:
        activated.release()


def _activate_process_loopback(pid: int) -> _Com:
    ctypes, _o, _k, _G, PROPVARIANT, *_ = _win()
    # AUDIOCLIENT_ACTIVATION_PARAMS: type 1 (process loopback), the
    # target pid, mode 0 (that process and everything it started)
    raw = struct.pack("<III", 1, pid, 0)
    blob = ctypes.create_string_buffer(raw, len(raw))
    _keep_alive.append(blob)
    params = PROPVARIANT()
    params.vt = _VT_BLOB
    params.a = len(raw)
    params.b = ctypes.addressof(blob)
    return _activate_async(_PROCESS_LOOPBACK_PATH, params)


class _Stream:
    """An initialised, started capture stream and its converter."""

    def __init__(self, client: _Com, loopback: bool, out_rate: int, out_kind: str,
                 own_format: bool) -> None:
        ctypes, ole32, kernel32, *_rest, guid = _win()
        c_void_p, c_uint32 = ctypes.c_void_p, ctypes.c_uint32
        self._ctypes = ctypes
        self._kernel32 = kernel32
        self.client = client
        flags = _STREAM_EVENTS | (_STREAM_LOOPBACK if loopback else 0)
        init_types = (c_uint32, c_uint32, ctypes.c_longlong, ctypes.c_longlong, c_void_p, c_void_p)
        if own_format:
            # a process loopback client has no mix format of its own: say
            # what we want and let Windows convert. Float at our rate
            # first, last the format Microsoft's own sample asks for.
            convert = _STREAM_AUTOCONVERT | _STREAM_SRC_QUALITY
            last: Exception | None = None
            for kind, rate, extensible, extra in (
                    ("f32", out_rate, True, convert),
                    ("f32", out_rate, False, convert),
                    ("s16", 44100, False, convert),
                    ("s16", 44100, False, 0)):
                raw = wave_format(rate, 2, kind, extensible)
                buf = ctypes.create_string_buffer(raw, len(raw))
                try:
                    client.call(3, init_types, 0, flags | extra,
                                _BUFFER_HNS, 0, ctypes.addressof(buf), None)
                except _Failed as exc:
                    last = exc
                    continue
                last = None
                break
            if last is not None:
                raise last
        else:
            fmt = c_void_p()
            client.call(8, (ctypes.POINTER(c_void_p),), ctypes.byref(fmt))   # GetMixFormat
            try:
                head = ctypes.string_at(fmt.value, 18)
                raw = ctypes.string_at(fmt.value, 18 + struct.unpack_from("<H", head, 16)[0])
                client.call(3, init_types, 0, flags, _BUFFER_HNS, 0, fmt, None)
            finally:
                ole32.CoTaskMemFree(fmt)
        src_rate, channels, kind = parse_wave_format(raw)
        self.converter = Converter(src_rate, channels, kind, out_rate, out_kind)
        self.event = kernel32.CreateEventW(None, 0, 0, None)
        client.call(13, (c_void_p,), self.event)                             # SetEventHandle
        cap = c_void_p()
        client.call(14, (c_void_p, ctypes.POINTER(c_void_p)),                # GetService
                    ctypes.byref(guid(_IID_CAPTURE_CLIENT)), ctypes.byref(cap))
        self.capture = _Com(cap)
        client.call(10, ())                                                  # Start

    def wait(self) -> None:
        self._kernel32.WaitForSingleObject(self.event, _WAIT_MS)

    def drain(self) -> bytes:
        """Everything waiting right now, converted. Raises _Failed when
        the device is gone."""
        ctypes = self._ctypes
        c_void_p, c_uint32 = ctypes.c_void_p, ctypes.c_uint32
        out = bytearray()
        size = c_uint32()
        while True:
            self.capture.call(5, (ctypes.POINTER(c_uint32),), ctypes.byref(size))   # GetNextPacketSize
            if not size.value:
                return bytes(out)
            data = c_void_p()
            frames = c_uint32()
            flags = c_uint32()
            self.capture.call(3, (ctypes.POINTER(c_void_p), ctypes.POINTER(c_uint32),   # GetBuffer
                                  ctypes.POINTER(c_uint32), c_void_p, c_void_p),
                              ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags),
                              None, None)
            try:
                count = frames.value * self.converter.frame_bytes
                silent = bool(flags.value & _BUFFER_SILENT) or not data.value
                raw = bytes(count) if silent else ctypes.string_at(data.value, count)
                out += self.converter.feed(raw, silent)
            finally:
                self.capture.call(4, (c_uint32,), frames.value)             # ReleaseBuffer


def _binary_stdout():
    """stdout as a raw binary stream. A windowed exe can come up with
    ``sys.stdout`` unset even when the parent handed it a pipe, so fall
    back to the handle itself."""
    stream = getattr(sys, "__stdout__", None) or sys.stdout
    if stream is not None and hasattr(stream, "buffer"):
        try:
            stream.flush()
            if sys.platform == "win32":
                import msvcrt
                msvcrt.setmode(stream.fileno(), os.O_BINARY)
            return stream.buffer
        except (OSError, ValueError):
            pass
    import msvcrt
    _ctypes, _o, kernel32, *_ = _win()
    handle = kernel32.GetStdHandle(0xFFFFFFF5)      # STD_OUTPUT_HANDLE
    if not handle or handle == 0xFFFFFFFFFFFFFFFF:
        raise OSError("no stdout to write audio to")
    return os.fdopen(msvcrt.open_osfhandle(handle, 0), "wb", buffering=0)


def _note(text: str) -> None:
    """A line for the log. Never print(): with no stderr, print falls
    back to stdout, and stdout here is the audio."""
    err = sys.stderr
    if err is None:
        return
    try:
        err.write(f"capture: {text}\n")
        err.flush()
    except (OSError, ValueError):
        pass


def _parent_gone(handle) -> bool:
    if not handle:
        return False
    _c, _o, kernel32, *_ = _win()
    return kernel32.WaitForSingleObject(handle, 0) == 0


def _run(opts: dict) -> int:
    import time
    ctypes, ole32, kernel32, *_ = _win()
    ole32.CoInitializeEx(None, 0)       # multithreaded apartment
    if opts["mode"] == "list":
        rows = _list_outputs()
        out = _binary_stdout()
        out.write(json.dumps(rows).encode("utf-8") + b"\n")
        out.flush()
        return EXIT_OK

    out = _binary_stdout()
    parent = None
    if opts["parent"]:
        parent = kernel32.OpenProcess(0x00100000, 0, opts["parent"])    # SYNCHRONIZE
    follow_default = None       # the enumerator, when the default device is what we track
    current_id = ""
    try:
        if opts["mode"] == "mic":
            enumerator = _enumerator()
            stream = _Stream(_activate_on_device(_default_device(enumerator, capture=True)),
                             False, opts["rate"], opts["format"], own_format=False)
        elif opts["pid"] is not None:
            stream = _Stream(_activate_process_loopback(opts["pid"]),
                             True, opts["rate"], opts["format"], own_format=True)
        else:
            enumerator = _enumerator()
            wanted = opts["device"] or "default"
            if wanted == "default":
                device = _default_device(enumerator, capture=False)
                follow_default = enumerator
                current_id = _device_id(device)
            else:
                device = _device_by_id(enumerator, wanted)
            stream = _Stream(_activate_on_device(device), True,
                             opts["rate"], opts["format"], own_format=False)
    except Exception as exc:
        _note(f"couldn't open: {exc}")
        return EXIT_OPEN_FAILED

    next_check = time.monotonic() + 2.0
    try:
        while True:
            stream.wait()
            if _parent_gone(parent):
                return EXIT_OK
            data = stream.drain()
            if data:
                out.write(data)
                out.flush()
            if follow_default is not None and time.monotonic() >= next_check:
                next_check = time.monotonic() + 2.0
                # the user switched speakers: this stream now records a
                # device nothing plays on. End it; the parent starts a new one.
                if _device_id(_default_device(follow_default, capture=False)) != current_id:
                    return EXIT_STREAM_DIED
    except _Failed as exc:
        _note(f"stream ended: {exc}")
        return EXIT_STREAM_DIED
    except OSError:
        return EXIT_OK                  # the parent closed the pipe


def child_main(argv: list[str]) -> int:
    opts = parse_args(argv)
    if opts is None:
        return EXIT_USAGE
    if sys.platform != "win32":
        _note("windows only (linux uses parec)")
        return EXIT_OPEN_FAILED
    try:
        return _run(opts)
    except Exception as exc:  # noqa: BLE001 - the parent only needs the exit code
        _note(repr(exc))
        return EXIT_OPEN_FAILED
