# Dota Translator

Live translation of Dota 2 chat for Linux, Windows and macOS, drawn over the game:

    [Allies] Blue: Let's Roshan after the fight (Russian: го рошан после драки)

![A translated line shown just above Dota's own chat](docs/screenshot.jpg)

Chat comes from **Game State Integration**, the feed Valve built into Dota for overlays. The app never
reads the game's memory, injects code or sniffs traffic. Valve has not reviewed it; use it at your own risk.

## Install

Download the latest version from [Releases](https://github.com/zefir6/dota2-translator/releases).
Test builds of every change are under [Actions](https://github.com/zefir6/dota2-translator/actions): open a run,
then *Artifacts* (GitHub login needed).

### Linux

    curl -fsSL https://raw.githubusercontent.com/zefir6/dota2-translator/main/install.sh | bash

Then restart Dota once and start **Dota Translator** from the application menu. The [script](install.sh) needs no
root: it downloads the latest release, checks it against its checksum, and puts it in `~/.local/opt/dota-translator`
with a menu entry and a `dota-translator` command in `~/.local/bin`. If something is missing, it tells you what to
install. Running it again updates the app; adding `-s -- --uninstall` after `bash` removes it.

Made for KDE Plasma on Wayland, where the overlay shows above fullscreen windows too. If a panel covers Dota in
Borderless Window mode, focus Dota, press Alt+F3 and choose More Actions > Fullscreen. Sway and Hyprland should
work the same way; GNOME goes through X11. Those three are untested.

#### By hand

1. Install what it uses. Bazzite and other Fedora KDE systems usually have it all already.

   | System | Command |
   |---|---|
   | Fedora | `sudo dnf install python3-gobject gtk3 gtk-layer-shell wl-clipboard xdotool` |
   | Debian, Ubuntu | `sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1 wl-clipboard xdotool` |
   | Arch | `sudo pacman -S python-gobject python-cairo gtk3 gtk-layer-shell wl-clipboard xdotool` |

   Python 3.11 or newer is needed. On X11, use `xclip` instead of `wl-clipboard`.

2. Unpack it where it will stay, and set it up:

       mkdir -p ~/.local/opt
       tar -xzf DotaTranslator-linux.tar.gz -C ~/.local/opt
       ~/.local/opt/dota-translator/dota-translator install

3. Restart Dota once, then start **Dota Translator** from the application menu.

### Windows

1. Unpack `DotaTranslator-windows.zip` and run `DotaTranslator.exe`. It is not code-signed, so SmartScreen may
   stop it: *More info*, then *Run anyway*.
2. In Dota, set **Settings > Video > Display Mode** to **Borderless Window**. Exclusive fullscreen covers overlays.
3. Restart Dota once.

### macOS

For Macs with Apple silicon. This version is untested: nobody has played a match with it yet.

1. Unpack `DotaTranslator-macos.tar.gz` and move **Dota Translator** to Applications.
2. Open it. It is not notarized by Apple, so macOS stops it the first time: go to **System Settings > Privacy &
   Security**, scroll down and choose *Open Anyway*. Or remove the mark of a download in Terminal:
   `xattr -dr com.apple.quarantine "/Applications/Dota Translator.app"`
3. Restart Dota once.

The overlay shows above a full-screen Dota too. The app has no Dock icon: open it again to get the settings, and
*Quit* is there.

### First run

Pick a translation engine in the settings window. For one with a key, follow the link under it to get a key, paste
it, and press **Connect and test**: it checks the key, picks a model if you have not, and translates a line. If
something is wrong it says what, for example a key that belongs to another engine. After that the model menu ends
in **Show all models…** for everything the server offers, and any model name can be typed in. The app finds Dota
through Steam, also when Dota is installed after the app started; if it cannot, the **Dota 2** tab has
**Choose the folder myself**. **Show sample lines** helps place
the overlay without a match. Closing the window leaves the app running; start it again to get the settings back,
and use **Quit** at the bottom to stop it.

### Update and remove

The app looks for a new [release](https://github.com/zefir6/dota2-translator/releases) when it starts, but never during
a match, and asks whether you want it. If you do, it downloads it, checks it against the SHA-256 GitHub publishes, and
restarts. The **About** tab of the settings has **Check now**, and a box to turn off the check at the start; it sends
nothing but an ordinary request to GitHub. A git checkout is never changed: use `git pull`.

To remove the app, run `dota-translator uninstall`
(`DotaTranslator.exe uninstall` in a Windows terminal,
`"/Applications/Dota Translator.app/Contents/MacOS/Dota Translator" uninstall` on a Mac), then delete the program and
its settings folder.

## Translation engines

Chosen in the settings window, each with its own key, model and server address:

- **Remote APIs:** OpenAI, Gemini, Claude, Groq, OpenRouter, DeepSeek, Mistral, Privatemode. Gemini and Groq have
  free tiers, the easiest start. Privatemode runs open models in encrypted memory; for encryption checked on your
  own PC, run its proxy and set the server address to `http://localhost:8080/v1`.
- **This PC:** a model downloaded and run by the app, see below.
- **Custom / local:** any OpenAI-compatible server you run yourself (llama-swap, llama.cpp, LM Studio, Ollama, vLLM).
  The address ends in `/v1`. *Connect and test* finds Ollama, LM Studio, llama.cpp and vLLM on their usual ports.
- **No key:** Google Translate's public endpoint with a Dota slang glossary, then MyMemory when Google
  refuses. Google often does, and MyMemory allows about 5000 characters a day, so an API is better for regular use.

### Running a model on your own PC

Choose **This PC** as the engine. The app looks at the graphics card, the memory and Dota's resolution, and
recommends a model and where to run it:

| Graphics memory left after Dota | Model | Runs on |
|---|---|---|
| 9 GB or more (16 GB cards and up) | Gemma 3 12B (7.3 GB download) | graphics card |
| 3.5 GB or more (8 GB cards at 1080p, 12 GB cards) | Gemma 3 4B (2.5 GB download) | graphics card |
| less, with 12 GB of memory or more | Gemma 3 4B | processor, a few seconds a line |
| less, with less memory | none: use Gemini or Groq, free online | |

Dota is given 3 GB of graphics memory at 1080p, 4 GB at 1440p and 5 GB at 4K, plus 0.5 GB, so the model never
pushes it out. Macs share one memory between everything, so there 6 GB more are kept for macOS: 16 GB runs the 4B
model, 24 GB the 12B one. *Download and start* fetches [llama.cpp](https://github.com/ggml-org/llama.cpp) (its Vulkan build, for
NVIDIA, AMD and Intel cards, or the Metal one on a Mac) and the model, checks both against the SHA-256 their sites publish, and runs them
while the app runs, at low priority. Nothing leaves the PC. You can pick another model or device; choices that may
slow Dota down are marked. The download continues where it stopped if interrupted.

Gemma is Google's model, under the [Gemma Terms of Use](https://ai.google.dev/gemma/terms). The files are kept in
`~/.local/share/dota-translator` (`%LOCALAPPDATA%\dota-translator` on Windows,
`~/Library/Application Support/dota-translator/local-model` on a Mac); `uninstall` deletes them.

If an API fails, the line goes to the no-key services, and the settings window says why. Untick that option to keep
chat on your own server.

## Replies

On Windows and macOS, Ctrl+Enter (allies) and Ctrl+Shift+Enter (all) open the reply box while Dota is in front.
On KDE, choose the keys in System Settings > Keyboard > Shortcuts > *Dota Translator*. None is set for replies at first,
because KDE's shortcuts work in every program, not only in Dota. The *Replies* tab shows the current keys. On other desktops, bind these commands (the tab has buttons to copy them):

    /path/to/dota-translator reply          # allies
    /path/to/dota-translator reply --all    # all chat
    /path/to/dota-translator history        # recent translations, see below

Type, press Enter, and the translation is on the clipboard: open Dota's chat and press Ctrl+V.
*Paste and send it in Dota* does that for you (with `xdotool` on Linux), only while Dota has the focus. It simulates
key presses, so it is off by default. macOS asks for your consent the first time (*Accessibility*), and again after
an update of the app.

## Recent translations

Missed a line in a fight? Ctrl+Shift+H (on Windows, macOS and KDE) shows the last 15 translated lines again, with the time and your own translated replies, in place of the live ones. The same
key hides them, or they go after 20 seconds. Dota keeps the focus.

On Windows and macOS all three shortcuts can be changed on the *Replies* tab: click a box and press the keys. They need Ctrl,
Alt (Option), Shift or Cmd, or an F key, so they never get in the way of typing; the app holds them only while Dota is in front.

## Position and time

Translations appear just above Dota's own chat. No Dota setting moves that chat, so its place is read from the
stylesheet in Dota's data files and scaled to your screen. To place the overlay yourself, untick
*Place it just above Dota's own chat* in the settings, then drag the sliders or type exact values.

Lines stay 1.8 times as long as they do in Dota's chat, since a translation arrives a little later and there is more
to read: 12.6 seconds with Dota's usual 7, longer if you set `dota_hud_chat_fade_time` higher in `autoexec.cfg` or the
launch options. This too can be set by hand instead.

## Limits

- The feed has no nicknames, so players are named by colour. In lobbies with bots the colour can be wrong.
- Dota sends the feed about once a second; translation time comes on top.

## Commands

`install`, `uninstall`, `demo`, `translate "го мид"`, `reply [--all]`, `history`, `quit`, and `--hidden` to start without
the settings window. The Windows `.exe` has no console, so `translate` prints nothing there.

## Building

    python3 -m unittest
    packaging/build-linux.sh        # dist/DotaTranslator-linux.tar.gz
    packaging\build-windows.bat     # dist\DotaTranslator.exe, on Windows with Python 3.11+
    packaging/build-macos.sh        # dist/DotaTranslator-macos.tar.gz, on a Mac with Python 3.13 from python.org

GitHub Actions does this for every push to `main`. To publish a release with all downloads attached, set
`__version__` in `dota_translator/__init__.py`, commit, push, then tag
that same version. Installed copies will pick it up by themselves:

    git tag v0.1.0 && git push origin v0.1.0

## Files

Settings and API keys are in `~/.config/dota-translator/config.json`, `%APPDATA%\dota-translator` on Windows, or
`~/Library/Application Support/dota-translator` on a Mac.
The file is private to your user account, not encrypted.
Chat is not stored.

## License

Free software under the [GNU General Public License](LICENSE), version 3 or later. The slang glossary comes from
an MIT-licensed project, see [THIRD_PARTY.md](THIRD_PARTY.md). Not affiliated with Valve.
