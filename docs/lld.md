# Low Level Design - AI Voice Calculator

## 1. Introduction

This document is the implementation-level reference for the Voice Calculator. It
records the concrete classes, attributes, method signatures, module constants,
algorithms, threading mechanics, error paths and edge cases that make up the
running program.

Scope relative to the other design documents:

| Document | Answers |
| --- | --- |
| `docs/system-architecture.md` | System boundaries and layers |
| `docs/hld.md` | Module responsibilities and design decisions |
| `docs/lld.md` (this file) | Exact classes, signatures, constants, algorithms |

Every signature, constant value and message string reproduced here was read out of
the current source tree, not inferred from the design intent. Where a docstring and
the code disagree, this document follows the code and flags the divergence. The
traced examples in section 3 were produced by executing the real pipeline steps
against the shipped modules.

Source files covered:

```
app.py
check_microphone.py
calculator/calculator_engine.py
calculator/expression_parser.py
calculator/pipeline.py
voice/microphone.py
voice/speech_to_text.py
voice/text_to_speech.py
ui/calculator_window.py
config/settings.py
utils/logger.py
tests/*.py
```

---

## 2. Class Reference

### 2.1 `calculator/calculator_engine.py`

Module-level names:

```python
logger = get_logger(__name__)

_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub)
```

`_ALLOWED_BINOPS` is a tuple of five AST operator classes: addition,
subtraction, multiplication, true division and modulo. Floor division (`//`) and
power (`**`) are absent, so `1 // 2` and `2 ** 3` are rejected.
`_ALLOWED_UNARYOPS` holds only unary plus and unary minus; `ast.Not` and
`ast.Invert` are absent.

Two message strings are used throughout the module, written as literals rather
than named constants:

- `"Invalid mathematical expression."`
- `"Cannot divide by zero."`

#### Exception hierarchy

```python
class CalculationError(Exception): ...
class InvalidExpressionError(CalculationError): ...
class DivisionByZeroError(CalculationError): ...
```

| Class | Base | Meaning |
| --- | --- | --- |
| `CalculationError` | `Exception` | Base class for all calculator-related errors. Used by the GUI as a single catch target. |
| `InvalidExpressionError` | `CalculationError` | Expression cannot be safely parsed or evaluated. |
| `DivisionByZeroError` | `CalculationError` | Division or modulo by zero. Note it is a sibling of `InvalidExpressionError`, not a subclass. |

`DivisionByZeroError` is deliberately unrelated to `decimal.DivisionByZero`, which
matters in `calculate` (see below).

#### `class CalculationEngine`

Stateless: no `__init__`, no attributes. A single instance is shared by the whole
application, and constructing extra instances costs nothing.

```python
def calculate(self, expression: str) -> Decimal
```

Safely evaluates `expression` and returns a `Decimal`.

Raises:

- `InvalidExpressionError` - empty/whitespace-only input, a `SyntaxError` or
  `ValueError` from `ast.parse`, or any disallowed node encountered during the
  walk. Message: `"Invalid mathematical expression."`
- `DivisionByZeroError` - division or modulo by zero. Message:
  `"Cannot divide by zero."`

Body, in order:

1. `if not expression or not expression.strip(): raise InvalidExpressionError(...)`
2. `tree = ast.parse(expression, mode="eval")` inside
   `try/except (SyntaxError, ValueError)`; the exception is logged at WARNING with
   `logger.warning("Failed to parse expression %r: %s", expression, exc)` and
   re-raised as `InvalidExpressionError` with `from exc`.
3. `result = self._eval_node(tree.body)` inside two separate handlers for the
   `decimal` exception classes imported at module top. `except DivisionByZero` is
   logged as
   `logger.warning("Division/modulo by zero in expression %r", expression)` and
   re-raised as `DivisionByZeroError` with `from exc`. `except InvalidOperation` is
   logged as
   `logger.warning("Undefined arithmetic result in expression %r: %s", expression, exc)`
   and re-raised as `InvalidExpressionError`, because an undefined result is not a
   division problem.
4. `if not result.is_finite(): raise InvalidExpressionError(...)` - rejects an
   overflowed literal such as `1e400`, which would otherwise be displayed as the
   word `Infinity`.
5. `return result`

```python
def _eval_node(self, node: ast.AST) -> Decimal
```

Private recursive walker. Handles exactly three node classes and rejects
everything else:

- `ast.Constant`: rejects the value when `isinstance(node.value, bool)` or when it
  is not an `int`/`float`; otherwise returns `Decimal(str(node.value))`.
- `ast.BinOp`: validates `node.op` against `_ALLOWED_BINOPS`, recurses into
  `node.left` and `node.right`, then delegates to `_apply_binop`.
- `ast.UnaryOp`: validates `node.op` against `_ALLOWED_UNARYOPS`, recurses into
  `node.operand`, returns the operand unchanged for `ast.UAdd` and its negation
  otherwise.

The final statement is an unconditional
`raise InvalidExpressionError("Invalid mathematical expression.")`, which is what
rejects `ast.Call`, `ast.Name`, `ast.Attribute`, `ast.Subscript`, `ast.List`,
`ast.Tuple`, `ast.IfExp`, `ast.Lambda`, `ast.Compare`, `ast.JoinedStr` and every
other construct.

```python
@staticmethod
def _apply_binop(op: ast.operator, left: Decimal, right: Decimal) -> Decimal
```

Private dispatcher. Returns `left + right`, `left - right`, `left * right`,
`left / right` or `left % right` depending on `op`. For `ast.Div` and `ast.Mod` it
checks `if right == 0` first and raises
`DivisionByZeroError("Cannot divide by zero.")`. A fall-through
`raise InvalidExpressionError(...)` guards against an operator that passed the
tuple check but has no branch here (currently unreachable).

#### `def format_result(value: Decimal) -> str`

Module-level function. Formats a result for display:

```python
normalized = value.normalize()
text = format(normalized, "f")
if "." in text:
    text = text.rstrip("0").rstrip(".")
return text if text else "0"
```

Documented examples from the docstring:
`Decimal("208.00") -> "208"`, `Decimal("21.0") -> "21"`,
`Decimal("2125") -> "2125"`, `Decimal("23.5") -> "23.5"`.

### 2.2 `calculator/expression_parser.py`

#### Vocabulary tables

```python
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
```

`_UNITS` has 20 entries (zero through nineteen), `_TENS` has 8, `_SCALES` has 3,
so `_NUMBER_WORDS` holds 31 tokens. There is no entry for "and", "point",
"billion", or ordinals.

#### Substitution tables

```python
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
```

`_MULTI_WORD_OPERATORS` carries eight entries, four arithmetic and four bracket
phrases. The bracket entries are pulled out by substring test (`"bracket" in
pattern or "parenthesis" in pattern`) so `_apply_bracket_phrases` and
`_apply_operator_phrases` can share one table while running at different points in
the pipeline. Multi-word patterns use `\s+` rather than a literal space so they
still match after whitespace collapsing has been applied to odd spacing.

`_SINGLE_WORD_OPERATORS` carries twelve entries, all `\b`-anchored so `plus` does
not fire inside `surplus`.

```python
_NUMBER_PATTERN = r"\d+(?:\.\d+)?"
_INTEGER_TOKEN = re.compile(r"^\d+$")
_DECIMAL_TOKEN = re.compile(r"^\d+\.\d+$")
```

`_NUMBER_PATTERN` is a plain string interpolated into the percentage and
special-form patterns via f-strings. `_INTEGER_TOKEN` and `_DECIMAL_TOKEN` are
compiled patterns used only by `_merge_dictated_digits`; both are fully anchored,
so they classify a whole token rather than a substring.

#### `class ExpressionParser`

Stateless: no `__init__`, no attributes. Every pipeline step is a `@staticmethod`
except `_tidy`, which is a `@classmethod` because it calls
`cls._normalize_whitespace`.

Public methods:

```python
def to_expression(self, text: str) -> str
```

Converts a natural-language phrase into an evaluable expression string. Never
raises: unconvertible input simply yields a string the engine will reject (or an
empty string, which `CalculationPipeline` turns into a `ConversionError`). Body is
a straight-line composition of nine steps:

```python
normalized = self._normalize_whitespace(text.lower())
normalized = self._strip_filler(normalized)
normalized = self._fold_number_words(normalized)
normalized = self._apply_bracket_phrases(normalized)
normalized = self._apply_percentage(normalized)
normalized = self._apply_special_forms(normalized)
normalized = self._apply_operator_phrases(normalized)
normalized = self._merge_dictated_digits(normalized)
return self._tidy(normalized)
```

```python
def normalize_typed(self, text: str) -> str
```

Returns `self._normalize_whitespace(text)` and nothing else. Case is preserved,
`%` is preserved as modulo, and digit runs are **not** merged.

Private pipeline steps:

| Method | Kind | Purpose |
| --- | --- | --- |
| `_normalize_whitespace(text) -> str` | static | `re.sub(r"\s+", " ", text).strip()` |
| `_strip_filler(text) -> str` | static | Removes leading conversational openers, `?!,`, sentence periods, `equals`/`equal`, and `the total of`; re-collapses whitespace |
| `_fold_number_words(text) -> str` | static | Buffers consecutive `_NUMBER_WORDS` tokens and replaces each run with `_words_to_number(run)` |
| `_apply_bracket_phrases(text) -> str` | static | Applies only the bracket/parenthesis entries of `_MULTI_WORD_OPERATORS` |
| `_apply_percentage(text) -> str` | static | `X percent of Y` then trailing `N percent` |
| `_apply_special_forms(text) -> str` | static | `subtract A from B` then `add A and B` |
| `_apply_operator_phrases(text) -> str` | static | Non-bracket `_MULTI_WORD_OPERATORS` first, then all `_SINGLE_WORD_OPERATORS` |
| `_merge_dictated_digits(text) -> str` | static | Concatenates runs of adjacent bare integer tokens |
| `_tidy(text) -> str` | class | Collapses whitespace, then `re.sub(r"\(\s+", "(")` and `re.sub(r"\s+\)", ")")` |

`_strip_filler` in full:

```python
text = re.sub(r"^(what\s+is|what's|calculate|compute|how\s+much\s+is)\b", " ", text)
text = re.sub(r"[?!,]", " ", text)
text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
text = re.sub(r"\bequals?\b", " ", text)
text = re.sub(r"\bthe\s+total\s+of\b", " ", text)
return re.sub(r"\s+", " ", text).strip()
```

The opener pattern is `^`-anchored, so a mid-sentence "calculate" survives. The
period rule is analysed in section 3.4.

`_apply_percentage` in full:

```python
text = re.sub(
    rf"({_NUMBER_PATTERN})\s*percent(?:age)?\s+of\s+({_NUMBER_PATTERN})",
    r"(\1/100)*\2",
    text,
)
text = re.sub(
    rf"({_NUMBER_PATTERN})\s*percent(?:age)?\b",
    r"(\1/100)",
    text,
)
```

Order matters: the `of` form runs first, so `25 percent of 8500` becomes
`(25/100)*8500` and the second pattern finds nothing left to rewrite. Both accept
`percent` and `percentage`.

`_apply_special_forms` in full:

```python
text = re.sub(
    rf"subtract\s+({_NUMBER_PATTERN}|\S+)\s+from\s+({_NUMBER_PATTERN}|\S+)",
    r"\2 - \1",
    text,
)
text = re.sub(
    rf"add\s+({_NUMBER_PATTERN}|\S+)\s+and\s+({_NUMBER_PATTERN}|\S+)",
    r"\1 + \2",
    text,
)
```

These run before `_apply_operator_phrases` because `subtract` and `add` are
themselves entries in `_SINGLE_WORD_OPERATORS`. If the single-word pass ran first,
`subtract 20 from 100` would already be `- 20 from 100` and the operand swap would
be impossible.

#### `def _words_to_number(tokens: list[str]) -> str`

Module-level helper, called only from `_fold_number_words`. Returns the folded
value as a decimal string. Two accumulators, `total` and `current`; algorithm
detailed in section 3.3. Unknown tokens are silently ignored (they cannot occur,
because the caller only buffers members of `_NUMBER_WORDS`).

### 2.3 `calculator/pipeline.py`

Module constant:

```python
CONVERSION_ERROR_MESSAGE = "I couldn't convert that into a valid calculation."
```

#### `class ConversionError(InvalidExpressionError)`

```python
def __init__(self, message: str, recognized_text: str = "", expression: str = "") -> None
```

Calls `super().__init__(message)` then sets two public attributes:

| Attribute | Type | Default | Meaning |
| --- | --- | --- | --- |
| `recognized_text` | `str` | `""` | The transcript, so the GUI can keep "You Said" populated on failure |
| `expression` | `str` | `""` | The expression that was attempted, when one was built |

Because it subclasses `InvalidExpressionError`, and therefore `CalculationError`,
existing catch sites need no changes. The GUI reads the two extra attributes
defensively with `getattr(exc, "recognized_text", "")`.

#### `@dataclass(frozen=True) class PipelineResult`

| Field | Type | Meaning |
| --- | --- | --- |
| `recognized_text` | `str` | What the user said; empty string for typed input |
| `expression` | `str` | The expression that was evaluated |
| `result` | `Decimal` | The computed value |
| `result_text` | `str` | `format_result(result)`, ready for display |

```python
@property
def history_entry(self) -> str:
    return f"{self.expression} = {self.result_text}"
```

Frozen, so the object is safely handed across the worker/UI thread boundary
without any risk of a partial mutation being observed.

#### `class CalculationPipeline`

```python
def __init__(
    self,
    engine: CalculationEngine,
    parser: ExpressionParser,
    stt: SpeechToText | None = None,
) -> None
```

Attributes: `_engine: CalculationEngine`, `_parser: ExpressionParser`,
`_stt: SpeechToText | None`. `stt` is optional so a typed-only pipeline can exist
without any speech model.

```python
def from_audio(self, audio: Any) -> PipelineResult
```

Raises `ConversionError(CONVERSION_ERROR_MESSAGE)` immediately when `self._stt is
None`; otherwise calls `self._stt.transcribe(audio)` and delegates to
`from_speech_text`. Propagates `SpeechRecognitionError` from the engine, and
`ConversionError`/`DivisionByZeroError` from the downstream call.

