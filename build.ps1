# Builds the MusicIntake desktop app and its installer:
#   package\MusicIntake\MusicIntake.exe            the app (Tauri + Rust shell, TypeScript interface)
#   package\MusicIntake\engine\                    the Python engine it runs hidden, plus ffmpeg
#   installer\MusicIntake-Setup-<version>.exe      all-in-one installer; upgrades 0.5.0 and later in place
# Run from this folder:  powershell -ExecutionPolicy Bypass -File build.ps1 [-PackageOnly]
#   -PackageOnly  build the app folder only, skip the installer
#   -OutDir X     build into X\MusicIntake instead of package (e.g. while the package copy is running)
# The version comes from musicintake\__init__.py (__version__) and is stamped on the app too.
# Needs Python (the .venv is made here), Node, Rust (MSVC) and Inno Setup 6
# (winget install JRSoftware.InnoSetup). ffmpeg is fetched automatically.
# The classic PySide6 app is built by build-classic.ps1 instead.
param([switch]$PackageOnly, [string]$OutDir = "package")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$root = $PSScriptRoot

if (-not (Test-Path .venv)) {
    python -m venv .venv
}
.\.venv\Scripts\python -m pip install -q -r requirements.txt pyinstaller
$version = (Select-String -Path musicintake\__init__.py -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
if (-not (Test-Path musicintake.ico)) {
    .\.venv\Scripts\python tools\make_icon.py
}

# ffmpeg (used for the corrupt-file check) with its licence. The "essentials" build from
# gyan.dev is half the size of the full build and has every audio decoder needed.
# It's downloaded once into vendor\ffmpeg.
$vendor = "vendor\ffmpeg"
if (-not (Test-Path "$vendor\ffmpeg.exe")) {
    $url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    $zip = Join-Path $env:TEMP "ffmpeg-release-essentials.zip"
    Write-Host "Downloading ffmpeg essentials build..."
    Invoke-WebRequest $url -OutFile $zip
    $expected = (Invoke-WebRequest "$url.sha256").Content.Trim().ToLower()
    $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $expected) { throw "ffmpeg download checksum mismatch" }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    New-Item -ItemType Directory -Force $vendor | Out-Null
    $archive = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
        foreach ($entry in $archive.Entries) {
            if ($entry.FullName -match '/bin/ffmpeg\.exe$') {
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, "$vendor\ffmpeg.exe", $true)
            } elseif ($entry.FullName -match '^[^/]+/LICENSE$') {
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, "$vendor\LICENSE.txt", $true)
            }
        }
    } finally {
        $archive.Dispose()
        Remove-Item $zip
    }
}

# 1. The shell (window, tray, flyout), stamped with the engine's version.
Push-Location desktop
try {
    if (-not (Test-Path node_modules)) { npm install --no-fund --no-audit }
    $versionConfig = Join-Path $env:TEMP "musicintake-tauri-version.json"
    Set-Content -Path $versionConfig -Value "{ `"version`": `"$version`" }" -Encoding ascii
    npx tauri build --no-bundle --config $versionConfig
    if ($LASTEXITCODE -ne 0) { throw "Tauri build failed" }
} finally {
    Pop-Location
}

# 2. The engine: a console program the shell starts hidden ("musicintake-engine serve").
# beets loads its metadata-source and genre plugins by name at runtime and ships
# default config and genre lists as data files, so collect them whole.
.\.venv\Scripts\pyinstaller --noconfirm --clean --console --name musicintake-engine `
    --distpath desktop\engine-dist --workpath desktop\engine-build --specpath desktop\engine-build `
    --collect-all beets --collect-all beetsplug --collect-all mediafile --collect-all confuse `
    --hidden-import beetsplug.musicbrainz --hidden-import beetsplug.lastgenre `
    --exclude-module PySide6 --exclude-module shiboken6 `
    run_musicintake.py
if ($LASTEXITCODE -ne 0) { throw "Engine build failed" }

# 3. Put them together.
$out = "$OutDir\MusicIntake"
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force "$out\engine\ffmpeg" | Out-Null
Copy-Item "desktop\src-tauri\target\release\musicintake.exe" "$out\MusicIntake.exe"
Copy-Item -Recurse "desktop\engine-dist\musicintake-engine\*" "$out\engine"
Copy-Item "$vendor\*" "$out\engine\ffmpeg"

if ($PackageOnly) {
    Write-Host "App: $root\$out\MusicIntake.exe"
    return
}

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found. Install it with: winget install JRSoftware.InnoSetup" }
& $iscc /Q "/DAppVersion=$version" "/DPackageDir=$OutDir" installer.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

Write-Host "App: $root\$out\MusicIntake.exe"
Write-Host "Installer: $root\installer\MusicIntake-Setup-$version.exe"
