"""Dota 2 Game State Integration: Valve's own feed for overlays and stream tools.

A small .cfg in Dota's folder makes the game POST JSON to a local port, about once a second.
Chat arrives in "events":
    {"game_time": 812, "event_type": "chat_message", "player_id": 3, "channel_type": 12, "message": "..."}
channel_type 11 is all chat, 12 is the player's own team. An event is repeated in many
consecutive payloads. Nothing here touches the game's process.
"""
import hmac
import json
import logging
import re
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Callable

log = logging.getLogger(__name__)

CFG_NAME = "gamestate_integration_dota_translator.cfg"
MAX_BODY = 4 * 1024 * 1024
PLAYERS = [
    ("Blue", "#3375FF"), ("Teal", "#66FFBF"), ("Purple", "#D64FD6"), ("Yellow", "#F3F00B"),
    ("Orange", "#FF6B00"), ("Pink", "#FE86C2"), ("Olive", "#A1B447"), ("Light blue", "#65D9F7"),
    ("Green", "#16A53A"), ("Brown", "#C07A10"),
]
_PRIVATE_USE = re.compile("[-]")  # Dota's emoticons


@dataclass(frozen=True)
class ChatMessage:
    text: str
    player_id: int | None = None
    channel: str = "all"  # "all" | "team"

    @property
    def speaker(self) -> tuple[str, str]:
        """(colour name, hex). The feed gives a seat, not a nickname."""
        if self.player_id is not None and 0 <= self.player_id < len(PLAYERS):
            return PLAYERS[self.player_id]
        return "Player", "#FFFFFF"


class ChatReader:
    """Turns payloads into chat messages, each reported once."""

    def __init__(self):
        self._seen: OrderedDict = OrderedDict()

    def read(self, payload: dict) -> list[ChatMessage]:
        match = (payload.get("map") or {}).get("matchid")
        out = []
        for event in payload.get("events") or []:
            if not isinstance(event, dict) or event.get("event_type") != "chat_message":
                continue
            raw = event.get("message")
            if not isinstance(raw, str):
                continue
            pid, channel = event.get("player_id"), event.get("channel_type")
            key = (match, event.get("game_time"), pid, channel, raw)
            if key in self._seen:
                continue
            self._seen[key] = True
            if len(self._seen) > 1000:
                self._seen.popitem(last=False)
            text = _PRIVATE_USE.sub("", raw).strip()
            if text:
                out.append(ChatMessage(text, pid if isinstance(pid, int) else None,
                                       "team" if channel == 12 else "all"))
        return out


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        """Without the name lookup HTTPServer adds here: on a Mac it can hold up the start for half a minute."""
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class GSIServer:
    def __init__(self, port: int, token: str, on_message: Callable[[ChatMessage], None],
                 on_command: Callable[[str], None] | None = None):
        """on_command gets {"command": ...} posts, with which a second copy of the app steers the first."""
        self.last_payload = self.last_match = 0.0
        reader, lock, outer = ChatReader(), threading.Lock(), self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def do_POST(self):
                try:
                    length = int(self.headers.get("Content-Length", 0))
                except ValueError:
                    length = -1
                if not 0 <= length <= MAX_BODY:
                    self.close_connection = True
                    return self._reply(413)
                body = self.rfile.read(length)
                try:
                    payload = json.loads(body.decode("utf-8", errors="replace"))
                    sent = str(payload["auth"]["token"])
                except (ValueError, KeyError, TypeError):
                    return self._reply(403)
                if not hmac.compare_digest(sent.encode(), token.encode()):
                    return self._reply(403)
                self._reply(200)
                if "command" in payload:
                    if on_command:
                        on_command(str(payload["command"]))
                    return
                with lock:
                    outer.last_payload = time.monotonic()
                    if payload.get("map"):
                        outer.last_match = outer.last_payload
                    for message in reader.read(payload):
                        on_message(message)

            def _reply(self, code):
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self._server = _Server(("127.0.0.1", port), Handler)
        self.port = self._server.server_port
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def in_match(self) -> bool:
        return bool(self.last_match) and time.monotonic() - self.last_match < 30

    def status(self) -> str:
        now = time.monotonic()
        if self.in_match:
            return "In a match, translating chat"
        if self.last_payload and now - self.last_payload < 30:
            return "Connected to Dota 2, not in a match"
        return "Waiting for Dota 2 (restart it once after the first setup)"

    def stop(self):
        self._server.shutdown()
        self._server.server_close()


def steam_roots(home: Path) -> list[Path]:
    if sys.platform == "win32":
        import winreg
        roots = []
        for hive, key, value in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                                 (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    roots.append(Path(winreg.QueryValueEx(k, value)[0]))
            except OSError:
                pass
        return roots
    if sys.platform == "darwin":
        return [home / "Library/Application Support/Steam"]
    return [home / ".local/share/Steam", home / ".steam/steam",
            home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"]


def find_dota(configured: str = "", home: Path | None = None) -> Path | None:
    """The '.../dota 2 beta/game/dota' folder, from settings or Steam's library list."""
    if configured:
        base = Path(configured).expanduser()
        for c in (base, base / "game" / "dota"):
            if c.name == "dota" and (c / "cfg").is_dir():
                return c
        return None
    home = home or Path.home()
    for steam in steam_roots(home):
        libraries = [steam]
        try:
            vdf = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
            libraries += [Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf)]
        except OSError:
            pass
        for library in libraries:
            dota = library / "steamapps/common/dota 2 beta/game/dota"
            if (dota / "cfg").is_dir():
                return dota
    return None


def cfg_text(port: int, token: str) -> str:
    return f'''"Dota Translator"
{{
    "uri"        "http://127.0.0.1:{port}/"
    "timeout"    "5.0"
    "buffer"     "0.1"
    "throttle"   "0.1"
    "heartbeat"  "10.0"
    "auth"
    {{
        "token"  "{token}"
    }}
    "data"
    {{
        "provider"  "1"
        "map"       "1"
        "events"    "1"
    }}
}}
'''


def install(dota: Path, port: int, token: str) -> bool:
    """Write the feed config. True if it changed, in which case Dota needs a restart."""
    path = dota / "cfg/gamestate_integration" / CFG_NAME
    text = cfg_text(port, token)
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def uninstall(dota: Path) -> bool:
    path = dota / "cfg/gamestate_integration" / CFG_NAME
    if not path.exists():
        return False
    path.unlink()
    return True
