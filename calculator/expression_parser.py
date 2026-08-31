"""Natural language to mathematical expression conversion.

``ExpressionParser.to_expression`` converts spoken/natural phrases (e.g. "12 plus
60 plus 47 plus 89", "twelve plus sixty", "25 percent of 8500", "open bracket 10
plus 20 close bracket multiplied by 5") into a plain mathematical expression string
suitable for ``calculator.calculator_engine.CalculationEngine``.

``ExpressionParser.normalize_typed`` performs a much lighter pass for expressions a
user types directly (already using digits and symbols), simply collapsing
whitespace.

The pipeline (see docs/lld.md for the full rationale), in order:
    1. Lowercase and collapse whitespace.
    2. Strip conversational filler ("what is", "calculate") and sentence
       punctuation, keeping decimal points intact.
    3. Fold spoken number words ("one hundred twenty five") into digit strings.
    4. Replace spoken bracket phrases with ``(`` / ``)``.
    5. Handle percentage phrases ("X percent of Y", trailing "N percent").
    6. Handle special word-order forms ("subtract A from B", "add A and B").
    7. Replace remaining operator phrases with symbols, longest phrases first.
    8. Rejoin numbers that speech-to-text dictated digit by digit ("1 1 3").
    9. Collapse whitespace and tighten parentheses spacing.

Steps 2 and 8 exist because of real speech-to-text behavior rather than
theoretical need: Whisper terminates sentences with a period and sometimes spells
numbers out digit by digit.
"""

from __future__ import annotations

import re

# --- Spoken number vocabulary -------------------------------------------------

_UNITS: dict[str, int] = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}

_TENS: dict[str, int] = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}

_SCALES: dict[str, int] = {
    "hundred": 100,
    "thousand": 1_000,
    "million": 1_000_000,
}

_NUMBER_WORDS = set(_UNITS) | set(_TENS) | set(_SCALES)

# --- Operator phrase substitutions (order matters: longest/most-specific first) -

_MULTI_WORD_OPERATORS: list[tuple[str, str]] = [
    (r"multiplied\s+by", " * "),
    (r"divided\s+by", " / "),
    (r"added\s+to", " + "),
    (r"subtracted\s+from", " - "),
    (r"open\s+bracket", " ( "),
    (r"open\s+parenthesis(?:es)?", " ( "),
    (r"close\s+bracket", " ) "),
    (r"close\s+parenthesis(?:es)?", " ) "),
]

_SINGLE_WORD_OPERATORS: list[tuple[str, str]] = [
    (r"\btimes\b", " * "),
    (r"\bmultiply\b", " * "),
    (r"\bmultiplied\b", " * "),
    (r"\bover\b", " / "),
    (r"\bdivide\b", " / "),
    (r"\bdivided\b", " / "),
    (r"\bplus\b", " + "),
    (r"\badd\b", " + "),
    (r"\badded\b", " + "),
    (r"\bminus\b", " - "),
    (r"\bsubtract\b", " - "),
    (r"\bsubtracted\b", " - "),
]

_NUMBER_PATTERN = r"\d+(?:\.\d+)?"

# Used to rejoin numbers that speech-to-text dictated digit by digit.
_INTEGER_TOKEN = re.compile(r"^\d+$")
_DECIMAL_TOKEN = re.compile(r"^\d+\.\d+$")


