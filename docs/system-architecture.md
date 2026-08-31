# System Architecture - AI Voice Calculator

Architecture-level view of the Voice Calculator desktop application: system boundaries, layers,
runtime behavior, technology choices, and cross-cutting concerns.

Scope of this document is deliberately limited. Module-by-module design belongs in
`docs/hld.md`; class, method, and algorithm detail belongs in `docs/lld.md`. Where a topic is
summarized here and elaborated elsewhere, the deeper document is named inline.

Authoritative requirement and design sources are `.kiro/specs/voice-calculator/requirements.md`
and `.kiro/specs/voice-calculator/design.md`.

---

## 1. Purpose and Scope

The system is an offline Windows desktop voice calculator. A user either speaks a calculation
("twelve plus sixty plus forty seven plus eighty nine") or types an expression
(`12 + 60 + 47 + 89`). The application transcribes speech locally, converts natural language
into a mathematical expression, evaluates that expression safely with exact decimal arithmetic,
renders the result in a Tkinter window, and can optionally speak the answer aloud.

Explicit non-negotiables of the design:

- **No paid API and no cloud service is used.** Speech recognition runs on-device through
  faster-whisper; speech synthesis runs on-device through the Windows SAPI5 voices already
  installed on the machine. There is no API key anywhere in the codebase.
- **Internet is required exactly once**, on the first run, to download the speech model from the
  HuggingFace model host. Once cached locally, every subsequent recognition is fully offline.
  `voice/speech_to_text.py` states this in the user-facing failure message and in the one-time
  informational log emitted before the model loads.

In scope: single-user, single-process desktop operation; voice and typed input; arithmetic over
`+ - * / %` with parentheses and percentages; session-local history.

Out of scope: no multi-user access, no persistence of history across runs, no network service, no
mobile or web client, no scientific/trigonometric functions.

---

## 2. Architectural Goals and Constraints

These are derived from the code as written, not from aspiration.

| # | Goal or constraint | Where it is realized |
|---|---|---|
| G1 | **Fully offline after first run.** No network call on any steady-state path. | `voice/speech_to_text.py` loads a cached local model; `voice/text_to_speech.py` uses local SAPI5 voices |
| G2 | **The GUI must never freeze.** Recording, transcription, evaluation, and synthesis all run off the main thread. | `ui/calculator_window.py` worker threads; `voice/text_to_speech.py` worker thread |
| G3 | **User input must never be executed as code.** No `eval()`, no `exec()`. | `calculator/calculator_engine.py` AST allow-list |
| G4 | **Exact decimal arithmetic.** No binary floating-point artifacts in displayed results. | `Decimal(str(node.value))` in `calculator_engine.py`, never `Decimal(float)` |
| G5 | **Friendly, non-crashing error handling.** Every anticipated failure becomes a message, not a traceback. | typed exception hierarchy plus boundary handlers in `ui/calculator_window.py` |
| G6 | **Pluggable speech engine.** The recognizer can be replaced without touching the GUI or the calculator. | `SpeechToText` abstract base class in `voice/speech_to_text.py` |
| G7 | **Reserved seam for a future optional LLM parser.** `SETTINGS.ai_mode` defaults to `False`. | `app.py:build_parser()` |
| C1 | **Tkinter is single-threaded and not thread-safe.** Widget access is confined to the thread running `mainloop()`. | drives the entire concurrency design in section 7 |
| C2 | **Audio capture callbacks run on a PortAudio-owned thread**, separate from both the UI thread and the app's workers. | `Microphone._on_audio_block` copies under a lock |
| C3 | **A graphical display is required.** Without one, startup fails cleanly rather than obscurely. | `app.py` catches `tk.TclError` and exits with an explanatory message |

Constraint C1 is the dominant architectural force in this system. It is the reason a
message-queue marshalling mechanism exists at all, and it is discussed in full in section 7.

---

## 3. System Context

