"""Assemble the audio track of an edition: silence between segments and the WAV frame."""

import io
import wave

SAMPLE_RATE = 24_000
SAMPLE_WIDTH = 2


def silence(milliseconds: int) -> bytes:
    """Return mono 16-bit PCM silence of the given length."""
    return bytes(SAMPLE_WIDTH * (SAMPLE_RATE * milliseconds // 1000))


def join_with_pauses(parts: list[bytes], pause_ms: int) -> bytes:
    """Concatenate the PCM parts with one pause between neighbours, none after the last."""
    return silence(pause_ms).join(parts)


def wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    """Frame mono 16-bit PCM into one WAV container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(SAMPLE_WIDTH)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()
