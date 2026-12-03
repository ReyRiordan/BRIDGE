#!/usr/bin/env python3
"""
Headless load generator: N real Voice-mode sessions against the deployed stack.

Each client is an aiortc peer doing what a student's browser does: `POST
/sessions` (NetID `loadtest`, mode `voice`), `/start`, a non-trickle offer
over the KVS TURN relay, then a recorded student line every 15 s +/- 3 s
(`scripts/loadtest_audio/<scenario_id>/*.wav`) with silence in between, until
`game_over` or 330 s. `/end` runs in a `finally`, like the cloud probe. That
exercises every limited path: TURN, Transcribe, both Bedrock agents, Inworld
and DynamoDB.

    python scripts/load_test.py run --sessions 1                    # baseline
    python scripts/load_test.py run --sessions 25 --ramp-seconds 10
    python scripts/load_test.py run --sessions 300 --ramp-seconds 60 --processes 16
    python scripts/load_test.py summary loadtest-results/<run>
    python scripts/load_test.py purge                                # delete loadtest records

Clients are sharded round-robin over `--processes` worker processes (one asyncio
loop each); the N start times are spread uniformly over `--ramp-seconds`.

Per turn it measures the **reply latency** (end of the played line to the
first inbound audio frame above the silence threshold that follows at least
`ONSET_GAP_S` of silence) and the **text latency** (end of the played line to
the patient's `transcript_update`). Replies are matched to turns first in,
first out. Per session it records the ICE outcome and time to connect, the
HTTP status of every control-plane call, and the `game_over` status and
reason. `run` writes `sessions.csv` + `turns.csv` and prints the summary.

Server-side numbers (tokens, provider timings, retries, throttles) come from
CloudWatch Logs Insights, not from here: see the Load test runbook in
docs/backend/deployment.md.

Every session is a real, billable AgentCore session and a real record in
`BridgeSessions`; purge the records after each stage.
"""

import argparse
import asyncio
import csv
import fractions
import json
import math
import os
import random
import sys
import time
import wave
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from cloud_voice_probe import build_peer_connection, candidate_lines, default_api_base
from local_voice_smoke import fail, ok

REPO_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = Path(__file__).resolve().parent / "loadtest_audio"
RESULTS_DIR = REPO_ROOT / "loadtest-results"

LOADTEST_NETID = "loadtest"

# Student pacing: one line every TURN_INTERVAL_S +/- TURN_JITTER_S.
TURN_INTERVAL_S = 15.0
TURN_JITTER_S = 3.0
# Hard stop per session, counted from its scheduled start: the 300 s case
# plus margin for connecting and the final game_over.
SESSION_CAP_S = 330.0

# The cloud probe's budgets: a cold container and a TURN allocation over the
# internet, now with 300 of them arriving together.
GATHER_TIMEOUT = 20
ICE_CONNECT_TIMEOUT = 30
HTTP_TIMEOUT = 90

# Outbound audio: what a browser mic track sends, 20 ms frames at 48 kHz mono.
SAMPLE_RATE = 48000
SAMPLES_PER_FRAME = 960
FRAME_S = SAMPLES_PER_FRAME / SAMPLE_RATE

# Inbound speech detection on int16 samples. Decoded Opus silence sits in the
# tens; TTS speech is in the thousands.
SILENCE_RMS = 300.0
# A reply onset is a voiced frame after at least this much silence, so one
# reply's later syllables never count as the start of the next.
ONSET_GAP_S = 0.6


# --- results ------------------------------------------------------------------


@dataclass
class TurnResult:
    session_index: int
    session_id: str
    turn: int
    line: str
    reply_latency_s: float | None = None
    text_latency_s: float | None = None


@dataclass
class SessionResult:
    session_index: int
    scenario_id: str
    scheduled_offset_s: float
    session_id: str = ""
    ice_state: str = "not_attempted"
    connect_s: float | None = None
    # "<call>=<status>" per control-plane call, in order.
    http: list[str] = field(default_factory=list)
    game_over_status: str = ""
    game_over_reason: str = ""
    ended_by: str = ""  # game_over | cap | error
    errors: list[str] = field(default_factory=list)
    turns: list[TurnResult] = field(default_factory=list)


