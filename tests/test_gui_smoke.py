"""Smoke test: the Tkinter window builds and its handlers work without a mic.

Skipped automatically when no graphical display is available. Fake microphone and
speech engines are injected, so no audio hardware or speech model is touched.
"""

from __future__ import annotations

import tkinter as tk

import pytest

from calculator.calculator_engine import CalculationEngine
from calculator.expression_parser import ExpressionParser
from ui.calculator_window import (
    STATUS_DONE,
    STATUS_ERROR,
    STATUS_READY,
    CalculatorWindow,
)
from voice.microphone import MicrophoneError
from voice.speech_to_text import SpeechToText


class FakeTTS:
    """Records what would have been spoken instead of producing audio."""

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.errors: list[str] = []

    @property
    def is_available(self) -> bool:
        return False

    def speak(self, text: str) -> None:
        self.spoken.append(text)

    def speak_result(self, result_text: str) -> None:
        self.spoken.append(result_text)

    def speak_error(self, message: str) -> None:
        self.errors.append(message)


class FakeMic:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.started = False

    def start(self) -> None:
        if self.fail:
            raise MicrophoneError("Microphone not available. Please check your microphone.")
        self.started = True

    def stop(self) -> list[float]:
        return [0.1, 0.2]


class FakeSTT(SpeechToText):
    def transcribe(self, audio: object) -> str:
        return "12 plus 60"


class GibberishSTT(SpeechToText):
    def transcribe(self, audio: object) -> str:
        return "please order me a pizza"


@pytest.fixture()
def root() -> tk.Tk:
    try:
        widget = tk.Tk()
    except tk.TclError:
        pytest.skip("No graphical display available for GUI tests.")
    widget.withdraw()
    try:
        yield widget
    finally:
        widget.update()
        widget.destroy()


def build_window(
    root: tk.Tk,
    mic: FakeMic | None = None,
    stt_factory: object = FakeSTT,
) -> tuple[CalculatorWindow, FakeTTS]:
    tts = FakeTTS()
    window = CalculatorWindow(
        root,
        engine=CalculationEngine(),
        parser=ExpressionParser(),
        tts=tts,
        mic_factory=lambda: mic or FakeMic(),
        stt_factory=stt_factory,
    )
    return window, tts


def test_window_builds_with_ready_status(root: tk.Tk) -> None:
    window, _ = build_window(root)

    assert window._status_var.get() == STATUS_READY
    assert root.title() == "🎙️ Voice Calculator"


def test_typed_calculation_updates_result_and_history(root: tk.Tk) -> None:
    window, _ = build_window(root)

    window._typed_var.set("12 + 60 + 47 + 89")
    window._on_calculate_typed()
    _drain(root, window)

    assert window._result_var.get() == "208"
    assert "12 + 60 + 47 + 89 = 208" in _history(window)
    assert window._status_var.get() == STATUS_DONE


def test_typed_division_by_zero_shows_friendly_error(root: tk.Tk) -> None:
    window, _ = build_window(root)

    window._typed_var.set("10 / 0")
    window._on_calculate_typed()
    _drain(root, window)

    assert window._status_var.get() == STATUS_ERROR
    assert "Cannot divide by zero." in _field(window._expression_text)


def test_typed_malicious_input_shows_invalid_expression(root: tk.Tk) -> None:
    window, _ = build_window(root)

    window._typed_var.set("__import__('os')")
    window._on_calculate_typed()
    _drain(root, window)

    assert window._status_var.get() == STATUS_ERROR
    assert "Invalid mathematical expression." in _field(window._expression_text)


def test_voice_toggle_runs_full_pipeline(root: tk.Tk) -> None:
    window, _ = build_window(root)

    window._on_toggle_listening()  # start
    assert window._is_listening is True

    window._on_toggle_listening()  # stop -> process
    _drain(root, window)

    assert _field(window._you_said_text) == "12 plus 60"
    assert _field(window._expression_text) == "12 + 60"
    assert window._result_var.get() == "72"
    assert "12 + 60 = 72" in _history(window)


def test_failed_conversion_still_shows_what_was_heard(root: tk.Tk) -> None:
    """On a conversion failure the transcript must stay visible for retrying."""
    window, _ = build_window(root, stt_factory=GibberishSTT)

    window._on_toggle_listening()
    window._on_toggle_listening()
    _drain(root, window)

    assert window._status_var.get() == STATUS_ERROR
    assert _field(window._you_said_text) == "please order me a pizza"
    assert "I couldn't convert that into a valid calculation." in _field(
        window._expression_text
    )


def test_microphone_failure_shows_friendly_error(root: tk.Tk) -> None:
    window, _ = build_window(root, mic=FakeMic(fail=True))

    window._on_toggle_listening()

    assert window._is_listening is False
    assert window._status_var.get() == STATUS_ERROR
    assert "Microphone not available." in _field(window._expression_text)


def test_clear_resets_fields(root: tk.Tk) -> None:
    window, _ = build_window(root)
    window._typed_var.set("12 + 60")
    window._on_calculate_typed()
    _drain(root, window)

    window._on_clear()

    assert window._result_var.get() == ""
    assert _field(window._expression_text) == ""
    assert window._status_var.get() == STATUS_READY


def test_clear_history_empties_the_list(root: tk.Tk) -> None:
    window, _ = build_window(root)
    window._typed_var.set("12 + 60")
    window._on_calculate_typed()
    _drain(root, window)
    assert _history(window).strip() != ""

    window._on_clear_history()

    assert _history(window).strip() == ""


def test_auto_speak_speaks_the_result(root: tk.Tk) -> None:
    window, tts = build_window(root)
    window._auto_speak_var.set(True)

    window._typed_var.set("12 + 60")
    window._on_calculate_typed()
    _drain(root, window)

    assert tts.spoken == ["72"]


# --- helpers ---------------------------------------------------------------


def _drain(root: tk.Tk, window: CalculatorWindow, timeout: float = 3.0) -> None:
    """Pump the Tk event loop until the worker thread's updates are applied."""
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        root.update()
        if window._status_var.get() in (STATUS_DONE, STATUS_ERROR):
            break
        time.sleep(0.01)
    root.update()


def _field(widget: tk.Text) -> str:
    return widget.get("1.0", "end").strip()


def _history(window: CalculatorWindow) -> str:
    return window._history_text.get("1.0", "end")