```python
def from_speech_text(self, recognized_text: str) -> PipelineResult
```

1. `expression = self._parser.to_expression(recognized_text)`
2. If the expression is empty: log
   `"Recognized text produced an empty expression: %r"` at WARNING and raise
   `ConversionError(CONVERSION_ERROR_MESSAGE, recognized_text)` (no `expression`
   argument, since there is none).
3. `self._engine.calculate(expression)` inside
   `except InvalidExpressionError as exc`: log
   `"Could not evaluate converted expression %r: %s"` and raise
   `ConversionError(CONVERSION_ERROR_MESSAGE, recognized_text, expression) from exc`.
   `DivisionByZeroError` is **not** caught here, so it reaches the GUI unchanged
   and keeps its own message.
4. Return a `PipelineResult` with all four fields populated.

```python
def from_typed(self, typed_text: str) -> PipelineResult
```

`normalize_typed` then `calculate`, with no error translation at all - the raw
`InvalidExpressionError` or `DivisionByZeroError` propagates. `recognized_text` is
set to `""`.

### 2.4 `voice/microphone.py`

Module constants:

```python
MIC_UNAVAILABLE_MESSAGE: Final[str] = "Microphone not available. Please check your microphone."
DEFAULT_SAMPLE_RATE: Final[int] = 16000
CHANNELS: Final[int] = 1
DTYPE: Final[str] = "float32"
```

One message string covers every microphone failure mode - missing package, no
device, stream error - because the user's remedy is identical in all three cases.

Optional backend handles, both patched by the test suite:

```python
try:
    import sounddevice as _sd
except (ImportError, OSError) as _exc:
    _sd = None
    _SD_IMPORT_ERROR: BaseException | None = _exc
else:
    _SD_IMPORT_ERROR = None

try:
    import numpy as _np
except ImportError as _exc:
    _np = None
    _NP_IMPORT_ERROR: BaseException | None = _exc
else:
    _NP_IMPORT_ERROR = None
```

`sounddevice` is caught for both `ImportError` and `OSError`, because a missing
PortAudio shared library surfaces as `OSError` rather than `ImportError`. `numpy`
is caught for `ImportError` only. Separately, `numpy` is imported a second time
under `if TYPE_CHECKING:` as `np`, purely so the `stop()` return annotation can
read `np.ndarray`.

#### `class MicrophoneError(Exception)`

Raised when audio capture is unavailable or a recording stream fails. No custom
attributes.

#### `def _stream_error_types() -> tuple[type[BaseException], ...]`

Module-level function that builds the `except` tuple at call time:

```python
errors: list[type[BaseException]] = [OSError, ValueError]
candidate = getattr(_sd, "PortAudioError", None) if _sd is not None else None
if isinstance(candidate, type) and issubclass(candidate, BaseException):
    errors.append(candidate)
return tuple(errors)
```

`OSError` and `ValueError` are always present (`sounddevice` reports an unknown
device index as a plain `ValueError`). `PortAudioError` is appended only when the
current backend exposes it as an exception class, which keeps the function working
against a stub backend and against `_sd is None`.

#### `class Microphone`

```python
def __init__(self, device: int | None = None, samplerate: int = DEFAULT_SAMPLE_RATE) -> None
```

| Attribute | Type | Initial value |
| --- | --- | --- |
| `_device` | `int \| None` | `device` if not `None`, else `SETTINGS.mic_device` |
| `_samplerate` | `int` | `samplerate` (default `16000`) |
| `_stream` | `Any \| None` | `None` |
| `_frames` | `list[Any]` | `[]` |
| `_recording` | `bool` | `False` |
| `_lock` | `threading.Lock` | new lock guarding `_frames` |

```python
@property
def is_recording(self) -> bool
```

Returns `self._recording`.

```python
def start(self) -> None
```

Opens a PortAudio input stream and begins buffering. Raises `MicrophoneError` with
`MIC_UNAVAILABLE_MESSAGE`. Order of operations:

1. If `self._recording`, log
   `"start() called while already recording; ignoring (start() is idempotent)."`
   at WARNING and return. This is the idempotence guarantee.
2. If `_sd is None or _np is None`, build the list of missing package names, log at
   ERROR with the captured import cause, and raise.
3. Clear `_frames` under `_lock`.
4. Construct `_sd.InputStream(samplerate=self._samplerate, channels=CHANNELS,
   dtype=DTYPE, device=self._device, callback=self._on_audio_block)` and call
   `stream.start()`, both inside `try/except _stream_error_types()`. On failure,
   `self._close_quietly(stream)` runs when `stream is not None`, the error is
   logged, and `MicrophoneError` is raised `from exc`.
5. Assign `self._stream = stream`, set `self._recording = True`, log the device,
   sample rate and channel count at INFO.

```python
def stop(self) -> np.ndarray
```

Stops recording and returns the captured audio as a 1-D `float32` array. Never
returns `None`. Raises `MicrophoneError` if the stream cannot be closed cleanly or
if `numpy` is missing.

1. `stream, self._stream = self._stream, None` and `self._recording = False` run
   first, so the object is already in the stopped state whatever happens next.
2. If a stream existed: `stream.stop()` then `stream.close()` inside
   `try/except _stream_error_types()`. On failure `_frames` is cleared under the
   lock, the error is logged, and `MicrophoneError` is raised.
3. `frames, self._frames = self._frames, []` under `_lock` - a swap, so the
   callback can keep appending to a fresh list without blocking.
4. If `_np is None`, log and raise.
5. If `frames` is empty, log at INFO and return `_np.zeros(0, dtype=_np.float32)`.
6. Otherwise
   `_np.concatenate(frames, axis=0).astype(_np.float32, copy=False).reshape(-1)`,
   log the block count, return.

```python
def _on_audio_block(self, indata: Any, frames: int, time_info: Any, status: Any) -> None
```

The PortAudio callback. Logs `status` at WARNING when truthy, then appends
`indata.copy()` to `_frames` under `_lock`. The signature matches what
`sounddevice` calls positionally. The `.copy()` is mandatory (section 9).

```python
@staticmethod
def _close_quietly(stream: Any) -> None
```

Best-effort `stream.close()` wrapped in `except Exception`, logging at DEBUG.
Used only on the `start()` failure path, where masking the original error with a
cleanup error would be actively harmful.

### 2.5 `voice/speech_to_text.py`

Message constants:

```python
UNRECOGNIZED_SPEECH_MESSAGE: Final[str] = "Sorry, I couldn't understand the calculation. Please try again."

SILENT_AUDIO_MESSAGE: Final[str] = (
    "No sound was detected from the microphone. Check that the right input device "
    "is selected and not muted, then try again."
)

MODEL_LOAD_ERROR_MESSAGE: Final[str] = (
    "Speech recognition model could not be loaded. The first run needs an internet "
    "connection to download the model once (about 150MB for the 'base' model); after "
    "that, recognition works fully offline. See the Troubleshooting section of the "
    "README for setup help."
)
```

Numeric thresholds:

```python
SILENCE_PEAK_THRESHOLD: Final[float] = 0.01
NORMALIZE_TARGET_PEAK: Final[float] = 0.95
MAX_NORMALIZE_GAIN: Final[float] = 30.0
```

| Constant | Value | Effect |
| --- | --- | --- |
| `SILENCE_PEAK_THRESHOLD` | `0.01` | Peak strictly below this is treated as silence and rejected with `SILENT_AUDIO_MESSAGE` |
| `NORMALIZE_TARGET_PEAK` | `0.95` | Peak that quiet recordings are scaled up toward; also the upper bound above which no scaling happens |
| `MAX_NORMALIZE_GAIN` | `30.0` | Ceiling on the gain factor, so noise just above the silence threshold is not amplified into a full-scale signal |

The sample rate `16000.0` is hard-coded in `_audio_stats` as the duration divisor;
it is not read from `DEFAULT_SAMPLE_RATE`.

Optional backend handle:

```python
try:
    import faster_whisper as _faster_whisper
except ImportError as _exc:
    _faster_whisper = None
    _FASTER_WHISPER_IMPORT_ERROR: BaseException | None = _exc
else:
    _FASTER_WHISPER_IMPORT_ERROR = None
```

`numpy` appears only under `if TYPE_CHECKING:` in this module; nothing here calls a
numpy function by name.

#### `class SpeechRecognitionError(Exception)`

Raised when audio cannot be transcribed into usable text. No custom attributes.

#### Module-level helpers

```python
def _audio_stats(audio: Any) -> tuple[float, float]
```

Returns `(duration_seconds, peak_amplitude)`. `len(audio)` inside
`try/except TypeError` returning `(0.0, 0.0)` when the object has no length;
`duration = length / 16000.0`; peak via `float(abs(audio).max())` with a
`(AttributeError, TypeError, ValueError)` fallback to
`max((abs(float(sample)) for sample in audio), default=0.0)`, itself wrapped in a
`(TypeError, ValueError)` guard that yields `0.0`.

```python
def _normalize(audio: Any, peak: float) -> tuple[Any, float]
```

Returns `(possibly_scaled_audio, gain)`. Returns `(audio, 1.0)` unchanged when
`peak <= 0.0 or peak >= NORMALIZE_TARGET_PEAK`, or when the computed gain is
`<= 1.0`. Otherwise `gain = min(NORMALIZE_TARGET_PEAK / peak, MAX_NORMALIZE_GAIN)`
and the audio is scaled by `audio * gain` (numpy path) with a list-comprehension
fallback on `TypeError`.

```python
def _is_empty_audio(audio: Any) -> bool
```

`True` for `None`; then, if the object exposes `.size`, `int(size) == 0` (with a
`(TypeError, ValueError)` guard returning `False`); otherwise `len(audio) == 0`
with a `TypeError` guard returning `False`. The `.size` branch is checked before
`len()` so a 0-length numpy array is detected without materialising anything.

#### `class SpeechToText(abc.ABC)`

```python
@abc.abstractmethod
def transcribe(self, audio: np.ndarray) -> str
```

The single abstract method, and the entire engine-swap seam. The body is
`raise NotImplementedError`. `SpeechToText.__abstractmethods__` is
`frozenset({"transcribe"})`, which the test suite asserts directly. Documented to
raise `SpeechRecognitionError` on empty or unrecognisable audio.

#### `class FasterWhisperSTT(SpeechToText)`

```python
def __init__(self, model_size: str = "base", language: str = "en") -> None
```

| Attribute | Type | Initial value |
| --- | --- | --- |
| `_model_size` | `str` | `model_size` (default `"base"`) |
| `_language` | `str` | `language` (default `"en"`) |
| `_model` | `Any \| None` | `None` |

Construction loads nothing. Callers normally pass `SETTINGS.whisper_model` and
`SETTINGS.language`.

```python
def transcribe(self, audio: np.ndarray) -> str
```

Raises `SpeechRecognitionError` for empty audio, silent audio, a model that will
not load, or a transcription that yields no text. Order:

1. `_is_empty_audio(audio)` -> log at WARNING, raise with
   `UNRECOGNIZED_SPEECH_MESSAGE`.
2. `duration, peak = _audio_stats(audio)`; log
   `"Transcribing %.1fs of audio (peak level %.4f)."` at INFO.
3. `peak < SILENCE_PEAK_THRESHOLD` -> log at WARNING, raise with
   `SILENT_AUDIO_MESSAGE`.
4. `audio, gain = _normalize(audio, peak)`; when `gain > 1.0` log
   `"Audio was quiet (peak %.4f); amplified %.1fx before recognition."`.
5. `model = self._ensure_model()` - the first point at which a model can load.
6. `segments, _info = model.transcribe(audio, language=self._language, beam_size=1)`
   then
   `parts = [str(getattr(segment, "text", "") or "").strip() for segment in segments]`,
   both inside a broad `except Exception` that logs and raises with
   `UNRECOGNIZED_SPEECH_MESSAGE from exc`. The list comprehension must be inside
   the `try` because `segments` is a lazy generator: iteration is when the real
   work, and any real failure, happens.
7. `text = " ".join(part for part in parts if part).strip()`; empty -> log at
   WARNING and raise with `UNRECOGNIZED_SPEECH_MESSAGE`.
8. Log `"Transcribed text: %s"` and return `text`.

```python
def _ensure_model(self) -> Any
```

Returns the cached `self._model` when set. Otherwise, if `_faster_whisper is None`,
logs at ERROR with the captured import cause and raises
`SpeechRecognitionError(MODEL_LOAD_ERROR_MESSAGE)`. Otherwise logs the
download notice at INFO and calls

```python
_faster_whisper.WhisperModel(self._model_size, device="cpu", compute_type="int8")
```

inside a broad `except Exception` that logs and raises
`SpeechRecognitionError(MODEL_LOAD_ERROR_MESSAGE) from exc`. On success, caches the
model, logs `"Speech recognition model '%s' loaded and ready (offline)."` and
returns it. `device` and `compute_type` are fixed literals, not settings.

### 2.6 `voice/text_to_speech.py`

Module-level names:

```python
_logger = get_logger(__name__)
_IMPORT_ERROR: str = ""

try:
    import pyttsx3
except Exception as exc:
    pyttsx3 = None
    _IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

_RESULT_SENTENCE: Final[str] = "The answer is {result}."
_SHUTDOWN: Final[object] = object()
_WORKER_THREAD_NAME: Final[str] = "tts-worker"
```

The `pyttsx3` import catches bare `Exception`, not just `ImportError`, because a
broken SAPI5/COM installation can fail at import time in several ways.
`_IMPORT_ERROR` keeps the reason as a formatted string for later logging.
`_SHUTDOWN` is a unique sentinel object compared by identity (`item is _SHUTDOWN`),
so it can never collide with a real utterance.

#### `class TextToSpeech`

```python
def __init__(self, enabled: bool = True) -> None
```

| Attribute | Type | Initial value |
| --- | --- | --- |
| `_enabled` | `bool` | `bool(enabled) and bool(SETTINGS.tts_enabled)` |
| `_failed` | `bool` | `False` |
| `_engine_logged` | `bool` | `False` |
| `_queue` | `queue.Queue[Any]` | empty, unbounded |
| `_lock` | `threading.Lock` | guards `_worker` and the `_failed` read in `_ensure_worker` |
| `_worker` | `threading.Thread \| None` | `None` |

