"""Homelab screens for DeskDot. DeskDot loads this file, and the screens are in the folder next to it: keep both."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).parent))

import homelab_screens  # noqa: E402, F401
