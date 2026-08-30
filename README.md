# AI Voice Calculator

A Windows desktop calculator you can talk to. Speak a calculation, and the application
transcribes your speech locally, turns the natural-language math into a real expression,
evaluates it safely, shows the result in a Tkinter window, and can read the answer back to you.

## Project Overview

The app wires five separated concerns into one pipeline:

```
Voice → Microphone → Speech-to-Text → Expression Parser → Calculation Engine → GUI + Text-to-Speech
Typed → Expression Parser (normalize) → Calculation Engine → GUI + Text-to-Speech
```

Speech recognition uses `faster-whisper` running on your own machine. Speech output uses
`pyttsx3` through the Windows SAPI5 voices already installed on the system. Arithmetic is
evaluated by walking a restricted Python AST over `decimal.Decimal` values. After the Whisper
model has been downloaded once, speech-to-text, calculation, and speech output all work fully
offline.

Say *"12 plus 60 plus 47 plus 89"* and you get **208**, spoken back as *"The answer is 208."*

## Features

- **Voice input** — toggle recording with a single button, speak your calculation, stop, and the
  app transcribes it locally.
- **Typed input** — a text field plus a **Calculate** button for when you would rather type, have
  no microphone, or want to test quickly.
- **Multi-operand support** — chain as many operands as you like; there is no two-number limit
  (`12 + 60 + 47 + 89` → `208`).
- **Correct operator precedence** — parentheses first, then `*` `/` `%`, then `+` `-`. So
  `10 plus 20 multiplied by 5` is `110`, not `150`.
- **Spoken brackets** — say *"open bracket"* / *"close bracket"* or *"open parenthesis"* /
  *"close parenthesis"* to group parts of an expression explicitly.
- **Percentages** — *"25 percent of 8500"* becomes `(25/100)*8500` → `2125`. A trailing
  *"percent"* with no *"of"* divides the preceding number by 100.
- **Numbers as digits or words** — `"12 plus 60"` and `"twelve plus sixty"` both work, including
  compound words like *"one hundred twenty five"* → `125`.
- **Decimal accuracy** — arithmetic runs on `decimal.Decimal`, so `12.5 + 10.5` is exactly `23`,
  never `22.999999999999996`. Results with no fractional part display as `208`, not `208.00`.
- **Safe evaluation** — expressions are parsed into an AST and only arithmetic nodes are allowed.
  Python's raw `eval()` is never used.
- **Offline text-to-speech** — results are spoken through Windows SAPI5 voices with no network
  call. There is a **Speak Result** button for on-demand playback.
- **Auto-speak toggle** — an *"Auto-speak result"* checkbox; when enabled the app announces
  *"The answer is 208."* automatically after each calculation.
- **Calculation history** — every successful calculation is appended as `expression = result` to a
  scrollable, selectable history list for the current session.
- **Status indicator** — always shows one of `Ready`, `Listening...`, `Processing speech...`,
  `Calculating...`, `Speaking...`, `Done`, `Error`, driven by real pipeline stages rather than
  timers.
- **Logging** — startup and error diagnostics are written to `logs/app.log`. Raw audio is never
  logged, and recordings are not persisted to disk.
- **Configurable settings** — model size, language, microphone device, TTS behavior, and window
  size all live in one place: `config/settings.py`.
- **AI-mode seam** — an `ai_mode` flag (default `False`) reserved as the injection point for a
  future optional LLM-based parser. Nothing about the current version needs an API key or a paid
  service.

## Prerequisites

- **Python 3.11 or newer.** Note the wheel caveat: on very new interpreters such as Python 3.14,
  some dependencies may not yet publish prebuilt wheels, which forces a source build and can fail
  without a compiler toolchain. **Python 3.11 or 3.12 is the safest choice.**
- **Windows.** Text-to-speech goes through the Windows SAPI5 voice drivers.
- **A working microphone** that Windows recognizes, if you want to use voice input. The typed
  input path works without one.
- **Tkinter**, which ships with the official Python installer for Windows. No extra install step.
- **Internet access is required only once**, for the initial Whisper model download (about 150 MB
  for the default `base` model). Everything afterwards runs offline.

## Installation

Open **Windows PowerShell** and run:

