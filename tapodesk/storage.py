"""Where TapoDesk keeps its files, and how the login session is protected.

The password is never stored. Only the session tokens are saved, and on Windows
they are encrypted with DPAPI (``CryptProtectData``), so only your own Windows
account on this PC can read them.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

APP_NAME = "TapoDesk"


def _base(env: str, fallback: str) -> Path:
    root = os.environ.get(env)
    return Path(root) / APP_NAME if root else Path.home() / fallback / APP_NAME


def config_dir() -> Path:
    p = _base("APPDATA", ".config")
    p.mkdir(parents=True, exist_ok=True)
    return p


def cache_dir() -> Path:
    p = _base("LOCALAPPDATA", ".cache") / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_export_dir() -> Path:
    for name in ("Videos", "Video's", "Movies"):
        p = Path.home() / name
        if p.is_dir():
            return p / APP_NAME
    return Path.home() / APP_NAME


# -- DPAPI -----------------------------------------------------------------

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _ENTROPY = b"TapoDesk-session-v1"

    def _to_blob(data: bytes) -> _Blob:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    def _from_blob(blob: _Blob) -> bytes:
        out = ctypes.string_at(blob.pbData, blob.cbData)
        _kernel32.LocalFree(blob.pbData)
        return out

    def protect(data: bytes) -> bytes:
        src, ent, dst = _to_blob(data), _to_blob(_ENTROPY), _Blob()
        if not _crypt32.CryptProtectData(
            ctypes.byref(src), "TapoDesk", ctypes.byref(ent), None, None, 0x1, ctypes.byref(dst)
        ):
            raise OSError("CryptProtectData failed")
        return _from_blob(dst)

    def unprotect(data: bytes) -> bytes:
        src, ent, dst = _to_blob(data), _to_blob(_ENTROPY), _Blob()
        if not _crypt32.CryptUnprotectData(
            ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(dst)
        ):
            raise OSError("CryptUnprotectData failed")
        return _from_blob(dst)

    PROTECTED = True
else:  # development on Linux/macOS: plain file with 0600 permissions

    def protect(data: bytes) -> bytes:
        return data

    def unprotect(data: bytes) -> bytes:
        return data

    PROTECTED = False


def _session_file() -> Path:
    return config_dir() / "session.bin"


def save_session(d: dict[str, Any]) -> None:
    path = _session_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(protect(json.dumps(d).encode()))
    if not PROTECTED:
        os.chmod(tmp, 0o600)
    tmp.replace(path)


def load_session() -> dict[str, Any] | None:
    path = _session_file()
    if not path.exists():
        return None
    try:
        data = json.loads(unprotect(path.read_bytes()).decode())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def clear_session() -> None:
    try:
        _session_file().unlink()
    except FileNotFoundError:
        pass


# -- simple settings --------------------------------------------------------

def _settings_file() -> Path:
    return config_dir() / "settings.json"


def load_settings() -> dict[str, Any]:
    try:
        data = json.loads(_settings_file().read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d: dict[str, Any]) -> None:
    _settings_file().write_text(json.dumps(d, indent=2), "utf-8")