When `_enabled` is `False`, `__init__` logs
`"Text-to-speech disabled by configuration; speech output is a no-op."`; else if
`pyttsx3 is None` it calls `self._disable(...)`. No thread and no engine is created
in the constructor.

Public API:

```python
@property
def is_available(self) -> bool          # self._enabled and not self._failed
def speak(self, text: str) -> None
def speak_result(self, result_text: str) -> None
def speak_error(self, message: str) -> None
def shutdown(self, timeout: float = 2.0) -> None
```

- `speak` returns early when `not self.is_available`, when the stripped text is
  empty, or when `_ensure_worker()` returns `False`; otherwise
  `self._queue.put(message)`. It never blocks and never raises.
- `speak_result` strips the argument, returns early when empty, and calls
  `self.speak(_RESULT_SENTENCE.format(result=result))`, producing e.g.
  `"The answer is 208."`.
- `speak_error` forwards the message verbatim to `speak`.
- `shutdown` takes `_worker` under `_lock` and sets the attribute to `None`;
  returns immediately when there is no live worker; otherwise puts `_SHUTDOWN` on
  the queue and `worker.join(timeout=timeout)`. Idempotent and safe on an instance
  that was never used.

Private helpers:

| Method | Signature | Purpose |
| --- | --- | --- |
| `_ensure_worker` | `(self) -> bool` | Under `_lock`: `False` when `_failed`; `True` when a live worker exists; otherwise creates `threading.Thread(target=self._worker_loop, name=_WORKER_THREAD_NAME, daemon=True)`, starts it, returns `True` |
| `_worker_loop` | `(self) -> None` | `while True`: blocking `self._queue.get()`; returns on `_SHUTDOWN` or when `not self.is_available`; else `self._synthesize(str(item))`; `task_done()` in `finally` |
| `_create_engine` | `(self) -> Any \| None` | Builds a brand-new `pyttsx3.init()` engine on the worker thread; `_disable`s and returns `None` on missing module, an `init()` exception, or an engine of `None`; logs `"Text-to-speech engine initialized."` once, guarded by `_engine_logged` |
| `_synthesize` | `(self, text: str) -> None` | `engine.say(text)` then `engine.runAndWait()`; catches `RuntimeError` (logged as `"Speech run loop error: %s"`) and then bare `Exception` (logged as `"Speech synthesis failed (%s: %s)"`); `finally` calls `self._dispose(engine)` then `del engine` |
| `_dispose` | `(engine: Any) -> None`, static | Best-effort `engine.stop()` inside `except Exception`, DEBUG log |
| `_disable` | `(self, reason: str) -> None` | Sets `_failed = True` and logs `"Text-to-speech unavailable: %s"` at WARNING |

`_create_engine` is called once per utterance from `_synthesize`, not once per
instance. The rationale is recorded verbatim in the module docstring: `pyttsx3`
caches engines in a `WeakValueDictionary` keyed by driver name, and an engine whose
SAPI5 run loop has been drained by `runAndWait()` accepts later `say()` calls
without producing sound. The measured evidence in the source comment is 2.24s for
the first utterance and 0.09s for the second. The `del engine` in the `finally`
block drops the last strong reference so the weak cache actually releases the
object.

Errors never propagate out of this module. A failed engine sets `_failed`, which
makes `is_available` `False`, which makes every later `speak*` call a no-op and
causes the running `_worker_loop` to return on its next iteration.

### 2.7 `ui/calculator_window.py`

Status constants (exact strings, required by the spec):

```python
STATUS_READY = "Ready"
STATUS_LISTENING = "Listening..."
STATUS_PROCESSING = "Processing speech..."
STATUS_CALCULATING = "Calculating..."
STATUS_SPEAKING = "Speaking..."
STATUS_DONE = "Done"
STATUS_ERROR = "Error"
```

Polling interval and colour map:

```python
_UI_POLL_MS = 30

_STATUS_COLORS = {
    STATUS_READY: "#2e7d32",
    STATUS_LISTENING: "#c62828",
    STATUS_PROCESSING: "#ef6c00",
    STATUS_CALCULATING: "#ef6c00",
    STATUS_SPEAKING: "#1565c0",
    STATUS_DONE: "#2e7d32",
    STATUS_ERROR: "#c62828",
}
```

`_UI_POLL_MS = 30` gives roughly 33 drains per second, below the threshold where a
status change reads as laggy, and cheap enough that an idle window does no
meaningful work.

#### `class CalculatorWindow`

```python
def __init__(
    self,
    root: tk.Tk,
    engine: CalculationEngine | None = None,
    parser: ExpressionParser | None = None,
    tts: TextToSpeech | None = None,
    mic_factory: Callable[[], Microphone] | None = None,
    stt_factory: Callable[[], SpeechToText] | None = None,
) -> None
```

Injected collaborators, each with an inline default:

| Attribute | Type | Default when omitted |
| --- | --- | --- |
| `_root` | `tk.Tk` | required |
| `_engine` | `CalculationEngine` | `CalculationEngine()` |
| `_parser` | `ExpressionParser` | `ExpressionParser()` |
| `_tts` | `TextToSpeech` | `TextToSpeech(enabled=SETTINGS.tts_enabled)` |
| `_mic_factory` | `Callable[[], Microphone]` | `lambda: Microphone(device=SETTINGS.mic_device)` |
| `_stt_factory` | `Callable[[], SpeechToText]` | `lambda: FasterWhisperSTT(model_size=SETTINGS.whisper_model, language=SETTINGS.language)` |

Runtime state (all set in `__init__`):

| Attribute | Type | Initial value |
| --- | --- | --- |
| `_mic` | `Microphone \| None` | `None` |
| `_stt` | `SpeechToText \| None` | `None` |
| `_pipeline` | `CalculationPipeline \| None` | `None` |
| `_is_listening` | `bool` | `False` |
| `_current_result_text` | `str` | `""` |
| `_ui_queue` | `queue.Queue[Callable[[], None]]` | empty |
| `_closed` | `bool` | `False` |

The constructor then runs `_build_window()`, `_build_widgets()`,
`_set_status(STATUS_READY)`, `_pump_ui_queue()` and logs
`"Voice Calculator window ready."`. Because `_pump_ui_queue` is called from
`__init__`, the polling loop is live before any handler can fire.

Construction methods:

```python
def _build_window(self) -> None
def _build_widgets(self) -> None
def _add_readonly_field(self, parent: ttk.Frame, label: str, row: int, height: int) -> tk.Text
```

`_build_window` sets the title to `"🎙️ Voice Calculator"`, geometry to
`f"{SETTINGS.window_width}x{SETTINGS.window_height}"`, `minsize(480, 560)`, and
gives column 0 weight 1.

`_build_widgets` lays out one `ttk.Frame` container with `padding=14` on a grid.
Row assignments: 0 header, 1 status row, 2 listen button, 3/4 "You Said:" label and
field, 5/6 "Expression:" label and field, 7 "Result:" label, 8 result label, 9
action buttons plus the auto-speak checkbutton, 10 typed label, 11 typed entry row,
12 history header, 13 history frame (given `weight=1` so it absorbs vertical
resize). The typed entry binds `<Return>` to `_on_calculate_typed`. The history
`tk.Text` is `state="disabled"`, `wrap="none"`, `height=6`, with a vertical
`ttk.Scrollbar` wired both ways.

`_add_readonly_field` places a bold label at `row` and a `tk.Text` at `row + 1`,
configures the text widget `state="disabled"`, and returns it. Disabled rather than
read-only-by-binding, so the content is still selectable and copyable but cannot be
edited.

Tk variables:

| Variable | Type | Initial value | Bound to |
| --- | --- | --- | --- |
| `_status_var` | `tk.StringVar` | `STATUS_READY` | status label `textvariable` |
| `_result_var` | `tk.StringVar` | `""` | large result label |
| `_auto_speak_var` | `tk.BooleanVar` | `SETTINGS.auto_speak` | auto-speak checkbutton |
| `_typed_var` | `tk.StringVar` | `""` | typed expression entry |

Widget handles kept on the instance: `_status_label`, `_listen_button`,
`_you_said_text`, `_expression_text`, `_history_text`.

Event handlers (all run on the main thread):

| Method | Trigger | Behaviour |
| --- | --- | --- |
| `_on_toggle_listening(self) -> None` | Listen button | Dispatches to `_start_listening` or `_stop_listening_and_process` based on `_is_listening` |
| `_start_listening(self) -> None` | - | Lazily builds `_mic` via `_mic_factory`, calls `start()`; on `MicrophoneError` shows `str(exc)`, on any other exception logs with `logger.exception` and shows the literal `"Microphone not available. Please check your microphone."`; on success sets `_is_listening = True`, retitles the button `"⏹  Stop Listening"`, sets `STATUS_LISTENING`, and clears both fields and the result |
| `_stop_listening_and_process(self) -> None` | - | Sets `_is_listening = False`, retitles the button `"🎤  Start Listening"` and disables it, sets `STATUS_PROCESSING`, starts the `voice-pipeline` daemon thread |
| `_on_calculate_typed(self) -> None` | Calculate button / `<Return>` | Returns early on blank input, sets `STATUS_CALCULATING`, starts the `typed-calc` daemon thread with the stripped text |
| `_on_speak_result(self) -> None` | Speak Result button | Returns early when `_current_result_text` is empty; sets `STATUS_SPEAKING`, calls `_tts.speak_result`, and schedules `STATUS_DONE` via `self._root.after(400, ...)` |
| `_on_clear(self) -> None` | Clear button | Clears both fields, `_result_var`, `_typed_var`, `_current_result_text`, sets `STATUS_READY`. Leaves history untouched |
| `_on_clear_history(self) -> None` | Clear History button | Enables the history widget, `delete("1.0", "end")`, disables it again |
| `_on_auto_speak_toggle(self) -> None` | Checkbutton | `SETTINGS.auto_speak = bool(self._auto_speak_var.get())` and logs `"Auto-speak set to %s."` |

Worker methods (run off the main thread):

```python
def _voice_worker(self) -> None
def _typed_worker(self, typed: str) -> None
def _get_pipeline(self) -> CalculationPipeline
```

`_voice_worker`: asserts `self._mic is not None`, calls `self._mic.stop()`, posts
`STATUS_CALCULATING`, then `self._get_pipeline().from_audio(audio)`.
`except (MicrophoneError, SpeechRecognitionError, CalculationError)` logs at
WARNING and posts `_show_error` with `str(exc)` plus
`getattr(exc, "recognized_text", "")` and `getattr(exc, "expression", "")`. A
second, broad `except Exception` logs with `logger.exception` and posts
`"Something went wrong. Please try again."`. A `finally` block posts
`lambda: self._listen_button.config(state="normal")`, so the button is always
re-enabled. On success, `_render_result` is posted after the `finally`.

`_typed_worker`: `self._get_pipeline().from_typed(typed)` with three handlers -
`DivisionByZeroError` posts `str(exc)`, `InvalidExpressionError` posts the literal
`"Invalid mathematical expression."` (the exception message is discarded), and
`Exception` posts `"Something went wrong. Please try again."`.

`_get_pipeline`: builds `_stt` from `_stt_factory` and then
`CalculationPipeline(self._engine, self._parser, self._stt)` on first use, caching
both. This is what keeps the speech model out of startup.

Render methods (main thread only):

| Method | Signature | Behaviour |
| --- | --- | --- |
| `_render_result` | `(self, result: PipelineResult) -> None` | Sets "You Said" only when `result.recognized_text` is non-empty, sets the expression field and `_result_var`, updates `_current_result_text`, appends `result.history_entry`; then either `STATUS_SPEAKING` plus `_tts.speak_result(...)` plus `after(400, ...)` to `STATUS_DONE`, or `STATUS_DONE` directly, depending on `_auto_speak_var.get()` |
| `_show_error` | `(self, message: str, recognized_text: str = "", expression: str = "") -> None` | Sets `_is_listening = False`, restores and re-enables the listen button, sets `_result_var` to `"—"`, fills "You Said" when a transcript is present, writes `f"{message}\n(tried: {expression})"` into the expression field when an expression is present (otherwise just `message`), sets `STATUS_ERROR`, and speaks the message when auto-speak is on |
| `_set_status` | `(self, status: str) -> None` | Sets `_status_var` and applies `_STATUS_COLORS.get(status)` as the label foreground when a colour exists |
| `_set_field` | `(widget: tk.Text, value: str) -> None`, static | Enable, `delete("1.0", "end")`, insert when non-empty, disable |
| `_append_history` | `(self, entry: str) -> None` | Enable, insert `entry + "\n"` at `"end"`, `see("end")`, disable |

Thread bridge:

```python
def _post(self, func: Callable[..., None], *args: object) -> None:
    self._ui_queue.put(lambda: func(*args))

def _pump_ui_queue(self) -> None
def close(self) -> None
```

Both are analysed in section 4. `close()` sets `_closed = True`, which stops the
pump rescheduling itself; it is called from `app.py`'s `on_close` before
`root.destroy()`.

### 2.8 `config/settings.py`

```python
@dataclass
class Settings: ...

SETTINGS = Settings()
```

A plain mutable dataclass (not frozen, no `slots`) plus one module-level shared
instance. Mutability is used at runtime by `_on_auto_speak_toggle`, and by the test
suite via `monkeypatch.setattr(SETTINGS, "tts_enabled", False)`. Full field table
in section 7.

### 2.9 `utils/logger.py`

```python
_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
_LOG_FILE = _LOG_DIR / "app.log"
_configured = False

def _configure_root_logger() -> None
def get_logger(name: str) -> logging.Logger
```

`_LOG_DIR` resolves to `<project root>/logs` from the module's own location, so the
log destination is independent of the current working directory.

`_configure_root_logger` is guarded by the module-level `_configured` flag and
returns immediately on every call after the first, which prevents duplicate
handlers when many modules call `get_logger` at import time. It creates the log
directory with `mkdir(parents=True, exist_ok=True)`, builds one formatter

```python
fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
datefmt="%Y-%m-%d %H:%M:%S"
```

attaches a `logging.FileHandler(_LOG_FILE, encoding="utf-8")` and a
`logging.StreamHandler()` to the root logger, sets the root level to
`logging.INFO`, and raises the level to `WARNING` for these noisy third-party
loggers:

