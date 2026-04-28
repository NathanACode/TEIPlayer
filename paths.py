"""Asset and user-data path resolution.

Centralised so source-vs-frozen path differences live in one place:
- asset_dir(): read-only bundled files (PNGs, ONNX model). When frozen by
  PyInstaller --onefile, this is sys._MEIPASS (the temp extraction dir);
  otherwise it's the source directory.
- user_data_dir(): writable per-user dir for settings. Always %APPDATA%/TEIPlayer
  on Windows so settings survive across rebuilds.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def asset_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent


def user_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home()))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / "TEIPlayer"
    d.mkdir(parents=True, exist_ok=True)
    return d


_log_initialised = False


def configure_logging() -> Path:
    """Route logging + uncaught exceptions to %APPDATA%/TEIPlayer/tei.log.
    Idempotent. Returns the log file path."""
    import logging
    import traceback

    global _log_initialised
    log_path = user_data_dir() / "tei.log"
    if _log_initialised:
        return log_path
    _log_initialised = True

    logging.basicConfig(
        filename=str(log_path),
        filemode="w",
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.info("=== TEIPlayer launched (frozen=%s) ===",
                 getattr(sys, "frozen", False))

    def _excepthook(exc_type, exc, tb):
        logging.error("Uncaught exception:\n%s",
                      "".join(traceback.format_exception(exc_type, exc, tb)))
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _excepthook
    return log_path
