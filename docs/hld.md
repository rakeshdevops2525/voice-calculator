# High Level Design - AI Voice Calculator

## 1. Introduction

### Purpose

This document describes the module-level design of the AI Voice Calculator: what each
module is responsible for, how the modules collaborate, which design decisions were made
and why, and how the non-functional requirements are met.

It sits between the two companion documents and deliberately avoids duplicating them:

- `docs/system-architecture.md` covers system boundaries, layering, and the runtime view.
- `docs/lld.md` covers class, method, and algorithm detail.
- This document covers responsibilities, collaboration, rationale, and trade-offs.

### The system

The AI Voice Calculator is a Python desktop application. The user speaks a calculation
("twelve plus sixty plus forty seven plus eighty nine") or types an expression, and the
application transcribes the speech locally, converts the words into a mathematical
expression, evaluates it safely, displays the result in a Tkinter window, and optionally
speaks it back. Speech recognition, calculation, and speech output all run on the local
machine; no API key and no network call is needed once the speech model has been
downloaded once.

### Intended readers

Developers extending or maintaining the application, reviewers assessing the design
against `.kiro/specs/voice-calculator/requirements.md`, and testers who need to know
which seams can be exercised without audio hardware.

---

## 2. Design Overview

The core idea is a five-stage pipeline with a strict boundary at every stage:

| Stage | Owner | Input | Output |
| --- | --- | --- | --- |
| 1. Capture | `voice/microphone.py` | microphone stream | 16 kHz mono `float32` buffer |
| 2. Transcribe | `voice/speech_to_text.py` | audio buffer | recognized text |
| 3. Parse | `calculator/expression_parser.py` | recognized text | expression string |
| 4. Evaluate | `calculator/calculator_engine.py` | expression string | `Decimal` |
| 5. Present / speak | `ui/calculator_window.py`, `voice/text_to_speech.py` | `PipelineResult` | rendered fields, history line, spoken sentence |

Each stage communicates with the next through a plain data shape (a numpy array, a
string, a `Decimal`) rather than through a shared object graph. Three properties follow
from that:

- **Independently testable.** Stages 3 and 4 are pure functions of their input, so the
  arithmetic and parsing suites need no display, microphone, or model. Stage 2 is behind
  an abstract base class, so a fake engine can stand in for faster-whisper and the whole
  voice path runs headlessly (`tests/test_pipeline_integration.py`).
- **Independently replaceable.** Swapping the recognition engine, the parser, or the
  speech output touches exactly one module plus the composition root.
- **Independently failing.** Each stage raises its own exception type, which lets the GUI
  map a failure to a specific, actionable message instead of a generic one.

Stages 1-4 are orchestrated by `CalculationPipeline`, which is deliberately not part of
the GUI. `CalculatorWindow` is a thin renderer: it toggles recording, hands the audio
buffer to the pipeline, and displays whatever comes back.

```mermaid
graph TD
    subgraph Composition
        APP["app.py<br/>composition root"]
    end
    subgraph Presentation
        WIN["ui/calculator_window.py<br/>CalculatorWindow"]
    end
    subgraph Orchestration
        PIPE["calculator/pipeline.py<br/>CalculationPipeline, PipelineResult"]
    end
    subgraph VoiceIO
        MIC["voice/microphone.py<br/>Microphone"]
        STT["voice/speech_to_text.py<br/>SpeechToText, FasterWhisperSTT"]
        TTS["voice/text_to_speech.py<br/>TextToSpeech"]
    end
    subgraph Domain
        PARSER["calculator/expression_parser.py<br/>ExpressionParser"]
        ENGINE["calculator/calculator_engine.py<br/>CalculationEngine"]
    end
    subgraph CrossCutting
        CFG["config/settings.py<br/>SETTINGS"]
        LOG["utils/logger.py<br/>get_logger"]
    end

    APP --> WIN
    APP --> ENGINE
    APP --> PARSER
    APP --> TTS
    WIN --> MIC
    WIN --> PIPE
    WIN --> TTS
    PIPE --> STT
    PIPE --> PARSER
    PIPE --> ENGINE
    CFG -.-> APP
    CFG -.-> WIN
    CFG -.-> MIC
    CFG -.-> TTS
    LOG -.-> PIPE
    LOG -.-> ENGINE
    LOG -.-> MIC
    LOG -.-> STT
    LOG -.-> TTS
```

Solid arrows are construction or invocation. Dotted arrows are cross-cutting imports.
Note the direction of every arrow into the domain modules: nothing in `calculator/`
imports anything from `ui/` or `voice/` except the `SpeechToText` abstract type, so the
calculation core has no knowledge of how it is being driven.

---

## 3. Module Decomposition

### 3.1 `config/settings.py`

**Responsibility.** Hold every tunable value in one place so no other module hardcodes a
model size, language code, device index, or window dimension.

**Key public interface.**

```python
@dataclass
class Settings:
    whisper_model: str = "base"
    language: str = "en"
    mic_device: int | None = None
    tts_enabled: bool = True
    auto_speak: bool = False
    window_width: int = 560
    window_height: int = 640
    save_audio: bool = False
    ai_mode: bool = False

SETTINGS = Settings()   # shared module-level instance
```

**Collaborators.** Imported by `app.py`, `ui/calculator_window.py`,
`voice/microphone.py`, and `voice/text_to_speech.py`. It imports nothing from the
application, which keeps it a leaf of the dependency graph.

**Why it is separate.** A mutable dataclass instance is the cheapest form of
configuration that still supports runtime change: the "Speak result automatically"
checkbox writes back to `SETTINGS.auto_speak`. Being a leaf module means it can be
imported from anywhere without creating a cycle, and adding a language preset later
changes one file.

### 3.2 `utils/logger.py`

**Responsibility.** Configure logging exactly once, then hand out module-scoped loggers.

**Key public interface.**

```python
def get_logger(name: str) -> logging.Logger
```