```
comtypes, huggingface_hub, httpx, httpcore, hf_xet, urllib3, filelock, faster_whisper
```

`get_logger(name)` calls `_configure_root_logger()` then returns
`logging.getLogger(name)`. Every module in the project obtains its logger as
`get_logger(__name__)`, so log lines are attributable to a module.

### 2.10 `app.py`

```python
def build_parser() -> ExpressionParser
def main() -> None
```

`build_parser` logs a warning when `SETTINGS.ai_mode` is set - `"ai_mode is
enabled but no AI parser is available in this version; using the local
deterministic parser instead."` - and returns `ExpressionParser()` either way. It
is the documented seam for an alternative parser exposing the same
`to_expression` / `normalize_typed` pair.

`main` is the single composition point:

1. Logs startup with model, language, `tts_enabled` and `ai_mode`.
2. `root = tk.Tk()` inside `except tk.TclError`, converted into
   `SystemExit("A graphical display is required to run the Voice Calculator.")`.
3. `tts = TextToSpeech(enabled=SETTINGS.tts_enabled)`.
4. `window = CalculatorWindow(root, engine=CalculationEngine(),
   parser=build_parser(), tts=tts)` - `mic_factory` and `stt_factory` are left at
   their defaults.
5. Defines `on_close()`, which logs, calls `window.close()`, calls
   `tts.shutdown()` if the attribute is callable (a `getattr` check, so a fake TTS
   without `shutdown` still works), then `root.destroy()`; registers it via
   `root.protocol("WM_DELETE_WINDOW", on_close)`.
6. `root.mainloop()` inside a broad `except Exception` that logs with
   `logger.exception`, shows a `messagebox.showerror("Voice Calculator",
   f"Unexpected error: {exc}")` and re-raises.

### 2.11 `check_microphone.py`

Standalone diagnostic, not imported by the application.

```python
SAMPLE_RATE = 16000
RECORD_SECONDS = 4
SILENCE_PEAK_THRESHOLD = 0.01
QUIET_PEAK_THRESHOLD = 0.05

def main() -> int
```

`SILENCE_PEAK_THRESHOLD` duplicates the value in `voice/speech_to_text.py` by
hand, with a source comment saying so, so the tool's verdict agrees with the
app's. `QUIET_PEAK_THRESHOLD = 0.05` exists only here; the application has no such
threshold.

`main` imports `numpy` and `sounddevice` inside the function (returning `1` with an
install hint on `ImportError`/`OSError`), prints `SETTINGS.mic_device` and
`sd.default.device`, enumerates every device with `max_input_channels > 0`,
resolves the default input, records `RECORD_SECONDS` of audio with `sd.rec` plus
`sd.wait()`, then computes `peak` and `rms` over the flattened buffer. Exit codes:
`1` for a silent (`peak < 0.01`) or very quiet (`peak < 0.05`) signal or any
failure, `0` for a healthy level. Invoked as `sys.exit(main())`.

---

## 3. Algorithms

### 3.1 Safe AST evaluation

`CalculationEngine` never calls `eval()` or `exec()`. It asks Python's own parser
for a syntax tree and then walks that tree with an allow-list, so the set of
reachable operations is bounded by the walker rather than by input sanitising.

Step by step:

1. Reject empty or whitespace-only input up front:
   `if not expression or not expression.strip()`. `ast.parse("")` in `eval` mode
   raises `SyntaxError`, so this check is about producing the right error early
   rather than about safety.
2. `tree = ast.parse(expression, mode="eval")`. The `eval` mode is what makes this
   safe to walk: the result is an `ast.Expression` whose `body` is a single
   expression node. Statements, assignments, imports and multiple lines are
   syntax errors in this mode and never reach the walker.
3. Walk `tree.body` recursively with `_eval_node`. Exactly three node classes are
   permitted:

   | Node | Condition | Result |
   | --- | --- | --- |
   | `ast.Constant` | value is `int` or `float` and **not** `bool` | `Decimal(str(node.value))` |
   | `ast.BinOp` | `isinstance(node.op, _ALLOWED_BINOPS)` | `_apply_binop(op, eval(left), eval(right))` |
   | `ast.UnaryOp` | `isinstance(node.op, _ALLOWED_UNARYOPS)` | operand, or its negation for `USub` |

   Permitted operators are `+ - * / %` and unary `+ -`. Everything else - `**`,
   `//`, `<<`, `&`, `|`, comparisons, boolean operators - fails the tuple check.
   Every other node class falls through to the unconditional
   `raise InvalidExpressionError("Invalid mathematical expression.")` at the end of
   `_eval_node`, which is what rejects `ast.Call`, `ast.Name`, `ast.Attribute`,
   `ast.Subscript`, `ast.List`, `ast.Tuple`, `ast.IfExp`, `ast.Lambda`,
   `ast.Compare` and the rest.

   Parentheses produce no node of their own. They only change the shape of the
   tree, which is precisely why operator precedence and grouping are correct for
   free: Python's parser has already done that work.

4. Division and modulo by zero are caught in two places:
   - **Primary**, in `_apply_binop`: for `ast.Div` and `ast.Mod`, `if right == 0`
     raises `DivisionByZeroError("Cannot divide by zero.")` before any Decimal
     operation runs.
   - **Backstop**, in `calculate`: the whole walk is wrapped in
     `except DivisionByZero`, one of the two `decimal` exception
     classes. Because the application's own `DivisionByZeroError` is not a subclass
     of `decimal.DivisionByZero`, an error raised by `_apply_binop` passes straight
     through this handler untouched. A separate `except InvalidOperation` clause maps
     undefined results to `InvalidExpressionError` instead, and a finiteness check on
     the returned value rejects overflow - see the infinity case in section 9.

#### Why `Decimal(str(value))` and not `Decimal(value)`

`ast.Constant` holds a value the Python parser already converted: `12.5` in the
source becomes a binary `float`. Handing that float to `Decimal` preserves the
binary representation error exactly:

```python
Decimal(0.1)       # Decimal('0.1000000000000000055511151231257827021181583404541015625')
Decimal(str(0.1))  # Decimal('0.1')
```

Going through `str()` recovers the shortest decimal string that round-trips to the
same float, which for a literal typed or spoken by a user is the literal itself.
This is what makes `12.5 + 10.5` produce `Decimal("23.0")` instead of the
`22.999999999999996` a float pipeline gives. `int` constants are routed through
`str()` too, for uniformity - there is no precision issue there.

#### Why booleans are rejected explicitly

`bool` is a subclass of `int` in Python, so `isinstance(True, (int, float))` is
`True`. Without a dedicated check, `True` would evaluate to `Decimal("True")` -
which raises `decimal.InvalidOperation` and would be reported as a generic invalid
expression rather than as the type error it is. The guard therefore tests
`isinstance(node.value, bool)` **first**:

```python
if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
    raise InvalidExpressionError("Invalid mathematical expression.")
```

`None`, strings, bytes and complex constants are rejected by the second half of the
same condition.

#### Worked example: `"(10 + 20) * 5"`

```
ast.parse("(10 + 20) * 5", mode="eval")

Expression(
  body=BinOp(
    left=BinOp(left=Constant(10), op=Add(), right=Constant(20)),
    op=Mult(),
    right=Constant(5)))
```

```
_eval_node(BinOp Mult)
  op Mult in _ALLOWED_BINOPS                      -> ok
  _eval_node(BinOp Add)
    op Add in _ALLOWED_BINOPS                     -> ok
    _eval_node(Constant 10) -> Decimal(str(10))   -> Decimal('10')
    _eval_node(Constant 20) -> Decimal(str(20))   -> Decimal('20')
    _apply_binop(Add, 10, 20)                     -> Decimal('30')
  _eval_node(Constant 5)  -> Decimal(str(5))      -> Decimal('5')
  _apply_binop(Mult, 30, 5)                       -> Decimal('150')

format_result(Decimal('150')) -> "150"
```

Counter-example: `"__import__('os')"` parses to
`Call(func=Name(id='__import__'), args=[Constant('os')])`. `_eval_node` sees an
`ast.Call`, matches none of the three branches, and raises
`InvalidExpressionError` before any name is resolved. The dangerous name is never
looked up, because the walker has no code path that resolves names at all.

### 3.2 Natural language parsing

`to_expression` is nine ordered transformations. Order is load-bearing at four
points, noted below.

| # | Step | Responsibility |
| --- | --- | --- |
| 1 | `_normalize_whitespace(text.lower())` | Lowercase, collapse runs of whitespace, strip ends |
| 2 | `_strip_filler` | Drop openers, `?!,`, sentence periods, `equals`, `the total of` |
| 3 | `_fold_number_words` | `"one hundred twenty five"` -> `"125"` |
| 4 | `_apply_bracket_phrases` | `"open bracket"` -> `" ( "`, `"close bracket"` -> `" ) "` |
| 5 | `_apply_percentage` | `"X percent of Y"` -> `"(X/100)*Y"`; trailing `"N percent"` -> `"(N/100)"` |
| 6 | `_apply_special_forms` | `"subtract A from B"` -> `"B - A"`; `"add A and B"` -> `"A + B"` |
| 7 | `_apply_operator_phrases` | Multi-word arithmetic phrases, then single words |
| 8 | `_merge_dictated_digits` | Rejoin `"1 1 3"` -> `"113"` |
| 9 | `_tidy` | Collapse whitespace, tighten `(` and `)` spacing |

Ordering constraints:

- **3 before 4-7.** Number words must already be digits before the percentage and
  special-form patterns run, because those patterns match `_NUMBER_PATTERN`
  (`\d+(?:\.\d+)?`), not words. `"twenty percent of fifty"` only works because
  folding happened first.
- **5 before 7.** The percentage rewrite emits a literal `/`. If the single-word
  pass had already run there would be no conflict, but running percentages first
  also means the word `of` is consumed before anything else can look at it.
- **6 before 7.** `subtract` and `add` are entries in `_SINGLE_WORD_OPERATORS`.
  Running step 7 first would turn `"subtract 20 from 100"` into `"- 20 from 100"`,
  destroying the operand order the special form exists to fix.
- **8 after 7.** Digit merging works on token runs. Operator symbols have to be in
  place already so they act as run separators; before substitution, `plus` is just
  a non-numeric token, which also separates runs, but after substitution the token
  stream is the same one the engine will see.

#### Why multi-word phrases are substituted before single-word ones

Inside `_apply_operator_phrases` the multi-word table is applied first, then the
single-word table. This is required for correctness, not just tidiness.
`_SINGLE_WORD_OPERATORS` contains `\bmultiplied\b -> " * "` and `\bdivided\b ->
" / "`. If the single-word pass ran first, `"12 multiplied by 5"` would become
`"12  *  by 5"` - the trailing `by` is left stranded and the expression becomes
unparseable. Substituting `multiplied\s+by` first consumes both words together and
leaves `"12  *  5"`. The single-word entries for `multiplied`, `divided` and
`subtracted` then act as fallbacks for utterances where the second word was lost or
never spoken (`"12 multiplied 5"`).

The same principle applies at the table level: bracket phrases are applied in step 4
before the percentage rewrite in step 5, so an expression like
`"open bracket 25 percent of 8500 close bracket"` has real parentheses in place
before the percentage pattern injects its own.

#### Worked example: `"what is 25 percent of 8500."`

```
input                   : 'what is 25 percent of 8500.'
1 normalize_whitespace  : 'what is 25 percent of 8500.'
2 strip_filler          : '25 percent of 8500'
3 fold_number_words     : '25 percent of 8500'
4 apply_bracket_phrases : '25 percent of 8500'
5 apply_percentage      : '(25/100)*8500'
6 apply_special_forms   : '(25/100)*8500'
7 apply_operator_phrases: '(25/100)*8500'
8 merge_dictated_digits : '(25/100)*8500'
9 tidy                  : '(25/100)*8500'
```

Step 2 does two things here: the `^(what\s+is|...)` pattern removes the opener, and
the period rule removes the trailing `.`. `CalculationEngine.calculate` then returns
`Decimal("2125")` and `format_result` yields `"2125"`.

#### Worked example: `"open bracket 10 plus 20 close bracket multiplied by 5."`

This one shows why step 9 exists - steps 4 and 7 deliberately pad their
replacements with spaces, producing intermediate strings that are correct but ugly:

```
input                   : 'open bracket 10 plus 20 close bracket multiplied by 5.'
2 strip_filler          : 'open bracket 10 plus 20 close bracket multiplied by 5'
4 apply_bracket_phrases : ' (  10 plus 20  )  multiplied by 5'
7 apply_operator_phrases: ' (  10  +  20  )   *  5'
8 merge_dictated_digits : '( 10 + 20 ) * 5'
9 tidy                  : '(10 + 20) * 5'
```

The padding is what guarantees `"5multiplied by3"` cannot fuse into a single token;
`_tidy` then cleans up after it. Step 8 collapses the whitespace as a side effect of
its `split()`/`" ".join()` round trip, and step 9 applies the two parenthesis rules.

#### Worked example: `"subtract 20 from 100"`

```
3 fold_number_words     : 'subtract 20 from 100'
6 apply_special_forms   : '100 - 20'
7 apply_operator_phrases: '100 - 20'
9 tidy                  : '100 - 20'
```

Step 6 swaps the capture groups with the replacement template `r"\2 - \1"`. Once
the `subtract` token is gone, step 7 has nothing to match.

### 3.3 Spoken number folding (`_words_to_number`)

`_fold_number_words` splits the text on spaces and buffers every token that is a
member of `_NUMBER_WORDS`. Any non-member flushes the buffer through
`_words_to_number` and is then appended as-is. A final flush handles a run that ends
the string. Consequence: one run of number words becomes exactly one digit token,
and a non-number token is what separates two numbers.

`_words_to_number` keeps two accumulators:

- `current` - the value being built inside the current scale group
- `total` - the sum of completed thousand-or-larger groups

For each token:

| Token class | Action |
| --- | --- |
| in `_UNITS` | `current += _UNITS[token]` |
| in `_TENS` | `current += _TENS[token]` |
| in `_SCALES` | `current = (current or 1) * scale`; then if `scale >= 1_000`: `total += current` and `current = 0` |

After the loop, `total += current` and the result is returned as `str(total)`.

Two details:

