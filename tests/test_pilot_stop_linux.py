"""pilot_stop_linux is standalone and not wired into pilot_mode yet: start()/stop()
must not raise, whatever the real result of registration on this session is."""

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux only")

from ultron.server import pilot_stop_linux as psl


def test_start_stop_do_not_raise():
    monitor = psl.StopMonitor()
    monitor.stop()  # idempotent even before start()
    registered = monitor.start(lambda _reason: None)
    assert isinstance(registered, bool)
    monitor.stop()
    monitor.stop()  # idempotent after stop() too


def test_capabilities_reports_unverified_limits():
    caps = psl.capabilities()
    assert isinstance(caps["double_escape"], bool)
    assert caps["mouse_movement_stop"] is False
    assert isinstance(caps["global_shortcuts_portal"], bool)


def test_portal_unavailable_does_not_raise(monkeypatch):
    # Force the same failure path as a missing GI binding or session bus.
    monkeypatch.setitem(sys.modules, "gi", None)
    monitor = psl.StopMonitor()
    assert monitor.start_via_portal(lambda _reason: None) is False
    monitor.stop()
