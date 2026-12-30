"""Platform backends.

A backend knows how to read and change the mute state of the default
microphone. Command-line based backends take a ``run`` callable so tests can
replace the real subprocess call.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional, Sequence

Runner = Callable[[Sequence[str]], str]

COMMAND_TIMEOUT = 10


class BackendError(Exception):
    """The microphone could not be read or changed."""


def run_command(args: Sequence[str]) -> str:
    """Run a command and return its stdout, raising BackendError on failure."""
    # pactl translates its output, so pin the locale to keep it parseable.
    env = dict(os.environ, LC_ALL="C")
    try:
        done = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            env=env,
            timeout=COMMAND_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BackendError(f"{args[0]} timed out after {COMMAND_TIMEOUT}s") from exc
    except OSError as exc:
        raise BackendError(f"could not run {args[0]}: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() or f"exit code {done.returncode}"
        raise BackendError(f"{args[0]} failed: {detail}")
    return done.stdout


class Backend:
    """Interface shared by all platforms."""

    name = "abstract"

    def is_muted(self) -> bool:
        raise NotImplementedError

    def set_muted(self, muted: bool) -> None:
        raise NotImplementedError


class PactlBackend(Backend):
    """PulseAudio, or PipeWire through its PulseAudio-compatible server."""

    name = "pactl"
    source = "@DEFAULT_SOURCE@"

    def __init__(self, run: Runner = run_command) -> None:
        self._run = run

    def is_muted(self) -> bool:
        output = self._run(["pactl", "get-source-mute", self.source])
        match = re.search(r"^\s*Mute:\s*(yes|no)\s*$", output, re.IGNORECASE | re.MULTILINE)
        if match is None:
            raise BackendError(f"unexpected pactl output: {output.strip()!r}")
        return match.group(1).lower() == "yes"

    def set_muted(self, muted: bool) -> None:
        self._run(["pactl", "set-source-mute", self.source, "1" if muted else "0"])


class WpctlBackend(Backend):
    """PipeWire through WirePlumber's control tool."""

    name = "wpctl"
    source = "@DEFAULT_AUDIO_SOURCE@"

    def __init__(self, run: Runner = run_command) -> None:
        self._run = run

    def is_muted(self) -> bool:
        output = self._run(["wpctl", "get-volume", self.source])
        if not re.search(r"^\s*Volume:\s*[\d.,]+", output, re.MULTILINE):
            raise BackendError(f"unexpected wpctl output: {output.strip()!r}")
        return "[MUTED]" in output

    def set_muted(self, muted: bool) -> None:
        self._run(["wpctl", "set-mute", self.source, "1" if muted else "0"])


def default_state_file() -> Path:
    return Path.home() / "Library" / "Application Support" / "micmute" / "state.json"


class MacBackend(Backend):
    """macOS, through AppleScript's input volume.

    AppleScript has no input mute switch, so muting sets the input volume to 0.
    The previous level is saved so that unmuting can put it back.
    """

    name = "osascript"
    fallback_volume = 75

    def __init__(self, run: Runner = run_command, state_file: Optional[Path] = None) -> None:
        self._run = run
        self._state_file = state_file or default_state_file()

    def _volume(self) -> int:
        output = self._run(["osascript", "-e", "input volume of (get volume settings)"]).strip()
        if not output.isdigit():
            # AppleScript answers "missing value" for devices without a level.
            raise BackendError("the current input device does not expose an adjustable volume")
        return int(output)

    def _set_volume(self, volume: int) -> None:
        self._run(["osascript", "-e", f"set volume input volume {volume}"])

    def _saved_volume(self) -> int:
        try:
            volume = json.loads(self._state_file.read_text(encoding="utf-8"))["input_volume"]
        except (OSError, ValueError, KeyError, TypeError):
            return self.fallback_volume
        if isinstance(volume, int) and 1 <= volume <= 100:
            return volume
        return self.fallback_volume

    def _save_volume(self, volume: int) -> None:
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps({"input_volume": volume}), encoding="utf-8")
        except OSError:
            # Muting matters more than remembering the level.
            pass

    def is_muted(self) -> bool:
        return self._volume() == 0

    def set_muted(self, muted: bool) -> None:
        volume = self._volume()
        if muted and volume > 0:
            self._save_volume(volume)
            self._set_volume(0)
        elif not muted and volume == 0:
            self._set_volume(self._saved_volume())


class WindowsBackend(Backend):
    """Windows, through the Core Audio endpoint volume API."""

    name = "coreaudio"

    def __init__(self, open_endpoint: Optional[Callable] = None) -> None:
        if open_endpoint is None:
            from micmute.coreaudio import open_default_microphone

            open_endpoint = open_default_microphone
        self._open = open_endpoint

    def is_muted(self) -> bool:
        try:
            with self._open() as endpoint:
                return endpoint.get_mute()
        except OSError as exc:
            raise BackendError(str(exc)) from exc

    def set_muted(self, muted: bool) -> None:
        try:
            with self._open() as endpoint:
                endpoint.set_mute(muted)
        except OSError as exc:
            raise BackendError(str(exc)) from exc


def _select_linux(run: Runner, which: Callable[[str], Optional[str]]) -> Backend:
    problems = []
    for backend_class in (PactlBackend, WpctlBackend):
        if which(backend_class.name) is None:
            problems.append(f"{backend_class.name}: not installed")
            continue
        backend = backend_class(run)
        try:
            # An installed tool may still have no server to talk to.
            backend.is_muted()
        except BackendError as exc:
            problems.append(f"{backend_class.name}: {exc}")
            continue
        return backend
    raise BackendError(
        "no working audio control tool found ("
        + "; ".join(problems)
        + "). Install pulseaudio-utils (pactl) or wireplumber (wpctl)."
    )


def select_backend(
    platform: Optional[str] = None,
    run: Runner = run_command,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Backend:
    """Return the backend for ``platform`` (a ``sys.platform`` value)."""
    platform = sys.platform if platform is None else platform
    if platform.startswith("linux"):
        return _select_linux(run, which)
    if platform == "darwin":
        return MacBackend(run)
    if platform == "win32":
        return WindowsBackend()
    raise BackendError(f"unsupported platform: {platform}")
