"""Unit tests for scripts/load_test.py: everything but the network."""

import csv
import wave

import load_test
import numpy as np
import pytest
from botocore.stub import Stubber


def _write_csv(path, fields, rows):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _session(index, **overrides):
    row = {
        "session_index": index,
        "scenario_id": "scenario_1",
        "scheduled_offset_s": "0.000",
        "session_id": f"scenario_1--{index}",
        "ice_state": "connected",
        "connect_s": "3.000",
        "http": "sessions=200;start=200;signal=200;end=200",
        "non_2xx": 0,
        "turns": 2,
        "game_over_status": "success",
        "game_over_reason": "",
        "ended_by": "game_over",
        "errors": "",
    }
    row.update(overrides)
    return row


@pytest.fixture
def results_dir(tmp_path):
    sessions = [
        _session(0),
        _session(
            1,
            ice_state="failed",
            errors="ice:failed",
            ended_by="error",
            game_over_status="",
            turns=0,
        ),
        _session(
            2,
            http="sessions=200;start=503",
            non_2xx=1,
            errors="http:start:503",
            ice_state="not_attempted",
            ended_by="error",
            game_over_status="",
            turns=0,
        ),
        _session(3, game_over_status="fail", errors="ice:no_local_relay"),
    ]
    _write_csv(tmp_path / "sessions.csv", load_test.SESSION_FIELDS, sessions)
    replies = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    turns = [
        {
            "session_index": 0,
            "session_id": "s",
            "turn": i + 1,
            "line": "x",
            "reply_latency_s": r,
            "text_latency_s": r + 0.5,
        }
        for i, r in enumerate(replies)
    ]
    turns.append(
        {
            "session_index": 3,
            "session_id": "s",
            "turn": 1,
            "line": "x",
            "reply_latency_s": "",
            "text_latency_s": "",
        }
    )
    _write_csv(tmp_path / "turns.csv", load_test.TURN_FIELDS, turns)
    return tmp_path


def test_summarize_percentiles(results_dir):
    summary = load_test.summarize(results_dir)
    assert summary.sessions == 4
    assert summary.turns == 11
    assert summary.unanswered_turns == 1
    assert summary.reply.count == 10
    assert summary.reply.p50 == pytest.approx(5.5)
    assert summary.reply.p95 == pytest.approx(9.55)
    assert summary.reply.max == 10.0
    assert summary.text.p50 == pytest.approx(6.0)
    assert summary.text.max == 10.5


def test_summarize_error_counts(results_dir):
    summary = load_test.summarize(results_dir)
    assert summary.ice_failures == 2  # failed + never attempted
    assert summary.non_2xx == 1
    assert summary.errors == {
        "ice:failed": 1,
        "http:start:503": 1,
        "ice:no_local_relay": 1,
    }
    assert summary.game_over == {"success": 1, "fail": 1, "none": 2}
    assert summary.ended_by == {"game_over": 2, "error": 2}
    text = load_test.format_summary(summary)
    assert "p95=9.55s" in text
    assert "http:start:503=1" in text


def test_write_results_round_trips(tmp_path):
    result = load_test.SessionResult(0, "scenario_2", 0.0, session_id="id")
    result.ice_state = "connected"
    result.http = ["sessions=200", "start=200", "signal=200", "end=500"]
    result.errors = ["http:end:500"]
    result.ended_by = "game_over"
    result.turns = [load_test.TurnResult(0, "id", 1, "01_apologize", 2.25, None)]
    load_test.write_results(tmp_path, [result])
    summary = load_test.summarize(tmp_path)
    assert summary.non_2xx == 1
    assert summary.reply.p50 == pytest.approx(2.25)
    assert summary.text.count == 0


def test_percentile_edges():
    assert load_test.percentile([], 50) is None
    assert load_test.percentile([4.0], 95) == 4.0
    assert load_test.percentile([3.0, 1.0, 2.0], 50) == 2.0


@pytest.mark.parametrize("sessions,ramp", [(1, 0), (25, 10), (300, 60), (7, 3.5)])
def test_ramp_schedule_is_uniform(sessions, ramp):
    schedule = load_test.ramp_schedule(sessions, ramp)
    assert len(schedule) == sessions
    assert schedule[0] == 0
    assert all(0 <= t <= ramp for t in schedule)
    assert ramp == 0 or schedule[-1] < ramp
    gaps = {round(b - a, 9) for a, b in zip(schedule, schedule[1:])}
    assert gaps <= {round(ramp / sessions, 9)}


def test_ramp_schedule_zero_ramp_starts_together():
    assert load_test.ramp_schedule(5, 0) == [0.0] * 5


