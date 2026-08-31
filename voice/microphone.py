"""Toggle-style microphone recorder built on top of the ``sounddevice`` library.

``Microphone`` is deliberately dumb: :meth:`Microphone.start` opens a PortAudio
input stream and accumulates raw frames in memory, :meth:`Microphone.stop` closes
the stream and hands back one contiguous mono ``float32`` buffer sampled at 16 kHz
(the rate faster-whisper expects). Nothing here knows about speech recognition,
so the recorder can be reused or replaced independently of the STT engine.

``sounddevice`` and ``numpy`` are imported defensively so this module can always be
imported (and unit tested) on a machine or CI runner where the audio stack is not
installed. In that situation :meth:`Microphone.start` fails fast with a friendly
``MicrophoneError`` instead of an ``ImportError`` traceback.

Privacy: recorded audio is never written to disk. ``SETTINGS.save_audio`` exists as
a future opt-in switch, but persistence is intentionally NOT implemented here so the
default behaviour cannot leak recordings onto the filesystem.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Final

from config.settings import SETTINGS
from utils.logger import get_logger

if TYPE_CHECKING:  # pragma: no cover - import used for type checking only.
    import numpy as np

logger = get_logger(__name__)

#: Single user-facing message for every microphone failure mode. The wording is
#: intentionally identical for "package missing", "no device", and "stream error"
#: because the user's remedy is the same in all three cases.
MIC_UNAVAILABLE_MESSAGE: Final[str] = "Microphone not available. Please check your microphone."

#: Capture format expected by faster-whisper: 16 kHz mono float32.
DEFAULT_SAMPLE_RATE: Final[int] = 16000
CHANNELS: Final[int] = 1
DTYPE: Final[str] = "float32"

# --- Defensive optional imports -------------------------------------------------
# ``import sounddevice`` raises OSError (not ImportError) when the PortAudio shared
# library itself is missing, so both are treated as "audio stack unavailable".
try:
    import sounddevice as _sd
except (ImportError, OSError) as _exc:  # pragma: no cover - depends on environment.
    _sd = None
    _SD_IMPORT_ERROR: BaseException | None = _exc
else:
    _SD_IMPORT_ERROR = None

try:
    import numpy as _np
except ImportError as _exc:  # pragma: no cover - depends on environment.
    _np = None
    _NP_IMPORT_ERROR: BaseException | None = _exc
else:
    _NP_IMPORT_ERROR = None


class MicrophoneError(Exception):
    """Raised when audio capture is unavailable or a recording stream fails."""


def _stream_error_types() -> tuple[type[BaseException], ...]:
    """Return the exception types that mean "this microphone will not work".

    ``sounddevice.PortAudioError`` only exists once the package has been imported,
    and ``sounddevice`` reports an unknown device index as a plain ``ValueError``,
    so the tuple is assembled at call time from whatever backend is currently in
    place. Building it lazily also keeps the module testable with a stub backend.
    """
    errors: list[type[BaseException]] = [OSError, ValueError]
    candidate = getattr(_sd, "PortAudioError", None) if _sd is not None else None
    if isinstance(candidate, type) and issubclass(candidate, BaseException):
        errors.append(candidate)
    return tuple(errors)


class Microphone:
    """Records microphone audio between explicit ``start()`` and ``stop()`` calls.

    The recorder is toggle-style so a GUI can bind it to a single button: the first
    press starts capturing, the second stops and returns the buffer. Audio is kept
    in memory only.

    Note:
        ``start()`` is idempotent. Calling it again while a recording is already in
        progress logs a warning and returns without opening a second stream, which
        makes a double-click on a toggle button harmless and guarantees a stream can
        never be leaked.
    """

    def __init__(self, device: int | None = None, samplerate: int = DEFAULT_SAMPLE_RATE) -> None:
        """Create a recorder.

        Args:
            device: ``sounddevice`` input device index. ``None`` falls back to
                ``SETTINGS.mic_device``, which itself defaults to the system
                default microphone.
            samplerate: Capture sample rate in Hz. Leave at 16000 for faster-whisper.
        """
        self._device: int | None = device if device is not None else SETTINGS.mic_device
        self._samplerate: int = samplerate
        self._stream: Any | None = None
        self._frames: list[Any] = []
        self._recording: bool = False
        # Guards ``_frames``: the callback runs on a PortAudio thread, while
        # start() is called from the GUI thread and stop() from the app's worker
        # thread.
        self._lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        """Whether a recording stream is currently open."""
        return self._recording

    def start(self) -> None:
        """Open an input stream and begin buffering audio.

        Raises:
            MicrophoneError: If ``sounddevice``/``numpy`` are unavailable, no input
                device can be opened, or PortAudio rejects the stream.
        """
        if self._recording:
            logger.warning("start() called while already recording; ignoring (start() is idempotent).")
            return

        if _sd is None or _np is None:
            missing = [name for name, module in (("sounddevice", _sd), ("numpy", _np)) if module is None]
            cause = _SD_IMPORT_ERROR if _sd is None else _NP_IMPORT_ERROR
            logger.error(
                "Cannot record: required package(s) not installed: %s. Cause: %s",
                ", ".join(missing),
                cause,
            )
            raise MicrophoneError(MIC_UNAVAILABLE_MESSAGE)

        with self._lock:
            self._frames = []

        stream: Any | None = None
        try:
            stream = _sd.InputStream(
                samplerate=self._samplerate,
                channels=CHANNELS,
                dtype=DTYPE,
                device=self._device,
                callback=self._on_audio_block,
            )
            stream.start()
        except _stream_error_types() as exc:
            # Close the half-opened stream so a failed start never leaks a handle.
            if stream is not None:
                self._close_quietly(stream)
            logger.error("Failed to open the microphone input stream: %s", exc)
            raise MicrophoneError(MIC_UNAVAILABLE_MESSAGE) from exc

        self._stream = stream
        self._recording = True
        logger.info(
            "Recording started (device=%s, samplerate=%d Hz, channels=%d).",
            self._device if self._device is not None else "default",
            self._samplerate,
            CHANNELS,
        )

    def stop(self) -> np.ndarray:
        """Stop recording and return the captured audio.

        Returns:
            The recording as a 1-D ``float32`` ``numpy.ndarray``. An empty array is
            returned when nothing was captured (for example ``stop()`` without a
            preceding ``start()``), so callers never have to handle ``None``.

        Raises:
            MicrophoneError: If the stream cannot be stopped/closed cleanly, or if
                ``numpy`` is missing and therefore no buffer can be built.
        """
        stream, self._stream = self._stream, None
        self._recording = False

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except _stream_error_types() as exc:
                with self._lock:
                    self._frames = []
                logger.error("Failed to close the microphone input stream: %s", exc)
                raise MicrophoneError(MIC_UNAVAILABLE_MESSAGE) from exc

        with self._lock:
            frames, self._frames = self._frames, []

        if _np is None:
            logger.error("Cannot build the audio buffer: numpy is not installed. Cause: %s", _NP_IMPORT_ERROR)
            raise MicrophoneError(MIC_UNAVAILABLE_MESSAGE)

        if not frames:
            logger.info("Recording stopped with no captured audio; returning an empty buffer.")
            return _np.zeros(0, dtype=_np.float32)

        # Mono blocks arrive shaped (frames, 1); reshape(-1) flattens to 1-D.
        audio = _np.concatenate(frames, axis=0).astype(_np.float32, copy=False).reshape(-1)
        logger.info("Recording stopped; captured %d audio block(s).", len(frames))
        return audio

    def _on_audio_block(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        """PortAudio callback: buffer a copy of each incoming block.

        Runs on a high-priority audio thread, so it does no work beyond copying.
        The copy is mandatory: ``sounddevice`` reuses the same underlying buffer for
        every callback, so storing ``indata`` directly would yield repeated garbage.
        """
        if status:
            logger.warning("Audio input status reported by PortAudio: %s", status)
        with self._lock:
            self._frames.append(indata.copy())

    @staticmethod
    def _close_quietly(stream: Any) -> None:
        """Best-effort stream close used on the failure path."""
        try:
            stream.close()
        except Exception as exc:  # noqa: BLE001 - cleanup must never mask the original error.
            logger.debug("Ignoring error while closing a failed microphone stream: %s", exc)
