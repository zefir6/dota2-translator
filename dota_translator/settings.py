"""Settings window. Display changes apply at once; everything is saved as it changes."""
import threading
from gi.repository import GLib, Gtk

from .translate import ENGINES, LANGUAGES, TranslationError, suggest_models


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Dota Translator", default_width=560)
        self.app, self.config = app, app.config
        self._loading = False
        self.set_border_width(16)
        self.grid = Gtk.Grid(column_spacing=12, row_spacing=9)
        self.add(self.grid)
        self._row = 0

        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
        self._wide(self.status)

        self._heading("Translation")
        self._combo("Translate into", "target", LANGUAGES)
        self.known = Gtk.Entry(text=", ".join(self.config["known"]), hexpand=True,
                               tooltip_text="Language codes to leave alone, for example: en, pl")
        self.known.connect("changed", self._known_changed)
        self._add("Languages I read", self.known)
        self._combo("Reply in", "reply_lang", {"auto": "Same language they last used", **LANGUAGES})
        self._combo("Engine", "engine", {k: e.label for k, e in ENGINES.items()}, self._show_engine)

        self.url = Gtk.Entry(hexpand=True)
        self.key = Gtk.Entry(hexpand=True, visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD)
        self.model = Gtk.ComboBoxText.new_with_entry()
        self.model.set_hexpand(True)
        fetch = Gtk.Button(label="List models")
        fetch.connect("clicked", self._fetch_models)
        model_box = Gtk.Box(spacing=6)
        model_box.pack_start(self.model, True, True, 0)
        model_box.pack_start(fetch, False, False, 0)
        self.engine_rows = [*self._add("Server address", self.url), *self._add("API key", self.key),
                            *self._add("Model", model_box)]
        for widget, field in ((self.url, "base_url"), (self.key, "key"), (self.model.get_child(), "model")):
            widget.connect("changed", self._engine_changed, field)
        self.engine_rows.append(self._check("If the engine fails, send the line to Google Translate instead",
                                            "google_fallback"))
        test = Gtk.Button(label="Test translation", halign=Gtk.Align.START)
        test.connect("clicked", self._test)
        self._wide(test)
        self.result = Gtk.Label(xalign=0, wrap=True, max_width_chars=60, selectable=True)
        self._wide(self.result)

        self._heading("Overlay")
        self._scale("Distance from left (%)", "x", 0, 80)
        self._scale("Height from bottom (%)", "y", 0, 90)
        self._scale("Text size", "font_size", 10, 32)
        self._scale("Seconds on screen", "duration", 4, 60)
        self._check("Show the original next to the translation", "show_original")
        sample = Gtk.Button(label="Show sample lines", halign=Gtk.Align.START)
        sample.connect("clicked", lambda *_: app.core.sample())
        self._wide(sample)

        self._heading("Replies")
        self._combo("After translating", "send_mode", {
            "clipboard": "Copy it, I paste it myself", "keys": "Paste and send it in Dota (presses keys)"})

        quit_button = Gtk.Button(label="Quit Dota Translator", halign=Gtk.Align.END)
        quit_button.connect("clicked", lambda *_: app.quit())
        self._wide(quit_button)

        self.grid.show_all()
        self._show_engine()
        self._tick()
        self._timer = GLib.timeout_add_seconds(1, self._tick)
        self.connect("destroy", lambda *_: GLib.source_remove(self._timer))

    # ---- layout helpers
    def _wide(self, widget):
        self.grid.attach(widget, 0, self._row, 2, 1)
        self._row += 1
        return widget

    def _heading(self, text):
        self._wide(Gtk.Label(label=f"<b>{text}</b>", use_markup=True, xalign=0, margin_top=8))

    def _add(self, text, widget):
        label = Gtk.Label(label=text, xalign=0)
        label.set_mnemonic_widget(widget)
        self.grid.attach(label, 0, self._row, 1, 1)
        self.grid.attach(widget, 1, self._row, 1, 1)
        self._row += 1
        return label, widget

    def _combo(self, text, field, choices, after=None):
        combo = Gtk.ComboBoxText(hexpand=True)
        for code, name in choices.items():
            combo.append(code, name)
        combo.set_active_id(self.config[field])

        def changed(_):
            self._set(field, combo.get_active_id())
            if after:
                after()
        combo.connect("changed", changed)
        self._add(text, combo)

    def _scale(self, text, field, low, high):
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, 1)
        scale.set_value(self.config[field])
        scale.set_value_pos(Gtk.PositionType.RIGHT)
        scale.connect("value-changed", lambda s: self._set(field, int(s.get_value())) or self.app.overlay.refresh())
        self._add(text, scale)

    def _check(self, text, field):
        check = Gtk.CheckButton(label=text, active=self.config[field])
        check.connect("toggled", lambda c: self._set(field, c.get_active()))
        return self._wide(check)

    # ---- behaviour
    def _set(self, field, value):
        self.config[field] = value
        self.config.save()

    def _known_changed(self, entry):
        codes = [c.strip().lower() for c in entry.get_text().split(",")]
        self._set("known", [c for c in codes if c in LANGUAGES])

    def _tick(self):
        self.status.set_text(self.app.core.status())
        return True

    def _show_engine(self):
        engine_id = self.config["engine"]
        stored = self.config.engine(engine_id)
        self._loading = True
        self.url.set_text(stored["base_url"])
        self.url.set_placeholder_text(ENGINES[engine_id].base_url)
        self.key.set_text(stored["key"])
        self.key.set_placeholder_text("" if ENGINES[engine_id].needs_key else "if the server needs one")
        self.model.remove_all()
        for model in ENGINES[engine_id].suggested:
            self.model.append_text(model)
        self.model.get_child().set_text(stored["model"])
        self.model.get_child().set_placeholder_text(ENGINES[engine_id].model or "press List models")
        self._loading = False
        suggested = ENGINES[engine_id].suggested
        self.result.set_text("Suggested models: " + ", ".join(suggested) if suggested else "")
        for widget in self.engine_rows:
            widget.set_visible(engine_id != "google")

    def _engine_changed(self, entry, field):
        if not self._loading:
            self.config.engine(self.config["engine"])[field] = entry.get_text().strip()
            self.config.save()

    def _background(self, work, done):
        self.result.set_text("Working…")

        def run():
            try:
                value, error = work(), None
            except TranslationError as e:
                value, error = None, str(e)
            except Exception as e:
                value, error = None, f"{type(e).__name__}: {e}"
            GLib.idle_add(lambda: self.result.set_text(f"Failed: {error}" if error else done(value)) and False)
        threading.Thread(target=run, daemon=True).start()

    def _fetch_models(self, _button):
        engine_id = self.config["engine"]

        def done(ids):
            models = suggest_models(engine_id, ids)
            if engine_id == self.config["engine"]:
                current = self.model.get_child().get_text()
                self._loading = True
                self.model.remove_all()
                for model in models:
                    self.model.append_text(model)
                self.model.get_child().set_text(current)
                self._loading = False
            return f"Showing {len(models)} of {len(ids)} models. You can type any other name."
        self._background(lambda: self.app.core.translator.models(engine_id), done)

    def _test(self, _button):
        engine_id = self.config["engine"]
        started = GLib.get_monotonic_time()
        self._background(lambda: self.app.core.translator.test(engine_id), lambda r:
                         f"го рошан после драки → {r.text}   ({(GLib.get_monotonic_time() - started) / 1e6:.1f} s)")
