"""Settings, stored as JSON readable only by the user (it can hold API keys)."""
import copy
import json
import locale
import os
import secrets
import subprocess
import sys
from pathlib import Path

from . import shortcuts

# DATA_DIR holds the downloaded model and its runtime: gigabytes, so not in the roaming profile
if sys.platform == "win32":
    CONFIG_DIR = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "dota-translator"
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "dota-translator"
elif sys.platform == "darwin":
    CONFIG_DIR = Path.home() / "Library/Application Support/dota-translator"
    DATA_DIR = CONFIG_DIR / "local-model"
else:
    CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "dota-translator"
    DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "dota-translator"

DEFAULTS = {
    "target": "en",
    "known": None,            # languages left alone; None = target + system language
    "reply_lang": "auto",     # "auto" = whatever the others last typed in
    "engine": "google",
    "engines": {},            # engine id -> {"key", "model", "base_url"}
    "local": {},              # the model run on this PC: {"model", "device": "auto" | "gpu" | "cpu"}
    "google_fallback": True,
    "auto_update": True,
    "port": 47920,
    "token": "",
    "dota_dir": "",
    "send_mode": "clipboard", # or "keys"
    "hotkeys": True,          # Windows and macOS only
    "shortcuts": dict(shortcuts.DEFAULTS),  # the same; on Linux the desktop binds the commands
    "show_original": True,
    "show_language": True,
    "font_size": 16,
    "auto_position": True,    # above the game's own chat; x and y are for doing it by hand
    "x": 27,                  # % of the screen from the left
    "y": 36,                  # % of the screen from the bottom
    "auto_duration": True,    # 1.8 times as long as the game's own chat; duration is for doing it by hand
    "duration": 14,
    "max_lines": 6,
}


class Config(dict):
    def __init__(self, path: Path | None = None):
        super().__init__(copy.deepcopy(DEFAULTS))
        self.path = path or CONFIG_DIR / "config.json"
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            stored = {}
        self.update({k: v for k, v in stored.items() if k in DEFAULTS})
        self["shortcuts"] = shortcuts.merged(self["shortcuts"])
        if self["known"] is None:
            self["known"] = sorted({self["target"], system_language()})
        if not self["token"]:
            self["token"] = secrets.token_hex(16)
            self.save()

    def engine(self, engine_id: str) -> dict:
        return self["engines"].setdefault(engine_id, {"key": "", "model": "", "base_url": ""})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)


def system_language() -> str:
    if sys.platform == "win32":
        import ctypes
        buffer = ctypes.create_unicode_buffer(85)
        ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, 85)
        code = buffer.value.split("-")[0].lower()  # "pl-PL"
        return code if len(code) == 2 else "en"
    if sys.platform == "darwin":  # an app started from Finder has no LANG
        name = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLocale"], capture_output=True,
                              text=True).stdout.strip()  # "pl_PL"; "en_PL" is English used in Poland
        code = name.replace("-", "_").split("_")[0].lower()
        return code if len(code) == 2 else "en"
    name = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") \
        or locale.getlocale()[0] or "en"
    code = name.split("_")[0].split(".")[0].lower()
    return code if code.isalpha() and len(code) == 2 else "en"
