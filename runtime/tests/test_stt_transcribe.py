"""
AmazonTranscribeSTT retries ``start_stream_transcription`` on throttling /
service-unavailable before any audio is sent, and fails fast on anything else.
The streaming client is faked; the retry sleep is patched out.
"""

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest
from amazon_transcribe.exceptions import (
    BadRequestException,
    LimitExceededException,
    ServiceUnavailableException,
)
from voice_kit import retry as retry_module
from voice_kit.providers.stt import AmazonTranscribeSTT


class FakeInputStream:
    def __init__(self):
        self.chunks = []
        self.ended = False

    async def send_audio_event(self, audio_chunk):
        self.chunks.append(audio_chunk)

    async def end_stream(self):
        self.ended = True


def transcript_event(text):
    alternative = SimpleNamespace(transcript=text)
    result = SimpleNamespace(is_partial=False, alternatives=[alternative])
    return SimpleNamespace(transcript=SimpleNamespace(results=[result]))


class FakeStream:
    def __init__(self, text):
        self.input_stream = FakeInputStream()
        self._text = text

    @property
    def output_stream(self):
        async def events():
            yield transcript_event(self._text)

        return events()


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.starts = 0
        self.streams = []

    async def start_stream_transcription(self, **kwargs):
        self.starts += 1
        outcome = self.script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        self.streams.append(outcome)
        return outcome


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fake_sleep(_seconds):
        return None

    monkeypatch.setattr(retry_module.asyncio, "sleep", fake_sleep)


def stt_with(client):
    stt = AmazonTranscribeSTT.__new__(AmazonTranscribeSTT)
    stt.client = client
    return stt


AUDIO = (16000, np.zeros(16000, dtype=np.int16))


@pytest.mark.parametrize(
    "failure",
    [LimitExceededException("slow down"), ServiceUnavailableException("busy")],
)
def test_a_throttled_start_is_retried_then_transcribes(failure):
    client = FakeClient([failure, FakeStream("i need help")])

    text = asyncio.run(stt_with(client).transcribe_stream(AUDIO))

    assert text == "i need help"
    assert client.starts == 2
    # Audio went only to the stream that actually opened.
    assert client.streams[0].input_stream.ended


def test_a_bad_request_is_not_retried():
    client = FakeClient([BadRequestException("bad rate"), FakeStream("x")])

    with pytest.raises(Exception, match="Transcription failed"):
        asyncio.run(stt_with(client).transcribe_stream(AUDIO))

    assert client.starts == 1


def test_gives_up_after_three_starts_with_the_existing_wrapping():
    client = FakeClient([LimitExceededException("limit")] * 3)

    with pytest.raises(Exception, match="Transcription failed") as exc:
        asyncio.run(stt_with(client).transcribe_stream(AUDIO))

    assert isinstance(exc.value.__cause__, LimitExceededException)
    assert client.starts == 3
