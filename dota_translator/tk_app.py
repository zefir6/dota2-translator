"""Windows and macOS front end: Tk, which comes with Python."""
import json
import logging
import queue
import re
import sys
import threading
import time
import tkinter as tk
import webbrowser
import urllib.request
from datetime import datetime
from pathlib import Path
from tkinter import filedialog
from tkinter import font as tkfont
from tkinter import ttk

from . import hud, local, shortcuts, update
from .core import Core
from .translate import ENGINES, LANGUAGES, MORE_MODELS, clean_key, find_local_servers, no_models_help, wrong_key

if sys.platform == "darwin":
    from . import mac as native
else:
    from . import win32 as native

log = logging.getLogger(__name__)
CLEAR = "#010101"  # drawn as a hole; near black, so the text outline blends into it
TEXT, DIM, GOLD = "#f1efe8", "#b9b7b0", "#f0b44c"
HISTORY_SECONDS = 20  # the history panel hides itself after this


def split_words(text: str) -> list[str]:
    """Pieces a line may break between: words, and each CJK character."""
    return re.findall(r"[　-鿿豈-﫿＀-￯]|[^\s　-鿿豈-﫿＀-￯]+\s*|\s+",
                      text)


class Overlay:
    def __init__(self, root, config):
        self.config, self._rows, self._next, self.chat = config, {}, 0, hud.ChatBox()
        self._history, self._history_until = [], 0.0  # while shown, the history takes the live lines' place
        self.window = tk.Toplevel(root, bg=CLEAR)
        self.window.overrideredirect(True)
        self.canvas = tk.Canvas(self.window, bg=CLEAR, highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill="both", expand=True)
        native.make_overlay(self.window, CLEAR)
        native.hide_overlay(self.window)
        self.bold = tkfont.Font(root, family=native.FONT, weight="bold")
        self.italic = tkfont.Font(root, family=native.FONT, weight="bold", slant="italic")
        self.small = tkfont.Font(root, family=native.FONT)
        self._expire()

    def line(self, row, speaker, channel, text, note="", pending=False) -> int:
        name, colour = speaker
        parts = [("[Allies] ", TEXT, self.bold)] if channel == "team" else []
        parts += [(name, colour, self.bold), (": ", TEXT, self.bold), (text, TEXT, self.italic if pending else self.bold)]
        if note:
            parts.append((f" ({note})", DIM, self.small))
        return self._put(row, parts)

    def notice(self, text):
        self._put(None, [(text, GOLD, self.bold)])

    @property
    def showing_history(self) -> bool:
        return self._history_until > 0

    def history(self, entries):
        """Lines shown earlier, oldest first: (time, speaker or None for ours, channel, text, note)."""
        key = self.config["shortcuts"]["history"]
        self._history = [[("Recent translations", GOLD, self.bold), (f"   {key} hides them", DIM, self.small)]]
        for when, speaker, channel, text, note in entries:
            parts = [(f"{datetime.fromtimestamp(when):%H:%M} ", DIM, self.small)]
            if speaker is None:
                parts.append((f"[You to {'Allies' if channel == 'team' else 'All'}]", GOLD, self.bold))
            else:
                parts += [("[Allies] ", TEXT, self.bold)] if channel == "team" else []
                parts.append((speaker[0], speaker[1], self.bold))
            parts.append((f": {text}", TEXT, self.bold))
            if note:
                parts.append((f" ({note})", DIM, self.small))
            self._history.append(parts)
        self._history_until = time.monotonic() + HISTORY_SECONDS
        self.refresh()

    def hide_history(self):
        self._history_until = 0.0
        self.refresh()

    def _put(self, row, parts) -> int:
        if row not in self._rows:
            row, self._next = self._next, self._next + 1
        self._rows[row] = (parts, time.monotonic() + hud.seconds_on_screen(self.config, self.chat))
        while len(self._rows) > self.config["max_lines"]:
            del self._rows[min(self._rows)]
        self.refresh()
        return row

    def remove(self, row):
        if self._rows.pop(row, None):
            self.refresh()

    def _expire(self):
        now = time.monotonic()
        old = [r for r, (_parts, until) in self._rows.items() if until < now]
        for row in old:
            del self._rows[row]
        if self._history_until and self._history_until < now:
            self._history_until = 0.0
            old = True
        if old:
            self.refresh()
        self.window.after(500, self._expire)

    def refresh(self):
        self.canvas.delete("all")
        lines = self._history if self.showing_history else [parts for _row, (parts, _until) in
                                                            sorted(self._rows.items())]
        if not lines:
            native.hide_overlay(self.window)
            return
        self.resize_fonts()
        area_x, area_y, area_w, area_h = native.game_area(self.window)
        left, bottom, width = hud.overlay_place(self.config, self.chat, area_w, area_h)
        step, y = self.bold.metrics("linespace"), 2
        for parts in lines:
            y = self.draw(self.canvas, parts, y, width, step) + 2
        self.window.geometry(f"{width}x{y}+{area_x + left}+{area_y + area_h - bottom - y}")
        native.show_overlay(self.window)

    def resize_fonts(self):
        size = self.config["font_size"]
        for face, points in ((self.bold, size), (self.italic, size), (self.small, round(size * 0.88))):
            face.configure(size=points)

    def draw(self, canvas, parts, y, width, step) -> int:
        """One chat line, wrapped. Returns where the next one starts."""
        x = 2
        for text, colour, face in parts:
            for word in split_words(text):
                w = face.measure(word)
                if x > 2 and x + face.measure(word.rstrip()) > width - 4:
                    x, y = 2, y + step
                    word = word.lstrip()
                    w = face.measure(word)
                base = y + self.bold.metrics("ascent") - face.metrics("ascent")
                for dx, dy in ((-1, -1), (1, -1), (-1, 1), (1, 1), (0, 2)):
                    canvas.create_text(x + dx, base + dy, text=word, font=face, fill="#000000", anchor="nw")
                canvas.create_text(x, base, text=word, font=face, fill=colour, anchor="nw")
                x += w
        return y + step


