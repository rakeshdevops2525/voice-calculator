"""Headless integration tests for the full voice/typed calculation pipeline.

A fake SpeechToText engine stands in for faster-whisper, so these tests exercise the
real parser and real safe evaluator end to end without a microphone, a speech model,
a network connection, or a display.
"""

from decimal import Decimal

import pytest

from calculator.calculator_engine import (
    CalculationEngine,
    DivisionByZeroError,
    InvalidExpressionError,
)
from calculator.expression_parser import ExpressionParser
from calculator.pipeline import CalculationPipeline, ConversionError
from voice.speech_to_text import SpeechRecognitionError, SpeechToText


class FakeSTT(SpeechToText):
    """Returns a canned transcription instead of running a model."""

    def __init__(self, text: str) -> None:
        self._text = text
        self.calls: list[object] = []

    def transcribe(self, audio: object) -> str:
        self.calls.append(audio)
        if not self._text:
            raise SpeechRecognitionError(
                "Sorry, I couldn't understand the calculation. Please try again."
            )
        return self._text


def build_pipeline(spoken_text: str) -> CalculationPipeline:
    return CalculationPipeline(CalculationEngine(), ExpressionParser(), FakeSTT(spoken_text))


@pytest.mark.parametrize(
    "spoken,expected_expression,expected_result",
    [
        ("12 plus 60 plus 47 plus 89", "12 + 60 + 47 + 89", "208"),
        ("100 minus 20 plus 50", "100 - 20 + 50", "130"),
        ("10 plus 20 multiplied by 5", "10 + 20 * 5", "110"),
        ("open bracket 10 plus 20 close bracket multiplied by 5", "(10 + 20) * 5", "150"),
        ("25 percent of 8500", "(25/100)*8500", "2125"),
        ("one hundred twenty five plus fifty", "125 + 50", "175"),
        ("12.5 plus 10.5", "12.5 + 10.5", "23"),
        ("500 divided by 5 plus 25", "500 / 5 + 25", "125"),
    ],
)
def test_voice_pipeline_end_to_end(
    spoken: str, expected_expression: str, expected_result: str
) -> None:
    pipeline = build_pipeline(spoken)

    result = pipeline.from_audio(audio=[0.1, 0.2, 0.3])

    assert result.recognized_text == spoken
    assert result.expression == expected_expression
    assert result.result_text == expected_result
    assert result.history_entry == f"{expected_expression} = {expected_result}"


def test_voice_pipeline_passes_audio_to_the_engine() -> None:
    stt = FakeSTT("12 plus 60")
    pipeline = CalculationPipeline(CalculationEngine(), ExpressionParser(), stt)
    audio = [0.4, 0.5]

    pipeline.from_audio(audio)

    assert stt.calls == [audio]


def test_unrecognized_speech_surfaces_friendly_message() -> None:
    pipeline = build_pipeline("")

    with pytest.raises(SpeechRecognitionError) as excinfo:
        pipeline.from_audio(audio=[0.1])

    assert str(excinfo.value) == (
        "Sorry, I couldn't understand the calculation. Please try again."
    )


def test_unconvertible_speech_surfaces_friendly_message() -> None:
    pipeline = build_pipeline("please order me a pizza")

    with pytest.raises(InvalidExpressionError) as excinfo:
        pipeline.from_audio(audio=[0.1])

    assert str(excinfo.value) == "I couldn't convert that into a valid calculation."


def test_conversion_error_carries_the_transcript() -> None:
    """The GUI needs the transcript to show "You Said" on failure."""
    pipeline = build_pipeline("please order me a pizza")

    with pytest.raises(ConversionError) as excinfo:
        pipeline.from_audio(audio=[0.1])

    assert excinfo.value.recognized_text == "please order me a pizza"


def test_spoken_division_by_zero_surfaces_friendly_message() -> None:
    pipeline = build_pipeline("100 divided by 0")

    with pytest.raises(DivisionByZeroError) as excinfo:
        pipeline.from_audio(audio=[0.1])

    assert str(excinfo.value) == "Cannot divide by zero."


def test_pipeline_without_stt_rejects_audio() -> None:
    pipeline = CalculationPipeline(CalculationEngine(), ExpressionParser(), stt=None)

    with pytest.raises(InvalidExpressionError):
        pipeline.from_audio(audio=[0.1])


@pytest.mark.parametrize(
    "typed,expected_result",
    [
        ("12 + 60 + 47 + 89", "208"),
        ("10 + 20 * 5", "110"),
        ("(10 + 20) * 5", "150"),
        ("12.5 + 10.5", "23"),
        ("10 % 3", "1"),
    ],
)
def test_typed_pipeline_end_to_end(typed: str, expected_result: str) -> None:
    pipeline = build_pipeline("unused")

    result = pipeline.from_typed(typed)

    assert result.recognized_text == ""
    assert result.result_text == expected_result


def test_typed_malicious_input_is_rejected() -> None:
    pipeline = build_pipeline("unused")

    with pytest.raises(InvalidExpressionError):
        pipeline.from_typed("__import__('os').system('dir')")


def test_typed_result_is_decimal() -> None:
    pipeline = build_pipeline("unused")

    assert pipeline.from_typed("12.5 + 10.5").result == Decimal("23")
