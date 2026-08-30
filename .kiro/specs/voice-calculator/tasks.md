# Implementation Plan - AI Voice Calculator Desktop Application

Each task builds on the previous ones, ends in a demoable increment, and leaves no orphaned
code. Tasks 2-8 map directly to the module boundaries defined in `design.md`.

- [x] 0. Write spec documents
  - Create `requirements.md`, `design.md`, and `tasks.md` under `.kiro/specs/voice-calculator/`
    capturing the goal, GUI, voice pipeline, NL parsing rules, safety rules, error handling,
    and acceptance criteria.
  - _Demo:_ three internally-consistent spec files exist; no application code written yet.

- [x] 1. Project scaffold + config + logger
  - Create the folder structure at `Desktop\voice_calculator` (`config/`, `ui/`, `voice/`,
    `calculator/`, `utils/`, `tests/`), with `__init__.py` in each package.
  - Add `.gitignore` excluding venv, `__pycache__`, `logs/`, model cache dirs, and optional
    saved recordings.
  - Implement `config/settings.py` with a `Settings` dataclass (`whisper_model="base"`,
    `language="en"`, `mic_device=None`, `tts_enabled=True`, `auto_speak=False`, window
    width/height, `save_audio=False`, `ai_mode=False`) and a module-level `SETTINGS` instance.
  - Implement `utils/logger.py` exposing `get_logger(name)` that writes to `logs/app.log`
    (creating the `logs/` directory if needed) and to console.
  - _Test:_ a small script/test imports `SETTINGS` and `get_logger`, logs a startup line, and
    confirms `logs/app.log` was created and contains the line.
  - _Demo:_ run the script; see the printed config and a new line in `logs/app.log`.

- [x] 2. Calculator engine (safe AST evaluator on Decimal)
  - Implement `calculator/calculator_engine.py`: `CalculationError`,
    `InvalidExpressionError`, `DivisionByZeroError`, `CalculationEngine.calculate(expression:
    str) -> Decimal`, and `format_result(value: Decimal) -> str`.
  - Use `ast.parse(expression, mode="eval")` plus a recursive whitelist walk (`Expression`,
    `BinOp`+`Add/Sub/Mult/Div/Mod`, `UnaryOp`+`USub/UAdd`, numeric `Constant`). Convert
    constants via `Decimal(str(value))`. Reject every other node type.
  - Write `tests/test_calculator.py` covering: `12+60+47+89=208`, `100-20=80`, `12*5=60`,
    `100/5=20`, `10+20*5=110`, `(10+20)*5=150`, `12.5+10.5=23`, `10.5*2=21`, division by zero
    raises `DivisionByZeroError`, and `"import os"`, `"__import__('os')"`, `"open('file')"`
    each raise `InvalidExpressionError`.
  - _Demo:_ `pytest tests/test_calculator.py` passes, proving precedence, decimal accuracy, and
    rejection of unsafe input.

- [x] 3. Natural-language expression parser
  - Implement `calculator/expression_parser.py`: `ExpressionParser.to_expression(text)` and
    `ExpressionParser.normalize_typed(text)`, following the pipeline in `design.md` (bracket
    phrases → word-numbers → percentage → operator phrases, longest-phrase-first).
  - Write `tests/test_expression_parser.py` covering the required conversions: additions,
    subtractions (including "subtract A from B"), multiplication, division, the bracket
    example, `"25 percent of 8500"` → `"(25/100)*8500"`, `"twelve plus sixty"` → `"12 + 60"`,
    `"one hundred twenty five plus fifty"` → `"125 + 50"`.
  - _Demo:_ `pytest tests/test_expression_parser.py` passes; a scratch call chains
    `parser.to_expression` → `engine.calculate` to confirm `"25 percent of 8500"` = `2125` and
    `"one hundred twenty five plus fifty"` = `175`.

- [x] 4. Text-to-speech wrapper (threaded, offline)
  - Implement `voice/text_to_speech.py`: `TextToSpeech` wrapping `pyttsx3`, with `speak`,
    `speak_result`, `speak_error`, running `runAndWait()` on a dedicated worker thread. Guard
    `pyttsx3.init()` failures so TTS failure never crashes the app (logs and becomes a no-op).
  - _Test:_ construct `TextToSpeech(enabled=False)` and assert `speak`/`speak_result` are
    safe no-ops (keeps the test headless/CI-safe).
  - _Demo:_ run a small script that calls `speak_result("208")` and audibly says "The answer is
    208." on Windows.

