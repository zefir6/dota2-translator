import hashlib
import io
import json
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from dota_translator import __version__, update
from dota_translator.translate import TranslationError


LAST = update.PARTS[-1]


class Update(unittest.TestCase):
    """Through file:// in place of GitHub, with the archive type of this system."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "program"
        self.fill(self.root, "old")
        self.source = self.tmp / "release" / update.ASSET
        self.source.parent.mkdir()
        self.pack("new", update.PARTS)
        for name, value in (("DOWNLOADS", self.tmp.as_uri()), ("FROZEN", True)):
            patch = mock.patch.object(update, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.updater = update.Updater(self.root)

    def fill(self, root, text):
        for part in update.PARTS:
            path = root / part / "app.py" if part == "dota_translator" else root / part
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def pack(self, text, parts):
        names = {("dota_translator/app.py" if p == "dota_translator" else p): text.encode() for p in parts}
        if update.ASSET.endswith(".zip"):
            with zipfile.ZipFile(self.source, "w") as z:
                for name, data in names.items():
                    z.writestr(name, data)
        else:
            with tarfile.open(self.source, "w:gz") as t:
                for name, data in names.items():
                    item = tarfile.TarInfo(f"dota-translator/{name}")
                    item.size = len(data)
                    t.addfile(item, io.BytesIO(data))

    def check(self, tag="v99.0.0", **changes):
        digest = "sha256:" + hashlib.sha256(self.source.read_bytes()).hexdigest()
        asset = {"name": update.ASSET, "browser_download_url": self.source.as_uri(), "digest": digest, **changes}
        with mock.patch.object(update, "_request", return_value={"tag_name": tag, "assets": [asset]}):
            return self.updater.check()

    def get(self, **changes):
        self.assertTrue(self.check(**changes))
        return self.updater.fetch()

    def content(self):
        return {p.read_text() for p in self.root.rglob("*") if p.is_file()}

    def test_looking_installs_nothing(self):
        """The player may say no."""
        self.assertTrue(self.check())
        self.assertEqual((self.updater.found, self.updater.ready), ("99.0.0", ""))
        self.assertFalse(update.staging(self.root).exists())
        self.assertFalse(update.apply(self.root))
        self.assertEqual(self.content(), {"old"})

    def test_download_then_swap_at_start(self):
        self.assertTrue(self.get())
        self.assertEqual(self.updater.ready, "99.0.0")
        self.assertEqual((self.root / LAST).read_text(), "old")  # nothing changes while running
        self.assertTrue(update.apply(self.root))
        self.assertEqual((self.root / LAST).read_text(), "new")
        self.assertFalse(update.apply(self.root))  # the next start cleans up
        self.assertFalse(update.staging(self.root).exists())
        self.assertEqual(self.content(), {"new"})

    def test_same_and_older_versions_ignored(self):
        for tag in (f"v{__version__}", "v0.0.1", "nightly", ""):
            self.assertFalse(self.check(tag), tag)
        self.assertEqual(self.content(), {"old"})

    def test_version_order(self):
        self.assertGreater(update.version_key("v0.10.0"), update.version_key("0.9.9"))

    def test_bad_downloads_refused(self):
        for change in ({"digest": "sha256:" + "0" * 64}, {"digest": None},
                       {"browser_download_url": "https://example.com/x"}):
            with self.assertLogs("dota_translator.update", "WARNING"):
                self.assertFalse(self.get(**change))
            self.assertFalse(self.updater.ready)
            self.assertFalse(update.apply(self.root))
        self.assertEqual(self.content(), {"old"})

    def test_tampered_after_download(self):
        self.get()
        (update.staging(self.root) / update.ASSET).write_bytes(b"x")
        with self.assertLogs("dota_translator.update", "WARNING"):
            self.assertFalse(update.apply(self.root))
        self.assertEqual((self.root / LAST).read_text(), "old")

    def test_incomplete_release_keeps_the_old_version(self):
        self.pack("new", update.PARTS[1:])
        self.get()
        with self.assertLogs("dota_translator.update", "WARNING"):
            self.assertFalse(update.apply(self.root))
        self.assertFalse(update.apply(self.root))
        self.assertEqual(self.content(), {"old"})

    def test_failure_half_way_is_undone(self):
        self.get()
        real, calls = update.os.replace, []

        def replace(a, b):
            calls.append(a)
            if len(calls) == min(4, 2 * len(update.PARTS)):
                raise OSError("disk full")
            real(a, b)
        with mock.patch.object(update.os, "replace", replace), \
                self.assertLogs("dota_translator.update", "WARNING"):
            self.assertFalse(update.apply(self.root))
        for part in update.PARTS:
            path = self.root / part
            self.assertEqual((path / "app.py" if path.is_dir() else path).read_text(), "old")

    def test_git_checkout_only_told(self):
        (self.root / ".git").mkdir()
        self.assertTrue(self.check())
        self.assertIn("99.0.0 is out", self.updater.text)
        self.assertFalse(update.can_install(self.root))

    def test_no_release_yet(self):
        error = TranslationError("HTTP 404")
        error.code = 404
        with mock.patch.object(update, "_request", side_effect=error):
            self.assertFalse(self.updater.check())
        self.assertIn("Nothing has been released", self.updater.text)


if __name__ == "__main__":
    unittest.main()
