"""The click-through text over the game, and the box for typing a reply."""
import time
from datetime import datetime

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell as Layer
except (ValueError, ImportError):
    Layer = None

from . import hud  # noqa: E402
from .translate import LANGUAGES  # noqa: E402

CSS = b"""
.dt-preview { background: #2a3b28; border-radius: 6px; padding: 0 10px; }
window.dt-clear { background: transparent; }
.dt-line { color: #f1efe8; font-weight: 600;
  text-shadow: 1px 1px 1px #000, -1px 1px 1px #000, 1px -1px 1px #000, -1px -1px 1px #000, 0 2px 4px #000; }
.dt-reply { background: rgba(10, 13, 16, 0.93); border: 1px solid #f0b44c; border-radius: 8px; padding: 10px; }
.dt-reply label { color: #f1efe8; }
"""


def load_css():
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def _screen_size() -> tuple[int, int]:
    display = Gdk.Display.get_default()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    area = monitor.get_geometry()
    return area.width, area.height


def _float_window(namespace: str, keyboard: bool) -> Gtk.Window:
    """A transparent window above everything, fullscreen games included."""
    layered = Layer is not None and Layer.is_supported()
    window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL if layered or keyboard else Gtk.WindowType.POPUP)
    window.get_style_context().add_class("dt-clear")
    window.set_decorated(False)
    window.set_app_paintable(True)
    visual = window.get_screen().get_rgba_visual()
    if visual:
        window.set_visual(visual)
    if layered:
        Layer.init_for_window(window)
        Layer.set_namespace(window, namespace)
        Layer.set_layer(window, Layer.Layer.OVERLAY)
        Layer.set_exclusive_zone(window, -1)
        Layer.set_anchor(window, Layer.Edge.LEFT, True)
        Layer.set_anchor(window, Layer.Edge.BOTTOM, True)
        Layer.set_keyboard_mode(window, Layer.KeyboardMode.EXCLUSIVE if keyboard else Layer.KeyboardMode.NONE)
    else:
        window.set_keep_above(True)
        window.set_accept_focus(keyboard)
    window.dt_layered = layered
    return window


def _place(window: Gtk.Window, x: int, y: int):
    """Put the window's bottom-left corner here, y counted up from the bottom of the screen."""
    if window.dt_layered:
        Layer.set_margin(window, Layer.Edge.LEFT, x)
        Layer.set_margin(window, Layer.Edge.BOTTOM, y)
    else:
        window.move(x, _screen_size()[1] - y - window.get_size()[1])


HISTORY_SECONDS = 20  # the history panel hides itself after this


def sized(markup: str, points: float) -> str:
    return f'<span size="{int(points * 1000)}">{markup}</span>'


