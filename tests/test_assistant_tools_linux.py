"""Linux desktop commands in assistant tools."""

import subprocess
import sys
from types import SimpleNamespace

import pytest

from ultron.server import assistant_tools as tools

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only paths")


def test_lock_falls_back_to_dbus(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[0] == "loginctl":
            raise FileNotFoundError()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(tools.subprocess, "run", run)
    assert tools.run("lock_pc", {}, "") == "PC locked."
    assert [c[0] for c in calls] == ["loginctl", "dbus-send"]


def test_lock_reports_failure(monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired("command", 15)

    monkeypatch.setattr(tools.subprocess, "run", fail)
    assert "Could not lock" in tools.run("lock_pc", {}, "")


def test_media_commands_and_missing_player(monkeypatch):
    calls = []
    monkeypatch.setattr(tools.shutil, "which", lambda name: None if name in ("playerctl", "wpctl") else name)
    monkeypatch.setattr(tools.subprocess, "run", lambda command, **kw: calls.append(command) or SimpleNamespace(returncode=0))
    assert "playerctl" in tools.run("media_control", {"action": "next"}, "")
    tools.run("media_control", {"action": "volume_down"}, "")
    assert calls == [["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-10%"]]


def test_brightness_command_failure(monkeypatch):
    monkeypatch.setattr(tools.shutil, "which", lambda name: name)
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stderr="permission denied"))
    assert "permission denied" in tools.run("set_brightness", {"level": 50}, "")


def test_monitor_unavailable(monkeypatch):
    monkeypatch.setattr(tools, "_monitors", lambda: [])
    assert "default monitor" in tools.read_screen("", 1)