The application is a single process on one Windows machine. It has no inbound interfaces: no
port is opened, no socket is listened on, nothing can call into it. All interaction is local.

External actors and resources:

| External element | Direction | Purpose | Access path |
|---|---|---|---|
| User | in / out | speaks or types input, reads and hears results | Tkinter window, microphone, speakers |
| Microphone | in | 16 kHz mono float32 audio capture | `sounddevice` over PortAudio |
| Windows SAPI5 speech subsystem | out | offline speech synthesis | `pyttsx3` over COM |
| Local filesystem - model cache | in / out | cached speech model, outside the repository | HuggingFace hub cache under the user profile |
| Local filesystem - `logs/app.log` | out | diagnostic log, text only | `utils/logger.py` |
| HuggingFace model host | in | one-time model download, first run only | HTTPS, initiated by faster-whisper |

```mermaid
graph LR
    User["User"]
    Mic["Microphone<br/>PortAudio / sounddevice"]
    Sapi["Windows SAPI5<br/>speech synthesis"]
    App["Voice Calculator<br/>single Windows process"]
    Cache["Model cache<br/>user profile, outside repo"]
    Log["logs/app.log"]
    HF["HuggingFace model host<br/>first run only"]

    User -->|"speaks / types / clicks"| App
    App -->|"window, spoken result"| User
    Mic -->|"float32 audio blocks"| App
    App -->|"utterance text"| Sapi
    App -->|"read / write model files"| Cache
    App -->|"append status and errors"| Log
    HF -.->|"one-time model download"| App
```

The dashed edge is the only network interaction in the system, and it occurs at most once per
machine. Every other edge is local.

`check_microphone.py` is a separate diagnostic entry point that touches the same microphone
resource. It is not imported by the application and does not participate in the runtime
architecture; it exists so a user can determine whether audio reaches Python at all.

---

## 4. Layered Architecture

Four layers, with dependencies pointing downward only.

| Layer | Files | Responsibility |
|---|---|---|
| Presentation | `ui/calculator_window.py` | widgets, user events, rendering, thread marshalling |
| Orchestration | `calculator/pipeline.py` | sequences recognition, parsing, and evaluation into one result |
| Domain | `calculator/calculator_engine.py`, `calculator/expression_parser.py` | safe evaluation and language-to-expression conversion |
| Infrastructure / Adapters | `voice/microphone.py`, `voice/speech_to_text.py`, `voice/text_to_speech.py` | wrap the audio, model, and speech-synthesis backends |
| Cross-cutting | `config/settings.py`, `utils/logger.py` | configuration and logging, importable from any layer |

**The domain layer has no dependency on audio, speech, or GUI code.** `calculator_engine.py`
imports only `ast`, `decimal`, and the shared logger. `expression_parser.py` imports only `re`.
Neither module can be affected by a missing microphone, an absent speech model, or the lack of a
display, which is what makes the arithmetic and parsing behavior testable in isolation.

The orchestration layer depends on the **`SpeechToText` abstract base class**, not on any
concrete recognizer. `CalculationPipeline` accepts `stt: SpeechToText | None`, so the whole voice
path can be driven by a fake implementation. Note the honest detail: the ABC and its default
implementation `FasterWhisperSTT` live in the same module, so the import reaches into the
adapter package even though the dependency is on the abstraction.

The presentation layer also names adapter types directly, in two limited roles: as default lazy
factories (`lambda: Microphone(...)`, `lambda: FasterWhisperSTT(...)`) used when no factory is
injected, and in `except` clauses that map adapter errors to messages. Both are constructor-level
concerns, not logic embedded in widget code.

**`app.py` is the single composition root.** It configures logging, constructs
`CalculationEngine`, selects a parser through `build_parser()`, constructs `TextToSpeech`, and
injects all three into `CalculatorWindow`. It also owns the lifecycle: the `WM_DELETE_WINDOW`
handler stops the UI pump, shuts down the speech worker, and destroys the root window. Nothing
below the composition root decides which implementation it collaborates with.

