"""Exercise the Windows binding against a fake COM object, on any platform."""

import ctypes
import sys
from contextlib import contextmanager

import pytest

from micmute import coreaudio
from micmute.backends import BackendError, WindowsBackend


class FakeEndpoint:
    """A COM object whose vtable only fills in GetMute and SetMute."""

    def __init__(self, hresult=0):
        self.muted = 0

        def set_mute(this, muted, context):
            self.muted = muted
            return hresult

        def get_mute(this, out):
            out[0] = self.muted
            return hresult

        set_type = coreaudio._functype(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p
        )
        get_type = coreaudio._functype(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        )
        self._callbacks = (set_type(set_mute), get_type(get_mute))
        self._vtable = (ctypes.c_void_p * 18)()
        self._vtable[14] = ctypes.cast(self._callbacks[0], ctypes.c_void_p).value
        self._vtable[15] = ctypes.cast(self._callbacks[1], ctypes.c_void_p).value
        self._object = ctypes.pointer(ctypes.cast(self._vtable, ctypes.c_void_p))
        self.pointer = ctypes.cast(self._object, ctypes.c_void_p)

    @contextmanager
    def open(self):
        yield coreaudio.EndpointVolume(self.pointer)


def test_mute_round_trip_through_the_vtable():
    fake = FakeEndpoint()
    backend = WindowsBackend(fake.open)
    assert backend.is_muted() is False
    backend.set_muted(True)
    assert fake.muted == 1 and backend.is_muted() is True
    backend.set_muted(False)
    assert fake.muted == 0 and backend.is_muted() is False


def test_failed_hresult_becomes_a_backend_error():
    backend = WindowsBackend(FakeEndpoint(hresult=-2147467259).open)  # E_FAIL
    with pytest.raises(BackendError, match="0x80004005"):
        backend.is_muted()


def test_missing_microphone_has_a_clear_message():
    with pytest.raises(OSError, match="no default microphone"):
        coreaudio._check(coreaudio.E_NOTFOUND - (1 << 32), "open")


def test_guid_uses_the_windows_memory_layout():
    guid = coreaudio.GUID.parse("00112233-4455-6677-8899-AABBCCDDEEFF")
    assert bytes(guid.raw).hex() == "33221100554477668899aabbccddeeff"


@pytest.mark.skipif(sys.platform == "win32", reason="Core Audio exists on Windows")
def test_real_endpoint_is_refused_off_windows():
    with pytest.raises(BackendError, match="only available on Windows"):
        WindowsBackend().is_muted()
