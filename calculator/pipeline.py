"""Composition of the speech/text -> expression -> result pipeline.

This module holds the orchestration logic that sits between the GUI and the
individual components. Keeping it here (rather than inside the Tkinter window)
means the whole voice pipeline can be exercised headlessly in tests by injecting a
fake :class:`~voice.speech_to_text.SpeechToText`, with no display, microphone, or
speech model required.

The GUI is then a thin renderer: it starts/stops recording, hands the audio to
:meth:`CalculationPipeline.from_audio`, and displays whatever comes back.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from calculator.calculator_engine import (
    CalculationEngine,
    InvalidExpressionError,
    format_result,
)
from calculator.expression_parser import ExpressionParser
from utils.logger import get_logger
from voice.speech_to_text import SpeechToText

logger = get_logger(__name__)

#: Shown when recognized speech could not be mapped to a valid expression.
CONVERSION_ERROR_MESSAGE = "I couldn't convert that into a valid calculation."


class ConversionError(InvalidExpressionError):
    """Recognized speech could not be turned into a valid expression.

    Carries the transcript so the GUI can still show the user what was heard.
    Without it the "You Said" field would stay blank on exactly the failures where
    seeing the transcript matters most for retrying.
    """

    def __init__(self, message: str, recognized_text: str = "", expression: str = "") -> None:
        super().__init__(message)
        self.recognized_text = recognized_text
        self.expression = expression


@dataclass(frozen=True)
class PipelineResult:
    """The outcome of a successful calculation.

    Attributes:
        recognized_text: What the user said (empty for typed input).
        expression: The mathematical expression that was evaluated.
        result: The computed value.
        result_text: The value formatted for display (trailing zeros trimmed).
    """

    recognized_text: str
    expression: str
    result: Decimal
    result_text: str

    @property
    def history_entry(self) -> str:
        """The ``expression = result`` line for the history list."""
        return f"{self.expression} = {self.result_text}"


class CalculationPipeline:
    """Turns spoken audio or typed text into a :class:`PipelineResult`.

    Args:
        engine: Safe expression evaluator.
        parser: Natural language to expression converter.
        stt: Speech recognition engine. Optional so the typed-only path can be
            constructed without loading any speech model.
    """

    def __init__(
        self,
        engine: CalculationEngine,
        parser: ExpressionParser,
        stt: SpeechToText | None = None,
    ) -> None:
        self._engine = engine
        self._parser = parser
        self._stt = stt

    def from_audio(self, audio: Any) -> PipelineResult:
        """Transcribe ``audio`` then calculate the spoken expression.

        Raises:
            ConversionError: If no speech engine is configured, or if the
                recognized text cannot be converted into a valid expression.
            SpeechRecognitionError: If transcription fails or produces nothing
                usable (including silent audio).
            DivisionByZeroError: If the expression divides by zero.
        """
        if self._stt is None:
            raise ConversionError(CONVERSION_ERROR_MESSAGE)
        recognized_text = self._stt.transcribe(audio)
        return self.from_speech_text(recognized_text)

    def from_speech_text(self, recognized_text: str) -> PipelineResult:
        """Convert recognized speech text into an expression and evaluate it."""
        expression = self._parser.to_expression(recognized_text)
        if not expression:
            logger.warning("Recognized text produced an empty expression: %r", recognized_text)
            raise ConversionError(CONVERSION_ERROR_MESSAGE, recognized_text)

        try:
            result = self._engine.calculate(expression)
        except InvalidExpressionError as exc:
            # Distinguish "we heard you but couldn't build maths from it" from a
            # malformed typed expression, per the spec's wording requirements.
            logger.warning("Could not evaluate converted expression %r: %s", expression, exc)
            raise ConversionError(CONVERSION_ERROR_MESSAGE, recognized_text, expression) from exc

        return PipelineResult(
            recognized_text=recognized_text,
            expression=expression,
            result=result,
            result_text=format_result(result),
        )

    def from_typed(self, typed_text: str) -> PipelineResult:
        """Evaluate an expression the user typed directly."""
        expression = self._parser.normalize_typed(typed_text)
        result = self._engine.calculate(expression)
        return PipelineResult(
            recognized_text="",
            expression=expression,
            result=result,
            result_text=format_result(result),
        )
