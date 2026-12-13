#!/usr/bin/env python3
"""Celltamer desktop app for Linux (GTK 3 + WebKitGTK + tray icon).

    celltamer              open the window (monitoring starts with it)
    celltamer --hidden     start in the tray only (used at login)
    celltamer --headless   no window or tray, just the monitor (for a server)
    celltamer --lan        also serve the dashboard to other devices on your network

Closing the window keeps Celltamer watching your connection from the tray; use "Quit Celltamer" to stop it.
If Celltamer is already running elsewhere on this PC (for example in Docker), the app opens that one
instead of starting a second engine, so two copies never act on the router at the same time.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)                      # where config.py, monitor.py … live
ICONS = os.path.join(HERE, "icons")
VERSION = open(os.path.join(HERE, "VERSION")).read().strip() if os.path.exists(os.path.join(HERE, "VERSION")) else "dev"
APP_ID = "io.github.youssefabidi69.Celltamer"
XDG_DATA = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
XDG_CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
DATA = os.path.join(XDG_DATA, "celltamer")
AUTOSTART = os.path.join(XDG_CONFIG, "autostart", "celltamer.desktop")
OLD_DATA = os.path.join(XDG_DATA, "netpulse")                       # before the rename to Celltamer
OLD_AUTOSTART = os.path.join(XDG_CONFIG, "autostart", "netpulse.desktop")
STATE_FILE = os.path.join(DATA, "desktop.json")      # small UI-only settings (first run, hints shown)

sys.path.insert(0, APP_DIR)
if os.path.isdir(os.path.join(APP_DIR, "vendor")):   # tested copies of requests/httpx/dnspython shipped in the .deb
    sys.path.insert(1, os.path.join(APP_DIR, "vendor"))

DEBUG = bool(os.environ.get("CELLTAMER_DEBUG"))


def dbg(*a):
    if DEBUG:
        print("[desktop]", *a, file=sys.stderr, flush=True)


DOWN = {"wan", "lan", "dns", "captive"}
WARN = {"slow", "bad", "planned", "starting"}


# ---------------------------------------------------------------- helpers (no GTK)
def probe(port: int, timeout=1.5) -> dict | None:
    """Return Celltamer's state if a Celltamer is already answering on this port, else None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=timeout) as r:
            d = json.loads(r.read())
            return d if isinstance(d, dict) and "status" in d else None
    except Exception:
        return None


