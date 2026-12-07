"""MP3 rendition of a stored edition, for players that do not take WAV (#69).

Alexa streams AAC, MP3, or HLS, never WAV. The MP3 is encoded once from the
stored WAV with LAME (through ``lameenc``, used unmodified) and kept next to it
in the audio storage, so later requests are served from storage.
"""

import io
import wave

import lameenc

from app.core.ports.storage import AudioStorage
from app.schemas.audio import AudioAssetMetadata

MP3_QUALITY = 2


def wav_to_mp3(wav: bytes, bitrate_kbps: int) -> bytes:
    """Encode a mono or stereo 16-bit WAV as MP3."""
    with wave.open(io.BytesIO(wav), "rb") as handle:
        channels, rate = handle.getnchannels(), handle.getframerate()
        if handle.getsampwidth() != 2:
            raise ValueError("only 16-bit WAV can be encoded")
        pcm = handle.readframes(handle.getnframes())
    encoder = lameenc.Encoder()
    encoder.set_bit_rate(bitrate_kbps)
    encoder.set_in_sample_rate(rate)
    encoder.set_channels(channels)
    encoder.set_quality(MP3_QUALITY)
    encoder.silence()
    return bytes(encoder.encode(pcm) + encoder.flush())


def mp3_name(wav_name: str) -> str:
    """Name of the MP3 kept next to one WAV."""
    stem = wav_name[:-4] if wav_name.lower().endswith(".wav") else wav_name
    return f"{stem}.mp3"


async def mp3_for(storage: AudioStorage, wav_path: str, wav_filename: str, report_id: int, bitrate_kbps: int) -> bytes:
    """Return the edition's MP3, encoding and storing it the first time.

    ``wav_path`` is where the storage reads the WAV; the MP3 sits beside it
    under the same stem, so both names derive from the stored asset.
    """
    try:
        return await storage.retrieve(mp3_name(wav_path))
    except (KeyError, FileNotFoundError, OSError):
        pass
    mp3 = wav_to_mp3(await storage.retrieve(wav_path), bitrate_kbps)
    metadata = AudioAssetMetadata(
        digest_id=str(report_id),
        filename=mp3_name(wav_filename),
        format="mp3",
        duration_seconds=0.0,
        size_bytes=len(mp3),
        checksum="",
        provider="lame",
    )
    await storage.store(mp3, metadata)
    return mp3
