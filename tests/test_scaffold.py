"""Sanity tests for Task 1: config and logger scaffolding."""

from config.settings import SETTINGS
from utils.logger import get_logger, _LOG_FILE


def test_settings_defaults() -> None:
    assert SETTINGS.whisper_model == "base"
    assert SETTINGS.language == "en"
    assert SETTINGS.tts_enabled is True
    assert SETTINGS.auto_speak is False
    assert SETTINGS.ai_mode is False


def test_logger_writes_to_file() -> None:
    logger = get_logger("test_scaffold")
    logger.info("Application startup test log entry")

    assert _LOG_FILE.exists()
    content = _LOG_FILE.read_text(encoding="utf-8")
    assert "Application startup test log entry" in content
