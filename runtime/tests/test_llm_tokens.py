"""
Token caps, usage logging and retries on the chat-completions providers.

The cap is sent only when set (Bedrock: ``max_completion_tokens``, OpenRouter:
``max_tokens``); every call logs one ``[usage]`` line; a 429 / 5xx / connection
error is retried and a 400 is not. aiohttp and the retry sleep are faked, so
nothing touches the network or waits.
"""

import asyncio
import json
import logging

import aiohttp
import pytest
from voice_kit import retry as retry_module
from voice_kit.errors import UpstreamServiceError
from voice_kit.providers import llm as llm_module
from voice_kit.providers.llm import BedrockChat, OpenRouterChat, get_llm_model

USAGE = {
    "prompt_tokens": 812,
    "completion_tokens": 64,
    "completion_tokens_details": {"reasoning_tokens": 40},
}


def reply(content="ok", usage=USAGE):
    body = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return body


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def json(self):
        return self._payload

    async def text(self):
        return json.dumps(self._payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Serves the scripted outcomes in order; records every POST."""

    script = []
    calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, **kwargs):
        FakeSession.calls.append({"url": url, **kwargs})
        outcome = FakeSession.script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        status, payload = outcome
        return FakeResponse(status, payload)


@pytest.fixture
def http(monkeypatch):
    FakeSession.script = []
    FakeSession.calls = []
    monkeypatch.setattr(llm_module.aiohttp, "ClientSession", FakeSession)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(retry_module.asyncio, "sleep", no_sleep)
    return FakeSession


def bedrock(monkeypatch, **kwargs):
    monkeypatch.setattr(BedrockChat, "_sign", lambda self, url, body: {})
    return BedrockChat(
        base_url="https://bedrock.test/openai/v1",
        region="us-east-1",
        model="us.openai.gpt-6-luna",
        **kwargs,
    )


def openrouter(**kwargs):
    return OpenRouterChat(
        api_key="k", base_url="https://openrouter.test/api/v1", **kwargs
    )


def chat(client):
    return asyncio.run(client.chat([{"role": "user", "content": "hi"}], "sys"))


def bedrock_payload(call):
    return json.loads(call["data"])


# --- the cap -----------------------------------------------------------------


def test_bedrock_sends_max_completion_tokens_when_set(http, monkeypatch):
    http.script = [(200, reply())]

    chat(bedrock(monkeypatch, max_tokens=4096))

    payload = bedrock_payload(http.calls[0])
    assert payload["max_completion_tokens"] == 4096
    assert "max_tokens" not in payload


@pytest.mark.parametrize("cap", [None, 0])
def test_bedrock_sends_no_cap_when_unset_or_zero(http, monkeypatch, cap):
    http.script = [(200, reply())]

    chat(bedrock(monkeypatch, max_tokens=cap))

    payload = bedrock_payload(http.calls[0])
    assert "max_completion_tokens" not in payload
    assert "max_tokens" not in payload


def test_openrouter_sends_max_tokens_when_set(http):
    http.script = [(200, reply()), (200, reply())]

    chat(openrouter(max_tokens=2048))
    chat(openrouter())

    assert http.calls[0]["json"]["max_tokens"] == 2048
    assert "max_tokens" not in http.calls[1]["json"]


def test_get_llm_model_threads_the_cap_and_label():
    client = get_llm_model(provider="openrouter", max_tokens=123, label="patient")

    assert client.max_tokens == 123
    assert client.label == "patient"


# --- the [usage] line ----------------------------------------------------------


def test_usage_is_logged_with_reasoning_tokens(http, monkeypatch, caplog):
    http.script = [(200, reply())]

    with caplog.at_level(logging.INFO, logger=llm_module.__name__):
        chat(bedrock(monkeypatch, label="referee"))

    assert (
        "[usage] label=referee model=us.openai.gpt-6-luna "
        "prompt=812 completion=64 reasoning=40"
    ) in caplog.text


def test_usage_without_reasoning_tokens_logs_na(http, caplog):
    http.script = [(200, reply(usage={"prompt_tokens": 10, "completion_tokens": 3}))]

    with caplog.at_level(logging.INFO, logger=llm_module.__name__):
        chat(openrouter(model="m", label="patient"))

    assert "[usage] label=patient model=m prompt=10 completion=3 reasoning=na" in (
        caplog.text
    )


def test_a_missing_usage_object_still_logs_and_returns(http, caplog):
    http.script = [(200, reply(content="fine", usage=None))]

    with caplog.at_level(logging.INFO, logger=llm_module.__name__):
        assert chat(openrouter(model="m")) == "fine"

    assert "prompt=na completion=na reasoning=na" in caplog.text


# --- retries -----------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_bedrock_retries_throttling_and_transient_5xx(http, monkeypatch, status):
    http.script = [(status, {"message": "slow down"}), (200, reply("after retry"))]

    assert chat(bedrock(monkeypatch)) == "after retry"
    assert len(http.calls) == 2


def test_openrouter_429_then_200_returns_content(http):
    http.script = [(429, {"error": "rate limited"}), (200, reply("ok"))]

    assert chat(openrouter()) == "ok"
    assert len(http.calls) == 2


def test_a_connection_error_is_retried(http, monkeypatch):
    http.script = [aiohttp.ClientConnectionError("reset"), (200, reply("ok"))]

    assert chat(bedrock(monkeypatch)) == "ok"


@pytest.mark.parametrize("status", [400, 403])
def test_a_4xx_is_not_retried(http, monkeypatch, status):
    http.script = [(status, {"message": "bad"}), (200, reply())]

    with pytest.raises(UpstreamServiceError) as exc:
        chat(bedrock(monkeypatch))

    assert exc.value.upstream_status == status
    assert len(http.calls) == 1


def test_gives_up_after_three_attempts(http):
    http.script = [(503, {}), (503, {}), (503, {}), (200, reply())]

    with pytest.raises(UpstreamServiceError):
        chat(openrouter())

    assert len(http.calls) == 3


def test_bedrock_signs_each_attempt(http, monkeypatch):
    signed = []
    client = bedrock(monkeypatch)
    monkeypatch.setattr(
        BedrockChat, "_sign", lambda self, url, body: signed.append(body) or {}
    )
    http.script = [(429, {}), (200, reply())]

    chat(client)

    # Same bytes each time (SigV4 exact-bytes), signed afresh per attempt.
    assert len(signed) == 2
    assert signed[0] == signed[1] == http.calls[0]["data"] == http.calls[1]["data"]


# --- LLM_MAX_TOKENS ------------------------------------------------------------


@pytest.mark.parametrize(("raw", "expected"), [("4096", 4096), ("", None)])
def test_llm_max_tokens_env(monkeypatch, raw, expected):
    from voice_kit.config import VoiceKitSettings

    monkeypatch.setenv("LLM_MAX_TOKENS", raw)

    assert VoiceKitSettings(_env_file=None).llm_max_tokens == expected


def test_llm_max_tokens_defaults_to_none(monkeypatch):
    from voice_kit.config import VoiceKitSettings

    monkeypatch.delenv("LLM_MAX_TOKENS", raising=False)

    assert VoiceKitSettings(_env_file=None).llm_max_tokens is None