SESSION_FIELDS = [
    "session_index",
    "scenario_id",
    "scheduled_offset_s",
    "session_id",
    "ice_state",
    "connect_s",
    "http",
    "non_2xx",
    "turns",
    "game_over_status",
    "game_over_reason",
    "ended_by",
    "errors",
]
TURN_FIELDS = [
    "session_index",
    "session_id",
    "turn",
    "line",
    "reply_latency_s",
    "text_latency_s",
]


def non_2xx(http: list[str]) -> int:
    return sum(1 for call in http if not call.rsplit("=", 1)[1].startswith("2"))


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def write_results(out_dir: Path, results: list[SessionResult]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "sessions.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SESSION_FIELDS)
        writer.writeheader()
        for r in sorted(results, key=lambda r: r.session_index):
            row = asdict(r)
            row.pop("turns")
            row["http"] = ";".join(r.http)
            row["errors"] = ";".join(r.errors)
            row["non_2xx"] = non_2xx(r.http)
            row["turns"] = len(r.turns)
            writer.writerow({k: _cell(v) for k, v in row.items()})
    with open(out_dir / "turns.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=TURN_FIELDS)
        writer.writeheader()
        for r in sorted(results, key=lambda r: r.session_index):
            for t in r.turns:
                writer.writerow({k: _cell(v) for k, v in asdict(t).items()})


# --- summary ------------------------------------------------------------------


def percentile(values: list[float], p: float) -> float | None:
    """Linear-interpolated percentile (p in 0..100); None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * p / 100
    low = math.floor(rank)
    high = math.ceil(rank)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


@dataclass
class LatencyStats:
    count: int
    p50: float | None
    p95: float | None
    max: float | None

    @classmethod
    def of(cls, values: list[float]) -> "LatencyStats":
        return cls(
            len(values),
            percentile(values, 50),
            percentile(values, 95),
            max(values) if values else None,
        )


@dataclass
class Summary:
    sessions: int
    turns: int
    ice_failures: int
    non_2xx: int
    reply: LatencyStats
    text: LatencyStats
    unanswered_turns: int
    errors: Counter
    game_over: Counter
    ended_by: Counter


def summarize(results_dir: Path) -> Summary:
    """Read a run's sessions.csv + turns.csv into the headline numbers."""
    results_dir = Path(results_dir)
    with open(results_dir / "sessions.csv", newline="") as f:
        sessions = list(csv.DictReader(f))
    with open(results_dir / "turns.csv", newline="") as f:
        turns = list(csv.DictReader(f))

    errors: Counter = Counter()
    for s in sessions:
        errors.update(e for e in s["errors"].split(";") if e)
    reply = [float(t["reply_latency_s"]) for t in turns if t["reply_latency_s"]]
    text = [float(t["text_latency_s"]) for t in turns if t["text_latency_s"]]
    return Summary(
        sessions=len(sessions),
        turns=len(turns),
        ice_failures=sum(1 for s in sessions if s["ice_state"] != "connected"),
        non_2xx=sum(int(s["non_2xx"] or 0) for s in sessions),
        reply=LatencyStats.of(reply),
        text=LatencyStats.of(text),
        unanswered_turns=sum(
            1 for t in turns if not t["reply_latency_s"] and not t["text_latency_s"]
        ),
        errors=errors,
        game_over=Counter(s["game_over_status"] or "none" for s in sessions),
        ended_by=Counter(s["ended_by"] or "none" for s in sessions),
    )


def format_summary(summary: Summary) -> str:
    def secs(value: float | None) -> str:
        return "-" if value is None else f"{value:.2f}s"

    def latency(name: str, stats: LatencyStats) -> str:
        return (
            f"  {name:<14} n={stats.count:<5} p50={secs(stats.p50)}  "
            f"p95={secs(stats.p95)}  max={secs(stats.max)}"
        )

    def counts(counter: Counter) -> str:
        return ", ".join(f"{k}={v}" for k, v in sorted(counter.items())) or "none"

    return "\n".join(
        [
            f"  sessions       {summary.sessions}  (turns {summary.turns}, "
            f"unanswered {summary.unanswered_turns})",
            f"  ICE failures   {summary.ice_failures}",
            f"  non-2xx calls  {summary.non_2xx}",
            latency("reply latency", summary.reply),
            latency("text latency", summary.text),
            f"  game_over      {counts(summary.game_over)}",
            f"  ended by       {counts(summary.ended_by)}",
            f"  errors         {counts(summary.errors)}",
        ]
    )


# --- audio --------------------------------------------------------------------


def frame_rms(samples) -> float:
    """RMS of one frame of int16 samples (any shape)."""
    import numpy as np

    data = np.asarray(samples, dtype=np.float64)
    if data.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(data))))


