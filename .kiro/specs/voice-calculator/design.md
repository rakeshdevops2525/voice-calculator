# Design Document - AI Voice Calculator Desktop Application

## Overview

The application converts spoken or typed natural-language math into a safely evaluated
result, displayed in a Tkinter GUI and optionally spoken back via offline TTS. The design
keeps five concerns strictly separated so each can be developed, tested, and swapped
independently: GUI, voice capture, speech-to-text, expression parsing, and calculation.

## Architecture

```
voice_calculator/
├── app.py                      # entry point: wires config, logger, UI
├── requirements.txt
├── README.md
├── .gitignore
├── config/
│   └── settings.py             # centralized Settings dataclass + defaults
├── ui/
│   ├── __init__.py
│   └── calculator_window.py    # Tkinter GUI, threading glue, status, history
├── voice/
│   ├── __init__.py
│   ├── microphone.py           # sounddevice toggle recorder -> float32 buffer
│   ├── speech_to_text.py       # SpeechToText interface + FasterWhisperSTT
│   └── text_to_speech.py       # TextToSpeech wrapper over pyttsx3 (threaded)
├── calculator/
│   ├── __init__.py
│   ├── expression_parser.py    # NL words + word-numbers -> math expression str
│   ├── calculator_engine.py    # CalculationEngine: safe AST eval on Decimal
│   └── pipeline.py             # CalculationPipeline: composes STT + parser + engine
├── utils/
│   ├── __init__.py
│   └── logger.py               # logging setup -> logs/app.log
└── tests/
    ├── __init__.py
    ├── test_calculator.py
    └── test_expression_parser.py
```

### Data Flow (AI Mode OFF, the default)

```
Voice → Microphone → SpeechToText → ExpressionParser.to_expression → CalculationEngine.calculate → GUI + TTS
Typed → ExpressionParser.normalize_typed → CalculationEngine.calculate → GUI + TTS
```

### Threading Model

Tkinter's mainloop is single-threaded and not thread-safe. Every long-running operation
(recording, transcription, calculation of a full pipeline run, speech synthesis) runs on a
`threading.Thread`. No worker thread ever touches a Tkinter widget directly.

**Marshalling decision (revised during implementation):** calling `root.after(...)` from a
worker thread is itself unsafe — it registers a Tcl command on the interpreter and raises
`RuntimeError: main thread is not in main loop` when the main thread is not currently inside
`mainloop()`. This was observed in practice, not theorized. Workers therefore push closures onto
a `queue.Queue`, and the **main thread** drains that queue from a recurring `after(30ms)`
callback it schedules for itself (`CalculatorWindow._pump_ui_queue`). Only the main thread ever
calls `after` or touches a widget.

```mermaid
sequenceDiagram
    participant UI as Tkinter (main thread)
    participant W as Worker thread
    UI->>W: Start Listening (toggle on)
    W->>W: Microphone.start() / record until Stop
    UI->>W: Stop Listening (toggle off)
    W->>W: Microphone.stop() -> audio buffer
    W->>W: STT.transcribe(audio) -> text
    W->>W: Parser.to_expression(text) -> expression
    W->>W: Engine.calculate(expression) -> Decimal result
    W-->>UI: root.after(...) -> update You Said / Expression / Result / History / status
    W->>W: TTS.speak_result(result) if auto-speak enabled
```

## Components and Interfaces

### `config/settings.py`
A single `Settings` dataclass instance (module-level singleton `SETTINGS`) holding:
`whisper_model: str = "base"`, `language: str = "en"`, `mic_device: int | None = None`,
`tts_enabled: bool = True`, `auto_speak: bool = False`, `window_width/height`, `save_audio:
bool = False`, `ai_mode: bool = False`. Centralizing config here means every other module
imports `SETTINGS` instead of hardcoding values, and the module can later gain
`Hindi`/`Hinglish` language presets without touching call sites.

### `utils/logger.py`
`get_logger(name: str) -> logging.Logger` configures a rotating/simple file handler writing
to `logs/app.log` (directory created if missing) plus a console handler. Called once at
startup and by any module needing a logger. Audio bytes are never passed to the logger.

