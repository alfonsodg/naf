"""Reasoning effort for reasoning models, in the report and the classifier adapters (#68)."""

import httpx
import pytest
from pydantic import ValidationError
from tests.unit.test_llm_classifier import ANSWER, ENTRY
from tests.unit.test_llm_classifier import _completion as classifier_completion
from tests.unit.test_llm_classifier import _settings as classifier_settings
from tests.unit.test_llm_classifier import _transport as classifier_transport
from tests.unit.test_llm_report import ENTRIES, _completion, _report, _settings, _transport

from app.adapters.llm.classifier import LLMClassifier
from app.adapters.llm.openai_report import OpenAIReportGenerator
from app.core.exceptions import ClassificationError, ReportGenerationError

EXHAUSTED = httpx.Response(
    200,
    json={"choices": [{"finish_reason": "length", "message": {"content": "", "reasoning": "..."}}]},
)


async def test_the_report_sends_the_configured_effort() -> None:
    """The normalized reasoning field travels with the request."""
    transport, _, payloads = _transport([_completion(_report())])

    await OpenAIReportGenerator(_settings(llm_reasoning_effort="low"), transport).generate(ENTRIES, {})

    assert payloads[0]["reasoning"] == {"effort": "low"}


async def test_no_effort_sends_no_reasoning_field() -> None:
    """Providers that reject the field keep working when nothing is configured."""
    transport, _, payloads = _transport([_completion(_report())])

    await OpenAIReportGenerator(_settings(), transport).generate(ENTRIES, {})

    assert "reasoning" not in payloads[0]


async def test_an_exhausted_budget_names_the_finish_reason() -> None:
    """An empty answer says why it is empty, so the failed edition explains itself."""
    transport, _, _ = _transport([EXHAUSTED])

    with pytest.raises(ReportGenerationError, match="finish_reason=length"):
        await OpenAIReportGenerator(_settings(), transport).generate(ENTRIES, {})


async def test_the_classifier_sends_the_effort_and_names_the_reason() -> None:
    """The classifier shares the client, so it gets the same field and diagnosis."""
    transport, payloads = classifier_transport([classifier_completion(ANSWER)])
    await LLMClassifier(classifier_settings(llm_reasoning_effort="minimal"), transport).classify(ENTRY)
    assert payloads[0]["reasoning"] == {"effort": "minimal"}

    empty_transport, _ = classifier_transport([EXHAUSTED])
    with pytest.raises(ClassificationError, match="finish_reason=length"):
        await LLMClassifier(classifier_settings(), empty_transport).classify(ENTRY)


def test_an_unknown_effort_is_rejected_at_startup() -> None:
    """A typo fails when the settings load, not on the first report."""
    with pytest.raises(ValidationError):
        _settings(llm_reasoning_effort="extreme")


async def test_none_turns_reasoning_off_on_models_that_allow_it() -> None:
    """`none` is the documented way to disable reasoning, so it is sent as is."""
    transport, _, payloads = _transport([_completion(_report())])

    await OpenAIReportGenerator(_settings(llm_reasoning_effort="none"), transport).generate(ENTRIES, {})

    assert payloads[0]["reasoning"] == {"effort": "none"}


@pytest.mark.parametrize("effort", ["", "none", "minimal", "low", "medium", "high"])
def test_every_documented_effort_loads(effort: str) -> None:
    """The values the deployment guide lists are the values the settings accept."""
    assert _settings(llm_reasoning_effort=effort).llm_reasoning_effort == effort