class OnsetDetector:
    """Turns a stream of inbound frames into reply onsets: a frame above
    SILENCE_RMS after at least ONSET_GAP_S of frames below it."""

    def __init__(self, threshold: float = SILENCE_RMS, gap_s: float = ONSET_GAP_S):
        self.threshold = threshold
        self.gap_s = gap_s
        self._last_voiced: float | None = None

    def feed(self, rms: float, now: float) -> bool:
        if rms < self.threshold:
            return False
        onset = self._last_voiced is None or now - self._last_voiced >= self.gap_s
        self._last_voiced = now
        return onset


@lru_cache(maxsize=None)
def load_line(path: Path):
    """A WAV (16-bit mono, any rate) as int16 samples at 48 kHz."""
    import numpy as np

    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    if rate == SAMPLE_RATE:
        return pcm
    n_out = int(len(pcm) * SAMPLE_RATE / rate)
    x_out = np.arange(n_out) * rate / SAMPLE_RATE
    return np.interp(x_out, np.arange(len(pcm)), pcm).astype(np.int16)


def scenario_lines(scenario_id: str) -> list[Path]:
    lines = sorted((AUDIO_DIR / scenario_id).glob("*.wav"))
    if not lines:
        raise FileNotFoundError(f"no WAVs under {AUDIO_DIR / scenario_id}")
    return lines


def available_scenarios() -> list[str]:
    return sorted(p.parent.name for p in AUDIO_DIR.glob("*/lines.json"))


def line_track():
    """A mic-like MediaStreamTrack: silence, or a queued line while one plays.
    `play(samples)` returns a future resolving to the monotonic time the line's
    last frame went out."""
    import av
    import numpy as np
    from aiortc import MediaStreamTrack

    class _LineTrack(MediaStreamTrack):
        kind = "audio"

        def __init__(self):
            super().__init__()
            self._pts = 0
            self._clock: float | None = None
            self._pending = None  # (samples, offset, future)

        def play(self, samples) -> asyncio.Future:
            future = asyncio.get_running_loop().create_future()
            self._pending = [samples, 0, future]
            return future

        async def recv(self):
            # Paced against a fixed origin so a slow loop catches up instead of
            # drifting, like a real capture clock.
            if self._clock is None:
                self._clock = time.monotonic()
            due = self._clock + self._pts / SAMPLE_RATE
            delay = due - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)

            chunk = np.zeros(SAMPLES_PER_FRAME, dtype=np.int16)
            if self._pending is not None:
                samples, offset, future = self._pending
                piece = samples[offset : offset + SAMPLES_PER_FRAME]
                chunk[: len(piece)] = piece
                offset += SAMPLES_PER_FRAME
                if offset >= len(samples):
                    self._pending = None
                    if not future.done():
                        future.set_result(time.monotonic())
                else:
                    self._pending[1] = offset

            frame = av.AudioFrame.from_ndarray(
                chunk.reshape(1, -1), format="s16", layout="mono"
            )
            frame.pts = self._pts
            frame.sample_rate = SAMPLE_RATE
            frame.time_base = fractions.Fraction(1, SAMPLE_RATE)
            self._pts += SAMPLES_PER_FRAME
            return frame

    return _LineTrack()


# --- one client ---------------------------------------------------------------


class _HttpError(Exception):
    pass


async def _call(http, result: SessionResult, name: str, url: str, body=None) -> dict:
    """POST and record the status. The local smoke's `_post` exits the process
    on a 4xx/5xx, which would take a whole shard down with one client."""
    async with http.post(url, json=body) as response:
        text = await response.text()
        result.http.append(f"{name}={response.status}")
        if response.status >= 300:
            result.errors.append(f"http:{name}:{response.status}")
            raise _HttpError(f"{name} -> {response.status}: {text[:200]}")
        return json.loads(text)