class Overlay:
    def __init__(self, config):
        self.config, self.chat = config, hud.ChatBox()
        self._rows: dict[int, tuple[Gtk.Label, str, float]] = {}
        self._next = 0
        self._history_until = 0.0  # while shown, the history panel takes the live lines' place
        self.window = _float_window("dota-translator", keyboard=False)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.past = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        outer.pack_start(self.past, False, False, 0)
        outer.pack_start(self.box, False, False, 0)
        self.window.add(outer)
        outer.show()
        self.box.show()
        self.window.connect("realize", self._click_through)
        self.window.connect("size-allocate", self._click_through)
        GLib.timeout_add(500, self._expire)

    def _click_through(self, window, *_):
        window.input_shape_combine_region(cairo.Region())

    def line(self, row: int | None, speaker, channel: str, text: str, note: str = "", pending=False) -> int:
        """Add a chat line, or rewrite the given one."""
        esc = GLib.markup_escape_text
        name, colour = speaker
        tag = "[Allies] " if channel == "team" else ""
        body = f"<i>{esc(text)}</i>" if pending else esc(text)
        if note:
            body += f' <span weight="normal" alpha="75%" size="88%">({esc(note)})</span>'
        return self._put(row, f'{tag}<span foreground="{colour}">{esc(name)}</span>: {body}')

    @property
    def showing_history(self) -> bool:
        return self._history_until > 0

    def history(self, entries):
        """Lines shown earlier, oldest first: (time, speaker or None for ours, channel, text, note)."""
        esc = GLib.markup_escape_text
        for child in self.past.get_children():
            child.destroy()
        lines = ['<span foreground="#f0b44c">Recent translations</span>']
        for when, speaker, channel, text, note in entries:
            stamp = f'<span weight="normal" alpha="70%">{datetime.fromtimestamp(when):%H:%M}</span> '
            where = "Allies" if channel == "team" else "All"
            if speaker is None:
                who = f'<span foreground="#f0b44c">[You to {where}]</span>'
            else:
                tag = "[Allies] " if channel == "team" else ""
                who = f'{tag}<span foreground="{speaker[1]}">{esc(speaker[0])}</span>'
            body = esc(text)
            if note:
                body += f' <span weight="normal" alpha="75%" size="88%">({esc(note)})</span>'
            lines.append(f"{stamp}{who}: {body}")
        for markup in lines:
            label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            label.get_style_context().add_class("dt-line")
            label.dt_markup = markup
            self.past.pack_start(label, False, False, 0)
        self._history_until = time.monotonic() + HISTORY_SECONDS
        self.refresh()

    def hide_history(self):
        self._history_until = 0.0
        self.refresh()

    def notice(self, text: str):
        self._put(None, f'<span foreground="#f0b44c">{GLib.markup_escape_text(text)}</span>')

    def _put(self, row, markup) -> int:
        label = self._rows[row][0] if row in self._rows else None
        if label is None:
            row, self._next = self._next, self._next + 1
            label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            label.get_style_context().add_class("dt-line")
            self.box.pack_start(label, False, False, 0)
        label.show()
        self._rows[row] = (label, markup, time.monotonic() + hud.seconds_on_screen(self.config, self.chat))
        while len(self._rows) > self.config["max_lines"]:
            self._drop(min(self._rows))
        self.refresh()
        return row

    def remove(self, row: int):
        if row in self._rows:
            self._drop(row)
            self.refresh()

    def _drop(self, row):
        self._rows.pop(row)[0].destroy()

    def _expire(self):
        now = time.monotonic()
        old = [row for row, (_label, _markup, until) in self._rows.items() if until < now]
        for row in old:
            self._drop(row)
        if self._history_until and self._history_until < now:
            self._history_until = 0.0
            old = True
        if old:
            self.refresh()
        return True

    def refresh(self):
        history = self.showing_history
        if not self._rows and not history:
            self.window.hide()
            return
        self.past.set_visible(history)
        self.box.set_visible(not history)
        if history:
            for label in self.past.get_children():
                label.set_markup(sized(label.dt_markup, self.config["font_size"]))
                label.show()
        for label, markup, _until in self._rows.values():
            label.set_markup(sized(markup, self.config["font_size"]))
        x, y, width = hud.overlay_place(self.config, self.chat, *_screen_size())
        _place(self.window, x, y)
        for box in (self.box, self.past):
            box.set_size_request(width, -1)  # fixed, or wrapping labels collapse to a column
        self.window.show()
        self.window.resize(width, 1)  # as low as the text allows


class ReplyBox:
    """Enter sends, Escape cancels, Tab switches team/all, Up/Down changes the language."""

    def __init__(self, config, overlay, on_send):
        self.config, self.overlay, self.on_send = config, overlay, on_send
        self.channel, self.lang = "team", "ru"
        self.window = _float_window("dota-translator-reply", keyboard=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.get_style_context().add_class("dt-reply")
        self.title = Gtk.Label(xalign=0)
        self.entry = Gtk.Entry(width_chars=56, max_length=200)
        self.entry.connect("activate", self._send)
        self.window.connect("key-press-event", self._key)
        self.window.connect("delete-event", lambda *_: self.window.hide() or True)
        box.add(self.title)
        box.add(self.entry)
        self.window.add(box)
        box.show_all()

    def open(self, channel: str, lang: str):
        self.channel, self.lang = channel, lang
        self.entry.set_text("")
        self._label()
        _place(self.window, *hud.reply_place(self.config, self.overlay.chat, *_screen_size()))
        self.window.show()
        self.window.present()
        self.entry.grab_focus()

    def _label(self):
        where = "Allies" if self.channel == "team" else "All"
        self.title.set_markup(f"<b>To {where}</b>, in <b>{LANGUAGES.get(self.lang, self.lang)}</b>"
                              "   <small>Enter send · Tab team/all · ↑↓ language · Esc cancel</small>")

    def _key(self, _window, event):
        if event.keyval == Gdk.KEY_Escape:
            self.window.hide()
        elif event.keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            self.channel = "all" if self.channel == "team" else "team"
        elif event.keyval in (Gdk.KEY_Up, Gdk.KEY_Down):
            codes = list(LANGUAGES)
            at = codes.index(self.lang) if self.lang in codes else 0
            self.lang = codes[(at + (1 if event.keyval == Gdk.KEY_Down else -1)) % len(codes)]
        else:
            return False
        self._label()
        return True

    def _send(self, _entry):
        text = self.entry.get_text().strip()
        self.window.hide()
        if text:
            self.on_send(text, self.channel, self.lang)
