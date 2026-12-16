"""Keyboard shortcuts as text ("Ctrl+Shift+H") and as Windows RegisterHotKey values. No Windows calls here."""

MODIFIERS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8, "cmd": 0x8}  # MOD_ALT, MOD_CONTROL, ...
MOD_NOREPEAT = 0x4000
DEFAULTS = {"reply": "Ctrl+Enter", "reply_all": "Ctrl+Shift+Enter", "history": "Ctrl+Shift+H"}
LABELS = {"reply": "Reply to allies", "reply_all": "Reply to all", "history": "Show recent translations"}

KEYS = {"Enter": 0x0D, "Space": 0x20, "Tab": 0x09, "Backspace": 0x08, "PgUp": 0x21, "PgDn": 0x22, "End": 0x23,
        "Home": 0x24, "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28, "Insert": 0x2D, "Delete": 0x2E}
KEYS.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
KEYS.update({str(n): 0x30 + n for n in range(10)})
KEYS.update({f"F{n}": 0x6F + n for n in range(1, 25)})
BY_CODE = {code: name for name, code in KEYS.items()}
# Other names a key goes by, Tk's keysyms among them
ALIASES = {"return": "Enter", "prior": "PgUp", "next": "PgDn", "pageup": "PgUp", "pagedown": "PgDn",
           "del": "Delete", "ins": "Insert", "control": "Ctrl", "control_l": "Ctrl", "control_r": "Ctrl"}
_BY_LOWER = {name.lower(): name for name in KEYS}


def key_name(name: str) -> str | None:
    """The name used here for a key, or None if it cannot be a shortcut's key."""
    lower = name.strip().lower()
    return _BY_LOWER.get(ALIASES.get(lower, lower).lower())


def normalize(text: str) -> str | None:
    """'ctrl+shift+h' -> 'Ctrl+Shift+H'. None unless it is modifiers then one key, with a modifier or an F key."""
    parts = [p.strip() for p in str(text).split("+")]
    *mods, key = parts
    mods = [ALIASES.get(m.lower(), m).lower() for m in mods]
    key = key_name(key) if key else None
    if not key or any(m not in MODIFIERS for m in mods) or len(set(mods)) != len(mods):
        return None
    if not mods and not (key.startswith("F") and len(key) > 1):
        return None  # a bare letter would stop the player typing it
    ordered = [m for m in ("ctrl", "alt", "shift", "win", "cmd") if m in mods]
    return "+".join([m.capitalize() for m in ordered] + [key])


def parse(text: str) -> tuple[int, int] | None:
    """(modifiers, virtual key) for RegisterHotKey."""
    name = normalize(text)
    if not name:
        return None
    *mods, key = name.split("+")
    flags = MOD_NOREPEAT
    for m in mods:
        flags |= MODIFIERS[m.lower()]
    return flags, KEYS[key]


def merged(stored) -> dict:
    """The stored shortcuts over the defaults, each one valid."""
    out = dict(DEFAULTS)
    if isinstance(stored, dict):
        for action, text in stored.items():
            if action in out and normalize(text):
                out[action] = normalize(text)
    return out