class _Turns:
    """Played turns waiting for their reply, matched first in, first out."""

    def __init__(self, result: SessionResult):
        self.result = result
        self.audio_pending: list[tuple[TurnResult, float]] = []
        self.text_pending: list[tuple[TurnResult, float]] = []

    def played(self, line: str, ended_at: float) -> None:
        turn = TurnResult(
            self.result.session_index,
            self.result.session_id,
            len(self.result.turns) + 1,
            line,
        )
        self.result.turns.append(turn)
        self.audio_pending.append((turn, ended_at))
        self.text_pending.append((turn, ended_at))

    def audio_onset(self, now: float) -> None:
        if self.audio_pending and self.audio_pending[0][1] <= now:
            turn, ended_at = self.audio_pending.pop(0)
            turn.reply_latency_s = now - ended_at

    def patient_text(self, now: float) -> None:
        if self.text_pending and self.text_pending[0][1] <= now:
            turn, ended_at = self.text_pending.pop(0)
            turn.text_latency_s = now - ended_at


async def run_client(
    api_base: str,
    scenario_id: str,
    lines: list[Path],
    start_at: float,
    *,
    session_index: int = 0,
    http=None,
    rng: random.Random | None = None,
) -> SessionResult:
    """One student session, started at wall-clock `start_at` (epoch seconds).
    Never raises: every failure lands in the result."""
    import aiohttp

    rng = rng or random.Random()
    result = SessionResult(session_index, scenario_id, 0.0)
    delay = start_at - time.time()
    if delay > 0:
        await asyncio.sleep(delay)
    began = time.monotonic()
    cap_at = began + SESSION_CAP_S

    owns_http = http is None
    if owns_http:
        http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT))
    pc = None
    runtime_session_id = None
    receivers: list[asyncio.Task] = []
    try:
        created = await _call(
            http,
            result,
            "sessions",
            f"{api_base}/sessions",
            {"netid": LOADTEST_NETID, "scenario_id": scenario_id, "mode": "voice"},
        )
        result.session_id = session_id = created["session_id"]
        start = await _call(
            http, result, "start", f"{api_base}/voice/{session_id}/start"
        )
        runtime_session_id = start["runtime_session_id"]

        from aiortc import RTCSessionDescription

        pc = build_peer_connection(start.get("ice_servers") or [])
        track = line_track()
        pc.addTrack(track)
        channel = pc.createDataChannel("data")
        turns = _Turns(result)
        game_over = asyncio.Event()

        @channel.on("message")
        def _on_message(message):
            try:
                event = json.loads(message)
            except (TypeError, ValueError):
                return
            kind = event.get("type")
            if kind == "transcript_update" and event.get("role") == "patient":
                turns.patient_text(time.monotonic())
            elif kind == "game_over":
                result.game_over_status = event.get("status", "")
                result.game_over_reason = event.get("reason", "")
                game_over.set()

        async def _receive(remote):
            detector = OnsetDetector()
            while True:
                try:
                    frame = await remote.recv()
                except Exception:  # noqa: BLE001 - track ended
                    return
                now = time.monotonic()
                if detector.feed(frame_rms(frame.to_ndarray()), now):
                    turns.audio_onset(now)

        @pc.on("track")
        def _on_track(remote):
            if remote.kind == "audio":
                receivers.append(asyncio.ensure_future(_receive(remote)))

        await pc.setLocalDescription(await pc.createOffer())
        deadline = time.monotonic() + GATHER_TIMEOUT
        while pc.iceGatheringState != "complete":
            if time.monotonic() > deadline:
                result.ice_state = "gather_timeout"
                result.errors.append("ice:gather_timeout")
                return result
            await asyncio.sleep(0.1)
        if not any("typ relay" in c for c in candidate_lines(pc.localDescription.sdp)):
            result.errors.append("ice:no_local_relay")

        answer = await _call(
            http,
            result,
            "signal",
            f"{api_base}/voice/{session_id}/signal",
            {
                "runtime_session_id": runtime_session_id,
                "sdp": pc.localDescription.sdp,
                "type": pc.localDescription.type,
            },
        )
        await pc.setRemoteDescription(
            RTCSessionDescription(sdp=answer["sdp"], type=answer["type"])
        )

        deadline = time.monotonic() + ICE_CONNECT_TIMEOUT
        while pc.iceConnectionState not in ("connected", "completed"):
            if pc.iceConnectionState == "failed" or time.monotonic() > deadline:
                result.ice_state = (
                    "failed" if pc.iceConnectionState == "failed" else "timeout"
                )
                result.errors.append(f"ice:{result.ice_state}")
                return result
            await asyncio.sleep(0.1)
        result.ice_state = "connected"
        result.connect_s = time.monotonic() - began

        next_turn = time.monotonic() + rng.uniform(
            TURN_INTERVAL_S - TURN_JITTER_S, TURN_INTERVAL_S + TURN_JITTER_S
        )
        while True:
            wait = min(next_turn, cap_at) - time.monotonic()
            if wait > 0:
                try:
                    await asyncio.wait_for(game_over.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass
            if game_over.is_set():
                result.ended_by = "game_over"
                break
            if time.monotonic() >= cap_at:
                result.ended_by = "cap"
                break
            line = rng.choice(lines)
            ended_at = await track.play(load_line(line))
            turns.played(line.stem, ended_at)
            next_turn = ended_at + rng.uniform(
                TURN_INTERVAL_S - TURN_JITTER_S, TURN_INTERVAL_S + TURN_JITTER_S
            )
        # A reply in flight when the game ended still gets measured.
        await asyncio.sleep(2)
        return result
    except _HttpError:
        result.ended_by = "error"
        return result
    except Exception as e:  # noqa: BLE001 - one client never takes the shard down
        result.errors.append(f"exception:{type(e).__name__}")
        result.ended_by = "error"
        return result
    finally:
        if not result.ended_by:
            result.ended_by = "error"
        for task in receivers:
            task.cancel()
        if pc is not None:
            await pc.close()
        if result.session_id:
            try:
                await _call(
                    http,
                    result,
                    "end",
                    f"{api_base}/voice/{result.session_id}/end",
                    {"runtime_session_id": runtime_session_id}
                    if runtime_session_id
                    else None,
                )
            except Exception:  # noqa: BLE001 - recorded by _call where it can be
                if not result.http or not result.http[-1].startswith("end="):
                    result.errors.append("exception:end")
        if owns_http:
            await http.close()


# --- shards -------------------------------------------------------------------


def ramp_schedule(sessions: int, ramp_seconds: float) -> list[float]:
    """Start offsets for `sessions` clients spread uniformly over
    [0, ramp_seconds)."""
    if sessions <= 0:
        return []
    return [i * ramp_seconds / sessions for i in range(sessions)]


def shard_indices(sessions: int, processes: int) -> list[list[int]]:
    """Round-robin, so every shard's clients span the whole ramp."""
    processes = max(1, min(processes, sessions))
    return [list(range(k, sessions, processes)) for k in range(processes)]


def pick_scenario(args, session_index: int) -> str:
    if args.scenario:
        return args.scenario
    return random.Random(f"{args.seed}:{session_index}").choice(available_scenarios())


def run_shard(args, session_indices: list[int]) -> list[SessionResult]:
    """Run this process's clients on one event loop; returns their results."""

    async def _shard() -> list[SessionResult]:
        import aiohttp

        schedule = ramp_schedule(args.sessions, args.ramp_seconds)
        connector = aiohttp.TCPConnector(limit=0)
        async with aiohttp.ClientSession(
            connector=connector, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
        ) as http:
            clients = []
            for i in session_indices:
                scenario_id = pick_scenario(args, i)
                clients.append(
                    run_client(
                        args.api_base,
                        scenario_id,
                        scenario_lines(scenario_id),
                        args.t0 + schedule[i],
                        session_index=i,
                        http=http,
                        rng=random.Random(f"{args.seed}:{i}:turns"),
                    )
                )
            results = await asyncio.gather(*clients)
        for i, r in zip(session_indices, results):
            r.scheduled_offset_s = schedule[i]
        return list(results)

    return asyncio.run(_shard())


def cmd_run(args) -> None:
    args.api_base = (args.api_base or default_api_base()).rstrip("/")
    if args.scenario and args.scenario not in available_scenarios():
        fail(f"no recorded lines for {args.scenario!r} under {AUDIO_DIR}")
    if args.seed is None:
        args.seed = random.randrange(1 << 30)
    shards = shard_indices(args.sessions, args.processes)
    # Every worker needs time to start and import aiortc before the first
    # scheduled start, so the ramp is anchored a few seconds out.
    args.t0 = time.time() + 5 + len(shards) * 0.2
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out or RESULTS_DIR / f"{stamp}-n{args.sessions}")

    print(
        f"Load test — {args.sessions} session(s) over {args.ramp_seconds:g}s, "
        f"{len(shards)} process(es), seed {args.seed}\n  {args.api_base}"
    )
    if len(shards) == 1:
        results = run_shard(args, shards[0])
    else:
        with ProcessPoolExecutor(max_workers=len(shards)) as pool:
            futures = [pool.submit(run_shard, args, shard) for shard in shards]
            results = [r for f in futures for r in f.result()]

    write_results(out, results)
    ok(f"wrote {out / 'sessions.csv'} and {out / 'turns.csv'}")
    print(format_summary(summarize(out)))


