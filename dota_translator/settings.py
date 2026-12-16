"""Settings window. Display changes apply at once; everything is saved as it changes."""
import os
import shutil
import subprocess
import threading
from gi.repository import GLib, Gtk, Pango

from . import hud, kde, local, send
from .app import APP_ID, launch_command
from .overlay import sized
from .shortcuts import LABELS
from .translate import ENGINES, LANGUAGES, MORE_MODELS, TranslationError, clean_key, find_local_servers, \
    no_models_help, wrong_key


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Dota Translator", default_width=560)
        self.app, self.config = app, app.config
        self._loading = False
        self.set_border_width(16)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add(outer)
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
        self.tabs = Gtk.Notebook()
        outer.pack_start(self.status, False, False, 0)
        outer.pack_start(self.tabs, True, True, 0)

        self._page("Translation")
        self._combo("Translate into", "target", LANGUAGES)
        self.known = Gtk.Entry(text=", ".join(self.config["known"]), hexpand=True,
                               tooltip_text="Language codes to leave alone, for example: en, pl")
        self.known.connect("changed", self._known_changed)
        self._add("Languages I read", self.known)
        self._combo("Reply in", "reply_lang", {"auto": "Same language they last used", **LANGUAGES})
        self._combo("Engine", "engine", {k: e.label for k, e in ENGINES.items()}, self._show_engine)
        self.note = self._wide(Gtk.Label(xalign=0, wrap=True, max_width_chars=60, selectable=True))
        self.note.get_style_context().add_class("dim-label")
        self.link = self._wide(Gtk.LinkButton(uri="https://example.com", halign=Gtk.Align.START))

        # The model run on this PC
        self.local_info = self._wide(Gtk.Label(xalign=0, wrap=True, max_width_chars=60, selectable=True))
        self.local_model, self.local_device = Gtk.ComboBoxText(hexpand=True), Gtk.ComboBoxText(hexpand=True)
        self.local_model.connect("changed", self._local_chosen, "model")
        self.local_device.connect("changed", self._local_chosen, "device")
        self.local_action = Gtk.Button()
        self.local_action.connect("clicked", lambda *_: local.press(self.app.core.local) or self._tick())
        self.local_remove = Gtk.Button(label="Remove download")
        self.local_remove.connect("clicked", self._local_remove)
        self.local_bar = Gtk.ProgressBar(hexpand=True, valign=Gtk.Align.CENTER)
        buttons = Gtk.Box(spacing=8)
        for widget, grow in ((self.local_action, False), (self.local_bar, True), (self.local_remove, False)):
            buttons.pack_start(widget, grow, grow, 0)
        self.local_state = Gtk.Label(xalign=0, wrap=True, max_width_chars=60, selectable=True)
        self.local_rows = [self.local_info, *self._add("Model", self.local_model),
                           *self._add("Run on", self.local_device), self._wide(buttons), self._wide(self.local_state)]

        self.url = Gtk.Entry(hexpand=True)
        self.key = Gtk.Entry(hexpand=True, visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD)
        self.model = Gtk.ComboBoxText.new_with_entry()
        self.model.set_hexpand(True)
        self.model.connect("changed", self._model_picked)
        self._menu, self._more = [], []  # the short menu, and the server's other models behind MORE_MODELS
        self.key_rows = self._add("API key", self.key)
        self.model_rows = self._add("Model", self.model)
        self.other_address = self._wide(Gtk.CheckButton(label="Use a different server address (a proxy, for example)"))
        self.other_address.connect("toggled", lambda *_: self._loading or self._show_engine(keep_result=True))
        self.url_rows = self._add("Server address", self.url)
        for widget, field in ((self.url, "base_url"), (self.key, "key"), (self.model.get_child(), "model")):
            widget.connect("changed", self._engine_changed, field)
        self.fallback = self._check("If the engine fails, send the line to Google Translate instead",
                                    "google_fallback")
        self.test_button = Gtk.Button(halign=Gtk.Align.START)
        self.test_button.connect("clicked", self._test)
        self._wide(self.test_button)
        self.result = Gtk.Label(xalign=0, wrap=True, max_width_chars=60, selectable=True)
        self._wide(self.result)

        self._page("Overlay")
        self._check("Place it just above Dota's own chat", "auto_position", self._placed)
        self.place_rows = [*self._scale("Distance from left (%)", "x"),
                           *self._scale("Height from bottom (%)", "y")]
        self._scale("Text size", "font_size")
        self.preview = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.preview.get_style_context().add_class("dt-line")
        strip = Gtk.Box()
        strip.get_style_context().add_class("dt-preview")
        strip.set_size_request(-1, 84)  # room for the largest size, so the window does not jump
        strip.pack_start(self.preview, True, True, 0)
        self._wide(strip)
        self._check((f"Keep lines a little longer than Dota's own chat: {hud.DURATION_FACTOR:g} × "
                     f"{app.overlay.chat.fade:g} = {hud.auto_seconds(app.overlay.chat):g} seconds"), "auto_duration",
                    self._placed)
        self.time_rows = self._scale("Seconds on screen", "duration")
        self._check("Show the original next to the translation", "show_original")
        self._check("Show which language it was in", "show_language")
        sample = Gtk.Button(label="Show sample lines", halign=Gtk.Align.START)
        sample.connect("clicked", lambda *_: app.core.sample())
        self._wide(sample)

        self._page("Replies")
        self._combo("After translating", "send_mode", {
            "clipboard": "Copy it, I paste it myself", "keys": "Paste and send it in Dota (presses keys)"})
        self._shortcuts()

        self._page("Dota 2")
        self.dota_info = self._wide(Gtk.Label(xalign=0, wrap=True, max_width_chars=60, selectable=True))
        self.dota_manual = self._wide(Gtk.CheckButton(label="Choose the folder myself",
                                                      active=bool(self.config["dota_dir"])))
        self.dota_manual.connect("toggled", self._dota_manual)
        self.dota_dir = Gtk.Entry(text=self.config["dota_dir"], hexpand=True)
        self.dota_dir.connect("changed", lambda entry: self.app.core.set_dota_dir(entry.get_text().strip()))
        browse = Gtk.Button(label="Browse…")
        browse.connect("clicked", self._browse_dota)
        box = Gtk.Box(spacing=8)
        box.pack_start(self.dota_dir, True, True, 0)
        box.pack_start(browse, False, False, 0)
        self.dota_rows = self._add("Folder", box)

        self._page("Updates")
        self._check("Look for new versions and download them", "auto_update")
        self.version = self._wide(Gtk.Label(xalign=0, wrap=True, max_width_chars=60, selectable=True))
        self.update_button = self._wide(Gtk.Button(halign=Gtk.Align.START))
        self.update_button.connect("clicked", self._update)

        quit_button = Gtk.Button(label="Quit Dota Translator", halign=Gtk.Align.END)
        quit_button.connect("clicked", lambda *_: app.quit())
        outer.pack_start(quit_button, False, False, 0)

        outer.show_all()
        self._show_engine()
        self._dota_shown()
        self._placed()
        self._tick()
        self._timer = GLib.timeout_add_seconds(1, self._tick)
        self.connect("destroy", lambda *_: GLib.source_remove(self._timer))

    # ---- layout helpers
    def _wide(self, widget):
        self.grid.attach(widget, 0, self._row, 2, 1)
        self._row += 1
        return widget

    def _page(self, title):
        """Start a tab. Everything added after this lands in it."""
        self.grid, self._row = Gtk.Grid(column_spacing=12, row_spacing=9, border_width=14), 0
        self.tabs.append_page(self.grid, Gtk.Label(label=title))

    def _add(self, text, widget):
        label = Gtk.Label(label=text, xalign=0)
        label.set_mnemonic_widget(widget)
        self.grid.attach(label, 0, self._row, 1, 1)
        self.grid.attach(widget, 1, self._row, 1, 1)
        self._row += 1
        return label, widget

    def _shortcuts(self):
        """The desktop owns the shortcuts on Linux, so they are shown here and changed there."""
        self.keys = {}
        on_kde = "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
        for action, text in LABELS.items():
            command = " ".join([launch_command(), *kde.COMMANDS[action]])
            row = Gtk.Box(spacing=12)
            if on_kde:
                self.keys[action] = Gtk.Label(xalign=0)
                row.pack_start(self.keys[action], True, True, 0)
            copy = Gtk.Button(label="Copy command", tooltip_text=command)
            copy.connect("clicked", lambda _button, command=command: send.copy(command))
            row.pack_end(copy, False, False, 0)
            self._add(text, row)
        self._wide(Gtk.Label(xalign=0, wrap=True, max_width_chars=60, label=(
            "These keys work in every program. To set or change them, open System Settings > Keyboard > Shortcuts and pick "
            "Dota Translator." if on_kde else
            "To set a key, copy a command and bind it in your desktop's keyboard shortcut settings.")))
        if on_kde and shutil.which("systemsettings"):
            button = Gtk.Button(label="Open shortcut settings", halign=Gtk.Align.START)
            button.connect("clicked", lambda *_: subprocess.Popen(["systemsettings", "kcm_keys"],
                                                                  start_new_session=True))
            self._wide(button)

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

    def _scale(self, text, field):
        """A slider and a box to type in, for the same value."""
        low, high, decimals = hud.RANGES[field]
        step = 10 ** -decimals
        value = Gtk.Adjustment(value=self.config[field], lower=low, upper=high, step_increment=step, page_increment=5)
        scale = Gtk.Scale(adjustment=value, digits=decimals, draw_value=False, hexpand=True)
        scale.set_size_request(440, -1)
        number = Gtk.SpinButton(adjustment=value, digits=decimals, climb_rate=step, width_chars=5)

        def changed(_):
            new = hud.clamp(field, value.get_value())
            if new != self.config[field]:
                self._set(field, new)
                self._shown()
        value.connect("value-changed", changed)
        box = Gtk.Box(spacing=8)
        box.pack_start(scale, True, True, 0)
        box.pack_start(number, False, False, 0)
        return self._add(text, box)

    def _placed(self):
        for widget in self.place_rows:
            widget.set_visible(not self.config["auto_position"])
        for widget in self.time_rows:
            widget.set_visible(not self.config["auto_duration"])
        self._shown()

    def _shown(self):
        """Show the new look at once, in the preview and in any lines on the screen."""
        self.preview.set_markup(sized('<span foreground="#3375FF">Blue</span>: go rosh after the fight '
                                      '<span weight="normal" alpha="75%" size="88%">(Russian: го рошан)</span>',
                                      self.config["font_size"]))
        self.app.overlay.refresh()

    def _check(self, text, field, after=None):
        check = Gtk.CheckButton(label=text, active=self.config[field])

        def changed(_):
            self._set(field, check.get_active())
            if after:
                after()
        check.connect("toggled", changed)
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
        if self.keys:
            bound = kde.bindings(APP_ID)
            for action, label in self.keys.items():
                label.set_text(" or ".join(bound.get(action, [])) or "Not set")
        model = self.app.core.local
        if self.config["engine"] == "local" and model.detected:
            label, enabled = local.action(model)
            self.local_action.set_label(label)
            self.local_action.set_sensitive(enabled)
            self.local_remove.set_sensitive(model.installed(model.chosen()[0]) and model.state != "downloading")
            self.local_bar.set_visible(model.state == "downloading")
            self.local_bar.set_fraction(model.progress or 0)
            if self.local_state.get_text() != model.text:
                self.local_state.set_text(model.text)
        dota = self.app.core.dota_text()
        if self.dota_info.get_text() != dota:  # setting it again would drop a selection
            self.dota_info.set_text(dota)
        updater = self.app.core.updater
        if self.version.get_text() != updater.text:  # setting it again would drop a selection
            self.version.set_text(updater.text)
        self.update_button.set_label("Restart and update" if updater.ready else "Check now")
        return True

    def _dota_shown(self):
        for widget in self.dota_rows:
            widget.set_visible(self.dota_manual.get_active())

    def _dota_manual(self, check):
        """Ticked: use the folder in the box, starting from the one found. Unticked: find it again."""
        folder = self.dota_dir.get_text().strip()
        if check.get_active() and not folder and self.app.core.dota:
            self.dota_dir.set_text(str(self.app.core.dota))  # stored by its handler
        else:
            self.app.core.set_dota_dir(folder if check.get_active() else "")
        self._dota_shown()

    def _browse_dota(self, _button):
        chooser = Gtk.FileChooserNative(title="Dota 2's folder", transient_for=self,
                                        action=Gtk.FileChooserAction.SELECT_FOLDER)
        start = self.dota_dir.get_text().strip() or str(self.app.core.dota or "")
        if start:
            chooser.set_current_folder(start)
        if chooser.run() == Gtk.ResponseType.ACCEPT:
            self.dota_dir.set_text(chooser.get_filename())
        chooser.destroy()

    def _update(self, _button):
        if self.app.core.updater.ready:
            self.app.restart_for_update()
        else:
            self.app.core.check_updates()

    def _show_engine(self, keep_result=False):
        engine_id = self.config["engine"]
        engine, stored = ENGINES[engine_id], self.config.engine(engine_id)
        custom, here = engine_id == "custom", engine_id == "local"
        hosted = engine_id not in ("google", "custom", "local")
        self._loading = True
        self.url.set_text(stored["base_url"])
        self.url.set_placeholder_text(engine.base_url)
        self.key.set_text(stored["key"])
        self.key.set_placeholder_text("paste it here" if engine.needs_key else "only if the server needs one")
        self.model.remove_all()
        self._menu, self._more = list(engine.suggested), []
        for model in engine.suggested:
            self.model.append_text(model)
        self.model.get_child().set_text(stored["model"])
        self.model.get_child().set_placeholder_text(engine.model or "chosen when you press Connect and test")
        if not keep_result:
            self.other_address.set_active(bool(stored["base_url"]))
        self._loading = False
        self.note.set_text(engine.note)
        if engine.key_url:
            self.link.set_uri(engine.key_url)
            self.link.set_label("Gemma Terms of Use" if here else "Get Ollama" if custom else
                                f"Get an API key from {engine.name}")
        self.test_button.set_label("Test translation" if engine_id in ("google", "local") else "Connect and test")
        shown = {self.link: bool(engine.key_url), self.other_address: hosted, self.fallback: engine_id != "google"}
        shown.update(dict.fromkeys(self.key_rows + self.model_rows, engine_id not in ("google", "local")))
        shown.update(dict.fromkeys(self.url_rows, custom or (hosted and self.other_address.get_active())))
        shown.update(dict.fromkeys(self.local_rows, here))
        for widget, visible in shown.items():
            widget.set_visible(visible)
        if keep_result:
            return
        self.app.core.engine_changed()
        self.result.set_text(wrong_key(engine_id, clean_key(stored["key"])))
        if custom and not stored["base_url"]:
            self._background(find_local_servers, self._found_local)
        if here:
            self._show_local()

    # ---- the model run on this PC
    def _show_local(self):
        model = self.app.core.local
        if model.detected:
            return self._fill_local()
        self.local_info.set_text("Checking this PC's graphics card and memory…")
        for widget in (self.local_action, self.local_remove, self.local_model, self.local_device):
            widget.set_sensitive(False)
        self.local_bar.set_visible(False)

        def detect():
            model.advice()
            GLib.idle_add(lambda: self._fill_local() and False)
        threading.Thread(target=detect, daemon=True).start()

    def _fill_local(self):
        model = self.app.core.local
        advice, settings = model.advice(), model.settings
        chosen = model.chosen()[0]
        self._loading = True
        for combo, choices, active in ((self.local_model, local.model_labels(advice), chosen),
                                       (self.local_device, local.device_labels(advice, chosen), settings["device"])):
            combo.remove_all()
            for key, label in choices.items():
                combo.append(key, label)
            combo.set_active_id(active)
            combo.set_sensitive(True)
        self._loading = False
        self.local_info.set_text(advice.reason)
        self._tick()

    def _local_chosen(self, combo, field):
        if self._loading or combo.get_active_id() is None:
            return
        model = self.app.core.local
        model.choose(**{field: combo.get_active_id()})
        if field == "model":
            self._fill_local()  # what fits depends on the model
        local.restart_if_running(model)

    def _local_remove(self, _button):
        model = self.app.core.local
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
            self.url.set_text(url)  # saved by the "changed" handler
        return f"Found {name} with {len(ids)} model{'s' * (len(ids) != 1)}. Press Connect and test."

    def _model_picked(self, combo):
        if combo.get_active_text() == MORE_MODELS:
            GLib.idle_add(self._show_all_models)  # not while the menu is still handing out its choice

    def _show_all_models(self):
        """The whole list in place of the short one, open again."""
        self._loading = True
        self.model.remove_all()
        for model in self._menu + self._more:
            self.model.append_text(model)
        self.model.get_child().set_text(self.config.engine(self.config["engine"])["model"])
        self._loading = False
        self.model.popup()
        return False

    def _engine_changed(self, entry, field):
        if self._loading:
            return
        engine_id = self.config["engine"]
        value = entry.get_text().strip()
        if value == MORE_MODELS:
            return  # _model_picked puts the model back
        if field == "key":
            value = clean_key(value)
            self.result.set_text(wrong_key(engine_id, value))
        self.config.engine(engine_id)[field] = value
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

    def _test(self, _button):
        engine_id = self.config["engine"]

        def done(found):
            if engine_id != self.config["engine"]:
                return found.describe()
            stored = self.config.engine(engine_id)
            if found.base_url and found.base_url != (stored["base_url"] or ENGINES[engine_id].base_url).rstrip("/"):
                self.url.set_text(found.base_url)  # a local server found somewhere else
            current = self.model.get_child().get_text()
            self._loading = True
            self.model.remove_all()
            self._menu, self._more = list(found.menu), list(found.more)
            for model in found.offered:
                self.model.append_text(model)
            self.model.get_child().set_text(current)
            self._loading = False
            if found.model and found.model != stored["model"]:
                self.model.get_child().set_text(found.model)
            return found.describe()
        self._background(lambda: self.app.core.translator.connect(engine_id), done)
