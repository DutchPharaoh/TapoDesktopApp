"""TapoDesk — a Windows desktop viewer for your Tapo cameras (unofficial)."""
from __future__ import annotations

import sys
from pathlib import Path

__version__ = "1.1.0"


def resource_path(rel: str) -> Path:
    """Path to a bundled resource, both from source and from a PyInstaller build."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel
