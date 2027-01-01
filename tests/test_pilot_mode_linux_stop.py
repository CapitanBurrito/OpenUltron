"""The preparatory Linux stop switch works without a live desktop session."""

import sys
import types
from unittest.mock import Mock

import pytest

from ultron.server import pilot_mode, pilot_stop_linux


@pytest.fixture
def stop_and_cursor(monkeypatch):
    monitor = Mock()
    monkeypatch.setattr(pilot_stop_linux, "StopMonitor", Mock(return_value=monitor))
    cursor = Mock()
    backend = types.ModuleType("ultron.server.desktop_backend_linux")
    backend.cursor_position = cursor
    monkeypatch.setitem(sys.modules, backend.__name__, backend)
    return pilot_mode._LinuxStop(), monitor, cursor


def test_monitor_callback_trips_stop(stop_and_cursor):
    stop, monitor, _ = stop_and_cursor
    assert stop.why == ""
    monitor.start.assert_called_once()
    monitor.start.call_args.args[0]("double-escape")
    assert stop.why == "double-escape"
    assert stop.moved() is True


def test_mouse_movement_trips_only_above_threshold(stop_and_cursor):
    stop, _, cursor = stop_and_cursor
    cursor.side_effect = [(0, 0), (pilot_mode.MOVED_PX, 0), (20, 21)]
    stop.mark()
    assert stop.moved() is False
    assert stop.moved() is True
    assert stop.why == "You moved the mouse, so I stopped."


@pytest.mark.parametrize("positions", [[None], [(1, 2), None]])
def test_unavailable_cursor_does_not_trip(stop_and_cursor, positions):
    stop, _, cursor = stop_and_cursor
    cursor.side_effect = positions
    stop.mark()
    assert stop.moved() is False
    assert stop.why == ""
    assert cursor.call_count == len(positions)


def test_close_stops_monitor(stop_and_cursor):
    stop, monitor, _ = stop_and_cursor
    stop.close()
    monitor.stop.assert_called_once_with()