**Behaviour.** The first call creates `logs/` if missing and attaches two handlers to the
root logger at INFO level: a `FileHandler` on `logs/app.log` (UTF-8) and a
`StreamHandler` for the console, both using the same
`%(asctime)s [%(levelname)s] %(name)s: %(message)s` format. It then raises the threshold
to WARNING for a fixed list of noisy third-party loggers: `comtypes`, `huggingface_hub`,
`httpx`, `httpcore`, `hf_xet`, `urllib3`, `filelock`, and `faster_whisper`. A module-level
`_configured` flag makes repeat calls idempotent.

**Collaborators.** Every module except `config/settings.py`.

**Why it is separate.** Two concrete problems: `comtypes` regenerates its COM type cache
on first pyttsx3 use and `huggingface_hub` narrates the model download, both at INFO.
Without central suppression the application's own log lines are unreadable on exactly
the runs where they matter most. Centralising also enforces the privacy rule in one
place: only status text, transcripts, and error causes are logged, never audio samples.

### 3.3 `calculator/calculator_engine.py`

**Responsibility.** Evaluate an arithmetic expression string safely and exactly, and
format a result for display.

**Key public interface.**

```python
class CalculationError(Exception)
class InvalidExpressionError(CalculationError)
class DivisionByZeroError(CalculationError)

class CalculationEngine:
    def calculate(self, expression: str) -> Decimal

def format_result(value: Decimal) -> str
```

**Behaviour.** `calculate` parses with `ast.parse(expression, mode="eval")` and walks the
tree with an explicit whitelist: `Constant` (int or float, `bool` rejected), `BinOp` over
`Add`, `Sub`, `Mult`, `Div`, `Mod`, and `UnaryOp` over `UAdd`, `USub`. Every other node
type raises `InvalidExpressionError`. Division and modulo check for a zero right operand
before dividing, and `decimal.DivisionByZero` is also translated to
`DivisionByZeroError`. `decimal.InvalidOperation` and a non-finite result are instead
reported as `InvalidExpressionError`, since an overflow such as `1e400 - 1e400` is not a
division problem. `format_result` normalizes, formats with `"f"` to
avoid scientific notation, strips trailing zeros and a trailing point, and returns `"0"`
rather than an empty string.

**Collaborators.** `CalculationPipeline` calls it; `app.py` constructs it;
`CalculatorWindow` imports its exception types for the typed path. It knows nothing about
speech, the GUI, or configuration.

**Why it is separate.** This is the module where a security mistake would be
unrecoverable, so it has the narrowest possible interface: one string in, one `Decimal`
out, no I/O, no state. That also makes it exhaustively testable in isolation, including
the malicious-input cases.

### 3.4 `calculator/expression_parser.py`

**Responsibility.** Convert natural language into an expression string, and normalize
typed input.

**Key public interface.**

```python
class ExpressionParser:
    def to_expression(self, text: str) -> str
    def normalize_typed(self, text: str) -> str
```

**Behaviour.** `to_expression` runs an ordered sequence of text transformations:
lowercase and collapse whitespace, strip conversational filler and sentence punctuation
(keeping decimal points), fold spoken number words into digits, substitute bracket
phrases, rewrite percentage phrases, handle the reordering forms
(`subtract A from B` becomes `B - A`, `add A and B` becomes `A + B`), substitute the
remaining operator phrases longest-first, merge digit runs, and tidy spacing.
`normalize_typed` only collapses whitespace.

**Collaborators.** Called by `CalculationPipeline` only. Constructed in `app.py` through
`build_parser()`.

**Why it is separate.** Natural-language handling is the part of the system most likely
to change, because it is driven by what real speech recognition actually emits rather
than by a specification. Isolating it behind two string-to-string methods means the AI
mode seam (Requirement 21) is a straight substitution, and the messy regex work never
leaks into the evaluator, which must stay auditable.

### 3.5 `calculator/pipeline.py`

**Responsibility.** Compose recognition, parsing, and evaluation into one call, and
package the outcome.

**Key public interface.**

```python
CONVERSION_ERROR_MESSAGE = "I couldn't convert that into a valid calculation."

class ConversionError(InvalidExpressionError):
    def __init__(self, message: str, recognized_text: str = "", expression: str = "") -> None

@dataclass(frozen=True)
class PipelineResult:
    recognized_text: str
    expression: str
    result: Decimal
    result_text: str
    @property
    def history_entry(self) -> str

class CalculationPipeline:
    def __init__(self, engine: CalculationEngine, parser: ExpressionParser,
                 stt: SpeechToText | None = None) -> None
    def from_audio(self, audio: Any) -> PipelineResult
    def from_speech_text(self, recognized_text: str) -> PipelineResult
    def from_typed(self, typed_text: str) -> PipelineResult
```

**Behaviour.** `from_audio` transcribes then delegates to `from_speech_text`; when no
engine was injected it raises `ConversionError` rather than attempting recognition.
`from_speech_text` parses, raises `ConversionError` carrying the transcript if the
expression comes out empty, and re-raises an evaluator-level `InvalidExpressionError` as
`ConversionError` carrying both the transcript and the attempted expression.
`from_typed` normalizes and evaluates, letting the engine's exceptions propagate
unchanged so the typed path keeps the stricter "Invalid mathematical expression." wording.

**Collaborators.** `CalculationEngine`, `ExpressionParser`, `SpeechToText` (the abstract
type, never a concrete engine). Constructed lazily by `CalculatorWindow`.

**Why it is separate.** See decision 4.3. In short, this is the orchestration that would
otherwise sit inside a Tkinter callback, where it could not be tested.

### 3.6 `voice/microphone.py`

**Responsibility.** Record audio between an explicit start and stop, and return one
contiguous buffer.

**Key public interface.**

```python
MIC_UNAVAILABLE_MESSAGE = "Microphone not available. Please check your microphone."
DEFAULT_SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "float32"

class MicrophoneError(Exception)

class Microphone:
    def __init__(self, device: int | None = None, samplerate: int = DEFAULT_SAMPLE_RATE) -> None
    @property
    def is_recording(self) -> bool
    def start(self) -> None
    def stop(self) -> np.ndarray
```

