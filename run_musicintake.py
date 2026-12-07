"""Entry point for the packaged .exe and for double-click launching."""

import sys

from musicintake.__main__ import run

if __name__ == "__main__":
    sys.exit(run())
