# Builds a runnable copy of the desktop app without an installer:
#   desktop\preview\MusicIntake\MusicIntake.exe   (Tauri shell)
#   desktop\preview\MusicIntake\engine\           (the Python engine, PyInstaller, plus ffmpeg)
# A copy run from here doesn't start with Windows or update itself; only an installed one does.
# Run from this folder:  powershell -ExecutionPolicy Bypass -File build-preview.ps1
$ErrorActionPreference = "Stop"
$app = Split-Path $PSScriptRoot -Parent
& "$app\build.ps1" -PackageOnly -OutDir "desktop\preview"