class ReplyBox:
    """Enter sends, Escape cancels, Tab switches team/all, Up/Down changes the language."""

    def __init__(self, root, config, overlay, on_send):
        self.config, self.overlay, self.on_send = config, overlay, on_send
        self.channel, self.lang, self.game = "team", "ru", None
        self.window = tk.Toplevel(root, bg="#0a0d10", highlightthickness=1, highlightbackground=GOLD,
                                  highlightcolor=GOLD, padx=10, pady=8)
        native.no_frame(self.window)
        self.window.attributes("-topmost", True)
        self.window.withdraw()
        self.title = tk.Label(self.window, bg="#0a0d10", fg=TEXT, anchor="w", font=(native.FONT, 10))
        self.title.pack(fill="x")
        self.entry = tk.Entry(self.window, width=64, font=(native.FONT, 12))
        self.entry.pack(fill="x", pady=(6, 0))
        for key, action in (("<Return>", self._send), ("<Escape>", lambda: self.close()), ("<Tab>", self._channel),
                            ("<Up>", lambda: self._language(-1)), ("<Down>", lambda: self._language(1))):
            self.entry.bind(key, lambda _event, a=action: a() or "break")

    def open(self, channel, lang):
        if self.window.state() == "withdrawn":
            self.game = native.foreground()
        self.channel, self.lang = channel, lang
        self.entry.delete(0, "end")
        self._label()
        area_x, area_y, width, height = native.game_area(self.window)
        x, up = hud.reply_place(self.config, self.overlay.chat, width, height)
        self.window.update_idletasks()
        self.window.geometry(f"+{area_x + x}+{area_y + height - up - self.window.winfo_reqheight()}")
        self.window.deiconify()
        self.window.lift()
        self.window.update_idletasks()
        native.take_focus(self.window)
        self.entry.focus_force()

    def close(self):
        self.window.withdraw()
        native.activate(self.game)

    def _label(self):
        where = "Allies" if self.channel == "team" else "All"
        self.title.configure(text=f"To {where}, in {LANGUAGES.get(self.lang, self.lang)}"
                                  "    Enter send · Tab team/all · ↑↓ language · Esc cancel")

    def _channel(self):
        self.channel = "all" if self.channel == "team" else "team"
        self._label()

    def _language(self, by):
        codes = list(LANGUAGES)
        self.lang = codes[((codes.index(self.lang) if self.lang in codes else 0) + by) % len(codes)]
        self._label()

    def _send(self):
        text = self.entry.get().strip()[:200]
        self.close()
        if text:
            self.on_send(text, self.channel, self.lang)


