"""
LLM providers (chat-completions path).

Two providers behind one ``BaseLLM.chat`` interface:

- ``OpenRouterChat`` — bearer-token auth against OpenRouter's
  ``/chat/completions``; supports provider-routing preferences.
- ``BedrockChat`` — AWS SigV4 request signing against an OpenAI-compatible
  Bedrock ``/chat/completions`` endpoint (``bedrock-mantle`` or
  ``bedrock-runtime``); keyless (execution role).
  Provider-routing preferences are silently ignored here.

Both send an optional output-token cap, log one ``[usage]`` line per call, and
retry throttling / transient 5xx / connection errors with jittered backoff
(``voice_kit.retry``). Bedrock reserves input + max output tokens against the
TPM quota when a request starts, so an uncapped request reserves the model's
default maximum: deployed config always sets a cap.
"""

import json
import logging
from abc import ABC, abstractmethod
from typing import Dict, List, Optional

import aiohttp
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.session import get_session

from ..config import ReasoningEffort, settings
from ..errors import UpstreamServiceError
from ..retry import retry_async

logger = logging.getLogger(__name__)

# Cached at module scope so the credential-provider chain (env -> shared config ->
# container/IMDS execution role) is resolved once per warm process, not per request.
# The resolved Credentials object refreshes its own frozen creds when role creds
# rotate. Tests patch this symbol to inject static credentials.
_botocore_session = get_session()


async def _raise_for_upstream_error(
    response: aiohttp.ClientResponse, provider: str
) -> None:
    """
    Raise ``UpstreamServiceError`` if the LLM provider returned a non-2xx status.

    Unlike ``response.raise_for_status()``, this reads the response body so the
    provider's actual error message (e.g. OpenRouter's "Reasoning is mandatory...")
    is preserved — both logged for diagnosis and surfaced to the client with CORS
    headers (see ``UpstreamServiceError``).
    """
    if response.status < 400:
        return

    body = await response.text()
    message = f"{provider} request failed with status {response.status}"
    print(f"{message}: {body}")
    raise UpstreamServiceError(
        message=f"The AI service returned an error (HTTP {response.status}).",
        details={"provider": provider, "status": response.status, "body": body[:2000]},
        upstream_status=response.status,
    )


# Upstream statuses worth another attempt: throttling and transient 5xx. Any
# other 4xx (bad request, auth, unknown model) is deterministic and fails fast.
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


def _is_retryable_chat_error(exc: BaseException) -> bool:
    if isinstance(exc, UpstreamServiceError):
        return exc.upstream_status in _RETRYABLE_STATUSES
    return isinstance(exc, aiohttp.ClientConnectionError)


def _log_usage(data: Dict, label: str, model: str) -> None:
    """One INFO line per call from the response's ``usage`` object.

    A log line rather than a metric on purpose: CloudWatch Logs Insights is
    what sizes the Bedrock TPM quota from these. Missing fields log as ``na``.
    """
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        usage = {}
    details = usage.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    logger.info(
        "[usage] label=%s model=%s prompt=%s completion=%s reasoning=%s",
        label,
        model,
        usage.get("prompt_tokens", "na"),
        usage.get("completion_tokens", "na"),
        "na" if reasoning is None else reasoning,
    )


def _extract_chat_content(data: Dict, provider: str) -> str:
    """
    Pull ``choices[0].message.content`` out of a chat-completions payload.

    A 200 with a non-standard body (missing/empty ``choices``, no ``message``,
    non-string ``content``) would otherwise raise a bare ``KeyError``/``IndexError``
    that escapes as a CORS-less 500. Raised as a retriable (502-equivalent)
    ``UpstreamServiceError`` instead: a malformed 200 is transient from the
    caller's perspective.
    """
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise UpstreamServiceError(
            message="The AI service returned a malformed response.",
            details={
                "provider": provider,
                "error": f"malformed provider response: {e!r}",
            },
            upstream_status=502,
        )
    if not isinstance(content, str):
        raise UpstreamServiceError(
            message="The AI service returned a malformed response.",
            details={
                "provider": provider,
                "error": f"malformed provider response: content is {type(content).__name__}",
            },
            upstream_status=502,
        )
    return content


class BaseLLM(ABC):
    """Abstract base class for LLM providers."""

    @abstractmethod
    async def chat(
        self,
        messages: List[Dict],
        system_prompt: str,
        response_format: Optional[Dict] = None,
    ) -> str:
        """
        Generate a response from the LLM.

        Args:
            messages: Conversation history as list of {"role": str, "content": str}
            system_prompt: System instructions
            response_format: Optional OpenAI-style structured-output spec (e.g.
                ``{"type": "json_schema", "json_schema": {...}}``). Providers that
                cannot honor it ignore it rather than failing the turn.

        Returns:
            Generated response text
        """
        ...