```powershell
cd C:\Users\Unthinkable-lap\Desktop\voice_calculator
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Notes on activation:

- In **PowerShell**, use `.\venv\Scripts\Activate.ps1` (as shown above).
- In **cmd.exe**, use `venv\Scripts\activate` instead.
- If PowerShell blocks the activation script with an execution-policy error, allow it for the
  current session only:

  ```powershell
  Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
  ```

## Running

With the virtual environment active:

```powershell
python app.py
```

## Usage

1. **Launch the app** with `python app.py`. The status indicator reads `Ready`.
2. **Click "Start Listening".** Recording begins and the status changes to `Listening...`.
3. **Speak your calculation**, for example *"twelve plus sixty plus forty seven plus eighty nine"*.
4. **Click the button again to stop.** Recording is toggle-style, so it keeps listening until you
   stop it. The status changes to `Processing speech...`.
5. **View the recognized text** in the **You Said** field to confirm what was heard.
6. **View the generated expression** in the **Expression** field, for example `12 + 60 + 47 + 89`.
7. **View the result** in the **Result** field, for example `208`.
8. **Hear the answer.** With *"Auto-speak result"* checked, the app says *"The answer is 208."*
   You can also press **Speak Result** at any time to replay the current answer.
9. **Or use the typed field instead.** Type an expression such as `12 + 60 + 47 + 89` and click
   **Calculate**. Typed input goes through exactly the same safe evaluator as voice input.
10. **Review History.** Each successful calculation is appended as `expression = result`. Scroll
    it, and select text to copy. **Clear** resets the current fields.

## Example Voice Commands

```text
"12 plus 60"                                                    → 72
"12 plus 60 plus 47 plus 89"                                    → 208
"100 minus 25 plus 10"                                          → 85
"9 multiplied by 8"                                             → 72
"144 divided by 12"                                             → 12
"10 plus 20 multiplied by 5"                                    → 110   (precedence: 20*5 first)
"open bracket 10 plus 20 close bracket multiplied by 5"         → 150   (brackets override)
"open parenthesis 100 minus 20 close parenthesis divided by 4"  → 20
"25 percent of 8500"                                            → 2125
"15 percent of 1000 plus 50"                                    → 200
"twelve plus sixty"                                             → 72
"one hundred twenty five plus fifty"                            → 175
"12.5 plus 10.5"                                                → 23
"10.5 multiplied by 2"                                          → 21
"subtract 20 from 100"                                          → 80
"add 10 and 20"                                                 → 30
"7 times 6"                                                     → 42
"81 over 9"                                                     → 9
"thirty divided by four"                                        → 7.5
"5 percent"                                                     → 0.05
```

Compare the sixth and seventh examples: without brackets, multiplication binds tighter than
addition, so `10 + 20 * 5` is `110`. Spoken brackets force the addition first, giving `150`.

## Configuration

All options live in `config/settings.py` as fields on the `Settings` dataclass. Other modules
import the shared `SETTINGS` instance, so editing this one file changes behavior app-wide.

| Option | Default | What it does |
| --- | --- | --- |
| `whisper_model` | `"base"` | faster-whisper model size. `"base"` is roughly a 150 MB one-time download. Use `"tiny"` on limited hardware for speed at some cost in accuracy; larger sizes are more accurate and slower. |
| `language` | `"en"` | Speech recognition language code. English today; structured so other languages such as Hindi/Hinglish can be added later without restructuring the module. |
| `mic_device` | `None` | sounddevice input device index. `None` uses the Windows default microphone. Set an integer to pin a specific device. |
| `tts_enabled` | `True` | Master switch for text-to-speech. When `False`, the app runs silently and everything else still works. |
| `auto_speak` | `False` | Default state of the *"Auto-speak result"* checkbox. When on, each result is announced as *"The answer is {result}."* |
| `window_width` | `560` | Initial Tkinter window width in pixels. |
| `window_height` | `640` | Initial Tkinter window height in pixels. |
| `save_audio` | `False` | When `False` (default), microphone recordings are never written to disk. Set `True` only if you deliberately want captured audio persisted. |
| `ai_mode` | `False` | Reserved seam for a future optional LLM-based parser. With the default `False`, parsing is local and deterministic, and no API key is required. |

## Running Tests

The unit tests cover the calculation engine and the natural-language expression parser. They need
no microphone, no audio hardware, and no network access.

```powershell
pytest
```

For more detail, or to run a single suite:

```powershell
pytest -v
pytest tests/test_calculator.py
```

## Troubleshooting

### "No sound was detected from the microphone."

The recording succeeded but contained no audible signal, so there was nothing for
speech recognition to work with. This is a microphone problem, not a phrasing problem.

Run the built-in diagnostic, and speak while it records:

```powershell
python check_microphone.py
```

It lists every input device Python can see and reports the measured signal level. A
healthy microphone peaks above `0.05` while you talk; ambient room noise alone sits
around `0.002`-`0.02`. A peak near zero means no audio is arriving at all, so check:

1. **Settings > Privacy & security > Microphone** - microphone access on, and desktop
   apps allowed to use it.
2. **Settings > System > Sound > Input** - correct device selected, not muted, input
   volume up. Speak and confirm the level meter moves.
3. If the diagnostic lists your microphone but it is not the default, set `mic_device`
   to that index in `config/settings.py`.
4. Close any other application that may be holding the microphone exclusively.

### Microphone not detected / "Microphone not available. Please check your microphone."

- Check Windows microphone privacy settings: **Settings → Privacy & security → Microphone**.
  Make sure microphone access is on, and that desktop apps are allowed to use it.
- Confirm a default recording device is set and not muted: **Settings → System → Sound → Input**.
  Speak and watch the input level move.
- List the devices Python can actually see:

  ```powershell
  python -c "import sounddevice; print(sounddevice.query_devices())"
  ```

  If your microphone appears in that list but is not the default, set `mic_device` in
  `config/settings.py` to the index shown for it.
- Close other apps that may be holding exclusive control of the microphone, then relaunch.
- The typed input field works with no microphone at all, so you can keep using the calculator
  while sorting this out.

### Whisper model download or loading failures

- The first run needs internet access **once** to fetch the model. After it is cached locally, no
  network access is required.
- The default `base` model is roughly 150 MB. Make sure there is enough free disk space on the
  drive holding your user profile, where the model cache is stored.
- On limited hardware or a slow connection, switch to a smaller model by setting
  `whisper_model = "tiny"` in `config/settings.py`.
- Behind a corporate proxy or firewall, the download can silently stall or fail. Configure your
  proxy in the shell before launching:

  ```powershell
  $env:HTTPS_PROXY = "http://your-proxy-host:port"
  ```

  Alternatively, run the first download on an unrestricted network so the model gets cached.
- If loading still fails, the app reports the error and stays usable; check `logs/app.log` for the
  underlying message, and use the typed input path meanwhile.

### `sounddevice` install or import problems on Windows

- `pip install sounddevice` failing usually means no prebuilt wheel is available for your exact
  Python version. This is the most common symptom on very new interpreters such as Python 3.14.
  Recreate the virtual environment with Python 3.11 or 3.12 and reinstall.
- `sounddevice` relies on the PortAudio library, which its wheels normally bundle. An
  `OSError` about a missing PortAudio library on import means the bundled binary was not
  installed, so reinstall cleanly:

  ```powershell
  pip uninstall -y sounddevice
  pip install --no-cache-dir --force-reinstall sounddevice
  ```
- Make sure you are installing into the activated virtual environment. Verify with:

  ```powershell
  python -c "import sys; print(sys.executable)"
  ```

### Text-to-speech silent or failing

- `pyttsx3` speaks through Windows SAPI5, so at least one SAPI5 voice must be installed. Check
  **Settings → Time & language → Speech**, and confirm a voice is present and previews correctly.
- Verify system volume and that the correct output device is selected.
- If TTS initialization fails, the app logs it and disables speech only. Calculation, the GUI, and
  history all keep working, so a broken voice driver never blocks you.
- To turn speech off deliberately, set `tts_enabled = False` in `config/settings.py`, or just
  uncheck *"Auto-speak result"*.

### "Invalid mathematical expression." / "I couldn't convert that into a valid calculation."

- Some words in the input could not be mapped to arithmetic. Rephrase using the supported
  vocabulary: `plus`, `add`, `added to`, `minus`, `subtract`, `subtracted from`, `multiply`,
  `multiplied by`, `times`, `divide`, `divided by`, `over`, `percent` / `percentage`, and
  `open` / `close` `bracket` / `parenthesis`.
- Check the **You Said** field first. Speech-to-text may simply have misheard a word, in which
  case the fix is to speak more slowly or move closer to the microphone, not to change wording.
- Only `+ - * / % ( )` with integers and decimals are supported. Functions, variables, and names
  are rejected by design.
- When in doubt, type the expression into the input field and click **Calculate**.
- "Cannot divide by zero." means exactly that: the expression divided or took a modulo by zero.

## Project Structure

```
voice_calculator/
├── app.py                      # entry point: wires config, logger, and UI together
├── check_microphone.py         # diagnostic: lists input devices, measures signal level
├── requirements.txt            # third-party dependencies, each with a rationale comment
├── README.md                   # this file
├── .gitignore
├── config/
│   └── settings.py             # centralized Settings dataclass + SETTINGS singleton
├── ui/
│   ├── __init__.py
│   └── calculator_window.py    # Tkinter GUI, threading glue, status, history
├── voice/
│   ├── __init__.py
│   ├── microphone.py           # sounddevice toggle recorder -> float32 buffer
│   ├── speech_to_text.py       # SpeechToText interface + faster-whisper implementation
│   └── text_to_speech.py       # TextToSpeech wrapper over pyttsx3 (threaded)
├── calculator/
│   ├── __init__.py
│   ├── expression_parser.py    # natural language + word-numbers -> expression string
│   ├── calculator_engine.py    # CalculationEngine: safe AST evaluation on Decimal
│   └── pipeline.py             # CalculationPipeline: composes STT + parser + engine
├── utils/
│   ├── __init__.py
│   └── logger.py               # logging setup -> logs/app.log
├── tests/
│   ├── __init__.py
│   ├── test_calculator.py
│   ├── test_expression_parser.py
│   ├── test_pipeline_integration.py
│   ├── test_voice_input.py
│   ├── test_text_to_speech.py
│   ├── test_gui_smoke.py
│   └── test_scaffold.py
└── logs/
    └── app.log                 # created at runtime
