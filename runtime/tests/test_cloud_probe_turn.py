"""
``turn_result`` — how ``scripts/cloud_voice_probe.py --turn`` reads a scored
turn off the data channel. The probe itself needs a deployed stack; this pins
only its pure event reading.
"""

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture(scope="module")
def turn_result():
    sys.path.insert(0, str(SCRIPTS))
    try:
        from cloud_voice_probe import turn_result

        yield turn_result
    finally:
        sys.path.remove(str(SCRIPTS))


def raw(**event):
    return json.dumps({"v": 1, **event})


def test_no_reply_until_the_patient_answers(turn_result):
    events = [
        raw(type="timer", elapsed=1, limit=300),
        raw(type="transcript_update", role="student", content="hi", timestamp="t"),
        raw(type="action_detected", action_type="Acknowledge distress"),
    ]

    assert turn_result(events) == (["Acknowledge distress"], None)


def test_reads_the_actions_and_the_first_patient_reply(turn_result):
    events = [
        raw(type="transcript_update", role="student", content="hi", timestamp="t"),
        raw(type="action_detected", action_type="A"),
        raw(type="action_detected", action_type="B"),
        raw(type="state_update", escalation=3, max=10, status="active"),
        raw(type="transcript_update", role="patient", content="first", timestamp="t"),
        raw(type="transcript_update", role="patient", content="second", timestamp="t"),
    ]

    assert turn_result(events) == (["A", "B"], "first")


def test_a_turn_with_no_detection_still_completes(turn_result):
    events = [
        raw(type="transcript_update", role="patient", content="ok", timestamp="t")
    ]

    assert turn_result(events) == ([], "ok")
