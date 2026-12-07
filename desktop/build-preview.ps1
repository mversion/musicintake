# Builds a runnable preview of the new interface:
#   desktop\preview\MusicIntake\MusicIntake.exe   (Tauri shell)
#   desktop\preview\MusicIntake\engine\           (the Python engine, PyInstaller, plus ffmpeg)
# Run from this folder:  powershell -ExecutionPolicy Bypass -File build-preview.ps1
# Needs Node, Rust (MSVC) and the app's .venv (..\.venv) with PyInstaller.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$app = Split-Path $PSScriptRoot -Parent

if (-not (Test-Path node_modules)) { npm install --no-fund --no-audit }

# 1. The Tauri shell (runs "npm run build" first, then a release compile).
npx tauri build --no-bundle
if ($LASTEXITCODE -ne 0) { throw "Tauri build failed" }

# 2. The engine: a console program the shell starts hidden.
& "$app\.venv\Scripts\python" -m pip install -q pyinstaller
& "$app\.venv\Scripts\pyinstaller" --noconfirm --clean --console --name musicintake-engine `
    --distpath engine-dist --workpath engine-build --specpath engine-build `
    --collect-all beets --collect-all beetsplug --collect-all mediafile --collect-all confuse `
    --hidden-import beetsplug.musicbrainz --hidden-import beetsplug.lastgenre `
    --exclude-module PySide6 --exclude-module shiboken6 `
    "$app\run_musicintake.py"
if ($LASTEXITCODE -ne 0) { throw "Engine build failed" }

# 3. Put them together.
$out = "preview\MusicIntake"
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force "$out\engine" | Out-Null
Copy-Item "src-tauri\target\release\musicintake.exe" "$out\MusicIntake.exe"
Copy-Item -Recurse "engine-dist\musicintake-engine\*" "$out\engine"
if (Test-Path "$app\vendor\ffmpeg") {
    New-Item -ItemType Directory -Force "$out\engine\ffmpeg" | Out-Null
    Copy-Item "$app\vendor\ffmpeg\*" "$out\engine\ffmpeg"
}
Write-Host "Preview: $PSScriptRoot\$out\MusicIntake.exe"
