"""Ultron desktop control: Linux backend, read/click/type via AT-SPI.

Status: first increment only (tracking the larger Windows->Linux port in
desktop_control.py). Covers reading an app's controls and invoking their
accessibility action (click) or setting their text (type), entirely over the
AT-SPI bus -- no synthetic mouse/keyboard events, so no ydotool dependency for
what this module does.

Known gaps, deliberately NOT papered over here:
- Apps that don't expose AT-SPI (many Electron/custom-drawn apps without
  accessibility turned on, some games) show no controls. No OCR/vision
  fallback like desktop_control.py's Windows path.
- No synthetic mouse/keyboard injection (drag, scroll, raw key combos,
  clicking something with no AT-SPI action). That needs a second piece
  (ydotool, or the xdg-desktop-portal RemoteDesktop portal) not built yet.
- No global stop-monitor (double Esc / physical mouse movement) for a
  continuous Pilot-mode loop. On Wayland this needs the GlobalShortcuts
  portal and/or AT-SPI's own register_keystroke_listener, verified
  separately; until that exists, callers must not claim Pilot's safety
  stop works with this module alone.
- None of the confirmation/risk logic from desktop_control.py (_RISKY,
  _enter_sends, password-field detection, ...) is re-implemented here. This
  module is a primitive; wiring it into ultron_brain's tool dispatch with
  those protections intact is a separate, larger step.
"""

from __future__ import annotations

import logging
import os
import shutil
from typing import NamedTuple

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi  # noqa: E402

logger = logging.getLogger(__name__)

# Roles AT-SPI exposes as something a person can click; varies by toolkit/version
# (GTK4 reports "button", older/other toolkits "push button").
_CLICKABLE_ROLES = {
    "push button",
    "button",
    "toggle button",
    "check box",
    "radio button",
    "menu item",
    "link",
    "list item",
    "tab",
}
_EDITABLE_ROLES = {"text", "entry", "password text", "terminal"}
# AT-SPI reports a nonzero action count on nodes that aren't really clickable
# (a dialog's own "activate", a label paired with a button) -- seen live on a
# GTK4 zenity dialog. Never treat these as a fallback click target even if
# get_n_actions() > 0. Entry/terminal are editable roles too: their "activate"
# action commonly submits the field (the Enter-key equivalent), which would
# bypass desktop_control.py's submit/outbound confirmation if do_action() on
# them were ever allowed through desktop_click.
_NEVER_CLICKABLE_ROLES = _EDITABLE_ROLES | {"label", "dialog", "panel", "frame"}


class LinuxControl(NamedTuple):
    name: str
    role: str
    obj: "Atspi.Accessible"


def _exe_path(win) -> str:
    """The real, fully-resolved executable backing *win*'s process
    (/proc/<pid>/exe), or "" when it cannot be read (permission denied,
    sandboxed, process gone). Not the AT-SPI app name or window title --
    either can be set by the process itself to anything, including another
    app's name. A *basename*-only comparison would still let a malicious
    binary merely named e.g. "zenity" in some user-writable directory pass
    as the real /usr/bin/zenity, so callers must compare this full path."""
    try:
        pid = win.get_process_id()
        if pid and pid > 0:
            return os.path.realpath(f"/proc/{pid}/exe")
    except (OSError, Exception):
        pass
    return ""


def _windows_with_app() -> list[tuple[str, str, str, "Atspi.Accessible"]]:
    """Every top-level window as (exe_path, app_name, title, window)."""
    out: list[tuple[str, str, str, Atspi.Accessible]] = []
    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app is None:
            continue
        try:
            app_name = app.get_name() or ""
            n = app.get_child_count()
        except Exception:  # noqa: BLE001 - an app can vanish mid-walk
            continue
        for j in range(n):
            win = app.get_child_at_index(j)
            if win is None:
                continue
            try:
                out.append((_exe_path(win), app_name, win.get_name() or app_name, win))
            except Exception:  # noqa: BLE001
                continue
    return out


def list_windows() -> list[tuple[str, "Atspi.Accessible"]]:
    """Every top-level window of every AT-SPI-visible app, as (title, window)."""
    return [(title, win) for _exe, _app, title, win in _windows_with_app()]


def active_window():
    """Return the unique active window, or None when it cannot be determined."""
    active = []
    try:
        desktop = Atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(i)
            if app is None:
                return None
            for j in range(app.get_child_count()):
                win = app.get_child_at_index(j)
                if win is None:
                    return None
                if win.get_state_set().contains(Atspi.StateType.ACTIVE):
                    active.append(win)
    except Exception:
        return None
    return active[0] if len(active) == 1 else None


def find_window(name_substr: str) -> "Atspi.Accessible | None":
    """First window (app name or window title) containing *name_substr*, case-insensitive."""
    want = name_substr.lower()
    for title, win in list_windows():
        if want in title.lower():
            return win
    return None


