"""
The channel pool and its throttle retry, TURN URI selection, the ICE-server
build, the browser's one-server narrowing, and the relay-only SDP filter.

The load-bearing test here is ``test_the_built_servers_give_aiortc_tls_over_tcp``:
it runs our output through aiortc's own ``connection_kwargs()`` rather than
re-asserting our reading of that function. If aiortc changes its
first-acceptable-URI rule, that test fails instead of production.
"""

import re
import sys
import types
from collections import Counter
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from voice_kit import kvs
from voice_kit.kvs import (
    browser_ice_servers,
    build_ice_servers,
    fetch_ice_servers,
    filter_relay_only_sdp,
    pick_channel,
    select_turn_uri,
)

HOST = "54-165-221-216.t-99577840.kinesisvideo.us-east-1.amazonaws.com"

# The exact triple KVS returns per server, in the exact order it returns them
# (captured from prod by scripts/cloud_voice_probe.py).
KVS_URIS = [
    f"turn:{HOST}:443?transport=udp",
    f"turns:{HOST}:443?transport=udp",
    f"turns:{HOST}:443?transport=tcp",
]


def _kvs_server(host: str = HOST) -> dict:
    return {
        "urls": [
            f"turn:{host}:443?transport=udp",
            f"turns:{host}:443?transport=udp",
            f"turns:{host}:443?transport=tcp",
        ],
        "username": "user-token",
        "credential": "s3cret",
    }


# --- pick_channel ----------------------------------------------------------


def test_pick_channel_stays_in_range_and_hits_every_channel():
    seen = Counter(pick_channel("pool", 128) for _ in range(10_000))

    assert set(seen) == {f"pool-{i}" for i in range(128)}


def test_pick_channel_defaults_to_settings(monkeypatch):
    monkeypatch.setattr(kvs.settings, "kvs_channel_prefix", "stack-signaling")
    monkeypatch.setattr(kvs.settings, "kvs_channel_count", 1)

    assert pick_channel() == "stack-signaling-0"


def test_pick_channel_refuses_an_unset_prefix(monkeypatch):
    monkeypatch.setattr(kvs.settings, "kvs_channel_prefix", None)

    with pytest.raises(ValueError, match="kvs_channel_prefix"):
        pick_channel()


def test_pick_channel_names_match_the_infra_format():
    # amplify/constants.ts provisions the pool; both sides must spell a name
    # the same way or every lookup is ResourceNotFound.
    constants = Path(__file__).resolve().parents[2] / "amplify" / "constants.ts"
    body = re.search(
        r"function kvsChannelName\(prefix: string, i: number\): string \{\s*"
        r"return `(?P<tpl>[^`]+)`;",
        constants.read_text(),
    )
    assert body, "kvsChannelName not found in amplify/constants.ts"
    expected = body["tpl"].replace("${prefix}", "p").replace("${i}", "0")

    assert pick_channel("p", 1) == expected


# --- fetch_ice_servers: the throttle retry -----------------------------------


def _throttle(op: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": "ClientLimitExceededException", "Message": "slow down"}},
        op,
    )


class FakeKvs:
    """Stands in for both boto3 clients; throttles the next N describes."""

    def __init__(self, throttles: int = 0, error: Exception | None = None):
        self.throttles = throttles
        self.error = error
        self.described: list[str] = []

    def client(self, service, **kwargs):
        return self

    def describe_signaling_channel(self, ChannelName):
        self.described.append(ChannelName)
        if self.error:
            raise self.error
        if self.throttles:
            self.throttles -= 1
            raise _throttle("DescribeSignalingChannel")
        return {"ChannelInfo": {"ChannelARN": f"arn:channel/{ChannelName}/1"}}

    def get_signaling_channel_endpoint(self, **kwargs):
        return {
            "ResourceEndpointList": [
                {"Protocol": "HTTPS", "ResourceEndpoint": "https://kvs.example"}
            ]
        }

    def get_ice_server_config(self, ChannelARN):
        return {
            "IceServerList": [
                {"Uris": KVS_URIS, "Username": "u", "Password": "p"},
                {"Uris": KVS_URIS, "Username": "u2", "Password": "p2"},
            ]
        }


