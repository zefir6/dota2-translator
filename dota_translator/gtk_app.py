"""Linux front end: GTK 3 and layer-shell."""
import os
import sys

if "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "") and os.environ.get("DISPLAY"):
    # GNOME has no layer-shell, and a plain Wayland window cannot place itself: go through X11
    os.environ.setdefault("GDK_BACKEND", "x11")

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from . import send, update  # noqa: E402
from .core import Core  # noqa: E402
from .overlay import Overlay, ReplyBox, load_css  # noqa: E402
from .settings import SettingsWindow  # noqa: E402

APP_ID = "io.github.dota_translator"


def call(fn, *args):
    GLib.idle_add(lambda: fn(*args) and False)


class App(Gtk.Application):
    def __init__(self, config):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.config = config
        self.settings = None
        self.restart = False

    def do_startup(self):
        Gtk.Application.do_startup(self)
        # Only the first copy gets here, so nobody is using the files
        if update.apply():
            update.start_again(sys.argv[1:])
        load_css()
        self.overlay = Overlay(self.config)
        self.core = Core(self.config, call, self.overlay, self.deliver)
        self.reply_box = ReplyBox(self.config, self.overlay, self.core.reply)
        self.hold()  # keep running with no window open
        self.core.connect()
        self.core.watch_updates(self.ask_update)

    def do_shutdown(self):
        self.core.close()
        Gtk.Application.do_shutdown(self)

    def do_command_line(self, command_line):
        args = command_line.get_arguments()[1:]
        if "reply" in args:
            self.reply_box.open("all" if "--all" in args else "team", self.core.reply_language())
        elif "history" in args:
            self.core.toggle_history()
        elif "demo" in args:
            self.core.sample()
        elif "quit" in args:
            self.quit()
        elif "--hidden" not in args:
            self.show_settings()
        return 0

    def show_settings(self):
        if self.settings is None:
            self.settings = SettingsWindow(self)
            self.settings.connect("destroy", lambda *_: setattr(self, "settings", None))
        self.settings.present()

    def ask_update(self):
        dialog = Gtk.MessageDialog(title="Dota Translator", transient_for=self.settings,
                                   message_type=Gtk.MessageType.QUESTION, text=self.core.updater.text,
                                   secondary_text="Do you want to update?")
        dialog.add_buttons("Not now", Gtk.ResponseType.CANCEL, self.core.update_label(), Gtk.ResponseType.ACCEPT)

        def answered(_dialog, response):
            dialog.destroy()
            if response == Gtk.ResponseType.ACCEPT:
                self.core.update(self.restart_for_update)
        dialog.connect("response", answered)
        dialog.present()

    def restart_for_update(self):
        self.restart = True
        self.quit()

    def deliver(self, text, channel):
        if not send.copy(text):
            return f"Could not copy (is wl-clipboard installed?): {text}"
        if self.config["send_mode"] == "keys":
            if send.press_keys(channel):
                return ""
            return f"Dota was not in front. Copied, paste with Ctrl+V: {text}"
        return f"Copied, paste with Ctrl+V: {text}"


def run(config, argv) -> int:
    app = App(config)
    code = app.run([sys.argv[0], *argv])
    if app.restart:
        update.start_again([])
    return code
