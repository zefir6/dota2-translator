@echo off
rem Builds dist\DotaTranslator.exe. Needs Python 3.11+ from python.org.
cd /d "%~dp0\.."
python -m pip install --upgrade pyinstaller || exit /b 1
python -m PyInstaller --noconfirm --clean --onefile --windowed --name DotaTranslator --paths . ^
  --hidden-import dota_translator.tk_app --exclude-module dota_translator.gtk_app ^
  --add-data "dota_translator\glossary.json;dota_translator" packaging\launcher.py || exit /b 1
