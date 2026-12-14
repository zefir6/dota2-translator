"""The Windows front end against the real Windows API. Runs in CI; skipped elsewhere."""
import ctypes
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dota_translator import gsi
from dota_translator.config import Config, system_language


@unittest.skipUnless(sys.platform == "win32", "needs Windows")
class Windows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Config(Path(tmp.name) / "config.json")
        self.config["port"] = 0

    def test_clipboard(self):
        from dota_translator import win32
        self.assertTrue(win32.copy("го рошан 肉山"))
        import tkinter
        root = tkinter.Tk()
        self.addCleanup(root.destroy)
        self.assertEqual(root.clipboard_get(), "го рошан 肉山")

    def test_input_structure_size(self):
        from dota_translator import win32
        self.assertEqual(ctypes.sizeof(win32.INPUT), 40 if sys.maxsize > 2**32 else 28)

    def test_keys_stay_put_without_dota(self):
        from dota_translator import win32
        self.assertFalse(win32.dota_focused())
        with mock.patch.object(win32, "_press") as press:
            self.assertFalse(win32.press_keys("team"))
        press.assert_not_called()

    def test_registry_and_locale(self):
        self.assertIsInstance(gsi.steam_roots(Path.home()), list)
        self.assertEqual(len(system_language()), 2)

    def test_whole_app(self):
        from dota_translator import win32, win_app
        with mock.patch.object(gsi, "find_dota", return_value=None):
            app = win_app.App(self.config)
        self.addCleanup(app.quit)
        app.config["port"] = app.core.server.port
        app.show_settings()
        row = app.overlay.line(None, ("Blue", "#3375FF"), "team", "let's rosh", "го рошан")
        app.open_reply("all")
        app.root.update()
        hwnd = win32.user32.GetAncestor(app.overlay.window.winfo_id(), 2)
        self.assertEqual(win32.user32.GetWindowLongPtrW(hwnd, -20) & 0x080000A0, 0x080000A0)
        self.assertTrue(app.overlay.window.winfo_viewable())
        app.reply_box.close()
        app.overlay.remove(row)
        app.core.history.append((time.time(), ("Blue", "#3375FF"), "team", "let's rosh", "го рошан"))
        app.core.history.append((time.time(), None, "all", "gg", "гг"))
        app.command("history")
        app.root.update()
        self.assertTrue(app.overlay.showing_history and app.overlay.window.winfo_viewable())
        app.command("history")
        self.assertFalse(app.overlay.showing_history)
        self.assertEqual(app.hotkeys.failed, [])
        self.assertTrue(win_app.tell_running(app.config, "demo"))
        with mock.patch.object(app.core, "sample") as sample:
            until = time.monotonic() + 3
            while not sample.called and time.monotonic() < until:
                app.root.update()
                time.sleep(0.02)


if __name__ == "__main__":
    unittest.main()
