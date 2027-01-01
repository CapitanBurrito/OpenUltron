"""Best-effort AT-SPI stop monitor for Linux.

A successful registration only means that AT-SPI accepted the listener. Global
Escape delivery on Wayland and the complete double-Escape flow still need a
live end-to-end check with physical key presses.
"""

import threading
import time
from typing import Callable


class StopMonitor:
    """Listen for two Escape presses within 700 ms, without consuming them."""

    def __init__(self) -> None:
        self._listener = None
        self._atspi = None
        self._loop = None
        self._thread = None
        self._last_escape = None
        self._on_stop = None

    def start(self, on_stop: Callable[[str], None]) -> bool:
        """Register the listener; success does not prove events will arrive."""
        if self._listener is not None:
            return True
        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi, Gio, GLib

            # libatspi can abort the process if the accessibility bus is absent.
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            bus.call_sync(
                "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus",
                "GetAddress", None, None, Gio.DBusCallFlags.NONE, 1000, None,
            )

            listener = Atspi.DeviceListener.new(self._on_key, None)
            if listener is None:
                return False
            # A null key set listens to all keys; filter Escape in the callback.
            # AT-SPI keysets and global delivery vary between desktop sessions.
            registered = Atspi.register_keystroke_listener(
                listener, None, 0, 1 << int(Atspi.KeyEventType.PRESSED),
                Atspi.KeyListenerSyncType.ALL_WINDOWS,
            )
            if not registered:
                return False
            self._atspi = Atspi
            self._listener = listener
            self._on_stop = on_stop
            self._last_escape = None
            self._loop = GLib.MainLoop.new(None, False)
            self._thread = threading.Thread(target=self._loop.run, daemon=True)
            self._thread.start()
            return True
        except Exception:
            self.stop()
            return False

    def _on_key(self, event, *args):
        # Escape's X11 keysym is also used in AT-SPI device events.
        if event.id == 0xFF1B:
            now = time.monotonic()
            previous = self._last_escape
            self._last_escape = now
            if previous is not None and now - previous <= 0.7:
                self._last_escape = None
                callback = self._on_stop
                if callback is not None:
                    try:
                        callback("double-escape")
                    except Exception:
                        pass
        return False

    def stop(self) -> None:
        """Deregister the listener if present; safe to call more than once."""
        listener, self._listener = self._listener, None
        atspi, self._atspi = self._atspi, None
        self._on_stop = None
        self._last_escape = None
        if listener is not None and atspi is not None:
            try:
                atspi.deregister_keystroke_listener(
                    listener, None, 0, 1 << int(atspi.KeyEventType.PRESSED)
                )
            except Exception:
                pass
        loop, self._loop = self._loop, None
        self._thread = None
        if loop is not None:
            try:
                loop.quit()
            except Exception:
                pass


def capabilities() -> dict:
    """Report registration success, not verified physical Escape delivery."""
    monitor = StopMonitor()
    try:
        registered = monitor.start(lambda _reason: None)
    finally:
        monitor.stop()
    # Mouse movement stop is unresolved: AT-SPI has no reliable generic
    # pointer-move event here. No approximate polling is used.
    # TODO: investigate the GlobalShortcuts portal as a separate fallback.
    return {
        "double_escape": registered,
        "mouse_movement_stop": False,
        "global_shortcuts_portal": False,
    }
