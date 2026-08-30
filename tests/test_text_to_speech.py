"""Unit tests for TextToSpeech.

Fully headless and CI-safe: no audio device is touched and ``pyttsx3`` does not
need to be installed. The real backend is replaced with in-memory fakes, so the
worker thread, queueing, and failure paths are all exercised without sound.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from config.settings import SETTINGS
from voice import text_to_speech as tts_module
from voice.text_to_speech import TextToSpeech


class _FakeEngine:
    """Records what would have been spoken instead of producing audio."""

    def __init__(self, gate: threading.Event | None = None) -> None:
        self.said: list[str] = []
        self.run_calls: int = 0
        self.ended_loops: int = 0
        self.stop_calls: int = 0
        self._gate = gate
        self._spoken = threading.Semaphore(0)

    def stop(self) -> None:
        self.stop_calls += 1

    def say(self, text: str) -> None:
        self.said.append(text)

    def runAndWait(self) -> None:  # noqa: N802 - mirrors the pyttsx3 API
        if self._gate is not None:
            # Simulates the blocking nature of the real run loop.
            self._gate.wait(timeout=5.0)
        self.run_calls += 1
        self._spoken.release()

    def endLoop(self) -> None:  # noqa: N802 - mirrors the pyttsx3 API
        self.ended_loops += 1

    def wait_for_utterances(self, count: int, timeout: float = 2.0) -> bool:
        """Block until ``count`` utterances have been synthesized."""
        deadline = time.monotonic() + timeout
        for _ in range(count):
            remaining = max(0.0, deadline - time.monotonic())
            if not self._spoken.acquire(timeout=remaining):
                return False
        return True


class _FakeBackend:
    """Stand-in for the ``pyttsx3`` module."""

    def __init__(self, engine: Any = None, error: Exception | None = None) -> None:
        self._engine = engine
        self._error = error
        self.init_calls: int = 0

    def init(self) -> Any:
        self.init_calls += 1
        if self._error is not None:
            raise self._error
        return self._engine


@pytest.fixture()
def speaker() -> Any:
    """Yield a factory that shuts every created speaker down after the test."""
    created: list[TextToSpeech] = []

    def _make(enabled: bool = True) -> TextToSpeech:
        instance = TextToSpeech(enabled=enabled)
        created.append(instance)
        return instance

    yield _make

    for instance in created:
        instance.shutdown(timeout=1.0)


def _worker_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "tts-worker"]


# --- Disabled instances are inert ------------------------------------------


def test_disabled_speak_calls_are_safe_no_ops(speaker: Any) -> None:
    tts = speaker(enabled=False)

    assert tts.speak("hi") is None
    assert tts.speak_result("208") is None
    assert tts.speak_error("boom") is None


def test_disabled_instance_reports_not_available(speaker: Any) -> None:
    assert speaker(enabled=False).is_available is False


def test_disabled_instance_never_starts_a_worker_or_engine(speaker: Any) -> None:
    before = len(_worker_threads())
    tts = speaker(enabled=False)

    tts.speak("hi")
    tts.speak_result("208")
    tts.speak_error("boom")

    assert len(_worker_threads()) == before


def test_disabled_instance_never_initializes_the_backend(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    backend = _FakeBackend(engine=_FakeEngine())
    monkeypatch.setattr(tts_module, "pyttsx3", backend)

    tts = speaker(enabled=False)
    tts.speak("hi")

    assert backend.init_calls == 0


def test_settings_tts_disabled_overrides_enabled_flag(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    monkeypatch.setattr(SETTINGS, "tts_enabled", False)

    tts = speaker(enabled=True)

    assert tts.is_available is False
    assert tts.speak("hi") is None


# --- Sentence building -----------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
def test_speak_result_builds_the_answer_sentence(
    monkeypatch: pytest.MonkeyPatch, speaker: Any, enabled: bool
) -> None:
    tts = speaker(enabled=enabled)
    spoken: list[str] = []
    monkeypatch.setattr(tts, "speak", spoken.append)

    tts.speak_result("208")

    assert spoken == ["The answer is 208."]


@pytest.mark.parametrize(
    "result_text,expected",
    [
        ("208", "The answer is 208."),
        ("80", "The answer is 80."),
        ("23.5", "The answer is 23.5."),
        ("  208  ", "The answer is 208."),
        ("-4", "The answer is -4."),
    ],
)
def test_speak_result_sentence_variants(
    monkeypatch: pytest.MonkeyPatch, speaker: Any, result_text: str, expected: str
) -> None:
    tts = speaker(enabled=False)
    spoken: list[str] = []
    monkeypatch.setattr(tts, "speak", spoken.append)

    tts.speak_result(result_text)

    assert spoken == [expected]


def test_speak_error_speaks_the_message_verbatim(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    tts = speaker(enabled=False)
    spoken: list[str] = []
    monkeypatch.setattr(tts, "speak", spoken.append)

    tts.speak_error("Cannot divide by zero.")

    assert spoken == ["Cannot divide by zero."]


def test_blank_result_is_not_turned_into_a_sentence(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    tts = speaker(enabled=False)
    spoken: list[str] = []
    monkeypatch.setattr(tts, "speak", spoken.append)

    tts.speak_result("   ")
    tts.speak_result("")

    assert spoken == []


def test_blank_text_never_reaches_the_engine(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    engine = _FakeEngine()
    backend = _FakeBackend(engine=engine)
    monkeypatch.setattr(tts_module, "pyttsx3", backend)

    tts = speaker(enabled=True)
    assert tts.speak("   ") is None
    assert tts.speak_error("") is None
    tts.shutdown(timeout=1.0)

    assert backend.init_calls == 0
    assert engine.said == []


# --- Missing / broken backend ----------------------------------------------


def test_missing_pyttsx3_disables_the_instance(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    monkeypatch.setattr(tts_module, "pyttsx3", None)
    before = len(_worker_threads())

    tts = speaker(enabled=True)

    assert tts.is_available is False
    assert tts.speak("hi") is None
    assert tts.speak_result("208") is None
    assert tts.speak_error("boom") is None
    assert len(_worker_threads()) == before


def test_engine_init_failure_disables_the_instance_without_raising(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    backend = _FakeBackend(error=RuntimeError("no SAPI5 voices"))
    monkeypatch.setattr(tts_module, "pyttsx3", backend)

    tts = speaker(enabled=True)
    assert tts.is_available is True  # not yet touched, so still hopeful

    tts.speak("hi")

    deadline = time.monotonic() + 2.0
    while tts.is_available and time.monotonic() < deadline:
        time.sleep(0.01)

    assert backend.init_calls == 1
    assert tts.is_available is False
    assert tts.speak("again") is None


def test_engine_init_returning_none_disables_the_instance(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=None))

    tts = speaker(enabled=True)
    tts.speak("hi")

    deadline = time.monotonic() + 2.0
    while tts.is_available and time.monotonic() < deadline:
        time.sleep(0.01)

    assert tts.is_available is False


def test_utterance_error_is_swallowed_and_engine_survives(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    class _AngryEngine(_FakeEngine):
        def runAndWait(self) -> None:  # noqa: N802 - mirrors the pyttsx3 API
            self.run_calls += 1
            raise RuntimeError("run loop already started")

    engine = _AngryEngine()
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=engine))

    tts = speaker(enabled=True)
    tts.speak("first")
    tts.shutdown(timeout=2.0)

    assert engine.said == ["first"]
    # The spent engine is discarded rather than loop-reset: each utterance gets a
    # brand-new engine, so there is no stuck run loop left to recover.
    assert engine.stop_calls == 1
    # A single bad utterance must not permanently disable speech.
    assert tts.is_available is True


# --- Threading behavior ----------------------------------------------------


def test_speak_reaches_the_engine_on_a_worker_thread(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    engine = _FakeEngine()
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=engine))

    tts = speaker(enabled=True)
    tts.speak("hello there")

    assert engine.wait_for_utterances(1)
    assert engine.said == ["hello there"]
    assert engine.run_calls == 1


def test_multiple_speaks_are_serialized_through_one_worker(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    engine = _FakeEngine()
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=engine))
    before = len(_worker_threads())

    tts = speaker(enabled=True)
    tts.speak("one")
    tts.speak_result("208")
    tts.speak_error("three")

    assert engine.wait_for_utterances(3)
    assert engine.said == ["one", "The answer is 208.", "three"]
    assert len(_worker_threads()) == before + 1


def test_speak_does_not_block_the_caller(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    gate = threading.Event()
    engine = _FakeEngine(gate=gate)
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=engine))

    tts = speaker(enabled=True)
    try:
        started = time.monotonic()
        tts.speak("a long sentence that would take a while to say out loud")
        tts.speak("another one")
        elapsed = time.monotonic() - started

        # The worker is parked inside the fake run loop; speak must have returned
        # long before that finishes.
        assert elapsed < 0.25
    finally:
        gate.set()

    assert engine.wait_for_utterances(2)


def test_engine_is_initialized_lazily_and_once_per_utterance(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    engine = _FakeEngine()
    backend = _FakeBackend(engine=engine)
    monkeypatch.setattr(tts_module, "pyttsx3", backend)

    tts = speaker(enabled=True)
    assert backend.init_calls == 0  # nothing happens at construction time

    tts.speak("one")
    tts.speak("two")

    assert engine.wait_for_utterances(2)
    # Still lazy (nothing before the first speak), but deliberately NOT "only
    # once": reusing one engine makes every utterance after the first inaudible,
    # so one engine is built per utterance.
    assert backend.init_calls == 2


def test_worker_thread_is_a_daemon(monkeypatch: pytest.MonkeyPatch, speaker: Any) -> None:
    engine = _FakeEngine()
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=engine))

    tts = speaker(enabled=True)
    tts.speak("hi")

    assert engine.wait_for_utterances(1)
    assert all(thread.daemon for thread in _worker_threads())


def test_shutdown_is_idempotent_and_safe_when_never_used(speaker: Any) -> None:
    tts = speaker(enabled=False)

    assert tts.shutdown(timeout=0.1) is None
    assert tts.shutdown(timeout=0.1) is None


# --- Regression: engine reuse silently kills audio -------------------------


def test_each_utterance_builds_a_fresh_engine(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    """Regression: a reused pyttsx3 engine only speaks once.

    Once ``runAndWait()`` has drained an engine's SAPI5 run loop, later ``say()``
    calls on that same engine return instantly and produce no sound (measured:
    2.24s for the first utterance, 0.09s for the second). Since ``pyttsx3.init()``
    returns a cached engine while one is still referenced, speech must build a new
    engine per utterance. Asserting one ``init()`` per utterance locks that in.
    """
    engine = _FakeEngine()
    backend = _FakeBackend(engine=engine)
    monkeypatch.setattr(tts_module, "pyttsx3", backend)

    tts = speaker(enabled=True)
    tts.speak_result("100")
    tts.speak_result("200")
    tts.speak_result("300")

    assert engine.wait_for_utterances(3)
    assert engine.said == [
        "The answer is 100.",
        "The answer is 200.",
        "The answer is 300.",
    ]
    # The crux: a new engine per utterance, not one engine reused three times.
    assert backend.init_calls == 3
    assert engine.run_calls == 3


def test_spent_engines_are_released_after_each_utterance(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    """Each engine is torn down so pyttsx3's weak cache can release it."""
    engine = _FakeEngine()
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=engine))

    tts = speaker(enabled=True)
    tts.speak("one")
    tts.speak("two")

    assert engine.wait_for_utterances(2)
    assert engine.stop_calls == 2


def test_speaking_never_blocks_the_caller(
    monkeypatch: pytest.MonkeyPatch, speaker: Any
) -> None:
    """The UI thread must return immediately even while speech is in progress."""
    gate = threading.Event()
    engine = _FakeEngine(gate=gate)
    monkeypatch.setattr(tts_module, "pyttsx3", _FakeBackend(engine=engine))

    tts = speaker(enabled=True)
    try:
        started = time.monotonic()
        tts.speak_result("208")
        tts.speak_result("209")
        elapsed = time.monotonic() - started

        # Queueing is a Queue.put; it must not wait on the blocked run loop.
        assert elapsed < 0.25
    finally:
        gate.set()
