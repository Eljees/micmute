"""Minimal ctypes binding for the Windows Core Audio mute switch.

Only the three COM calls micmute needs are bound:
``IMMDeviceEnumerator::GetDefaultAudioEndpoint``, ``IMMDevice::Activate`` and
``IAudioEndpointVolume::GetMute`` / ``SetMute``. The module can be imported on
any platform; only ``open_default_microphone`` needs Windows.
"""

from __future__ import annotations

import ctypes
import uuid
from contextlib import contextmanager
from typing import Iterator

# COM methods use stdcall. Off Windows (tests) the C convention stands in.
_functype = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

CLSID_DEVICE_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_DEVICE_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_ENDPOINT_VOLUME = "5CDF2C82-841E-4546-9722-0CF74078229A"

CLSCTX_ALL = 23
DATA_FLOW_CAPTURE = 1
ROLE_CONSOLE = 0

# Positions in each interface's vtable; slots 0-2 belong to IUnknown.
SLOT_RELEASE = 2
SLOT_GET_DEFAULT_ENDPOINT = 4
SLOT_ACTIVATE = 3
SLOT_SET_MUTE = 14
SLOT_GET_MUTE = 15

E_NOTFOUND = 0x80070490
RPC_E_CHANGED_MODE = 0x80010106


class GUID(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]

    @classmethod
    def parse(cls, text: str) -> GUID:
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


def _check(hresult: int, action: str) -> None:
    if hresult >= 0:
        return
    code = hresult & 0xFFFFFFFF
    if code == E_NOTFOUND:
        raise OSError("no default microphone found")
    raise OSError(f"could not {action} (HRESULT 0x{code:08X})")


def call_method(pointer: ctypes.c_void_p, slot: int, argtypes: tuple, *args: object) -> int:
    """Call the COM method at ``slot`` in the object's vtable."""
    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = _functype(ctypes.c_long, ctypes.c_void_p, *argtypes)
    return prototype(vtable[slot])(pointer, *args)


def _release(pointer: ctypes.c_void_p) -> None:
    if pointer:
        call_method(pointer, SLOT_RELEASE, ())


class EndpointVolume:
    """The mute switch of one audio endpoint."""

    def __init__(self, pointer: ctypes.c_void_p) -> None:
        self._pointer = pointer

    def get_mute(self) -> bool:
        muted = ctypes.c_int()
        result = call_method(
            self._pointer, SLOT_GET_MUTE, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(muted)
        )
        _check(result, "read the mute state")
        return bool(muted.value)

    def set_mute(self, muted: bool) -> None:
        result = call_method(
            self._pointer, SLOT_SET_MUTE, (ctypes.c_int, ctypes.c_void_p), int(muted), None
        )
        _check(result, "change the mute state")


@contextmanager
def open_default_microphone() -> Iterator[EndpointVolume]:
    """Yield the default capture endpoint, releasing COM objects afterwards."""
    if not hasattr(ctypes, "WinDLL"):
        raise OSError("Core Audio is only available on Windows")

    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = ()
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = (
        ctypes.POINTER(GUID),
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )
    ole32.CoCreateInstance.restype = ctypes.c_long

    started = ole32.CoInitializeEx(None, 0)
    # A thread already set up with another threading model is still usable.
    if started & 0xFFFFFFFF != RPC_E_CHANGED_MODE:
        _check(started, "initialise COM")

    enumerator, device, volume = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        result = ole32.CoCreateInstance(
            ctypes.byref(GUID.parse(CLSID_DEVICE_ENUMERATOR)),
            None,
            CLSCTX_ALL,
            ctypes.byref(GUID.parse(IID_DEVICE_ENUMERATOR)),
            ctypes.byref(enumerator),
        )
        _check(result, "list audio devices")
        result = call_method(
            enumerator,
            SLOT_GET_DEFAULT_ENDPOINT,
            (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)),
            DATA_FLOW_CAPTURE,
            ROLE_CONSOLE,
            ctypes.byref(device),
        )
        _check(result, "find the default microphone")
        result = call_method(
            device,
            SLOT_ACTIVATE,
            (
                ctypes.POINTER(GUID),
                ctypes.c_ulong,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ),
            ctypes.byref(GUID.parse(IID_ENDPOINT_VOLUME)),
            CLSCTX_ALL,
            None,
            ctypes.byref(volume),
        )
        _check(result, "open the default microphone")
        yield EndpointVolume(volume)
    finally:
        for pointer in (volume, device, enumerator):
            _release(pointer)
        if started >= 0:
            ole32.CoUninitialize()
