#!/bin/sh
# Builds dist/DotaTranslator-linux.tar.gz. GTK comes from the distribution, so there is nothing to compile.
set -eu
cd "$(dirname "$0")/.."
name=dota-translator
rm -rf "build/$name"
mkdir -p "build/$name/dota_translator" dist
cp dota-translator README.md LICENSE THIRD_PARTY.md "build/$name/"
cp dota_translator/*.py dota_translator/*.json "build/$name/dota_translator/"
rm "build/$name/dota_translator/win32.py" "build/$name/dota_translator/mac.py" "build/$name/dota_translator/tk_app.py"
tar -C build --owner=0 --group=0 -czf dist/DotaTranslator-linux.tar.gz "$name"
echo "dist/DotaTranslator-linux.tar.gz"
