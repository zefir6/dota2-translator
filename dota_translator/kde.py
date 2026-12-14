"""The keys KDE has bound to this app's commands. Read only: KDE owns them, and they are changed in its settings.
The menu entry declares the defaults; KDE stores only what differs from them."""
import configparser
import os
import shlex
from pathlib import Path

# KDE's shortcuts work in every program, not only in Dota, so Ctrl+Enter is left to the others
DEFAULTS = {"reply": "Meta+Return", "reply_all": "Meta+Shift+Return", "history": "Ctrl+Shift+H"}
COMMANDS = {"reply": ["reply"], "reply_all": ["reply", "--all"], "history": ["history"]}
MENU_ACTIONS = {"reply": "reply", "reply-all": "reply_all", "history": "history"}  # ids in our menu entry


def _ini(path: Path) -> configparser.RawConfigParser:
    parser = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=("#",),
                                          allow_no_value=True)
    parser.optionxform = str
    try:
        parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        pass
    return parser


def _command_action(entry: Path) -> str | None:
    """Which action a custom command made in System Settings runs, if it is one of ours."""
    try:
        words = shlex.split(_ini(entry).get("Desktop Entry", "Exec", fallback="") or "")
    except ValueError:
        return None
    for i, word in enumerate(words):
        if Path(word).name == "dota-translator":
            return next((action for action, args in COMMANDS.items() if words[i + 1:] == args), None)
    return None


def bindings(app_id: str, config_dir: Path | None = None, data_dir: Path | None = None) -> dict[str, list[str]]:
    """{action: keys as KDE writes them}. An action with no key is left out."""
    config_dir = config_dir or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    data_dir = data_dir or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    stored = _ini(config_dir / "kglobalshortcutsrc")
    menu = _ini(data_dir / "applications" / f"{app_id}.desktop")
    found = {}
    for name, action in MENU_ACTIONS.items():
        key = menu.get(f"Desktop Action {name}", "X-KDE-Shortcuts", fallback="")
        if key:
            found[action] = [key]
    for section in sorted(stored.sections(), key=lambda s: app_id not in s):  # ours first
        if not section.startswith("services]["):
            continue
        entry = section.removeprefix("services][")
        for name, value in stored.items(section):
            if entry == f"{app_id}.desktop":
                action = MENU_ACTIONS.get(name)
                found.pop(action, None)  # changed or cleared: the default no longer applies
            elif name == "_launch" and entry.startswith("net.local."):
                action = _command_action(data_dir / "applications" / entry)
            else:
                action = None
            keys = [k for k in (value or "").split("\\t") if k and k != "none"]
            if action and keys:
                found.setdefault(action, []).extend(keys)
    return found
