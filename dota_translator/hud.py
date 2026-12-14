"""Where Dota draws its in-game chat, and for how long.

No Dota setting moves it, not even the flipped HUD or a larger minimap: the place is written in the game's own
stylesheet, in units of 1/1080 of the screen height. It is read from there, so it follows Valve's patches.
This opens one of the game's data files on disk, never the running game.

The time is the console variable dota_hud_chat_fade_time. The settings menu does not offer it, so it is 7 seconds
unless the player has changed it by hand. Translations stay DURATION_FACTOR times as long.
"""
import logging
import re
import struct
from dataclasses import dataclass, replace
from pathlib import Path

log = logging.getLogger(__name__)
STYLE = ("vcss_c", "panorama/styles", "chat")


@dataclass(frozen=True)
class ChatBox:
    """The defaults are Dota's values in December 2026."""
    width: int = 800
    bottom: int = 220  # from the bottom of the screen to the input line
    lines: int = 162   # height of the messages
    input: int = 33
    fade: float = 7.0  # seconds a line stays


def read_packed(directory: Path, wanted: tuple[str, str, str]) -> bytes:
    """One file out of a Valve .vpk package; wanted is (extension, folder, name)."""
    with open(directory, "rb") as f:
        signature, version, size = struct.unpack("<III", f.read(12))
        if signature != 0x55AA1234 or version not in (1, 2):
            raise ValueError("not a package this app knows")
        if version == 2:
            f.read(16)
        data_start = f.tell() + size
        tree = f.read(size)
    at = 0

    def text():
        nonlocal at
        end = tree.index(b"\0", at)
        value = tree[at:end]
        at = end + 1
        return value
    target = tuple(part.encode() for part in wanted)
    while extension := text():
        while folder := text():
            while name := text():
                _crc, preload, archive, offset, length, _end = struct.unpack_from("<IHHIIH", tree, at)
                at += 18 + preload
                if (extension, folder, name) != target:
                    continue
                head = tree[at - preload:at]
                if archive == 0x7FFF:
                    path, offset = directory, data_start + offset
                else:
                    path = directory.with_name(directory.name.replace("_dir", f"_{archive:03d}"))
                with open(path, "rb") as f:
                    f.seek(offset)
                    return head + f.read(length)
    raise ValueError(f"{wanted[2]} is not in the package")


def parse_style(style: str) -> ChatBox:
    def number(selector, field):
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", style):
            if selector in (s.strip() for s in selectors.split(",")):
                found = re.search(rf"(?:^|[;\s]){field}:\s*(-?\d+)px", body)
                if found:
                    return int(found.group(1))
        raise ValueError(f"no {field} for {selector}")
    box = ChatBox(width=number("DOTAChat#HudChat", "width"), bottom=-number("DOTAChat#HudChat", "y"),
                  lines=number("DOTAChat#HudChat #ChatLinesContainer", "height"))
    if not (200 <= box.width <= 1900 and 0 <= box.bottom <= 900 and 20 <= box.lines <= 800):
        raise ValueError(f"unlikely chat position {box}")
    return box


def find_fade(dota: Path | None, steam: list[Path]) -> float:
    """The player's own value, from where Dota itself would take it: the last of these wins."""
    saved = [p for root in steam for p in root.glob("userdata/*/570/*/**/*convars*.vcfg")]
    saved += [p for root in steam for p in root.glob("userdata/*/570/remote/*convars*.vcfg")]
    accounts = [p for root in steam for p in root.glob("userdata/*/config/localconfig.vdf")]
    places = [(max(saved, key=lambda p: p.stat().st_mtime, default=None), r'^\s*"{}"\s+"([\d.]+)"'),
              (dota / "cfg/autoexec.cfg" if dota else None, r'^\s*"?{}"?\s+"?([\d.]+)'),
              # launch options, of the account used last
              (max(accounts, key=lambda p: p.stat().st_mtime, default=None), r'\+{}\s+([\d.]+)')]
    seconds = ChatBox.fade
    for path, pattern in places:
        try:
            text = path.read_text(encoding="utf-8", errors="replace") if path else ""
            for value in re.findall(pattern.format("dota_hud_chat_fade_time"), text, re.M):
                seconds = float(value)
        except (OSError, ValueError):
            continue
    return clamp("duration", seconds)


def find_chat(dota: Path | None, steam: list[Path] = ()) -> ChatBox:
    return replace(_find_box(dota), fade=find_fade(dota, steam))


def _find_box(dota: Path | None) -> ChatBox:
    if dota:
        try:
            # The compiled file holds the whole stylesheet as text
            return parse_style(read_packed(dota / "pak01_dir.vpk", STYLE).decode("latin-1"))
        except (OSError, ValueError, struct.error) as e:
            log.warning("chat position not found in Dota's files, using the known one: %s", e)
    return ChatBox()


# What the settings sliders offer: field -> (lowest, highest, decimals)
RANGES = {"x": (0, 80, 1), "y": (0, 90, 1), "font_size": (8, 48, 0), "duration": (2, 300, 0)}


def clamp(field: str, value: float) -> float:
    low, high, decimals = RANGES[field]
    value = round(min(high, max(low, value)), decimals)
    return value if decimals else int(value)


# A translation shows up a second or more after Dota's own line, and there is more to read: the translation and the
# original. So it stays longer than the game's own line.
DURATION_FACTOR = 1.8


def auto_seconds(box: ChatBox) -> float:
    low, high, _decimals = RANGES["duration"]
    return min(high, max(low, round(box.fade * DURATION_FACTOR, 1)))


def seconds_on_screen(config, box: ChatBox) -> float:
    return auto_seconds(box) if config["auto_duration"] else config["duration"]


def overlay_place(config, box: ChatBox, width: int, height: int) -> tuple[int, int, int]:
    """(left, up from the bottom, width) in pixels, for this screen size."""
    if not config["auto_position"]:
        return (round(width * config["x"] / 100), round(height * config["y"] / 100),
                round(width * min(45, 100 - config["x"]) / 100))
    unit = height / 1080
    left = max(0, round((width - box.width * unit) / 2))
    above = box.bottom + box.input + box.lines + 4
    return left, round(above * unit), min(width, round(box.width * unit))


def reply_place(config, box: ChatBox, width: int, height: int) -> tuple[int, int]:
    """(left, up from the bottom): on Dota's own input line, or under a hand-placed overlay."""
    left, up, _width = overlay_place(config, box, width, height)
    return (left, round(box.bottom * height / 1080)) if config["auto_position"] else (left, max(0, up - height // 8))
