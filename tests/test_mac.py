"""The Mac front end against the real macOS. Skipped elsewhere. It shows windows for a moment."""
import ctypes
import subprocess
import sys
import tempfile
import time
import unittest
from ctypes import byref, c_int32, c_uint32, c_void_p
from pathlib import Path
from unittest import mock

from dota_translator import gsi, local, shortcuts
from dota_translator.config import Config, system_language


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class Mac(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.config = Config(self.tmp / "config.json")
        self.config["port"] = 0
        # Never this Mac's own Dota, also not when the app looks again later; one chosen by hand is checked for real
        find = gsi.find_dota
        patch = mock.patch.object(gsi, "find_dota", side_effect=lambda configured="", home=None:
                                  find(configured) if configured else None)
        patch.start()
        self.addCleanup(patch.stop)

    def app(self):
        from dota_translator import tk_app
        app = tk_app.App(self.config)
        self.addCleanup(app.quit)
        app.config["port"] = app.core.server.port
        return app

    def spin(self, app, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.root.update()
            time.sleep(0.02)

    def until(self, app, done, seconds=3):
        end = time.monotonic() + seconds
        while not done() and time.monotonic() < end:
            app.root.update()
            time.sleep(0.02)
        self.assertTrue(done())

    def test_clipboard(self):
        from dota_translator import mac
        before = subprocess.run(["pbpaste"], capture_output=True).stdout
        self.addCleanup(subprocess.run, ["pbcopy"], input=before)
        with mock.patch.dict("os.environ", {"LANG": "", "LC_ALL": "C"}):  # as when started from Finder
            self.assertTrue(mac.copy("го рошан 肉山"))
        out = subprocess.run(["pbpaste"], capture_output=True, env={"LC_ALL": "en_US.UTF-8"}).stdout
        self.assertEqual(out.decode(), "го рошан 肉山")

    def test_every_default_shortcut_has_a_key(self):
        from dota_translator import mac
        self.assertLessEqual(set(shortcuts.KEYS) - set(mac.CODES), {"F21", "F22", "F23", "F24"})
        self.assertEqual(len(mac.CODES), len(mac.BY_CODE))
        self.assertEqual((mac.CODES["A"], mac.CODES["V"], mac.CODES["T"], mac.CODES["H"]), (0, 9, 17, 4))

    def test_keys_stay_put_without_dota(self):
        from dota_translator import mac
        self.assertFalse(mac.dota_focused())
        with mock.patch.object(mac, "_press") as press:
            self.assertFalse(mac.press_keys("team"))
        press.assert_not_called()

    def test_system(self):
        self.assertEqual(gsi.steam_roots(Path("/x")), [Path("/x/Library/Application Support/Steam")])
        self.assertEqual(len(system_language()), 2)
        self.assertGreater(local.ram_mb(), 4000)

    def test_whole_app(self):
        from dota_translator import mac, tk_app
        before = mac.foreground()
        app = self.app()
        self.spin(app, 0.5)
        mac.activate(before)  # Tk takes the focus once, when it starts
        self.spin(app, 0.5)
        row = app.overlay.line(None, ("Blue", "#3375FF"), "team", "let's rosh", "го рошан")
        self.spin(app, 0.5)
        window = mac._ns_window(app.overlay.window)

        def shown():
            return mac._send(window, "isVisible", result=ctypes.c_bool)
        self.assertTrue(shown())
        if before:  # a new line must not take the focus from Dota
            self.assertEqual(mac.foreground(), before)
        self.assertTrue(mac._send(window, "ignoresMouseEvents", result=ctypes.c_bool))
        self.assertFalse(mac._send(window, "isOpaque", result=ctypes.c_bool))
        self.assertEqual(mac._send(window, "level", result=ctypes.c_long), 1000)
        app.show_settings()
        app.open_reply("all")
        app.root.update()
        box = mac._ns_window(app.reply_box.window)
        self.assertNotEqual(box, window)
        self.assertEqual(mac._send(box, "level", result=ctypes.c_long), 1000)
        self.assertFalse(mac._send(box, "ignoresMouseEvents", result=ctypes.c_bool))
        app.reply_box.close()
        app.overlay.remove(row)
        app.core.history.append((time.time(), None, "all", "gg", "гг"))
        app.command("history")
        app.root.update()
        self.assertTrue(app.overlay.showing_history and shown())
        app.command("history")
        self.assertFalse(app.overlay.showing_history or shown())
        with mock.patch.object(app.core, "sample") as sample:
            self.assertTrue(tk_app.tell_running(app.config, "demo"))
            self.until(app, lambda: sample.called)

    def test_dota_folder_chosen_by_hand(self):
        from dota_translator import tk_app
        app = self.app()
        app.show_settings()
        dota = self.tmp / "dota 2 beta/game/dota"
        (dota / "cfg").mkdir(parents=True)
        with mock.patch.object(tk_app.filedialog, "askdirectory", return_value=str(self.tmp / "dota 2 beta")):
            app.settings._browse_dota()
        self.assertEqual(app.core.dota, dota)
        self.assertTrue((dota / "cfg/gamestate_integration" / gsi.CFG_NAME).exists())

    def test_shortcuts_are_held_only_in_dota_and_arrive(self):
        from dota_translator import mac
        app = self.app()
        with mock.patch.object(mac, "dota_focused", return_value=True):
            self.until(app, lambda: len(app.hotkeys._refs) == 3)
            self.assertEqual(app.hotkeys.failed, [])
            # What macOS sends when the keys are pressed, put in the queue that Tk reads
            event, key = c_void_p(), mac.EventHotKeyID(mac._code("dota"), 1)  # 1 is "history", the first by name
            carbon = mac.carbon
            carbon.CreateEvent.argtypes = [c_void_p, c_uint32, c_uint32, ctypes.c_double, c_uint32, c_void_p]
            carbon.SetEventParameter.argtypes = [c_void_p, c_uint32, c_uint32, ctypes.c_long, c_void_p]
            carbon.GetMainEventQueue.restype = c_void_p
            carbon.PostEventToQueue.argtypes = [c_void_p, c_void_p, ctypes.c_int16]
            carbon.PostEventToQueue.restype = c_int32
            carbon.CreateEvent(None, mac._code("keyb"), 5, 0.0, 0, byref(event))
            carbon.SetEventParameter(event, mac._code("----"), mac._code("hkid"), ctypes.sizeof(key), byref(key))
            with mock.patch.object(app.core, "toggle_history") as toggle:
                self.assertEqual(carbon.PostEventToQueue(carbon.GetMainEventQueue(), event, 1), 0)
                self.until(app, lambda: toggle.called)
        with mock.patch.object(mac, "dota_focused", return_value=False):
            self.until(app, lambda: not app.hotkeys._refs)


if __name__ == "__main__":
    unittest.main()
