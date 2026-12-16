"""The app without its windows: feed -> translation -> overlay, and replies back.

A front end (gtk_app, tk_app) gives it:
    call(fn, *args)                    run fn on the UI thread, from any thread
    overlay.line(...) / .remove(row) / .notice(text)
    deliver(text, channel) -> str      put a reply in reach of the player; returns a notice, or ""
"""
import logging
import os
import threading
import time
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import gsi, hud
from .local import LocalModel
from .translate import LANGUAGES, TranslationError, Translator, needs_translation, script_language
from .update import PAGE, Updater, can_install

log = logging.getLogger(__name__)
SAMPLES = [("го рошан после драки", 0, "team"), ("tem uma ward aqui", 2, "team"),
           ("他有BKB，别进去", 3, "team"), ("ты вообще играть умеешь?", 8, "all")]


class Core:
    def __init__(self, config, call, overlay, deliver):
        self.config, self.call, self.overlay, self.deliver = config, call, overlay, deliver
        self.local = LocalModel(config)
        self.translator = Translator(config, self.local)
        self.pool = ThreadPoolExecutor(4)
        self.updater = Updater()
        self._closing = threading.Event()
        self.server = None
        self.problem = ""             # the app cannot work as set up
        self.dota = None              # the '.../game/dota' folder the feed config is in
        self.translation_problem = ""  # the last line was not translated, or not by the chosen engine
        self.last_lang = "ru"
        self.sent: deque = deque(maxlen=20)
        # What was shown, for the history panel: (time, speaker or None for ours, channel, text, note)
        self.history: deque = deque(maxlen=50)

    def connect(self, on_command=None):
        config = self.config
        self.engine_changed()
        try:
            self.server = gsi.GSIServer(config["port"], config["token"],
                                        lambda m: self.call(self.incoming, m), on_command)
        except OSError as e:
            self.problem = f"Cannot listen on port {config['port']}: {e.strerror}. Change \"port\" in config.json."
            return
        dota = gsi.find_dota(config["dota_dir"])
        if dota:
            self.use_dota(dota)
        else:
            self.problem = self.NO_DOTA
            threading.Thread(target=self._wait_for_dota, daemon=True).start()

    NO_DOTA = 'Dota 2 was not found. Still looking; if it is installed, set "dota_dir" in config.json.'
    DOTA_POLL = 15

    def _wait_for_dota(self):
        """Dota may still be installing when the app starts: look again until it is there."""
        while not self._closing.wait(self.DOTA_POLL):
            dota = gsi.find_dota(self.config["dota_dir"])
            if dota:
                self.call(self._dota_found, dota)
                return

    def _dota_found(self, dota):
        if self.problem == self.NO_DOTA:
            self.problem = ""
        self.use_dota(dota)

    def set_dota_dir(self, folder: str):
        """The folder typed in the settings, or "" to find it again. Returns where Dota is now, if anywhere."""
        self.config["dota_dir"] = folder
        self.config.save()
        dota = gsi.find_dota(folder)
        if dota:
            self._dota_found(dota)
        return dota

    def dota_text(self) -> str:
        if self.config["dota_dir"] and not gsi.find_dota(self.config["dota_dir"]):
            common, inside = os.path.join("steamapps", "common"), os.path.join("game", "dota")
            return (f'That is not a Dota 2 folder. Choose "dota 2 beta" in {common}, or "{inside}" inside it.'
                    + (f"\nStill using {self.dota}" if self.dota else ""))
        if self.dota:
            return f"Dota 2 is in {self.dota}"
        return "Dota 2 was not found yet. The app keeps looking, or you can choose its folder."

    def use_dota(self, dota):
        if dota == self.dota:
            return
        self.dota = dota
        config = self.config
        steam = gsi.steam_roots(Path.home())
        # Takes most of a second, and until then the usual position will do
        self.pool.submit(lambda: self.call(setattr, self.overlay, "chat", hud.find_chat(dota, steam)))
        try:
            if gsi.install(dota, config["port"], config["token"]):
                self.overlay.notice("Dota Translator is set up. Restart Dota 2 once if it is running.")
        except OSError as e:
            self.problem = f"Cannot write Dota's chat feed config: {e}"

    def engine_changed(self):
        """Run the model on this PC only while it is the chosen engine: it holds memory Dota could use."""
        if self.config["engine"] == "local":
            if self.local.state in ("idle", "failed") and self.local.installed(self.local.chosen()[0]):
                threading.Thread(target=self.local.start, daemon=True).start()
        elif self.local.url or self.local.state == "starting":
            threading.Thread(target=self.local.stop, daemon=True).start()

    def _in_match(self) -> bool:
        return bool(self.server and self.server.in_match)

    def watch_updates(self, ask):
        """Look for a new version once, soon after the start but never during a match. ask() puts it to the player."""
        def run():
            wait = 10
            while not self._closing.wait(wait) and self.config["auto_update"]:
                if not self._in_match():
                    if self.updater.check():
                        self.call(ask)
                    return
                wait = 60
        threading.Thread(target=run, daemon=True).start()

    def update_label(self) -> str:
        """What update() does next, for its button."""
        if self.updater.ready:
            return "Restart and update"
        if self.updater.found:
            return "Update now" if can_install(self.updater.root) else "Open the download page"
        return "Check now"

    def update(self, restart):
        """Look for a new version, or download the one found and restart() into it."""
        updater = self.updater

        def install():
            self.call(self.overlay.notice, f"Downloading version {updater.found}…")
            if updater.fetch() and not self._in_match():
                self.call(restart)
            else:
                self.call(self.overlay.notice, updater.text)
        if updater.busy():
            return
        if updater.ready:
            restart()
        elif updater.found and not can_install(updater.root):
            webbrowser.open(PAGE)
        else:
            threading.Thread(target=install if updater.found else updater.check, daemon=True).start()

    def close(self):
        self._closing.set()
        if self.server:
            self.server.stop()
        self.local.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def status(self) -> str:
        local = self.config["engine"] == "local" and self.local.state in ("starting", "failed", "downloading")
        return self.problem or (self.local.status() if local else "") or self.translation_problem \
            or self.server.status()

    def reply_language(self) -> str:
        return self.last_lang if self.config["reply_lang"] == "auto" else self.config["reply_lang"]

    def sample(self):
        for text, player, channel in SAMPLES:
            self.incoming(gsi.ChatMessage(text, player, channel))

    # ---- their lines
    def incoming(self, message):
        text = message.text
        if text in self.sent or not needs_translation(text):
            return
        # A foreign alphabet is shown at once. Latin text may be English: wait for the answer.
        row = None
        if script_language(text) not in (None, *self.config["known"]):
            row = self.overlay.line(None, message.speaker, message.channel, text, pending=True)
        self.pool.submit(self._translate, message, row)

    def _translate(self, message, row):
        try:
            result, error = self.translator.translate(message.text, self.config["target"]), None
        except TranslationError as e:
            result, error = None, str(e)
        except Exception as e:
            log.exception("translation failed")
            result, error = None, type(e).__name__
        self.call(self._translated, message, row, result, error)

    def _translated(self, message, row, result, error):
        if error:
            log.warning("not translated: %s", error)
            self.overlay.line(row, message.speaker, message.channel, message.text)
            self.history.append((time.time(), message.speaker, message.channel, message.text, ""))
            self.translation_problem = f"Last translation failed: {error}"
            return
        self.translation_problem = ""
        if result.engine == "google" and self.translator.fallback:
            self.translation_problem = f"Google Translate is standing in. {self.translator.fallback}"
        lang, known = result.lang, self.config["known"]
        if lang in LANGUAGES and lang != self.config["target"] and lang not in known:
            self.last_lang = lang
        if lang in known or result.text.casefold() == message.text.casefold():
            if row is not None:
                self.overlay.remove(row)
            return
        note = self.note(message.text, lang)
        self.overlay.line(row, message.speaker, message.channel, result.text, note)
        self.history.append((time.time(), message.speaker, message.channel, result.text, note))

    HISTORY_SHOWN = 15

    def toggle_history(self):
        """Show the last lines again on the overlay, or go back to the live ones."""
        if self.overlay.showing_history:
            self.overlay.hide_history()
        elif self.history:
            self.overlay.history(list(self.history)[-self.HISTORY_SHOWN:])
        else:
            self.overlay.notice("No translated messages yet.")

    def note(self, original: str, lang: str) -> str:
        """What goes in brackets after a translation: "Russian: го мид"."""
        name = {"zh": "Chinese", "pt": "Portuguese"}.get(lang) or LANGUAGES.get(lang, "")
        parts = [name] if name and self.config["show_language"] else []
        if self.config["show_original"]:
            parts.append(original)
        return ": ".join(parts)

    # ---- our lines
    def reply(self, text, channel, lang):
        self.pool.submit(self._reply, text, channel, lang)

    def _reply(self, text, channel, lang):
        try:
            out = self.translator.translate(text, lang, remember=False).text
            out = " ".join(out.split())  # a line break would send early
            self.sent.append(out)
            self.call(self.history.append, (time.time(), None, channel, out, text))
            notice = self.deliver(out, channel)
        except Exception as e:
            log.warning("reply failed: %s", e)
            notice = f"Not sent, translation failed: {e}"
        if notice:
            self.call(self.overlay.notice, notice)
