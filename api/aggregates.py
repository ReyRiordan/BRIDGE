"""
The de-identified results page: aggregate statistics and a completion feed,
computed from whole session records.

Pure over ``(items, scenarios, now)``, so every number is testable without
HTTP. Two rules make the output safe to show blinded researchers:

1. **Nothing identifying leaves.** The NetID is read only to count students and
   order attempts. No NetID, transcript text, user agent, session id or
   per-session score appears in any return value.
2. **Small groups are suppressed.** A performance section (outcomes, actions,
   one attempt bucket) built from fewer than ``k`` sessions (students, for an
   attempt bucket) returns only ``{"n": n, "suppressed": true}``, never its
   numbers. Counts of sessions are not suppressed: the feed already shows them.

The feed carries a scenario title and an end time per finished game, with no
outcome. Matching a new feed line to the change it makes in the live
statistics is a known residual risk (docs/backend/README.md, Results API).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import mean, median
from typing import Iterable, Optional

K_MIN = 5

# Abandonment is derived on read (docs/backend/README.md, Session records).
ABANDON_GRACE = timedelta(seconds=300)
NEVER_CONNECTED_AFTER = timedelta(hours=1)
DEFAULT_TIME_LIMIT_S = 300

COMPLETED = ("success", "fail")  # a game that reached an ending
NOT_CONNECTED = ("started", "never_connected")
OUTCOMES = ("goal", "end_action", "max", "timeout", "abandoned", "other")
ATTEMPT_BUCKETS = ("1", "2", "3+")

FEED_DEFAULT_LIMIT = 50
FEED_MAX_LIMIT = 100


def parse_iso(iso: object) -> Optional[datetime]:
    if not isinstance(iso, str):
        return None
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def display_status(item: dict, now: datetime) -> str:
    """
    The status a reader uses. The runtime only writes on events, and a closed
    tab fires none, so an ``active`` item past its time limit plus 5 minutes
    counts as ``abandoned`` and a ``started`` item over an hour old as
    ``never_connected``. Everything else is the stored status.
    """
    status = item.get("status", "started")
    if status == "active":
        started = parse_iso(item.get("started_at")) or parse_iso(item.get("created_at"))
        limit = timedelta(seconds=item.get("time_limit_s") or DEFAULT_TIME_LIMIT_S)
        if started is not None and now > started + limit + ABANDON_GRACE:
            return "abandoned"
    elif status == "started":
        created = parse_iso(item.get("created_at"))
        if created is not None and now > created + NEVER_CONNECTED_AFTER:
            return "never_connected"
    return status


def _outcome(item: dict, status: str) -> str:
    if status == "abandoned":
        return "abandoned"
    reason = item.get("end_reason")
    return reason if reason in OUTCOMES else "other"


def _num(value: object) -> Optional[float]:
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else None
    )


def _mean(values: Iterable[object]) -> Optional[float]:
    nums = [v for v in (_num(x) for x in values) if v is not None]
    return round(mean(nums), 2) if nums else None


def _median(values: Iterable[object]) -> Optional[float]:
    nums = [v for v in (_num(x) for x in values) if v is not None]
    return round(median(nums), 1) if nums else None


def _rate(part: int, whole: int) -> Optional[float]:
    return round(part / whole, 4) if whole else None


def _suppressed(n: int) -> dict:
    return {"n": n, "suppressed": True}


def _student_actions(item: dict) -> list[str]:
    """Every detected action type across the student's turns, repeats included."""
    found = []
    for turn in item.get("turns") or []:
        if isinstance(turn, dict) and turn.get("role") == "student":
            for action in turn.get("actions") or []:
                if isinstance(action, dict) and isinstance(action.get("type"), str):
                    found.append(action["type"])
    return found


# --- sections ------------------------------------------------------------------


def _usage(rows: list[tuple[dict, str]]) -> dict:
    connected = [(i, s) for i, s in rows if s not in NOT_CONNECTED]
    return {
        "sessions": len(connected),
        "students": len({i.get("netid") for i, _ in connected if i.get("netid")}),
        "voice": sum(1 for i, _ in connected if i.get("mode") == "voice"),
        "text": sum(1 for i, _ in connected if i.get("mode") == "text"),
        "in_progress": sum(1 for _, s in rows if s in ("started", "active")),
        "never_connected": sum(1 for _, s in rows if s == "never_connected"),
    }


def _outcomes(rows: list[tuple[dict, str]], k: int) -> dict:
    finished = [(i, s) for i, s in rows if s in COMPLETED or s == "abandoned"]
    n = len(finished)
    if n < k:
        return _suppressed(n)
    completed = [i for i, s in finished if s in COMPLETED]
    counts = {o: 0 for o in OUTCOMES}
    for item, status in finished:
        counts[_outcome(item, status)] += 1
    return {
        "n": n,
        "suppressed": False,
        "completed": len(completed),
        "counts": counts,
        "success_rate": _rate(
            sum(1 for _, s in finished if s == "success"), len(completed)
        ),
        "median_duration_s": _median(i.get("duration_s") for i in completed),
        "mean_start_escalation": _mean(i.get("start_escalation") for i in completed),
        "mean_final_escalation": _mean(i.get("escalation") for i in completed),
        "mean_helpful": _mean(i.get("helpful_count") for i in completed),
        "mean_escalating": _mean(i.get("escalating_count") for i in completed),
    }


