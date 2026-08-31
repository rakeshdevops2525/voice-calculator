"""Safe mathematical expression evaluator.

This module NEVER uses Python's raw ``eval()``/``exec()``. Instead, expressions are
parsed into an Abstract Syntax Tree via ``ast.parse(expression, mode="eval")`` and
walked manually, allowing only arithmetic operators, parentheses, and numeric
literals. Any other construct (function calls, names, attribute access, imports,
subscripts, etc.) is rejected with an ``InvalidExpressionError``.

All arithmetic is performed using ``decimal.Decimal`` (constructed from the literal's
string representation, never from a binary float) to avoid floating-point precision
artifacts such as ``12.5 + 10.5`` producing ``22.999999999999996``.
"""

from __future__ import annotations

import ast
from decimal import Decimal, DivisionByZero, InvalidOperation

from utils.logger import get_logger

logger = get_logger(__name__)


class CalculationError(Exception):
    """Base class for all calculator-related errors."""


class InvalidExpressionError(CalculationError):
    """Raised when an expression cannot be safely parsed or evaluated."""


class DivisionByZeroError(CalculationError):
    """Raised when an expression attempts to divide or take modulo by zero."""


# AST node types allowed anywhere in the expression tree.
_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub)


class CalculationEngine:
    """Evaluates safe arithmetic expressions using Decimal precision."""

    def calculate(self, expression: str) -> Decimal:
        """Safely evaluate ``expression`` and return the result as a ``Decimal``.

        Args:
            expression: A mathematical expression using ``+ - * / % ()``, integers,
                and decimal numbers only.

        Returns:
            The computed result as a ``Decimal``.

        Raises:
            InvalidExpressionError: If the expression is empty, malformed, or
                contains any disallowed construct (names, calls, imports, etc.).
            DivisionByZeroError: If the expression divides or takes modulo by zero.
        """
        if not expression or not expression.strip():
            raise InvalidExpressionError("Invalid mathematical expression.")

        try:
            tree = ast.parse(expression, mode="eval")
        except (SyntaxError, ValueError) as exc:
            logger.warning("Failed to parse expression %r: %s", expression, exc)
            raise InvalidExpressionError("Invalid mathematical expression.") from exc

        try:
            result = self._eval_node(tree.body)
        except DivisionByZero as exc:
            logger.warning("Division/modulo by zero in expression %r", expression)
            raise DivisionByZeroError("Cannot divide by zero.") from exc
        except InvalidOperation as exc:
            # Not a division problem. Reached by expressions that overflow to
            # infinity and then produce an undefined value, e.g. "1e400 - 1e400"
            # (inf - inf) or "1e400 * 0" (inf * 0). Reporting these as a division
            # error would point the user at the wrong thing entirely.
            logger.warning("Undefined arithmetic result in expression %r: %s", expression, exc)
            raise InvalidExpressionError("Invalid mathematical expression.") from exc

        if not result.is_finite():
            # An overflowed literal such as "1e400" evaluates to Decimal("Infinity"),
            # which is not a number a calculator should display.
            logger.warning("Expression %r produced a non-finite result", expression)
            raise InvalidExpressionError("Invalid mathematical expression.")

        return result

    def _eval_node(self, node: ast.AST) -> Decimal:
        """Recursively evaluate a whitelisted AST node into a Decimal."""
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise InvalidExpressionError("Invalid mathematical expression.")
            # Use the literal's textual form to avoid binary float artifacts.
            return Decimal(str(node.value))

        if isinstance(node, ast.BinOp):
            if not isinstance(node.op, _ALLOWED_BINOPS):
                raise InvalidExpressionError("Invalid mathematical expression.")
            left = self._eval_node(node.left)
            right = self._eval_node(node.right)
            return self._apply_binop(node.op, left, right)

        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, _ALLOWED_UNARYOPS):
                raise InvalidExpressionError("Invalid mathematical expression.")
            operand = self._eval_node(node.operand)
            return operand if isinstance(node.op, ast.UAdd) else -operand

        # Any other node type (Call, Name, Attribute, Subscript, Import, etc.)
        # is explicitly rejected.
        raise InvalidExpressionError("Invalid mathematical expression.")

    @staticmethod
    def _apply_binop(op: ast.operator, left: Decimal, right: Decimal) -> Decimal:
        if isinstance(op, ast.Add):
            return left + right
        if isinstance(op, ast.Sub):
            return left - right
        if isinstance(op, ast.Mult):
            return left * right
        if isinstance(op, ast.Div):
            if right == 0:
                raise DivisionByZeroError("Cannot divide by zero.")
            return left / right
        if isinstance(op, ast.Mod):
            if right == 0:
                raise DivisionByZeroError("Cannot divide by zero.")
            return left % right
        raise InvalidExpressionError("Invalid mathematical expression.")


def format_result(value: Decimal) -> str:
    """Format a Decimal result for display, trimming trailing zeros.

    Examples:
        Decimal("208.00") -> "208"
        Decimal("21.0")   -> "21"
        Decimal("2125")   -> "2125"
        Decimal("23.5")   -> "23.5"
    """
    normalized = value.normalize()
    # normalize() can produce scientific notation (e.g. "2.125E+3") for some
    # values; fall back to a plain string when that happens.
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text if text else "0"
