"""
POST /sessions — create the session record and issue its id.

The SPA calls this once per case, after the student has signed in with their
NetID, and uses the returned ``session_id`` for every voice call. The id keeps
the ``<scenario_id>--<uuid>`` shape the runtime parses its scenario from, but it
is now server-issued. The NetID is stored here and never leaves the control
plane: the runtime only updates the item by id, so personal data stays out of
the voice container, its logs and the signaling path.

Unauthenticated, like the /voice endpoints (see ``authorize`` in main.py):
acceptable for the closed pilot, where a mislabelled record is the risk rather
than a breach.

Concurrency cap: with ``MAX_ACTIVE_SESSIONS`` set, a create is refused with 503
``SITE_FULL`` while that many sessions are live, meaning created within the last
``ACTIVE_SESSION_WINDOW_S`` seconds and still ``started``/``active``. The window
bounds tabs that were closed without an ``/end``. Count-then-put is not atomic,
so a simultaneous burst can overshoot by a few; the cap is a safety net sized
well below the provider limits, not an exact gate. A failed count is logged and
let through (fail open), like the runtime's recorder.
"""

import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from api import scenario
from api.session_store import SessionStore, get_session_store

# Kept in step with web/src/identity.ts.
_NETID = re.compile(r"^[a-z]+[0-9]*$")
USER_AGENT_MAX = 256
DEFAULT_ACTIVE_WINDOW_S = 420
SITE_FULL_MESSAGE = (
    "BRIDGE is at capacity right now. Please try again in a few minutes."
)

logger = logging.getLogger(__name__)
router = APIRouter()


def normalize_netid(raw: str) -> Optional[str]:
    """Trim, lowercase, drop an ``@…`` suffix; None unless it looks like a NetID."""
    netid = raw.strip().lower().split("@", 1)[0].strip()
    if 2 <= len(netid) <= 20 and _NETID.match(netid):
        return netid
    return None


class CreateSessionRequest(BaseModel):
    netid: str
    scenario_id: str
    mode: Literal["voice", "text"]


@lru_cache(maxsize=1)
def store() -> SessionStore:
    """One store per process; tests swap it with ``store.cache_clear`` + patch."""
    return get_session_store()


def _at_capacity(now: datetime) -> bool:
    """True when the cap is set and reached; unset or unreadable means no cap."""
    raw = os.environ.get("MAX_ACTIVE_SESSIONS", "").strip()
    if not raw:
        return False
    try:
        cap = int(raw)
        window = int(
            os.environ.get("ACTIVE_SESSION_WINDOW_S") or DEFAULT_ACTIVE_WINDOW_S
        )
        since = (now - timedelta(seconds=window)).isoformat()
        live = store().count_active(since)
    except Exception:
        logger.warning("session cap check failed; allowing the session", exc_info=True)
        return False
    if live >= cap:
        logger.warning("session cap reached: %d live, cap %d", live, cap)
        return True
    return False


@router.post("/sessions")
def create_session(body: CreateSessionRequest, request: Request) -> dict:
    netid = normalize_netid(body.netid)
    if netid is None:
        raise HTTPException(status_code=422, detail="Enter a valid NetID.")
    s = scenario._scenarios.get(body.scenario_id)
    if s is None:
        raise HTTPException(
            status_code=422, detail=f"Unknown scenario {body.scenario_id!r}"
        )
    now_dt = datetime.now(timezone.utc)
    if _at_capacity(now_dt):
        raise HTTPException(
            status_code=503,
            detail={"code": "SITE_FULL", "message": SITE_FULL_MESSAGE},
        )
    session_id = f"{body.scenario_id}--{uuid.uuid4()}"
    now = now_dt.isoformat()
    store().put(
        {
            "session_id": session_id,
            "kind": "session",
            "created_at": now,
            "updated_at": now,
            "netid": netid,
            "scenario_id": body.scenario_id,
            "scenario_title": s["title"],
            "mode": body.mode,
            "user_agent": request.headers.get("user-agent", "")[:USER_AGENT_MAX],
            "status": "started",
            "end_reason": None,
            "reason": None,
            "start_escalation": s["point_bar"]["start"],
            "escalation": s["point_bar"]["start"],
            "time_limit_s": s.get("time_limit", 300),
            "helpful_count": 0,
            "escalating_count": 0,
            "turns": [],
            "timeline": [],
        }
    )
    return {"session_id": session_id}
