"""Offline speech-to-text with a pluggable engine seam.

``SpeechToText`` is an abstract base class exposing a single method,
``transcribe(audio) -> str``. Keeping the interface that small is what makes the
engine swappable: the GUI and the calculator only ever depend on the ABC, so a
different local model (or a future AI-based recogniser) can be dropped in without
touching any call site.

``FasterWhisperSTT`` is the default implementation. It wraps
``faster_whisper.WhisperModel`` running on CPU with ``int8`` quantisation, and loads
the model lazily on the first :meth:`FasterWhisperSTT.transcribe` call so that app
startup stays instant and importing this module never triggers a download.

The ``faster_whisper`` import is defensive: the module imports cleanly when the
package is absent, and the failure surfaces later as an actionable
``SpeechRecognitionError`` instead of an ``ImportError`` at startup.

Raw audio samples are never logged; only transcribed text and error causes are.
"""

from __future__ import annotations

import abc
from typing import TYPE_CHECKING, Any, Final

from utils.logger import get_logger

if TYPE_CHECKING:  # pragma: no cover - import used for type checking only.
    import numpy as np

logger = get_logger(__name__)

#: Shown whenever nothing usable came out of (or went into) recognition.
UNRECOGNIZED_SPEECH_MESSAGE: Final[str] = "Sorry, I couldn't understand the calculation. Please try again."

#: Shown when the model itself cannot be loaded; tells the user exactly what to do.
MODEL_LOAD_ERROR_MESSAGE: Final[str] = (
    "Speech recognition model could not be loaded. The first run needs an internet "
    "connection to download the model once (about 150MB for the 'base' model); after "
    "that, recognition works fully offline. See the Troubleshooting section of the "
    "README for setup help."
)

# --- Defensive optional import --------------------------------------------------
try:
    import faster_whisper as _faster_whisper
except ImportError as _exc:  # pragma: no cover - depends on environment.
    _faster_whisper = None
    _FASTER_WHISPER_IMPORT_ERROR: BaseException | None = _exc
else:
    _FASTER_WHISPER_IMPORT_ERROR = None


class SpeechRecognitionError(Exception):
    """Raised when audio cannot be transcribed into usable text."""


def _is_empty_audio(audio: Any) -> bool:
    """Return True when ``audio`` carries no samples.

    Works for ``None``, ``numpy`` arrays (via ``.size``), and plain sequences, so the
    guard stays usable even in environments without ``numpy`` installed.
    """
    if audio is None:
        return True

    size = getattr(audio, "size", None)
    if size is not None:
        try:
            return int(size) == 0
        except (TypeError, ValueError):
            return False

    try:
        return len(audio) == 0
    except TypeError:
        return False


class SpeechToText(abc.ABC):
    """Interface for any speech recognition engine used by the application.

    Implementations receive mono ``float32`` audio sampled at 16 kHz and return the
    recognised text. This one-method contract is the extension seam for swapping
    engines.
    """

    @abc.abstractmethod
    def transcribe(self, audio: np.ndarray) -> str:
        """Transcribe 16 kHz mono ``float32`` audio into text.

        Args:
            audio: 1-D ``float32`` ``numpy`` array of samples at 16 kHz.

        Returns:
            The recognised text, stripped of surrounding whitespace.

        Raises:
            SpeechRecognitionError: If the audio is empty or nothing could be
                recognised from it.
        """
        raise NotImplementedError


class FasterWhisperSTT(SpeechToText):
    """Local speech recognition backed by faster-whisper on CPU.

    The model is loaded on first use, not in ``__init__``, so constructing this
    object is free and safe at import/startup time.
    """

    def __init__(self, model_size: str = "base", language: str = "en") -> None:
        """Configure the engine without loading anything.

        Args:
            model_size: faster-whisper model size, e.g. "tiny", "base", "small".
                Callers normally pass ``SETTINGS.whisper_model``.
            language: Language code for recognition. Callers normally pass
                ``SETTINGS.language``.
        """
        self._model_size = model_size
        self._language = language
        self._model: Any | None = None

    def transcribe(self, audio: np.ndarray) -> str:
        """Transcribe recorded audio into text.

        Args:
            audio: 1-D ``float32`` ``numpy`` array of 16 kHz mono samples.

        Returns:
            The recognised text with surrounding whitespace stripped.

        Raises:
            SpeechRecognitionError: If ``audio`` is empty/``None``, if the model
                cannot be loaded, or if recognition produced no text.
        """
        # Checked before the model is touched: empty input can be answered without
        # paying for a model load (and keeps this path testable offline).
        if _is_empty_audio(audio):
            logger.warning("Transcription requested with empty audio input.")
            raise SpeechRecognitionError(UNRECOGNIZED_SPEECH_MESSAGE)

        model = self._ensure_model()

        try:
            # faster-whisper returns (segments, info) where segments is a lazy
            # generator: it must be iterated for transcription to actually run.
            segments, _info = model.transcribe(audio, language=self._language, beam_size=1)
            parts = [str(getattr(segment, "text", "") or "").strip() for segment in segments]
        except Exception as exc:  # noqa: BLE001 - backend raises a wide range of errors.
            logger.error("Transcription failed: %s", exc)
            raise SpeechRecognitionError(UNRECOGNIZED_SPEECH_MESSAGE) from exc

        text = " ".join(part for part in parts if part).strip()
        if not text:
            logger.warning("Transcription produced no usable text.")
            raise SpeechRecognitionError(UNRECOGNIZED_SPEECH_MESSAGE)

        logger.info("Transcribed text: %s", text)
        return text

    def _ensure_model(self) -> Any:
        """Return the loaded model, loading it on first use.

        Raises:
            SpeechRecognitionError: If the model cannot be loaded for any reason
                (package missing, download failure, unknown model size).
        """
        if self._model is not None:
            return self._model

        if _faster_whisper is None:
            logger.error(
                "faster-whisper is not installed, so speech recognition is unavailable. Cause: %s",
                _FASTER_WHISPER_IMPORT_ERROR,
            )
            raise SpeechRecognitionError(MODEL_LOAD_ERROR_MESSAGE)

        logger.info(
            "Loading speech recognition model '%s'. The first run downloads it once "
            "(about 150MB for 'base') and needs an internet connection; afterwards "
            "recognition works fully offline.",
            self._model_size,
        )
        try:
            self._model = _faster_whisper.WhisperModel(
                self._model_size,
                device="cpu",
                compute_type="int8",
            )
        except Exception as exc:  # noqa: BLE001 - load failures span ImportError/OSError/RuntimeError.
            logger.error("Failed to load speech recognition model '%s': %s", self._model_size, exc)
            raise SpeechRecognitionError(MODEL_LOAD_ERROR_MESSAGE) from exc

        logger.info("Speech recognition model '%s' loaded and ready (offline).", self._model_size)
        return self._model