@pytest.fixture
def fake_kvs(monkeypatch):
    """Install a FakeKvs as boto3, a 128-channel pool, and a recording sleep."""
    sleeps: list[float] = []
    monkeypatch.setattr(kvs.settings, "kvs_channel_prefix", "pool")
    monkeypatch.setattr(kvs.settings, "kvs_channel_count", 128)
    monkeypatch.setattr(kvs.time, "sleep", sleeps.append)

    def install(**kwargs) -> FakeKvs:
        fake = FakeKvs(**kwargs)
        module = types.ModuleType("boto3")
        module.client = fake.client
        monkeypatch.setitem(sys.modules, "boto3", module)
        return fake

    install.sleeps = sleeps
    return install


def test_fetch_maps_every_kvs_server(fake_kvs):
    fake_kvs()

    servers = fetch_ice_servers()

    assert [s["username"] for s in servers] == ["u", "u2"]
    assert servers[0] == {"urls": KVS_URIS, "username": "u", "credential": "p"}


def test_a_throttle_is_retried_on_a_new_channel(fake_kvs, monkeypatch):
    picks = iter(["pool-3", "pool-71"])
    monkeypatch.setattr(kvs, "pick_channel", lambda: next(picks))
    fake = fake_kvs(throttles=1)

    assert len(fetch_ice_servers()) == 2
    assert fake.described == ["pool-3", "pool-71"]
    assert len(fake_kvs.sleeps) == 1
    assert 0 <= fake_kvs.sleeps[0] <= kvs.KVS_THROTTLE_BACKOFF_BASE


def test_the_throttle_retry_gives_up_after_three_attempts(fake_kvs):
    fake = fake_kvs(throttles=99)

    with pytest.raises(ClientError, match="ClientLimitExceeded"):
        fetch_ice_servers()

    assert len(fake.described) == kvs.KVS_THROTTLE_ATTEMPTS == 3
    # Jittered and exponential: each sleep is under its own doubling ceiling.
    assert len(fake_kvs.sleeps) == 2
    for attempt, slept in enumerate(fake_kvs.sleeps, start=1):
        ceiling = kvs.KVS_THROTTLE_BACKOFF_BASE * 2 ** (attempt - 1)
        assert 0 <= slept <= min(kvs.KVS_THROTTLE_BACKOFF_CAP, ceiling)


def test_any_other_error_is_not_retried(fake_kvs):
    error = ClientError({"Error": {"Code": "AccessDeniedException"}}, "Describe")
    fake = fake_kvs(error=error)

    with pytest.raises(ClientError, match="AccessDenied"):
        fetch_ice_servers()

    assert len(fake.described) == 1
    assert fake_kvs.sleeps == []


def test_an_explicit_channel_is_retried_as_is(fake_kvs):
    fake = fake_kvs(throttles=1)

    fetch_ice_servers("pinned")

    assert fake.described == ["pinned", "pinned"]


def test_backoff_is_capped(monkeypatch):
    monkeypatch.setattr(kvs.random, "uniform", lambda lo, hi: hi)

    assert kvs._throttle_backoff(1) == pytest.approx(0.2)
    assert kvs._throttle_backoff(2) == pytest.approx(0.4)
    assert kvs._throttle_backoff(10) == kvs.KVS_THROTTLE_BACKOFF_CAP


# --- browser_ice_servers ---------------------------------------------------


def test_the_browser_gets_one_server_with_all_its_uris():
    servers = [_kvs_server(), _kvs_server("second.example.com")]

    assert browser_ice_servers(servers) == [_kvs_server()]
    assert browser_ice_servers(servers)[0]["urls"] == _kvs_server()["urls"]
    assert browser_ice_servers([]) == []


