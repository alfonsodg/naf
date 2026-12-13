"""The Alexa skill package ships one English model whose intents the skill handles (#72)."""

import json
from pathlib import Path

from app.services import alexa_skill

PACKAGE = Path(__file__).resolve().parents[2] / "alexa" / "skill-package"
CUSTOM_INTENTS = {"LatestReportIntent", "NewReportIntent"}


def _models() -> list[Path]:
    """Return every interaction model in the package."""
    return sorted((PACKAGE / "interactionModels" / "custom").glob("*.json"))


def test_the_package_only_ships_the_english_model() -> None:
    """Only the en-US locale exists, in the models and in the manifest."""
    assert [model.name for model in _models()] == ["en-US.json"]
    manifest = json.loads((PACKAGE / "skill.json").read_text(encoding="utf-8"))
    assert set(manifest["manifest"]["publishingInformation"]["locales"]) == {"en-US"}


def test_the_custom_intents_have_english_names_the_skill_handles() -> None:
    """The model declares the English intent names and the handler reacts to them."""
    model = json.loads(_models()[0].read_text(encoding="utf-8"))
    names = {item["name"] for item in model["interactionModel"]["languageModel"]["intents"]}
    assert names >= CUSTOM_INTENTS
    source = Path(alexa_skill.__file__).read_text(encoding="utf-8")
    assert all(f'"{name}"' in source for name in CUSTOM_INTENTS)
    assert not any(name.startswith(("Ultimo", "Nuevo")) for name in names)
