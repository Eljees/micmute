import subprocess

import pytest

from micmute import backends
from micmute.backends import (
    BackendError,
    MacBackend,
    PactlBackend,
    WindowsBackend,
    WpctlBackend,
    select_backend,
)


class FakeRunner:
    """Record commands and answer from a table; an exception value is raised."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        answer = self.answers.get(args[0], "")
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeMac:
    """Behave like osascript with an adjustable input volume."""

    def __init__(self, volume):
        self.volume = volume

    def __call__(self, args):
        assert args[:2] == ["osascript", "-e"]
        if args[2].startswith("set volume input volume "):
            self.volume = int(args[2].rsplit(" ", 1)[1])
            return ""
        return f"{self.volume}\n"


def installed(*tools):
    return lambda name: f"/usr/bin/{name}" if name in tools else None


# --- selection -----------------------------------------------------------


def test_linux_prefers_pactl():
    run = FakeRunner({"pactl": "Mute: no\n", "wpctl": "Volume: 0.50\n"})
    assert select_backend("linux", run, installed("pactl", "wpctl")).name == "pactl"


def test_linux_uses_wpctl_when_pactl_is_missing():
    run = FakeRunner({"wpctl": "Volume: 0.50\n"})
    assert select_backend("linux", run, installed("wpctl")).name == "wpctl"


def test_linux_falls_back_when_pactl_cannot_connect():
    run = FakeRunner({"pactl": BackendError("connection refused"), "wpctl": "Volume: 0.50\n"})
    assert select_backend("linux", run, installed("pactl", "wpctl")).name == "wpctl"


def test_linux_without_tools_explains_what_to_install():
    with pytest.raises(BackendError, match="pulseaudio-utils"):
        select_backend("linux", FakeRunner(), installed())


def test_other_platforms():
    assert isinstance(select_backend("darwin"), MacBackend)
    assert isinstance(select_backend("win32"), WindowsBackend)
    with pytest.raises(BackendError, match="unsupported platform: sunos5"):
        select_backend("sunos5")


# --- Linux ---------------------------------------------------------------


@pytest.mark.parametrize("output, muted", [("Mute: yes\n", True), ("Mute: no\n", False)])
def test_pactl_status(output, muted):
    run = FakeRunner({"pactl": output})
    assert PactlBackend(run).is_muted() is muted
    assert run.calls == [["pactl", "get-source-mute", "@DEFAULT_SOURCE@"]]


@pytest.mark.parametrize("muted, flag", [(True, "1"), (False, "0")])
def test_pactl_set(muted, flag):
    run = FakeRunner()
    PactlBackend(run).set_muted(muted)
    assert run.calls == [["pactl", "set-source-mute", "@DEFAULT_SOURCE@", flag]]


@pytest.mark.parametrize(
    "output, muted", [("Volume: 0.45 [MUTED]\n", True), ("Volume: 0.45\n", False)]
)
def test_wpctl_status(output, muted):
    run = FakeRunner({"wpctl": output})
    assert WpctlBackend(run).is_muted() is muted
    assert run.calls == [["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"]]


@pytest.mark.parametrize("muted, flag", [(True, "1"), (False, "0")])
def test_wpctl_set(muted, flag):
    run = FakeRunner()
    WpctlBackend(run).set_muted(muted)
    assert run.calls == [["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", flag]]


@pytest.mark.parametrize("backend_class", [PactlBackend, WpctlBackend])
def test_unrecognised_output_is_an_error_not_a_guess(backend_class):
    run = FakeRunner({backend_class.name: "something new\n"})
    with pytest.raises(BackendError, match="unexpected"):
        backend_class(run).is_muted()


# --- macOS ---------------------------------------------------------------


def test_mac_restores_the_previous_volume(tmp_path):
    mac = FakeMac(volume=42)
    backend = MacBackend(mac, tmp_path / "micmute" / "state.json")
    backend.set_muted(True)
    assert mac.volume == 0 and backend.is_muted()
    backend.set_muted(True)  # muting twice must not forget the level
    backend.set_muted(False)
    assert mac.volume == 42 and not backend.is_muted()


@pytest.mark.parametrize("saved", [None, "not json", '{"input_volume": 0}', "[]"])
def test_mac_uses_a_sensible_level_without_usable_state(tmp_path, saved):
    state = tmp_path / "state.json"
    if saved is not None:
        state.write_text(saved)
    mac = FakeMac(volume=0)
    MacBackend(mac, state).set_muted(False)
    assert mac.volume == MacBackend.fallback_volume


def test_mac_unmute_leaves_an_active_microphone_alone(tmp_path):
    mac = FakeMac(volume=30)
    MacBackend(mac, tmp_path / "state.json").set_muted(False)
    assert mac.volume == 30


def test_mac_device_without_volume(tmp_path):
    run = FakeRunner({"osascript": "missing value\n"})
    with pytest.raises(BackendError, match="adjustable volume"):
        MacBackend(run, tmp_path / "state.json").is_muted()


# --- running commands ----------------------------------------------------


def test_run_command_pins_the_locale(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(kwargs, args=args)
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

    monkeypatch.setattr(backends.subprocess, "run", fake_run)
    assert backends.run_command(["tool", "arg"]) == "ok"
    assert seen["args"] == ["tool", "arg"]
    assert seen["env"]["LC_ALL"] == "C"


def test_run_command_reports_stderr(monkeypatch):
    monkeypatch.setattr(
        backends.subprocess,
        "run",
        lambda args, **kw: subprocess.CompletedProcess(args, 1, stdout="", stderr="no server\n"),
    )
    with pytest.raises(BackendError, match="tool failed: no server"):
        backends.run_command(["tool"])


@pytest.mark.parametrize("error", [FileNotFoundError("gone"), subprocess.TimeoutExpired("tool", 1)])
def test_run_command_wraps_launch_problems(monkeypatch, error):
    def fail(args, **kwargs):
        raise error

    monkeypatch.setattr(backends.subprocess, "run", fail)
    with pytest.raises(BackendError):
        backends.run_command(["tool"])
