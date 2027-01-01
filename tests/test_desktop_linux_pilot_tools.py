"""Linux dispatch and fail-closed checks using disposable AT-SPI stand-ins."""
import sys
import types

import pytest

from ultron.server import desktop_control as d

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux only")


class Node:
    def __init__(self, name, role, focused=False, visible=True):
        self.name, self.role, self.focused, self.visible = name, role, focused, visible
        self.actions = 0
        self.text = None

    def get_name(self):
        return self.name

    def get_state_set(self):
        return self

    def contains(self, state):
        # state 1 is FOCUSED (see Atspi stand-in below); SHOWING/VISIBLE/SENSITIVE
        # all read as "visible" here -- a real control can differ on VISIBLE vs.
        # SENSITIVE, but nothing in this test file needs that distinction.
        return self.focused if state == 1 else self.visible

    def get_n_actions(self):
        return 1

    def do_action(self, n):
        self.actions += 1
        return True

    def set_text_contents(self, text):
        self.text = text
        return True


@pytest.fixture
def desktop(monkeypatch):
    win = Node("Disposable", "frame")
    safe = Node("Continue", "button")
    risky = Node("Delete", "button")
    field = Node("Message", "text")
    controls = [safe, risky, field]
    def listed(_win):
        return [types.SimpleNamespace(name=n.name, role=n.role, obj=n) for n in controls]
    backend = types.SimpleNamespace(
        active_window=lambda: win, list_controls=listed, verified_controls=listed,
        clickable_controls=lambda w: [c for c in listed(w) if c.role == "button"],
        _EDITABLE_ROLES={"text", "entry", "password text", "terminal"},
        Atspi=types.SimpleNamespace(StateType=types.SimpleNamespace(
            FOCUSED=1, SHOWING=2, VISIBLE=3, SENSITIVE=4,
        )),
    )
    import ultron.server
    monkeypatch.setattr(ultron.server, "desktop_backend_linux", backend, raising=False)
    monkeypatch.setitem(sys.modules, "ultron.server.desktop_backend_linux", backend)
    d._LINUX_PENDING.clear()
    return win, safe, risky, field, controls, backend


def test_elements_and_click_confirmation(desktop):
    win, safe, risky, field, controls, backend = desktop
    page = d.run("desktop_elements", {}, "")["page"]
    assert page["elements"] == ["#1 Button Continue", "#2 Button Delete", "#3 Text Message"]
    assert "Clicked" in d.run("desktop_click", {"id": 1}, "")
    assert safe.actions == 1
    pending = d.run("desktop_click", {"id": 2}, "")
    assert pending["action"] == "click" and risky.actions == 0
    assert "Clicked" in d.execute(pending["action"], pending["args"])
    assert risky.actions == 1


def test_confirmation_rejects_replaced_control(desktop):
    win, safe, risky, field, controls, backend = desktop
    pending = d.run("desktop_click", {"name": "Delete"}, "")
    controls[1] = Node("Delete", "button")
    assert "changed" in d.execute("click", pending["args"])
    assert risky.actions == controls[1].actions == 0


def test_type_replaces_and_rejects_password_and_multiline(desktop):
    win, safe, risky, field, controls, backend = desktop
    assert "replaced" in d.run("desktop_type", {"field": "Message", "text": "hello"}, "")
    assert field.text == "hello"
    assert "Multiline" in d.run("desktop_type", {"field": "Message", "text": "a\nb"}, "")
    field.role = "password text"
    assert "password" in d.run("desktop_type", {"field": "Message", "text": "secret"}, "").lower()
    assert field.text == "hello"


def test_type_skips_label_sharing_the_field_name(desktop):
    # Live bug, fixed: a field's accessible name commonly duplicates its own
    # label's text (zenity's entry and its label were both "Scrivi qui:"), which
    # made the by-name match ambiguous (label + field) and typing always fail.
    win, safe, risky, field, controls, backend = desktop
    controls.append(Node("Message", "label"))
    assert "replaced" in d.run("desktop_type", {"field": "Message", "text": "hi"}, "")
    assert field.text == "hi"


def test_type_rejects_password_by_name_when_role_is_plain_text(desktop):
    # Live bug, fixed: zenity's --add-password field reports role "text" like any
    # other entry (GTK doesn't expose a masking flag over AT-SPI here), so role
    # alone misses it; only its name ("Password") gives it away.
    win, safe, risky, field, controls, backend = desktop
    controls.append(Node("Password", "text"))
    result = d.run("desktop_type", {"field": "Message", "text": "hi"}, "")
    assert "password" in result.lower()
    assert field.text is None


def test_unsupported_before_window_lookup(desktop):
    *_, backend = desktop
    backend.active_window = lambda: pytest.fail("must not inspect window")
    for name in ("point", "scroll", "drag", "keys"):
        assert d.run("desktop_" + name, {}, "") == d._LINUX_UNSUPPORTED
        assert d.execute(name, {}) == d._LINUX_UNSUPPORTED