```mermaid
graph TD
    subgraph Presentation
        UI["ui/calculator_window.py<br/>CalculatorWindow"]
    end
    subgraph Orchestration
        PIPE["calculator/pipeline.py<br/>CalculationPipeline"]
    end
    subgraph Domain
        ENG["calculator/calculator_engine.py<br/>CalculationEngine"]
        PARSE["calculator/expression_parser.py<br/>ExpressionParser"]
    end
    subgraph Adapters
        MIC["voice/microphone.py"]
        STT["voice/speech_to_text.py"]
        TTS["voice/text_to_speech.py"]
    end
    subgraph CrossCutting["Cross-cutting"]
        CFG["config/settings.py"]
        LOG["utils/logger.py"]
    end

    ROOT["app.py<br/>composition root"] --> UI
    ROOT --> ENG
    ROOT --> PARSE
    ROOT --> TTS

    UI --> PIPE
    UI --> MIC
    UI --> TTS
    PIPE --> ENG
    PIPE --> PARSE
    PIPE --> STT

    UI --> CFG
    UI --> LOG
    ENG --> LOG
    MIC --> CFG
    STT --> LOG
    TTS --> CFG
```

No arrow runs from Domain to Adapters or from Domain to Presentation. That absence is the
architectural invariant worth protecting.

---

## 5. Component Inventory

| Component | File | Responsibility | Key dependencies |
|---|---|---|---|
| `main`, `build_parser` | `app.py` | composition root; logging setup, dependency construction, `ai_mode` selection, window lifecycle and shutdown | `tkinter`, all layers, `SETTINGS` |
| `CalculatorWindow` | `ui/calculator_window.py` | widget tree, toggle-record handling, typed-input handling, status and history rendering, worker spawning, UI-queue pump | `tkinter`/`ttk`, `queue`, `threading`, `CalculationPipeline`, adapter types, `SETTINGS` |
| `CalculationPipeline`, `PipelineResult`, `ConversionError` | `calculator/pipeline.py` | orchestrates transcribe to parse to evaluate; produces an immutable result carrying transcript, expression, value, and display text | `CalculationEngine`, `ExpressionParser`, `SpeechToText` |
| `CalculationEngine`, `format_result` | `calculator/calculator_engine.py` | AST allow-list evaluation over `Decimal`; result formatting with trailing zeros trimmed | `ast`, `decimal` |
| `ExpressionParser` | `calculator/expression_parser.py` | natural language to expression string; light normalization for typed input | `re` |
| `Microphone` | `voice/microphone.py` | toggle-style capture returning one contiguous 16 kHz mono `float32` buffer | `sounddevice`, `numpy`, `threading`, `SETTINGS` |
| `SpeechToText` (ABC), `FasterWhisperSTT` | `voice/speech_to_text.py` | engine seam; local recognition, silence detection, peak normalization, lazy model load | `faster_whisper`, `numpy` (optional path) |
| `TextToSpeech` | `voice/text_to_speech.py` | non-blocking offline synthesis serialized through one worker thread | `pyttsx3`, `queue`, `threading`, `SETTINGS` |
| `Settings`, `SETTINGS` | `config/settings.py` | every tunable value in one dataclass with a module-level singleton | `dataclasses` |
| `get_logger` | `utils/logger.py` | one-time root logger setup; file and console handlers; third-party noise suppression | `logging`, `pathlib` |
| `check_microphone.py` | `check_microphone.py` | standalone diagnostic: enumerates input devices, measures peak and RMS, reports a verdict | `sounddevice`, `numpy`, `SETTINGS` |

Per-component internals are covered in `docs/hld.md`; method signatures and algorithm steps in
`docs/lld.md`.

---

## 6. Runtime View / Data Flow

Two pipelines share the same evaluator and the same rendering path.

**Voice pipeline**

