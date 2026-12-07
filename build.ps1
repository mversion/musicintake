# Builds the app and its installer:
#   package\MusicIntake\MusicIntake.exe           (portable folder)
#   installer\MusicIntake-Setup-<version>.exe   (all-in-one installer, includes ffmpeg)
# Run from this folder:  powershell -ExecutionPolicy Bypass -File build.ps1 [-PackageOnly]
#   -PackageOnly  rebuild package\MusicIntake only, skip the installer
#   -OutDir X     build into X\MusicIntake instead of package (e.g. while the package copy is running)
# Needs Inno Setup 6 (winget install JRSoftware.InnoSetup). ffmpeg is fetched automatically.
param([switch]$PackageOnly, [string]$OutDir = "package")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) {
    python -m venv .venv
}
.\.venv\Scripts\python -m pip install -q -r requirements.txt pyinstaller

$version = (Select-String -Path musicintake\__init__.py -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
if (-not (Test-Path musicintake.ico)) {
    .\.venv\Scripts\python tools\make_icon.py
}

# beets loads its metadata-source and genre plugins by name at runtime, and
# ships default config and genre lists as data files, so collect them whole.
.\.venv\Scripts\pyinstaller --noconfirm --clean --windowed --distpath $OutDir --name MusicIntake --icon musicintake.ico `
    --collect-all beets --collect-all beetsplug --collect-all mediafile --collect-all confuse `
    --hidden-import beetsplug.musicbrainz --hidden-import beetsplug.lastgenre `
    run_musicintake.py
Remove-Item -Recurse -Force build -ErrorAction SilentlyContinue

# Bundle ffmpeg (used for the corrupt-file check) with its licence. The
# "essentials" build from gyan.dev is half the size of the full build and has
# every audio decoder needed. It's downloaded once into vendor\ffmpeg.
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
$ffDir = "$OutDir\MusicIntake\ffmpeg"
New-Item -ItemType Directory -Force $ffDir | Out-Null
Copy-Item "$vendor\*" $ffDir

if ($PackageOnly) {
    Write-Host "Portable: $PSScriptRoot\$OutDir\MusicIntake\MusicIntake.exe"
    return
}

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found. Install it with: winget install JRSoftware.InnoSetup" }
& $iscc /Q "/DAppVersion=$version" "/DPackageDir=$OutDir" installer.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

Write-Host "Portable: $PSScriptRoot\$OutDir\MusicIntake\MusicIntake.exe"
Write-Host "Installer: $PSScriptRoot\installer\MusicIntake-Setup-$version.exe"
