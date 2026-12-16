#!/bin/sh
# Builds dist/DotaTranslator-macos.tar.gz for the kind of Mac it runs on.
# Needs Python 3.11+ with Tk 8.6, such as 3.13 from python.org. PYTHON=... picks another than python3.
set -eu
cd "$(dirname "$0")/.."
python=${PYTHON:-python3}
"$python" -c 'import sys, tkinter; sys.exit(sys.version_info < (3, 11) or tkinter.TkVersion != 8.6)' || {
    echo "Needs Python 3.11+ with Tk 8.6: Tk 9.0 paints the overlay's background black. Try 3.13 from python.org." >&2
    exit 1
}
version=$("$python" -c 'import dota_translator as d; print(d.__version__)')
name=dota-translator
app="build/$name/Dota Translator.app"
rm -rf "build/$name"
mkdir -p "build/$name" dist
"$python" -m pip install --upgrade pyinstaller
"$python" -m PyInstaller --noconfirm --clean --windowed --name "Dota Translator" --paths . \
    --osx-bundle-identifier io.github.dota-translator --hidden-import dota_translator.tk_app \
    --exclude-module dota_translator.gtk_app --add-data "$PWD/dota_translator/glossary.json:dota_translator" \
    --specpath build --distpath "build/$name" packaging/launcher.py
rm -rf "build/$name/Dota Translator"  # the same without the .app around it
plutil -replace CFBundleShortVersionString -string "$version" "$app/Contents/Info.plist"
plutil -replace LSUIElement -bool true "$app/Contents/Info.plist"  # no Dock icon, see mac.set_up()
codesign --force --deep --sign - "$app"  # the changes above broke PyInstaller's signature
codesign --verify --deep --strict "$app"
cp README.md LICENSE THIRD_PARTY.md "build/$name/"
# macOS's own tar would add a ._ file beside many others. Unpacked by the updater, they break the signature.
COPYFILE_DISABLE=1 tar --no-xattrs -C build -czf dist/DotaTranslator-macos.tar.gz "$name"
echo "dist/DotaTranslator-macos.tar.gz"