```
microphone capture -> speech-to-text -> expression parser -> calculation engine
                   -> GUI render (+ optional spoken result)
```

Audio is captured in memory as `float32` blocks, concatenated into a single 1-D array on stop,
transcribed to text, converted to an expression string, evaluated to a `Decimal`, formatted, and
then rendered into the "You Said", "Expression", "Result", and History fields. If auto-speak is
on, the formatted result is queued for synthesis.

**Typed pipeline**

```
normalize -> calculation engine -> GUI render (+ optional spoken result)
```

Typed input is only whitespace-normalized; it deliberately does not go through the spoken-word
transformations, so a malformed typed expression stays an error rather than being reinterpreted.
It then enters the identical evaluator.

`numpy` `float32` arrays are the interchange format between the recorder and the recognizer.
`Decimal` is the interchange format between the evaluator and the formatter. `PipelineResult` is
the single immutable value object crossing back from orchestration to presentation.

The sequence below shows the toggle-record interaction and the thread boundary.

```mermaid
sequenceDiagram
    actor User
    participant Main as "Main thread - Tkinter mainloop"
    participant Q as "UI queue"
    participant W as "voice-pipeline thread"
    participant Mic as "Microphone / PortAudio thread"
    participant STT as "FasterWhisperSTT"
    participant Dom as "Parser and Engine"
    participant T as "tts-worker thread"

    User->>Main: click "Start Listening"
    Main->>Mic: Microphone.start
    Note over Mic: PortAudio callback thread buffers audio blocks
    Main->>Main: status "Listening..."

    User->>Main: click "Stop Listening"
    Main->>Main: disable button, status "Processing speech..."
    Main->>W: spawn worker thread
    Note over Main,W: thread boundary - no widget touched beyond this line

    W->>Mic: Microphone.stop
    Mic-->>W: float32 audio buffer
    W->>Q: post status "Calculating..."
    W->>STT: transcribe(audio)
    STT-->>W: recognized text
    W->>Dom: to_expression then calculate
    Dom-->>W: Decimal result
    W->>Q: post render_result(PipelineResult)

    Main->>Q: drain queue on recurring after(30 ms)
    Q-->>Main: closures execute on main thread
    Main->>Main: update fields, history, status
    Main->>T: speak_result if auto-speak enabled
    T-->>User: spoken answer
```

Failure paths follow the same shape: the worker catches the exception, posts `_show_error` with
the message and any available transcript, and a `finally` block re-enables the listen button.
The user is never left with a disabled control or a stale status.

---

## 7. Concurrency Architecture

This is the part of the system where the design was determined by observed runtime behavior
rather than by preference.

**The main thread owns all widget access.** Tkinter's `mainloop()` runs on the thread that
created the root window, and no other thread may touch a widget. Every method in
`CalculatorWindow` that writes to a widget - `_render_result`, `_show_error`, `_set_status`,
`_set_field`, `_append_history` - is a main-thread-only method.

**Long operations run on worker threads.** Three named application threads exist:

| Thread name | Created in | Lifetime | Work |
|---|---|---|---|
| `voice-pipeline` | `CalculatorWindow._stop_listening_and_process` | one per recording | stop capture, transcribe, parse, evaluate |
| `typed-calc` | `CalculatorWindow._on_calculate_typed` | one per calculation | normalize, evaluate |
| `tts-worker` | `TextToSpeech._ensure_worker` | one, long-lived daemon | serialized speech synthesis |

Plus two threads the application does not create itself: the **main thread** running
`mainloop()`, and the **PortAudio callback thread** that `sounddevice` uses to deliver audio
blocks. The PortAudio callback does nothing but copy the incoming block under
`Microphone._lock`, because it runs at high priority and must not block. The copy is mandatory:
`sounddevice` reuses one underlying buffer across callbacks.

