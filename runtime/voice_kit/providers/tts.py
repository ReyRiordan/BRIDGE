"""
Text-to-speech providers.

Two providers behind one synchronous streaming interface (the pipeline runs
the sync generator in a worker thread so the event loop never blocks):

- ``PollyTTS`` (default) — generative engine over StartSpeechSynthesisStream,
  24 kHz PCM; keyless in deployed environments.
- ``InworldTTS`` — LINEAR16 at 48 kHz over Inworld's streaming HTTP API;
  requires INWORLD_API_KEY.
"""

import base64
import json
import logging
import threading
import time
from abc import ABC, abstractmethod
from typing import Iterator, Tuple

import boto3
import numpy as np
import requests
from numpy.typing import NDArray

from ..retry import retry_sync

logger = logging.getLogger(__name__)

# Inworld: (connect, read) seconds. The read timeout is per socket read, so it
# bounds a stalled stream, not a long reply.
INWORLD_TIMEOUT = (5, 20)
_INWORLD_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


_inworld_local = threading.local()


def _inworld_post(url: str, **kwargs) -> requests.Response:
    """POST on this thread's keep-alive ``requests.Session``.

    A container serves one student session, and each reply is synthesized in a
    worker thread, so a per-thread session lets every reply after the first
    reuse the open HTTPS connection instead of paying DNS + TCP + TLS again.
    Per thread because ``requests.Session`` is not guaranteed thread-safe.
    """
    session = getattr(_inworld_local, "session", None)
    if session is None:
        session = _inworld_local.session = requests.Session()
    return session.post(url, **kwargs)


def _is_retryable_inworld_error(exc: BaseException) -> bool:
    """429 / transient 5xx, or the request never got a response."""
    if isinstance(exc, requests.HTTPError):
        status = exc.response.status_code if exc.response is not None else None
        return status in _INWORLD_RETRYABLE_STATUSES
    return isinstance(exc, (requests.ConnectionError, requests.Timeout))


class BaseTTS(ABC):
    """Abstract base class for text-to-speech services."""

    @abstractmethod
    def stream_tts_sync(self, text: str) -> Iterator[Tuple[int, NDArray]]:
        """
        Synchronously stream TTS audio.

        Args:
            text: Text to synthesize

        Yields:
            Tuples of (sample_rate, audio_chunk)
        """
        pass


class InworldTTS(BaseTTS):
    """
    Inworld TTS implementation.

    Streams audio from Inworld API in LINEAR16 format at 48kHz.
    """

    def __init__(self, api_key: str, voice: str, model: str, speed: float = 1.0):
        """
        Initialize Inworld TTS client.

        Args:
            api_key: Inworld API key (Basic auth)
            voice: Voice ID (e.g., "Dennis", "Ashley")
            model: Model ID (e.g., "inworld-tts-1.5-mini")
            speed: Speaking rate (default: 1.0)
        """
        self.api_key = api_key
        self.voice = voice
        self.model = model
        self.speed = speed
        self.url = "https://api.inworld.ai/tts/v1/voice:stream"

    def stream_tts_sync(self, text: str) -> Iterator[Tuple[int, NDArray]]:
        """
        Stream audio from Inworld TTS.

        Args:
            text: Text to synthesize

        Yields:
            Tuples of (sample_rate, audio_chunk as float32 numpy array)

        Raises:
            requests.HTTPError: If API request fails

        Only the request phase (POST + status check) is retried, on 429, 5xx or
        a connection error / timeout. Inworld answers 429 to generations over
        the plan's concurrency limit and sends no ``Retry-After``, hence the
        jittered backoff. Nothing is retried once audio has been yielded: a
        replay would duplicate speech.

        Logs one ``[tts]`` INFO line per call with its phases, measured from
        the first attempt: ``headers`` (connect + request + response headers,
        retries included), ``first_audio`` and ``total``.
        """
        payload = {
            "text": text,
            "voiceId": self.voice,
            "modelId": self.model,
            "audio_config": {
                "audio_encoding": "LINEAR16",
                "sample_rate_hertz": 48000,
                "speakingRate": self.speed,
            },
        }

        headers = {
            "Authorization": f"Basic {self.api_key}",
            "Content-Type": "application/json",
        }

        def request() -> requests.Response:
            response = _inworld_post(
                self.url,
                json=payload,
                headers=headers,
                stream=True,
                timeout=INWORLD_TIMEOUT,
            )
            try:
                response.raise_for_status()
            except requests.HTTPError:
                response.close()
                raise
            return response

        started = time.perf_counter()
        response = retry_sync(
            request, retryable=_is_retryable_inworld_error, label="inworld-tts"
        )
        headers_s = time.perf_counter() - started
        first_audio_s = None

        sample_rate = payload["audio_config"]["sample_rate_hertz"]

        try:
            for sample_rate_out, waveform in self._decode(response, sample_rate):
                if first_audio_s is None:
                    first_audio_s = time.perf_counter() - started
                yield (sample_rate_out, waveform)
        finally:
            logger.info(
                "[tts] provider=inworld chars=%d headers=%.2fs first_audio=%s total=%.2fs",
                len(text),
                headers_s,
                "na" if first_audio_s is None else f"{first_audio_s:.2f}s",
                time.perf_counter() - started,
            )

    @staticmethod
    def _decode(response, sample_rate: int) -> Iterator[Tuple[int, NDArray]]:
        """The PCM chunks of one streamed Inworld response."""
        for line in response.iter_lines():
            if not line:
                continue
            try:
                # Decode if bytes
                if isinstance(line, bytes):
                    line = line.decode("utf-8")
                chunk = json.loads(line)

                audio_chunk = base64.b64decode(chunk["result"]["audioContent"])

                # Skip WAV header (44 bytes) — each streamed Inworld chunk is a
                # standalone WAV carrying its own header.
                if len(audio_chunk) > 44:
                    pcm = audio_chunk[44:]
                    # Convert raw bytes (16-bit signed) to numpy array
                    waveform = (
                        np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
                    )
                    yield (sample_rate, waveform)
                else:
                    logger.debug(
                        "Inworld TTS: dropping %d-byte chunk (header-only, no PCM)",
                        len(audio_chunk),
                    )

            except json.JSONDecodeError as e:
                logger.warning(
                    "Inworld TTS: JSON decode error on stream line: %s (line: %.200s)",
                    e,
                    line,
                )
                continue
            except Exception as e:
                logger.error(
                    "Inworld TTS: error processing chunk: %s (line: %.200s)",
                    e,
                    line,
                    exc_info=True,
                )
                continue