def post_json(base: str, path: str, body: dict, timeout=10) -> dict:
    req = urllib.request.Request(base.rstrip("/") + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def ui_state() -> dict:
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        return {}


def save_ui_state(**kw):
    d = ui_state()
    d.update(kw)
    os.makedirs(DATA, exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(d, f)


def old_data_dirs() -> list[str]:
    """Data folders from the Docker / git-clone setup that hold a config or database."""
    home = os.path.expanduser("~")
    seen, out = set(), []
    places = []
    for name in ("celltamer", "netpulse"):                         # new name, then the old NetPulse folders
        places += [f"Documents/{name}/data", f"{name}/data", f"Documents/{name}", name,
                   f"Documents/{name}-main/data", f"Downloads/{name}/data"]
    for d in places:
        p = os.path.realpath(os.path.join(home, d))
        if p in seen or p == os.path.realpath(DATA):
            continue
        seen.add(p)
        if any(os.path.isfile(os.path.join(p, f)) for f in ("celltamer.db", "netpulse.db", "config.json")):
            out.append(p)
    return out


def import_data(src: str) -> list[str]:
    os.makedirs(DATA, exist_ok=True)
    copied = []
    for name, dest in (("config.json", "config.json"), ("celltamer.db", "celltamer.db"),
                       ("netpulse.db", "celltamer.db"), ("towers.db", "towers.db")):
        s = os.path.join(src, name)
        if os.path.isfile(s) and not (dest == "celltamer.db" and dest in copied):
            shutil.copy2(s, os.path.join(DATA, dest))   # copy, never move: the old setup keeps working
            copied.append(dest)
    return copied


def migrate_from_netpulse():
    """The app was called NetPulse: move its desktop data folder and login entry to the new names (once)."""
    if os.path.isdir(OLD_DATA) and not os.path.exists(DATA):
        os.rename(OLD_DATA, DATA)                       # history, settings and router password come along
    if os.path.isfile(OLD_AUTOSTART):
        os.remove(OLD_AUTOSTART)
        set_autostart(True)


def autostart_enabled() -> bool:
    return os.path.isfile(AUTOSTART)


def set_autostart(on: bool):
    if not on:
        if os.path.isfile(AUTOSTART):
            os.remove(AUTOSTART)
        return
    os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
    exe = shutil.which("celltamer") or f"{sys.executable} {os.path.abspath(__file__)}"
    with open(AUTOSTART, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=Celltamer\n"
                "Comment=Watch the internet connection from the tray\n"
                f"Exec={exe} --hidden\nIcon=celltamer\nTerminal=false\n"
                "X-GNOME-Autostart-enabled=true\nX-GNOME-Autostart-Delay=10\n")


def notify(title: str, body: str, urgency="normal"):
    if shutil.which("notify-send"):
        icon = os.path.join(ICONS, "celltamer.svg")
        subprocess.Popen(["notify-send", "-a", "Celltamer", "-u", urgency, "-i", icon, title, body],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def fmt_dur(s: float) -> str:
    s = int(s)
    return f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def start_engine(port: int, lan: bool):
    os.environ["CELLTAMER_DATA"] = DATA
    os.makedirs(DATA, exist_ok=True)
    from server import Engine                     # imported late: config reads CELLTAMER_DATA at import
    return Engine(host="0.0.0.0" if lan else None, port=port).start()


# ---------------------------------------------------------------- headless
def run_headless(port: int, lan: bool):
    if probe(port):
        print(f"Celltamer is already running on port {port} — not starting a second copy.")
        return 1
    eng = start_engine(port, lan)
    print(f"Celltamer running — dashboard: {eng.url}  (data: {DATA})", flush=True)
    done = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, lambda *_: done.set())
    while not done.wait(1):
        pass
    eng.stop()
    return 0


# ---------------------------------------------------------------- GTK app
def run_gui(args):
    import gi
    gi.require_version("Gtk", "3.0")
    for v in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", v)
            break
        except ValueError:
            continue
    from gi.repository import Gio, GLib, Gtk, WebKit2

    Indicator = None
    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            Indicator = getattr(__import__("gi.repository", fromlist=[name]), name)
            break
        except (ValueError, ImportError, AttributeError):
            continue

    class App(Gtk.Application):
        def __init__(self):
            super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
            self.engine = None
            self.external = False
            self.base = f"http://127.0.0.1:{args.port}/"
            self.win = None
            self.ind = None
            self.last = None             # last /api/state
            self.down_since = None
            self._syncing = False
            self.started = False

        # -- life cycle
        def do_command_line(self, cl):
            argv = cl.get_arguments()[1:]
            hidden = "--hidden" in argv
            if not self.started:
                self.started = True
                self.boot(hidden)
            elif not hidden:
                self.show_window()       # launched again from the menu: bring the window back
            return 0

        def boot(self, hidden: bool):
            self.hold()                  # keep running while the window is hidden
            Gtk.Window.set_default_icon_name("celltamer")
            st = probe(args.port)
            if st:
                self.external = True     # Docker or another copy is already watching: just show it
            else:
                self.maybe_import()
                try:
                    self.engine = start_engine(args.port, args.lan)
                except OSError as e:
                    self.error(f"Port {args.port} is already used by another program.\n\n{e}\n\n"
                               "Close that program, or start Celltamer with another port:\n  celltamer --port 8770")
                    self.quit_all()
                    return
            if not ui_state().get("first_run_done"):
                set_autostart(True)      # a connection monitor is most useful when it always runs
                save_ui_state(first_run_done=True)
            self.make_tray()
            if not hidden or not self.ind:
                self.show_window()
            GLib.timeout_add_seconds(5, self.poll)
            GLib.timeout_add(800, self.poll)

        def quit_all(self, *_):
            if self.engine:
                self.engine.stop()
                self.engine = None
            if self.win:
                self.win.destroy()
            self.release()
            self.quit()

        # -- first run: bring data over from the Docker setup
        def maybe_import(self):
            if os.path.isfile(os.path.join(DATA, "config.json")) or ui_state().get("import_asked"):
                return
            dirs = old_data_dirs()
            save_ui_state(import_asked=True)
            if not dirs:
                return
            d = Gtk.MessageDialog(message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.YES_NO,
                                  text="Import your Celltamer history?")
            d.format_secondary_text(
                f"Found Celltamer data from your Docker setup in:\n{dirs[0]}\n\n"
                "Copy its settings (router password included) and history into the desktop app? "
                "The original files are left untouched.")
            if d.run() == Gtk.ResponseType.YES:
                got = import_data(dirs[0])
                notify("Celltamer", "Imported " + ", ".join(got) if got else "Nothing to import")
            d.destroy()

        def error(self, msg):
            d = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.OK, text="Celltamer")
            d.format_secondary_text(msg)
            d.run()
            d.destroy()

        # -- window
        def new_view(self, related=None):
            v = WebKit2.WebView.new_with_related_view(related) if related else WebKit2.WebView()
            s = v.get_settings()
            s.set_property("enable-developer-extras", bool(os.environ.get("CELLTAMER_DEVTOOLS")))
            s.set_property("user-agent", s.get_property("user-agent") + f" CelltamerDesktop/{VERSION}")
            v.connect("decide-policy", self.on_policy)
            v.connect("create", self.on_create)
            v.connect("load-failed", self.on_load_failed)
            v.connect("script-dialog", self.on_script_dialog)
            return v

        def on_script_dialog(self, view, dialog):
            """alert()/confirm() from the dashboard as Celltamer dialogs (instead of "JavaScript - http://…")."""
            T = WebKit2.ScriptDialogType
            kind = dialog.get_dialog_type()
            if kind not in (T.ALERT, T.CONFIRM):
                return False
            top = view.get_toplevel()
            d = Gtk.MessageDialog(transient_for=top if isinstance(top, Gtk.Window) else None, modal=True,
                                  message_type=Gtk.MessageType.QUESTION if kind == T.CONFIRM else Gtk.MessageType.INFO,
                                  buttons=Gtk.ButtonsType.OK_CANCEL if kind == T.CONFIRM else Gtk.ButtonsType.OK)
            msg = dialog.get_message()
            head, _, rest = msg.partition("? ")
            if rest:                       # "Switch to Active mode? Celltamer will…" → bold question + details
                d.set_property("text", head + "?")
                d.format_secondary_text(rest)
            else:
                d.set_property("text", msg)
            d.set_title("Celltamer")
            ok = d.run() == Gtk.ResponseType.OK
            d.destroy()
            if kind == T.CONFIRM:
                dialog.confirm_set_confirmed(ok)
            return True

        def show_window(self, *_):
            if self.win:
                self.win.present()
                return
            self.win = Gtk.ApplicationWindow(application=self, title="Celltamer")
            self.win.set_default_size(1280, 860)
            self.win.set_icon_name("celltamer")
            self.view = self.new_view()
            self.view.get_context().connect("download-started", self.on_download)
            self.win.add(self.view)
            self.win.connect("delete-event", self.on_close)
            self.win.connect("key-press-event", self.on_key)
            self.view.load_uri(self.base)
            self.win.show_all()

        def on_key(self, w, ev):
            from gi.repository import Gdk
            ctrl = ev.state & Gdk.ModifierType.CONTROL_MASK
            alt = ev.state & Gdk.ModifierType.MOD1_MASK
            k = Gdk.keyval_name(ev.keyval)
            if ctrl and k in ("r", "R") or k == "F5":
                self.view.reload()
            elif ctrl and k in ("q", "Q"):
                self.quit_all()
            elif alt and k == "Left" or k == "BackSpace" and ctrl:
                self.view.go_back()
            elif alt and k == "Home":
                self.view.load_uri(self.base)
            else:
                return False
            return True

        def on_close(self, *_):
            if not self.ind:             # no tray on this desktop: closing quits
                self.quit_all()
                return True
            self.win.hide()
            if not ui_state().get("tray_hint_shown"):
                save_ui_state(tray_hint_shown=True)
                notify("Celltamer is still running",
                       "It keeps watching your connection from the tray. Use the tray icon → Quit Celltamer to stop it.")
            return True

        def on_load_failed(self, view, event, uri, err):
            dbg("load failed", uri, err.domain, err.code, err.message)
            # Only a real connection error is retried (engine still starting, Docker restarting).
            # A download or a cancelled load also "fails" — retrying those would download again and again.
            if (uri.startswith(self.base) and "/api/" not in uri
                    and err.domain == GLib.quark_to_string(WebKit2.network_error_quark())
                    and err.code != WebKit2.NetworkError.CANCELLED):
                GLib.timeout_add(1500, lambda: (view.load_uri(uri), False)[1])
                return True
            return False

        def local(self, uri: str) -> bool:
            return uri.startswith(self.base) or uri.startswith("about:") or uri.startswith("data:") or uri.startswith("blob:")

        def open_external(self, uri):
            try:
                Gtk.show_uri_on_window(self.win, uri, Gtk.get_current_event_time())
            except Exception:
                subprocess.Popen(["xdg-open", uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def on_policy(self, view, decision, kind):
            T = WebKit2.PolicyDecisionType
            if DEBUG:
                r = decision.get_response() if kind == T.RESPONSE else decision.get_navigation_action().get_request()
                dbg("policy", kind.value_nick, r.get_uri())
            if kind in (T.NAVIGATION_ACTION, T.NEW_WINDOW_ACTION):
                uri = decision.get_navigation_action().get_request().get_uri()
                if not self.local(uri):
                    if decision.get_navigation_action().is_user_gesture() or kind == T.NEW_WINDOW_ACTION:
                        self.open_external(uri)
                        decision.ignore()
                        return True
                    return False       # map tiles and other sub-loads are not navigations
            elif kind == T.RESPONSE:
                resp = decision.get_response()
                cd = ""
                try:
                    cd = resp.get_http_headers().get_one("Content-Disposition") or ""
                except Exception:
                    pass
                if "attachment" in cd or not decision.is_mime_type_supported():
                    decision.download()
                    return True
            return False

        def on_create(self, view, action):
            """window.open / target=_blank to a Celltamer page (e.g. the ISP report) → its own window."""
            uri = action.get_request().get_uri()
            if not self.local(uri):
                self.open_external(uri)
                return None
            w = Gtk.Window(title="Celltamer")
            w.set_default_size(1000, 800)
            w.set_transient_for(None)
            v = self.new_view(view)
            v.connect("ready-to-show", lambda *_: w.show_all())
            v.connect("close", lambda *_: w.destroy())
            w.add(v)
            return v

        def on_download(self, ctx, dl):
            dbg("download started", dl.get_request().get_uri())
            folder = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
            if not folder or not os.path.isdir(folder):
                dl_dir = os.path.expanduser("~/Downloads")
                folder = dl_dir if os.path.isdir(dl_dir) else os.path.expanduser("~")

            def decide(d, name):
                base, ext = os.path.splitext(name or "celltamer-download")
                path, i = os.path.join(folder, base + ext), 1
                while os.path.exists(path):
                    path, i = os.path.join(folder, f"{base} ({i}){ext}"), i + 1
                d.set_destination(GLib.filename_to_uri(path, None))
                d._np_path = path
                return True

            dl.connect("decide-destination", decide)
            dl.connect("finished", lambda d: notify("Saved", getattr(d, "_np_path", "Downloads")))
            dl.connect("failed", lambda d, e: notify("Download failed", e.message))

        # -- tray
        def make_tray(self):
            if not Indicator:
                return
            ind = Indicator.Indicator.new("celltamer", "celltamer-off", Indicator.IndicatorCategory.APPLICATION_STATUS)
            ind.set_icon_theme_path(ICONS)
            ind.set_status(Indicator.IndicatorStatus.ACTIVE)
            ind.set_title("Celltamer")
            m = Gtk.Menu()
            self.m_status = Gtk.MenuItem(label="Starting…")
            self.m_status.set_sensitive(False)
            m.append(self.m_status)
            m.append(Gtk.SeparatorMenuItem())
            it = Gtk.MenuItem(label="Open Celltamer")
            it.connect("activate", self.show_window)
            m.append(it)
            ind.set_secondary_activate_target(it)       # middle-click opens the window
            self.m_passive = Gtk.RadioMenuItem(label="👁  Passive — observe only")
            self.m_active = Gtk.RadioMenuItem(label="⚡  Active — auto-recovery", group=self.m_passive)
            self.m_passive.connect("toggled", self.on_mode, "passive")
            self.m_active.connect("toggled", self.on_mode, "active")
            m.append(Gtk.SeparatorMenuItem())
            m.append(self.m_passive)
            m.append(self.m_active)
            m.append(Gtk.SeparatorMenuItem())
            self.m_auto = Gtk.CheckMenuItem(label="Start when I log in")
            self.m_auto.set_active(autostart_enabled())
            self.m_auto.connect("toggled", lambda w: set_autostart(w.get_active()))
            m.append(self.m_auto)
            if self.external:
                info = Gtk.MenuItem(label="Engine: running in Docker")
                info.set_sensitive(False)
                m.append(info)
            q = Gtk.MenuItem(label="Quit Celltamer")
            q.connect("activate", self.quit_all)
            m.append(q)
            m.show_all()
            ind.set_menu(m)
            self.ind = ind

        def on_mode(self, item, mode):
            if self._syncing or not item.get_active():
                return
            if mode == "active":
                d = Gtk.MessageDialog(message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.YES_NO,
                                      text="Switch to Active mode?")
                d.format_secondary_text("Celltamer will reconnect or restart the router by itself when the line "
                                        "fails or gets very slow, and try to keep you off the crowded B20 band.")
                ok = d.run() == Gtk.ResponseType.YES
                d.destroy()
                if not ok:
                    self.sync_mode((self.last or {}).get("mode", "passive"))
                    return

            def work():
                try:
                    post_json(self.base, "/api/settings", {"mode": mode})
                except Exception as e:
                    GLib.idle_add(notify, "Could not change mode", str(e))
                GLib.idle_add(self.poll)
            threading.Thread(target=work, daemon=True).start()

        def sync_mode(self, mode):
            if not self.ind:
                return
            self._syncing = True
            (self.m_active if mode == "active" else self.m_passive).set_active(True)
            self._syncing = False

        # -- status polling (off the GTK thread)
        def poll(self):
            def work():
                st = probe(args.port, timeout=4)
                GLib.idle_add(self.apply, st)
            threading.Thread(target=work, daemon=True).start()
            return True

        def apply(self, st):
            prev = (self.last or {}).get("status")
            self.last = st
            if not st:
                icon, text = "celltamer-off", "Celltamer engine not reachable"
            else:
                s = st.get("status")
                ping = (st.get("stats") or {}).get("ping")
                icon = "celltamer-down" if s in DOWN else "celltamer-warn" if s in WARN else "celltamer-ok"
                text = st.get("headline", s) + (f" · {round(ping)} ms" if ping is not None and s not in DOWN else "")
                text += " · " + ("Active" if st.get("mode") == "active" else "Passive")
                self.sync_mode(st.get("mode", "passive"))
                self.alert(prev, s, st)
            if self.ind:
                self.ind.set_icon_full(icon, text)
                self.m_status.set_label(text)
                self.ind.set_title("Celltamer — " + text)
            return False

        def alert(self, prev, s, st):
            if prev is None:
                return
            if s in DOWN and prev not in DOWN:
                self.down_since = time.time()
                notify("Internet problem", st.get("headline", s) + (
                    " — Celltamer will try to fix it." if st.get("mode") == "active"
                    else " — Passive mode: Celltamer is only observing."), "critical")
            elif s not in DOWN and prev in DOWN and self.down_since:
                notify("Internet is back", f"Down for {fmt_dur(time.time() - self.down_since)}")
                self.down_since = None

    app = App()
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (app.quit_all(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (app.quit_all(), False)[1])
    return app.run([sys.argv[0]] + (["--hidden"] if args.hidden else []))


def main():
    p = argparse.ArgumentParser(prog="celltamer", description="Celltamer — internet connection monitor")
    p.add_argument("--hidden", action="store_true", help="start in the tray without opening the window")
    p.add_argument("--headless", action="store_true", help="no window or tray: just run the monitor")
    p.add_argument("--lan", action="store_true", help="let other devices on your network open the dashboard")
    p.add_argument("--port", type=int, default=int(os.environ.get("CELLTAMER_PORT", 8765)))
    p.add_argument("--version", action="version", version=f"Celltamer {VERSION}")
    args = p.parse_args()
    try:
        migrate_from_netpulse()
    except OSError as e:
        print("Could not move the old NetPulse data:", e, file=sys.stderr)
    if args.headless or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return run_headless(args.port, args.lan)
    return run_gui(args)


if __name__ == "__main__":
    sys.exit(main())