- `(current or 1)` handles a scale word with no multiplier in front of it, so
  `"hundred"` alone folds to `100` rather than `0`.
- The `scale >= 1_000` test is what makes `hundred` behave differently from
  `thousand` and `million`. `hundred` leaves its product in `current` so following
  tens and units can be added to it. `thousand`/`million` bank their product into
  `total` and reset `current`, so a following group starts clean.

#### Trace: `["one", "hundred", "twenty", "five"]` -> `"125"`

```
start                       total=0      current=0
"one"    in _UNITS          total=0      current=0+1   = 1
"hundred" in _SCALES        scale=100
                            current=(1 or 1)*100       = 100
                            scale < 1000 -> no bank    total=0    current=100
"twenty" in _TENS           total=0      current=100+20 = 120
"five"   in _UNITS          total=0      current=120+5  = 125
after loop                  total=0+125                = 125
return                      "125"
```

#### Trace: `["two", "thousand", "five", "hundred"]` -> `"2500"`

```
start                       total=0      current=0
"two"     in _UNITS         current=2
"thousand" in _SCALES       current=(2 or 1)*1000      = 2000
                            scale >= 1000 -> bank      total=2000  current=0
"five"    in _UNITS         current=5
"hundred" in _SCALES        current=(5 or 1)*100       = 500
                            scale < 1000 -> no bank    total=2000  current=500
after loop                  total=2000+500             = 2500
return                      "2500"
```

Known limits, all deliberate: there is no `and` handling (`"one hundred and five"`
leaves `and` as a separator, splitting the run into `"100"` and `"5"`), no decimal
words (`"point five"` is not folded), no `billion`, and no ordinals. Digits spoken
as digits are handled later by `_merge_dictated_digits` instead.

### 3.4 Sentence-period stripping

The rule inside `_strip_filler`:

```python
text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
```

It is an alternation of two patterns, each matching a single `.` under a different
condition:

- `(?<!\d)\.` - a period **not preceded** by a digit. Negative lookbehind.
- `\.(?!\d)` - a period **not followed** by a digit. Negative lookahead.

A period is replaced when either alternative matches, so it survives only when it is
both preceded and followed by a digit. That is exactly the decimal-point case.

| Input | Period context | Matched by | Outcome |
| --- | --- | --- | --- |
| `"...plus 50."` | preceded by `0`, followed by end of string | `\.(?!\d)` | removed |
| `"12.5"` | preceded by `2`, followed by `5` | neither | preserved |
| `"12.5."` | first: both sides digits; second: followed by nothing | second only | `"12.5"` |
| `". 5"` | preceded by nothing | `(?<!\d)\.` | removed |
| `"3.0 plus 4."` | first preserved, second removed | `\.(?!\d)` | `"3.0 plus 4"` |

The replacement is a space, not the empty string, so removing a period can never
fuse two tokens together. The subsequent `re.sub(r"\s+", " ", text).strip()` at the
end of `_strip_filler` cleans up the extra spacing.

This step exists because Whisper terminates sentences with a period. Without it,
`"100 minus 20 plus 50."` reaches `ast.parse` as `100 - 20 + 50.` - which happens
to parse, since `50.` is a valid float literal - but
`"5 multiplied by open bracket 10 plus 20 close bracket."` reaches it as
`5 * (10 + 20).` and raises `SyntaxError`. Handling it once, at the text level, is
cheaper than teaching the evaluator about trailing punctuation.

Trace:

```
'12.5 plus 10.5.'
  (?<!\d)\.        no match at index 2  (preceded by '2')
  \.(?!\d)         no match at index 2  (followed by '5')
  (?<!\d)\.        no match at index 11 (preceded by '5')
  \.(?!\d)         MATCH  at index 15   (end of string follows)
-> '12.5 plus 10.5 '
-> collapse/strip -> '12.5 plus 10.5'
```

### 3.5 Dictated digit merging (`_merge_dictated_digits`)

Whisper sometimes transcribes a number one digit at a time, turning `113` into
`"1 1 3"`. The recovery rule rests on an arithmetic observation: two numbers sitting
side by side with no operator between them is never a valid expression, so the only
sensible reading is that they are one number that got split.

The algorithm is a single pass over `text.split()` maintaining a `run` list:

```python
for token in tokens:
    if _INTEGER_TOKEN.match(token):        # ^\d+$
        run.append(token)
    elif run and _DECIMAL_TOKEN.match(token):   # ^\d+\.\d+$ and a run is open
        run.append(token)
        flush_run()
    else:
        flush_run()
        merged.append(token)
flush_run()
return " ".join(merged)
```

`flush_run()` appends `"".join(run)` to the output and clears the run. Three cases:

1. A bare integer token extends the open run.
2. A decimal token **while a run is open** closes the run by concatenation, so
   `"1 1.5"` becomes `"11.5"`. A decimal token with no open run takes the `else`
   branch and passes through untouched.
3. Anything else - an operator symbol, a parenthesis, a leftover word - flushes the
   run first, then passes through. This is what preserves `"12 + 60"`: the `+`
   token separates the two runs, each of length one, and each flushes to itself.

Because the step runs after operator substitution, `+ - * / % ( )` are already
present as separate tokens and act as separators. A single integer is a run of
length one, so `"".join(["12"]) == "12"` and normal input is untouched.

Trace of `"1 1 3 plus 50"` at step 8 (input is `"1 1 3  +  50"` after step 7):

```
token '1'   integer   run=['1']                merged=[]
token '1'   integer   run=['1','1']            merged=[]
token '3'   integer   run=['1','1','3']        merged=[]
token '+'   other     flush -> '113'           merged=['113']
                      run=[]                   merged=['113','+']
token '50'  integer   run=['50']               merged=['113','+']
end                   flush -> '50'            merged=['113','+','50']
join                  '113 + 50'
```

Trace of `"1 1.5 plus 10"`:

```
token '1'    integer            run=['1']
token '1.5'  decimal, run open  run=['1','1.5'] -> flush -> '11.5'
token '+'    other              flush (empty), merged=['11.5','+']
token '10'   integer            run=['10']
end                             flush -> '10'
join                            '11.5 + 10'
```

**Spoken path only.** `normalize_typed` does not call this step. Typed `"1 1 3"`
stays `"1 1 3"` and is rejected by the engine as invalid, which is the right answer
for a keyboard: a typed double space is a typo, not a transcription artefact, and
silently reinterpreting it would hide the mistake. The test
`test_typed_input_does_not_merge_adjacent_numbers` pins this asymmetry.

The regression that motivated the step is preserved as
`test_real_microphone_transcript_from_bug_report`: a live 23-operand utterance in
which Whisper split both `113` and `111`, which now evaluates to `Decimal("3737")`.

### 3.6 Audio level measurement and normalization

Two module-level functions in `voice/speech_to_text.py` run before any model is
touched.

#### `_audio_stats(audio) -> (duration_seconds, peak_amplitude)`

```python
try:
    length = len(audio)
except TypeError:
    return 0.0, 0.0

duration = length / 16000.0

try:                                    # numpy fast path
    peak = float(abs(audio).max())
except (AttributeError, TypeError, ValueError):
    try:                                # pure-Python fallback
        peak = max((abs(float(sample)) for sample in audio), default=0.0)
    except (TypeError, ValueError):
        peak = 0.0

return duration, peak
```

The fast path is one vectorised pass: `abs(audio)` produces an elementwise-absolute
array and `.max()` reduces it in C. For a plain `list`, `abs(list)` raises
`TypeError`, which routes to the generator-based fallback - a lazy generator, so no
intermediate list is built. The innermost guard catches non-numeric contents. The
divisor `16000.0` is the capture rate, hard-coded here.

Examples:

```python
_audio_stats([0.0, -0.7, 0.3])                         # (0.0001875, 0.7)
_audio_stats(np.array([0.0, -0.7, 0.3], np.float32))   # (0.0001875, 0.7)
_audio_stats(None)                                     # (0.0, 0.0)
```

#### Silence threshold

`transcribe` compares the measured peak against
`SILENCE_PEAK_THRESHOLD = 0.01` and raises `SpeechRecognitionError(SILENT_AUDIO_MESSAGE)`
when `peak < SILENCE_PEAK_THRESHOLD`. The threshold sits above the level of ambient
room noise (roughly 0.002-0.02 per the source comments) and well below normal
speech (above 0.05). The regression that produced it was a real 10-second recording
at peak 0.0002 from a muted microphone: Whisper returned no segments, and the app
told the user to rephrase when the actual fix was their input device.

The parametrised test `test_silence_threshold_boundary` pins the boundary:
`0.0`, `0.0002` and `0.009` are rejected without a model load; `0.02` and `0.5`
reach the model.

#### `_normalize(audio, peak) -> (audio, gain)`

```python
if peak <= 0.0 or peak >= NORMALIZE_TARGET_PEAK:
    return audio, 1.0

gain = min(NORMALIZE_TARGET_PEAK / peak, MAX_NORMALIZE_GAIN)
if gain <= 1.0:
    return audio, 1.0

try:                       # numpy fast path; preserves float32 dtype
    return audio * gain, gain
except TypeError:
    try:
        return [float(sample) * gain for sample in audio], gain
    except (TypeError, ValueError):
        return audio, 1.0
```

Target is `NORMALIZE_TARGET_PEAK = 0.95`, just under full scale, leaving headroom so
scaling cannot clip. Audio already at or above the target is returned untouched, and
the identity gain `1.0` is reported so the caller can skip its log line.

**Why the gain is capped.** `MAX_NORMALIZE_GAIN = 30.0` bounds the multiplier. The
silence guard admits anything at or above 0.01; an uncapped scale-up would apply a
95x gain to a 0.01 recording, converting room noise into a full-scale signal.
Whisper is a generative decoder, and given full-scale noise it will confidently
produce words nobody said. The cap keeps the worst case at
`0.01 * 30 = 0.3` - clearly audible to the model, still clearly not speech-like.

Worked examples:

```python
# measured laptop microphone, too faint for reliable recognition
_normalize(np.full(1600, 0.032, np.float32), 0.032)
#   gain = min(0.95 / 0.032, 30.0) = 29.687499999999996  (exactly 29.6875 in real arithmetic)
#   peak after scaling = 0.9500000476837158, dtype still float32

# just above the silence floor: the cap binds
_normalize([0.011] * 10, 0.011)
#   0.95 / 0.011 = 86.36...  -> capped to 30.0
#   peak after scaling = 0.011 * 30.0 = 0.33   (nowhere near clipping)

# healthy signal: untouched
_normalize(np.full(1600, 0.96, np.float32), 0.96)
#   peak >= 0.95 -> (audio, 1.0)

# silence: untouched (the caller has already rejected it)
_normalize([0.0] * 4, 0.0)
#   peak <= 0.0 -> (audio, 1.0)

# no numpy: list fallback
_normalize([0.1, -0.05], 0.1)
#   gain = 9.5 -> [0.95, -0.475]
```

`audio * gain` on a `float32` numpy array with a Python float scalar keeps the
`float32` dtype under NumPy's scalar-promotion rules, so the buffer handed to the
model stays in the format it expects.

### 3.7 Result formatting (`format_result`)

Three moves, in order:

1. **Normalize.** `value.normalize()` strips trailing zeros from the coefficient and
   reduces the value to its shortest Decimal form: `Decimal("208.00")` becomes
   `Decimal("208")`, `Decimal("21.0")` becomes `Decimal("21")`.
2. **Format without scientific notation.** `normalize()` can hand back an
   exponential form - `Decimal("2125").normalize()` is `Decimal("2.125E+3")` -
   which would be unreadable in a calculator display. `format(normalized, "f")`
   forces plain positional notation, giving `"2125"`.
3. **Strip trailing zeros.** Only when a `.` is present:
   `text.rstrip("0").rstrip(".")`. The order matters - zeros first, then a bare
   trailing point. The `"." in text` guard is what stops `"100"` from being
   rstripped to `"1"`.

A final `return text if text else "0"` covers the case where stripping consumed
everything.

| Input | After `normalize()` | After `format(..., "f")` | After strip | Returned |
| --- | --- | --- | --- | --- |
| `Decimal("208.00")` | `208` | `"208"` | no `.` | `"208"` |
| `Decimal("21.0")` | `21` | `"21"` | no `.` | `"21"` |
| `Decimal("2125")` | `2.125E+3` | `"2125"` | no `.` | `"2125"` |
| `Decimal("23.5")` | `23.5` | `"23.5"` | `"23.5"` | `"23.5"` |
| `Decimal("0.500")` | `0.5` | `"0.5"` | `"0.5"` | `"0.5"` |
| `Decimal("0")` | `0` | `"0"` | no `.` | `"0"` |
| `Decimal("1E+3")` | `1E+3` | `"1000"` | no `.` | `"1000"` |

The docstring comment describes step 2 as a "fall back ... when that happens",
which reads as though the plain formatting were conditional. It is not - the code
always applies `format(normalized, "f")`, which is correct for both forms.

---

## 4. Threading Design

### 4.1 Threads in the running application

| Thread name | Created by | Lifetime | Daemon | Touches widgets |
| --- | --- | --- | --- | --- |
| `MainThread` | Python | Whole process | - | Yes, exclusively |
| `voice-pipeline` | `CalculatorWindow._stop_listening_and_process` | One voice interaction | Yes | No |
| `typed-calc` | `CalculatorWindow._on_calculate_typed` | One typed calculation | Yes | No |
| `tts-worker` | `TextToSpeech._ensure_worker` | From first utterance until `_SHUTDOWN`, a failure, or process exit | Yes | No |
| PortAudio callback thread | `sounddevice`/PortAudio, on `InputStream.start()` | While a recording stream is open | n/a (native) | No |

Both `voice-pipeline` and `typed-calc` are created fresh per interaction and are
never joined - they are daemons, and the UI queue is the only channel through which
their results reach the screen. The listen button is disabled for the duration of a
voice interaction and re-enabled from the worker's `finally` block, so at most one
`voice-pipeline` thread can exist at a time. A user can, however, press Calculate
repeatedly and produce several concurrent `typed-calc` threads; each is independent
and only ever appends to the UI queue, so the results serialise in completion order.

### 4.2 The UI update queue

Tkinter is not thread-safe. The mechanism that keeps every widget call on the main
thread is a single `queue.Queue` of zero-argument callables:

