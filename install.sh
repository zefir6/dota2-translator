#!/usr/bin/env bash
# Installs or updates Dota Translator for the current user. No root needed.
#   curl -fsSL https://raw.githubusercontent.com/zefir6/dota2-translator/main/install.sh | bash
# To remove it:
#   curl -fsSL https://raw.githubusercontent.com/zefir6/dota2-translator/main/install.sh | bash -s -- --uninstall
set -euo pipefail

base=https://github.com/zefir6/dota2-translator/releases/latest/download
package=DotaTranslator-linux.tar.gz
target=$HOME/.local/opt/dota-translator
link=$HOME/.local/bin/dota-translator

say() { printf '%s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

packages() {
    if command -v apt-get >/dev/null; then
        say "sudo apt install python3 python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1 wl-clipboard xdotool"
    elif command -v pacman >/dev/null; then
        say "sudo pacman -S python python-gobject python-cairo gtk3 gtk-layer-shell wl-clipboard xdotool"
    elif command -v rpm-ostree >/dev/null; then
        say "rpm-ostree install python3-gobject gtk3 gtk-layer-shell wl-clipboard xdotool   # then reboot"
    elif command -v dnf >/dev/null; then
        say "sudo dnf install python3 python3-gobject gtk3 gtk-layer-shell wl-clipboard xdotool"
    else
        say "Python 3.11+, PyGObject, pycairo, GTK 3, gtk-layer-shell, wl-clipboard and xdotool"
    fi
}

check_system() {
    [ "$(uname -s)" = Linux ] || die "this installer is for Linux. Windows and macOS: https://github.com/zefir6/dota2-translator/releases"
    [ "$(id -u)" -ne 0 ] || die "run it as your normal user, without sudo"
    for tool in curl tar sha256sum; do
        command -v "$tool" >/dev/null || die "$tool is missing"
    done
    if ! /usr/bin/python3 - <<'PY' 2>/dev/null
import sys
assert sys.version_info >= (3, 11)
import cairo, gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
PY
    then
        die "Python 3.11+ with GTK 3 is missing. Install this, then try again:
  $(packages)"
    fi
    if ! /usr/bin/python3 -c 'import gi; gi.require_version("GtkLayerShell", "0.1")' 2>/dev/null ||
        ! { command -v wl-copy || command -v xclip; } >/dev/null; then
        say "Note: some optional parts are missing, so the overlay or replies may not work fully. To add them:"
        say "  $(packages)"
    fi
}

uninstall() {
    if [ -x "$target/dota-translator" ]; then
        "$target/dota-translator" quit >/dev/null 2>&1 || true
        "$target/dota-translator" uninstall || true
    fi
    rm -rf "$target"
    if [ -L "$link" ]; then rm -f "$link"; fi
    say "Removed."
}

install() {
    check_system
    [ ! -e "$target/.git" ] || die "$target is a git checkout, leaving it alone"
    mkdir -p "$(dirname "$target")" "$(dirname "$link")"
    # Beside the target, so the swap below is a plain rename
    work=$(mktemp -d "$(dirname "$target")/.dota-translator.XXXXXX")
    trap 'rm -rf "$work"' EXIT

    say "Downloading…"
    curl -fsSL --proto '=https' --proto-redir '=https' -o "$work/$package" "$base/$package" || die "the download failed"
    curl -fsSL --proto '=https' --proto-redir '=https' -o "$work/SHA256SUMS.txt" "$base/SHA256SUMS.txt" ||
        die "the download failed"
    grep -F " $package" "$work/SHA256SUMS.txt" > "$work/sum" || die "the release has no checksum for $package"
    (cd "$work" && sha256sum --status -c sum) || die "the download does not match its checksum"
    tar -xzf "$work/$package" -C "$work"
    [ -x "$work/dota-translator/dota-translator" ] || die "the package is incomplete"

    if [ -e "$target" ]; then mv "$target" "$work/old"; fi
    mv "$work/dota-translator" "$target"
    if [ ! -e "$link" ] || [ -L "$link" ]; then ln -sfn "$target/dota-translator" "$link"; fi

    say "Installed in $target"
    "$target/dota-translator" install ||
        say "Dota's chat feed is not set up yet. The app tries again when it starts."
    say ""
    say "Start Dota Translator from the application menu, or run: $target/dota-translator"
    say "If it was already running, quit it and start it again."
}

# Last, so that a download cut short runs nothing
case "${1:-}" in
    "") install ;;
    --uninstall) uninstall ;;
    *) die "unknown option $1" ;;
esac
