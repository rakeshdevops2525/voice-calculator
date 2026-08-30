"""Application logging setup.

Logs are written to ``logs/app.log`` (relative to the project root) and echoed to
the console. Raw audio data and full recordings are never logged; only textual
status, error messages, and transcribed text are captured.
"""

from __future__ import annotations

import logging
from pathlib import Path

_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
_LOG_FILE = _LOG_DIR / "app.log"

_configured = False


def _configure_root_logger() -> None:
    """Set up the root logger once with a file handler and a console handler."""
    global _configured
    if _configured:
        return

    _LOG_DIR.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(_LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

    # Third-party libraries are chatty at INFO (comtypes regenerates its COM type
    # cache on first pyttsx3 use, huggingface_hub narrates model downloads). Raise
    # their threshold so application logs stay readable.
    for noisy in (
        "comtypes",
        "huggingface_hub",
        "httpx",
        "httpcore",
        "hf_xet",
        "urllib3",
        "filelock",
        "faster_whisper",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Return a module-scoped logger configured to write to ``logs/app.log``.

    Args:
        name: Typically ``__name__`` of the calling module.

    Returns:
        A configured ``logging.Logger`` instance.
    """
    _configure_root_logger()
    return logging.getLogger(name)
