"""Getting a translated reply into Dota: the clipboard, and optionally the key presses that paste it."""
import shutil
import subprocess
import time


def copy(text: str) -> bool:
    for command in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(command[0]):
            try:
                # wl-copy stays in the background to serve the clipboard: do not hold its output open
                subprocess.run(command, input=text.encode(), timeout=3, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except (subprocess.SubprocessError, OSError):
                continue
    return False


def dota_focused() -> bool:
    """Dota runs through X11 (its launcher insists on it), so X knows when it has the focus."""
    try:
        out = subprocess.run(["xdotool", "getactivewindow", "getwindowname"],
                             capture_output=True, text=True, timeout=2)
    except (subprocess.SubprocessError, OSError):
        return False
    return out.returncode == 0 and out.stdout.strip() == "Dota 2"


def press_keys(channel: str) -> bool:
    """Open Dota's chat, paste, Enter. Re-checks the focus before each step."""
    deadline = time.monotonic() + 1.5  # the reply box has just closed
    while not dota_focused():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    for key in ("shift+Return" if channel == "all" else "Return", "ctrl+v", "Return"):
        if not dota_focused():
            return False
        try:
            subprocess.run(["xdotool", "key", "--clearmodifiers", key], timeout=2, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError):
            return False
        time.sleep(0.15)
    return True
