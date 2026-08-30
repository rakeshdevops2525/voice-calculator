# Requirements Document - AI Voice Calculator Desktop Application

## Introduction

This document defines the requirements for a Windows desktop application that lets a user
perform calculations by speaking or typing natural mathematical expressions. Speech is
converted to text locally (no paid API), natural-language math phrases are converted into a
safe mathematical expression, the expression is evaluated with correct operator precedence,
and the result is shown in a Tkinter GUI and optionally spoken back to the user. All core
functionality (speech-to-text, calculation, text-to-speech) must work fully offline once the
speech model has been downloaded once.

Requirements are written in EARS-style ("WHEN <trigger>, THE SYSTEM SHALL <behavior>") format
grouped into user stories with acceptance criteria.

---

## Requirement 1: Voice-Driven Calculation

**User Story:** As a user, I want to speak a calculation and have the application understand
and compute it, so that I do not have to type expressions manually.

**Acceptance Criteria:**
1. WHEN the user clicks "Start Listening", THE SYSTEM SHALL begin recording audio from the
   default (or configured) microphone and display status "Listening...".
2. WHEN the user clicks "Stop Listening" (toggle), THE SYSTEM SHALL stop recording and begin
   transcription, displaying status "Processing speech...".
3. WHEN transcription completes, THE SYSTEM SHALL display the recognized text in the
   "You Said" field.
4. WHEN the recognized text is converted to a mathematical expression, THE SYSTEM SHALL
   display it in the "Expression" field.
5. WHEN the expression is evaluated, THE SYSTEM SHALL display the numeric result in the
   "Result" field and append `expression = result` to History.
6. WHEN "Auto-speak result" is enabled, THE SYSTEM SHALL speak "The answer is {result}."
   after computing the result.
7. IF no microphone is available or the audio stream fails to open, THEN THE SYSTEM SHALL
   display "Microphone not available. Please check your microphone." and status "Error",
   without crashing.
8. IF speech cannot be recognized (empty/low-confidence transcription), THEN THE SYSTEM SHALL
   display "Sorry, I couldn't understand the calculation. Please try again."

## Requirement 2: Typed Calculation

**User Story:** As a user, I want to type an expression directly, so that I can calculate
without using voice (for convenience, testing, or accessibility).

**Acceptance Criteria:**
1. WHEN the user types an expression (e.g. `12 + 60 + 47 + 89`) into the input field and
   clicks "Calculate", THE SYSTEM SHALL evaluate it and display the result.
2. WHEN a typed expression is submitted, THE SYSTEM SHALL pass it through the same safe
   evaluator used for voice input (no separate/unsafe code path).
3. WHEN a typed expression contains `%` between two operands (e.g. `10 % 3`), THE SYSTEM
   SHALL treat `%` as the modulo operator.

## Requirement 3: Natural Language Math Parsing

**User Story:** As a user, I want to use natural spoken phrases for operators, so that I can
speak calculations the way I would say them out loud.

**Acceptance Criteria:**
1. WHEN input contains `plus`, `add`, or `added to`, THE SYSTEM SHALL map it to `+`.
2. WHEN input contains `minus`, `subtract`, or `subtracted from`, THE SYSTEM SHALL map it to
   `-`. Specifically, `"subtract A from B"` SHALL produce `B - A`.
3. WHEN input contains `multiply`, `multiplied by`, or `times`, THE SYSTEM SHALL map it to `*`.
4. WHEN input contains `divide`, `divided by`, or `over`, THE SYSTEM SHALL map it to `/`.
5. WHEN input matches the pattern `"X percent of Y"` or `"X percentage of Y"`, THE SYSTEM
   SHALL produce `(X / 100) * Y`.
6. WHEN input contains a trailing `percent` / `percentage` not in an "of" pattern, THE SYSTEM
   SHALL divide the preceding number by 100.
7. WHEN input contains `"open bracket"` / `"open parenthesis"`, THE SYSTEM SHALL map it to `(`;
   WHEN input contains `"close bracket"` / `"close parenthesis"`, THE SYSTEM SHALL map it to `)`.
8. Multi-word operator phrases SHALL be matched before single-word phrases so that, e.g.,
   `"multiplied by"` is not partially matched as some other token.

## Requirement 4: Multiple Operands

**User Story:** As a user, I want to chain any number of operands, so that I am not limited to
two-number calculations.