def test_shards_cover_every_session_once():
    shards = load_test.shard_indices(300, 16)
    assert len(shards) == 16
    assert sorted(i for s in shards for i in s) == list(range(300))
    assert load_test.shard_indices(3, 16) == [[0], [1], [2]]


def test_frame_rms():
    assert load_test.frame_rms(np.zeros(960, dtype=np.int16)) == 0.0
    tone = (1000 * np.sin(np.linspace(0, 40 * np.pi, 960))).astype(np.int16)
    assert load_test.frame_rms(tone) == pytest.approx(1000 / np.sqrt(2), rel=0.02)
    square = np.full((1, 1920), -500, dtype=np.int16)  # aiortc's packed stereo
    assert load_test.frame_rms(square) == pytest.approx(500)


def test_onset_detector_on_synthetic_frames():
    silence = np.zeros(960, dtype=np.int16)
    speech = np.full(960, 2000, dtype=np.int16)
    quiet_noise = np.full(960, 40, dtype=np.int16)
    detector = load_test.OnsetDetector()
    frames = (
        [silence] * 10
        + [quiet_noise] * 5
        + [speech] * 20  # onset at frame 15
        + [silence] * 10  # 0.2 s gap: still the same reply
        + [speech] * 5
        + [silence] * 40  # 0.8 s gap: a new reply
        + [speech] * 5
    )
    onsets = [
        i
        for i, frame in enumerate(frames)
        if detector.feed(load_test.frame_rms(frame), i * load_test.FRAME_S)
    ]
    assert onsets == [15, 90]


def test_turns_match_replies_first_in_first_out():
    result = load_test.SessionResult(0, "scenario_1", 0.0, session_id="id")
    turns = load_test._Turns(result)
    turns.audio_onset(1.0)  # nothing played yet: ignored
    turns.played("a", 10.0)
    turns.played("b", 25.0)
    turns.audio_onset(26.0)  # turn a's late reply
    turns.patient_text(26.5)
    turns.audio_onset(27.0)
    turns.patient_text(28.0)
    assert [t.reply_latency_s for t in result.turns] == [16.0, 2.0]
    assert [t.text_latency_s for t in result.turns] == [16.5, 3.0]


def test_load_line_upsamples_to_48k(tmp_path):
    path = tmp_path / "line.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.full(16000, 1234, dtype=np.int16).tobytes())
    samples = load_test.load_line(path)
    assert samples.dtype == np.int16
    assert len(samples) == 48000
    assert int(samples[100]) == 1234


def test_committed_lines_exist_for_every_scenario():
    from pathlib import Path

    scenarios = sorted(
        p.name
        for p in (Path(load_test.REPO_ROOT) / "resources/scenarios").iterdir()
        if (p / "scenario.json").exists()
    )
    assert load_test.available_scenarios() == scenarios
    for scenario_id in scenarios:
        lines = load_test.scenario_lines(scenario_id)
        assert len(lines) >= 6
        with wave.open(str(lines[0]), "rb") as w:
            assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (
                16000,
                1,
                2,
            )


def test_purge_query_parameters():
    import boto3

    client = boto3.client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="x",
        aws_secret_access_key="x",
    )
    stubber = Stubber(client)
    first = load_test.purge_query_kwargs("BridgeSessions-abc")
    assert first == {
        "TableName": "BridgeSessions-abc",
        "IndexName": "by_created",
        "KeyConditionExpression": "#k = :k",
        "FilterExpression": "netid = :n",
        "ExpressionAttributeNames": {"#k": "kind"},
        "ExpressionAttributeValues": {
            ":k": {"S": "session"},
            ":n": {"S": "loadtest"},
        },
        "ProjectionExpression": "session_id",
    }
    page_key = {
        "kind": {"S": "session"},
        "created_at": {"S": "t"},
        "session_id": {"S": "a"},
    }
    stubber.add_response(
        "query",
        {"Items": [{"session_id": {"S": "a"}}], "LastEvaluatedKey": page_key},
        first,
    )
    stubber.add_response(
        "query",
        {"Items": [{"session_id": {"S": "b"}}]},
        load_test.purge_query_kwargs("BridgeSessions-abc", page_key),
    )
    for session_id in ("a", "b"):
        stubber.add_response(
            "delete_item",
            {},
            {
                "TableName": "BridgeSessions-abc",
                "Key": {"session_id": {"S": session_id}},
            },
        )
    with stubber:
        assert load_test.purge(client, "BridgeSessions-abc") == 2
    stubber.assert_no_pending_responses()
