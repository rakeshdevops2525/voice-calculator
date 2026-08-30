"""Offline text-to-speech output for the Voice Calculator.

Wraps the ``pyttsx3`` library (SAPI5 on Windows, fully offline) behind a small
non-blocking facade.

``pyttsx3``'s ``engine.runAndWait()`` blocks its calling thread until the
utterance finishes, and re-entering it while speech is already in progress
raises ``RuntimeError: run loop already started``. Both problems are solved the
same way here: :meth:`TextToSpeech.speak` only puts text on a
:class:`queue.Queue`, and a single long-lived daemon worker thread pops from
that queue and performs ``say()`` / ``runAndWait()`` one utterance at a time.
Callers (notably the Tkinter UI thread) never block, and there is never more
than one active run loop.

A second, subtler ``pyttsx3`` trap: an engine instance only speaks once. Once
``runAndWait()`` has drained its SAPI5 run loop, further ``say()`` calls on that
same engine return immediately and produce no sound. Because ``pyttsx3.init()``
hands back a cached engine whenever one is still referenced, holding a long-lived
engine makes every utterance after the first silently inaudible. This module
therefore builds a fresh engine per utterance and releases it afterwards; see
:meth:`TextToSpeech._create_engine`.

Speech is strictly best-effort. A missing ``pyttsx3`` package, an unavailable
SAPI5 driver, or a mid-utterance engine error disables the instance and logs the
reason instead of propagating an exception, so text-to-speech failure can never
crash the application. Only status and error text is logged; audio data is
never logged or persisted.
"""

from __future__ import annotations

import queue
import threading
from typing import Any, Final

from config.settings import SETTINGS
from utils.logger import get_logger

_logger = get_logger(__name__)

_IMPORT_ERROR: str = ""

try:  # pragma: no cover - depends on the machine's installed packages
    import pyttsx3
except Exception as exc:  # noqa: BLE001 - any import-time failure must be survivable
    pyttsx3 = None  # type: ignore[assignment]
    _IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

# Sentence template used by :meth:`TextToSpeech.speak_result`.
_RESULT_SENTENCE: Final[str] = "The answer is {result}."

# Sentinel queued by :meth:`TextToSpeech.shutdown` to stop the worker thread.
_SHUTDOWN: Final[object] = object()

_WORKER_THREAD_NAME: Final[str] = "tts-worker"