# --- select_turn_uri -------------------------------------------------------


def test_picks_tls_over_tcp_from_the_real_kvs_triple():
    # Not the first URI in the list — that's the whole point.
    assert select_turn_uri(KVS_URIS) == f"turns:{HOST}:443?transport=tcp"


def test_falls_back_down_the_preference_ladder():
    without_tls = [KVS_URIS[0], f"turn:{HOST}:443?transport=tcp"]
    assert select_turn_uri(without_tls) == f"turn:{HOST}:443?transport=tcp"
    assert select_turn_uri([KVS_URIS[0]]) == KVS_URIS[0]


def test_honors_an_explicit_preference():
    assert select_turn_uri(KVS_URIS, ("turn_udp",)) == KVS_URIS[0]
    # A preference nothing satisfies yields None rather than a silent fallback.
    assert select_turn_uri(KVS_URIS, ("turn_tcp",)) is None


def test_ignores_schemes_and_transports_aiortc_would_reject():
    noise = [
        "stun:stun.example.com:3478",
        "https://example.com",
        f"turns:{HOST}:443?transport=udp",  # aiortc drops turns-over-udp
        f"turn:{HOST}:443?transport=sctp",
        "",
    ]
    assert select_turn_uri(noise) is None


def test_defaults_the_transport_per_rfc_7065_when_the_param_is_absent():
    assert select_turn_uri([f"turns:{HOST}:443"]) == f"turns:{HOST}:443"
    assert select_turn_uri([f"turn:{HOST}:443"], ("turn_udp",)) == f"turn:{HOST}:443"


def test_no_uris_at_all_selects_nothing():
    assert select_turn_uri([]) is None


# --- build_ice_servers -----------------------------------------------------


def test_builds_one_single_uri_server_per_kvs_server():
    servers = build_ice_servers([_kvs_server(), _kvs_server("second.example.com")])

    assert len(servers) == 2
    for server in servers:
        assert isinstance(server.urls, str)
        assert server.urls.startswith("turns:")
        assert server.urls.endswith("?transport=tcp")
        assert server.username == "user-token"
        assert server.credential == "s3cret"


def test_the_transport_setting_selects_the_uri(monkeypatch):
    from voice_kit import kvs

    monkeypatch.setattr(kvs.settings, "turn_transport", "turn_udp")
    assert build_ice_servers([_kvs_server()])[0].urls == KVS_URIS[0]

    monkeypatch.setattr(kvs.settings, "turn_transport", "auto")
    assert build_ice_servers([_kvs_server()])[0].urls == KVS_URIS[2]


def test_a_server_with_nothing_usable_is_dropped_not_raised(monkeypatch):
    from voice_kit import kvs

    monkeypatch.setattr(kvs.settings, "turn_transport", "turn_tcp")
    assert build_ice_servers([_kvs_server()]) == []


def test_no_servers_in_means_no_servers_out():
    assert build_ice_servers([]) == []


def test_the_built_servers_give_aiortc_tls_over_tcp():
    """The regression lock: assert against aiortc's rule, not our reading of it."""
    from aiortc.rtcconfiguration import RTCIceServer
    from aiortc.rtcicetransport import connection_kwargs
    from pipecat.transports.smallwebrtc.connection import IceServer

    # pipecat's IceServer is a bare alias for aiortc's RTCIceServer, so what
    # build_ice_servers returns is literally what aiortc reads. Pin that too —
    # if pipecat starts wrapping instead, this test must be revisited.
    assert IceServer is RTCIceServer

    servers = build_ice_servers([_kvs_server(), _kvs_server("second.example.com")])
    kwargs = connection_kwargs(servers)

    # One TURN server for the whole connection, and it is the FIRST input
    # server's TLS/TCP URI — the second is ignored, by aiortc's own rule.
    assert kwargs["turn_server"] == (HOST, 443)
    assert kwargs["turn_transport"] == "tcp"
    assert kwargs["turn_ssl"] is True
    assert kwargs["turn_username"] == "user-token"
    assert kwargs["turn_password"] == "s3cret"


