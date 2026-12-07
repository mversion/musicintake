"""File integrity checks that need ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def find_ffmpeg(configured: str) -> str | None:
    """Settings path first, then the copy the installer bundles, then PATH."""
    if configured and Path(configured).is_file():
        return configured
    if getattr(sys, "frozen", False):
        bundled = Path(sys.executable).parent / "ffmpeg" / "ffmpeg.exe"
        if bundled.is_file():
            return str(bundled)
    return shutil.which("ffmpeg")


def decode_error(ffmpeg: str, path: Path) -> str | None:
    """Fully decode the file; return the first error ffmpeg reports, if any."""
    try:
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-err_detect", "crccheck+bitstream+buffer",
             "-i", str(path), "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=600, creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return "decode check timed out"
    lines = [ln.strip() for ln in result.stderr.splitlines() if ln.strip()]
    if result.returncode != 0 or lines:
        return lines[0] if lines else f"ffmpeg exited with code {result.returncode}"
    return None


def decode_errors(ffmpeg: str, paths: list[Path]) -> dict[Path, str]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = pool.map(lambda p: (p, decode_error(ffmpeg, p)), paths)
        return {p: err for p, err in results if err}