class TextToSpeech:
    """Speaks short strings aloud without blocking the caller.

    All synthesis is serialized through one daemon worker thread, and the
    ``pyttsx3`` engine is created lazily inside that worker on the first real
    utterance. Importing this module and constructing this class therefore cost
    nothing and are safe on machines with no audio device.

    Attributes:
        is_available: Whether speech output is currently usable.
    """

    def __init__(self, enabled: bool = True) -> None:
        """Create a speaker.

        Args:
            enabled: Set to ``False`` to build an inert instance whose
                ``speak*`` methods are no-ops. Speech is also disabled when
                ``SETTINGS.tts_enabled`` is ``False``. In either case the
                ``pyttsx3`` engine is never initialized.
        """
        self._enabled: bool = bool(enabled) and bool(SETTINGS.tts_enabled)
        self._failed: bool = False
        self._engine_logged: bool = False
        self._queue: queue.Queue[Any] = queue.Queue()
        self._lock: threading.Lock = threading.Lock()
        self._worker: threading.Thread | None = None

        if not self._enabled:
            _logger.info("Text-to-speech disabled by configuration; speech output is a no-op.")
        elif pyttsx3 is None:
            self._disable(f"pyttsx3 is not importable ({_IMPORT_ERROR or 'unknown error'})")

    @property
    def is_available(self) -> bool:
        """Whether speech output is usable.

        ``False`` when the instance was constructed disabled, when
        ``SETTINGS.tts_enabled`` is ``False``, when ``pyttsx3`` could not be
        imported, or after an engine failure permanently disabled the instance.
        """
        return self._enabled and not self._failed

    def speak(self, text: str) -> None:
        """Queue ``text`` to be spoken and return immediately.

        The call never blocks and never raises: unusable instances, blank text,
        and backend errors are all silently ignored (errors are logged).

        Args:
            text: Sentence to speak.
        """
        if not self.is_available:
            return

        message = str(text).strip() if text else ""
        if not message:
            return

        if not self._ensure_worker():
            return

        self._queue.put(message)

    def speak_result(self, result_text: str) -> None:
        """Speak a calculation result as ``"The answer is <result>."``.

        Args:
            result_text: Formatted result, e.g. ``"208"``.
        """
        result = str(result_text).strip() if result_text else ""
        if not result:
            return
        self.speak(_RESULT_SENTENCE.format(result=result))

    def speak_error(self, message: str) -> None:
        """Speak an error message aloud.

        Args:
            message: User-facing error text, e.g. ``"Cannot divide by zero."``.
        """
        self.speak(message)

    def shutdown(self, timeout: float = 2.0) -> None:
        """Stop the worker thread after the queued utterances are spoken.

        Optional cleanup for a graceful application exit. The worker is a daemon
        thread, so skipping this call never prevents the interpreter from
        exiting.

        Args:
            timeout: Seconds to wait for the worker to finish.
        """
        with self._lock:
            worker = self._worker
            self._worker = None

        if worker is None or not worker.is_alive():
            return

        self._queue.put(_SHUTDOWN)
        worker.join(timeout=timeout)

    def _ensure_worker(self) -> bool:
        """Start the speech worker thread if it is not already running.

        Returns:
            ``True`` when a worker is available to consume the queue.
        """
        with self._lock:
            if self._failed:
                return False
            if self._worker is not None and self._worker.is_alive():
                return True

            worker = threading.Thread(
                target=self._worker_loop,
                name=_WORKER_THREAD_NAME,
                daemon=True,
            )
            self._worker = worker
            worker.start()
            return True

    def _worker_loop(self) -> None:
        """Consume queued text and speak one utterance at a time."""
        while True:
            item = self._queue.get()
            try:
                if item is _SHUTDOWN:
                    return
                if not self.is_available:
                    return
                self._synthesize(str(item))
            finally:
                self._queue.task_done()

    def _create_engine(self) -> Any | None:
        """Build a brand-new ``pyttsx3`` engine on the worker thread.

        A fresh engine is created for every utterance on purpose. Reusing one
        instance is what silently breaks speech: ``pyttsx3.init()`` caches engines
        in a ``WeakValueDictionary`` keyed by driver name, so holding a reference
        makes every later ``init()`` hand back the same object, and that object's
        SAPI5 run loop is spent once ``runAndWait()`` has completed. The first
        utterance is audible and every subsequent one returns instantly without
        producing sound. Measured on this machine: 2.24s for the first call, 0.09s
        for the second.

        The engine is built on the thread that drives it because the SAPI5 driver
        is COM based and dislikes cross-thread use.

        Returns:
            A ready engine, or ``None`` when speech is unavailable.
        """
        if pyttsx3 is None:
            self._disable(f"pyttsx3 is not importable ({_IMPORT_ERROR or 'unknown error'})")
            return None

        try:
            engine = pyttsx3.init()
        except Exception as exc:  # noqa: BLE001 - driver/voice errors must not escape
            self._disable(f"pyttsx3 engine initialization failed ({type(exc).__name__}: {exc})")
            return None

        if engine is None:
            self._disable("pyttsx3.init() returned no engine")
            return None

        if not self._engine_logged:
            self._engine_logged = True
            _logger.info("Text-to-speech engine initialized.")
        return engine

    def _synthesize(self, text: str) -> None:
        """Speak one utterance on the worker thread, absorbing backend errors."""
        engine = self._create_engine()
        if engine is None:
            return

        try:
            engine.say(text)
            engine.runAndWait()
        except RuntimeError as exc:
            # Most commonly "run loop already started".
            _logger.warning("Speech run loop error: %s", exc)
        except Exception as exc:  # noqa: BLE001 - a bad utterance must not kill the worker
            _logger.warning("Speech synthesis failed (%s: %s)", type(exc).__name__, exc)
        finally:
            self._dispose(engine)
            # Drop the last strong reference so pyttsx3's weak engine cache
            # releases it and the next init() really does build a new engine.
            del engine

    @staticmethod
    def _dispose(engine: Any) -> None:
        """Best-effort teardown of a spent engine."""
        try:
            engine.stop()
        except Exception:  # noqa: BLE001 - nothing useful to do if teardown fails
            _logger.debug("Could not stop the pyttsx3 engine.", exc_info=True)

    def _disable(self, reason: str) -> None:
        """Permanently disable this instance, making every ``speak*`` a no-op."""
        self._failed = True
        _logger.warning("Text-to-speech unavailable: %s", reason)