```python
self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
```

`_post` is the only way a worker communicates with the screen:

```python
def _post(self, func: Callable[..., None], *args: object) -> None:
    self._ui_queue.put(lambda: func(*args))
```

It is safe from any thread because it touches nothing but the queue. `queue.Queue`
is documented as thread-safe, `put` on an unbounded queue never blocks, and the
closure it stores is not invoked here - the arguments are captured and the call
happens later, on the main thread. No Tk object, no Tcl interpreter, and no widget
is reached by `_post` itself.

`_pump_ui_queue` runs the other half, on the main thread only:

```python
def _pump_ui_queue(self) -> None:
    while True:
        try:
            update = self._ui_queue.get_nowait()
        except queue.Empty:
            break
        try:
            update()
        except tk.TclError:
            self._closed = True
            return
        except Exception as exc:
            logger.exception("Error applying a UI update: %s", exc)

    if self._closed:
        return
    try:
        self._root.after(_UI_POLL_MS, self._pump_ui_queue)
    except tk.TclError:
        self._closed = True
```

Mechanics:

- **Drain, don't sleep.** `get_nowait()` in a loop empties whatever has accumulated
  since the last tick, so a burst of posts is applied in one frame rather than one
  per 30 ms.
- **Reschedule at the end, not the start.** The `self._root.after(_UI_POLL_MS,
  self._pump_ui_queue)` call at the bottom is what makes this a loop. Each tick
  schedules exactly one successor, so there is never more than one pump in flight.
  The first tick is issued from `__init__`, before any handler can run.
- **`tk.TclError` on an update means the window is gone.** The pump sets `_closed`
  and returns without rescheduling, which is the graceful path for "the user closed
  the window while a worker was mid-flight".
- **Any other exception is logged and swallowed.** One bad update cannot stop the
  pump, because stopping the pump would freeze every future update.
- **The reschedule itself is guarded.** `after` raises `TclError` once the
  interpreter is destroyed, so that call is wrapped too.
- **`close()` sets `_closed = True`.** `app.py` calls it from `on_close` before
  `root.destroy()`, so the pump stops rescheduling one tick later at the latest.

#### Why `root.after` must not be called from a worker

`root.after` is not a thread-safe scheduling primitive. It is a call into the Tcl
interpreter: it registers a timer with that interpreter's event loop and mutates its
internal structures. Tk is built on the assumption that exactly one thread ever
enters the interpreter, and Python's `_tkinter` module enforces a similar
expectation. Calling `after` from `voice-pipeline` therefore does not merely queue
work safely - it performs an unsynchronised mutation of interpreter state from the
wrong thread, with symptoms ranging from silently dropped callbacks to
`RuntimeError: main thread is not in main loop` to a hard crash inside Tcl. This is
why `after` appears only in main-thread code - `_pump_ui_queue`, `_on_speak_result`
and `_render_result` - and why the workers use `_post`, which never enters the
interpreter at all.

### 4.3 Microphone callback thread and the frame buffer lock

`InputStream.start()` hands `_on_audio_block` to PortAudio, which invokes it on a
high-priority audio thread it owns. That thread runs concurrently with
`voice-pipeline`, which is where `start()` and `stop()` execute. The shared mutable
state is exactly one list, `Microphone._frames`, guarded by `Microphone._lock`.

Three critical sections, all short:

| Location | Thread | Held for |
| --- | --- | --- |
| `start()` | `voice-pipeline` | `self._frames = []` |
| `_on_audio_block()` | PortAudio callback | `self._frames.append(indata.copy())` |
| `stop()` | `voice-pipeline` | `frames, self._frames = self._frames, []` |

The callback does no work beyond the copy and the append. It allocates (the copy),
takes an uncontended lock, and returns; it never calls into the model, the UI, or
the logger on the success path. An audio callback that overruns its deadline causes
dropped blocks, so keeping it this small is a functional requirement, not a
stylistic one.

`stop()` swaps the list rather than clearing it, so the callback that may still be
running finds a fresh empty list to append to and the caller walks away with the
full buffer. Note that `stop()` sets `_recording = False` and detaches `_stream`
*before* closing the stream, so the object is already in the stopped state whatever
the close does. Blocks that arrive between the state flip and the actual close land
in the new list and are discarded on the next `start()`.

### 4.4 The serialized text-to-speech worker

`pyttsx3` presents two problems that a single worker thread solves at once:
`engine.runAndWait()` blocks its calling thread until the utterance finishes, and
re-entering it while speech is in progress raises
`RuntimeError: run loop already started`.

The design:

- `speak()` does nothing but `self._queue.put(message)` after cheap validation, so
  the caller - usually `MainThread`, from `_render_result` or `_on_speak_result` -
  returns immediately.
- `_ensure_worker()` lazily creates exactly one thread named `tts-worker`
  (`_WORKER_THREAD_NAME`), `daemon=True`, under `self._lock`. The lock makes the
  check-then-create atomic, so two concurrent `speak()` calls cannot start two
  workers.
- `_worker_loop()` blocks on `self._queue.get()` and processes one item at a time.
  Because there is exactly one consumer and it is strictly sequential, there is
  never more than one active SAPI5 run loop, and utterances come out in the order
  they were queued.
- `_SHUTDOWN` is a module-level `object()` sentinel. `shutdown()` puts it on the
  queue and joins the worker with a timeout (default `2.0`s). The worker compares by
  identity (`if item is _SHUTDOWN: return`), which can never be confused with a real
  string. Because the sentinel goes through the same FIFO queue, every utterance
  already queued is spoken before the worker exits - a graceful drain rather than an
  abort.
- The worker also exits when `not self.is_available`, which is how a failed engine
  retires the thread instead of spinning on a broken backend.
- The worker is a daemon, so a caller that skips `shutdown()` never prevents the
  interpreter from exiting. `app.py` calls it anyway, via a `getattr` check so a
  test double without the method is fine.
- `_create_engine()` runs on the worker thread, not the caller's, because the SAPI5
  driver is COM-based and objects to cross-thread use. A fresh engine per utterance
  is built there and released in `_synthesize`'s `finally`.

### 4.5 Full voice interaction across thread boundaries

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant MT as MainThread - Tk
    participant PA as PortAudio callback thread
    participant VP as voice-pipeline thread
    participant TW as tts-worker thread

    Note over MT: _pump_ui_queue rescheduled every 30 ms (_UI_POLL_MS)

    U->>MT: Click "Start Listening"
    MT->>MT: _on_toggle_listening -> _start_listening
    MT->>MT: _mic = _mic_factory(); mic.start()
    MT->>PA: InputStream.start() spawns the audio thread
    MT->>MT: _is_listening = True; status = "Listening..."

    loop while the stream is open
        PA->>PA: _on_audio_block: with _lock -> _frames.append(indata.copy())
    end

    U->>MT: Click "Stop Listening"
    MT->>MT: _stop_listening_and_process: button disabled, status = "Processing speech..."
    MT->>VP: threading.Thread(name="voice-pipeline", daemon=True).start()

    VP->>VP: mic.stop(): stream.stop/close, swap _frames under _lock
    VP--)PA: stream closed, audio thread ends
    VP->>MT: _post(_set_status, "Calculating...")
    MT->>MT: _pump_ui_queue applies the status update

    VP->>VP: stt.transcribe(audio): empty guard, _audio_stats, silence guard, _normalize
    VP->>VP: _ensure_model() (first call only), model.transcribe(..., beam_size=1)
    VP->>VP: parser.to_expression(text)
    VP->>VP: engine.calculate(expression) -> Decimal
    VP->>MT: _post(lambda: listen_button.config(state="normal"))   [finally]
    VP->>MT: _post(_render_result, PipelineResult)
    Note over VP: thread ends here

    MT->>MT: _pump_ui_queue drains: re-enable button, then _render_result
    MT->>MT: fields + result + history updated (main thread only)

    alt auto_speak is on
        MT->>MT: status = "Speaking..."
        MT->>TW: tts.speak_result(...) -> _queue.put("The answer is 208.")
        MT->>MT: root.after(400, ...) schedules status = "Done"
        TW->>TW: _create_engine() -> say() -> runAndWait() (blocking, worker only)
        TW->>TW: _dispose(engine); del engine
    else auto_speak is off
        MT->>MT: status = "Done"
    end
```

Two ordering details visible in the diagram:

- The button re-enable is posted from the `finally` block, so on the success path it
  is queued *before* `_render_result`. Both are applied in the same pump tick, in
  that order.
- `root.after(400, ...)` is issued from `MainThread` inside `_render_result`, never
  from `voice-pipeline`. The 400 ms delay is a fixed cosmetic hold on the
  "Speaking..." status; it is not synchronised with the actual utterance, which
  finishes whenever `tts-worker` finishes it.

The error path is the same shape: `_post(_show_error, message, recognized_text,
expression)` from `voice-pipeline`, applied by the pump on `MainThread`.

---

## 5. Error Taxonomy

Message strings below are reproduced exactly from the source.

| Exception | Raised where | Caught where | User-facing message | Recoverable |
| --- | --- | --- | --- | --- |
| `InvalidExpressionError` | `CalculationEngine.calculate` (empty input, `ast.parse` failure); `_eval_node` (disallowed node, bool/non-numeric constant, disallowed operator); `_apply_binop` fall-through | `CalculationPipeline.from_speech_text` (re-raised as `ConversionError`); `CalculatorWindow._typed_worker` | `Invalid mathematical expression.` (typed path substitutes this literal regardless of the exception's own message) | Yes - fix the expression and retry |
| `DivisionByZeroError` | `CalculationEngine._apply_binop` when `right == 0` for `/` or `%`; `calculate` when `decimal.DivisionByZero` escapes the walk | `CalculatorWindow._typed_worker` (explicitly) and `_voice_worker` (via `CalculationError`) | `Cannot divide by zero.` | Yes |
| `ConversionError` (subclass of `InvalidExpressionError`) | `CalculationPipeline.from_audio` when `self._stt is None`; `from_speech_text` on an empty expression or an `InvalidExpressionError` from the engine | `CalculatorWindow._voice_worker` via `CalculationError` | `I couldn't convert that into a valid calculation.` plus, when an expression was built, a second line `(tried: <expression>)` | Yes - rephrase; the transcript stays visible |
| `SpeechRecognitionError` | `FasterWhisperSTT.transcribe` on empty audio; on a backend transcription failure; on a blank transcript | `CalculatorWindow._voice_worker` | `Sorry, I couldn't understand the calculation. Please try again.` | Yes |
| `SpeechRecognitionError` | `FasterWhisperSTT.transcribe` when `peak < SILENCE_PEAK_THRESHOLD` | `CalculatorWindow._voice_worker` | `No sound was detected from the microphone. Check that the right input device is selected and not muted, then try again.` | Yes - but the fix is the input device, not the phrasing |
| `SpeechRecognitionError` | `FasterWhisperSTT._ensure_model` when `faster_whisper` is missing or `WhisperModel(...)` raises | `CalculatorWindow._voice_worker` | `Speech recognition model could not be loaded. The first run needs an internet connection to download the model once (about 150MB for the 'base' model); after that, recognition works fully offline. See the Troubleshooting section of the README for setup help.` | No for voice until the environment is fixed; the typed path stays fully usable |
| `MicrophoneError` | `Microphone.start` (packages missing, stream cannot open, `stream.start()` fails); `Microphone.stop` (close fails, or `numpy` missing) | `CalculatorWindow._start_listening`; `_voice_worker` | `Microphone not available. Please check your microphone.` | Depends - a transient device error clears on retry, a missing package does not |
| Any `Exception` | Anywhere inside `Microphone.start` not covered above | `CalculatorWindow._start_listening` broad handler, logged with `logger.exception` | `Microphone not available. Please check your microphone.` (a hard-coded literal, not `MIC_UNAVAILABLE_MESSAGE`) | Yes - retry is safe |
| Any `Exception` | Anywhere in `_voice_worker` or `_typed_worker` outside the typed handlers | The respective broad handler, logged with `logger.exception` | `Something went wrong. Please try again.` | Yes - the UI is fully reset |
| `tk.TclError` | Applying a queued UI update to a destroyed widget | `CalculatorWindow._pump_ui_queue` | none; sets `_closed = True` and stops the pump | n/a - the window is already gone |
| Any `Exception` | A queued UI update other than `TclError` | `_pump_ui_queue`, logged with `logger.exception` | none; the pump continues | Yes |
| `RuntimeError` | `pyttsx3` `engine.runAndWait()`, typically "run loop already started" | `TextToSpeech._synthesize` | none; logged as `Speech run loop error: %s` | Yes - the instance stays available |
| Any `Exception` | `pyttsx3` `say()`/`runAndWait()` | `TextToSpeech._synthesize` | none; logged as `Speech synthesis failed (%s: %s)` | Yes - one bad utterance does not disable speech |
| Any `Exception` | `pyttsx3.init()`, or `import pyttsx3` at module load | `TextToSpeech._create_engine` / module-level `try` -> `_disable(reason)` | none; logged as `Text-to-speech unavailable: %s`; every later `speak*` is a no-op | No for this instance; the calculator is unaffected |
| Any `Exception` | `engine.stop()` during teardown | `TextToSpeech._dispose` | none; DEBUG log | Yes |
| `SystemExit` | `app.main` when `tk.Tk()` raises `tk.TclError` | not caught | `A graphical display is required to run the Voice Calculator.` | No |
| Any `Exception` | `root.mainloop()` | `app.main` broad handler; logged with `logger.exception`, shown in a `messagebox.showerror`, then re-raised | `Unexpected error: <exc>` | No |

Two structural properties of this table:

- Every message the user can see is a complete sentence written for a non-technical
  reader. No stack trace, exception class name, or library string is ever displayed;
  those go to `logs/app.log` only.
- Only `CalculationError` and its two subclasses cross the pipeline boundary as
  meaningful control flow. `MicrophoneError` and `SpeechRecognitionError` are caught
  in the same `except` clause as `CalculationError` in `_voice_worker`, so the voice
  path has exactly one error rendering path.

---

## 6. State Management

### 6.1 `CalculatorWindow` instance state

