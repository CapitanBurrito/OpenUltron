"""Best-effort AT-SPI and GlobalShortcuts stop monitors for Linux.

A successful registration only means that AT-SPI accepted the listener. Global
Escape delivery on Wayland and the complete double-Escape flow still need a
live end-to-end check with physical key presses.
"""

import threading
import time
import uuid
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
        self._portal = None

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
            self._stop_atspi()
            return False

    def start_via_portal(self, on_stop: Callable[[str], None]) -> bool:
        """Bind Escape via the portal; two activations within 700 ms stop Pilot.

        The desktop may display a consent/configuration dialog. This call waits
        up to 120 seconds for its response. The desktop may reject or change
        the preferred Escape binding; physical delivery must be tested there.

        A previous version segfaulted on PyGObject 3.56.2 / Python 3.14 while
        constructing a nested GLib.Variant; the replacement construction
        (GLib.Variant.new_tuple/new_array/new_dict_entry instead of the
        generic two-argument constructor) no longer crashes, verified live
        in an isolated subprocess.

        On that same machine CreateSession itself is refused outright:
        org.freedesktop.portal.Error.NotAllowed: "An app id is required".
        This xdg-desktop-portal backend ties GlobalShortcuts bindings to a
        registered application identity (Flatpak/Snap sandboxing, or some
        other app-id registration); a bare, unsandboxed Python process has
        none, so this returns False there regardless of how correct the
        GVariant construction is. Packaging Ultron with a recognized app id
        is a separate, larger undertaking this does not attempt.
        """
        if self._portal is not None:
            return True
        portal = _PortalMonitor(on_stop)
        if not portal.start():
            return False
        self._portal = portal
        return True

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
        """Stop both independent monitors; safe to call more than once."""
        portal, self._portal = self._portal, None
        if portal is not None:
            portal.stop()
        self._stop_atspi()

    def _stop_atspi(self) -> None:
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