def cmd_summary(args) -> None:
    print(format_summary(summarize(Path(args.results_dir))))


# --- purge --------------------------------------------------------------------


def purge_query_kwargs(table_name: str, start_key: dict | None = None) -> dict:
    """One page of the `by_created` GSI, filtered to load-test records."""
    kwargs = {
        "TableName": table_name,
        "IndexName": "by_created",
        "KeyConditionExpression": "#k = :k",
        "FilterExpression": "netid = :n",
        "ExpressionAttributeNames": {"#k": "kind"},
        "ExpressionAttributeValues": {
            ":k": {"S": "session"},
            ":n": {"S": LOADTEST_NETID},
        },
        "ProjectionExpression": "session_id",
    }
    if start_key:
        kwargs["ExclusiveStartKey"] = start_key
    return kwargs


def loadtest_session_ids(client, table_name: str) -> list[str]:
    ids: list[str] = []
    start_key = None
    while True:
        page = client.query(**purge_query_kwargs(table_name, start_key))
        ids.extend(item["session_id"]["S"] for item in page.get("Items", []))
        start_key = page.get("LastEvaluatedKey")
        if not start_key:
            return ids


def find_sessions_table(client) -> str:
    names = [n for n in client.list_tables()["TableNames"] if "BridgeSessions" in n]
    if len(names) != 1:
        fail(f"expected one BridgeSessions table, found {names!r}: pass --table")
    return names[0]