**Acceptance Criteria:**
1. WHEN a spoken or typed expression contains more than two operands (e.g.
   `"12 plus 60 plus 47 plus 89"`), THE SYSTEM SHALL convert and evaluate all operands,
   producing `12 + 60 + 47 + 89 = 208`.
2. THE SYSTEM SHALL NOT impose an artificial limit of two operands in the parser or evaluator.

## Requirement 5: Parentheses / Brackets

**User Story:** As a user, I want to group parts of an expression, so that I can control
evaluation order explicitly.

**Acceptance Criteria:**
1. WHEN the user says `"open bracket 10 plus 20 close bracket multiplied by 5"`, THE SYSTEM
   SHALL produce `(10 + 20) * 5` and evaluate it to `150`.
2. WHEN the user says `"open parenthesis 100 minus 20 close parenthesis divided by 4"`, THE
   SYSTEM SHALL produce `(100 - 20) / 4`.

## Requirement 6: Mathematical Precedence

**User Story:** As a user, I want standard operator precedence honored, so that results match
normal mathematical rules.

**Acceptance Criteria:**
1. WHEN evaluating `"10 plus 20 multiplied by 5"` (`10 + 20 * 5`), THE SYSTEM SHALL compute
   `110`, not `150`.
2. THE SYSTEM SHALL apply precedence in the order: parentheses, then multiplication/division/
   modulo, then addition/subtraction, matching standard Python/AST operator precedence.

## Requirement 7: Number Recognition (Digits and Words)

**User Story:** As a user, I want to speak numbers either as digits or as words, so that the
app understands me naturally regardless of how speech-to-text renders numbers.

**Acceptance Criteria:**
1. WHEN input contains numeric digits (e.g. `"12 plus 60"`), THE SYSTEM SHALL use them directly.
2. WHEN input contains spoken number words (e.g. `"twelve plus sixty"`), THE SYSTEM SHALL
   convert them to digits before building the expression.
3. WHEN input contains compound number words (e.g. `"one hundred twenty five"`), THE SYSTEM
   SHALL combine them into a single number (`125`).
4. Supported word ranges SHALL include zero through nineteen, tens (twenty, thirty, ... ninety),
   and scale words hundred, thousand, million.
5. Digit tokens SHALL take precedence; word-number conversion is a best-effort secondary pass
   for tokens that are not already numeric.

## Requirement 8: Safe Expression Evaluation

**User Story:** As a user (and as the application owner), I want expressions evaluated safely,
so that malicious input can never execute arbitrary code.

**Acceptance Criteria:**
1. THE SYSTEM SHALL NOT use Python's raw `eval()` or `exec()` on any user-derived string.
2. THE SYSTEM SHALL parse expressions via `ast.parse(expression, mode="eval")` and walk the
   resulting AST, allowing only: `Expression`, `BinOp`, `UnaryOp`, `Add`, `Sub`, `Mult`, `Div`,
   `Mod`, `USub`, `UAdd`, and numeric `Constant` nodes.
