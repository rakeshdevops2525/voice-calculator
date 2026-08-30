"""Headless tests for the voice-input layer (microphone + speech-to-text).

These tests never touch real hardware, never reach the network, and never download
a model. Both modules under test import ``sounddevice``/``numpy``/``faster_whisper``
defensively, so the suite also passes when none of those packages are installed:
failures are simulated by monkeypatching the module-level backend handles with
stubs. ``pytest.importorskip`` is used only for the two assertions that genuinely
need real ``numpy`` semantics (dtype/shape of the returned buffer).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from voice import microphone as microphone_module
from voice import speech_to_text as stt_module
from voice.microphone import MIC_UNAVAILABLE_MESSAGE, Microphone, MicrophoneError
from voice.speech_to_text import (
    UNRECOGNIZED_SPEECH_MESSAGE,
    FasterWhisperSTT,
    SpeechRecognitionError,
    SpeechToText,
)

FRIENDLY_MIC_MESSAGE = "Microphone not available. Please check your microphone."
FRIENDLY_STT_MESSAGE = "Sorry, I couldn't understand the calculation. Please try again."


# --------------------------------------------------------------------------- #
# Fakes: stand in for numpy / sounddevice / faster_whisper                     #
# --------------------------------------------------------------------------- #
class FakeArray:
    """Minimal stand-in for a numpy array (records copy/astype/reshape calls)."""

    def __init__(self, data: list[float], is_copy: bool = False) -> None:
        self.data = list(data)
        self.is_copy = is_copy
        self.dtype: Any = None
        self.reshaped_to: tuple[int, ...] | None = None

    def copy(self) -> FakeArray:
        return FakeArray(self.data, is_copy=True)

    def astype(self, dtype: Any, copy: bool = True) -> FakeArray:
        self.dtype = dtype
        return self

    def reshape(self, *shape: int) -> FakeArray:
        self.reshaped_to = shape
        return self

    def __len__(self) -> int:
        return len(self.data)


class FakeNumpy:
    """Enough of the numpy surface for Microphone.stop() to run without numpy."""

    float32 = "float32"

    def __init__(self) -> None:
        self.concatenate_calls: list[list[FakeArray]] = []
        self.zeros_calls: list[tuple[int, Any]] = []

    def zeros(self, shape: int, dtype: Any = None) -> FakeArray:
        self.zeros_calls.append((shape, dtype))
        return FakeArray([])

    def concatenate(self, arrays: list[FakeArray], axis: int = 0) -> FakeArray:
        self.concatenate_calls.append(list(arrays))
        flattened = [sample for array in arrays for sample in array.data]
        return FakeArray(flattened)


class FakePortAudioError(Exception):
    """Stands in for ``sounddevice.PortAudioError``."""


class FakeStream:
    """Stand-in for ``sounddevice.InputStream``."""

    def __init__(
        self,
        start_error: BaseException | None = None,
        close_error: BaseException | None = None,
        **kwargs: Any,
    ) -> None:
        self.kwargs = kwargs
        self.start_error = start_error
        self.close_error = close_error
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        if self.close_error is not None:
            raise self.close_error
        self.closed = True


class FakeSoundDevice:
    """Stand-in for the ``sounddevice`` module."""

    PortAudioError = FakePortAudioError

    def __init__(
        self,
        open_error: BaseException | None = None,
        start_error: BaseException | None = None,
        close_error: BaseException | None = None,
    ) -> None:
        self.open_error = open_error
        self.start_error = start_error
        self.close_error = close_error
        self.streams: list[FakeStream] = []

    def InputStream(self, **kwargs: Any) -> FakeStream:  # noqa: N802 - mirrors the real API name.
        if self.open_error is not None:
            raise self.open_error
        stream = FakeStream(start_error=self.start_error, close_error=self.close_error, **kwargs)
        self.streams.append(stream)
        return stream


class FakeSegment:
    """Stand-in for a faster-whisper segment."""

    def __init__(self, text: str) -> None:
        self.text = text


def make_fake_whisper(
    segment_texts: tuple[str, ...] = (),
    load_error: BaseException | None = None,
    transcribe_error: BaseException | None = None,
) -> SimpleNamespace:
    """Build a fake ``faster_whisper`` module namespace.

    ``load_calls``/``transcribe_calls`` on the returned namespace let tests assert
    whether (and how) the model was loaded and used.
    """
    namespace = SimpleNamespace(load_calls=[], transcribe_calls=[])

    class FakeWhisperModel:
        def __init__(self, model_size: str, device: str = "", compute_type: str = "") -> None:
            if load_error is not None:
                raise load_error
            namespace.load_calls.append({"model_size": model_size, "device": device, "compute_type": compute_type})

        def transcribe(self, audio: Any, language: str = "", beam_size: int = 0) -> tuple[Iterator[FakeSegment], Any]:
            if transcribe_error is not None:
                raise transcribe_error
            namespace.transcribe_calls.append({"audio": audio, "language": language, "beam_size": beam_size})

            def segment_generator() -> Iterator[FakeSegment]:
                for text in segment_texts:
                    yield FakeSegment(text)

            return segment_generator(), SimpleNamespace(language=language)

    namespace.WhisperModel = FakeWhisperModel
    return namespace


class ExplodingWhisper(SimpleNamespace):
    """Fake ``faster_whisper`` whose model load must never happen."""

    @staticmethod
    def WhisperModel(*args: Any, **kwargs: Any) -> Any:  # noqa: N802 - mirrors the real API name.
        raise AssertionError("The model must not be loaded for this operation.")


class FakeSTT(SpeechToText):
    """Concrete test double proving the engine swap seam works."""

    CANNED_TEXT = "twelve plus thirty"

    def transcribe(self, audio: Any) -> str:
        return self.CANNED_TEXT


# --------------------------------------------------------------------------- #
# SpeechToText: abstract interface + swap seam                                 #
# --------------------------------------------------------------------------- #
def test_speech_to_text_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        SpeechToText()  # type: ignore[abstract]


def test_transcribe_is_the_only_abstract_method() -> None:
    assert SpeechToText.__abstractmethods__ == frozenset({"transcribe"})
    assert getattr(SpeechToText.transcribe, "__isabstractmethod__", False) is True


def test_fake_engine_satisfies_the_interface() -> None:
    engine = FakeSTT()

    assert isinstance(engine, SpeechToText)
    assert engine.transcribe([0.1, 0.2, 0.3]) == FakeSTT.CANNED_TEXT


def test_faster_whisper_stt_is_a_speech_to_text() -> None:
    assert issubclass(FasterWhisperSTT, SpeechToText)
    assert isinstance(FasterWhisperSTT(), SpeechToText)


# --------------------------------------------------------------------------- #
# FasterWhisperSTT: lazy loading                                              #
# --------------------------------------------------------------------------- #
def test_construction_does_not_load_a_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stt_module, "_faster_whisper", ExplodingWhisper)

    engine = FasterWhisperSTT(model_size="base", language="en")

    assert engine._model is None


def test_model_is_loaded_lazily_and_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = make_fake_whisper(segment_texts=(" 12 plus 30",))
    monkeypatch.setattr(stt_module, "_faster_whisper", fake)
    engine = FasterWhisperSTT(model_size="tiny", language="en")

    assert fake.load_calls == []

    # Non-silent audio: an all-zero buffer is now rejected as silence before the
    # model is ever consulted.
    engine.transcribe([0.3] * 16)
    engine.transcribe([0.3] * 16)

    assert len(fake.load_calls) == 1
    assert fake.load_calls[0] == {"model_size": "tiny", "device": "cpu", "compute_type": "int8"}


def test_transcribe_iterates_the_segment_generator(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = make_fake_whisper(segment_texts=(" What is 12 plus 30", " times two "))
    monkeypatch.setattr(stt_module, "_faster_whisper", fake)
    audio = [0.25] * 32

    text = FasterWhisperSTT(language="en").transcribe(audio)

    assert text == "What is 12 plus 30 times two"
    assert len(fake.transcribe_calls) == 1
    call = fake.transcribe_calls[0]
    assert call["language"] == "en"
    assert call["beam_size"] == 1
    # The audio is peak-normalized before recognition, so it is scaled rather than
    # passed through byte-for-byte; sample count must be preserved.
    assert len(call["audio"]) == len(audio)


# --------------------------------------------------------------------------- #
# FasterWhisperSTT: error handling                                            #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("audio", [None, [], (), SimpleNamespace(size=0)], ids=["none", "list", "tuple", "size-0"])
def test_empty_audio_raises_friendly_error_without_loading_a_model(
    monkeypatch: pytest.MonkeyPatch, audio: Any
) -> None:
    # ExplodingWhisper fails loudly if the guard runs after the model load.
    monkeypatch.setattr(stt_module, "_faster_whisper", ExplodingWhisper)

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe(audio)

    assert str(excinfo.value) == FRIENDLY_STT_MESSAGE
    assert str(excinfo.value) == UNRECOGNIZED_SPEECH_MESSAGE


def test_empty_numpy_audio_raises_friendly_error(monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy", reason="real numpy dtype/size semantics required")
    monkeypatch.setattr(stt_module, "_faster_whisper", ExplodingWhisper)

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe(np.zeros(0, dtype=np.float32))

    assert str(excinfo.value) == FRIENDLY_STT_MESSAGE


@pytest.mark.parametrize("segment_texts", [(), ("",), ("   ", "\n\t")], ids=["no-segments", "empty", "whitespace"])
def test_blank_transcription_raises_friendly_error(
    monkeypatch: pytest.MonkeyPatch, segment_texts: tuple[str, ...]
) -> None:
    monkeypatch.setattr(stt_module, "_faster_whisper", make_fake_whisper(segment_texts=segment_texts))

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe([0.1] * 8)

    assert str(excinfo.value) == FRIENDLY_STT_MESSAGE


def test_missing_faster_whisper_package_raises_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stt_module, "_faster_whisper", None)

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe([0.1] * 8)

    message = str(excinfo.value)
    assert "could not be loaded" in message
    assert "internet" in message
    assert "README" in message


def test_model_load_failure_raises_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = make_fake_whisper(load_error=RuntimeError("connection refused while downloading model"))
    monkeypatch.setattr(stt_module, "_faster_whisper", fake)

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe([0.1] * 8)

    message = str(excinfo.value)
    assert "could not be loaded" in message
    assert "README" in message


def test_backend_transcription_failure_is_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = make_fake_whisper(transcribe_error=RuntimeError("decoder blew up"))
    monkeypatch.setattr(stt_module, "_faster_whisper", fake)

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe([0.1] * 8)

    assert str(excinfo.value) == FRIENDLY_STT_MESSAGE


# --------------------------------------------------------------------------- #
# Microphone: error type and friendly messaging                               #
# --------------------------------------------------------------------------- #
def test_microphone_error_exists_and_is_an_exception() -> None:
    assert issubclass(MicrophoneError, Exception)
    assert MIC_UNAVAILABLE_MESSAGE == FRIENDLY_MIC_MESSAGE


def test_modules_import_without_optional_dependencies() -> None:
    # Both backends are optional handles; None simply means "not installed".
    assert hasattr(microphone_module, "_sd")
    assert hasattr(microphone_module, "_np")
    assert hasattr(stt_module, "_faster_whisper")


def test_start_raises_friendly_error_when_sounddevice_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(microphone_module, "_sd", None)
    monkeypatch.setattr(microphone_module, "_np", FakeNumpy())

    with pytest.raises(MicrophoneError) as excinfo:
        Microphone().start()

    assert str(excinfo.value) == FRIENDLY_MIC_MESSAGE


def test_start_raises_friendly_error_when_numpy_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(microphone_module, "_sd", FakeSoundDevice())
    monkeypatch.setattr(microphone_module, "_np", None)

    mic = Microphone()
    with pytest.raises(MicrophoneError) as excinfo:
        mic.start()

    assert str(excinfo.value) == FRIENDLY_MIC_MESSAGE
    assert mic.is_recording is False


@pytest.mark.parametrize(
    "error",
    [
        FakePortAudioError("no default input device"),
        OSError("device unavailable"),
        ValueError("error querying device -1"),
    ],
    ids=["portaudio", "oserror", "missing-device"],
)
def test_start_raises_friendly_error_when_stream_cannot_open(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    monkeypatch.setattr(microphone_module, "_sd", FakeSoundDevice(open_error=error))
    monkeypatch.setattr(microphone_module, "_np", FakeNumpy())

    mic = Microphone()
    with pytest.raises(MicrophoneError) as excinfo:
        mic.start()

    assert str(excinfo.value) == FRIENDLY_MIC_MESSAGE
    assert excinfo.value.__cause__ is error
    assert mic.is_recording is False


def test_failed_stream_start_closes_the_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sd = FakeSoundDevice(start_error=FakePortAudioError("stream start failed"))
    monkeypatch.setattr(microphone_module, "_sd", fake_sd)
    monkeypatch.setattr(microphone_module, "_np", FakeNumpy())

    mic = Microphone()
    with pytest.raises(MicrophoneError) as excinfo:
        mic.start()

    assert str(excinfo.value) == FRIENDLY_MIC_MESSAGE
    assert len(fake_sd.streams) == 1
    assert fake_sd.streams[0].closed is True
    assert mic.is_recording is False


def test_stop_close_failure_raises_friendly_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        microphone_module, "_sd", FakeSoundDevice(close_error=FakePortAudioError("close failed"))
    )
    monkeypatch.setattr(microphone_module, "_np", FakeNumpy())

    mic = Microphone()
    mic.start()
    with pytest.raises(MicrophoneError) as excinfo:
        mic.stop()

    assert str(excinfo.value) == FRIENDLY_MIC_MESSAGE
    assert mic.is_recording is False


# --------------------------------------------------------------------------- #
# Microphone: recording lifecycle (stubbed backend, no hardware)              #
# --------------------------------------------------------------------------- #
def test_stream_is_opened_with_16khz_mono_float32(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sd = FakeSoundDevice()
    monkeypatch.setattr(microphone_module, "_sd", fake_sd)
    monkeypatch.setattr(microphone_module, "_np", FakeNumpy())

    mic = Microphone(device=None)
    mic.start()

    kwargs = fake_sd.streams[0].kwargs
    assert kwargs["samplerate"] == 16000
    assert kwargs["channels"] == 1
    assert kwargs["dtype"] == "float32"
    assert kwargs["device"] is None
    assert callable(kwargs["callback"])
    assert mic.is_recording is True
    assert fake_sd.streams[0].started is True

    mic.stop()
    assert mic.is_recording is False
    assert fake_sd.streams[0].stopped is True
    assert fake_sd.streams[0].closed is True


def test_callback_stores_copies_of_each_block(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sd = FakeSoundDevice()
    fake_np = FakeNumpy()
    monkeypatch.setattr(microphone_module, "_sd", fake_sd)
    monkeypatch.setattr(microphone_module, "_np", fake_np)

    mic = Microphone()
    mic.start()
    callback = fake_sd.streams[0].kwargs["callback"]
    reused_buffer = FakeArray([0.1, 0.2])
    callback(reused_buffer, 2, None, None)
    callback(reused_buffer, 2, None, None)
    mic.stop()

    stored = fake_np.concatenate_calls[0]
    assert len(stored) == 2
    # sounddevice reuses its buffer, so the recorder must keep copies, not aliases.
    assert all(block.is_copy for block in stored)
    assert all(block is not reused_buffer for block in stored)


def test_stop_without_recording_returns_empty_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_np = FakeNumpy()
    monkeypatch.setattr(microphone_module, "_sd", FakeSoundDevice())
    monkeypatch.setattr(microphone_module, "_np", fake_np)

    audio = Microphone().stop()

    assert len(audio) == 0
    assert fake_np.zeros_calls == [(0, "float32")]


def test_start_twice_does_not_open_a_second_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sd = FakeSoundDevice()
    monkeypatch.setattr(microphone_module, "_sd", fake_sd)
    monkeypatch.setattr(microphone_module, "_np", FakeNumpy())

    mic = Microphone()
    mic.start()
    mic.start()  # documented as idempotent: no second stream, no leak.

    assert len(fake_sd.streams) == 1
    assert mic.is_recording is True

    mic.stop()
    assert fake_sd.streams[0].closed is True


def test_recorded_audio_is_flat_float32_with_real_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy", reason="real numpy dtype/shape semantics required")
    fake_sd = FakeSoundDevice()
    monkeypatch.setattr(microphone_module, "_sd", fake_sd)

    mic = Microphone()
    mic.start()
    callback = fake_sd.streams[0].kwargs["callback"]
    callback(np.array([[0.1], [0.2]], dtype=np.float32), 2, None, None)
    callback(np.array([[0.3], [0.4]], dtype=np.float32), 2, None, None)
    audio = mic.stop()

    assert audio.dtype == np.float32
    assert audio.ndim == 1
    assert audio.shape == (4,)
    assert np.allclose(audio, np.array([0.1, 0.2, 0.3, 0.4], dtype=np.float32))


def test_empty_recording_returns_empty_float32_array_with_real_numpy() -> None:
    np = pytest.importorskip("numpy", reason="real numpy dtype/shape semantics required")

    audio = Microphone().stop()

    assert audio.dtype == np.float32
    assert audio.ndim == 1
    assert audio.size == 0


# --------------------------------------------------------------------------- #
# Silent audio is reported distinctly from unintelligible speech               #
# --------------------------------------------------------------------------- #
def test_silent_audio_reports_a_microphone_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    """A muted mic must not be reported as "rephrase your calculation".

    Regression: a real run captured 10s of audio at peak 0.0002 (a muted mic).
    Whisper returned no segments and the app told the user it could not understand
    them, pointing at the wrong fix entirely.
    """
    # ExplodingWhisper proves the silence guard runs before any model load.
    monkeypatch.setattr(stt_module, "_faster_whisper", ExplodingWhisper)

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe([0.0002] * 16000)

    message = str(excinfo.value)
    assert message == stt_module.SILENT_AUDIO_MESSAGE
    assert message != UNRECOGNIZED_SPEECH_MESSAGE
    assert "microphone" in message.lower()


@pytest.mark.parametrize(
    "peak,should_reach_model",
    [
        (0.0, False),
        (0.0002, False),  # measured level of the user's muted microphone
        (0.009, False),
        (0.02, True),  # quiet but audible
        (0.5, True),  # normal speech
    ],
)
def test_silence_threshold_boundary(
    monkeypatch: pytest.MonkeyPatch, peak: float, should_reach_model: bool
) -> None:
    fake = make_fake_whisper(segment_texts=("12 plus 60",))
    monkeypatch.setattr(stt_module, "_faster_whisper", fake)
    audio = [peak] * 1600

    if should_reach_model:
        assert FasterWhisperSTT().transcribe(audio) == "12 plus 60"
        assert len(fake.load_calls) == 1
    else:
        with pytest.raises(SpeechRecognitionError) as excinfo:
            FasterWhisperSTT().transcribe(audio)
        assert str(excinfo.value) == stt_module.SILENT_AUDIO_MESSAGE
        assert fake.load_calls == []  # never paid for a model load


def test_audible_but_unintelligible_audio_still_says_could_not_understand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Loud audio that yields no words keeps the original "try again" wording."""
    monkeypatch.setattr(stt_module, "_faster_whisper", make_fake_whisper(segment_texts=("",)))

    with pytest.raises(SpeechRecognitionError) as excinfo:
        FasterWhisperSTT().transcribe([0.4] * 1600)

    assert str(excinfo.value) == UNRECOGNIZED_SPEECH_MESSAGE


