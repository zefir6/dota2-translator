"""Updates from GitHub Releases.

Once the player agrees, a newer release is downloaded beside the program and checked against the SHA-256 GitHub
publishes for it.
The files are swapped the next time the app starts, so a running copy is never changed under its feet.
A git checkout or a folder we may not write to is left alone: there the app only says what is new.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.request
import zipfile
from pathlib import Path

from . import __version__
from .translate import TranslationError, _request

log = logging.getLogger(__name__)
REPO = "zefir6/dota2-translator"
HOME = f"https://github.com/{REPO}"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"{HOME}/releases/download/"
PAGE = f"{HOME}/releases/latest"
# What the settings say about the program: (text, where it leads)
ABOUT = (("Dota Translator on GitHub", HOME),
         ("Free software under the GNU GPL, version 3 or later", f"{HOME}/blob/main/LICENSE"),
         ("Made by zefir6", "https://github.com/zefir6"))
MAX_SIZE = 200 * 1024 * 1024
FROZEN = bool(getattr(sys, "frozen", False))
if sys.platform == "win32":
    ASSET, PARTS = "DotaTranslator-windows.zip", ("DotaTranslator.exe", "README.md", "LICENSE", "THIRD_PARTY.md")
elif sys.platform == "darwin":  # a .zip would lose the links and permissions inside the app
    ASSET, PARTS = "DotaTranslator-macos.tar.gz", ("Dota Translator.app",)
else:
    ASSET, PARTS = "DotaTranslator-linux.tar.gz", ("dota_translator", "dota-translator", "README.md", "LICENSE",
                                                   "THIRD_PARTY.md")


def program_dir() -> Path:
    if FROZEN and sys.platform == "darwin":
        return Path(sys.executable).parents[3]  # the folder with the .app
    return Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent.parent


def staging(root: Path) -> Path:
    return root / "dota-translator-update"


def version_key(text: str) -> tuple[int, ...]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    return tuple(map(int, match.groups())) if match else ()


def can_install(root: Path) -> bool:
    if (root / ".git").exists() or (sys.platform in ("win32", "darwin") and not FROZEN):
        return False
    return os.access(root, os.W_OK)


class Updater:
    """check() and fetch() may run on any thread; the windows just read .text, .found and .ready."""

    def __init__(self, root: Path | None = None):
        self.root = root or program_dir()
        self.text = f"Version {__version__}"
        self.found = ""  # a newer version
        self.ready = ""  # the same, once it waits for a restart
        self._asset = None
        self._lock = threading.Lock()

    def busy(self) -> bool:
        return self._lock.locked()

    def check(self) -> bool:
        """True when there is a newer version. Downloads nothing."""
        with self._lock:
            if self.ready:
                return True
            self.text = f"Version {__version__}, checking for updates…"
            try:
                return self._check()
            except Exception as e:  # never let an update take the app down
                log.warning("update check failed: %s", e)
                self.text = f"Version {__version__}. Update check failed: {e}"
                return False

    def fetch(self) -> bool:
        """Download the version found. True when it is ready for a restart."""
        with self._lock:
            if self.ready:
                return True
            self.text = f"Downloading version {self.found}…"
            try:
                self._stage(self.found, self._asset)
            except Exception as e:
                log.warning("update failed: %s", e)
                self.text = f"Version {self.found} could not be downloaded: {e}"
                return False
            self.ready = self.found
            self.text = f"Version {self.ready} is ready. It installs the next time the app starts."
            return True

    def _check(self) -> bool:
        try:
            release = _request(API, {"Accept": "application/vnd.github+json"})
        except TranslationError as e:
            if getattr(e, "code", 0) != 404:
                raise
            self.text = f"Version {__version__}. Nothing has been released yet."
            return False
        tag = str(release.get("tag_name", ""))
        if version_key(tag) <= version_key(__version__):
            self.text = f"Version {__version__}, up to date."
            return False
        version = tag.removeprefix("v")
        asset = next((a for a in release.get("assets", []) if a.get("name") == ASSET), None)
        if not asset and can_install(self.root):
            raise ValueError(f"release {tag} has no {ASSET}")
        self._asset, self.found = asset, version
        self.text = f"Version {version} is out. This is version {__version__}."
        return True

    def _stage(self, version: str, asset: dict):
        url, digest = str(asset.get("browser_download_url")), str(asset.get("digest"))
        if not url.startswith(DOWNLOADS):
            raise ValueError("unexpected download address")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("the release has no checksum")
        folder = staging(self.root)
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        try:
            download(url, folder / ASSET, digest, MAX_SIZE)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        (folder / "ready.json").write_text(json.dumps({"version": version, "digest": digest}), encoding="utf-8")


class Cancelled(Exception):
    pass


def download(url: str, target: Path, digest: str, max_size: int, progress=None, cancelled=None):
    """Fetch url into target, checked against digest ("sha256:<hex>").

    An interrupted download is kept as target.part and continued next time. progress(done, total) is called as
    it goes; cancelled() returning True stops it with Cancelled, keeping what has arrived.
    """
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("no checksum for the download")
    part = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    sha, done = hashlib.sha256(), part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": f"dota-translator/{__version__}"}
    if done:
        headers["Range"] = f"bytes={done}-"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as source:
        if source.status != 206:  # the whole file again
            done = 0
        total = done + int(source.headers.get("Content-Length") or 0)
        if total > max_size:
            raise ValueError("the download is too large")
        if total and shutil.disk_usage(target.parent).free < total - done + (256 << 20):
            raise OSError(f"not enough free disk space: {(total - done) / (1 << 30):.1f} GB needed")
        with open(part, "r+b" if done else "wb") as out:
            while done and (block := out.read(1 << 20)):  # what an earlier attempt got
                sha.update(block)
            out.seek(done)
            out.truncate()
            while block := source.read(1 << 16):
                done += len(block)
                if done > max_size:
                    raise ValueError("the download is too large")
                sha.update(block)
                out.write(block)
                if progress:
                    progress(done, total)
                if cancelled and cancelled():
                    raise Cancelled()
    if f"sha256:{sha.hexdigest()}" != digest:
        part.unlink(missing_ok=True)
        raise ValueError("the download does not match its checksum")
    os.replace(part, target)


def apply(root: Path | None = None) -> bool:
    """Swap in a downloaded version. True if the program changed and has to be started again."""
    root = root or program_dir()
    folder = staging(root)
    note = folder / "ready.json"
    if not note.exists():
        if folder.exists():  # what the last update left behind; on Windows the old .exe may still be closing
            shutil.rmtree(folder, ignore_errors=True)
        return False
    if not can_install(root):
        return False
    moved = []
    try:
        info = json.loads(note.read_text(encoding="utf-8"))
        note.unlink()  # whatever happens next, do not try this one again at every start
        if version_key(info["version"]) <= version_key(__version__):
            return False
        archive, new, old = folder / ASSET, folder / "new", folder / "old"
        if f"sha256:{hashlib.sha256(archive.read_bytes()).hexdigest()}" != info["digest"]:
            raise ValueError("the download changed on disk")
        if ASSET.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                z.extractall(new)
        else:
            with tarfile.open(archive) as t:
                t.extractall(new, filter="data")
            new /= "dota-translator"
        missing = [p for p in PARTS if not (new / p).exists()]
        if missing:
            raise ValueError(f"the download lacks {', '.join(missing)}")
        old.mkdir()
        for part in PARTS:
            if (root / part).exists():
                os.replace(root / part, old / part)  # Windows allows this for a running .exe
                moved.append((old / part, root / part))
            os.replace(new / part, root / part)
        log.info("updated to %s", info["version"])
        return True
    except Exception as e:
        log.warning("update failed, keeping version %s: %s", __version__, e)
        for saved, place in reversed(moved):
            if place.is_dir():
                shutil.rmtree(place, ignore_errors=True)
            os.replace(saved, place)
        return False


def start_again(argv: list[str]):
    """Start the program on disk in place of this one. On Windows and macOS the caller still has to exit."""
    if FROZEN:
        # Otherwise PyInstaller takes the new process for a child of this one
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        command = [sys.executable]
        if sys.platform == "darwin":
            command = ["/usr/bin/open", "-n", str(program_dir() / PARTS[0]), "--args"]
        subprocess.Popen([*command, *argv], env=env, close_fds=True)
    else:
        launcher = program_dir() / "dota-translator"
        os.execv(sys.executable, [sys.executable, str(launcher), *argv])