| Attribute | Type | Written by | Read by | Notes |
| --- | --- | --- | --- | --- |
| `_is_listening` | `bool` | `_start_listening` (`True`), `_stop_listening_and_process` (`False`), `_show_error` (`False`) | `_on_toggle_listening` | The toggle's only source of truth. Main thread only |
| `_current_result_text` | `str` | `_render_result`, `_on_clear` | `_on_speak_result` | Keeps the last result so "Speak Result" works without re-reading a widget |
| `_closed` | `bool` | `_pump_ui_queue`, `close()` | `_pump_ui_queue` | Latch: once `True`, the pump never reschedules again |
| `_mic` | `Microphone \| None` | `_start_listening` on first use | `_start_listening`, `_voice_worker` | Built from `_mic_factory` |
| `_stt` | `SpeechToText \| None` | `_get_pipeline` on first use | `_get_pipeline` | Built from `_stt_factory` |
| `_pipeline` | `CalculationPipeline \| None` | `_get_pipeline` on first use | `_voice_worker`, `_typed_worker` | Wraps `_engine`, `_parser`, `_stt` |

The three lazily built collaborators are the mechanism that keeps startup instant
and side-effect free. Nothing in `__init__` opens an audio device or loads a model:

```python
def _get_pipeline(self) -> CalculationPipeline:
    if self._pipeline is None:
        if self._stt is None:
            self._stt = self._stt_factory()
        self._pipeline = CalculationPipeline(self._engine, self._parser, self._stt)
    return self._pipeline
```

`_mic` is created on the first `_start_listening`, and `_stt`/`_pipeline` on the
first `_get_pipeline`, which happens inside a worker thread. Each is cached, so the
second interaction reuses the loaded model. Since `_stt_factory` runs on the worker
thread, the model download on a cold first run does not block the UI - the window
sits at "Calculating..." and stays responsive.

`_is_listening` is only ever written on the main thread, including from
`_show_error`, which itself only runs via `_post`. No lock is needed for any of this
state because the queue confines all of it to one thread. `_closed` is the exception:
`close()` may in principle be called from elsewhere, but a single boolean latch that
is only ever set to `True` is safe without synchronisation.

### 6.2 Tk variables

| Variable | Type | Initial value | Widget | Mutated by |
| --- | --- | --- | --- | --- |
| `_status_var` | `tk.StringVar` | `STATUS_READY` | status `ttk.Label` `textvariable` | `_set_status` only |
| `_result_var` | `tk.StringVar` | `""` | large result `ttk.Label` | `_render_result` (result text), `_show_error` (`"—"`), `_on_clear` and `_start_listening` (`""`) |
| `_auto_speak_var` | `tk.BooleanVar` | `SETTINGS.auto_speak` | auto-speak `ttk.Checkbutton` | The user, through the widget |
| `_typed_var` | `tk.StringVar` | `""` | typed `ttk.Entry` | The user; cleared by `_on_clear` |

Widget content that is not held in a variable lives in the widgets themselves and is
manipulated only through helpers: `_set_field(widget, value)` for the two read-only
`tk.Text` fields, and `_append_history` / `_on_clear_history` for the history widget.
Both helpers follow the same enable-mutate-disable pattern, since a `tk.Text` with
`state="disabled"` rejects programmatic edits too.

`_set_status` is the single writer of `_status_var`, which is what lets it also apply
the colour from `_STATUS_COLORS` in the same place; there is no way to change the
status text without the colour following.

### 6.3 Auto-speak write-back to `SETTINGS`

The checkbutton is wired to a command as well as a variable:

```python
self._auto_speak_var = tk.BooleanVar(value=SETTINGS.auto_speak)
ttk.Checkbutton(
    actions,
    text="Speak result automatically",
    variable=self._auto_speak_var,
    command=self._on_auto_speak_toggle,
).pack(side="right")

def _on_auto_speak_toggle(self) -> None:
    SETTINGS.auto_speak = bool(self._auto_speak_var.get())
    logger.info("Auto-speak set to %s.", SETTINGS.auto_speak)
```

The flow is: `SETTINGS.auto_speak` seeds the variable at construction; Tk keeps the
variable in sync with the checkbox; the command handler copies the variable back into
`SETTINGS.auto_speak`. `Settings` is a plain mutable dataclass, so this is a direct
attribute assignment on the shared singleton, and the `bool()` cast normalises Tk's
integer-ish return value.

One asymmetry worth knowing: `_render_result` and `_show_error` read
`self._auto_speak_var.get()`, not `SETTINGS.auto_speak`. The widget variable is the
runtime authority; `SETTINGS.auto_speak` is the seed value and a record of the user's
last choice. Since the toggle writes back on every click the two stay in step, but a
programmatic change to `SETTINGS.auto_speak` after the window is built will not be
picked up by the UI. The change is in-memory only - nothing writes `settings.py`
back to disk, so the preference resets to the dataclass default on the next launch.

---

## 7. Configuration Reference

`config/settings.py` defines one dataclass and one shared instance
(`SETTINGS = Settings()`).

| Field | Type | Default | Effect |
| --- | --- | --- | --- |
| `whisper_model` | `str` | `"base"` | faster-whisper model size passed to `FasterWhisperSTT(model_size=...)` by the window's default `stt_factory`. Smaller values (`"tiny"`) load faster and use less memory at some accuracy cost; `"base"` is roughly a 150MB one-time download |
| `language` | `str` | `"en"` | Recognition language code, passed to `FasterWhisperSTT(language=...)` and on to `model.transcribe(..., language=...)`. The parser vocabulary is English-only, so changing this alone will not make another language work end to end |
| `mic_device` | `int \| None` | `None` | `sounddevice` input device index. `None` means the system default. Used as the fallback in `Microphone.__init__` and by the window's default `mic_factory`; also printed by `check_microphone.py` |
| `tts_enabled` | `bool` | `True` | Master switch for speech output. `TextToSpeech.__init__` computes `_enabled = bool(enabled) and bool(SETTINGS.tts_enabled)`, so `False` here makes every `speak*` call a no-op and no `pyttsx3` engine is ever created. Also passed by `app.main` as the `enabled` argument |
| `auto_speak` | `bool` | `False` | Seeds `_auto_speak_var`, i.e. whether results are spoken without pressing "Speak Result". Written back by `_on_auto_speak_toggle` |
| `window_width` | `int` | `560` | First number in the Tk `geometry` string. Independent of `minsize(480, 560)`, which is hard-coded |
| `window_height` | `int` | `640` | Second number in the Tk `geometry` string |
| `save_audio` | `bool` | `False` | Reserved opt-in switch for persisting recordings. **Not read anywhere in the code.** Recording-to-disk is deliberately unimplemented, so no default configuration can leak audio to the filesystem |
| `ai_mode` | `bool` | `False` | Selects an LLM-backed parser instead of `ExpressionParser`. Read by `app.build_parser`, which currently logs a warning and returns the deterministic parser regardless, and logged at startup by `app.main` |

Notes on values that are *not* configurable, by design:

- The capture format (`DEFAULT_SAMPLE_RATE = 16000`, `CHANNELS = 1`,
  `DTYPE = "float32"`) is fixed by what faster-whisper expects.
- `device="cpu"` and `compute_type="int8"` in `_ensure_model` are literals.
- `beam_size=1` in `model.transcribe` is a literal.
- The three audio thresholds (`SILENCE_PEAK_THRESHOLD`, `NORMALIZE_TARGET_PEAK`,
  `MAX_NORMALIZE_GAIN`) live next to the code that uses them.
- `_UI_POLL_MS = 30` and the 400 ms status hold in the UI are literals.
- Logging goes to `<project root>/logs/app.log` at `INFO`, set in `utils/logger.py`.

`SETTINGS` is mutated at runtime in exactly one production place
(`_on_auto_speak_toggle`) and is monkeypatched in tests (for example
`monkeypatch.setattr(SETTINGS, "tts_enabled", False)`), which is why the dataclass is
not frozen.

---

## 8. Test Design

The suite currently stands at **180 tests**, collected from seven files under
`tests/`. There is no `conftest.py`; fixtures are declared in the file that uses
them. `tests/__init__.py` is empty and exists so the directory is a package.

