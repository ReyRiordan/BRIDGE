"""
The results API: a password-gated, de-identified view of the session records.

``POST /admin/login {password}`` trades the one shared password for a 12-hour
bearer token; ``GET /admin/stats`` (aggregate statistics with small-cell
suppression) and ``GET /admin/feed`` (completed games: scenario and end time)
require it. The people holding the password are blinded researchers, so no
endpoint returns a NetID, transcript text, user agent, session id or any one
session's result; see ``api/aggregates.py``. Identified records are reached only
through DynamoDB with AWS credentials.

**The password.** ``BRIDGE_ADMIN_PASSWORD``, resolved from SSM at cold start by
the kit's ``SECRETS_FROM_SSM`` mechanism. ``voice_kit.config`` is imported here
explicitly so that resolution has run before the first request, whatever the
import order. Rotation is an SSM update plus a Lambda cold start. Under
``BRIDGE_LOCAL`` with no password set, ``local`` is accepted (``BRIDGE_LOCAL``
refuses ``ENV=production``, so this can never reach a deployed stack); unset
anywhere else, login answers 503.

**The token** is ``b64url(json {"exp": unix}) + "." + b64url(HMAC-SHA256)``,
keyed by ``sha256(b"bridge-admin-v1:" + password)``. There is no second secret,
and rotating the password invalidates every outstanding token.

Read-only by design: a shared password plus a delete button risks destroying
study data, so removals stay manual (see docs/backend/deployment.md).
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel

# Imported for its side effect too: ``_export_ssm_secrets`` runs on first import
# and puts BRIDGE_ADMIN_PASSWORD into os.environ on a deployed Lambda.
from voice_kit.config import settings

from api import aggregates, scenario, sessions

logger = logging.getLogger(__name__)

PASSWORD_ENV = "BRIDGE_ADMIN_PASSWORD"
LOCAL_PASSWORD = "local"
TOKEN_LIFETIME_S = 12 * 60 * 60
WRONG_PASSWORD_DELAY_S = 1.0
_KEY_CONTEXT = b"bridge-admin-v1:"

# One table scan serves every request for this long (aggregates.py reads whole
# items, so a refresh should not rescan the table each time).
SCAN_CACHE_S = 60.0

router = APIRouter(prefix="/admin")


def admin_password() -> Optional[str]:
    """The configured password, ``local`` under BRIDGE_LOCAL, else None."""
    password = os.environ.get(PASSWORD_ENV)
    if password:
        return password
    return LOCAL_PASSWORD if settings.bridge_local else None


if settings.bridge_local and not os.environ.get(PASSWORD_ENV):
    logger.warning(
        "%s is unset: the results page accepts the password %r (BRIDGE_LOCAL only)",
        PASSWORD_ENV,
        LOCAL_PASSWORD,
    )


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _signature(password: str, payload: str) -> str:
    key = hashlib.sha256(_KEY_CONTEXT + password.encode("utf-8")).digest()
    return _b64(hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest())


def issue_token(now: float | None = None) -> tuple[str, int]:
    """A signed token and its expiry (unix seconds). Needs a configured password."""
    password = admin_password()
    if password is None:
        raise RuntimeError("admin not configured")
    exp = int(now if now is not None else time.time()) + TOKEN_LIFETIME_S
    payload = _b64(json.dumps({"exp": exp}, separators=(",", ":")).encode("utf-8"))
    return f"{payload}.{_signature(password, payload)}", exp


def verify_token(token: str, now: float | None = None) -> bool:
    """True for an untampered, unexpired token signed with the current password."""
    password = admin_password()
    if password is None or token.count(".") != 1:
        return False
    payload, signature = token.split(".")
    if not hmac.compare_digest(_signature(password, payload), signature):
        return False
    try:
        exp = json.loads(_unb64(payload))["exp"]
    except (ValueError, KeyError, TypeError):
        return False
    if not isinstance(exp, int):
        return False
    return (now if now is not None else time.time()) < exp


def require_admin(authorization: str = Header(None)) -> None:
    """FastAPI dependency: a valid ``Authorization: Bearer <token>`` or 401."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not verify_token(token.strip()):
        raise HTTPException(
            status_code=401,
            detail="Sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )


class LoginRequest(BaseModel):
    password: str


async def _wrong_password_penalty() -> None:
    """A brute-force damper; the long random password is the real defence."""
    await asyncio.sleep(WRONG_PASSWORD_DELAY_S)


@router.post("/login")
async def login(body: LoginRequest) -> dict:
    password = admin_password()
    if password is None:
        raise HTTPException(status_code=503, detail="admin not configured")
    if not hmac.compare_digest(body.password.encode("utf-8"), password.encode("utf-8")):
        await _wrong_password_penalty()
        raise HTTPException(status_code=401, detail="Wrong password.")
    token, expires_at = issue_token()
    return {"token": token, "expires_at": expires_at}


_scan_cache: dict = {"at": 0.0, "store": None, "items": []}


def _items() -> list[dict]:
    """Every whole item, through a short per-process cache."""
    store = sessions.store()
    now = time.monotonic()
    cache = _scan_cache
    if cache["store"] is not store or now - cache["at"] > SCAN_CACHE_S:
        cache.update(at=now, store=store, items=store.scan_all())
    return cache["items"]


@router.get("/stats", dependencies=[Depends(require_admin)])
def stats() -> dict:
    return aggregates.compute_stats(
        _items(), scenario._scenarios, datetime.now(timezone.utc)
    )


@router.get("/feed", dependencies=[Depends(require_admin)])
def completion_feed(
    limit: int = Query(
        aggregates.FEED_DEFAULT_LIMIT, ge=1, le=aggregates.FEED_MAX_LIMIT
    ),
    before: Optional[str] = None,
) -> dict:
    return aggregates.feed(_items(), datetime.now(timezone.utc), limit, before)
