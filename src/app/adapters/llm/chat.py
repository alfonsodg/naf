"""Minimal OpenAI-compatible chat client shared by the LLM adapters.

One client owns one ``httpx.AsyncClient`` so the adapter reuses the connection.
Transport failures, status failures, and unexpected payloads become ``NafError``:
callers translate them into their own domain error without leaking the API key
or the provider's raw body.
"""

from typing import Any, cast

import httpx

from app.core.exceptions import NafError

CHAT_PATH = "chat/completions"
TEMPERATURE = 0.0


def reasoning_fields(effort: str) -> dict[str, Any]:
    """Return the request field that sets the reasoning effort, or nothing when unset.

    The ``reasoning.effort`` shape is the one OpenRouter normalizes across
    providers; leaving it out keeps providers that reject the field working.
    """
    return {"reasoning": {"effort": effort}} if effort else {}


def empty_reason(data: dict[str, Any]) -> str:
    """Explain an empty completion with the finish reason the provider gave."""
    try:
        finish = data["choices"][0].get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError):
        finish = None
    if finish == "length":
        return "the output budget was exhausted before any answer (finish_reason=length)"
    return f"the completion was empty (finish_reason={finish})"


class ChatClient:
    """Ask an OpenAI-compatible endpoint for one JSON completion."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
        reasoning_effort: str = "",
    ) -> None:
        """Bind the client to one provider configuration."""
        self._api_key = api_key
        self._model = model
        self._reasoning = reasoning_fields(reasoning_effort)
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)

    async def complete(self, messages: list[dict[str, str]], *, max_tokens: int | None = None) -> str:
        """Return the text of one completion, requesting a JSON object."""
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": TEMPERATURE,
            "response_format": {"type": "json_object"},
            **self._reasoning,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        response = await self._post(payload)
        if response.status_code == 400:
            # Several OpenAI-compatible providers reject response_format outright.
            payload.pop("response_format", None)
            response = await self._post(payload)
        if response.status_code >= 400:
            raise NafError(f"the chat provider answered {response.status_code}")

        try:
            data = cast(dict[str, Any], response.json())
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise NafError("the chat provider returned an unexpected response") from exc
        if not isinstance(content, str) or not content.strip():
            raise NafError(f"the chat provider returned no answer: {empty_reason(data)}")
        return content

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        """Send one completion request, normalising transport failures."""
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            return await self._client.post(CHAT_PATH, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise NafError(f"the chat provider could not be reached: {exc}") from exc