class ExpressionParser:
    """Converts natural language math phrases into evaluable expression strings."""

    def to_expression(self, text: str) -> str:
        """Convert a natural-language (typically spoken) phrase into an expression.

        Args:
            text: Recognized speech text, e.g. "12 plus 60 plus 47 plus 89".

        Returns:
            A mathematical expression string, e.g. "12 + 60 + 47 + 89".
        """
        normalized = self._normalize_whitespace(text.lower())
        normalized = self._strip_filler(normalized)
        normalized = self._fold_number_words(normalized)
        normalized = self._apply_bracket_phrases(normalized)
        normalized = self._apply_percentage(normalized)
        normalized = self._apply_special_forms(normalized)
        normalized = self._apply_operator_phrases(normalized)
        normalized = self._merge_dictated_digits(normalized)
        return self._tidy(normalized)

    def normalize_typed(self, text: str) -> str:
        """Lightly normalize a typed expression (digits/symbols already present).

        Args:
            text: A typed expression such as "12 + 60 + 47 + 89" or "10 % 3".

        Returns:
            The expression with whitespace collapsed, otherwise unchanged.
        """
        return self._normalize_whitespace(text)

    # --- Pipeline steps --------------------------------------------------

    @staticmethod
    def _normalize_whitespace(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _strip_filler(text: str) -> str:
        """Remove conversational filler that carries no mathematical meaning."""
        text = re.sub(r"^(what\s+is|what's|calculate|compute|how\s+much\s+is)\b", " ", text)
        text = re.sub(r"[?!,]", " ", text)
        # Speech-to-text ends sentences with a period ("100 minus 20 plus 50."), which
        # would otherwise leak into the expression. Drop periods that are not part of a
        # decimal number, i.e. any period not sitting between two digits.
        text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
        text = re.sub(r"\bequals?\b", " ", text)
        text = re.sub(r"\bthe\s+total\s+of\b", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _merge_dictated_digits(text: str) -> str:
        """Join number tokens that speech-to-text split apart.

        Whisper sometimes dictates a number digit by digit, transcribing "113" as
        "1 1 3" and "111" as "1 1 1". Two numbers sitting side by side with no
        operator between them is never valid arithmetic, so the only sensible
        reading is that they are one number that got split: concatenate the run.

        Applies to the spoken path only. Typed input goes through
        :meth:`normalize_typed`, where "1 1 3" stays an error rather than being
        silently reinterpreted.
        """
        tokens = text.split()
        merged: list[str] = []
        run: list[str] = []

        def flush_run() -> None:
            if run:
                merged.append("".join(run))
                run.clear()

        for token in tokens:
            if _INTEGER_TOKEN.match(token):
                run.append(token)
            elif run and _DECIMAL_TOKEN.match(token):
                # A decimal closes the run, e.g. "1 1.5" -> "11.5".
                run.append(token)
                flush_run()
            else:
                flush_run()
                merged.append(token)
        flush_run()
        return " ".join(merged)

    @classmethod
    def _tidy(cls, text: str) -> str:
        """Collapse whitespace and tighten spacing around parentheses."""
        text = cls._normalize_whitespace(text)
        text = re.sub(r"\(\s+", "(", text)
        text = re.sub(r"\s+\)", ")", text)
        return text.strip()

    @staticmethod
    def _fold_number_words(text: str) -> str:
        """Combine consecutive spoken number words into a single digit string."""
        tokens = text.split(" ")
        output: list[str] = []
        buffer: list[str] = []

        def flush_buffer() -> None:
            if buffer:
                output.append(_words_to_number(buffer))
                buffer.clear()

        for token in tokens:
            if token in _NUMBER_WORDS:
                buffer.append(token)
            else:
                flush_buffer()
                if token:
                    output.append(token)
        flush_buffer()
        return " ".join(output)

    @staticmethod
    def _apply_bracket_phrases(text: str) -> str:
        for pattern, replacement in _MULTI_WORD_OPERATORS:
            if "bracket" in pattern or "parenthesis" in pattern:
                text = re.sub(pattern, replacement, text)
        return text

    @staticmethod
    def _apply_percentage(text: str) -> str:
        # "X percent of Y" / "X percentage of Y" -> "(X/100)*Y"
        text = re.sub(
            rf"({_NUMBER_PATTERN})\s*percent(?:age)?\s+of\s+({_NUMBER_PATTERN})",
            r"(\1/100)*\2",
            text,
        )
        # Trailing "N percent" / "N percentage" (not followed by "of") -> "(N/100)"
        text = re.sub(
            rf"({_NUMBER_PATTERN})\s*percent(?:age)?\b",
            r"(\1/100)",
            text,
        )
        return text

    @staticmethod
    def _apply_special_forms(text: str) -> str:
        # "subtract A from B" -> "B - A"
        text = re.sub(
            rf"subtract\s+({_NUMBER_PATTERN}|\S+)\s+from\s+({_NUMBER_PATTERN}|\S+)",
            r"\2 - \1",
            text,
        )
        # "add A and B" -> "A + B"
        text = re.sub(
            rf"add\s+({_NUMBER_PATTERN}|\S+)\s+and\s+({_NUMBER_PATTERN}|\S+)",
            r"\1 + \2",
            text,
        )
        return text

    @staticmethod
    def _apply_operator_phrases(text: str) -> str:
        for pattern, replacement in _MULTI_WORD_OPERATORS:
            if "bracket" not in pattern and "parenthesis" not in pattern:
                text = re.sub(pattern, replacement, text)
        for pattern, replacement in _SINGLE_WORD_OPERATORS:
            text = re.sub(pattern, replacement, text)
        return text


def _words_to_number(tokens: list[str]) -> str:
    """Fold a run of spoken number-word tokens into a single decimal digit string.

    Handles units (zero-nineteen), tens (twenty-ninety), and scale words
    (hundred, thousand, million), e.g. ["one", "hundred", "twenty", "five"] -> "125".
    """
    total = 0
    current = 0
    for token in tokens:
        if token in _UNITS:
            current += _UNITS[token]
        elif token in _TENS:
            current += _TENS[token]
        elif token in _SCALES:
            scale = _SCALES[token]
            current = (current or 1) * scale
            if scale >= 1_000:
                total += current
                current = 0
    total += current
    return str(total)