**Behaviour.** `start` opens a `sounddevice.InputStream` whose callback copies each
incoming block into an in-memory list under a lock; it is idempotent, so a second call
while recording logs a warning and returns without opening a second stream. `stop` closes
the stream and returns the concatenated, flattened `float32` array, or a zero-length
array when nothing was captured, so callers never handle `None`. `sounddevice` and
`numpy` are imported defensively, and every failure mode - package missing, PortAudio
library missing, unknown device index, stream error - surfaces as `MicrophoneError` with
the same message.

**Collaborators.** `SETTINGS` for the default device index; constructed by
`CalculatorWindow` through `mic_factory`. It has no dependency on recognition.

**Why it is separate.** Keeping capture ignorant of recognition means the recorder can be
replaced or reused without touching the model code, and the single shared error message
reflects a deliberate choice: the user's remedy for all three failure modes is the same,
so distinguishing them in the UI would add noise without adding value. Deliberately
absent: any code that writes audio to disk, so the default cannot leak recordings.

### 3.7 `voice/speech_to_text.py`

**Responsibility.** Turn an audio buffer into text, behind a substitutable interface.

**Key public interface.**

```python
UNRECOGNIZED_SPEECH_MESSAGE = "Sorry, I couldn't understand the calculation. Please try again."
SILENT_AUDIO_MESSAGE  = "No sound was detected from the microphone. ..."
MODEL_LOAD_ERROR_MESSAGE = "Speech recognition model could not be loaded. ..."
SILENCE_PEAK_THRESHOLD = 0.01
NORMALIZE_TARGET_PEAK  = 0.95
MAX_NORMALIZE_GAIN     = 30.0

class SpeechRecognitionError(Exception)

class SpeechToText(abc.ABC):
    @abc.abstractmethod
    def transcribe(self, audio: np.ndarray) -> str

class FasterWhisperSTT(SpeechToText):
    def __init__(self, model_size: str = "base", language: str = "en") -> None
    def transcribe(self, audio: np.ndarray) -> str
```

**Behaviour.** `transcribe` rejects empty input before touching the model, measures
duration and peak amplitude, raises `SpeechRecognitionError(SILENT_AUDIO_MESSAGE)` when
the peak is below the silence threshold, peak-normalizes a quiet buffer under a capped
gain, then loads the model on first use (`WhisperModel(size, device="cpu",
compute_type="int8")`) and iterates the returned segment generator. Empty output and any
backend exception both become `SpeechRecognitionError`.

**Collaborators.** Used by `CalculationPipeline` through the abstract base class only.
`CalculatorWindow` constructs `FasterWhisperSTT` through `stt_factory`.

**Why it is separate.** The one-method abstract base class is the extension seam required
by Requirement 16.4, and it is what makes the headless integration tests possible. The
audio-quality logic lives here rather than in `Microphone` because it exists to serve
recognition quality, not capture correctness.

### 3.8 `voice/text_to_speech.py`

**Responsibility.** Speak short strings aloud without blocking the caller and without
ever being able to crash the application.

**Key public interface.**

```python
class TextToSpeech:
    def __init__(self, enabled: bool = True) -> None
    @property
    def is_available(self) -> bool
    def speak(self, text: str) -> None
    def speak_result(self, result_text: str) -> None
    def speak_error(self, message: str) -> None
    def shutdown(self, timeout: float = 2.0) -> None
```

**Behaviour.** `speak` validates and enqueues on a `queue.Queue`, then returns
immediately. A single long-lived daemon thread named `tts-worker` pops items and
synthesizes one utterance at a time, building a fresh pyttsx3 engine per utterance and
disposing of it afterwards. `speak_result` wraps the value as `"The answer is {result}."`.
`shutdown` posts a sentinel and joins the worker with a timeout. Any import failure,
driver failure, or `init()` returning nothing permanently disables the instance through
`_disable`, which logs the reason and makes every later `speak*` call a no-op. No method
raises.

**Collaborators.** `SETTINGS.tts_enabled` gates availability. Constructed in `app.py` and
injected into `CalculatorWindow`; `app.py` also calls `shutdown` on window close.

**Why it is separate.** Serialising synthesis through one queue solves two pyttsx3
problems at once: `runAndWait()` blocks its calling thread, and re-entering it raises
`RuntimeError: run loop already started`. Making the module fail soft rather than raise
reflects a product decision - speech is a convenience, so its absence must degrade the
experience, not end it.

### 3.9 `ui/calculator_window.py`

**Responsibility.** Own every widget, own the thread boundary, and render pipeline
results and errors.

**Key public interface.**

```python
STATUS_READY = "Ready"
STATUS_LISTENING = "Listening..."
STATUS_PROCESSING = "Processing speech..."
STATUS_CALCULATING = "Calculating..."
STATUS_SPEAKING = "Speaking..."
STATUS_DONE = "Done"
STATUS_ERROR = "Error"

class CalculatorWindow:
    def __init__(self, root: tk.Tk,
                 engine: CalculationEngine | None = None,
                 parser: ExpressionParser | None = None,
                 tts: TextToSpeech | None = None,
                 mic_factory: Callable[[], Microphone] | None = None,
                 stt_factory: Callable[[], SpeechToText] | None = None) -> None
    def close(self) -> None
```

**Behaviour.** Builds the status label, the listen toggle, read-only "You Said" and
"Expression" fields, the large result label, Speak Result / Clear buttons, the auto-speak
checkbox, the typed entry with its Calculate button, and the scrollable history text with
its own Clear History button. Long work runs on short-lived daemon threads named
`voice-pipeline` and `typed-calc`. Workers never touch a widget: they call `_post`, which
puts a closure on a `queue.Queue`, and the main thread drains that queue from a recurring
30 ms `after` callback (`_pump_ui_queue`) that it schedules for itself. A `tk.TclError`
during a queued update means the window has gone, so the pump stops rather than looping
on a dead interpreter.

**Collaborators.** Everything: the pipeline, the microphone and STT factories, TTS,
`SETTINGS`, and the exception types it maps to messages.