def test_the_unselected_kvs_list_would_have_given_aiortc_udp():
    """Why the selection exists: raw KVS order lands aiortc on UDP TURN."""
    from aiortc import RTCIceServer
    from aiortc.rtcicetransport import connection_kwargs

    kwargs = connection_kwargs(
        [RTCIceServer(urls=KVS_URIS, username="user-token", credential="s3cret")]
    )
    assert kwargs["turn_transport"] == "udp"
    assert kwargs["turn_ssl"] is False


# --- filter_relay_only_sdp -------------------------------------------------

RELAY = "a=candidate:1 1 udp 41885439 3.4.5.6 50000 typ relay raddr 1.2.3.4 rport 5000"
HOST_CAND = "a=candidate:2 1 udp 2130706431 10.0.0.5 40000 typ host"
SRFLX = (
    "a=candidate:3 1 udp 1694498815 1.2.3.4 40001 typ srflx raddr 10.0.0.5 rport 40000"
)


def test_only_relay_candidates_survive():
    sdp = "\r\n".join(
        ["v=0", "m=audio 9 UDP/TLS/RTP/SAVPF 111", HOST_CAND, RELAY, SRFLX]
    )
    kept = filter_relay_only_sdp(sdp).splitlines()

    assert RELAY in kept
    assert HOST_CAND not in kept
    assert SRFLX not in kept
    assert "v=0" in kept  # non-candidate lines pass through untouched


def test_a_host_only_answer_is_stripped_to_zero_candidates():
    # This is the outage shape: gathering produced no relay, so the browser
    # receives an answer with nothing to check against and stalls.
    sdp = "\r\n".join(["v=0", "m=audio 9 UDP/TLS/RTP/SAVPF 111", HOST_CAND])
    kept = filter_relay_only_sdp(sdp).splitlines()

    assert not [line for line in kept if "candidate:" in line]
    assert kept == ["v=0", "m=audio 9 UDP/TLS/RTP/SAVPF 111"]


def test_a_trailing_newline_is_preserved():
    assert filter_relay_only_sdp("v=0\r\n").endswith("\r\n")
    assert not filter_relay_only_sdp("v=0").endswith("\r\n")


@pytest.mark.parametrize("prefix", ["a=candidate:", "candidate:"])
def test_both_candidate_line_spellings_are_filtered(prefix):
    line = prefix + "2 1 udp 2130706431 10.0.0.5 40000 typ host"
    assert filter_relay_only_sdp("v=0\r\n" + line) == "v=0"


# --- the candidate histogram on the answer path ---------------------------


def test_the_histogram_warns_only_when_no_relay_survives(caplog):
    from voice_kit.runtime import _log_candidate_types

    with caplog.at_level("INFO", logger="voice_kit.runtime"):
        _log_candidate_types("\r\n".join(["v=0", HOST_CAND, SRFLX]), "sess-1")
    assert "host=1, srflx=1" in caplog.text
    assert "ZERO relay candidates" in caplog.text

    caplog.clear()
    with caplog.at_level("INFO", logger="voice_kit.runtime"):
        _log_candidate_types("\r\n".join(["v=0", HOST_CAND, RELAY]), "sess-2")
    assert "host=1, relay=1" in caplog.text
    assert "ZERO relay" not in caplog.text


def test_the_histogram_survives_a_candidate_free_answer(caplog):
    from voice_kit.runtime import _log_candidate_types

    with caplog.at_level("INFO", logger="voice_kit.runtime"):
        _log_candidate_types("v=0\r\n", "sess-3")
    assert "gathered candidates: none" in caplog.text
    assert "ZERO relay candidates" in caplog.text