**`root.after()` must not be called from a worker thread.** This is the critical finding. The
obvious marshalling technique - have the worker call `root.after(0, callback)` - registers a Tcl
command on the interpreter from the wrong thread and raises
`RuntimeError: main thread is not in main loop`. This was observed in practice during
implementation, not inferred from documentation, and it is recorded as a revised decision in
`.kiro/specs/voice-calculator/design.md`. It means `after` is not a safe cross-thread channel; it
is itself main-thread-only.

**The actual solution: a closure queue drained by the main thread.**

- Workers call `CalculatorWindow._post(func, *args)`, which wraps the call in a closure and puts
  it on a `queue.Queue`. That method touches nothing but the queue, so it is safe from any
  thread.
- The main thread runs `_pump_ui_queue`, which drains the queue with `get_nowait()` until empty,
  executes each closure inline, and then **reschedules itself** with
  `self._root.after(_UI_POLL_MS, self._pump_ui_queue)` where `_UI_POLL_MS = 30`.
- The first pump is scheduled from `__init__`, on the main thread. Every subsequent `after` call
  comes from inside a main-thread callback. **Only the main thread ever calls `after`, and only
  the main thread ever touches a widget.**

The pump is also the error boundary for rendering. A `tk.TclError` from a closure means the
window was destroyed while a worker was still running, so the pump sets `_closed` and stops
rescheduling. Any other exception from a single closure is logged and skipped, so one bad update
cannot stop the pump and freeze the UI permanently. `CalculatorWindow.close()` sets the same flag
during shutdown.

**Text-to-speech uses a separate, single, serialized worker.** `pyttsx3`'s `runAndWait()` blocks
its calling thread and raises `RuntimeError: run loop already started` if re-entered
concurrently. Both problems are solved by the same structure: `speak()` only enqueues text and
returns immediately, and exactly one `tts-worker` daemon thread pops from that queue and speaks
one utterance at a time. There is never more than one active run loop, and no caller - including
the UI thread - ever blocks on synthesis. A second constraint shapes this worker: the synthesis
engine is created fresh per utterance on the worker thread itself, because the SAPI5 driver is
COM-based and dislikes cross-thread use, and because a reused engine goes silent after its first
`runAndWait()`. The reasoning is documented in `voice/text_to_speech.py` and elaborated in
`docs/lld.md`.

Shared mutable state is deliberately minimal: `Microphone._frames` is guarded by a
`threading.Lock`, `TextToSpeech`'s worker handle is guarded by a lock, and the UI queue is a
thread-safe `queue.Queue`. There is no other cross-thread shared state to protect.

---

## 8. Technology Stack and Rationale

| Technology | Role | Why it was chosen |
|---|---|---|
| faster-whisper | local speech-to-text via CTranslate2 | on-device Whisper inference, so transcription needs no paid cloud API; run on CPU with `int8` quantization |
| sounddevice | microphone capture | opens a PortAudio input stream and returns raw buffers; installs far more cleanly on Windows than PyAudio, with no separate PortAudio build step in the common case |
| numpy | audio buffer interchange format | the recorder produces `float32` arrays and the recognizer consumes them, so numpy is the shared data format between those two components |
| pyttsx3 | offline text-to-speech | speaks through the Windows SAPI5 voices already present on the machine, so no network call is needed to talk |
| Tkinter | GUI toolkit | ships with the official Windows Python installer, so the app needs no extra GUI dependency |
| `ast` | expression parsing | lets the expression be inspected as a tree and node types allow-listed, instead of executed |
| `decimal` | arithmetic | exact decimal results, avoiding binary floating-point artifacts |
| `threading` | background work | keeps recording, transcription, evaluation, and synthesis off the UI thread |
| `queue` | cross-thread marshalling | the thread-safe channel that carries UI closures to the main thread |
| `logging` | diagnostics | writes `logs/app.log` plus console output through one configured root logger |
| pytest | test runner | drives the unit and integration suites under `tests/` |

Tkinter, `ast`, `decimal`, `threading`, `queue`, and `logging` are standard library and are
intentionally absent from `requirements.txt`, which documents that fact in a trailing comment.