def _actions(rows: list[tuple[dict, str]], scenario: Optional[dict], k: int) -> dict:
    finished = [i for i, s in rows if s in COMPLETED or s == "abandoned"]
    n = len(finished)
    if n < k:
        return _suppressed(n)
    per_session = [_student_actions(i) for i in finished]
    out = []
    for action in (scenario or {}).get("actions", []):
        kind = action.get("type")
        if not isinstance(kind, str):
            continue
        detections = sum(found.count(kind) for found in per_session)
        used = sum(1 for found in per_session if kind in found)
        delta = _num(action.get("point_change")) or 0
        out.append(
            {
                "type": kind,
                "desc": action.get("desc", ""),
                "point_change": delta,
                "tone": "helpful"
                if delta < 0
                else "escalating"
                if delta > 0
                else "neutral",
                "detections": detections,
                "sessions_using": used,
                "share": _rate(used, n),
            }
        )
    return {"n": n, "suppressed": False, "items": out}


def _attempt_bucket(number: int) -> str:
    return "3+" if number >= 3 else str(number)


def _progression(rows: list[tuple[dict, str]], k: int) -> list[dict]:
    """
    Attempt number per (student, scenario), counted over connected sessions in
    ``created_at`` order; the statistics use completed games only. A bucket is
    suppressed below ``k`` distinct students.
    """
    by_student: dict[tuple, list[tuple[dict, str]]] = defaultdict(list)
    for item, status in rows:
        if status in NOT_CONNECTED or not item.get("netid"):
            continue
        by_student[(item["netid"], item.get("scenario_id"))].append((item, status))

    buckets: dict[str, list[tuple[str, dict, str]]] = {b: [] for b in ATTEMPT_BUCKETS}
    for (netid, _), attempts in by_student.items():
        attempts.sort(key=lambda pair: pair[0].get("created_at", ""))
        for number, (item, status) in enumerate(attempts, start=1):
            if status in COMPLETED:
                buckets[_attempt_bucket(number)].append((netid, item, status))

    out = []
    for bucket in ATTEMPT_BUCKETS:
        games = buckets[bucket]
        students = len({netid for netid, _, _ in games})
        if students < k:
            out.append({"attempt": bucket, **_suppressed(len(games))})
            continue
        out.append(
            {
                "attempt": bucket,
                "n": len(games),
                "suppressed": False,
                "students": students,
                "success_rate": _rate(
                    sum(1 for _, _, s in games if s == "success"), len(games)
                ),
                "mean_final_escalation": _mean(
                    i.get("escalation") for _, i, _ in games
                ),
            }
        )
    return out


def _block(rows: list[tuple[dict, str]], k: int) -> dict:
    return {
        "usage": _usage(rows),
        "outcomes": _outcomes(rows, k),
        "progression": _progression(rows, k),
    }


# --- public ----------------------------------------------------------------------


def compute_stats(
    items: list[dict], scenarios: dict[str, dict], now: datetime, k: int = K_MIN
) -> dict:
    """The whole ``GET /admin/stats`` body (see the module docstring)."""
    rows = [(item, display_status(item, now)) for item in items]
    by_scenario: dict[str, list[tuple[dict, str]]] = defaultdict(list)
    for item, status in rows:
        by_scenario[item.get("scenario_id") or ""].append((item, status))

    ids = list(scenarios) + sorted(sid for sid in by_scenario if sid not in scenarios)
    per_scenario = []
    for sid in ids:
        scenario_rows = by_scenario.get(sid, [])
        config = scenarios.get(sid)
        title = (config or {}).get("title") or next(
            (
                i.get("scenario_title")
                for i, _ in scenario_rows
                if i.get("scenario_title")
            ),
            sid or "Unknown scenario",
        )
        per_scenario.append(
            {
                "scenario_id": sid,
                "title": title,
                "max_escalation": (config or {}).get("point_bar", {}).get("max"),
                **_block(scenario_rows, k),
                "actions": _actions(scenario_rows, config, k),
            }
        )

    return {
        "generated_at": now.isoformat(),
        "k": k,
        "overall": _block(rows, k),
        "scenarios": per_scenario,
    }


def feed(
    items: list[dict],
    now: datetime,
    limit: int = FEED_DEFAULT_LIMIT,
    before: Optional[str] = None,
) -> dict:
    """
    Completed games, newest ``ended_at`` first: ``{scenario_title, ended_at}``
    and nothing else. ``before`` (an ISO time) pages back; ``next_before`` is
    the cursor for the following page, or None at the end.
    """
    limit = max(1, min(limit, FEED_MAX_LIMIT))
    cutoff = parse_iso(before) if before else None
    ended = []
    for item in items:
        if display_status(item, now) not in COMPLETED:
            continue
        at = parse_iso(item.get("ended_at"))
        if at is None or (cutoff is not None and at >= cutoff):
            continue
        ended.append((at, item.get("scenario_title") or item.get("scenario_id") or ""))
    ended.sort(key=lambda pair: pair[0], reverse=True)
    page = ended[:limit]
    return {
        "items": [
            {"scenario_title": title, "ended_at": at.isoformat()} for at, title in page
        ],
        "next_before": page[-1][0].isoformat() if len(ended) > limit else None,
    }
