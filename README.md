# MusicIntake

Checks a downloads folder for albums, matches each one against MusicBrainz (using
beets' matching engine), rewrites tags to match your library, fetches the largest
cover art it can find, renames everything and moves the album into your library.
Anything that looks wrong is flagged instead of moved.

## Running

- **Install (any PC):** download `MusicIntake-Setup-<version>.exe` from the
  [releases page](https://github.com/mversion/musicintake/releases) and run it. It includes
  everything, ffmpeg too. It installs for the current user without an admin prompt,
  adds a Start menu entry and an uninstaller, and upgrades in place, keeping your settings.
- **Portable:** copy the whole `package\MusicIntake` folder (the exe needs the `engine` folder beside it).
  A portable copy doesn't start with Windows or update itself; only an installed one does.
- **From source:** `cd desktop; npx tauri dev` (the shell runs the engine from `.venv`).
  The classic PySide6 app still runs with `.venv\Scripts\pythonw run_musicintake.py`.
- **Command line:**
  `.venv\Scripts\python -m musicintake preview` (changes nothing), or
  `.venv\Scripts\python -m musicintake process`.
  Both accept `--source` and `--dest` to override the settings.
- **Rebuild the app and installer:** `powershell -ExecutionPolicy Bypass -File build.ps1`.
  This needs Node, Rust (MSVC) and Inno Setup 6 on the build PC. The ffmpeg "essentials" build is downloaded once
  (checksum-verified) into `vendor\ffmpeg` and bundled; the installed app needs nothing else.
  Bump `__version__` in `musicintake\__init__.py` first.

## How it's built (since 0.6.0)

- `MusicIntake.exe` is a Tauri 2 shell (Rust, `desktop\src-tauri`) with a TypeScript
  interface (`desktop\src`): the window, tray icon and tray flyout.
- `engine\musicintake-engine.exe` is the Python engine (`musicintake serve`, see
  `musicintake\server.py`), which the shell starts hidden and talks to in JSON lines over
  stdin/stdout. Matching, tagging, filing, watching, start-with-Windows and updates live there.
- The shell understands `--background` (start in the tray, used at sign-in), `--updated`
  (after an update) and `--quit` (closes a running copy; the installer uses it).
- 0.5.0 and earlier were a PySide6 app (`musicintake\gui`, built by `build-classic.ps1`).
  The installer keeps the same AppId, so 0.6.0 upgrades them in place.

## Updates

An installed copy checks this repository's GitHub Releases once a day (Settings › About and
updates has the **Check for updates** button; Settings › App has the switch). When a newer version is out, you get a
notification and an **Update to version …** item in the tray menu. Updating:

1. downloads `MusicIntake-Setup-<version>.exe` from the release,
2. checks its size and the SHA-256 that GitHub publishes for it (a mismatch cancels),
3. runs it silently over the installation (`/VERYSILENT /UPDATE=1 /DIR=<install folder>`),
   which closes MusicIntake, replaces the program files and starts it again.

Settings, history and the review folders are untouched. A copy run from a build folder
(`package\MusicIntake`) can't update itself; rebuild it instead.

## Releasing a new version

1. Bump `__version__` in `musicintake\__init__.py`.
2. `powershell -ExecutionPolicy Bypass -File build.ps1` (use `-OutDir release` if the
   `package` copy is running).
3. Commit, tag `v<version>`, push, then create a GitHub release for the tag with
   `installer\MusicIntake-Setup-<version>.exe` attached and "What's new" notes.
   Installed copies offer the update within a day.

## What a run does

1. **Scan (preview)** finds every album folder in the source folder. Batch folders
   holding several albums work, and so do `CD1`/`Disc 2` subfolders. For each album:
   - every file is test-decoded with ffmpeg
   - the album is matched on MusicBrainz, by existing IDs if present, otherwise by search
   - the genre is looked up on Last.fm
   - the cover is checked, and searched online if it's below the minimum size

   Each album then shows a before/after preview. Nothing is changed.
2. **Process**:
   - **Ready** albums (no warnings or errors) are copied into a staging folder in
     the library, tagged, re-read to verify, renamed into place, and then removed
     from the source.
   - **Needs review** / **Blocked** albums are moved to `source\_review`. Open one,
     check the alerts, re-match it if needed, and use *Apply this album*.
     Warnings can be overridden; errors can't.
   - Rip logs and cue sheets (`.log`, `.cue`) go with the album, and cue sheets are
     updated to the new file names. Other leftovers go to `source\_leftovers\<album>`.
     Nothing is deleted except the original audio files once their tagged copies are safely in place.

## Watch mode (Settings › Watch)

With watching on, MusicIntake runs from the system tray. Closing the window
keeps it running; quit from the tray icon's menu. With *Start with Windows*
ticked, it also starts hidden at sign-in. Every minute it looks at each album
folder in the source:

1. **Still changing?** It waits until the folder has been unchanged for 5 minutes
   and no file is held open by the download client.
2. **Analyse** the album, the same as a Scan.
3. **Clean, and the match is ≥ 98%:** filed into the library, with an
   "Added to your library" notification.
4. **Looks incomplete** (missing tracks, `.part` files, no match yet): it's left
   alone and re-checked when the folder changes. If 24 hours pass with no
   change, it goes to `_review`.
5. **Anything else** (warnings, errors, or a match between your normal threshold
   and 98%): it goes to `_review` with a "Needs review" notification.

If [Sticky](https://github.com/mversion/sticky) is installed, filed albums pop up there
instead, with the cover (Settings › App › *Show an alert in Sticky when an album is
filed*). Albums you file yourself get one too; a Process run that files several gets
one alert for the lot. Sticky's own settings decide the sound and how long it stays.

A folder is analysed once per change, so a stuck album doesn't trigger repeated
lookups. Only one copy of the app runs at a time; launching it again just opens
the running one. `python -m musicintake watch [--interval S] [--settle MIN]`
runs the same loop in a console.

## Albums already in the library (Settings › Duplicates)

Before filing, the app looks for the same artist and album title in the library. It
indexes folder names with the folder pattern and ignores year, case, punctuation,
"&"/"and" and a leading "The". Tags and quality are read only from matching folders.

- **Same album:** the same MusicBrainz release ID, or the same edition name. Copies are
  compared on completeness first, then quality (lossless > lossy, then bit depth,
  then sample rate).
  - **Download is better:** it replaces the library copy. The old folder is renamed
    aside, the new one moved in, and only then is the old one sent to the Recycle Bin.
    If anything fails, it's put back.
  - **Same or worse:** the download goes to the Recycle Bin.
- **Another edition:** a different edition name, e.g. "(Deluxe Edition)" or a
  MusicBrainz disambiguation. Both are kept, and the new one gets its edition added to
  the folder name. If the names would still clash, it goes to review.

## Reviewing an album

- **Accept changes** files the album with everything the preview shows (tags, names, cover,
  replacing an older copy), ignoring its alerts after a confirmation that lists them. It's
  only unavailable when there's no match to file it under, or the library folder already
  exists. Unfinished `.part` files and files that don't belong to the release stay behind.
- **Delete album** sends the whole album folder to the Recycle Bin.
- **Edit tags** on the Tags tab: double-click a value in *After*. Album-wide tags (album,
  album artist, date, genre, label…) change on every track; others on the selected track
  only. Clear a value to remove the tag; *Add tag…* adds one to the selected track (or to
  every track, for album-wide tags). Folder and file names follow the edits. *Re-analyse*
  starts over and discards edits.

## History

The History tab lists everything the app has done: filed, replaced, sent to the
Recycle Bin, sent to review, failed. Each entry says whether you or the watcher did
it. Search covers artist, album, year, folders and details. Double-click an entry to
open its folder; right-click to open it on MusicBrainz or copy the path. History is
stored in `%APPDATA%\MusicIntake\history.sqlite`. Runs from before the history
existed were imported once from the log.

## Alerts

| Level | Examples | Effect |
|---|---|---|
| Error | file fails to decode, 0-byte file, `.part`/`.!qB` leftovers, files that don't belong to the release, no match, destination folder already exists, path too long | Blocked |
| Warning | match below the similarity threshold, missing tracks, track lengths that differ from MusicBrainz, mixed formats or sample rates, cover still below minimum, online cover doesn't resemble the existing one, WAV files, low-bitrate lossy files, two downloads mapping to one library folder | Needs review |
| Info | tags removed, cover replaced, genre not found, leftovers archived | Doesn't block |

## Tagging rules (matching the reference library)

- **Core tags** are always written, using the same names and formats as
  `Medium Build - 2024 - Country`: TITLE, ARTIST, ALBUM, ALBUMARTIST and
  ALBUM ARTIST, DATE (year), ORIGINALDATE, ORIGINALYEAR, GENRE,
  TRACKNUMBER `01/12`, TOTALTRACKS, DISCNUMBER `1/1`, TOTALDISCS, LABEL, MEDIA,
  RELEASETYPE, RELEASESTATUS, and the MusicBrainz IDs.
- **Other tags already in the file are kept.** The exceptions are empty values,
  `BPM=0`, and aliases that duplicate a core tag (TRACKTOTAL, DISCTOTAL, TRACKC,
  DISCC, TRACK, DISC, YEAR, ALBUM_ARTIST; editable in Settings). Release-specific
  extras (barcode, catalog number, country, publisher, sort names) are refreshed
  from the match when present.
- **Cover:** `folder.jpg` is saved at full resolution (never recompressed if it's
  already a JPEG). The embedded copy is resized to 1200 px, with picture type
  "front" and description `cover.jpg`.
- **Multi-disc** albums go into one folder with continuous file numbering (01–24).
  The TRACKNUMBER/DISCNUMBER tags stay per disc, so players still show the discs.
- **FLAC, Ogg and Opus** get Vorbis comments. **AIFF and WAV** get ID3v2.3 using
  Picard's frame names.

## Files

`%APPDATA%\MusicIntake\settings.json` holds the settings, and `musicintake.log`
next to it is the log.

| Module | Role |
|---|---|
| `scanner.py` | finds album folders |
| `audio.py` | tag reading and writing |
| `beets_bridge.py` | MusicBrainz matching and Last.fm genre lookup via beets |
| `artwork.py` | cover search and selection |
| `checks.py` | ffmpeg decode test |
| `planner.py` | builds the before/after plan and alerts |
| `executor.py` | applies a plan safely |
| `gui/` | the window |

## Licences

The installer bundles FFmpeg (the gyan.dev "essentials" build, GPL), used only to
test-decode audio. Its licence is installed next to it in `ffmpeg\LICENSE.txt`; source is at
[ffmpeg.org](https://ffmpeg.org/download.html). Matching uses [beets](https://beets.io)
(MIT) and MusicBrainz data.
