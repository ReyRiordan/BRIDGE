"""
InworldTTS request-phase retry: a 429 then 200 yields audio, the (connect,
read) timeout reaches ``requests.post``, a 4xx is not retried, and nothing is
retried once a chunk has been yielded. ``requests.post`` and the retry sleep
are faked.
"""

import base64
import json

import numpy as np
import pytest
import requests
from voice_kit import retry as retry_module
from voice_kit.providers import tts as tts_module
from voice_kit.providers.tts import INWORLD_TIMEOUT, InworldTTS


def audio_line(samples=(1000, -1000, 0, 500)) -> bytes:
    """One streamed Inworld line: a standalone WAV (44-byte header + PCM)."""
    wav = b"\0" * 44 + np.array(samples, dtype=np.int16).tobytes()
    content = base64.b64encode(wav).decode()
    return json.dumps({"result": {"audioContent": content}}).encode()


class FakeResponse:
    def __init__(self, status, lines=(), fail_after=None):
        self.status_code = status
        self._lines = list(lines)
        self._fail_after = fail_after
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error", response=self)

    def iter_lines(self):
        for i, line in enumerate(self._lines):
            if self._fail_after is not None and i == self._fail_after:
                raise requests.ConnectionError("stream dropped")
            yield line
        if self._fail_after is not None and self._fail_after >= len(self._lines):
            raise requests.ConnectionError("stream dropped")

    def close(self):
        self.closed = True


@pytest.fixture
def post(monkeypatch):
    """Scripted requests.post: each call pops the next outcome."""
    script = []
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs)
        outcome = script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(tts_module.requests, "post", fake_post)
    monkeypatch.setattr(retry_module.time, "sleep", lambda _s: None)
    fake_post.script = script
    fake_post.calls = calls
    return fake_post


def tts():
    return InworldTTS(api_key="k", voice="Ashley", model="inworld-tts-1.5-mini")


def test_429_then_200_yields_audio(post):
    throttled = FakeResponse(429)
    post.script.extend([throttled, FakeResponse(200, [audio_line()])])

    chunks = list(tts().stream_tts_sync("hello"))

    assert len(chunks) == 1
    sample_rate, waveform = chunks[0]
    assert sample_rate == 48000
    assert waveform.dtype == np.float32 and len(waveform) == 4
    assert len(post.calls) == 2
    # The throttled response's connection is released before the retry.
    assert throttled.closed


@pytest.mark.parametrize(
    "failure", [requests.ConnectionError("refused"), requests.Timeout("slow")]
)
def test_connection_errors_and_timeouts_are_retried(post, failure):
    post.script.extend([failure, FakeResponse(200, [audio_line()])])

    assert len(list(tts().stream_tts_sync("hello"))) == 1
    assert len(post.calls) == 2


def test_the_timeout_is_passed_to_requests_post(post):
    post.script.append(FakeResponse(200, [audio_line()]))

    list(tts().stream_tts_sync("hello"))

    assert post.calls[0]["timeout"] == INWORLD_TIMEOUT == (5, 20)
    assert post.calls[0]["stream"] is True


@pytest.mark.parametrize("status", [400, 401])
def test_a_4xx_is_not_retried(post, status):
    post.script.extend([FakeResponse(status), FakeResponse(200, [audio_line()])])

    with pytest.raises(requests.HTTPError):
        list(tts().stream_tts_sync("hello"))

    assert len(post.calls) == 1


def test_no_retry_once_a_chunk_has_been_yielded(post):
    # First chunk arrives, then the stream drops mid-reply.
    post.script.extend(
        [
            FakeResponse(200, [audio_line(), audio_line()], fail_after=1),
            FakeResponse(200, [audio_line()]),
        ]
    )

    stream = tts().stream_tts_sync("hello")
    assert next(stream)[0] == 48000
    with pytest.raises(requests.ConnectionError):
        next(stream)

    assert len(post.calls) == 1
