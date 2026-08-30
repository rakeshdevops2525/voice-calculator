"""Microphone diagnostic utility.

Lists the input devices Python can see and measures the live signal level, which
tells you whether audio is actually reaching the application. Run this whenever
voice input reports that no sound was detected::

    python check_microphone.py

Speak while it records. A healthy microphone peaks above 0.05 while you talk;
ambient room noise alone lands around 0.002-0.02. A peak near zero means the
device is muted, disabled, or the wrong input is selected.
"""

from __future__ import annotations

import sys

SAMPLE_RATE = 16000
RECORD_SECONDS = 4

# Matches voice/speech_to_text.py so this tool agrees with the app's own verdict.
SILENCE_PEAK_THRESHOLD = 0.01
QUIET_PEAK_THRESHOLD = 0.05


def main() -> int:
    try:
        import numpy as np
        import sounddevice as sd
    except (ImportError, OSError) as exc:
        print(f"Audio libraries unavailable: {type(exc).__name__}: {exc}")
        print("Install dependencies first: pip install -r requirements.txt")
        return 1

    from config.settings import SETTINGS

    print("=== configured device ===")
    print(f"SETTINGS.mic_device = {SETTINGS.mic_device} (None = system default)")
    print(f"default device indices (input, output): {sd.default.device}")

    print("\n=== input-capable devices ===")
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] > 0:
            print(
                f"[{index}] {device['name']}  "
                f"(channels={device['max_input_channels']}, "
                f"default-rate={int(device['default_samplerate'])})"
            )

    try:
        resolved = sd.query_devices(kind="input")
        print(f"\nresolved default input: {resolved['name']}")
    except Exception as exc:  # noqa: BLE001 - diagnostic must not crash
        print(f"\ncould not resolve a default input device: {exc}")

    print(f"\n=== recording {RECORD_SECONDS}s - SPEAK NOW ===")
    try:
        recording = sd.rec(
            int(RECORD_SECONDS * SAMPLE_RATE),
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            device=SETTINGS.mic_device,
        )
        sd.wait()
    except Exception as exc:  # noqa: BLE001 - report the failure clearly
        print(f"Recording failed: {type(exc).__name__}: {exc}")
        print("The microphone could not be opened. Check Windows microphone privacy")
        print("settings and that a default recording device is enabled.")
        return 1

    samples = recording.reshape(-1)
    peak = float(np.abs(samples).max())
    rms = float(np.sqrt(np.mean(np.square(samples))))

    print(f"\nsamples : {samples.size} ({samples.size / SAMPLE_RATE:.1f}s)")
    print(f"peak    : {peak:.5f}")
    print(f"rms     : {rms:.5f}")

    if peak < SILENCE_PEAK_THRESHOLD:
        print("verdict : SILENT - no audio reached the microphone.")
        print("\nWhat to check:")
        print("  1. Settings > Privacy & security > Microphone: allow desktop apps.")
        print("  2. Settings > System > Sound > Input: pick the right device, unmute,")
        print("     raise input volume, and watch the level move while you speak.")
        print("  3. If the correct device is listed above but is not the default, set")
        print("     mic_device to its index in config/settings.py.")
        print("  4. Close other apps that may hold the microphone exclusively.")
        return 1

    if peak < QUIET_PEAK_THRESHOLD:
        print("verdict : VERY QUIET - speech recognition will probably fail.")
        print("Raise the input volume or speak closer to the microphone.")
        return 1

    print("verdict : HEALTHY signal level - voice input should work.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