**Why it is separate.** All Tkinter-specific and thread-marshalling concerns are confined
here, which is what allows the rest of the application to be tested without a display.
The window holds no calculation logic of its own.

### 3.10 `app.py`

**Responsibility.** The composition root: the single place where concrete
implementations are chosen and wired together.

**Key public interface.**

```python
def build_parser() -> ExpressionParser
def main() -> None
```

**Behaviour.** Logs the effective configuration, creates the Tk root (converting a
`tk.TclError` into a `SystemExit` with a readable message when no display is available),
constructs `TextToSpeech`, `CalculationEngine`, and the parser, injects them into
`CalculatorWindow`, registers a `WM_DELETE_WINDOW` handler that stops the UI pump, shuts
down TTS, and destroys the root, then enters `mainloop`. Unexpected top-level exceptions
are logged and shown in a message box before being re-raised. `build_parser` is the AI
mode switch point: when `SETTINGS.ai_mode` is on it logs a warning and falls back to the
deterministic parser, because no AI parser exists in this version.

**Collaborators.** Constructs or references every top-level component.

**Why it is separate.** Concentrating construction in one function is what makes
dependency injection worthwhile: no module needs to know how its collaborators are built,
and switching an implementation is a one-line change in a file that contains no logic.

---

## 4. Key Design Decisions

### 4.1 AST whitelist evaluation instead of `eval()`

**Context.** The application evaluates a string that originates from user speech or
typing. `eval()` on such a string permits arbitrary code execution: `__import__("os")`,
attribute access, calls, comprehensions.

**Decision.** Never call `eval()` or `exec()`. Parse with
`ast.parse(expression, mode="eval")` and recursively walk the tree, accepting only
numeric `Constant` nodes, `BinOp` over `Add`, `Sub`, `Mult`, `Div`, `Mod`, and `UnaryOp`
over `UAdd`, `USub`. Every other node type raises `InvalidExpressionError`. Booleans are
rejected explicitly even though `bool` is a subclass of `int`.

**Rationale.** A whitelist fails closed. A blacklist of dangerous constructs would have
to enumerate everything Python can express, and any construct the author did not think of
becomes an opening. Reusing Python's own parser gives correct operator precedence and
parenthesis handling at no cost, which satisfies the precedence requirement without a
hand-written parser.

**Consequences.** Function calls, variables, and named constants are impossible, so
features like `sqrt` or `pi` require an explicit extension of the whitelist rather than
arriving for free. Malicious input is rejected uniformly with one message. Expression
syntax is exactly Python's arithmetic subset, which is why `%` behaves as modulo on the
typed path.

### 4.2 `decimal.Decimal` built from string literals, not floats

**Context.** The requirement is that `12.5 + 10.5` displays as `23`. In binary floating
point it is `22.999999999999996`, which is the kind of artifact that makes a calculator
look broken.

**Decision.** Perform all arithmetic in `decimal.Decimal`, and construct each constant as
`Decimal(str(node.value))` rather than `Decimal(node.value)`. Format for display with
`format_result`, which normalizes, forces plain (non-scientific) notation, and strips
trailing zeros and a trailing decimal point.

**Rationale.** The string detour is the load-bearing part. `Decimal(0.1)` faithfully
reproduces the binary float's error, so it buys nothing; `Decimal("0.1")` is exact.
Because the AST node still carries the literal's value, taking `str()` of it recovers a
decimal representation to build from.

**Consequences.** Decimal arithmetic is slower than float arithmetic, which is irrelevant
at calculator scale. Division can produce a long repeating expansion bounded by the
default `decimal` context precision rather than an exact value. Results cross the module
boundary as `Decimal`, so callers must not assume a float. `format_result` is required
for display, since `Decimal("208.00")` would otherwise show as `208.00`.

### 4.3 `CalculationPipeline` extracted from the GUI

**Context.** The natural first implementation puts "stop the recording, transcribe, parse,
evaluate, render" inside the Tkinter button callback. That code cannot be tested: reaching
it requires a display, a microphone, and a speech model.

**Decision.** Move the orchestration into `calculator/pipeline.py` as
`CalculationPipeline`, with three entry points (`from_audio`, `from_speech_text`,
`from_typed`) returning an immutable `PipelineResult`. The window keeps only recording
toggle, thread management, and rendering.

**Rationale.** The pipeline depends on `SpeechToText` the abstract type, not on
`FasterWhisperSTT`, so a fake engine returning canned text exercises the real parser and
the real evaluator end to end. `tests/test_pipeline_integration.py` does exactly this,
covering multi-operand chains, precedence, spoken brackets, percentages, word numbers,
decimals, division by zero, unconvertible speech, and malicious typed input, with no
display, microphone, model, or network.

**Consequences.** One more module and one more data type to understand. Status updates
that were interleaved with the work now have to be posted around the pipeline call rather
than emitted from inside it, which is why the window sets "Calculating..." before invoking
`from_audio` rather than between transcription and evaluation. The payoff is that the most
failure-prone path in the application is covered by fast, hardware-free tests.

### 4.4 Queue-based UI marshalling instead of `root.after` from workers

**Context.** Tkinter is not thread-safe. The usual advice is that workers may call
`root.after(...)` to schedule work on the main thread.

**Decision.** Workers never call `after` and never touch a widget. They call `_post`,
which places a closure on a `queue.Queue`. The main thread drains that queue from a
recurring `after(30, self._pump_ui_queue)` callback it scheduled for itself during
construction. Only the main thread calls `after` or accesses widgets.

**Rationale.** The usual advice is not sufficient. `root.after` registers a Tcl command on
the interpreter, and calling it from a worker raised
`RuntimeError: main thread is not in main loop` in this application. That was an observed
failure during implementation, not a theoretical concern, and it is recorded as a revised
decision in `.kiro/specs/voice-calculator/design.md`. A queue moves the only cross-thread
operation to a structure that is genuinely thread-safe, and leaves every Tcl interaction
on the thread that owns the interpreter.

