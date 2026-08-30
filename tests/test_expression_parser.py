"""Unit tests for ExpressionParser: natural language to expression conversion."""

from decimal import Decimal

import pytest

from calculator.calculator_engine import CalculationEngine
from calculator.expression_parser import ExpressionParser


@pytest.fixture()
def parser() -> ExpressionParser:
    return ExpressionParser()


@pytest.fixture()
def engine() -> CalculationEngine:
    return CalculationEngine()


@pytest.mark.parametrize(
    "spoken,expected",
    [
        ("12 plus 60 plus 47 plus 89", "12 + 60 + 47 + 89"),
        ("100 minus 20 plus 50", "100 - 20 + 50"),
        ("12 multiplied by 5", "12 * 5"),
        ("12 times 5", "12 * 5"),
        ("100 divided by 5", "100 / 5"),
        ("100 over 5", "100 / 5"),
        ("10 plus 20 multiplied by 5", "10 + 20 * 5"),
        ("open bracket 10 plus 20 close bracket multiplied by 5", "(10 + 20) * 5"),
        ("open parenthesis 100 minus 20 close parenthesis divided by 4", "(100 - 20) / 4"),
        ("25 percent of 8500", "(25/100)*8500"),
        ("what is 25 percent of 8500", "(25/100)*8500"),
        ("twelve plus sixty", "12 + 60"),
        ("one hundred twenty five plus fifty", "125 + 50"),
        ("subtract 20 from 100", "100 - 20"),
        ("add 10 and 20", "10 + 20"),
        ("12.5 plus 10.5", "12.5 + 10.5"),
    ],
)
def test_to_expression_conversions(parser: ExpressionParser, spoken: str, expected: str) -> None:
    assert parser.to_expression(spoken) == expected


@pytest.mark.parametrize(
    "spoken,expected",
    [
        # Whisper terminates sentences with a period; it must not leak into the
        # expression, but decimal points must survive.
        ("100 minus 20 plus 50.", "100 - 20 + 50"),
        ("10 plus 20 multiplied by 5.", "10 + 20 * 5"),
        ("5 multiplied by open bracket 10 plus 20 close bracket.", "5 * (10 + 20)"),
        ("what is 25 percent of 8500.", "(25/100)*8500"),
        ("12.5 plus 10.5.", "12.5 + 10.5"),
        ("12.5 plus 10.5", "12.5 + 10.5"),
    ],
)
def test_sentence_periods_stripped_but_decimals_preserved(
    parser: ExpressionParser, spoken: str, expected: str
) -> None:
    assert parser.to_expression(spoken) == expected


@pytest.mark.parametrize(
    "spoken,expected",
    [
        ("12 plus 60 plus 47 plus 89", Decimal("208")),
        ("10 plus 20 plus 30 plus 40 plus 50", Decimal("150")),
        ("100 minus 20 plus 50", Decimal("130")),
        ("10 plus 20 multiplied by 5", Decimal("110")),
        ("open bracket 10 plus 20 close bracket multiplied by 5", Decimal("150")),
        ("25 percent of 8500", Decimal("2125")),
        ("10 percent of 500", Decimal("50")),
        ("15 percent of 1000 plus 50", Decimal("200")),
        ("one hundred twenty five plus fifty", Decimal("175")),
        ("12.5 plus 10.5", Decimal("23")),
        ("10.5 multiplied by 2", Decimal("21")),
        ("500 divided by 5 plus 25", Decimal("125")),
    ],
)
def test_end_to_end_parse_and_calculate(
    parser: ExpressionParser, engine: CalculationEngine, spoken: str, expected: Decimal
) -> None:
    expression = parser.to_expression(spoken)
    assert engine.calculate(expression) == expected


@pytest.mark.parametrize(
    "spoken,expected",
    [
        # Whisper dictates some numbers digit by digit ("113" -> "1 1 3"). Adjacent
        # numbers with no operator are never valid arithmetic, so they are rejoined.
        ("1 1 3 plus 50", "113 + 50"),
        ("50 plus 1 1 1", "50 + 111"),
        ("1 1 3 plus 1 1 1", "113 + 111"),
        ("2 5 plus 1 0 0", "25 + 100"),
        ("1 1.5 plus 10", "11.5 + 10"),
        # Single numbers and normal spacing are unaffected.
        ("12 plus 60", "12 + 60"),
        ("12.5 plus 10.5", "12.5 + 10.5"),
        ("open bracket 10 plus 20 close bracket multiplied by 5", "(10 + 20) * 5"),
    ],
)
def test_dictated_digit_runs_are_rejoined(
    parser: ExpressionParser, spoken: str, expected: str
) -> None:
    assert parser.to_expression(spoken) == expected


def test_real_microphone_transcript_from_bug_report(
    parser: ExpressionParser, engine: CalculationEngine
) -> None:
    """Regression: a 23-operand live utterance where Whisper split 113 and 111."""
    heard = (
        "365 plus 55 plus 95 plus 420 plus 244 plus 64 plus 400 plus 250 plus 28 "
        "plus 56 plus 250 plus 1 1 3 plus 50 plus 1 1 1 plus 30 plus 600 plus 70 "
        "plus 109 plus 250 plus 100 plus 3.0 plus 70 plus 4."
    )

    expression = parser.to_expression(heard)

    assert "1 1 3" not in expression
    assert "113" in expression and "111" in expression
    assert engine.calculate(expression) == Decimal("3737")


def test_typed_input_does_not_merge_adjacent_numbers(parser: ExpressionParser) -> None:
    """Typed input keeps strict behavior; only the spoken path is forgiving."""
    assert parser.normalize_typed("1 1 3") == "1 1 3"


def test_normalize_typed_collapses_whitespace(parser: ExpressionParser) -> None:
    assert parser.normalize_typed("  12   +  60  ") == "12 + 60"


def test_normalize_typed_preserves_modulo(parser: ExpressionParser) -> None:
    assert parser.normalize_typed("10 % 3") == "10 % 3"