3. IF the AST contains any other node type (e.g. `Call`, `Name`, `Attribute`, `Import`,
   `Subscript`), THEN THE SYSTEM SHALL raise an `InvalidExpressionError` and display
   "Invalid mathematical expression." (or the more specific "I couldn't convert that into a
   valid calculation." when parsing/mapping fails upstream).
4. Inputs such as `import os`, `__import__("os")`, and `open("file")` SHALL always be rejected
   and SHALL never be executed.

## Requirement 9: Decimal Numbers and Precision

**User Story:** As a user, I want decimal calculations to be accurate, so that results don't
show floating-point artifacts.

**Acceptance Criteria:**
1. WHEN evaluating `"12.5 plus 10.5"`, THE SYSTEM SHALL return exactly `23` (not
   `22.999999999999996`).
2. WHEN evaluating `"10.5 multiplied by 2"`, THE SYSTEM SHALL return exactly `21`.
3. THE SYSTEM SHALL perform arithmetic using `decimal.Decimal` internally.
4. WHEN displaying a result that has no fractional part, THE SYSTEM SHALL trim trailing zeros
   and the decimal point (e.g. show `208`, not `208.00`).

## Requirement 10: Error Handling

**User Story:** As a user, I want clear, friendly error messages, so that I understand what
went wrong and how to retry.

**Acceptance Criteria:**
1. IF the microphone is unavailable, THEN THE SYSTEM SHALL display "Microphone not available.
   Please check your microphone."
2. IF speech is not recognized, THEN THE SYSTEM SHALL display "Sorry, I couldn't understand
   the calculation. Please try again."
3. IF the parsed text cannot be converted into a valid expression, THEN THE SYSTEM SHALL
   display "I couldn't convert that into a valid calculation."
4. IF an expression divides or takes modulo by zero, THEN THE SYSTEM SHALL display "Cannot
   divide by zero."
5. IF the speech-to-text model fails to load, THEN THE SYSTEM SHALL display a clear error and
   setup instructions, without crashing the application.
6. THE SYSTEM SHALL NOT crash on any of the above conditions; the GUI SHALL remain usable
   after any handled error.

## Requirement 11: Offline Text-to-Speech

**User Story:** As a user, I want to hear the result spoken back, so that I can get the answer
without reading the screen.

**Acceptance Criteria:**
1. THE SYSTEM SHALL use `pyttsx3` (offline, SAPI5 on Windows) for speech output; no network
   call SHALL be required to speak.
2. WHEN a result is computed and "Auto-speak result" is checked, THE SYSTEM SHALL
   automatically speak "The answer is {result}."
3. WHEN the user clicks "Speak Result", THE SYSTEM SHALL speak the current result on demand.
4. WHEN an error occurs, and speech is enabled, THE SYSTEM SHALL optionally speak the error
   message.
5. Speech playback SHALL run on a background thread so the GUI does not freeze while speaking.

## Requirement 12: Calculation History

**User Story:** As a user, I want to see my past calculations in the current session, so that I
can review or reuse them.

**Acceptance Criteria:**
1. WHEN a calculation completes successfully, THE SYSTEM SHALL append
   `"{expression} = {result}"` to a visible History list.
2. THE SYSTEM SHALL allow the user to select and copy text from the History list.
3. THE SYSTEM SHALL allow the user to scroll through History when it exceeds the visible area.
4. WHEN the user clicks "Clear", THE SYSTEM SHALL clear the current fields; a separate history
   clear action MAY be provided to clear History specifically.

## Requirement 13: Keyboard/Typed Calculator Mode

**User Story:** As a developer/tester or user without a microphone, I want a typed input path,
so that I can use and test the calculator without voice.

**Acceptance Criteria:**
1. THE SYSTEM SHALL provide a text entry field and "Calculate" button independent of voice
   input.
2. Typed input SHALL go through the same `CalculationEngine` as voice input, ensuring
   consistent safety and behavior.

## Requirement 14: Status Indicator

**User Story:** As a user, I want to see what the application is currently doing, so that I
know whether it's listening, processing, or done.

**Acceptance Criteria:**
1. THE SYSTEM SHALL display one of: `Ready`, `Listening...`, `Processing speech...`,
   `Calculating...`, `Speaking...`, `Done`, `Error` at all times.
2. Status changes SHALL be driven by actual pipeline stage transitions, not fixed timers.

## Requirement 15: Configuration

**User Story:** As a user/developer, I want key behaviors configurable in one place, so that I
can tune the app without editing multiple files.

**Acceptance Criteria:**
1. THE SYSTEM SHALL centralize configuration (Whisper model size, language, microphone device,
   TTS enabled, auto-speak default, window size, audio-saving flag) in `config/settings.py`.
2. Default language SHALL be English (`en`).
3. Configuration SHALL be structured so Hindi/Hinglish support can be added later without
   restructuring the module.

## Requirement 16: Local Speech-to-Text Model

**User Story:** As a user, I want speech recognition to work offline after initial setup, so
that I don't depend on a paid cloud API.

**Acceptance Criteria:**
1. THE SYSTEM SHALL use `faster-whisper` as the default local speech-to-text engine, with
   model size configurable (default `"base"`) and language configurable (default `"en"`).
2. WHEN the model is used for the first time, THE SYSTEM SHALL inform the user (via log and/or
   status) that a one-time model download may occur.
3. AFTER the model is cached locally, THE SYSTEM SHALL perform speech recognition without any
   external network call.
4. THE SYSTEM SHALL expose speech-to-text behind a `SpeechToText` interface so the engine can
   be swapped without changing the rest of the app.

## Requirement 17: Performance and Responsiveness

**User Story:** As a user, I want the application to stay responsive, so that recording,
transcribing, and speaking never freeze the window.

**Acceptance Criteria:**
1. THE SYSTEM SHALL perform microphone recording, transcription, calculation, and speech
   synthesis on background threads.
2. THE SYSTEM SHALL marshal all UI updates from background threads back to the main thread
   (e.g. via `root.after(...)`) since Tkinter is not thread-safe.
3. THE SYSTEM SHALL surface background worker errors to the UI safely (caught and displayed,
   not raised across the thread boundary uncaught).

## Requirement 18: Logging

**User Story:** As a developer, I want application logs, so that I can diagnose issues without
exposing sensitive data.

**Acceptance Criteria:**
1. THE SYSTEM SHALL write logs to `logs/app.log`, including startup, microphone errors, speech
   recognition errors, parsing errors, and calculation errors.
2. THE SYSTEM SHALL NOT log raw audio data.
3. THE SYSTEM SHALL NOT persist microphone recordings to disk unless a configuration flag
   explicitly enables it.

## Requirement 19: Testing

**User Story:** As a developer, I want automated tests for the core logic, so that I can trust
the calculator and parser behave correctly.

**Acceptance Criteria:**
1. THE SYSTEM SHALL include unit tests covering: multi-operand addition, subtraction,
   multiplication, division, mixed precedence, parentheses, percentage, decimals, division by
   zero, invalid expressions, and malicious input rejection.
2. THE SYSTEM SHALL include unit tests covering natural-language-to-expression conversion for
   the required example phrases.
3. Tests SHALL be runnable via `pytest` without requiring a microphone, audio hardware, or
   network access.

## Requirement 20: Documentation and Dependencies

**User Story:** As a new user/developer, I want clear setup docs and a minimal dependency list,
so that I can install and run the app easily on Windows.

**Acceptance Criteria:**
1. THE SYSTEM SHALL include a `requirements.txt` listing only necessary dependencies, each with
   a comment explaining its purpose.
2. THE SYSTEM SHALL include a `README.md` covering overview, features, prerequisites,
   installation (venv on Windows), running, usage steps, at least 15 example voice commands,
   and troubleshooting (microphone, Whisper, sounddevice, TTS).
3. THE SYSTEM SHALL include a `.gitignore` excluding virtual environments, `__pycache__`,
   `logs/`, downloaded model caches, and any optional saved recordings.

## Requirement 21: Future AI Extension Seam

**User Story:** As a developer, I want a clean seam for future LLM-based parsing, so that
adding AI capability later doesn't require rewriting the app.

**Acceptance Criteria:**
1. THE SYSTEM SHALL expose calculation behind a `CalculationEngine.calculate(expression: str)`
   interface and transcription behind a `SpeechToText.transcribe(audio)` interface.
2. THE SYSTEM SHALL provide an `AI_MODE` configuration flag (default `OFF`) that selects between
   the local deterministic `ExpressionParser` and a future AI-based parser, without requiring
   changes to the UI or `CalculationEngine`.
3. WHEN `AI_MODE` is `OFF` (default), THE SYSTEM SHALL require no API key and SHALL perform all
   processing locally.
4. IF an optional AI/OpenAI integration is added in the future, THEN it SHALL be implemented as
   a clearly separated, disabled-by-default module that never runs unless explicitly configured.

## Requirement 22: Acceptance Criteria Summary

**User Story:** As the project owner, I want a clear definition of "done", so that I can verify
the delivered application meets the original goal.

**Acceptance Criteria:**
1. Typed `12 + 60 + 47 + 89` SHALL produce `208`.
2. Spoken `"12 plus 60 plus 47 plus 89"` SHALL produce `208` and, if auto-speak is on, THE
   SYSTEM SHALL say "The answer is 208."
3. THE SYSTEM SHALL support more than two operands.
4. THE SYSTEM SHALL correctly apply mixed-operator precedence.
5. THE SYSTEM SHALL support spoken parentheses.
6. THE SYSTEM SHALL work offline for STT, calculation, and TTS once the model is cached.
7. THE SYSTEM SHALL NOT use unsafe `eval()`.
8. THE SYSTEM SHALL provide a usable Tkinter GUI.
9. Unit tests SHALL pass via `pytest`.
10. README SHALL contain complete setup and usage instructions.
