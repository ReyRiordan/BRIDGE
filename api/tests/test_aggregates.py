"""
The de-identified aggregates: display-status derivation, k-suppression at the
boundary, outcome/action/progression maths, and the completion feed.
"""

from datetime import datetime, timedelta, timezone

import pytest

from api import aggregates as agg

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
SCENARIOS = {
    "s1": {
        "id": "s1",
        "title": "One",
        "point_bar": {"max": 10, "start": 7, "goal": 0},
        "actions": [
            {"type": "Calm", "desc": "calm tone", "point_change": -2},
            {"type": "Shout", "desc": "raise voice", "point_change": 3},
            {"type": "Policy", "desc": "restate policy", "point_change": 0},
        ],
    },
    "s2": {"id": "s2", "title": "Two", "point_bar": {"max": 10}, "actions": []},
}


def iso(dt):
    return dt.isoformat()


_counter = iter(range(10_000))


def item(netid="a1", scenario="s1", status="success", end_reason="goal", **extra):
    n = next(_counter)
    created = NOW - timedelta(days=2) + timedelta(minutes=n)
    return {
        "session_id": f"{scenario}--{n}",
        "created_at": iso(created),
        "started_at": iso(created),
        "ended_at": iso(created + timedelta(minutes=4)),
        "netid": netid,
        "scenario_id": scenario,
        "scenario_title": SCENARIOS.get(scenario, {}).get("title", scenario),
        "mode": "voice",
        "status": status,
        "end_reason": end_reason,
        "start_escalation": 7,
        "escalation": 0 if status == "success" else 10,
        "duration_s": 200,
        "helpful_count": 2,
        "escalating_count": 1,
        "time_limit_s": 300,
        "turns": [],
        **extra,
    }


def said(*types):
    return [
        {"role": "student", "actions": [{"type": t} for t in types]},
        {"role": "patient", "content": "x"},
    ]


# --- display status ------------------------------------------------------------


def started(minutes_ago, **extra):
    return {
        "status": "active",
        "started_at": iso(NOW - timedelta(minutes=minutes_ago)),
        "time_limit_s": 300,
        **extra,
    }


@pytest.mark.parametrize(
    "record, expected",
    [
        (started(9), "active"),
        (started(10.1), "abandoned"),
        (started(10.1, time_limit_s=600), "active"),
        (started(15.1, time_limit_s=600), "abandoned"),
        (
            {"status": "active", "created_at": iso(NOW - timedelta(hours=2))},
            "abandoned",
        ),
        ({"status": "active"}, "active"),
        (
            {"status": "started", "created_at": iso(NOW - timedelta(minutes=59))},
            "started",
        ),
        (
            {"status": "started", "created_at": iso(NOW - timedelta(minutes=61))},
            "never_connected",
        ),
        ({"status": "started", "created_at": "not a date"}, "started"),
        ({"status": "started", "created_at": "2026-11-16T10:00:00"}, "never_connected"),
        ({"status": "success", "created_at": iso(NOW - timedelta(days=9))}, "success"),
        ({"status": "fail", "started_at": iso(NOW - timedelta(days=9))}, "fail"),
        ({"status": "abandoned"}, "abandoned"),
    ],
)
def test_display_status(record, expected):
    assert agg.display_status(record, NOW) == expected


# --- suppression -----------------------------------------------------------------


def test_four_finished_sessions_are_suppressed_five_are_not():
    four = [item(netid=f"u{i}") for i in range(4)]
    stats = agg.compute_stats(four, SCENARIOS, NOW)
    s1 = stats["scenarios"][0]
    assert s1["outcomes"] == {"n": 4, "suppressed": True}
    assert s1["actions"] == {"n": 4, "suppressed": True}
    assert s1["usage"]["sessions"] == 4  # counts are never suppressed

    five = four + [item(netid="u4")]
    s1 = agg.compute_stats(five, SCENARIOS, NOW)["scenarios"][0]
    assert s1["outcomes"]["suppressed"] is False
    assert s1["outcomes"]["success_rate"] == 1.0


def test_a_suppressed_section_carries_no_numbers():
    stats = agg.compute_stats([item()], SCENARIOS, NOW)
    outcomes = stats["overall"]["outcomes"]
    assert set(outcomes) == {"n", "suppressed"}


def test_empty_table():
    stats = agg.compute_stats([], SCENARIOS, NOW)
    assert stats["overall"]["usage"]["sessions"] == 0
    assert stats["overall"]["outcomes"] == {"n": 0, "suppressed": True}
    assert [s["scenario_id"] for s in stats["scenarios"]] == ["s1", "s2"]
    assert stats["k"] == agg.K_MIN


# --- usage + outcomes -------------------------------------------------------------


def test_usage_counts():
    items = [
        item(netid="a"),
        item(netid="a", mode="text"),
        item(netid="b", status="active", end_reason=None, started_at=iso(NOW)),
        item(
            netid="c",
            status="started",
            end_reason=None,
            created_at=iso(NOW - timedelta(hours=2)),
        ),
        item(netid="d", status="started", end_reason=None, created_at=iso(NOW)),
    ]
    usage = agg.compute_stats(items, SCENARIOS, NOW)["overall"]["usage"]
    assert usage == {
        "sessions": 3,  # a, a, b (connected)
        "students": 2,
        "voice": 2,
        "text": 1,
        "in_progress": 2,  # b active, d started
        "never_connected": 1,
    }