- [x] 5. Microphone recorder (toggle) + STT interface with faster-whisper
  - Implement `voice/microphone.py`: `MicrophoneError`, `Microphone.start()` /
    `Microphone.stop() -> np.ndarray` using `sounddevice` at 16kHz mono float32, mapping
    stream/device failures to `MicrophoneError`.
  - Implement `voice/speech_to_text.py`: abstract `SpeechToText.transcribe(audio) ->
    str`, and `FasterWhisperSTT` with lazy model loading, one-time-download logging, and
    `SpeechRecognitionError` on empty transcription or model-load failure (with setup
    guidance in the message).
  - _Test:_ a guarded unit test asserts `SpeechToText` is abstract with a `transcribe` method;
    skip/mark real model loading so CI without network/model still passes.
  - _Demo:_ run a script that records ~4 seconds via `start()`/`stop()` toggle, transcribes
    locally with `FasterWhisperSTT`, and prints the recognized text.

- [x] 6. Tkinter GUI shell with typed calculator + status + history
  - Implement `ui/calculator_window.py`: title "🎙️ Voice Calculator", status label, Start/Stop
    Listening toggle button, read-only "You Said"/"Expression" fields, "Result" field, "Speak
    Result"/"Clear" buttons, "Auto-speak result" checkbox bound to `SETTINGS.auto_speak`, a
    typed-input `Entry` + "Calculate" button, and a scrollable/selectable History list.
  - Wire the typed path only for this task: Calculate → `parser.normalize_typed` →
    `engine.calculate` → update Expression/Result/History/status, with friendly error text on
    `InvalidExpressionError`/`DivisionByZeroError`.
  - Implement `app.py` to construct config, logger, engine, parser, tts, and launch the window.
  - _Test:_ a smoke test constructs `CalculatorWindow` (guarded/skipped if no display is
    available) to confirm it builds without error.
  - _Demo:_ run `python app.py`, type `12 + 60 + 47 + 89`, click Calculate → Result shows
    `208`, History shows `12 + 60 + 47 + 89 = 208`; Clear resets the fields.

- [x] 7. Integrate voice pipeline into the GUI on background threads
  - Wire the Start/Stop Listening toggle to run `Microphone` → `SpeechToText` →
    `ExpressionParser.to_expression` → `CalculationEngine.calculate` on a worker thread, with
    every UI update marshalled through `root.after(...)`.
  - Update the status label through each stage (`Listening...` → `Processing speech...` →
    `Calculating...` → `Speaking...` → `Done`), and auto-speak the result via `TextToSpeech`
    when the checkbox is enabled.
  - Catch `MicrophoneError`, `SpeechRecognitionError`, `InvalidExpressionError`,
    `DivisionByZeroError` and display/log the exact friendly messages from `requirements.md`;
    ensure the UI never freezes and never crashes on these errors.
  - _Test:_ a headless integration test injects a fake `SpeechToText` (returns a canned
    string) into the pipeline handler and asserts the resulting expression/result/history
    update is correct, without touching real audio hardware.
  - _Demo:_ launch the app, click Start Listening, say "12 plus 60 plus 47 plus 89", click
    Stop → GUI shows the phrase, `12 + 60 + 47 + 89`, `208`, and speaks "The answer is 208." if
    auto-speak is on.

- [x] 8. AI-mode seam, requirements.txt, README, final test run
  - Add the `ai_mode` flag usage in `app.py`: select `ExpressionParser` (default) vs. a future
    AI-based parser behind the flag; document the extension point in code comments. No
    OpenAI/paid-API code is added now.
  - Write `requirements.txt` listing `faster-whisper`, `sounddevice`, `numpy`, `pyttsx3`, each
    with a one-line comment explaining its purpose (`tkinter`/`ast`/`decimal` are stdlib).
  - Write `README.md`: overview, features, prerequisites, Windows venv install steps, running
    instructions, usage walkthrough, 15+ example voice commands, and troubleshooting for
    microphone, Whisper/model download, sounddevice, and TTS issues.
  - Run the full `pytest` suite and fix any failures; launch the app once to confirm end-to-end
    behavior (typed path at minimum; voice path if hardware/model available in this
    environment).
  - _Test:_ `pytest` (whole suite) passes.
  - _Demo:_ fresh-style run — create venv, `pip install -r requirements.txt`, `python app.py`;
    typed calculation works end-to-end; README steps reproduce the setup.