def purge(client, table_name: str) -> int:
    """Delete every `netid = loadtest` record; returns how many."""
    ids = loadtest_session_ids(client, table_name)
    for session_id in ids:
        client.delete_item(TableName=table_name, Key={"session_id": {"S": session_id}})
    return len(ids)


def cmd_purge(args) -> None:
    import boto3

    client = boto3.Session(profile_name=args.profile, region_name=args.region).client(
        "dynamodb"
    )
    table = args.table or find_sessions_table(client)
    deleted = purge(client, table)
    ok(f"deleted {deleted} loadtest record(s) from {table}")
    left = len(loadtest_session_ids(client, table))
    if left:
        fail(f"{left} loadtest record(s) still present")
    ok("0 netid = loadtest items remain")


# --- cli ----------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Drive N voice sessions")
    run.add_argument(
        "--api-base",
        default=None,
        help="Control-plane base URL (default: custom.apiUrl from amplify_outputs.json)",
    )
    run.add_argument("--sessions", type=int, default=1)
    run.add_argument("--ramp-seconds", type=float, default=0.0)
    run.add_argument(
        "--scenario",
        default=None,
        help="One scenario for every session (default: random)",
    )
    run.add_argument(
        "--processes", type=int, default=os.cpu_count() or 1, help="Worker processes"
    )
    run.add_argument("--seed", type=int, default=None, help="Scenario/line choice seed")
    run.add_argument("--out", default=None, help="Results directory")
    run.set_defaults(func=cmd_run)

    summary = sub.add_parser("summary", help="Re-print a run's summary")
    summary.add_argument("results_dir")
    summary.set_defaults(func=cmd_summary)

    purge_cmd = sub.add_parser("purge", help="Delete netid=loadtest session records")
    purge_cmd.add_argument("--profile", default="compass-test")
    purge_cmd.add_argument("--region", default="us-east-1")
    purge_cmd.add_argument(
        "--table", default=None, help="Default: the one BridgeSessions table"
    )
    purge_cmd.set_defaults(func=cmd_purge)

    args = parser.parse_args()
    if args.command == "run" and args.sessions < 1:
        fail("--sessions must be at least 1")
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
