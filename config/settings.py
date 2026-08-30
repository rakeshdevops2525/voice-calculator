"""Centralized application configuration.

All tunable behavior for the Voice Calculator lives here so other modules never
hardcode values like the Whisper model size, language, or window dimensions.
Import ``SETTINGS`` for the shared instance used across the app.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Settings:
    """Application-wide configuration values.

    Attributes:
        whisper_model: faster-whisper model size (e.g. "tiny", "base", "small").
            Smaller models are faster but less accurate; use "tiny" on limited hardware.
        language: Speech recognition language code. Default is English ("en").
            The parser/config are structured so Hindi/Hinglish ("hi") can be added
            later without restructuring this module.
        mic_device: Optional sounddevice input device index. ``None`` uses the
            system default microphone.
        tts_enabled: Whether text-to-speech is available/enabled at all.
        auto_speak: Whether results are spoken automatically after each calculation.
        window_width: Initial Tkinter window width in pixels.
        window_height: Initial Tkinter window height in pixels.
        save_audio: If True, recorded audio is saved to disk (disabled by default
            for privacy; recordings are never persisted unless explicitly enabled).
        ai_mode: When True, a future AI/LLM-based natural language parser would be
            used instead of the local deterministic ExpressionParser. Defaults to
            False (fully offline, no API key required).
    """

    whisper_model: str = "base"
    language: str = "en"
    mic_device: int | None = None
    tts_enabled: bool = True
    auto_speak: bool = False
    window_width: int = 560
    window_height: int = 640
    save_audio: bool = False
    ai_mode: bool = False


# Shared singleton instance used throughout the application.
SETTINGS = Settings()
