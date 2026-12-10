"""Capture the selected Windows application's audio through WASAPI.

Adapted from rsamf/wow-fishing-forever at b1b88a35c9d2446806e1c8e2bbce3db85844f1c2:
https://github.com/rsamf/wow-fishing-forever/blob/b1b88a35c9d2446806e1c8e2bbce3db85844f1c2/src/wowfish/audio/_wasapi.py
"""

# MIT License
#
# Copyright (c) 2019-2026 Richard Franklin
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import POINTER, Structure, Union, byref, c_ubyte, c_uint16, c_uint32, c_ulong, c_void_p

from ctypes import wintypes

import numpy as np

# -- layouts (audioclientactivationparams.h, mmreg.h, propidl.h) ----------------------------------

AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0
VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"

AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
MINIMUM_BUILD = 20348
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
VT_BLOB = 65
WAVE_FORMAT_PCM = 1
CAPTURE_RATE = 44100  # the Microsoft ApplicationLoopback sample's format; known to be accepted
CAPTURE_CHANNELS = 2
CAPTURE_BITS = 16
S_OK = 0
E_NOINTERFACE = 0x80004002
RPC_E_CHANGED_MODE = 0x80010106


class GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_ubyte * 8),
    ]

    @classmethod
    def from_text(cls, text: str) -> GUID:
        parts = text.strip("{}").split("-")
        g = cls()
        g.Data1 = int(parts[0], 16)
        g.Data2 = int(parts[1], 16)
        g.Data3 = int(parts[2], 16)
        tail = bytes.fromhex(parts[3] + parts[4])
        g.Data4 = (c_ubyte * 8)(*tail)
        return g

    def __eq__(self, other: object) -> bool:
        return isinstance(other, GUID) and bytes(self) == bytes(other)

    __hash__ = None  # type: ignore[assignment]


