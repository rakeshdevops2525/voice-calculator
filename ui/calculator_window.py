"""Tkinter GUI for the Voice Calculator.

The window is a thin renderer over :class:`calculator.pipeline.CalculationPipeline`.
All slow work (recording, transcription, evaluation, speech) happens on background
threads. Tkinter is not thread-safe, and even ``root.after`` must not be called from
a worker thread, so workers push closures onto a :class:`queue.Queue` and the main
thread drains that queue from a recurring ``after`` callback it schedules itself.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable

from calculator.calculator_engine import (
    CalculationEngine,
    CalculationError,
    DivisionByZeroError,
    InvalidExpressionError,
)
from calculator.expression_parser import ExpressionParser
from calculator.pipeline import CalculationPipeline, PipelineResult
from config.settings import SETTINGS
from utils.logger import get_logger
from voice.microphone import Microphone, MicrophoneError
from voice.speech_to_text import FasterWhisperSTT, SpeechRecognitionError, SpeechToText
from voice.text_to_speech import TextToSpeech

logger = get_logger(__name__)

# Status strings required by the spec.
STATUS_READY = "Ready"
STATUS_LISTENING = "Listening..."
STATUS_PROCESSING = "Processing speech..."
STATUS_CALCULATING = "Calculating..."
STATUS_SPEAKING = "Speaking..."
STATUS_DONE = "Done"
STATUS_ERROR = "Error"

#: How often the main thread drains the UI update queue, in milliseconds.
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


class CalculatorWindow:
    """The main application window.

    Dependencies are injected so the window can be built against fakes in tests and
    so the AI-mode seam lives at the composition point rather than inside the widgets.

    Args:
        root: The Tk root window.
        engine: Safe expression evaluator.
        parser: Natural language to expression converter.
        tts: Text-to-speech output.
        mic_factory: Callable returning a :class:`Microphone`. Called lazily on the
            first recording so a missing audio stack cannot break startup.
        stt_factory: Callable returning a :class:`SpeechToText`. Called lazily on the
            first recording so no model is loaded at startup.
    """

    def __init__(
        self,
        root: tk.Tk,
        engine: CalculationEngine | None = None,
        parser: ExpressionParser | None = None,
        tts: TextToSpeech | None = None,
        mic_factory: Callable[[], Microphone] | None = None,
        stt_factory: Callable[[], SpeechToText] | None = None,
    ) -> None:
        self._root = root
        self._engine = engine or CalculationEngine()
        self._parser = parser or ExpressionParser()
        self._tts = tts or TextToSpeech(enabled=SETTINGS.tts_enabled)
        self._mic_factory = mic_factory or (lambda: Microphone(device=SETTINGS.mic_device))
        self._stt_factory = stt_factory or (
            lambda: FasterWhisperSTT(model_size=SETTINGS.whisper_model, language=SETTINGS.language)
        )

        self._mic: Microphone | None = None
        self._stt: SpeechToText | None = None
        self._pipeline: CalculationPipeline | None = None
        self._is_listening = False
        self._current_result_text = ""

        # Worker threads never touch a widget directly; they enqueue closures here
        # and the main thread runs them from _pump_ui_queue.
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._closed = False

        self._build_window()
        self._build_widgets()
        self._set_status(STATUS_READY)
        self._pump_ui_queue()
        logger.info("Voice Calculator window ready.")

    # --- Construction ----------------------------------------------------

    def _build_window(self) -> None:
        self._root.title("🎙️ Voice Calculator")
        self._root.geometry(f"{SETTINGS.window_width}x{SETTINGS.window_height}")
        self._root.minsize(480, 560)
        self._root.columnconfigure(0, weight=1)

    def _build_widgets(self) -> None:
        container = ttk.Frame(self._root, padding=14)
        container.grid(row=0, column=0, sticky="nsew")
        container.columnconfigure(0, weight=1)
        self._root.rowconfigure(0, weight=1)

        header = ttk.Label(container, text="🎙️  Voice Calculator", font=("Segoe UI", 17, "bold"))
        header.grid(row=0, column=0, sticky="w", pady=(0, 12))

        # Status row
        status_row = ttk.Frame(container)
        status_row.grid(row=1, column=0, sticky="ew")
        ttk.Label(status_row, text="Microphone Status:", font=("Segoe UI", 9)).pack(side="left")
        self._status_var = tk.StringVar(value=STATUS_READY)
        self._status_label = ttk.Label(
            status_row, textvariable=self._status_var, font=("Segoe UI", 9, "bold")
        )
        self._status_label.pack(side="left", padx=(6, 0))

        # Listen toggle
        self._listen_button = ttk.Button(
            container, text="🎤  Start Listening", command=self._on_toggle_listening
        )
        self._listen_button.grid(row=2, column=0, sticky="ew", pady=(12, 4), ipady=6)

        self._you_said_text = self._add_readonly_field(container, "You Said:", row=3, height=2)
        self._expression_text = self._add_readonly_field(container, "Expression:", row=5, height=2)

        ttk.Label(container, text="Result:", font=("Segoe UI", 9, "bold")).grid(
            row=7, column=0, sticky="w", pady=(10, 2)
        )
        self._result_var = tk.StringVar(value="")
        result_label = ttk.Label(
            container,
            textvariable=self._result_var,
            font=("Segoe UI", 22, "bold"),
            anchor="center",
            relief="solid",
            borderwidth=1,
            padding=10,
        )
        result_label.grid(row=8, column=0, sticky="ew")

        # Action buttons + auto-speak
        actions = ttk.Frame(container)
        actions.grid(row=9, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(actions, text="🔊  Speak Result", command=self._on_speak_result).pack(side="left")
        ttk.Button(actions, text="🗑️  Clear", command=self._on_clear).pack(side="left", padx=(8, 0))

        self._auto_speak_var = tk.BooleanVar(value=SETTINGS.auto_speak)
        ttk.Checkbutton(
            actions,
            text="Speak result automatically",
            variable=self._auto_speak_var,
            command=self._on_auto_speak_toggle,
        ).pack(side="right")

        # Typed calculator
        ttk.Label(container, text="Or type an expression:", font=("Segoe UI", 9, "bold")).grid(
            row=10, column=0, sticky="w", pady=(14, 2)
        )
        typed_row = ttk.Frame(container)
        typed_row.grid(row=11, column=0, sticky="ew")
        typed_row.columnconfigure(0, weight=1)
        self._typed_var = tk.StringVar()
        typed_entry = ttk.Entry(typed_row, textvariable=self._typed_var, font=("Consolas", 11))
        typed_entry.grid(row=0, column=0, sticky="ew", ipady=3)
        typed_entry.bind("<Return>", lambda _event: self._on_calculate_typed())
        ttk.Button(typed_row, text="Calculate", command=self._on_calculate_typed).grid(
            row=0, column=1, padx=(8, 0)
        )

        # History
        history_header = ttk.Frame(container)
        history_header.grid(row=12, column=0, sticky="ew", pady=(16, 2))
        ttk.Label(history_header, text="History", font=("Segoe UI", 9, "bold")).pack(side="left")
        ttk.Button(history_header, text="Clear History", command=self._on_clear_history).pack(
            side="right"
        )

        history_frame = ttk.Frame(container)
        history_frame.grid(row=13, column=0, sticky="nsew")
        history_frame.columnconfigure(0, weight=1)
        history_frame.rowconfigure(0, weight=1)
        container.rowconfigure(13, weight=1)

        scrollbar = ttk.Scrollbar(history_frame, orient="vertical")
        self._history_text = tk.Text(
            history_frame,
            height=6,
            font=("Consolas", 10),
            yscrollcommand=scrollbar.set,
            state="disabled",
            wrap="none",
        )
        scrollbar.config(command=self._history_text.yview)
        self._history_text.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

    def _add_readonly_field(
        self, parent: ttk.Frame, label: str, row: int, height: int
    ) -> tk.Text:
        """Add a labelled, selectable but non-editable text field."""
        ttk.Label(parent, text=label, font=("Segoe UI", 9, "bold")).grid(
            row=row, column=0, sticky="w", pady=(10, 2)
        )
        widget = tk.Text(parent, height=height, font=("Consolas", 10), wrap="word")
        widget.configure(state="disabled")
        widget.grid(row=row + 1, column=0, sticky="ew")
        return widget

    # --- Event handlers --------------------------------------------------

    def _on_toggle_listening(self) -> None:
        """Start recording, or stop and process what was recorded."""
        if not self._is_listening:
            self._start_listening()
        else:
            self._stop_listening_and_process()

    def _start_listening(self) -> None:
        try:
            if self._mic is None:
                self._mic = self._mic_factory()
            self._mic.start()
        except MicrophoneError as exc:
            self._show_error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - never let startup issues crash the UI.
            logger.exception("Unexpected error starting the microphone: %s", exc)
            self._show_error("Microphone not available. Please check your microphone.")
            return

        self._is_listening = True
        self._listen_button.config(text="⏹  Stop Listening")
        self._set_status(STATUS_LISTENING)
        self._set_field(self._you_said_text, "")
        self._set_field(self._expression_text, "")
        self._result_var.set("")

    def _stop_listening_and_process(self) -> None:
        self._is_listening = False
        self._listen_button.config(text="🎤  Start Listening", state="disabled")
        self._set_status(STATUS_PROCESSING)
        threading.Thread(target=self._voice_worker, name="voice-pipeline", daemon=True).start()

    def _on_calculate_typed(self) -> None:
        typed = self._typed_var.get().strip()
        if not typed:
            return
        self._set_status(STATUS_CALCULATING)
        threading.Thread(
            target=self._typed_worker, args=(typed,), name="typed-calc", daemon=True
        ).start()

    def _on_speak_result(self) -> None:
        if not self._current_result_text:
            return
        self._set_status(STATUS_SPEAKING)
        self._tts.speak_result(self._current_result_text)
        self._root.after(400, lambda: self._set_status(STATUS_DONE))

    def _on_clear(self) -> None:
        self._set_field(self._you_said_text, "")
        self._set_field(self._expression_text, "")
        self._result_var.set("")
        self._typed_var.set("")
        self._current_result_text = ""
        self._set_status(STATUS_READY)

    def _on_clear_history(self) -> None:
        self._history_text.configure(state="normal")
        self._history_text.delete("1.0", "end")
        self._history_text.configure(state="disabled")

    def _on_auto_speak_toggle(self) -> None:
        SETTINGS.auto_speak = bool(self._auto_speak_var.get())
        logger.info("Auto-speak set to %s.", SETTINGS.auto_speak)

    # --- Background workers ----------------------------------------------

    def _voice_worker(self) -> None:
        """Record -> transcribe -> parse -> calculate, off the UI thread."""
        try:
            assert self._mic is not None
            audio = self._mic.stop()
            self._post(self._set_status, STATUS_CALCULATING)
            result = self._get_pipeline().from_audio(audio)
        except (MicrophoneError, SpeechRecognitionError, CalculationError) as exc:
            logger.warning("Voice pipeline failed: %s", exc)
            # Show the transcript when we have one, so the user can see what was
            # heard and decide whether to rephrase or just retry.
            self._post(
                self._show_error,
                str(exc),
                getattr(exc, "recognized_text", ""),
                getattr(exc, "expression", ""),
            )
            return
        except Exception as exc:  # noqa: BLE001 - a worker crash must not kill the UI.
            logger.exception("Unexpected error in the voice pipeline: %s", exc)
            self._post(self._show_error, "Something went wrong. Please try again.")
            return
        finally:
            self._post(lambda: self._listen_button.config(state="normal"))

        self._post(self._render_result, result)

    def _typed_worker(self, typed: str) -> None:
        """Evaluate typed input off the UI thread."""
        try:
            result = self._get_pipeline().from_typed(typed)
        except DivisionByZeroError as exc:
            self._post(self._show_error, str(exc))
            return
        except InvalidExpressionError:
            self._post(self._show_error, "Invalid mathematical expression.")
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected error calculating typed input: %s", exc)
            self._post(self._show_error, "Something went wrong. Please try again.")
            return

        self._post(self._render_result, result)

    def _get_pipeline(self) -> CalculationPipeline:
        """Build the pipeline on first use so no model loads at startup."""
        if self._pipeline is None:
            if self._stt is None:
                self._stt = self._stt_factory()
            self._pipeline = CalculationPipeline(self._engine, self._parser, self._stt)
        return self._pipeline

    # --- Rendering (main thread only) ------------------------------------

    def _render_result(self, result: PipelineResult) -> None:
        """Display a successful calculation and optionally speak it."""
        if result.recognized_text:
            self._set_field(self._you_said_text, result.recognized_text)
        self._set_field(self._expression_text, result.expression)
        self._result_var.set(result.result_text)
        self._current_result_text = result.result_text
        self._append_history(result.history_entry)

        if self._auto_speak_var.get():
            self._set_status(STATUS_SPEAKING)
            self._tts.speak_result(result.result_text)
            self._root.after(400, lambda: self._set_status(STATUS_DONE))
        else:
            self._set_status(STATUS_DONE)

    def _show_error(
        self, message: str, recognized_text: str = "", expression: str = ""
    ) -> None:
        """Display a friendly error message and reset the listening state.

        Args:
            message: The friendly error text to show and optionally speak.
            recognized_text: Transcript to keep in "You Said", when available.
            expression: The expression we attempted, appended for context so the
                user can see how their words were interpreted.
        """
        self._is_listening = False
        self._listen_button.config(text="🎤  Start Listening", state="normal")
        self._result_var.set("—")
        if recognized_text:
            self._set_field(self._you_said_text, recognized_text)
        detail = f"{message}\n(tried: {expression})" if expression else message
        self._set_field(self._expression_text, detail)
        self._set_status(STATUS_ERROR)
        if self._auto_speak_var.get():
            self._tts.speak_error(message)

    def _set_status(self, status: str) -> None:
        self._status_var.set(status)
        color = _STATUS_COLORS.get(status)
        if color:
            self._status_label.configure(foreground=color)

    @staticmethod
    def _set_field(widget: tk.Text, value: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        if value:
            widget.insert("1.0", value)
        widget.configure(state="disabled")

    def _append_history(self, entry: str) -> None:
        self._history_text.configure(state="normal")
        self._history_text.insert("end", entry + "\n")
        self._history_text.see("end")
        self._history_text.configure(state="disabled")

    def _post(self, func: Callable[..., None], *args: object) -> None:
        """Hand ``func`` to the main thread for execution.

        Safe to call from any thread: this only touches a ``queue.Queue``. Widget
        access happens later, on the main thread, inside :meth:`_pump_ui_queue`.
        """
        self._ui_queue.put(lambda: func(*args))

    def _pump_ui_queue(self) -> None:
        """Run queued UI updates on the main thread, then reschedule itself."""
        while True:
            try:
                update = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                update()
            except tk.TclError:
                # The window was closed while a worker was still running.
                self._closed = True
                return
            except Exception as exc:  # noqa: BLE001 - one bad update must not stop the pump.
                logger.exception("Error applying a UI update: %s", exc)

        if self._closed:
            return
        try:
            self._root.after(_UI_POLL_MS, self._pump_ui_queue)
        except tk.TclError:
            self._closed = True

    def close(self) -> None:
        """Stop the UI update pump (called when the window is being destroyed)."""
        self._closed = True