def test_audio_stats_handles_numpy_and_plain_sequences() -> None:
    duration, peak = stt_module._audio_stats([0.0, -0.7, 0.3])
    assert peak == pytest.approx(0.7)
    assert duration == pytest.approx(3 / 16000)

    np = pytest.importorskip("numpy")
    duration, peak = stt_module._audio_stats(np.array([0.0, -0.7, 0.3], dtype=np.float32))
    assert peak == pytest.approx(0.7, abs=1e-6)
    assert duration == pytest.approx(3 / 16000)


# --------------------------------------------------------------------------- #
# Quiet audio is amplified before recognition                                  #
# --------------------------------------------------------------------------- #
def test_quiet_audio_is_amplified_before_recognition(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a real laptop mic peaked at 0.032, too faint for Whisper."""
    np = pytest.importorskip("numpy")
    fake = make_fake_whisper(segment_texts=("12 plus 60",))
    monkeypatch.setattr(stt_module, "_faster_whisper", fake)
    quiet = np.full(1600, 0.032, dtype=np.float32)

    assert FasterWhisperSTT().transcribe(quiet) == "12 plus 60"

    sent = fake.transcribe_calls[0]["audio"]
    sent_peak = float(np.abs(sent).max())
    # Scaled up close to the target rather than passed through at 0.032.
    assert sent_peak == pytest.approx(stt_module.NORMALIZE_TARGET_PEAK, abs=0.02)
    assert sent_peak > 0.5


def test_healthy_audio_is_passed_through_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy")
    fake = make_fake_whisper(segment_texts=("ok",))
    monkeypatch.setattr(stt_module, "_faster_whisper", fake)
    loud = np.full(1600, 0.96, dtype=np.float32)

    FasterWhisperSTT().transcribe(loud)

    sent = fake.transcribe_calls[0]["audio"]
    assert float(np.abs(sent).max()) == pytest.approx(0.96, abs=1e-6)


def test_normalization_gain_is_capped() -> None:
    """A barely-audible recording must not be blown up into full-scale noise."""
    audio, gain = stt_module._normalize([0.011] * 10, 0.011)

    assert gain == pytest.approx(stt_module.MAX_NORMALIZE_GAIN)
    peak = max(abs(sample) for sample in audio)
    assert peak < 1.0  # 0.011 * 30 = 0.33, nowhere near clipping


def test_normalization_is_a_no_op_for_silence_and_full_scale() -> None:
    unchanged, gain = stt_module._normalize([0.0] * 4, 0.0)
    assert gain == 1.0
    assert unchanged == [0.0] * 4

    unchanged, gain = stt_module._normalize([0.99] * 4, 0.99)
    assert gain == 1.0


def test_normalization_works_without_numpy() -> None:
    """Plain sequences are supported so the guard survives a numpy-less install."""
    audio, gain = stt_module._normalize([0.1, -0.05], 0.1)

    assert gain == pytest.approx(9.5)
    assert audio[0] == pytest.approx(0.95)
    assert audio[1] == pytest.approx(-0.475)