IID_IUnknown = GUID.from_text("00000000-0000-0000-C000-000000000046")
IID_IAgileObject = GUID.from_text("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")
IID_IAudioClient = GUID.from_text("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_IAudioCaptureClient = GUID.from_text("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
IID_IActivateAudioInterfaceCompletionHandler = GUID.from_text(
    "41D949AB-9862-444A-80F6-C261334DA5EB"
)


class AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(Structure):
    _fields_ = [("TargetProcessId", c_uint32), ("ProcessLoopbackMode", c_uint32)]


class _ActivationUnion(Union):
    _fields_ = [("ProcessLoopbackParams", AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS)]


class AUDIOCLIENT_ACTIVATION_PARAMS(Structure):
    _anonymous_ = ("u",)
    _fields_ = [("ActivationType", c_uint32), ("u", _ActivationUnion)]


class BLOB(Structure):
    _fields_ = [("cbSize", c_ulong), ("pBlobData", c_void_p)]


class _PropVariantUnion(Union):
    _fields_ = [("blob", BLOB), ("pad", c_ubyte * 16)]


class PROPVARIANT(Structure):
    _fields_ = [
        ("vt", c_uint16),
        ("wReserved1", c_uint16),
        ("wReserved2", c_uint16),
        ("wReserved3", c_uint16),
        ("u", _PropVariantUnion),
    ]


class WAVEFORMATEX(Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", c_uint16),
        ("nChannels", c_uint16),
        ("nSamplesPerSec", c_uint32),
        ("nAvgBytesPerSec", c_uint32),
        ("nBlockAlign", c_uint16),
        ("wBitsPerSample", c_uint16),
        ("cbSize", c_uint16),
    ]


def activation_params(pid: int) -> AUDIOCLIENT_ACTIVATION_PARAMS:
    p = AUDIOCLIENT_ACTIVATION_PARAMS()
    p.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
    p.ProcessLoopbackParams.TargetProcessId = pid
    p.ProcessLoopbackParams.ProcessLoopbackMode = PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE
    return p


def capture_format() -> WAVEFORMATEX:
    f = WAVEFORMATEX()
    f.wFormatTag = WAVE_FORMAT_PCM
    f.nChannels = CAPTURE_CHANNELS
    f.nSamplesPerSec = CAPTURE_RATE
    f.wBitsPerSample = CAPTURE_BITS
    f.nBlockAlign = CAPTURE_CHANNELS * CAPTURE_BITS // 8
    f.nAvgBytesPerSec = CAPTURE_RATE * f.nBlockAlign
    f.cbSize = 0
    return f


class ProcessLoopbackSource:
    """Collect fixed-size blocks of mono float samples from the selected process."""

    def __init__(self, pid: int, backend=None) -> None:
        self._backend = backend if backend is not None else _ComLoopback(pid)
        self._pending = np.empty(0, dtype=np.float32)

    def __enter__(self) -> ProcessLoopbackSource:
        try:
            self._backend.open()
        except BaseException:
            self._backend.close()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self._backend.close()

    def discard_pending(self) -> None:
        """Drop queued samples without waiting for any new audio."""
        self._pending = np.empty(0, dtype=np.float32)
        deadline = time.monotonic() + 0.25
        while self._backend.read_packet(wait=False) is not None:
            if time.monotonic() >= deadline:
                raise RuntimeError("The recorder could not clear previous cast audio")

    def record(self, numframes: int) -> np.ndarray:
        deadline = time.monotonic() + numframes / CAPTURE_RATE
        while len(self._pending) < numframes:
            packet = self._backend.read_packet()
            if packet:
                stereo = np.frombuffer(packet, dtype="<i2").reshape(-1, CAPTURE_CHANNELS)
                mono = stereo.mean(axis=1, dtype=np.float32) / 32768.0
                self._pending = np.concatenate((self._pending, mono))
            elif time.monotonic() >= deadline:
                # A process with no render packets is silent. The parent still
                # enforces a deadline if the driver call itself blocks.
                self._pending = np.pad(self._pending, (0, numframes - len(self._pending)))
        output, self._pending = self._pending[:numframes], self._pending[numframes:]
        return output


# -- COM, Windows only ----------------------------------------------------------------------------


def _check(hr: int, what: str) -> None:
    if hr < 0:
        raise RuntimeError(f"{what} failed (HRESULT 0x{hr & 0xFFFFFFFF:08X})")


def _method(obj: int, index: int, restype: object, *argtypes: object):  # type: ignore[no-untyped-def]
    """The `index`-th virtual method of the COM interface pointer `obj`."""
    vtable = ctypes.cast(ctypes.c_void_p(obj), POINTER(POINTER(c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)  # type: ignore[attr-defined]
    return proto(vtable[index])


class _ComLoopback:
    """Owns the activation handler, IAudioClient and IAudioCaptureClient for one process."""

    def __init__(self, pid: int) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WASAPI process loopback is Windows-only")
        if sys.getwindowsversion().build < MINIMUM_BUILD:
            raise RuntimeError(f"WoW-only audio requires Windows build {MINIMUM_BUILD} or newer")
        self.pid = pid
        self._initialized_com = False
        self._started = False
        self._client = 0
        self._capture = 0
        self._event = None
        self._keepalive: list[object] = []

    # The completion handler is a COM object built by hand: a struct whose first member points at
    # a vtable of four callbacks (IUnknown's three, then ActivateCompleted).
    def _make_handler(self, done: threading.Event):  # type: ignore[no-untyped-def]
        QI = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, POINTER(GUID), POINTER(c_void_p))  # type: ignore[attr-defined]
        REF = ctypes.WINFUNCTYPE(wintypes.ULONG, c_void_p)  # type: ignore[attr-defined]
        DONE = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, c_void_p)  # type: ignore[attr-defined]

        class VTable(Structure):
            _fields_ = [
                ("QueryInterface", QI),
                ("AddRef", REF),
                ("Release", REF),
                ("ActivateCompleted", DONE),
            ]

        class Handler(Structure):
            _fields_ = [("lpVtbl", POINTER(VTable))]

        accepted = (IID_IUnknown, IID_IAgileObject, IID_IActivateAudioInterfaceCompletionHandler)

        def query_interface(this: int, riid, ppv) -> int:  # type: ignore[no-untyped-def]
            if any(riid[0] == iid for iid in accepted):
                ppv[0] = this
                return S_OK
            ppv[0] = None
            return ctypes.c_int32(E_NOINTERFACE).value

        def activate_completed(this: int, op: int) -> int:
            done.set()
            return S_OK

        vtable = VTable(
            QI(query_interface), REF(lambda this: 1), REF(lambda this: 1), DONE(activate_completed)
        )
        handler = Handler(ctypes.pointer(vtable))
        self._keepalive += [vtable, handler, query_interface, activate_completed]
        return handler

    def open(self) -> None:
        ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
        mmdevapi = ctypes.windll.Mmdevapi  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        ole32.CoInitializeEx.restype = ctypes.HRESULT
        hr = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        if (hr & 0xFFFFFFFF) != RPC_E_CHANGED_MODE:
            _check(hr, "CoInitializeEx")
            self._initialized_com = True

        params = activation_params(self.pid)
        prop = PROPVARIANT()
        prop.vt = VT_BLOB
        prop.u.blob.cbSize = ctypes.sizeof(params)
        prop.u.blob.pBlobData = ctypes.cast(byref(params), c_void_p)
        done = threading.Event()
        handler = self._make_handler(done)
        op = c_void_p()
        mmdevapi.ActivateAudioInterfaceAsync.argtypes = (
            wintypes.LPCWSTR, POINTER(GUID), POINTER(PROPVARIANT), c_void_p, POINTER(c_void_p)
        )
        mmdevapi.ActivateAudioInterfaceAsync.restype = ctypes.HRESULT
        _check(
            mmdevapi.ActivateAudioInterfaceAsync(
                VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
                byref(IID_IAudioClient),
                byref(prop),
                byref(handler),
                byref(op),
            ),
            "Opening the selected application's audio stream",
        )
        try:
            if not done.wait(5.0):
                # The child reports the error and exits. Keep the activation
                # callback alive until the process exits.
                raise RuntimeError("Windows did not finish opening the application's audio stream")
            result_hr = ctypes.HRESULT()
            unknown = c_void_p()
            _check(
                _method(op.value, 3, ctypes.HRESULT, POINTER(ctypes.HRESULT), POINTER(c_void_p))(
                    op.value, byref(result_hr), byref(unknown)
                ),
                "GetActivateResult",
            )
            _check(result_hr.value, "Activating the application's audio stream")
            self._client = unknown.value or 0
            if not self._client:
                raise RuntimeError("Windows returned an empty audio client")
        finally:
            _method(op.value, 2, c_ulong)(op.value)

        fmt = capture_format()
        _check(
            _method(
                self._client,
                3,
                ctypes.HRESULT,
                c_uint32,
                c_uint32,
                ctypes.c_int64,
                ctypes.c_int64,
                POINTER(WAVEFORMATEX),
                c_void_p,
            )(
                self._client,
                AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
                0,
                0,
                byref(fmt),
                None,
            ),
            "IAudioClient::Initialize",
        )
        kernel32.CreateEventW.argtypes = (c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        self._event = kernel32.CreateEventW(None, False, False, None)
        if not self._event:
            raise RuntimeError("Windows could not create the audio capture event")
        _check(
            _method(self._client, 13, ctypes.HRESULT, c_void_p)(self._client, self._event),
            "IAudioClient::SetEventHandle",
        )
        capture = c_void_p()
        _check(
            _method(self._client, 14, ctypes.HRESULT, POINTER(GUID), POINTER(c_void_p))(
                self._client, byref(IID_IAudioCaptureClient), byref(capture)
            ),
            "IAudioClient::GetService(IAudioCaptureClient)",
        )
        self._capture = capture.value or 0
        _check(_method(self._client, 10, ctypes.HRESULT)(self._client), "IAudioClient::Start")
        self._started = True

    def read_packet(self, *, wait: bool = True) -> bytes | None:
        """One capture packet as raw 44100 Hz stereo int16 bytes, or None when nothing arrived."""
        frames = c_uint32()
        next_packet_size = _method(self._capture, 5, ctypes.HRESULT, POINTER(c_uint32))
        _check(next_packet_size(self._capture, byref(frames)), "IAudioCaptureClient::GetNextPacketSize")
        if not frames.value:
            if not wait:
                return None
            if ctypes.windll.kernel32.WaitForSingleObject(self._event, 50) == 0xFFFFFFFF:
                raise RuntimeError("Windows could not wait for audio")
            _check(next_packet_size(self._capture, byref(frames)), "IAudioCaptureClient::GetNextPacketSize")
            if not frames.value:
                return None
        data = c_void_p()
        got = c_uint32()
        flags = c_uint32()
        _check(
            _method(
                self._capture,
                3,
                ctypes.HRESULT,
                POINTER(c_void_p),
                POINTER(c_uint32),
                POINTER(c_uint32),
                c_void_p,
                c_void_p,
            )(self._capture, byref(data), byref(got), byref(flags), None, None),
            "IAudioCaptureClient::GetBuffer",
        )
        n_bytes = got.value * CAPTURE_CHANNELS * CAPTURE_BITS // 8
        if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data.value:
            packet = bytes(n_bytes)
        else:
            packet = ctypes.string_at(data.value, n_bytes)
        _check(
            _method(self._capture, 4, ctypes.HRESULT, c_uint32)(self._capture, got.value),
            "IAudioCaptureClient::ReleaseBuffer",
        )
        return packet

    def close(self) -> None:
        if self._started:
            _method(self._client, 11, ctypes.HRESULT)(self._client)  # Stop
            self._started = False
        for ptr in (self._capture, self._client):
            if ptr:
                _method(ptr, 2, c_ulong)(ptr)  # Release
        self._capture = self._client = 0
        if self._event:
            ctypes.windll.kernel32.CloseHandle(self._event)  # type: ignore[attr-defined]
            self._event = None
        if self._initialized_com:
            ctypes.windll.ole32.CoUninitialize()
            self._initialized_com = False