```

## Security Note

User input is never executed as code.

- **Python's raw `eval()` (and `exec()`) is never used** on any user-derived string, whether it
  came from speech or from the typed field.
- Expressions are parsed with `ast.parse(expression, mode="eval")` and the resulting tree is
  walked node by node. **Only arithmetic AST nodes are permitted:** `Expression`, `BinOp`,
  `UnaryOp`, the operators `Add`, `Sub`, `Mult`, `Div`, `Mod`, `USub`, `UAdd`, and numeric
  `Constant` nodes.
- **Anything else is rejected**, including `Call`, `Name`, `Attribute`, `Import`, and `Subscript`
  nodes. Malicious input such as `import os`, `__import__("os")`, or `open("file")` raises an
  invalid-expression error and is reported as a friendly message. It is never evaluated.
- Voice and typed input share this single evaluator, so there is no second, less careful code path.
- Recordings are not persisted (`save_audio` defaults to `False`) and raw audio is never written to
  `logs/app.log`.

## Known Limitations & Future Improvements

- **English only for now.** `language` defaults to `"en"`, and the natural-language vocabulary is
  English. The configuration and parser are structured so Hindi/Hinglish support can be added
  through `language` without restructuring the modules.
- **Toggle recording, not automatic silence detection.** You click to start and click again to
  stop. Automatic voice-activity detection that ends the recording when you stop speaking would be
  a natural improvement.
- **`ai_mode` is reserved but not implemented.** The flag and the injection point exist, but the
  LLM-based parser does not. The current version is entirely local and needs no API key.
- **History is session-only.** Closing the window discards it. Optional JSON persistence across
  sessions is a possible future addition.
- **First-run latency.** The initial Whisper model download (about 150 MB for `base`) plus the
  first model load make the very first transcription noticeably slower than later ones.
- **Limited operator set.** Only `+ - * / % ( )` with integers and decimals. Powers, roots, and
  trigonometric functions are not supported.
- **Windows-focused.** Text-to-speech depends on SAPI5, so the speech output path is specific to
  Windows.
