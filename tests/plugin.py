"""Loads plugins/homelab.py once for every test. Needs the Python where DeskDot is installed."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]

spec = importlib.util.spec_from_file_location("homelab", ROOT / "plugins" / "homelab.py")
homelab = importlib.util.module_from_spec(spec)
sys.modules["homelab"] = homelab
spec.loader.exec_module(homelab)
