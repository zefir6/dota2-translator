"""The keys KDE has bound to this app's commands. Read only: KDE owns them, and they are changed in its settings."""
import configparser
import os
import shlex
from pathlib import Path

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
    found = {}
    for section in stored.sections():
        if not section.startswith("services]["):
            continue
        entry = section.removeprefix("services][")
        for name, value in stored.items(section):
            if entry == f"{app_id}.desktop":
                action = MENU_ACTIONS.get(name)
            elif name == "_launch" and entry.startswith("net.local."):
                action = _command_action(data_dir / "applications" / entry)
            else:
                action = None
            keys = [k for k in (value or "").split("\\t") if k and k != "none"]
            if action and keys:
                found.setdefault(action, []).extend(keys)
    return found
