"""Segment pauses and the pronunciation dictionary of the spoken edition (#61)."""

import json
import wave
from collections.abc import Callable
from io import BytesIO
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.exceptions import TTSError
from app.main import app
from app.models import Digest
from app.services.pronunciation import apply_dictionary, dictionary_tag, load_dictionary

client = TestClient(app)
SAMPLE_RATE = 24_000


def _post(report_id: int) -> Any:
    """Ask for the spoken edition of one report."""
    return client.post(f"/api/v1/reports/{report_id}/audio")


def _write(path: Path, content: object) -> str:
    """Write one JSON dictionary file and return its path."""
    path.write_text(json.dumps(content), encoding="utf-8")
    return str(path)


def test_apply_replaces_whole_words_longest_first() -> None:
    """A term is replaced only as a word, and a longer term wins over its prefix."""
    mapping = {"GPT": "yi pi ti", "GPT-5": "yi pi ti cinco"}

    assert apply_dictionary("GPT-5 y GPT; GPTs no cambia", mapping) == "yi pi ti cinco y yi pi ti; GPTs no cambia"


def test_an_empty_dictionary_leaves_the_text_untouched() -> None:
    """No entry means the text reaches the engine exactly as written."""
    assert apply_dictionary("Radar semanal", {}) == "Radar semanal"


def test_load_reads_an_object_and_an_empty_path_means_no_dictionary(tmp_path: Path) -> None:
    """The file is a JSON object of strings; an empty path is no dictionary."""
    assert load_dictionary("") == {}
    assert load_dictionary(_write(tmp_path / "p.json", {"LLM": "ele ele eme"})) == {"LLM": "ele ele eme"}


@pytest.mark.parametrize("content", [["LLM"], {"LLM": 3}, {"": "x"}])
def test_load_rejects_a_malformed_dictionary(tmp_path: Path, content: object) -> None:
    """A malformed file fails loudly instead of voicing the wrong text."""
    with pytest.raises(TTSError):
        load_dictionary(_write(tmp_path / "p.json", content))


def test_load_rejects_a_missing_file(tmp_path: Path) -> None:
    """A configured path that does not exist is an error, not a silent skip."""
    with pytest.raises(TTSError):
        load_dictionary(str(tmp_path / "absent.json"))


def test_the_tag_is_empty_without_entries_and_stable_with_them() -> None:
    """The tag identifies the dictionary content, independent of key order."""
    assert dictionary_tag({}) == ""
    assert dictionary_tag({"a": "b", "c": "d"}) == dictionary_tag({"c": "d", "a": "b"})
    assert dictionary_tag({"a": "b"}) != dictionary_tag({"a": "c"})


def test_segments_are_separated_by_the_configured_silence(
    audio_wiring: Any, audio_digest: Callable[..., Digest]
) -> None:
    """The WAV holds the speech plus one pause between neighbours, and timings agree."""
    audio_wiring.configure(tts_segment_pause_ms=500)
    digest = audio_digest()

    asset = _post(digest.id).json()["data"]
    data = audio_wiring.storage.files[asset["filename"]]
    with wave.open(BytesIO(data)) as handle:
        frames = handle.getnframes()
    segments = asset["segments"]
    speech = sum(len(text) * 24 for text in audio_wiring.tts.texts)
    pauses = (len(segments) - 1) * SAMPLE_RATE // 2

    assert frames == speech + pauses
    assert segments[-1]["end_seconds"] == pytest.approx(frames / SAMPLE_RATE, abs=0.001)
    for previous, current in pairwise(segments):
        assert current["start_seconds"] == pytest.approx(previous["end_seconds"])


def test_a_zero_pause_reproduces_back_to_back_speech(audio_wiring: Any, audio_digest: Callable[..., Digest]) -> None:
    """With no pause the track is only the concatenated speech."""
    audio_wiring.configure(tts_segment_pause_ms=0)
    digest = audio_digest()

    asset = _post(digest.id).json()["data"]
    with wave.open(BytesIO(audio_wiring.storage.files[asset["filename"]])) as handle:
        frames = handle.getnframes()

    assert frames == sum(len(text) * 24 for text in audio_wiring.tts.texts)


def test_the_dictionary_changes_the_spoken_text_only(
    audio_wiring: Any, audio_digest: Callable[..., Digest], tmp_path: Path
) -> None:
    """The engine receives the spoken form; the transcript keeps the written text."""
    path = _write(tmp_path / "p.json", {"Radar": "Ray-dar"})
    audio_wiring.configure(tts_pronunciation_file=path)
    digest = audio_digest()

    asset = _post(digest.id).json()["data"]

    assert "Ray-dar semanal" in audio_wiring.tts.texts
    assert "Radar semanal" not in audio_wiring.tts.texts
    assert asset["segments"][0]["text"] == "Radar semanal"
    assert asset["version"].startswith("1.0+dict.")


def test_without_a_dictionary_the_version_is_unchanged(audio_wiring: Any, audio_digest: Callable[..., Digest]) -> None:
    """An absent dictionary leaves today's asset version and spoken text."""
    digest = audio_digest()

    asset = _post(digest.id).json()["data"]

    assert asset["version"] == "1.0"
    assert "Radar semanal" in audio_wiring.tts.texts
