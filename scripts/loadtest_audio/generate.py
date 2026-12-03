#!/usr/bin/env python3
"""
Synthesize the load test's recorded student lines with Amazon Polly.

Each `scripts/loadtest_audio/<scenario_id>/lines.json` is the source text: a
mix of helpful lines (written from that scenario's action descriptions, so the
referee scores them and games progress) and neutral ones. This writes one
16 kHz mono 16-bit WAV per line next to it, `<line id>.wav`. The WAVs are
committed, so this runs once per change to a `lines.json`, not per test run.

    python scripts/loadtest_audio/generate.py                  # missing WAVs only
    python scripts/loadtest_audio/generate.py --force          # all of them
    python scripts/loadtest_audio/generate.py --scenario scenario_2

Polly `SynthesizeSpeech` with the neural engine: a few hundred characters per
scenario, so a full run costs well under a cent.
"""

import argparse
import json
import wave
from pathlib import Path

AUDIO_DIR = Path(__file__).resolve().parent
SAMPLE_RATE = 16000
DEFAULT_VOICE = "Matthew"


def load_lines(scenario_dir: Path) -> list[dict]:
    return json.loads((scenario_dir / "lines.json").read_text())["lines"]


def write_wav(path: Path, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(pcm)


def synthesize(polly, text: str, voice: str) -> bytes:
    """Raw signed 16-bit little-endian mono PCM at 16 kHz."""
    response = polly.synthesize_speech(
        Text=text,
        OutputFormat="pcm",
        SampleRate=str(SAMPLE_RATE),
        VoiceId=voice,
        Engine="neural",
    )
    return response["AudioStream"].read()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="compass-test")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--scenario", help="Only this scenario folder")
    parser.add_argument("--force", action="store_true", help="Rewrite existing WAVs")
    args = parser.parse_args()

    import boto3

    polly = boto3.Session(profile_name=args.profile, region_name=args.region).client(
        "polly"
    )
    dirs = sorted(p.parent for p in AUDIO_DIR.glob("*/lines.json"))
    if args.scenario:
        dirs = [d for d in dirs if d.name == args.scenario]
    for scenario_dir in dirs:
        for line in load_lines(scenario_dir):
            path = scenario_dir / f"{line['id']}.wav"
            if path.exists() and not args.force:
                continue
            write_wav(path, synthesize(polly, line["text"], args.voice))
            print(f"  wrote {path.relative_to(AUDIO_DIR)}")


if __name__ == "__main__":
    main()