def test_outcome_breakdown_and_rates():
    items = [
        item(netid="a"),
        item(netid="b"),
        item(netid="c", status="fail", end_reason="max"),
        item(netid="d", status="fail", end_reason="timeout", duration_s=300),
        item(netid="e", status="fail", end_reason="end_action"),
        item(netid="f", status="abandoned", end_reason="abandoned"),
        item(netid="g", status="fail", end_reason=None),
    ]
    out = agg.compute_stats(items, SCENARIOS, NOW)["overall"]["outcomes"]
    assert out["n"] == 7 and out["completed"] == 6
    assert out["counts"] == {
        "goal": 2,
        "end_action": 1,
        "max": 1,
        "timeout": 1,
        "abandoned": 1,
        "other": 1,
    }
    assert out["success_rate"] == round(2 / 6, 4)
    assert out["median_duration_s"] == 200
    assert out["mean_start_escalation"] == 7


def test_a_stale_active_session_counts_as_abandoned():
    items = [item(netid=f"u{i}") for i in range(4)] + [
        item(netid="z", status="active", end_reason=None)  # started 2 days ago
    ]
    out = agg.compute_stats(items, SCENARIOS, NOW)["overall"]["outcomes"]
    assert out["counts"]["abandoned"] == 1


# --- actions ---------------------------------------------------------------------


def test_action_frequency():
    items = [
        item(netid="a", turns=said("Calm", "Calm") + said("Shout")),
        item(netid="b", turns=said("Calm")),
        item(netid="c", turns=said("Unknown")),
        item(netid="d"),
        item(netid="e"),
    ]
    s1 = agg.compute_stats(items, SCENARIOS, NOW)["scenarios"][0]
    rows = {r["type"]: r for r in s1["actions"]["items"]}
    assert list(rows) == ["Calm", "Shout", "Policy"]
    assert rows["Calm"]["detections"] == 3
    assert rows["Calm"]["sessions_using"] == 2
    assert rows["Calm"]["share"] == 0.4
    assert rows["Calm"]["tone"] == "helpful"
    assert rows["Shout"]["tone"] == "escalating"
    assert rows["Policy"]["tone"] == "neutral"
    assert rows["Policy"]["detections"] == 0


# --- progression -----------------------------------------------------------------


def test_attempt_progression_orders_per_student_and_scenario():
    items = []
    for i in range(5):
        items.append(item(netid=f"u{i}", status="fail", end_reason="max"))  # attempt 1
        items.append(item(netid=f"u{i}"))  # attempt 2
    # u0's first try at s2 is attempt 1 there, not attempt 3
    items.append(item(netid="u0", scenario="s2"))
    prog = agg.compute_stats(items, SCENARIOS, NOW)["overall"]["progression"]
    first, second, third = prog
    assert first["attempt"] == "1" and first["n"] == 6 and first["students"] == 5
    assert first["success_rate"] == round(1 / 6, 4)
    assert second["success_rate"] == 1.0
    assert third == {"attempt": "3+", "n": 0, "suppressed": True}


def test_a_bucket_needs_k_distinct_students_not_sessions():
    items = [item(netid="solo") for _ in range(8)]
    prog = agg.compute_stats(items, SCENARIOS, NOW)["overall"]["progression"]
    assert all(b["suppressed"] for b in prog)
    assert prog[2]["n"] == 6  # attempts 3..8, still hidden


def test_abandoned_attempts_count_toward_the_attempt_number():
    items = []
    for i in range(5):
        items.append(item(netid=f"u{i}", status="abandoned", end_reason="abandoned"))
        items.append(item(netid=f"u{i}"))
    first, second, _ = agg.compute_stats(items, SCENARIOS, NOW)["overall"][
        "progression"
    ]
    assert first["suppressed"] is True and first["n"] == 0
    assert second["n"] == 5


# --- unknown scenarios ---------------------------------------------------------------


def test_a_retired_scenario_still_gets_a_section():
    stats = agg.compute_stats([item(scenario="old")], SCENARIOS, NOW)
    ids = [s["scenario_id"] for s in stats["scenarios"]]
    assert ids == ["s1", "s2", "old"]
    assert stats["scenarios"][2]["title"] == "old"


# --- feed ------------------------------------------------------------------------------


def test_feed_lists_completed_games_newest_first():
    items = [
        item(),
        item(status="fail", end_reason="max"),
        item(status="abandoned", end_reason="abandoned"),
        item(status="active", end_reason=None, started_at=iso(NOW)),
        item(ended_at=None),
    ]
    out = agg.feed(items, NOW)
    assert len(out["items"]) == 2
    assert out["items"][0]["ended_at"] > out["items"][1]["ended_at"]
    assert all(set(row) == {"scenario_title", "ended_at"} for row in out["items"])
    assert out["next_before"] is None


def test_feed_paging():
    items = [item() for _ in range(5)]
    page1 = agg.feed(items, NOW, limit=3)
    assert len(page1["items"]) == 3
    page2 = agg.feed(items, NOW, limit=3, before=page1["next_before"])
    assert len(page2["items"]) == 2 and page2["next_before"] is None
    seen = {r["ended_at"] for r in page1["items"] + page2["items"]}
    assert len(seen) == 5


def test_feed_limit_is_clamped():
    items = [item() for _ in range(3)]
    assert len(agg.feed(items, NOW, limit=0)["items"]) == 1
    assert len(agg.feed(items, NOW, limit=10_000)["items"]) == 3
