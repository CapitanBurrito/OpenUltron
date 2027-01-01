import sys

import pytest

from ultron.server.desktop_input_linux import RemoteDesktopInput


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux portal")


def test_unavailable_session_fails_safely(monkeypatch):
    # Force a missing bus without displaying a consent dialog on real desktops.
    monkeypatch.setitem(sys.modules, "gi", None)
    device = RemoteDesktopInput()
    assert device.connect() is False
    assert device.move_pointer(1, 2) is False
    assert device.scroll(1, 2) is False
    assert device.click_button(272) is False
    assert device.press_key(1) is False
    assert device.close() is None
    assert device.close() is None