**Consequences.** UI updates are applied with up to one poll interval of latency, which at
30 ms is imperceptible. The pump must be stopped explicitly, which is what
`CalculatorWindow.close` does and why `app.py` calls it before `root.destroy()`. A
`tk.TclError` raised while applying an update is treated as "the window is gone" and stops
the pump; any other exception is logged so one bad update cannot kill the pump and freeze
all subsequent rendering.

### 4.5 A fresh pyttsx3 engine per utterance

**Context.** Reusing a single pyttsx3 engine produces a specific, confusing symptom: the
first result is spoken aloud, and every result after it is silent, with no error raised
anywhere.

**Decision.** Build a new engine inside the worker thread for each utterance, use it once,
stop it, and drop the reference so it can be collected.

**Rationale.** Two behaviours combine. First, once `runAndWait()` has drained an engine's
SAPI5 run loop, later `say()` calls on that same engine return immediately and produce no
sound. Second, `pyttsx3.init()` caches engines in a `WeakValueDictionary` keyed by driver
name, so while any strong reference to the engine survives, `init()` hands back the same
spent object instead of creating a new one. Holding a long-lived engine therefore
guarantees permanent silence after the first utterance. The timing confirms it: 2.24s for
the first utterance, 0.09s for the second - far too fast to have spoken anything. Dropping
the last reference is what makes the next `init()` genuinely build a new engine. The engine
is also created on the thread that drives it, because the SAPI5 driver is COM-based and
dislikes cross-thread use.

**Consequences.** Every utterance pays engine construction cost. That is acceptable here
because utterances are short, infrequent, and already off the UI thread, and because the
alternative is speech that silently stops working. Engine creation and teardown are
wrapped so that a driver failure disables the instance instead of propagating.

### 4.6 Peak-normalizing quiet audio before recognition

**Context.** A real microphone on the development machine produced a recording peaking at
0.032, against roughly 0.9 for a healthy signal. Whisper transcribes such a faint signal
poorly, so recognition failed on audio that clearly contained speech.

**Decision.** Measure the peak amplitude, and when it is below `NORMALIZE_TARGET_PEAK`
(0.95) scale the buffer up toward that target, with the gain capped by
`MAX_NORMALIZE_GAIN` (30.0). Log the peak and the applied gain.

**Rationale.** Scaling a float32 buffer is nearly free and changes nothing about the
signal's content, only its level, so it costs one multiply per sample to recover
transcriptions that would otherwise fail. The cap is the important half of the decision:
without it, a recording only just above the silence threshold would be amplified
enormously, turning room noise into a full-scale signal and inviting the model to invent
words that were never spoken. A capped gain fails to a quiet-but-honest buffer instead.

**Consequences.** Recognition quality is decoupled from the user's input-level settings
within the capped range. Peak normalization responds to the single loudest sample, so an
isolated click can suppress the gain applied to genuine speech in the same buffer. The
logged peak and gain make after-the-fact diagnosis possible, and `check_microphone.py`
uses the same threshold so its verdict agrees with the application's.

### 4.7 Distinguishing silent audio from unintelligible speech

**Context.** Both conditions originally surfaced the same message, telling the user to
rephrase the calculation when the actual problem was that their microphone was muted or
the wrong input device was selected. Rephrasing can never fix that, so the user retries
indefinitely.

**Decision.** Treat a peak below `SILENCE_PEAK_THRESHOLD` (0.01) as silence and raise
`SpeechRecognitionError(SILENT_AUDIO_MESSAGE)`, which names the real fix: check the input
device selection and mute state. Reserve
`"Sorry, I couldn't understand the calculation. Please try again."` for audio that
contained sound but produced no usable text.

**Rationale.** The remedies are disjoint, so a shared message is actively misleading. The
threshold is empirically grounded: speech normally peaks above 0.05 and ambient room noise
lands around 0.002 to 0.02, so a peak under 0.01 means effectively nothing reached the
microphone.

**Consequences.** One more branch and one more message to maintain. The check runs before
the model is loaded, so a silent recording is answered without paying for a model load,
which also keeps that path testable offline. Genuinely whispered speech peaking under 0.01
is misclassified as silence - an acceptable trade, since such audio would not transcribe
anyway.

### 4.8 Forgiving digit-run merging on the spoken path only

**Context.** Whisper sometimes dictates a number digit by digit, transcribing "113" as
`"1 1 3"`. The resulting expression is not valid arithmetic, so an otherwise correct
utterance fails.

**Decision.** In `to_expression` only, merge runs of adjacent integer tokens into one
number, and let a decimal token close a run (`"1 1.5"` becomes `"11.5"`). Typed input goes
through `normalize_typed`, which only collapses whitespace, so `"1 1 3"` typed stays an
error.

**Rationale.** Two numbers side by side with no operator between them is never valid
arithmetic, so the only sensible reading of the spoken form is that one number got split.
The asymmetry is intentional. On the spoken path the transcript is a lossy guess at what
the user said, so recovering the likely intent is a service. On the typed path the input is
exactly what the user entered, so silently reinterpreting it would hide their typo and
could produce a confidently wrong answer.

**Consequences.** A user who genuinely intends two separate numbers cannot express that by
voice without an operator between them - which would be malformed arithmetic anyway. The
same phrase can behave differently spoken and typed, which is a documented property of the
two paths rather than an inconsistency.

### 4.9 Dependency injection plus lazy construction of heavy resources

**Context.** A microphone and a Whisper model are both expensive and both able to fail:
the audio stack may be missing, and the model may need a one-time download of roughly
150MB. Constructing either during startup makes the window slow to appear and couples
launching the application to hardware and network conditions.

**Decision.** `CalculatorWindow` takes `engine`, `parser`, and `tts` as constructor
arguments, and takes `mic_factory` and `stt_factory` as callables rather than instances.
The microphone is created on the first recording, the STT engine and the pipeline on the
first pipeline use, and `FasterWhisperSTT` itself defers the model load to the first
`transcribe` call.