### 8.1 Organisation by file

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_calculator.py` | 27 | `CalculationEngine` and `format_result` |
| `tests/test_expression_parser.py` | 46 | `ExpressionParser`, plus parser-to-engine round trips |
| `tests/test_voice_input.py` | 46 | `Microphone`, `SpeechToText`, `FasterWhisperSTT`, the audio guards |
| `tests/test_text_to_speech.py` | 28 | `TextToSpeech`: queueing, worker, engine lifecycle, failure paths |
| `tests/test_pipeline_integration.py` | 21 | `CalculationPipeline` end to end, headless |
| `tests/test_gui_smoke.py` | 10 | `CalculatorWindow` construction and handlers |
| `tests/test_scaffold.py` | 2 | `Settings` defaults and logger file output |
| **Total** | **180** | |

`tests/test_calculator.py` - parametrised correctness (precedence, parentheses,
decimals, modulo, the `(25/100)*8500` percentage shape), division and modulo by
zero, a parametrised block of hostile inputs (`import os`, `__import__('os')`,
`open('file')`, `os.system('dir')`, `[1, 2, 3]`, `1 if True else 2`,
`(lambda: 1)()`), empty and malformed input, and `format_result` trimming.

`tests/test_expression_parser.py` - conversion tables for every supported phrase
form; a dedicated block for sentence periods versus decimal points; end-to-end
`to_expression` + `calculate` pairs asserting `Decimal` results; a block for dictated
digit runs; the `normalize_typed` contract (whitespace collapsed, `%` preserved,
`"1 1 3"` left alone); and `test_real_microphone_transcript_from_bug_report`, which
replays a real 23-operand utterance where Whisper split both `113` and `111` and
asserts the total is `Decimal("3737")`.

`tests/test_voice_input.py` - the ABC contract
(`SpeechToText.__abstractmethods__ == frozenset({"transcribe"})`, instantiation
raises `TypeError`), lazy model loading, generator iteration, every
`SpeechRecognitionError` path, `Microphone` failure modes with their `__cause__`
chains, the recording lifecycle, the block-copy requirement, `start()` idempotence,
the silence threshold boundary, and normalization behaviour.

`tests/test_text_to_speech.py` - inert disabled instances, sentence building,
missing and broken backends, worker threading and serialisation, non-blocking
`speak`, per-utterance engine construction, daemon status, and `shutdown`
idempotence.

`tests/test_pipeline_integration.py` - the real parser and the real evaluator wired
to a fake STT: eight spoken phrases through `from_audio` asserting
`recognized_text`, `expression`, `result_text` and `history_entry`; the audio
hand-off; each friendly error message by exact string; `ConversionError` carrying the
transcript; `from_audio` with `stt=None`; and the typed path including
`from_typed("10 % 3") == "1"` and `result` being a `Decimal`.

`tests/test_gui_smoke.py` - window construction and title, typed calculation with
history, typed division-by-zero and malicious input, a full voice toggle cycle,
transcript retention on a conversion failure, microphone failure, `Clear`,
`Clear History`, and auto-speak.

`tests/test_scaffold.py` - `SETTINGS` defaults and that `get_logger` actually writes
the message into `logs/app.log`.

### 8.2 Techniques

**Monkeypatching the optional backend module handles.** Every third-party dependency
is held in a module-level name that tests replace directly, so no import machinery
needs faking:

```python
monkeypatch.setattr(microphone_module, "_sd", FakeSoundDevice())
monkeypatch.setattr(microphone_module, "_np", FakeNumpy())
monkeypatch.setattr(stt_module, "_faster_whisper", fake)
monkeypatch.setattr(tts_module, "pyttsx3", backend)
```

Setting a handle to `None` simulates "package not installed", which is how the
missing-dependency branches are covered on a machine where the package *is*
installed. `test_modules_import_without_optional_dependencies` asserts the handles
exist at all, pinning the defensive-import contract itself.

**Fake engines.** `FakeSTT` subclasses the real `SpeechToText` ABC and returns canned
text, which simultaneously proves the swap seam works and keeps every parser and
evaluator assertion honest - the production classes are not mocked. `GibberishSTT`
returns `"please order me a pizza"` to drive the conversion-failure path.
`_FakeEngine` and `_FakeBackend` stand in for a `pyttsx3` engine and the module,
counting `init_calls`, `run_calls` and `stop_calls`.

**Fake audio backends.** `FakeNumpy` implements just `zeros`, `concatenate` and
`float32`; `FakeArray` records whether it came from `copy()` and what shape it was
reshaped to; `FakeStream` and `FakeSoundDevice` record the kwargs an `InputStream`
was opened with and can be configured to fail at open, start or close;
`FakePortAudioError` stands in for `sounddevice.PortAudioError` so
`_stream_error_types()` has something to discover. `make_fake_whisper(...)` builds a
`SimpleNamespace` module with a `WhisperModel` class plus `load_calls` and
`transcribe_calls` ledgers, and can be told to raise at load time or transcribe time.

**`ExplodingWhisper`.** A fake `faster_whisper` whose `WhisperModel` raises
`AssertionError("The model must not be loaded for this operation.")`:

```python
class ExplodingWhisper(SimpleNamespace):
    @staticmethod
    def WhisperModel(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("The model must not be loaded for this operation.")
```

It converts guard ordering from an implementation detail into a provable property. A
test that asserts only "an error was raised" would still pass if the empty-audio or
silence check had drifted below `_ensure_model()`; with `ExplodingWhisper` installed,
that drift fails loudly with a different exception type. It backs
`test_construction_does_not_load_a_model`,
`test_empty_audio_raises_friendly_error_without_loading_a_model`,
`test_empty_numpy_audio_raises_friendly_error` and
`test_silent_audio_reports_a_microphone_problem`. The parametrised
`test_silence_threshold_boundary` makes the same point from the other direction, with
a working fake and `assert fake.load_calls == []`.

**Injected fake speech engine for headless pipeline tests.** Because
`CalculationPipeline` takes its STT as a constructor argument, the entire voice path
can be exercised with `CalculationPipeline(CalculationEngine(), ExpressionParser(),
FakeSTT(spoken_text))` - no microphone, no model, no network, no display. This is
what makes the 21 integration tests fast and deterministic while still running the
production parser and evaluator.

**The Tk fixture that skips without a display.**

```python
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
```

`tk.Tk()` raises `tk.TclError` on a headless runner, which is converted into a skip
rather than a failure. `withdraw()` keeps the window off-screen, and the `finally`
runs `update()` before `destroy()` so pending `after` callbacks are flushed and each
test leaves a clean interpreter.

**Pumping the UI queue in tests.** GUI tests call a `_drain` helper that loops
`root.update()` until `_status_var` reaches `STATUS_DONE` or `STATUS_ERROR`, with a
3-second deadline. This drives the real `_pump_ui_queue` and `_post` machinery
instead of bypassing it, so the threading design is under test rather than
worked around.

**Deterministic thread synchronisation.** `_FakeEngine` releases a
`threading.Semaphore` on each `runAndWait()`, and `wait_for_utterances(count,
timeout)` acquires it that many times against a monotonic deadline - so the
assertions wait for real progress rather than sleeping a guessed interval. A
`threading.Event` gate lets a test park the worker *inside* the fake run loop and
then assert that two `speak()` calls returned in under 0.25s, which is how
non-blocking behaviour is proved rather than asserted by inspection.

**`pytest.importorskip` used narrowly.** Real `numpy` is required only for the
handful of assertions that depend on genuine dtype and shape semantics - that
`Microphone.stop()` returns a 1-D `float32` array of the right shape, that an empty
recording yields `size == 0`, and that quiet audio really is scaled. Everything else
runs against `FakeNumpy`, so the suite passes with numpy absent.

### 8.3 Two tests that had encoded bugs as requirements

Both were rewritten when the underlying defects were fixed. They are worth calling
out because in each case a passing test was actively protecting the bug.

**1. "The engine is initialized only once."** The original assertion locked in a
single `pyttsx3` engine reused for the lifetime of the `TextToSpeech` instance. That
is exactly the failure mode: once `runAndWait()` has drained an engine's SAPI5 run
loop, later `say()` calls on the same engine return immediately and produce no
sound, and because `pyttsx3.init()` returns a cached engine while one is still
referenced, holding the reference guarantees every utterance after the first is
silent. The observable behaviour was "the first result is spoken, nothing after it
is", with no error anywhere. The test is now
`test_engine_is_initialized_lazily_and_once_per_utterance`, which keeps the lazy
part and inverts the count:

```python
tts.speak("one")
tts.speak("two")
assert engine.wait_for_utterances(2)
# Still lazy (nothing before the first speak), but deliberately NOT "only
# once": reusing one engine makes every utterance after the first inaudible,
# so one engine is built per utterance.
assert backend.init_calls == 2
```

`test_each_utterance_builds_a_fresh_engine` was added alongside it, asserting three
`init()` calls for three results and recording the measured evidence (2.24s for the
first utterance, 0.09s for the second), and
`test_spent_engines_are_released_after_each_utterance` asserts `stop_calls == 2` so
the weak-cache release is pinned too.

**2. "Audio is passed to the model byte for byte."** The original assertion compared
the buffer handed to `model.transcribe` against the input by identity. That froze the
absence of pre-processing as a requirement, and real laptop microphones deliver peaks
around 0.03 - faint enough that Whisper transcribes them badly or not at all. Adding
peak normalization was the fix, and it necessarily changes the samples. The
assertion now checks the invariant that actually matters, sample count:

```python
# The audio is peak-normalized before recognition, so it is scaled rather than
# passed through byte-for-byte; sample count must be preserved.
assert len(call["audio"]) == len(audio)
```

`test_quiet_audio_is_amplified_before_recognition` asserts the positive behaviour -
0.032-peak audio arrives at the model near `NORMALIZE_TARGET_PEAK` - and
`test_healthy_audio_is_passed_through_unchanged` asserts a 0.96-peak buffer is *not*
touched, so normalization stays confined to quiet input.

A third, smaller adjustment came from the same round of fixes:
`test_model_is_loaded_lazily_and_only_once` used to feed an all-zero buffer. Once the
silence guard existed, an all-zero buffer never reaches the model, so the test now
uses `[0.3] * 16` with a comment explaining why.

---

## 9. Known Implementation Notes and Edge Cases

**The microphone callback must copy each block.** `sounddevice` reuses the same
underlying buffer for every invocation of the callback, so storing `indata` directly
would leave the frame list holding many aliases of one buffer - and the recording
would come out as the last block repeated N times. Hence
`self._frames.append(indata.copy())`. `test_callback_stores_copies_of_each_block`
feeds the *same* `FakeArray` twice and asserts every stored block reports
`is_copy` and is not the original object.

**`Microphone.start()` is idempotent.** The first statement is
`if self._recording: log; return`. A double-click on the toggle, or a duplicated
event, therefore cannot open a second PortAudio stream, and since `self._stream`
holds only one handle a second stream would have been unclosable - a genuine
resource leak. `test_start_twice_does_not_open_a_second_stream` asserts one stream
was created and that it closes cleanly.

The same defensiveness appears on the failure path: `_close_quietly(stream)` runs
when `stream.start()` raises, so a half-opened stream is not leaked, and the cleanup
swallows its own errors so it cannot mask the original cause.
`test_failed_stream_start_closes_the_stream` covers it. `stop()` is safe without a
preceding `start()`: it returns an empty `float32` array rather than `None`, so no
caller needs a null check.

**The empty-audio and silence guards run before any model load.** In
`FasterWhisperSTT.transcribe`, `_is_empty_audio` and the
`peak < SILENCE_PEAK_THRESHOLD` comparison both execute above the
`self._ensure_model()` call. On a cold first run, `_ensure_model` downloads roughly
150MB; paying that to discover the microphone was muted would be a poor trade. Both
guards cost one length read and one vectorised max. The ordering is enforced by
`ExplodingWhisper` (section 8.2), not just by reading order.

**Optional third-party imports are defensive throughout.** `sounddevice`, `numpy`,
`faster_whisper` and `pyttsx3` are each wrapped in a `try`/`except` at module level,
with the failure recorded in a companion `_*_IMPORT_ERROR` name and surfaced later as
a friendly, actionable message. Two details are not obvious:

- `sounddevice` is caught for `(ImportError, OSError)`, because a missing PortAudio
  shared library raises `OSError`, not `ImportError`.
- `pyttsx3` is caught for bare `Exception`, because a broken SAPI5/COM installation
  can fail at import time in ways that are neither.

The result is that every module in the project imports cleanly on a machine with none
of these packages installed, which is what lets 180 tests run in a bare environment.

**`numpy` is imported under `TYPE_CHECKING` where only annotations need it.**
`voice/speech_to_text.py` has

```python
if TYPE_CHECKING:  # pragma: no cover - import used for type checking only.
    import numpy as np
```

and nothing else - the module annotates `audio: np.ndarray` but never calls a numpy
function, so it must not require numpy at runtime. `voice/microphone.py` has *both*:
the `TYPE_CHECKING` import as `np` for the `stop() -> np.ndarray` annotation, and the
defensive runtime import as `_np` for the calls it genuinely makes (`zeros`,
`concatenate`, `float32`). The two names are deliberately distinct so a runtime call
against the annotation-only alias would fail immediately rather than subtly. Both
files rely on `from __future__ import annotations`, which defers annotation
evaluation and is what makes the pattern work at all.

**Typed `%` is modulo; spoken "percent" is percentage.** These are different
operations reaching the evaluator by different routes:

```
typed   "10 % 3"
          -> normalize_typed  -> "10 % 3"
          -> ast.parse        -> BinOp(Mod)
          -> _apply_binop     -> Decimal('1')

spoken  "25 percent of 8500"
          -> to_expression / _apply_percentage -> "(25/100)*8500"
          -> ast.parse        -> BinOp(Mult, BinOp(Div, 25, 100), 8500)
          -> _apply_binop     -> Decimal('2125')
```

The engine only ever sees `%` as `ast.Mod`; the percentage meaning is fully resolved
into division and multiplication by the parser before the engine is involved. Nothing
in the spoken path emits a literal `%`, and `normalize_typed` never rewrites one -
`test_normalize_typed_preserves_modulo` pins that. Consequences: a *typed*
`25 percent of 8500` is rejected (the word never becomes an operator on the typed
path), and a *spoken* "10 modulo 3" is not understood (there is no `modulo` entry in
either operator table). Both are current, intentional limits.

**Division by zero is guarded twice, and overflow is handled separately.**
`_apply_binop` catches the real division case explicitly by testing `right == 0`.
`calculate` then wraps the walk in two distinct handlers, because the two Decimal
failure classes mean different things:

```python
except DivisionByZero as exc:
    raise DivisionByZeroError("Cannot divide by zero.") from exc
except InvalidOperation as exc:
    raise InvalidExpressionError("Invalid mathematical expression.") from exc
```

followed by a finiteness check on the result:

```python
if not result.is_finite():
    raise InvalidExpressionError("Invalid mathematical expression.")
```

The overflow path is what motivates both. A float literal such as `1e400` exceeds
float range, so Python parses it to `inf`, and `Decimal(str(value))` turns that into
`Decimal("Infinity")`. From there `Decimal("Infinity") - Decimal("Infinity")` and
`Decimal("Infinity") * 0` are undefined and raise `decimal.InvalidOperation`, not
`DivisionByZero`. Verified behaviour:

```
"1e400"           -> InvalidExpressionError("Invalid mathematical expression.")
"1e400 + 1"       -> InvalidExpressionError("Invalid mathematical expression.")
"1e400 - 1e400"   -> InvalidExpressionError("Invalid mathematical expression.")
"1e400 * 0"       -> InvalidExpressionError("Invalid mathematical expression.")
"100 / 0"         -> DivisionByZeroError("Cannot divide by zero.")
"10 % 0"          -> DivisionByZeroError("Cannot divide by zero.")
```

Both corrections came out of writing this document. Previously
`except (DivisionByZero, InvalidOperation)` was a single clause, so
`"1e400 - 1e400"` reported "Cannot divide by zero." for an expression containing no
division, and a bare `"1e400"` reached `format_result`, which returned the string
`"Infinity"` and displayed a non-numeric word in the result label. These inputs are
unreachable from speech, since the parser never emits exponent notation, and require
deliberately pathological typed input - but a wrong error message is still a wrong
error message. `test_non_finite_results_are_rejected_not_reported_as_division` pins
all four cases.

**Decimal precision is the default context, 28 significant digits.** No context is
configured anywhere, so `100 / 3` returns
`Decimal("33.33333333333333333333333333")` and `format_result` prints all 28 digits -
there is no rounding for display. Very large integer products are rounded to 28
significant digits rather than kept exact. Both are acceptable for a calculator whose
inputs are spoken numbers.

**`_merge_dictated_digits` can misread a genuine pause.** The rule is deliberately
aggressive: any run of adjacent bare integers is concatenated. Verified behaviour:

```
"12, 60"          -> "1260"    (comma stripped in step 2, run merged in step 8)
"twelve, sixty"   -> "72"      (both are number words: one run, folded in step 3)
```

Neither input is a valid calculation, so the merge turns one error into another and
the payoff - recovering real Whisper digit-splitting - is worth it. Note the two
paths differ: `_strip_filler` replaces `,` with a space, which does not prevent
either the digit merge or the number-word fold, so `"twelve, sixty"` becomes a single
folded `72` rather than a concatenation. This is also why the merge is confined to
the spoken path.

**`_fold_number_words` has no "and" and no "point".** `"one hundred and five"` folds
to `"100 and 5"` - the `and` breaks the run, and `and` is not an operator - which the
engine then rejects. `"twelve point five"` folds to `"12 point 5"` for the same
reason. Speaking digits (`"twelve point five"` as `"12.5"`, which Whisper usually
produces) works fine; spelling the decimal out in words does not.

**`_voice_worker` uses a bare `assert`.** `assert self._mic is not None` narrows the
type for the reader and the type checker, but it is stripped under `python -O`. The
statement is unreachable in practice, because `_stop_listening_and_process` can only
run when `_is_listening` is `True`, which only `_start_listening` sets, and that
method assigns `_mic` before doing so.

**`CalculationPipeline.from_audio`'s docstring names the wrong exception.** It
documents `SpeechRecognitionError: If no engine is configured`, but the code raises
`ConversionError(CONVERSION_ERROR_MESSAGE)` in that case - which is an
`InvalidExpressionError`, not a `SpeechRecognitionError`. The behaviour is
intentional and is pinned by `test_pipeline_without_stt_rejects_audio`, which expects
`InvalidExpressionError`; only the docstring is stale. Both classes are caught by the
same `except` clause in `_voice_worker`, so the user-visible result is unaffected.

**The generic microphone error message is duplicated as a literal.**
`CalculatorWindow._start_listening`'s broad `except Exception` handler passes the
string `"Microphone not available. Please check your microphone."` directly rather
than importing `MIC_UNAVAILABLE_MESSAGE`. The two are currently identical - and
`test_microphone_error_exists_and_is_an_exception` pins the constant's value against
its own copy of the literal - but they could drift independently.

**`_typed_worker` discards the exception message for invalid expressions.** It posts
the literal `"Invalid mathematical expression."` rather than `str(exc)`. Since
`ConversionError` is an `InvalidExpressionError`, this branch would also swallow a
conversion message - but the typed path never produces one, because `from_typed` does
not call `to_expression`.

**The 400 ms "Speaking..." hold is cosmetic and not synchronised.** Both
`_on_speak_result` and `_render_result` schedule `root.after(400, ...)` to move the
status to `STATUS_DONE`. Real synthesis takes as long as it takes on `tts-worker`, so
for a long result the status reads "Done" while speech is still playing. This is a
deliberate simplification: the alternative is a completion callback from the worker
back through the UI queue, for a status label.

**`SETTINGS.save_audio` is read nowhere.** The field exists as a documented future
opt-in, and recording-to-disk is intentionally unimplemented so that no
configuration value can cause audio to be persisted. Raw samples are also never
logged - `logs/app.log` gets durations, peak levels, gains and transcribed text
only.

**`check_microphone.py` duplicates one threshold by hand.** Its
`SILENCE_PEAK_THRESHOLD = 0.01` is a copy of the value in
`voice/speech_to_text.py`, with a source comment saying so, so the diagnostic's
verdict matches the app's. Its `QUIET_PEAK_THRESHOLD = 0.05` has no counterpart in
the application - the app amplifies quiet audio instead of warning about it.