### `calculator/calculator_engine.py`
```python
class CalculationError(Exception): ...
class InvalidExpressionError(CalculationError): ...
class DivisionByZeroError(CalculationError): ...

class CalculationEngine:
    def calculate(self, expression: str) -> Decimal: ...

def format_result(value: Decimal) -> str: ...
```
`calculate` parses `expression` with `ast.parse(expression, mode="eval")`, then recursively
walks the tree, accepting only `Expression`, `BinOp` (`Add`, `Sub`, `Mult`, `Div`, `Mod`),
`UnaryOp` (`USub`, `UAdd`), and `Constant` (`int`/`float`) nodes. Every constant is converted
to `Decimal(str(value))` (never `Decimal(float)`, to avoid binary-float artifacts). Any other
node type (`Call`, `Name`, `Attribute`, `Import`, `Subscript`, etc.) raises
`InvalidExpressionError`. Division/modulo by zero raises `DivisionByZeroError` before Python's
own `DecimalException` would surface. `format_result` uses `Decimal.normalize()` plus a
fallback to strip trailing zeros so `208.00` displays as `208` and `21.0` as `21`.

### `calculator/expression_parser.py`
```python
class ExpressionParser:
    def to_expression(self, text: str) -> str: ...       # voice / NL path
    def normalize_typed(self, text: str) -> str: ...      # typed path (light pass-through)
```
Pipeline inside `to_expression`:
1. Lowercase, collapse whitespace.
2. Replace bracket phrases (`"open bracket"`, `"open parenthesis"` → `(`; close variants → `)`).
3. Word-number pass: tokenize and fold spoken number words (`"one hundred twenty five"` →
   `"125"`) using a small units/tens/scales table; digit tokens pass through untouched.
4. Percentage pass: regex `"(N) percent(age)? of (M)"` → `((N)/100)*(M)`; a trailing lone
   `percent`/`percentage` after a number → `(N)/100`.
5. Phrase-to-operator pass, longest-phrase-first ordering to avoid partial matches:
   `"multiplied by"`, `"divided by"`, `"added to"`, `"subtracted from"` before single words
   `"times"`, `"multiply"`, `"divide"`, `"over"`, `"plus"`, `"add"`, `"minus"`, `"subtract"`.
   Special forms `"subtract A from B"` → `B - A` and `"add A and B"` → `A + B` are handled via
   targeted regex before the generic operator substitution runs.
6. Collapse to a clean `number operator number ...` string with single spaces; leftover
   unrecognized words make the result fail validation downstream (surfacing
   `InvalidExpressionError`/"I couldn't convert that into a valid calculation.").

`normalize_typed` just strips/collapses whitespace since typed input is assumed to already be
a valid expression (digits, operators, parentheses); it still passes through the same
`CalculationEngine`.

### `voice/microphone.py`
```python
class MicrophoneError(Exception): ...

class Microphone:
    def start(self) -> None: ...
    def stop(self) -> np.ndarray: ...
```
Uses `sounddevice.InputStream(samplerate=16000, channels=1, dtype="float32",
device=SETTINGS.mic_device, callback=...)`. The callback appends incoming frames to an
in-memory list; `stop()` closes the stream and returns `np.concatenate(frames)`. Any
`sounddevice.PortAudioError` or missing-device condition is caught and re-raised as
`MicrophoneError("Microphone not available. Please check your microphone.")`.

