"""
The results API: login, the bearer token (tamper, expiry, rotation), the gated
stats and feed endpoints, and that no identifier ever reaches a response.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api import admin, main, sessions
from api.session_store import MemorySessionStore

PASSWORD = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv(admin.PASSWORD_ENV, PASSWORD)
    monkeypatch.setattr(admin.settings, "bridge_local", False)


@pytest.fixture
def penalties(monkeypatch):
    calls = []

    async def record():
        calls.append(admin.WRONG_PASSWORD_DELAY_S)

    monkeypatch.setattr(admin, "_wrong_password_penalty", record)
    return calls


@pytest.fixture
def memory(monkeypatch):
    monkeypatch.setattr(admin, "_scan_cache", {"at": 0.0, "store": None, "items": []})
    store = MemorySessionStore()
    monkeypatch.setattr(sessions, "store", lambda: store)
    return store


@pytest.fixture
def client():
    return TestClient(main.app)


def auth(token=None):
    return {"Authorization": f"Bearer {token or admin.issue_token()[0]}"}


def iso(dt):
    return dt.isoformat()


# --- login -------------------------------------------------------------------


def test_login_with_the_right_password_issues_a_12h_token(client, penalties):
    res = client.post("/admin/login", json={"password": PASSWORD})
    assert res.status_code == 200
    body = res.json()
    assert admin.verify_token(body["token"])
    assert abs(body["expires_at"] - (datetime.now().timestamp() + 12 * 3600)) < 5
    assert penalties == []


def test_a_wrong_password_is_401_after_the_damper(client, penalties):
    res = client.post("/admin/login", json={"password": "nope"})
    assert res.status_code == 401
    assert penalties == [admin.WRONG_PASSWORD_DELAY_S]
    assert admin.WRONG_PASSWORD_DELAY_S >= 1


def test_login_is_503_when_unconfigured(client, monkeypatch, penalties):
    monkeypatch.delenv(admin.PASSWORD_ENV)
    res = client.post("/admin/login", json={"password": "local"})
    assert res.status_code == 503
    assert res.json()["detail"] == "admin not configured"


def test_bridge_local_accepts_the_local_default(client, monkeypatch, penalties):
    monkeypatch.delenv(admin.PASSWORD_ENV)
    monkeypatch.setattr(admin.settings, "bridge_local", True)
    res = client.post("/admin/login", json={"password": "local"})
    assert res.status_code == 200
    assert admin.verify_token(res.json()["token"])


def test_a_set_password_overrides_the_local_default(client, monkeypatch, penalties):
    monkeypatch.setattr(admin.settings, "bridge_local", True)
    assert client.post("/admin/login", json={"password": "local"}).status_code == 401


# --- the token -----------------------------------------------------------------


def test_token_round_trip_and_expiry():
    token, exp = admin.issue_token(now=1_000_000)
    assert exp == 1_000_000 + admin.TOKEN_LIFETIME_S
    assert admin.verify_token(token, now=exp - 1)
    assert not admin.verify_token(token, now=exp)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p, s: admin._b64(b'{"exp":9999999999}') + "." + s,  # forged payload
        lambda p, s: f"{p}.{s[:-1]}{'B' if s[-1] == 'A' else 'A'}",  # forged sig
        lambda p, s: f"{p}{s}",  # no separator
        lambda p, s: f"{p}.{s}.x",  # extra part
        lambda p, s: "",
    ],
)
def test_a_tampered_token_is_rejected(mutate):
    payload, signature = admin.issue_token()[0].split(".")
    assert not admin.verify_token(mutate(payload, signature))


def test_a_signed_payload_without_an_int_exp_is_rejected():
    payload = admin._b64(b'{"exp":"never"}')
    token = f"{payload}.{admin._signature(PASSWORD, payload)}"
    assert not admin.verify_token(token)


def test_rotating_the_password_invalidates_old_tokens(monkeypatch):
    token, _ = admin.issue_token()
    monkeypatch.setenv(admin.PASSWORD_ENV, "a-new-password")
    assert not admin.verify_token(token)
    assert admin.verify_token(admin.issue_token()[0])


def test_no_token_verifies_while_unconfigured(monkeypatch):
    token, _ = admin.issue_token()
    monkeypatch.delenv(admin.PASSWORD_ENV)
    assert not admin.verify_token(token)


# --- gating ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/admin/stats", "/admin/feed"])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer junk"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer"},
    ],
)
def test_data_endpoints_are_401_without_a_valid_token(client, memory, path, headers):
    res = client.get(path, headers=headers)
    assert res.status_code == 401
    assert res.headers["www-authenticate"] == "Bearer"


def test_an_expired_token_is_401(client, memory):
    token, _ = admin.issue_token(now=datetime.now().timestamp() - 13 * 3600)
    assert client.get("/admin/stats", headers=auth(token)).status_code == 401


@pytest.mark.parametrize("path", ["/admin/sessions", "/admin/sessions/scenario_1--a"])
def test_the_identified_endpoints_are_gone(client, memory, path):
    assert client.get(path, headers=auth()).status_code in (404, 405)


# --- de-identification -------------------------------------------------------------


def make_item(n, **extra):
    created = datetime.now(timezone.utc) - timedelta(days=1, minutes=n)
    return {
        "session_id": f"scenario_1--secret-session-{n}",
        "kind": "session",
        "created_at": iso(created),
        "netid": f"zzstudent{n}",
        "scenario_id": "scenario_1",
        "scenario_title": "Scenario One",
        "mode": "voice",
        "user_agent": f"SecretBrowser/{n}",
        "status": "success",
        "end_reason": "goal",
        "reason": "Escalation reduced to goal",
        "start_escalation": 5,
        "escalation": 0,
        "max_escalation": 10,
        "goal": 0,
        "time_limit_s": 300,
        "started_at": iso(created),
        "ended_at": iso(created + timedelta(minutes=3)),
        "duration_s": 180.5,
        "helpful_count": 3,
        "escalating_count": 1,
        "turns": [
            {
                "role": "student",
                "t": 1.5,
                "content": f"my name is secretname{n}",
                "actions": [{"type": "Environmental", "point_change": -2}],
            },
            {"role": "patient", "t": 3.0, "content": f"hello secretname{n}"},
        ],
        "timeline": [{"t": 0, "escalation": 5, "cause": "start"}],
        **extra,
    }


def test_no_identifier_reaches_any_response(client, memory):
    for n in range(8):
        memory.put(make_item(n))
    bodies = [
        client.get("/admin/stats", headers=auth()).text,
        client.get("/admin/feed", headers=auth()).text,
    ]
    for body in bodies:
        for leak in ("zzstudent", "secretname", "SecretBrowser", "secret-session"):
            assert leak not in body
    stats = json.loads(bodies[0])
    assert stats["overall"]["usage"]["students"] == 8
    assert stats["overall"]["outcomes"]["success_rate"] == 1.0
    feed = json.loads(bodies[1])
    assert len(feed["items"]) == 8
    assert set(feed["items"][0]) == {"scenario_title", "ended_at"}


def test_the_feed_pages_with_before(client, memory):
    for n in range(5):
        memory.put(make_item(n))
    first = client.get("/admin/feed?limit=2", headers=auth()).json()
    assert len(first["items"]) == 2 and first["next_before"]
    second = client.get(
        "/admin/feed",
        params={"limit": 2, "before": first["next_before"]},
        headers=auth(),
    ).json()
    assert second["items"][0]["ended_at"] < first["items"][-1]["ended_at"]
    assert client.get("/admin/feed?limit=0", headers=auth()).status_code == 422


def test_scans_are_cached_per_store(client, memory, monkeypatch):
    calls = []
    real = memory.scan_all
    monkeypatch.setattr(memory, "scan_all", lambda: calls.append(1) or real())
    client.get("/admin/stats", headers=auth())
    client.get("/admin/feed", headers=auth())
    assert calls == [1]