class Settings:
    def __init__(self, app):
        self.app, self.core, self.config, self._loading = app, app.core, app.config, False
        self.window = tk.Toplevel(app.root)
        self.window.title("Dota Translator")
        self.window.resizable(False, False)
        outer = ttk.Frame(self.window, padding=14)
        outer.pack(fill="both", expand=True)
        self.status = ttk.Label(outer, wraplength=520)
        self.status.pack(anchor="w", pady=(0, 10))
        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill="both", expand=True)
        ttk.Button(outer, text="Quit Dota Translator", command=app.quit).pack(anchor="e", pady=(10, 0))
        self._page("Translation")
        self._combo("Translate into", "target", LANGUAGES)
        self.known = self._entry("Languages I read", self._known_changed)
        self.known.set(", ".join(self.config["known"]))
        self._combo("Reply in", "reply_lang", {"auto": "Same language they last used", **LANGUAGES})
        self._combo("Engine", "engine", {k: e.label for k, e in ENGINES.items()}, self._show_engine)
        self.note = self._wide(ttk.Label(self.grid, wraplength=520, foreground="#666666"))
        self.link = self._link("", lambda: ENGINES[self.config["engine"]].key_url)

        # The model run on this PC
        first = self._row
        self.local_info = self._wide(ttk.Label(self.grid, wraplength=520))
        self.local_model = ttk.Combobox(self.grid, state="readonly")
        self.local_device = ttk.Combobox(self.grid, state="readonly")
        self._add("Model", self.local_model)
        self._add("Run on", self.local_device)
        self.local_model.bind("<<ComboboxSelected>>", lambda _event: self._local_chosen("model"))
        self.local_device.bind("<<ComboboxSelected>>", lambda _event: self._local_chosen("device"))
        self.local_keys = {"model": [], "device": []}  # the ids behind each combo's lines
        buttons = ttk.Frame(self.grid)
        self.local_action = ttk.Button(buttons, command=lambda: local.press(self.core.local))
        self.local_bar = ttk.Progressbar(buttons, maximum=1.0, length=240)
        self.local_remove = ttk.Button(buttons, text="Remove download", command=self._local_remove)
        self.local_action.pack(side="left")
        self.local_bar.pack(side="left", fill="x", expand=True, padx=8)
        self.local_remove.pack(side="left")
        self._wide(buttons)
        self.local_state = self._wide(ttk.Label(self.grid, wraplength=520))
        self.local_rows = [c for c in self.grid.winfo_children() if first <= int(c.grid_info()["row"]) < self._row]
        self.fields = {"key": self._entry("API key", lambda: self._engine_changed("key"), show="•"),
                       "model": tk.StringVar(self.window)}
        self.key_rows = self.grid.grid_slaves(row=self._row - 1)
        self.model = ttk.Combobox(self.grid, textvariable=self.fields["model"])
        self.fields["model"].trace_add("write", lambda *_: self._engine_changed("model"))
        self.model.bind("<<ComboboxSelected>>", lambda _event: self._model_picked())
        self._more = []  # the server's other models, behind MORE_MODELS
        self._add("Model", self.model)
        self.model_rows = self.grid.grid_slaves(row=self._row - 1)
        self.other_address = tk.BooleanVar(self.window)
        self.other_check = self._wide(ttk.Checkbutton(
            self.grid, text="Use a different server address (a proxy, for example)", variable=self.other_address,
            command=lambda: self._show_engine(keep_result=True)))
        self.fields["base_url"] = self._entry("Server address", lambda: self._engine_changed("base_url"))
        self.url_rows = self.grid.grid_slaves(row=self._row - 1)
        self.fallback = self._check("If the engine fails, send the line to Google Translate instead", "google_fallback")
        self.test_button = self._wide(ttk.Button(self.grid, command=self._test))
        self.result = self._wide(ttk.Label(self.grid, wraplength=520))

        self._page("Overlay")
        self._check("Place it just above Dota's own chat", "auto_position", self._placed)
        first = self._row
        self._scale("Distance from left (%)", "x")
        self._scale("Height from bottom (%)", "y")
        self.place_rows = [c for c in self.grid.winfo_children() if int(c.grid_info()["row"]) >= first]
        self._scale("Text size", "font_size")
        self.preview = self._wide(tk.Canvas(self.grid, height=84, bg="#2a3b28", highlightthickness=0))
        self.preview.grid(sticky="ew")
        self.preview.bind("<Configure>", lambda _event: self._shown())
        self._check((f"Keep lines a little longer than Dota's own chat: {hud.DURATION_FACTOR:g} × "
                     f"{app.overlay.chat.fade:g} = {hud.auto_seconds(app.overlay.chat):g} seconds"), "auto_duration",
                    self._placed)
        first = self._row
        self._scale("Seconds on screen", "duration")
        self.time_rows = self.grid.grid_slaves(row=first)
        self._check("Show the original next to the translation", "show_original")
        self._check("Show which language it was in", "show_language")
        self._wide(ttk.Button(self.grid, text="Show sample lines", command=self.core.sample))

        self._page("Replies")
        self._check("Use these shortcuts while Dota is in front", "hotkeys")
        self.shortcut_fields = {action: self._shortcut(label, action) for action, label in shortcuts.LABELS.items()}
        self._wide(ttk.Button(self.grid, text="Default shortcuts", command=self._default_shortcuts))
        self.shortcut_note = self._wide(ttk.Label(self.grid, wraplength=520, foreground="#666666",
                                                  text="Click a box, then press the keys. Esc keeps the old one."))
        self._combo("After translating", "send_mode", {
            "clipboard": "Copy it, I paste it myself", "keys": "Paste and send it in Dota (presses keys)"},
            lambda: self.config["send_mode"] == "keys" and native.may_press_keys())

        self._page("Dota 2")
        self.dota_info = self._wide(ttk.Label(self.grid, wraplength=520))
        self.dota_manual = tk.BooleanVar(self.window, bool(self.config["dota_dir"]))
        self._wide(ttk.Checkbutton(self.grid, text="Choose the folder myself", variable=self.dota_manual,
                                   command=self._dota_manual))
        box = ttk.Frame(self.grid)
        self.dota_dir = tk.StringVar(self.window, self.config["dota_dir"])
        ttk.Entry(box, textvariable=self.dota_dir).pack(side="left", fill="x", expand=True)
        ttk.Button(box, text="Browse…", command=self._browse_dota).pack(side="left", padx=(8, 0))
        self._add("Folder", box)
        self.dota_rows = self.grid.grid_slaves(row=self._row - 1)
        self.dota_dir.trace_add("write", lambda *_: self.core.set_dota_dir(self.dota_dir.get().strip()))

        self._page("About")
        self.version = self._wide(ttk.Label(self.grid, wraplength=520))
        self.update_button = self._wide(ttk.Button(self.grid, command=lambda: self.core.update(app.restart_for_update)))
        self._check("Check for updates when the app starts", "auto_update")
        for text, url in update.ABOUT:
            self._link(text, lambda url=url: url)
        self._show_engine()
        self._dota_shown()
        self._placed()
        self._tick()

    # ---- layout helpers
    def _wide(self, widget):
        widget.grid(row=self._row, column=0, columnspan=2, sticky="w", pady=3)
        self._row += 1
        return widget

    def _link(self, text, url):
        link = self._wide(ttk.Label(self.grid, text=text, foreground="#0066cc", cursor="hand2",
                                    font=(native.FONT, 9, "underline")))
        link.bind("<Button-1>", lambda _event: webbrowser.open(url()))
        return link

    def _page(self, title):
        """Start a tab. Everything added after this lands in it."""
        self.grid, self._row = ttk.Frame(self.tabs, padding=14), 0
        self.grid.columnconfigure(1, weight=1, minsize=360)
        self.tabs.add(self.grid, text=title)

    def _add(self, text, widget):
        ttk.Label(self.grid, text=text).grid(row=self._row, column=0, sticky="w", padx=(0, 12), pady=3)
        widget.grid(row=self._row, column=1, sticky="ew", pady=3)
        self._row += 1

    def _entry(self, text, changed, show=""):
        value = tk.StringVar(self.window)
        self._add(text, ttk.Entry(self.grid, textvariable=value, show=show))
        value.trace_add("write", lambda *_: changed())
        return value

    def _combo(self, text, field, choices, after=None):
        codes = list(choices)
        combo = ttk.Combobox(self.grid, values=list(choices.values()), state="readonly")
        combo.current(codes.index(self.config[field]) if self.config[field] in codes else 0)

        def changed(_event):
            self._set(field, codes[combo.current()])
            if after:
                after()
        combo.bind("<<ComboboxSelected>>", changed)
        self._add(text, combo)

    def _scale(self, text, field):
        """A slider and a box to type in, for the same value."""
        low, high, decimals = hud.RANGES[field]
        box = ttk.Frame(self.grid)
        slider = ttk.Scale(box, from_=low, to=high, value=self.config[field], length=440)
        number = ttk.Spinbox(box, from_=low, to=high, increment=10 ** -decimals, width=6, justify="right")
        number.set(self.config[field])

        def changed(value, typed=False):
            try:
                value = hud.clamp(field, float(str(value).replace(",", ".")))
            except ValueError:
                value = self.config[field]  # not a number: put the last one back
            number.set(value)
            if typed:
                slider.configure(value=value)
            if value != self.config[field]:
                self._set(field, value)
                self._shown()
        slider.configure(command=changed)
        number.configure(command=lambda: changed(number.get(), True))
        for event in ("<Return>", "<FocusOut>"):
            number.bind(event, lambda _event: changed(number.get(), True))
        slider.pack(side="left", fill="x", expand=True)
        number.pack(side="left", padx=(8, 0))
        self._add(text, box)
        return slider, number

    def _placed(self):
        for widget in self.place_rows:
            widget.grid_remove() if self.config["auto_position"] else widget.grid()
        for widget in self.time_rows:
            widget.grid_remove() if self.config["auto_duration"] else widget.grid()
        self._shown()

    def _shown(self):
        """Show the new look at once, in the preview and in any lines on the screen."""
        overlay = self.app.overlay
        overlay.refresh()
        overlay.resize_fonts()
        step = overlay.bold.metrics("linespace")
        self.preview.delete("all")
        # Wider than the strip: cut off there, not wrapped
        overlay.draw(self.preview, [("Blue", "#3375FF", overlay.bold), (": go rosh after the fight", TEXT, overlay.bold),
                                    (" (Russian: го рошан)", DIM, overlay.small)], (84 - step) // 2, 10000, step)

    def _shortcut(self, text, action):
        """A box that takes the next key combination pressed in it."""
        value = tk.StringVar(self.window, self.config["shortcuts"][action])
        box = ttk.Entry(self.grid, textvariable=value, state="readonly")
        box.bind("<FocusIn>", lambda _event: value.set("Press keys…"))
        box.bind("<FocusOut>", lambda _event: value.set(self.config["shortcuts"][action]))
        box.bind("<KeyPress>", lambda event: self._shortcut_pressed(event, action, value) or "break")
        self._add(text, box)
        return value

    def _shortcut_pressed(self, event, action, value):
        if event.keysym == "Escape":
            self.window.focus_set()  # FocusOut puts the stored one back
            return
        mods, key = native.pressed(event)
        if key is None:  # a modifier alone so far, or a key that cannot be used
            value.set("+".join(mods + ["…"]))
            return
        text = shortcuts.normalize("+".join(mods + [key]))
        if not text:
            self.shortcut_note.configure(text=f"{'+'.join(mods + [key])} would get in the way of typing. "
                                              "Hold Ctrl, Alt or Shift too, or use an F key.")
            return
        taken = [shortcuts.LABELS[a] for a, t in self.config["shortcuts"].items() if a != action and t == text]
        if taken:
            self.shortcut_note.configure(text=f"{text} is already used for: {taken[0]}.")
            return
        self.config["shortcuts"] = {**self.config["shortcuts"], action: text}
        self.config.save()
        self.shortcut_note.configure(text=f"{shortcuts.LABELS[action]}: {text}.")
        self.window.focus_set()

    def _default_shortcuts(self):
        self.config["shortcuts"] = dict(shortcuts.DEFAULTS)
        self.config.save()
        for action, value in self.shortcut_fields.items():
            value.set(self.config["shortcuts"][action])
        self.shortcut_note.configure(text="Back to the default shortcuts.")

    def _check(self, text, field, after=None):
        value = tk.BooleanVar(self.window, self.config[field])

        def changed():
            self._set(field, value.get())
            if after:
                after()
        button = ttk.Checkbutton(self.grid, text=text, variable=value, command=changed)
        button.value = value  # Tk drops a variable nobody holds
        return self._wide(button)

    # ---- behaviour
    def _set(self, field, value):
        self.config[field] = value
        self.config.save()

    def _known_changed(self):
        codes = [c.strip().lower() for c in self.known.get().split(",")]
        self._set("known", [c for c in codes if c in LANGUAGES])

    def _tick(self):
        if self.window.winfo_exists():
            self.status.configure(text=self.core.status())
            taken = self.app.hotkeys.failed
            if taken and self.config["hotkeys"]:
                self.status.configure(text=f"Another program holds {', '.join(taken)}. Choose other keys on the "
                                           "Replies tab.")
            model = self.core.local
            if self.config["engine"] == "local" and model.detected:
                label, enabled = local.action(model)
                self.local_action.configure(text=label, state="normal" if enabled else "disabled")
                removable = model.installed(model.chosen()[0]) and model.state != "downloading"
                self.local_remove.configure(state="normal" if removable else "disabled")
                self.local_bar.configure(value=model.progress or 0)
                self.local_state.configure(text=model.text)
            self.dota_info.configure(text=self.core.dota_text())
            self.version.configure(text=self.core.updater.text)
            self.update_button.configure(text=self.core.update_label())
            self.window.after(1000, self._tick)

    def _dota_shown(self):
        for widget in self.dota_rows:
            widget.grid() if self.dota_manual.get() else widget.grid_remove()

    def _dota_manual(self):
        """Ticked: use the folder in the box, starting from the one found. Unticked: find it again."""
        if self.dota_manual.get() and not self.dota_dir.get().strip() and self.core.dota:
            self.dota_dir.set(str(self.core.dota))  # stored by its trace
        else:
            self.core.set_dota_dir(self.dota_dir.get().strip() if self.dota_manual.get() else "")
        self._dota_shown()

    def _browse_dota(self):
        folder = filedialog.askdirectory(parent=self.window, title="Dota 2's folder",
                                         initialdir=self.dota_dir.get().strip() or str(self.core.dota or ""))
        if folder:
            self.dota_dir.set(str(Path(folder)))  # Tk gives it with / on Windows too

    def _show_engine(self, keep_result=False):
        engine_id = self.config["engine"]
        engine, stored = ENGINES[engine_id], self.config.engine(engine_id)
        custom, here = engine_id == "custom", engine_id == "local"
        hosted = engine_id not in ("google", "custom", "local")
        self._loading = True
        for field, value in self.fields.items():
            value.set(stored[field])
        if not keep_result:
            self.other_address.set(bool(stored["base_url"]))
        self._loading = False
        self._more = []
        self.model.configure(values=engine.suggested)
        note = engine.note
        if engine_id not in ("google", "local"):
            if engine.model:
                note += f"\nWith no model set: {engine.model}."
            elif not stored["model"]:
                note += "\nWith no model set, Connect and test picks one."
        self.note.configure(text=note)
        self.link.configure(text="Gemma Terms of Use" if here else "Get Ollama" if custom else
                            f"Get an API key from {engine.name}")
        self.test_button.configure(text="Test translation" if engine_id in ("google", "local") else "Connect and test")
        shown = {self.link: bool(engine.key_url), self.other_check: hosted, self.fallback: engine_id != "google"}
        shown.update(dict.fromkeys(self.key_rows + self.model_rows, engine_id not in ("google", "local")))
        shown.update(dict.fromkeys(self.url_rows, custom or (hosted and self.other_address.get())))
        shown.update(dict.fromkeys(self.local_rows, here))
        for widget, visible in shown.items():
            widget.grid() if visible else widget.grid_remove()
        if keep_result:
            return
        self.core.engine_changed()
        self.result.configure(text=wrong_key(engine_id, clean_key(stored["key"])))
        if custom and not stored["base_url"]:
            self._background(find_local_servers, self._found_local)
        if here:
            self._show_local()

    # ---- the model run on this PC
    def _show_local(self):
        model = self.core.local
        if model.detected:
            return self._fill_local()
        self.local_info.configure(text="Checking this PC's graphics card and memory…")
        for widget in (self.local_action, self.local_remove, self.local_model, self.local_device):
            widget.configure(state="disabled")

        def detect():
            model.advice()
            self.app.call(self._fill_local)
        threading.Thread(target=detect, daemon=True).start()

    def _fill_local(self):
        if not self.window.winfo_exists():
            return
        model = self.core.local
        advice, settings = model.advice(), model.settings
        chosen = model.chosen()[0]
        for field, combo, choices, active in (
                ("model", self.local_model, local.model_labels(advice), chosen),
                ("device", self.local_device, local.device_labels(advice, chosen), settings["device"])):
            self.local_keys[field] = list(choices)
            combo.configure(values=list(choices.values()), state="readonly")
            if active in choices:
                combo.current(self.local_keys[field].index(active))
        self.local_info.configure(text=advice.reason)

    def _local_chosen(self, field):
        combo = self.local_model if field == "model" else self.local_device
        if combo.current() < 0:
            return
        model = self.core.local
        model.choose(**{field: self.local_keys[field][combo.current()]})
        if field == "model":
            self._fill_local()  # what fits depends on the model
        local.restart_if_running(model)

    def _local_remove(self):
        model = self.core.local
        chosen = model.chosen()[0]
        if chosen:
            threading.Thread(target=model.remove, args=(chosen,), daemon=True).start()

    def _found_local(self, found):
        if self.config["engine"] != "custom":
            return ""
        if not found:
            return "No local server is running yet."
        name, url, ids = next((f for f in found if f[2]), found[0])
        if not ids:
            return no_models_help(url)
        if url != ENGINES["custom"].base_url:
            self.fields["base_url"].set(url)  # saved by its trace
        return f"Found {name} with {len(ids)} model{'s' * (len(ids) != 1)}. Press Connect and test."

    def _model_picked(self):
        """Show all models: the whole list in place of the short one, open again."""
        if self.model.get() != MORE_MODELS:
            return
        shown = [m for m in self.model.cget("values") if m != MORE_MODELS]
        self.model.configure(values=shown + self._more)
        self.fields["model"].set(self.config.engine(self.config["engine"])["model"])
        self.model.after_idle(lambda: self.model.event_generate("<Down>"))

    def _engine_changed(self, field):
        if self._loading:
            return
        engine_id = self.config["engine"]
        value = self.fields[field].get().strip()
        if value == MORE_MODELS:
            return  # _model_picked puts the model back
        if field == "key":
            value = clean_key(value)
            self.result.configure(text=wrong_key(engine_id, value))
        self.config.engine(engine_id)[field] = value
        self.config.save()

    def _background(self, work, done):
        self.result.configure(text="Working…")

        def show(value, error):
            if self.window.winfo_exists():
                self.result.configure(text=f"Failed: {error}" if error else done(value))

        def run():
            try:
                self.app.call(show, work(), None)
            except Exception as e:
                self.app.call(show, None, str(e) or type(e).__name__)
        threading.Thread(target=run, daemon=True).start()

    def _test(self):
        engine_id = self.config["engine"]

        def done(found):
            if engine_id == self.config["engine"]:
                stored = self.config.engine(engine_id)
                if found.base_url and found.base_url != (stored["base_url"] or ENGINES[engine_id].base_url).rstrip("/"):
                    self.fields["base_url"].set(found.base_url)  # a local server found somewhere else
                if found.menu:
                    self._more = list(found.more)
                    self.model.configure(values=found.offered)
                if found.model and found.model != stored["model"]:
                    self.fields["model"].set(found.model)
            return found.describe()
        self._background(lambda: self.core.translator.connect(engine_id), done)


class App:
    def __init__(self, config):
        self.config, self._queue, self.settings = config, queue.SimpleQueue(), None
        self.restart = False
        self.root = tk.Tk()
        self.root.withdraw()
        if sys.platform == "darwin":
            native.set_up(self.root, self.show_settings, self.quit)
        self.overlay = Overlay(self.root, config)
        self.core = Core(config, self.call, self.overlay, self.deliver)
        self.reply_box = ReplyBox(self.root, config, self.overlay, self.core.reply)
        self.core.connect(lambda command: self.call(self.command, command))
        self.core.watch_updates(self.ask_update)
        self.hotkeys = native.Hotkeys(self.root, lambda: self.config["hotkeys"],
                                      lambda: dict(self.config["shortcuts"]),
                                      lambda action: self.call(self.command, action.replace("_", "-")))
        self.hotkeys.start()
        self._pump()

    def call(self, fn, *args):
        self._queue.put((fn, args))  # Tk may only be touched from its own thread

    def _pump(self):
        while True:
            try:
                fn, args = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception:
                log.exception("in the window thread")
        self.root.after(30, self._pump)

    def command(self, command):
        actions = {"reply": lambda: self.open_reply("team"), "reply-all": lambda: self.open_reply("all"),
                   "history": self.core.toggle_history, "demo": self.core.sample, "quit": self.quit, "settings": self.show_settings}
        if command in actions:
            actions[command]()

    def open_reply(self, channel):
        self.reply_box.open(channel, self.core.reply_language())

    def show_settings(self):
        if self.settings is None or not self.settings.window.winfo_exists():
            self.settings = Settings(self)
        self._present(self.settings.window)

    def _present(self, window):
        window.deiconify()
        window.lift()
        window.focus_force()

    def ask_update(self):
        """In a window of our own: the overlay would stand still behind a message box."""
        window = tk.Toplevel(self.root)
        window.title("Dota Translator")
        window.resizable(False, False)
        box = ttk.Frame(window, padding=18)
        box.pack()
        ttk.Label(box, text=f"{self.core.updater.text}\nDo you want to update?").pack(anchor="w", pady=(0, 14))

        def update_now():
            window.destroy()
            self.core.update(self.restart_for_update)
        ttk.Button(box, text=self.core.update_label(), command=update_now).pack(side="right")
        ttk.Button(box, text="Not now", command=window.destroy).pack(side="right", padx=8)
        window.bind("<Escape>", lambda _event: window.destroy())
        self._present(window)

    def deliver(self, text, channel):
        if not native.copy(text):
            return f"Could not copy: {text}"
        if self.config["send_mode"] == "keys" and native.may_press_keys():
            if native.press_keys(channel):
                return ""
            return f"Dota was not in front. Copied, paste with Ctrl+V: {text}"
        return f"Copied, paste with Ctrl+V: {text}"

    def restart_for_update(self):
        self.restart = True
        self.quit()

    def quit(self):
        self.core.close()
        self.root.destroy()


def tell_running(config, command) -> bool:
    """Hand the command to a copy that is already running."""
    body = json.dumps({"auth": {"token": config["token"]}, "command": command}).encode()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{config['port']}/", body, timeout=2):
            return True
    except OSError:
        return False


def run(config, argv) -> int:
    command = next((c for c in ("reply", "history", "demo", "quit") if c in argv), "settings")
    if command == "reply" and "--all" in argv:
        command = "reply-all"
    if tell_running(config, command) or command == "quit":
        return 0
    if update.apply():  # no other copy is running
        update.start_again(argv)
        return 0
    native.dpi_aware()
    app = App(config)
    if command != "settings" or "--hidden" not in argv:
        app.call(app.command, command)
    app.root.mainloop()
    if app.restart:
        update.start_again([])
    return 0
