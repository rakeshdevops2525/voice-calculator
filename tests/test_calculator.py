"""Unit tests for CalculationEngine: precedence, decimals, safety, and errors."""

from decimal import Decimal

import pytest

from calculator.calculator_engine import (
    CalculationEngine,
    DivisionByZeroError,
    InvalidExpressionError,
    format_result,
)


@pytest.fixture()
def engine() -> CalculationEngine:
    return CalculationEngine()


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("12 + 60 + 47 + 89", Decimal("208")),
        ("100 - 20", Decimal("80")),
        ("12 * 5", Decimal("60")),
        ("100 / 5", Decimal("20")),
        ("10 + 20 * 5", Decimal("110")),
        ("(10 + 20) * 5", Decimal("150")),
        ("12.5 + 10.5", Decimal("23")),
        ("10.5 * 2", Decimal("21")),
        ("10 % 3", Decimal("1")),
        ("(25/100)*8500", Decimal("2125")),
        ("10 + 20 + 30 + 40 + 50", Decimal("150")),
    ],
)
def test_calculate_correct_results(engine: CalculationEngine, expression: str, expected: Decimal) -> None:
    assert engine.calculate(expression) == expected


def test_division_by_zero_raises(engine: CalculationEngine) -> None:
    with pytest.raises(DivisionByZeroError):
        engine.calculate("100 / 0")


def test_modulo_by_zero_raises(engine: CalculationEngine) -> None:
    with pytest.raises(DivisionByZeroError):
        engine.calculate("10 % 0")


@pytest.mark.parametrize(
    "malicious_expression",
    [
        "import os",
        "__import__('os')",
        "open('file')",
        "os.system('dir')",
        "[1, 2, 3]",
        "1 if True else 2",
        "(lambda: 1)()",
    ],
)
def test_malicious_expressions_rejected(engine: CalculationEngine, malicious_expression: str) -> None:
    with pytest.raises(InvalidExpressionError):
        engine.calculate(malicious_expression)


@pytest.mark.parametrize(
    "expression",
    [
        "1e400",  # overflows to Decimal("Infinity")
        "1e400 + 1",
        "1e400 - 1e400",  # inf - inf is undefined
        "1e400 * 0",  # inf * 0 is undefined
    ],
)
def test_non_finite_results_are_rejected_not_reported_as_division(
    engine: CalculationEngine, expression: str
) -> None:
    """Overflow must not surface as "Cannot divide by zero." or print "Infinity".

    Regression: `decimal.InvalidOperation` was caught alongside
    `decimal.DivisionByZero`, so `1e400 - 1e400` claimed a division error for an
    expression containing no division, and a bare `1e400` displayed the word
    "Infinity" as a result.
    """
    with pytest.raises(InvalidExpressionError) as excinfo:
        engine.calculate(expression)

    assert str(excinfo.value) == "Invalid mathematical expression."


def test_empty_expression_rejected(engine: CalculationEngine) -> None:
    with pytest.raises(InvalidExpressionError):
        engine.calculate("")


def test_garbage_expression_rejected(engine: CalculationEngine) -> None:
    with pytest.raises(InvalidExpressionError):
        engine.calculate("12 ++ ** 5")


@pytest.mark.parametrize(
    "value,expected",
    [
        (Decimal("208.00"), "208"),
        (Decimal("21.0"), "21"),
        (Decimal("2125"), "2125"),
        (Decimal("23.5"), "23.5"),
        (Decimal("0"), "0"),
    ],
)
def test_format_result_trims_trailing_zeros(value: Decimal, expected: str) -> None:
    assert format_result(value) == expected
