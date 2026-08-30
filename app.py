"""Entry point for the AI Voice Calculator desktop application.

Run with::

    python app.py

This module is the single composition point: it configures logging, builds the
calculator engine, the expression parser, and text-to-speech, then hands them to
the Tkinter window. Because every dependency is constructed here and injected, the
optional AI mode can be enabled later without touching the GUI or the calculator.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

from calculator.calculator_engine import CalculationEngine
from calculator.expression_parser import ExpressionParser
from config.settings import SETTINGS
from ui.calculator_window import CalculatorWindow
from utils.logger import get_logger
from voice.text_to_speech import TextToSpeech

logger = get_logger(__name__)


def build_parser() -> ExpressionParser:
    """Return the natural-language parser for the configured mode.

    AI-mode extension point (Requirement 21): when ``SETTINGS.ai_mode`` is enabled,
    return an alternative parser exposing the same ``to_expression(text) -> str``
    and ``normalize_typed(text) -> str`` interface (for example an LLM-backed
    ``AINaturalLanguageParser``). Nothing else in the application needs to change,
    because the GUI and the calculation engine only depend on that interface.

    The default path is fully local and deterministic: no API key, no paid service,
    and no network access.
    """
    if SETTINGS.ai_mode:
        # Intentionally not implemented in this version. Falling back keeps the app
        # usable if the flag is switched on before an AI parser is available.
        logger.warning(
            "ai_mode is enabled but no AI parser is available in this version; "
            "using the local deterministic parser instead."
        )
    return ExpressionParser()


def main() -> None:
    """Launch the desktop application."""
    logger.info(
        "Starting AI Voice Calculator (model=%s, language=%s, tts_enabled=%s, ai_mode=%s).",
        SETTINGS.whisper_model,
        SETTINGS.language,
        SETTINGS.tts_enabled,
        SETTINGS.ai_mode,
    )

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        logger.error("Could not open a graphical window: %s", exc)
        raise SystemExit("A graphical display is required to run the Voice Calculator.") from exc

    tts = TextToSpeech(enabled=SETTINGS.tts_enabled)
    window = CalculatorWindow(
        root,
        engine=CalculationEngine(),
        parser=build_parser(),
        tts=tts,
    )

    def on_close() -> None:
        logger.info("Shutting down.")
        window.close()
        shutdown = getattr(tts, "shutdown", None)
        if callable(shutdown):
            shutdown()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)

    try:
        root.mainloop()
    except Exception as exc:  # noqa: BLE001 - log any unexpected top-level failure.
        logger.exception("Unhandled error in the main loop: %s", exc)
        messagebox.showerror("Voice Calculator", f"Unexpected error: {exc}")
        raise


if __name__ == "__main__":
    main()