def resolve_window(app_substr: str) -> "Atspi.Accessible | None":
    """The one window for *app_substr*, or None for zero or more than one match.
    AT-SPI's ACTIVE state is not reliable here (a window can self-report active
    without real WM focus, and more than one can claim it at once -- seen live with
    a freshly-spawned dialog alongside an unrelated already-open app), so a caller-
    given app name is the trustworthy way to pick a window, not active_window().

    A window's title is content the window itself chose, and the AT-SPI
    application name is equally self-reported -- either can be set to impersonate
    a different, trusted app, so neither is used for identity at all. Identity
    comes only from what this machine's own PATH says *app_substr* actually runs
    (shutil.which, resolved to a real path) compared against the window's own
    process exe (also fully resolved, not just its basename -- a same-named
    binary sitting in some other, writable directory must not pass). When that
    can't be determined (app_substr isn't on PATH, or a window's exe can't be
    read -- sandboxed apps, permission denied) this fails closed and returns
    None rather than trusting either self-reported name. Title only
    disambiguates between windows that already share that one verified exe."""
    target = shutil.which(app_substr)
    if not target:
        return None
    target_real = os.path.realpath(target)
    want = app_substr.lower()
    pool = [(title, win) for exe, _app, title, win in _windows_with_app() if exe and exe == target_real]
    if len(pool) == 1:
        return pool[0][1]
    if len(pool) > 1:
        by_title = [win for title, win in pool if want in title.lower()]
        return by_title[0] if len(by_title) == 1 else None
    return None


def _walk(obj, depth: int = 0, out: list | None = None, limit: int = 2000) -> list:
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    try:
        name, role = obj.get_name() or "", obj.get_role_name() or ""
    except Exception:  # noqa: BLE001
        return out
    out.append((depth, role, name, obj))
    try:
        n = obj.get_child_count()
    except Exception:  # noqa: BLE001
        return out
    for i in range(n):
        child = obj.get_child_at_index(i)
        if child is not None:
            _walk(child, depth + 1, out, limit)
    return out


def list_controls(win) -> list[LinuxControl]:
    """Every accessible node under *win*, page order, depth-first."""
    return [LinuxControl(name, role, obj) for _depth, role, name, obj in _walk(win)]


def verified_controls(win) -> list[LinuxControl]:
    """Full traversal for safety checks; failures and truncation must fail closed."""
    out = []
    def visit(obj):
        if obj is None or len(out) >= 2000:
            raise ValueError("incomplete accessibility tree")
        name, role = obj.get_name() or "", obj.get_role_name()
        if not role:
            raise ValueError("unknown accessibility role")
        out.append(LinuxControl(name, role, obj))
        for i in range(obj.get_child_count()):
            visit(obj.get_child_at_index(i))
    visit(win)
    return out


def clickable_controls(win) -> list[LinuxControl]:
    """Only the controls list_controls() finds that a click-style action applies to:
    either AT-SPI says their role is clickable, or they report at least one action."""
    out = []
    for ctrl in list_controls(win):
        if ctrl.role in _CLICKABLE_ROLES:
            out.append(ctrl)
            continue
        if ctrl.role in _NEVER_CLICKABLE_ROLES:
            continue
        try:
            if ctrl.obj.get_n_actions() > 0:
                out.append(ctrl)
        except Exception:  # noqa: BLE001
            continue
    return out


def click(win, name: str, *, nth: int = 0) -> str:
    """Invoke the first action of the *nth* control named *name* under *win*."""
    matches = [c for c in clickable_controls(win) if c.name == name]
    if not matches:
        return f"No clickable control named {name!r} found."
    if nth >= len(matches):
        return f"Only {len(matches)} control(s) named {name!r}; asked for #{nth}."
    target = matches[nth]
    try:
        n_actions = target.obj.get_n_actions()
        if n_actions <= 0:
            return f"{name!r} has no AT-SPI action to invoke."
        ok = target.obj.do_action(0)
    except Exception as e:  # noqa: BLE001
        return f"Click on {name!r} raised {e!r}."
    return f"Clicked {name!r}." if ok else f"do_action on {name!r} returned False."


def type_text(win, name: str, text: str, *, nth: int = 0, append: bool = False) -> str:
    """Set (or append to) the text of the *nth* editable control named *name*.

    Uses AT-SPI's EditableText interface directly (no keyboard simulation), so it
    only works on controls that expose that interface. Ultron's password-field
    checks from desktop_control.py are NOT re-implemented here -- callers must not
    expose this to free-form "type whatever the model decides" use until that
    parity work is done.
    """
    matches = [c for c in list_controls(win) if c.name == name and c.role in _EDITABLE_ROLES]
    if not matches:
        return f"No editable control named {name!r} found."
    if nth >= len(matches):
        return f"Only {len(matches)} editable control(s) named {name!r}; asked for #{nth}."
    target = matches[nth].obj
    try:
        current = target.get_text(0, -1) if append else ""
        ok = target.set_text_contents(current + text)
    except Exception as e:  # noqa: BLE001
        return f"Typing into {name!r} raised {e!r}."
    return f"Typed into {name!r}." if ok else f"set_text_contents into {name!r} returned False."


def capabilities() -> dict[str, bool]:
    """What this backend can actually do right now, for a caller to gate on
    before enabling anything beyond one-shot read/click/type. Continuous Pilot
    mode must not claim its stop protections work until both entries here that
    matter for that (keystroke listening; a verified global pointer-move signal)
    are checked on the real session, not assumed from this dict alone."""
    try:
        has_keystroke_listener = hasattr(Atspi, "register_keystroke_listener")
    except Exception:  # noqa: BLE001
        has_keystroke_listener = False
    return {
        "atspi_read": True,
        "atspi_click": True,
        "atspi_type": True,
        "atspi_keystroke_listener_api": has_keystroke_listener,
        "synthetic_input": False,  # no ydotool/portal wiring yet
        "global_stop_monitor_verified": False,  # not yet proven end-to-end
    }


if __name__ == "__main__":  # read-only self-check, like desktop_control.py's own
    for title, _w in list_windows():
        print("window:", title)
    print("capabilities:", capabilities())