Dependencies are declared with `>=` minimum bounds rather than exact pins, so the project can
install against newer wheels on modern interpreters. The tradeoff is documented in
`requirements.txt`: on very new interpreters, some of these packages may not yet publish prebuilt
wheels, which forces a source build that can fail without a compiler toolchain.

The application targets Python 3.11 or newer. It is verified working on Python 3.14: the
installed environment in this repository is CPython 3.14.3, and the full test suite passes there
(180 tests). The README still recommends 3.11 or 3.12 as the lowest-friction choice because wheel
availability, not application code, is the risk on the newest interpreters.

---

## 9. Security Architecture

**Expression evaluation is the trust boundary of this system.** Everything upstream of
`CalculationEngine.calculate` is untrusted text: a microphone transcript or whatever the user
typed. Everything downstream is a `Decimal`.

The boundary is enforced structurally, not by filtering:

- **Raw `eval()` and `exec()` are never used** on any user-derived string, anywhere in the
  codebase.
- The expression is parsed with `ast.parse(expression, mode="eval")` and the resulting tree is
  walked manually.
- **Only arithmetic node types are permitted.** `BinOp` restricted to `Add`, `Sub`, `Mult`, `Div`,
  `Mod`; `UnaryOp` restricted to `UAdd`, `USub`; `Constant` restricted to `int` and `float`, with
  `bool` explicitly rejected.
- **Everything else is rejected.** The recursive walk ends in an unconditional
  `raise InvalidExpressionError` for any node type not matched above, which covers `Call`,
  `Name`, `Attribute`, `Subscript`, imports, comprehensions, and anything else the grammar can
  produce. This is an allow-list with a deny-by-default terminal case, not a blocklist of known-bad
  strings, so inputs like `import os`, `__import__("os")`, or `open("file")` cannot reach
  execution regardless of how they are spelled.
- The user-facing message for a rejected expression is a generic "Invalid mathematical
  expression.", so nothing about the internal structure is disclosed.

**Voice and typed input share the single evaluator, so there is no weaker second path.**
`from_audio`, `from_speech_text`, and `from_typed` all converge on the same
`CalculationEngine.calculate` call. There is no bypass for typed input and no separate
"convenience" evaluator.

Privacy properties, also enforced by structure rather than policy:

- **Recordings are never persisted.** `SETTINGS.save_audio` defaults to `False`, and persistence
  is intentionally not implemented in `voice/microphone.py`, so the default behavior cannot leak
  recordings onto the filesystem. Audio exists only in process memory for the duration of a
  recording. `.gitignore` pre-emptively excludes a `recordings/` directory.
- **Raw audio is never logged.** `utils/logger.py` records only textual status, error messages,
  and transcribed text. Log lines about audio report derived scalars - duration, peak amplitude,
  applied gain - never samples.
- **Nothing is transmitted.** After the one-time model download there is no outbound request, and
  there is no inbound interface at all.

Trust-boundary node-type detail is expanded in `docs/lld.md`.

---

## 10. Reliability and Failure Modes

The exception hierarchy is small and typed: `MicrophoneError`, `SpeechRecognitionError`,
`CalculationError` with `InvalidExpressionError` and `DivisionByZeroError` beneath it, and
`ConversionError` specializing `InvalidExpressionError` while carrying the transcript. Workers
catch these at the thread boundary and post a message to the main thread; a broad
`except Exception` behind them guarantees that even an unanticipated error becomes "Something
went wrong. Please try again." rather than a dead worker.