**Rationale.** Injection puts the choice of implementation at the composition root, which
is what makes the AI mode seam a one-line change and what lets tests build the window
against fakes. Factories rather than instances are what make laziness possible while
keeping the choice injectable. The layering means nothing heavy loads until the user
actually asks for voice input: the window appears immediately, and a user who only types
never loads a speech model at all.

**Consequences.** The first voice interaction is measurably slower than later ones, and on
a first run it may block on a download - which is why the model load logs an explicit
one-time-download notice and the failure message points at the README. Nullable internal
fields (`_mic`, `_stt`, `_pipeline`) and the accessors that populate them are the cost of
deferring construction.

### 4.10 `SpeechToText` as an abstract base class

**Context.** Requirement 16.4 asks for the recognition engine to be swappable, and the
project anticipates a future AI-based path.

**Decision.** Define `SpeechToText` as an `abc.ABC` with a single abstract method,
`transcribe(audio) -> str`. `FasterWhisperSTT` is one implementation. The pipeline
type-hints and depends on the abstract class only.

**Rationale.** A one-method interface is cheap to implement, which is what makes
substitution real rather than aspirational: `tests/test_pipeline_integration.py` defines a
complete alternative engine in a few lines. Keeping the interface minimal also keeps
engine-specific concerns - model size, device, quantisation, beam width - inside the
implementation where they belong.

**Consequences.** Behaviour that arguably belongs to every engine, such as the silence
check and normalization, currently lives in `FasterWhisperSTT` and would need to be
reimplemented or shared by a second engine. The abstract class cannot enforce the audio
format, so 16 kHz mono float32 remains a documented convention rather than a checked one.

---

## 5. Interface Contracts

These four signatures are the stable seams. Callers depend on the signature and the
declared exceptions, never on how the work is done.

| Contract | Guarantees to callers | What may change behind it |
| --- | --- | --- |
| `SpeechToText.transcribe(audio) -> str` | Returns whitespace-stripped recognized text, or raises `SpeechRecognitionError`. Accepts 1-D `float32` samples at 16 kHz mono. | The engine entirely: model size, quantisation, device, beam width, lazy-loading strategy, audio pre-processing such as silence detection and normalization, and which specific message a `SpeechRecognitionError` carries. A different local model or a future AI recognizer needs no change at any call site. |
| `CalculationEngine.calculate(expression) -> Decimal` | Evaluates a `+ - * / % ( )` expression with standard precedence and returns an exact `Decimal`, or raises `InvalidExpressionError` / `DivisionByZeroError`. Never executes arbitrary code. | The evaluation strategy, the internal AST walk, which node types are whitelisted, how zero divisors are detected, and the `decimal` context. Widening the whitelist is additive and invisible to callers. |
| `ExpressionParser.to_expression(text) -> str` | Returns an expression string suitable for `CalculationEngine`, or an empty string when nothing mathematical could be extracted. Never raises. | Every transformation step and their order: the number-word vocabulary, filler stripping, operator phrase table, percentage handling, digit-run merging. New phrasings can be supported without touching the pipeline or the GUI, and an AI-backed parser can replace the class outright as long as it also provides `normalize_typed`. |
| `CalculationPipeline.from_audio(audio) -> PipelineResult` | Returns a fully populated `PipelineResult`, or raises `SpeechRecognitionError` from recognition, `ConversionError` when speech could not be turned into arithmetic, or `DivisionByZeroError`. | Stage composition and which collaborators are used, including substituted engines and parsers, and whether recognition or parsing gained extra passes. The GUI only needs `PipelineResult` fields and the exception types. |

`PipelineResult` is frozen, so a caller can hold it, render it, and log it without risk of
mutation between uses.

---

## 6. Control Flow

### 6.1 Voice interaction

| # | Step | Thread |
| --- | --- | --- |
| 1 | User clicks the listen toggle; `_start_listening` creates the microphone on first use and calls `Microphone.start()`. | main |
| 2 | Button becomes "Stop Listening", status becomes `Listening...`, and the You Said / Expression / Result fields are cleared. | main |
| 3 | PortAudio delivers audio blocks to the stream callback, which copies each block into the frame list under a lock. | PortAudio callback thread |
| 4 | User clicks the toggle again; `_stop_listening_and_process` disables the button, sets status `Processing speech...`, and starts the `voice-pipeline` thread. | main |
| 5 | `Microphone.stop()` closes the stream and returns the concatenated 1-D `float32` buffer. | `voice-pipeline` |
| 6 | Status `Calculating...` is posted to the UI queue. | `voice-pipeline` |
| 7 | `CalculationPipeline.from_audio` runs: the pipeline and STT engine are built on first use, `transcribe` loads the model on first use, checks for silence, normalizes if quiet, and returns text. | `voice-pipeline` |
| 8 | `to_expression` converts the text, and `CalculationEngine.calculate` evaluates it to a `Decimal`. | `voice-pipeline` |
| 9 | On success `_render_result` is posted; on `MicrophoneError`, `SpeechRecognitionError`, or any `CalculationError` the mapped message plus any transcript and attempted expression are posted to `_show_error`. Either way the listen button is re-enabled from a `finally` block. | `voice-pipeline` |
| 10 | `_pump_ui_queue` drains the queue on its next 30 ms tick and applies the update: fields, result label, history line, status. | main |
| 11 | If auto-speak is on, status becomes `Speaking...`, `speak_result` enqueues the sentence, and an `after(400)` callback moves the status to `Done`. Otherwise the status goes straight to `Done`. | main |
| 12 | The `tts-worker` thread builds a fresh engine, calls `say()` and `runAndWait()`, then disposes of it. | `tts-worker` |

### 6.2 Typed interaction

