"""Command line. Picks the front end for this system."""
import argparse
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, gsi, kde, update
from .config import DATA_DIR, Config
from .translate import TranslationError, Translator

APP_ID = "io.github.dota_translator"
LINUX = sys.platform not in ("win32", "darwin")


def desktop_file() -> Path:
    return Path.home() / ".local/share/applications" / f"{APP_ID}.desktop"


def install(config) -> int:
    if LINUX:
        install_menu_entry()
    dota = gsi.find_dota(config["dota_dir"])
    if not dota:
        print(f'Dota 2 was not found. Set "dota_dir" in {config.path}', file=sys.stderr)
        return 1
    changed = gsi.install(dota, config["port"], config["token"])
    print(f"Chat feed config: {dota / 'cfg/gamestate_integration' / gsi.CFG_NAME}")
    if changed:
        print("Restart Dota 2 once so it picks up the feed.")
    return 0


def launch_command() -> str:
    return f'"{Path(__file__).resolve().parent.parent / "dota-translator"}"'


def menu_entry() -> str:
    command = launch_command()
    return f"""[Desktop Entry]
Type=Application
Name=Dota Translator
Comment=Live Dota 2 chat translation
Exec={command}
Icon=preferences-desktop-locale
Categories=Game;Utility;
Actions=reply;reply-all;history;quit;

[Desktop Action reply]
Name=Reply to allies
Exec={command} reply

[Desktop Action reply-all]
Name=Reply to all
Exec={command} reply --all

[Desktop Action history]
Name=Show recent translations
Exec={command} history
X-KDE-Shortcuts={kde.DEFAULTS["history"]}

[Desktop Action quit]
Name=Quit
Exec={command} quit
"""


def reload_menu():
    """KDE takes up the entry's shortcuts when its menu cache is rebuilt."""
    if shutil.which("kbuildsycoca6"):
        try:
            subprocess.run(["kbuildsycoca6"], timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def install_menu_entry():
    path = desktop_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(menu_entry(), encoding="utf-8")
    reload_menu()
    print(f"Menu entry:       {path}")


def refresh_menu_entry():
    """An update can add actions. Leaves the entry alone if there is none or it starts another copy."""
    path = desktop_file()
    try:
        current = path.read_text(encoding="utf-8")
        if current != menu_entry() and f"Exec={launch_command()}" in current.splitlines():
            path.write_text(menu_entry(), encoding="utf-8")
            reload_menu()
    except OSError:
        pass


def uninstall(config) -> int:
    dota = gsi.find_dota(config["dota_dir"])
    if dota:
        gsi.uninstall(dota)
    if LINUX:
        desktop_file().unlink(missing_ok=True)
        reload_menu()
    print("Removed the feed config.")
    if DATA_DIR.exists():
        size = sum(f.stat().st_size for f in DATA_DIR.rglob("*") if f.is_file())
        shutil.rmtree(DATA_DIR, ignore_errors=True)
        print(f"Removed the downloaded model and llama.cpp ({size / (1 << 30):.1f} GB) from {DATA_DIR}")
    print(f"Settings are still in {config.path.parent}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="dota-translator", description="Live Dota 2 chat translation overlay.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--hidden", action="store_true", help="start without opening the settings window")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("install", help="set up Dota's chat feed and a menu entry")
    sub.add_parser("uninstall", help="undo install")
    sub.add_parser("demo", help="show sample lines, translated for real")
    sub.add_parser("quit", help="stop the running app")
    reply = sub.add_parser("reply", help="open the reply box (bind this to a shortcut)")
    reply.add_argument("--all", action="store_true", help="to all chat instead of allies")
    sub.add_parser("history", help="show or hide recent translations (bind this to a shortcut)")
    text = sub.add_parser("translate", help="translate one line in the terminal")
    text.add_argument("text", nargs="+")
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    config = Config()
    # The packaged Windows program has no console, and what the Mac one says goes nowhere unless run in a terminal
    unseen = sys.stderr is None or (update.FROZEN and not sys.stderr.isatty())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        filename=config.path.with_name("app.log") if unseen else None)
    if sys.platform == "darwin":  # Python from python.org looks for certificates of its own, missing on other Macs
        os.environ.setdefault("SSL_CERT_FILE", "/etc/ssl/cert.pem")
    if args.command == "install":
        return install(config)
    if args.command == "uninstall":
        return uninstall(config)
    if args.command == "translate":
        started = time.monotonic()
        model = None
        if config["engine"] == "local":
            from .local import LocalModel
            model = LocalModel(config)
            model.start()
        try:
            result = Translator(config, model).translate(" ".join(args.text), config["target"])
        except TranslationError as e:
            print(f"Failed: {e}", file=sys.stderr)
            return 1
        finally:
            if model:
                model.stop()
        print(f"{result.text}\n[{result.lang}, {result.engine}, {time.monotonic() - started:.1f}s]")
        return 0
    if LINUX:
        from .gtk_app import run
        refresh_menu_entry()
    else:
        from .tk_app import run
    return run(config, argv)