class _PortalMonitor:
    """Own a portal session and dispatch its signals on a GLib context."""

    def __init__(self, callback):
        self.callback = callback
        self.ready = threading.Event()
        self.success = False
        self.loop = None
        self.context = None
        self.bus = None
        self.session = None
        self.request = None
        self.subscriptions = []
        self.last = None
        self.cancelled = threading.Event()

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self.ready.wait(125):
            self.stop()
            return False
        if not self.success:
            self.stop()
        return self.success

    def _run(self):
        # GLib.MainContext.new() segfaults on this binding (confirmed live --
        # Fatal Python error: Segmentation fault, inside gi's GLib.MainContext
        # __new__/_create). The default context is what the proven-working
        # AT-SPI path in this same file already uses from its own thread;
        # GLib documents that context as safe to run from multiple threads
        # (internal locking hands it to whichever thread is iterating), so no
        # isolation is lost by sharing it instead of a private one.
        try:
            from gi.repository import Gio, GLib

            self.context = GLib.MainContext.default()
            self.loop = GLib.MainLoop.new(self.context, False)
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self.gio, self.glib = Gio, GLib
            self.subscriptions.append(self.bus.signal_subscribe(
                "org.freedesktop.portal.Desktop",
                "org.freedesktop.portal.GlobalShortcuts", "Activated",
                "/org/freedesktop/portal/desktop", None,
                Gio.DBusSignalFlags.NONE, self._activated))
            self._create_session()
            if not self.cancelled.is_set():
                self.loop.run()
        except Exception:
            pass
        finally:
            self._cleanup()
            self.ready.set()

    def _request(self, method, parameters, token, handler):
        Gio = self.gio
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = "/org/freedesktop/portal/desktop/request/%s/%s" % (sender, token)

        def response(connection, sender_name, object_path, interface, signal, params):
            self.request = None
            code, results = params.unpack()
            try:
                handler(code, results)
            except Exception:
                self.loop.quit()

        self.subscriptions.append(self.bus.signal_subscribe(
            "org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
            "Response", path, None, Gio.DBusSignalFlags.NONE, response))
        self.request = path
        result = self.bus.call_sync(
            "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.GlobalShortcuts", method, parameters, None,
            Gio.DBusCallFlags.NONE, 5000, None)
        if result.unpack()[0] != path:
            raise RuntimeError("Unexpected portal request handle")

    def _string_options(self, options):
        """Build a nonempty a{sv} from strings without the generic override."""
        V = self.glib.Variant
        entries = [V.new_dict_entry(V.new_string(key),
                                    V.new_variant(V.new_string(value)))
                   for key, value in options.items()]
        return V.new_array(None, entries)

    def _create_session(self):
        G = self.glib
        token = "pilot_" + uuid.uuid4().hex
        options = self._string_options({
            "handle_token": token,
            "session_handle_token": "pilot_" + uuid.uuid4().hex,
        })
        self._request("CreateSession", G.Variant.new_tuple(options),
                      token, self._created)

    def _created(self, code, results):
        if code != 0 or not results.get("session_handle"):
            self.loop.quit()
            return
        self.session = results["session_handle"]
        G = self.glib
        token = "pilot_" + uuid.uuid4().hex
        V = G.Variant
        shortcut = V.new_tuple(V.new_string("stop-pilot"), self._string_options({
            "description": "Stop Pilot (press twice)",
            "preferred_trigger": "Escape",
        }))
        shortcuts = V.new_array(None, [shortcut])
        parameters = V.new_tuple(
            V.new_object_path(self.session), shortcuts, V.new_string(""),
            self._string_options({"handle_token": token}),
        )
        self._request("BindShortcuts", parameters, token, self._bound)

    def _bound(self, code, results):
        self.success = code == 0 and any(
            shortcut[0] == "stop-pilot" for shortcut in results.get("shortcuts", [])
        )
        self.ready.set()
        if not self.success:
            self.loop.quit()

    def _activated(self, connection, sender, path, interface, signal, params):
        session, shortcut, timestamp, options = params.unpack()
        if session != self.session or shortcut != "stop-pilot" or not self.success:
            return
        now = time.monotonic()
        previous, self.last = self.last, now
        if previous is not None and now - previous <= 0.7:
            self.last = None
            try:
                self.callback("double-escape")
            except Exception:
                pass

    def stop(self):
        self.cancelled.set()
        if self.loop is not None and self.context is not None:
            # Schedule quit on the owning context, including during startup.
            self.context.invoke_full(0, lambda *args: (self.loop.quit(), False)[1])
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout=6)

    def _cleanup(self):
        if self.bus is None:
            return
        for path, interface in ((self.request, "org.freedesktop.portal.Request"),
                                (self.session, "org.freedesktop.portal.Session")):
            if path:
                try:
                    self.bus.call_sync("org.freedesktop.portal.Desktop", path,
                                       interface, "Close", None, None,
                                       self.gio.DBusCallFlags.NONE, 1000, None)
                except Exception:
                    pass
        for subscription in self.subscriptions:
            self.bus.signal_unsubscribe(subscription)


def capabilities() -> dict:
    """Probe registrations, potentially displaying a portal consent dialog.

    Results do not verify physical key delivery; the temporary sessions close
    before this function returns. The portal call itself is confirmed crash-
    free on this machine (PyGObject 3.56.2, Python 3.14) after the GVariant
    construction fix -- see start_via_portal()'s docstring for what it's
    actually known to do here (refused with "An app id is required" before
    any dialog, not a working binding)."""
    monitor = StopMonitor()
    try:
        registered = monitor.start(lambda _reason: None)
        portal_registered = monitor.start_via_portal(lambda _reason: None)
    finally:
        monitor.stop()
    # Mouse movement stop is unresolved: AT-SPI has no reliable generic
    # pointer-move event here. No approximate polling is used.
    return {
        "double_escape": registered,
        "mouse_movement_stop": False,
        "global_shortcuts_portal": portal_registered,
    }