| # | Step | Thread |
| --- | --- | --- |
| 1 | User types an expression and presses Enter or clicks Calculate; blank input is ignored. | main |
| 2 | Status becomes `Calculating...` and the `typed-calc` thread is started. | main |
| 3 | `CalculationPipeline.from_typed` collapses whitespace via `normalize_typed` and evaluates with the same engine used by the voice path. | `typed-calc` |
| 4 | On success `_render_result` is posted. `DivisionByZeroError` posts `"Cannot divide by zero."`; `InvalidExpressionError` posts `"Invalid mathematical expression."`; anything else posts `"Something went wrong. Please try again."` and is logged with a traceback. | `typed-calc` |
| 5 | `_pump_ui_queue` applies the update, appends `expression = result` to history, and sets `Done`, `Speaking...` then `Done`, or `Error`. | main |

Because `from_typed` lets the engine's exceptions through unchanged, the typed path keeps
the strict wording; it never reports the softer conversion message, which belongs to
speech.

### 6.3 Status states

```mermaid
stateDiagram-v2
    state "Listening..." as Listening
    state "Processing speech..." as Processing
    state "Calculating..." as Calculating
    state "Speaking..." as Speaking

    [*] --> Ready
    Ready --> Listening : start listening
    Ready --> Calculating : calculate typed input
    Listening --> Processing : stop listening
    Listening --> Error : microphone failure
    Processing --> Calculating : audio buffer closed
    Calculating --> Speaking : result ready and auto-speak on
    Calculating --> Done : result ready and auto-speak off
    Calculating --> Error : recognition, conversion or arithmetic failure
    Speaking --> Done : after 400 ms
    Done --> Listening : start listening
    Done --> Calculating : calculate typed input
    Done --> Speaking : speak result
    Done --> Ready : clear
    Error --> Listening : start listening
    Error --> Calculating : calculate typed input
    Error --> Ready : clear
```

Every transition is driven by an actual stage change, not by a timer, with one exception:
the move from `Speaking...` to `Done` uses a fixed 400 ms delay, because synthesis is
fire-and-forget on the worker queue and the UI is not notified when an utterance ends.

---

## 7. Error Handling Strategy

### Hierarchy

```
Exception
├── CalculationError                  (calculator/calculator_engine.py)
│   ├── InvalidExpressionError
│   │   └── ConversionError           (calculator/pipeline.py; carries recognized_text, expression)
│   └── DivisionByZeroError
├── MicrophoneError                   (voice/microphone.py)
└── SpeechRecognitionError            (voice/speech_to_text.py)
```

`ConversionError` subclasses `InvalidExpressionError`, so a caller that only knows the
calculator's exception types still catches it. `MicrophoneError` and
`SpeechRecognitionError` are independent of `CalculationError` because they describe
input-acquisition failures rather than arithmetic ones.

### Where each is raised, caught, and what the user sees

| Exception | Raised when | Caught in | User-facing message |
| --- | --- | --- | --- |
| `MicrophoneError` | `sounddevice` or `numpy` unavailable, device cannot be opened, stream cannot be closed, or no buffer can be built | `_start_listening` (main thread) and `_voice_worker` | "Microphone not available. Please check your microphone." |
| `SpeechRecognitionError` | empty audio, peak below the silence threshold, model load failure, backend failure, or no usable text | `_voice_worker` | the silent-audio guidance, the model-setup guidance, or "Sorry, I couldn't understand the calculation. Please try again." |
| `ConversionError` | recognized text produced an empty expression, the converted expression would not evaluate, or `from_audio` was called with no STT engine configured | `_voice_worker`, via the `CalculationError` clause | "I couldn't convert that into a valid calculation." plus `(tried: <expression>)` when an expression was attempted |
| `InvalidExpressionError` | expression empty, unparsable, or containing a non-whitelisted node | `_typed_worker` | "Invalid mathematical expression." |
| `DivisionByZeroError` | division or modulo by zero, on either path | `_voice_worker` and `_typed_worker` | "Cannot divide by zero." |
| any other `Exception` | unforeseen failure in a worker | `_voice_worker`, `_typed_worker` | "Something went wrong. Please try again." logged with a traceback |

Three rules hold across all of them. Errors are caught at the worker boundary and never
allowed to escape a thread, where Python would swallow them and leave the UI stuck
mid-stage. Every handler routes through `_post`, so the message is rendered on the main
thread. And `_show_error` always restores the listen button and resets the listening flag,
so the window is usable again immediately after any handled failure.

### Why `ConversionError` carries the transcript

When conversion fails, the transcript is the single most useful thing the user can see. It
is what distinguishes "the recognizer misheard me" from "the recognizer heard me correctly
but the app cannot parse that phrasing", and the two have different remedies: speak more
clearly, or rephrase.

The plain exception message cannot convey it. `from_speech_text` therefore attaches
`recognized_text`, and the attempted `expression` when there was one, to the exception
itself. `_voice_worker` reads both with `getattr(exc, "recognized_text", "")` so it can
treat every error type uniformly, and `_show_error` keeps the transcript in the "You Said"
field and appends `(tried: ...)` to the expression field. Without this, the field would be
blank on exactly the failures where seeing it matters most, and the user would be left
guessing what the application actually heard.

---

## 8. Non-Functional Requirements

**Responsiveness.** Recording control, transcription, evaluation, and synthesis all run
off the main thread. The window uses two short-lived workers (`voice-pipeline`,
`typed-calc`) and one long-lived daemon (`tts-worker`); `TextToSpeech.speak` only
enqueues, so even the main thread never blocks on synthesis. UI updates return to the main
thread through a queue drained every 30 ms, so no worker can stall the event loop. Nothing
heavy is constructed at startup, so the window appears immediately.

**Offline operation.** Recognition is `faster-whisper` on the local CPU with `int8`
quantisation; synthesis is `pyttsx3` over SAPI5; parsing and evaluation are pure local
computation. The only network access is the one-time model download, which is called out
explicitly in the log and in the failure message. `ai_mode` defaults to `False`, so no API
key is required and no remote service is contacted on the default path.

**Accuracy.** Arithmetic is `Decimal` built from literal strings, so
`12.5 + 10.5` is exactly `23`. Precedence comes from Python's own parser. Recognition
accuracy is improved by peak-normalizing quiet audio and by parser passes written against
what Whisper actually emits: sentence-final periods are stripped, and digit runs are
merged.