class OpenRouterChat(BaseLLM):
    """
    OpenRouter LLM integration.

    Uses OpenRouter's API to generate responses based on conversation
    history and system prompts.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str = "anthropic/claude-haiku-4.5",
        reasoning_effort: ReasoningEffort = "none",
        timeout_seconds: int = 120,
        providers: Optional[List[str]] = None,
        require_parameters: bool = False,
        max_tokens: Optional[int] = None,
        label: str = "llm",
    ):
        self.api_key = api_key
        self.url = f"{base_url}/chat/completions"
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self.providers = providers
        # OpenRouter routes to whichever backend serves the model; one that does
        # not support response_format would 400 the request. require_parameters
        # restricts routing to backends supporting every parameter we send.
        self.require_parameters = require_parameters
        # Output-token cap, sent as max_tokens for parity with Bedrock's cap.
        # None or 0 sends no cap.
        self.max_tokens = max_tokens
        self.label = label

    async def chat(
        self,
        messages: List[Dict],
        system_prompt: str,
        response_format: Optional[Dict] = None,
    ) -> str:
        """
        Generate response using OpenRouter LLM.

        Args:
            messages: Conversation history as list of {"role": str, "content": str}
            system_prompt: System instructions
            response_format: Optional structured-output spec, passed through to
                OpenRouter unchanged. Pair it with ``require_parameters=True``.

        Returns:
            Generated response text

        Raises:
            aiohttp.ClientError: If API request fails
        """
        payload = {
            "model": self.model,
            "reasoning": {"effort": self.reasoning_effort},
            "messages": [],
        }

        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens

        if response_format:
            payload["response_format"] = response_format

        provider_prefs: Dict = {}
        if self.providers:
            provider_prefs["order"] = self.providers
        if self.require_parameters:
            provider_prefs["require_parameters"] = True
        if provider_prefs:
            payload["provider"] = provider_prefs

        if system_prompt:
            payload["messages"].append({"role": "system", "content": system_prompt})

        payload["messages"].extend(messages)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        async def post() -> Dict:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.url, json=payload, headers=headers, timeout=self.timeout
                ) as response:
                    await _raise_for_upstream_error(response, "OpenRouter")
                    return await response.json()

        data = await retry_async(
            post, retryable=_is_retryable_chat_error, label=f"openrouter-{self.label}"
        )
        _log_usage(data, self.label, self.model)
        return _extract_chat_content(data, "OpenRouter")


class _BedrockSigV4Mixin:
    """
    AWS SigV4 request signing for the OpenAI-compatible Bedrock endpoints
    (``bedrock-mantle`` and ``bedrock-runtime``).

    Authenticates with the runtime's IAM execution role (no static keys, no bearer
    token). The signing is endpoint-agnostic — it signs whatever ``(url, body)`` it
    is given.
    """

    def _init_signing(self, region: str, sigv4_service: str) -> None:
        """Store the signing scope and resolve credentials once from the chain."""
        self.region = region
        self.sigv4_service = sigv4_service
        # Resolve once from the credential-provider chain. Returns None when nothing
        # is configured (e.g. offline/tests) WITHOUT raising — signing then raises in
        # chat(), so the get_llm_model factory can be unit-tested AWS-free.
        self._credentials = _botocore_session.get_credentials()

    def _sign(self, url: str, body: bytes) -> Dict[str, str]:
        """Produce SigV4 headers for a POST of exactly ``body`` to ``url``."""
        # Only Content-Type is attached pre-signing, so it is the only non-host
        # header that becomes part of SignedHeaders and must reach aiohttp verbatim.
        # botocore derives the host from the URL; do NOT set it manually (a mismatched
        # host is the classic SigV4 break). Bedrock is not S3, so no
        # X-Amz-Content-SHA256 header is added — the payload hash goes into the
        # canonical request only.
        request = AWSRequest(
            method="POST",
            url=url,
            data=body,
            headers={"Content-Type": "application/json"},
        )
        # Per-request frozen creds: for role credentials this returns a fresh
        # ReadOnlyCredentials and transparently refreshes when they near expiry.
        frozen = self._credentials.get_frozen_credentials()
        SigV4Auth(frozen, self.sigv4_service, self.region).add_auth(request)
        return dict(request.headers)


class BedrockChat(_BedrockSigV4Mixin, BaseLLM):
    """
    AWS Bedrock LLM integration via an OpenAI-compatible ``/chat/completions``
    endpoint: ``bedrock-mantle`` (sign as ``bedrock-mantle``) or
    ``bedrock-runtime``'s ``/openai/v1`` (sign as ``bedrock``).

    Authenticates with AWS SigV4 request signing using the runtime's IAM execution
    role (no static keys, no bearer token). Always sends a ``reasoning_effort`` level.
    Ignores OpenRouter-specific fields (e.g. providers). Model availability differs
    per endpoint — e.g. ``us.openai.gpt-6-luna`` is served on bedrock-runtime's
    chat-completions but not mantle's — and this kit does not carry the Responses
    API, so the voice path always uses chat-completions.
    """

    def __init__(
        self,
        base_url: str,
        region: str,
        model: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        reasoning_effort: ReasoningEffort = "none",
        timeout_seconds: int = 120,
        sigv4_service: str = "bedrock-mantle",
        max_tokens: Optional[int] = None,
        label: str = "llm",
    ):
        self.url = f"{base_url}/chat/completions"
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        # Output-token cap (reasoning tokens included), sent as
        # max_completion_tokens. None or 0 sends no cap — and then Bedrock
        # reserves the model's default maximum against the TPM quota.
        self.max_tokens = max_tokens
        self.label = label
        self._init_signing(region, sigv4_service)

    async def chat(
        self,
        messages: List[Dict],
        system_prompt: str,
        response_format: Optional[Dict] = None,
    ) -> str:
        """
        Generate response using AWS Bedrock LLM.

        Args:
            messages: Conversation history as list of {"role": str, "content": str}
            system_prompt: System instructions
            response_format: Accepted and IGNORED (warned once per call). Raising
                instead would turn a config mismatch into a hard per-turn failure;
                callers that need structure must tolerate unconstrained output.

        Returns:
            Generated response text

        Raises:
            aiohttp.ClientError: If API request fails
        """
        if response_format:
            logger.warning(
                "BedrockChat ignores response_format (%s): structured output is "
                "not supported by this client",
                response_format.get("type", "unknown"),
            )

        payload: Dict = {
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "messages": [],
        }

        if self.max_tokens:
            payload["max_completion_tokens"] = self.max_tokens

        if system_prompt:
            payload["messages"].append({"role": "system", "content": system_prompt})

        payload["messages"].extend(messages)

        # Serialize ONCE. The exact bytes we sign must be the exact bytes we send —
        # re-serializing (json=payload) would change spacing/ordering and invalidate
        # the signature (403 InvalidSignature). So data=body, not json=.
        body = json.dumps(payload).encode("utf-8")

        async def post() -> Dict:
            # Signed per attempt: a retry carries a fresh X-Amz-Date.
            headers = self._sign(self.url, body)
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.url, data=body, headers=headers, timeout=self.timeout
                ) as response:
                    await _raise_for_upstream_error(response, "Bedrock")
                    return await response.json()

        data = await retry_async(
            post, retryable=_is_retryable_chat_error, label=f"bedrock-{self.label}"
        )
        _log_usage(data, self.label, self.model)
        return _extract_chat_content(data, "Bedrock")


def get_llm_model(
    provider: str = "openrouter",
    model: str = "anthropic/claude-haiku-4.5",
    reasoning_effort: ReasoningEffort = "none",
    timeout_seconds: int = 120,
    providers: Optional[List[str]] = None,
    max_tokens: Optional[int] = None,
    label: str = "llm",
) -> BaseLLM:
    """
    Factory that returns the appropriate LLM provider instance.

    Args:
        provider: Provider name — "openrouter" or "bedrock"
        model: Model identifier (format depends on provider)
        reasoning_effort: Reasoning effort level passed through to the provider
        timeout_seconds: Request timeout in seconds
        providers: OpenRouter-specific provider routing list (ignored by BedrockChat)
        max_tokens: Output-token cap; None or 0 sends none
        label: Caller name for the ``[usage]`` log line (e.g. "patient")

    Returns:
        BaseLLM: Configured provider instance

    Raises:
        ValueError: If provider name is not recognized
    """
    if provider == "openrouter":
        return OpenRouterChat(
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            model=model,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
            providers=providers,
            max_tokens=max_tokens,
            label=label,
        )
    elif provider == "bedrock":
        return BedrockChat(
            base_url=settings.aws_bedrock_base_url,
            region=settings.aws_region,
            sigv4_service=settings.aws_bedrock_sigv4_service,
            model=model,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
            max_tokens=max_tokens,
            label=label,
        )
    else:
        raise ValueError(
            f"Unknown LLM provider: {provider!r}. Must be 'openrouter' or 'bedrock'."
        )