class PollyTTS(BaseTTS):
    """Amazon Polly TTS using StartSpeechSynthesisStream (generative engine, PCM 24kHz)."""

    SAMPLE_RATE = 24000

    def __init__(
        self,
        region: str,
        voice: str,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
    ):
        self.voice = voice
        # Static keys are a local-dev convenience only. In deployed (keyless)
        # environments they are unset, and boto3's default credential chain
        # resolves the task/execution role instead.
        client_kwargs = {"region_name": region}
        if access_key_id and secret_access_key:
            client_kwargs["aws_access_key_id"] = access_key_id
            client_kwargs["aws_secret_access_key"] = secret_access_key
        self.client = boto3.client("polly", **client_kwargs)

    def stream_tts_sync(self, text: str) -> Iterator[Tuple[int, NDArray]]:
        def action_stream():
            yield {"TextEvent": {"Text": text}}
            yield {"CloseStreamEvent": {}}

        # NOTE: this is the generative streaming action — IAM must grant
        # polly:StartSpeechSynthesisStream (NOT polly:SynthesizeSpeech).
        response = self.client.start_speech_synthesis_stream(
            Engine="generative",
            LanguageCode="en-US",
            OutputFormat="pcm",
            SampleRate=str(self.SAMPLE_RATE),
            VoiceId=self.voice,
            ActionStream=action_stream(),
        )

        for event in response["EventStream"]:
            if "AudioEvent" in event:
                raw = event["AudioEvent"]["AudioChunk"]
                waveform = (
                    np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                )
                yield (self.SAMPLE_RATE, waveform)


def get_tts_model(provider: str, voice: str, model: str = None, **kwargs) -> BaseTTS:
    """
    Factory function to get TTS model.

    Args:
        provider: TTS provider ("inworld" or "polly")
        voice: Voice ID
        model: Model ID (Inworld only)
        **kwargs: Additional options (speed, lang, etc.)

    Returns:
        Configured TTS model instance

    Raises:
        ValueError: If provider is not supported
    """
    from ..config import settings

    if provider == "inworld":
        if not settings.inworld_api_key:
            raise ValueError("Inworld API key not configured")
        return InworldTTS(
            api_key=settings.inworld_api_key,
            voice=voice,
            model=model,
            speed=kwargs.get("speed", 1.0),
        )
    elif provider == "polly":
        return PollyTTS(
            region=settings.aws_region,
            voice=voice,
            access_key_id=settings.aws_access_key_id,
            secret_access_key=settings.aws_secret_access_key,
        )
    else:
        raise ValueError(f"Unknown TTS provider: {provider}")