**Security.** No `eval()` or `exec()` anywhere in the evaluation path. The AST whitelist
fails closed, rejecting calls, names, attributes, subscripts, and imports, so inputs like
`__import__('os').system('dir')` are rejected rather than executed - a case covered by
test. Recordings are never written to disk; the persistence path deliberately does not
exist, so the default cannot leak audio. Logs contain transcripts and error causes but
never audio samples.

**Extensibility.** Four seams: `SpeechToText` for the recognition engine, the parser
interface (`to_expression` plus `normalize_typed`) for natural-language handling,
constructor injection in `CalculatorWindow` for every collaborator, and `build_parser()`
in `app.py` as the single switch point read from `SETTINGS.ai_mode`. Adding an AI parser
means writing one class and changing one function.

**Observability.** `get_logger` gives every module a named logger writing to
`logs/app.log` and the console with timestamps. The logs record startup configuration,
recording start and stop with device and sample rate, audio duration and peak level, any
gain applied, model load progress, the transcribed text, the expression that failed and
why, and every handled error with its cause. Third-party noise is suppressed to WARNING so
those lines stay legible. `check_microphone.py` provides a standalone diagnostic that uses
the same silence threshold as the application, so its verdict cannot disagree.

**Testability.** The suite in `tests/` runs under `pytest` with no microphone, model,
display, or network. `CalculationEngine` and `ExpressionParser` are pure and directly
testable. `CalculationPipeline` accepts a fake `SpeechToText`, which covers the entire
voice path headlessly. `Microphone`, `FasterWhisperSTT`, and `TextToSpeech` all import
cleanly when their optional dependencies are absent, so importing any module is safe on a
bare CI runner.

---

## 9. Data Design

Only five shapes cross module boundaries. Keeping them small and plain is what allows the
stages to be swapped independently.

| Shape | Definition | Where it flows | Notes |
| --- | --- | --- | --- |
| Audio buffer | 1-D `float32` numpy array, 16 kHz, mono | `Microphone.stop()` to `CalculationPipeline.from_audio` to `SpeechToText.transcribe` | 16 kHz mono is what faster-whisper expects, so no resampling is needed. Mono blocks arrive shaped `(frames, 1)` and are flattened on the way out. An empty capture yields a zero-length array, never `None`. Held in memory only. |
| Recognized text | `str` | `transcribe` to `from_speech_text` to `to_expression` | Whitespace-stripped. Empty is not a valid value; recognition raises instead. |
| Expression | `str` | `to_expression` / `normalize_typed` to `CalculationEngine.calculate` | Plain arithmetic over `+ - * / % ( )`, integers and decimals. A deliberately dumb carrier: it can be logged, displayed, and diffed, which is what makes parser behaviour easy to inspect. |
| Result | `Decimal` plus a formatted `str` | `calculate` to `PipelineResult` to the GUI and TTS | The `Decimal` is the value of record for any further computation; the formatted string is display-only, with trailing zeros trimmed and scientific notation avoided. |
| `PipelineResult` | frozen dataclass: `recognized_text`, `expression`, `result: Decimal`, `result_text`, plus the derived `history_entry` property | pipeline to GUI | `recognized_text` is empty for typed input, which is how `_render_result` knows to leave the "You Said" field untouched. Immutability means the GUI can hold it across the thread boundary safely. |

**Session history.** Each successful calculation appends `history_entry`, formatted as
`expression = result_text`, to the read-only history text widget. That widget is the only
store: nothing is written to a file or database, so history exists for the session and
disappears when the window closes. "Clear History" empties it; "Clear" resets the input and
result fields but leaves history intact. Note that transcripts do appear in
`logs/app.log`, which persists; the history list itself does not.

---

## 10. Assumptions, Limitations and Future Work

**English only for now.** `SETTINGS.language` defaults to `"en"` and is passed through to
the recognizer, so a different language can be selected in configuration. The parser's
vocabulary - number words, operator phrases, filler patterns - is English, so changing the
language code alone would not produce working conversion. Hindi and Hinglish are
anticipated in the requirements but not implemented.

**Toggle recording, not automatic silence detection.** The user presses once to start and
once to stop. There is no voice activity detection and no automatic end-of-speech cut-off.
This makes recording behaviour completely predictable and keeps the capture module simple,
at the cost of an extra click. `Microphone.start()` is idempotent so a double-click cannot
leak a second stream.

**`ai_mode` is reserved but unimplemented.** The flag exists, defaults to `False`, and is
read once in `build_parser()`. Enabling it logs a warning and falls back to the
deterministic parser, because no AI parser ships in this version. The seam is real; the
implementation behind it is not.

**History is session-only.** No persistence, no export, no reuse of a previous result as
the next operand.

**Windows-focused.** Text-to-speech goes through `pyttsx3`, which uses SAPI5 on Windows,
and the engine-per-utterance decision and the COM threading constraint are both properties
of that driver. Capture (`sounddevice`) and recognition (`faster-whisper`) are portable,
and TTS failures are non-fatal by design, so the application would still calculate on
another platform; speech output is the part that assumes Windows.

**The operator set is limited to `+ - * / % ( )`.** The AST whitelist admits nothing else,
so there are no functions, no powers, no roots, no constants, and no variables. Extending
the set means adding node types to the whitelist and, for spoken use, phrases to the
parser. On the typed path `%` is Python's modulo; the percentage meaning of "percent" is
handled only by the spoken parser, which rewrites it into explicit division.

**Other current limits worth noting.** Peak normalization reacts to the loudest single
sample, so an isolated click can suppress the gain applied to genuine speech in the same
buffer. The `Speaking...` to `Done` transition uses a fixed 400 ms delay because synthesis
completion is not reported back to the UI. Division precision is bounded by the default
`decimal` context rather than being exact for repeating expansions.

---

*Related documents: `docs/system-architecture.md` (boundaries, layers, runtime view),
`docs/lld.md` (classes, methods, algorithms), `.kiro/specs/voice-calculator/requirements.md`
and `.kiro/specs/voice-calculator/design.md` (source specification).*