| Failure | Detection | User-facing behavior |
|---|---|---|
| Microphone unavailable (package missing, no device, stream rejected) | `Microphone.start` raises `MicrophoneError` | "Microphone not available. Please check your microphone.", status `Error`; listen button returns to its idle state |
| Audio captured but silent | peak amplitude below the silence threshold, checked before the model is touched | a distinct message telling the user to check the input device selection and mute state - deliberately not the "rephrase" message, because the remedy is different |
| Audio too quiet | peak below the normalization target | **peak-normalized before recognition rather than failing**, with the gain capped so a barely-audible recording is not amplified into full-scale noise; the applied gain is logged |
| Speech unintelligible (backend error, or no text produced) | `FasterWhisperSTT.transcribe` raises `SpeechRecognitionError` | "Sorry, I couldn't understand the calculation. Please try again." |
| Speech not convertible to an expression | empty expression, or the evaluator rejects the converted expression | "I couldn't convert that into a valid calculation.", with the transcript kept in "You Said" and the attempted expression appended, so the user can see how their words were read |
| Division or modulo by zero | `DivisionByZeroError` raised before the decimal backend surfaces its own exception | "Cannot divide by zero." |
| Malicious input | disallowed AST node type rejected during the walk | "Invalid mathematical expression."; nothing is executed |
| Speech model load failure (package missing, download failure, unknown model size) | `_ensure_model` raises `SpeechRecognitionError` | a message explaining the one-time download requirement and approximate model size, pointing at the README troubleshooting section; the typed path remains fully usable |
| Text-to-speech unavailable (import failure, no SAPI5 driver, engine error mid-utterance) | `TextToSpeech._disable` marks the instance failed | **degrades to silent operation**; every `speak*` call becomes a no-op, the reason is logged once, and the application stays usable |
| Window closed while a worker is still running | `tk.TclError` inside the UI pump | pump stops rescheduling; no error surfaces to the user |
| No graphical display at startup | `tk.TclError` in `app.py` | clean exit with "A graphical display is required to run the Voice Calculator." |

**No handled failure crashes the application.** Two design choices make that true rather than
aspirational: adapter modules import their backends defensively, so a missing `sounddevice`,
`numpy`, `faster_whisper`, or `pyttsx3` surfaces later as an actionable message instead of an
`ImportError` traceback at startup; and every worker body is wrapped so no exception crosses a
thread boundary uncaught, which would otherwise leave the UI stuck in a non-`Ready` state.

Degradation is graduated. Losing speech synthesis costs only the spoken answer. Losing the speech
model costs only voice input. Losing the microphone costs only voice input. In all three cases the
typed calculator continues to work.

---

## 11. Configuration and Deployment

All tunable behavior lives in a single `Settings` dataclass in `config/settings.py`, exposed as
the module-level singleton `SETTINGS`. Other modules import that singleton rather than hardcoding
values.

| Setting | Default | Effect |
|---|---|---|
| `whisper_model` | `"base"` | speech model size; smaller is faster and less accurate |
| `language` | `"en"` | recognition language; structured so other languages can be added without restructuring |
| `mic_device` | `None` | input device index; `None` uses the system default |
| `tts_enabled` | `True` | whether speech output is available at all |
| `auto_speak` | `False` | whether results are spoken automatically |
| `window_width` / `window_height` | `560` / `640` | initial window size |
| `save_audio` | `False` | reserved opt-in; persistence is not implemented |
| `ai_mode` | `False` | selects the parser implementation |

Configuration is edited in source. There is no config file, no environment-variable layer, and no
settings UI. `auto_speak` is the one value the running application mutates, via the checkbox in
the window.

Deployment is a local run, not a release artifact:

1. Create a virtual environment and install `requirements.txt` into it.
2. Run `python app.py` from the project root.

The application is a **single-process desktop application: there is no server, no container, and
no network listener.** It does not daemonize, expose a port, or require elevation.

The **model cache lives outside the repository**, in the HuggingFace hub cache under the user
profile - on this machine, `%USERPROFILE%\.cache\huggingface\hub\models--Systran--faster-whisper-base`
for the default `base` model. Keeping it outside the working tree means the repository stays small
and the cache survives a clean checkout.