### `voice/speech_to_text.py`
```python
class SpeechRecognitionError(Exception): ...

class SpeechToText(ABC):
    @abstractmethod
    def transcribe(self, audio: np.ndarray) -> str: ...

class FasterWhisperSTT(SpeechToText):
    def __init__(self, model_size: str, language: str): ...
    def transcribe(self, audio: np.ndarray) -> str: ...
```
`FasterWhisperSTT` lazy-loads `faster_whisper.WhisperModel(model_size, device="cpu",
compute_type="int8")` on first `transcribe` call (logs a one-time "first run may download the
model" note), catching load failures into a `SpeechRecognitionError` with setup guidance
(pointing at the README troubleshooting section). Empty/whitespace-only transcription raises
`SpeechRecognitionError("Sorry, I couldn't understand the calculation. Please try again.")`.
The abstract base is the seam that lets a different STT engine (or a future AI-based one) be
substituted without touching the GUI or calculator.

### `voice/text_to_speech.py`
```python
class TextToSpeech:
    def __init__(self, enabled: bool = True): ...
    def speak_result(self, result_text: str) -> None: ...
    def speak_error(self, message: str) -> None: ...
    def speak(self, text: str) -> None: ...
```
Wraps `pyttsx3.init()`; if init fails (no SAPI5 voices, driver error), logs and disables
itself permanently (`speak` becomes a no-op) so the rest of the app is unaffected. `speak`
runs the actual `engine.say(text); engine.runAndWait()` call inside a dedicated worker thread
so it never blocks the caller (GUI thread or pipeline worker thread).

### `calculator/pipeline.py`
```python
@dataclass(frozen=True)
class PipelineResult:
    recognized_text: str
    expression: str
    result: Decimal
    result_text: str
    @property
    def history_entry(self) -> str: ...

class CalculationPipeline:
    def from_audio(self, audio) -> PipelineResult: ...
    def from_speech_text(self, recognized_text: str) -> PipelineResult: ...
    def from_typed(self, typed_text: str) -> PipelineResult: ...
```
**Added during implementation** to hold the orchestration that would otherwise live inside the
Tkinter window. Extracting it means the entire voice path can be tested headlessly by injecting a
fake `SpeechToText` — no display, microphone, or model required — and leaves `CalculatorWindow`
as a thin renderer. `from_speech_text` also translates an evaluator-level
`InvalidExpressionError` into the spec's distinct "I couldn't convert that into a valid
calculation." wording, keeping "we heard you but couldn't build maths from it" separate from a
malformed typed expression ("Invalid mathematical expression.").

### `ui/calculator_window.py`
```python
class CalculatorWindow:
    def __init__(self, root: tk.Tk, engine, parser, tts, mic_factory, stt_factory): ...
```
Owns all widgets: status label, Start/Stop Listening toggle button, "You Said" / "Expression"
/ "Result" read-only text fields, "Speak Result" / "Clear" buttons, "Auto-speak result"
checkbox (bound to `SETTINGS.auto_speak`), a typed-expression `Entry` + "Calculate" button, and
a scrollable `Listbox`/`Text` for History. Dependencies (`engine`, `parser`, `tts`, and
factories for `Microphone`/`SpeechToText` so they can be constructed lazily/mocked) are
injected rather than hardcoded, which keeps the window testable and keeps the AI-mode seam
(Requirement 21) at the injection point rather than baked into the widget code.

Status transitions are driven by pipeline stage callbacks (`_set_status("Listening...")` etc.),
never by fixed timers, satisfying Requirement 14.

## Error Handling Strategy

All domain errors (`MicrophoneError`, `SpeechRecognitionError`, `InvalidExpressionError`,
`DivisionByZeroError`) are caught at the boundary between worker threads and the GUI (inside
the `root.after`-scheduled callback), mapped to the exact friendly strings from
`requirements.md` Requirement 10, logged via `utils/logger.py`, and never allowed to propagate
uncaught out of a thread (which would otherwise be silently swallowed by Python and leave the
UI stuck in a non-Ready state).

## Decimal Precision Strategy

Every numeric literal encountered during AST evaluation is converted via `Decimal(str(node.value))`
rather than `Decimal(node.value)`, because `Decimal(0.1)` reproduces binary float error while
`Decimal("0.1")` is exact. All arithmetic thereafter stays in `Decimal`. Final display uses
`format_result`, which calls `.normalize()` and reformats to avoid scientific notation for
typical calculator-sized numbers, then strips a trailing `.0` if present.

## Percentage Semantics

- Spoken: `"X percent of Y"` → `(X/100)*Y` (matches Requirement 3.5 and the 25%-of-8500 example).
- Spoken trailing percent with no "of": `"N percent"` → `N/100`.
- Typed: a bare `%` between two operands is passed straight to the AST evaluator as Python's
  modulo operator (`Mod` node), per Requirement 2.3. These two behaviors coexist because they
  arrive through different code paths (`to_expression` regex vs. direct `normalize_typed`
  pass-through into the AST evaluator).

## AI Mode Extension Seam

`SETTINGS.ai_mode` (default `False`) is read once at pipeline-construction time in `app.py`
to select which parser implementation is handed to `CalculatorWindow`: the default
`ExpressionParser` (local, deterministic) or — in the future — an `AINaturalLanguageParser`
implementing the same `to_expression(text: str) -> str` method signature. No UI or
`CalculationEngine` code needs to change to add this later. An optional OpenAI-backed
implementation, if ever added, would live in its own module (e.g. `calculator/ai_parser.py`),
require an explicit API key setting, stay disabled unless `ai_mode=True` and a key is
configured, and never be imported/instantiated in the default offline path.

## Testing Strategy

- `tests/test_calculator.py`: exercises `CalculationEngine.calculate` directly with the
  required arithmetic, precedence, decimal, division-by-zero, and malicious-input cases from
  Requirement 19 — no GUI, no audio, no network.
- `tests/test_expression_parser.py`: exercises `ExpressionParser.to_expression` with the
  required NL-to-expression conversions.
- Both suites run under `pytest` with zero external dependencies (no mic, no model download),
  keeping CI/offline development friction-free.
- GUI and voice-pipeline integration are verified manually per the task list's "Demo" steps,
  plus a headless pipeline test in Task 7 that injects a fake `SpeechToText` to validate wiring
  without real audio hardware.
