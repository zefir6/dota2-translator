"""Updates from GitHub Releases.

A newer release is downloaded beside the program and checked against the SHA-256 GitHub publishes for it.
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
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
PAGE = f"https://github.com/{REPO}/releases/latest"
MAX_SIZE = 200 * 1024 * 1024
FROZEN = bool(getattr(sys, "frozen", False))
if sys.platform == "win32":
    ASSET, PARTS = "DotaTranslator-windows.zip", ("DotaTranslator.exe", "README.md", "LICENSE", "THIRD_PARTY.md")
else:
    ASSET, PARTS = "DotaTranslator-linux.tar.gz", ("dota_translator", "dota-translator", "README.md", "LICENSE",
                                                   "THIRD_PARTY.md")


def program_dir() -> Path:
    return Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent.parent


def staging(root: Path) -> Path:
    return root / "dota-translator-update"


def version_key(text: str) -> tuple[int, ...]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    return tuple(map(int, match.groups())) if match else ()


def can_install(root: Path) -> bool:
    if (root / ".git").exists() or (sys.platform == "win32" and not FROZEN):
        return False
    return os.access(root, os.W_OK)


class Updater:
    """check() may run on any thread; the windows just read .text and .ready."""

    def __init__(self, root: Path | None = None):
        self.root = root or program_dir()
        self.text = f"Version {__version__}"
        self.ready = ""  # the version waiting for a restart
        self._lock = threading.Lock()

    def check(self) -> bool:
        """True when a new version has just been made ready or found."""
        with self._lock:
            if self.ready:
                return False
            self.text = f"Version {__version__}, checking for updates…"
            try:
                return self._check()
            except Exception as e:  # never let an update take the app down
                log.warning("update check failed: %s", e)
                self.text = f"Version {__version__}. Update check failed: {e}"
                return False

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
        if not can_install(self.root):
            self.text = f"Version {version} is out: {PAGE}"
            return True
        asset = next((a for a in release.get("assets", []) if a.get("name") == ASSET), None)
        if not asset:
            raise ValueError(f"release {tag} has no {ASSET}")
        self.text = f"Downloading version {version}…"
        self._stage(version, asset)
        self.ready = version
        self.text = f"Version {version} is ready. It installs the next time the app starts."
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
        sha, size = hashlib.sha256(), 0
        request = urllib.request.Request(url, headers={"User-Agent": f"dota-translator/{__version__}"})
        with urllib.request.urlopen(request, timeout=30) as source, open(folder / ASSET, "wb") as target:
            while block := source.read(1 << 16):
                size += len(block)
                if size > MAX_SIZE:
                    raise ValueError("the download is too large")
                sha.update(block)
                target.write(block)
        if f"sha256:{sha.hexdigest()}" != digest:
            shutil.rmtree(folder, ignore_errors=True)
            raise ValueError("the download does not match its checksum")
        (folder / "ready.json").write_text(json.dumps({"version": version, "digest": digest}), encoding="utf-8")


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
    """Start the program on disk in place of this one. On Windows the caller still has to exit."""
    if FROZEN:
        # Otherwise PyInstaller takes the new process for a child of this one
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        subprocess.Popen([sys.executable, *argv], env=env, close_fds=True)
    else:
        launcher = program_dir() / "dota-translator"
        os.execv(sys.executable, [sys.executable, str(launcher), *argv])