`.gitignore` excludes `venv/`, `logs/`, model and package caches (`.cache/`, `models/`,
`*.whisper_cache/`, `.pytest_cache/`), `__pycache__/`, the optional `recordings/` directory, and
IDE and OS metadata. The only writable path the application itself creates inside the repository
is `logs/`, created on demand by `utils/logger.py`.

---

## 12. Extensibility

Two seams exist, both intentional and both currently unused in the default path.

**Parser seam - `SETTINGS.ai_mode`, selected in `app.py:build_parser()`.** The flag is read once,
at composition time, to decide which parser is handed to the window. Any replacement need only
expose the same two methods, `to_expression(text) -> str` and `normalize_typed(text) -> str`;
neither the GUI nor the calculation engine depends on anything else. Today, enabling the flag
logs a warning and falls back to the local deterministic `ExpressionParser`, so switching it on
prematurely cannot break the application.

**The AI parser is not implemented, and no API key is required today.** With `ai_mode` at its
default `False`, all processing is local and deterministic. If an LLM-backed parser is added
later, the spec constrains it to a separate, disabled-by-default module that is never imported or
instantiated on the default offline path.

**Engine seam - the `SpeechToText` abstract base class.** It declares exactly one abstract method,
`transcribe(audio) -> str`. Because the GUI and the pipeline depend only on the ABC, a different
local model or a future recognizer can be substituted without touching a single call site.
`FasterWhisperSTT` is simply the default implementation.

A third, lighter seam supports testing: `CalculatorWindow` accepts `mic_factory` and `stt_factory`
callables. Both default to lazy lambdas so no model loads and no audio device opens at startup,
and both can be replaced with fakes.

Adding a spoken operator phrase or a number word requires only a table entry in
`expression_parser.py`; adding an operator requires an entry in the engine's allow-list as well.
See `docs/hld.md` for those tables.

---

## 13. Quality Attributes

**Testability.** The suite is 180 tests and runs with no microphone, no speech model, and no
network access. That is a direct consequence of the layering: the domain layer imports nothing
from the audio or GUI packages, adapters are reached only through injected factories or an
abstract base class, and orchestration was deliberately extracted out of the Tkinter window into
`calculator/pipeline.py` so the entire voice path can be exercised headlessly with a fake
`SpeechToText`. Adapter modules also import their backends defensively, so the test process runs
identically on a machine with no audio stack installed. Coverage spans the engine, the parser,
the pipeline, voice input handling, text-to-speech behavior, a GUI smoke test, and project
scaffolding.

**Performance.** The dominant cost is the first speech model load, which includes the one-time
download and is noticeably slow; it is deferred to the first transcription rather than paid at
startup, so the window appears immediately. Subsequent loads read from the local cache and take
on the order of a couple of seconds, after which transcription runs on CPU with `int8`
quantization and `beam_size=1`, trading some accuracy for latency. Perceived responsiveness is
architectural rather than incidental: no operation that can take more than a few milliseconds
runs on the UI thread, and the main thread's only recurring job is a 30 ms queue drain, which is
cheap when the queue is empty. The one measured figure recorded in the source is for speech
synthesis engine creation - 2.24 s for the first engine, 0.09 s for a reused one - which is why a
fresh engine is built per utterance on the speech worker rather than on the UI thread.

**Maintainability.** Concerns are separated along the layer boundaries in section 4, so a change
to the recognizer, the GUI, or the arithmetic rules touches one layer. Configuration is
centralized in one dataclass, so no module hardcodes a tunable value. Errors are a small typed
hierarchy with user-facing strings defined as module constants next to the code that raises them,
which keeps message wording consistent between the voice and typed paths. Non-obvious decisions
carry their rationale in the module docstring where the decision lives - the marshalling queue in
`ui/calculator_window.py`, the per-utterance engine in `voice/text_to_speech.py`, the
speech-driven parser steps in `calculator/expression_parser.py` - so the reasoning is not lost
when the code is next read.
