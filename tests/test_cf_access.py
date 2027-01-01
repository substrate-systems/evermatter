"""cf_access.verify — Cloudflare Access JWT validation (real RSA, no network)."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import io
import json
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from unittest.mock import Mock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from evermatter import cf_access

TEAM = "access.example.test"
AUD = "abc123aud"


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _FakeJWKS:
    """Stands in for PyJWKClient — returns a fixed public key, no network."""

    def __init__(self, public_key) -> None:
        self._pub = public_key

    def get_signing_key_from_jwt(self, token):  # noqa: ARG002
        return type("K", (), {"key": self._pub})()


def _make(priv, *, aud=AUD, iss=f"https://{TEAM}", exp_delta=3600, drop=None, kid=None) -> str:
    now = dt.datetime.now(dt.UTC)
    payload = {
        "aud": aud,
        "iss": iss,
        "exp": now + dt.timedelta(seconds=exp_delta),
        "iat": now,
        "sub": "user@example.com",
    }
    if drop:
        payload.pop(drop, None)
    return jwt.encode(payload, priv, algorithm="RS256", headers={"kid": kid} if kid else None)


def _verify(token, priv_for_jwks) -> bool:
    jwks = _FakeJWKS(priv_for_jwks.public_key())
    return cf_access.verify(token, jwks_client=jwks, team_domain=TEAM, audience=AUD)


def test_valid_token_passes() -> None:
    priv = _key()
    assert _verify(_make(priv), priv) is True


def test_verified_claims_returns_signed_identity() -> None:
    priv = _key()
    token = _make(priv)
    claims = cf_access.verified_claims(
        token,
        jwks_client=_FakeJWKS(priv.public_key()),
        team_domain=TEAM,
        audience=AUD,
    )

    assert claims is not None
    assert claims["sub"] == "user@example.com"
    assert claims["iss"] == f"https://{TEAM}"


def test_none_token_fails() -> None:
    assert _verify(None, _key()) is False


def test_wrong_audience_fails() -> None:
    priv = _key()
    assert _verify(_make(priv, aud="some-other-app"), priv) is False


def test_wrong_issuer_fails() -> None:
    priv = _key()
    assert _verify(_make(priv, iss="https://other.example.test"), priv) is False


def test_expired_token_fails() -> None:
    priv = _key()
    assert _verify(_make(priv, exp_delta=-10), priv) is False


def test_missing_aud_claim_fails() -> None:
    priv = _key()
    assert _verify(_make(priv, drop="aud"), priv) is False


def test_signature_from_other_key_fails() -> None:
    signer, other = _key(), _key()
    assert _verify(_make(signer), other) is False


def _key_set(priv, kid: str) -> dict:
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key(), as_dict=True)
    return {"keys": [{**jwk, "kid": kid}]}


@pytest.fixture
def certs(monkeypatch: pytest.MonkeyPatch):
    fetch = Mock()
    clock = Mock(return_value=0.0)
    monkeypatch.setattr(cf_access, "monotonic", clock, raising=False)

    def open_key_set(_opener, request, *_args, **_kwargs):
        assert request.full_url == f"https://{TEAM}/cdn-cgi/access/certs"
        return io.BytesIO(json.dumps(fetch()).encode())

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_key_set)
    return fetch, clock


@pytest.fixture
def held_keys(certs):
    fetch, clock = certs
    signer = _key()
    known = _make(signer, kid="known")
    fetch.return_value = _key_set(signer, "known")
    verify = partial(cf_access.verify, jwks_client=cf_access.make_jwks_client(TEAM), team_domain=TEAM, audience=AUD)
    assert verify(known)
    fetch.reset_mock()
    clock.return_value = 30.0
    return verify, signer, known


@pytest.mark.parametrize("concurrent", [False, True], ids=["in-sequence", "at-once"])
def test_tokens_naming_twenty_unknown_keys_fetch_once(certs, held_keys, concurrent: bool) -> None:
    fetch, _ = certs
    verify, signer, _ = held_keys
    tokens = [_make(signer, kid=f"unknown-{i}") for i in range(20)]

    if concurrent:
        start = threading.Barrier(len(tokens))

        def verify_together(token):
            start.wait(timeout=5)
            return verify(token)

        with ThreadPoolExecutor(max_workers=len(tokens)) as pool:
            accepted = list(pool.map(verify_together, tokens))
    else:
        accepted = [verify(token) for token in tokens]

    assert not any(accepted)
    fetch.assert_called_once()


def test_rotated_key_works_after_the_refresh_cooldown(certs, held_keys) -> None:
    fetch, clock = certs
    verify, signer, known = held_keys
    assert not verify(_make(signer, kid="unknown"))
    rotated = _key()
    fetch.return_value = _key_set(rotated, "rotated")
    token = _make(rotated, kid="rotated")
    assert not verify(token)
    fetch.assert_called_once()

    clock.return_value += 30.0
    assert verify(token)
    assert not verify(known)
    assert fetch.call_count == 2


def test_known_key_works_during_a_slow_refresh_for_an_unknown_key(certs, held_keys) -> None:
    fetch, clock = certs
    verify, signer, known = held_keys
    started, release = threading.Event(), threading.Event()

    def held_fetch():
        if not started.is_set():
            started.set()
            assert release.wait(timeout=10)
        return fetch.return_value

    fetch.side_effect = held_fetch
    with ThreadPoolExecutor(max_workers=2) as pool:
        refresh = pool.submit(verify, _make(signer, kid="unknown"))
        try:
            assert started.wait(timeout=5)
            clock.return_value += 9.0
            assert pool.submit(verify, known).result(timeout=5)
            assert not pool.submit(verify, _make(signer, kid="other-unknown")).result(timeout=5)
            assert not refresh.done()
        finally:
            release.set()
        assert not refresh.result(timeout=5)
    fetch.assert_called_once()


def test_failed_fetch_refuses_tokens_naming_unknown_keys_and_waits_to_retry(certs, held_keys) -> None:
    fetch, clock = certs
    verify, signer, known = held_keys
    fetch.side_effect = TimeoutError
    assert not verify(_make(signer, kid="unknown"))
    assert not verify(_make(signer, kid="other-unknown"))
    assert verify(known)
    fetch.assert_called_once()

    clock.return_value += 5.0
    fetch.side_effect = None
    assert not verify(_make(signer, kid="unknown"))
    assert fetch.call_count == 2


def _counted_waits(client) -> threading.Semaphore:
    """A semaphore that each request releases as it begins to wait for a fetch."""
    waiting = threading.Semaphore(0)
    wait_for = client._changed.wait_for

    def counted_wait(*args, **kwargs):
        waiting.release()  # under the lock, so the fetch cannot end before the wait starts
        return wait_for(*args, **kwargs)

    client._changed.wait_for = counted_wait
    return waiting


@pytest.mark.parametrize("held", [False, True], ids=["no-set-yet", "expired-set"])
def test_tokens_wait_for_the_fetch_under_way_when_no_held_set_is_good(certs, held: bool) -> None:
    fetch, clock = certs
    signer, rotated = _key(), _key()
    known = _make(signer, kid="known")
    fetch.return_value = _key_set(signer, "known")
    client = cf_access.make_jwks_client(TEAM)
    verify = partial(cf_access.verify, jwks_client=client, team_domain=TEAM, audience=AUD)
    if held:
        assert verify(known)
        fetch.reset_mock()
        clock.return_value += 300.0
    fetch.return_value = {"keys": [*_key_set(signer, "known")["keys"], *_key_set(rotated, "new")["keys"]]}
    waiting = _counted_waits(client)
    started, release = threading.Event(), threading.Event()

    def held_fetch():
        started.set()
        assert release.wait(timeout=10)
        return fetch.return_value

    fetch.side_effect = held_fetch
    with ThreadPoolExecutor(max_workers=5) as pool:
        first = pool.submit(verify, known)
        try:
            assert started.wait(timeout=5)
            others = [pool.submit(verify, known) for _ in range(2)] + [pool.submit(verify, _make(rotated, kid="new"))]
            for _ in (first, *others):
                assert waiting.acquire(timeout=5)
            assert not any(other.done() for other in others)
        finally:
            release.set()
        assert first.result(timeout=5)
        assert all(other.result(timeout=5) for other in others)
    fetch.assert_called_once()


def test_an_expired_set_verifies_no_token_while_its_fetch_fails(certs, held_keys) -> None:
    fetch, clock = certs
    verify, _, known = held_keys
    clock.return_value = 300.0
    fetch.side_effect = TimeoutError
    assert not verify(known)
    fetch.side_effect = None
    assert not verify(known)
    fetch.assert_called_once()

    clock.return_value += 5.0
    assert verify(known)


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("POST", "/upload", 401),
        ("GET", "/download", 400),
        ("POST", "/upload/sessions", 201),
        ("POST", "/api/manage_memory_file", 401),
    ],
)
def test_key_set_fetch_leaves_the_event_loop_running(vault, monkeypatch, certs, method, path, status) -> None:
    from evermatter import server

    fetch, _ = certs
    signer = _key()
    fetch.return_value = _key_set(signer, "known")
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_CF_ACCESS_TEAM_DOMAIN", TEAM)
    monkeypatch.setenv("EVERMATTER_CF_ACCESS_AUD", AUD)
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "example-rest-key")
    monkeypatch.delenv("EVERMATTER_UPLOAD_TOKEN", raising=False)
    if path in ("/download", "/upload/sessions"):
        # Reach the credential's second check, which fetches the signing key itself.
        monkeypatch.setattr(cf_access, "verify", lambda *a, **k: True)
    headers = {"Cf-Access-Jwt-Assertion": _make(signer, kid="unknown" if status == 401 else "known")}
    if path == "/upload/sessions":
        metadata = {"filename": "example.bin", "scope": "Sample", "category": "Uploads",
                    "sha256": hashlib.sha256(b"a").hexdigest()}
        headers.update({
            "Tus-Resumable": "1.0.0",
            "Upload-Length": "1",
            "Upload-Metadata": ",".join(f"{key} {base64.b64encode(value.encode()).decode()}"
                                        for key, value in metadata.items()),
        })
    app = server.build_server(require_auth=False).http_app()

    async def request_while_fetching() -> None:
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        started, release = asyncio.Event(), threading.Event()

        def held_fetch():
            if threading.get_ident() == loop_thread:
                pytest.fail("The key set fetch ran on the event loop")
            loop.call_soon_threadsafe(started.set)
            assert release.wait(timeout=10)
            return fetch.return_value

        fetch.side_effect = held_fetch
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            async with asyncio.TaskGroup() as group:
                request = group.create_task(client.request(method, path, headers=headers))
                try:
                    await asyncio.wait_for(started.wait(), timeout=5)
                    assert not request.done()
                finally:
                    release.set()
            response = request.result()
            assert response.status_code == status, response.text

    asyncio.run(request_while_fetching())
    fetch.assert_called_once()


def test_checks_that_wait_leave_the_shared_threads_free_and_keep_to_their_own(monkeypatch) -> None:
    """Catches checks that take the shared threads, and cancelled ones that let more than four run at a time."""
    from anyio import to_thread

    lock, release = threading.Lock(), threading.Event()
    running: list[int] = []
    most = 0

    def check() -> str:
        nonlocal most
        with lock:
            running.append(1)
            most = max(most, len(running))
        assert release.wait(timeout=10)
        with lock:
            running.pop()
        return "checked"

    async def other_work_beside_the_checks() -> list[object]:
        to_thread.current_default_thread_limiter().total_tokens = 1
        checks = [asyncio.create_task(cf_access.in_thread({cf_access.ASSERTION_HEADER: "token"}, check)) for _ in range(9)]
        try:
            async with asyncio.timeout(5):
                while len(running) < 4:
                    await asyncio.sleep(0.01)
                checks[0].cancel()
                await asyncio.wait([checks[0]])
                assert await to_thread.run_sync(lambda: "done") == "done"
            await asyncio.sleep(0.1)  # time for a fifth check to start, if one could
            assert len(running) == 4
        finally:
            release.set()
        return await asyncio.gather(*checks[1:])

    assert asyncio.run(other_work_beside_the_checks()) == ["checked"] * 8
    assert most == 4


def _join_fetches() -> None:
    for thread in [thread for thread in threading.enumerate() if thread.name == "access-keys"]:
        thread.join(timeout=5)


@pytest.mark.parametrize("newer", ["none", "running", "ended"])
def test_a_late_answer_counts_only_while_no_newer_fetch_started(certs, held_keys, monkeypatch, newer: str) -> None:
    """Catches one hung fetch after which no other starts, and an old answer that replaces a newer one."""
    fetch, clock = certs
    verify, signer, known = held_keys
    monkeypatch.setattr(cf_access, "_JWKS_FETCH_TIMEOUT", 0.3)
    clock.return_value = 300.0
    late, other = _key(), _key()
    ends = [threading.Event(), threading.Event()]
    answers = [_key_set(late, "late"), _key_set(other, "other")]
    calls = iter(range(2))

    def held_fetch():
        call = next(calls)
        assert ends[call].wait(timeout=20)
        return answers[call]

    fetch.side_effect = held_fetch
    assert not verify(known)
    [oldest] = [thread for thread in threading.enumerate() if thread.name == "access-keys"]
    clock.return_value += 0.3
    assert not verify(known)  # within the cooldown
    fetch.assert_called_once()
    if newer != "none":
        clock.return_value += 5.0
        if newer == "ended":
            ends[1].set()
        assert not verify(known)
        assert fetch.call_count == 2
    ends[0].set()
    oldest.join(timeout=5)
    if newer == "running":
        assert not verify(_make(late, kid="late"))
        ends[1].set()
    _join_fetches()

    assert verify(_make(late, kid="late")) is (newer == "none")
    assert verify(_make(other, kid="other")) is (newer != "none")
    if newer == "none":
        clock.return_value = 599.9
        assert verify(_make(late, kid="late"))
        fetch.side_effect = TimeoutError
        clock.return_value = 600.0  # five minutes from the start of the fetch
        assert not verify(_make(late, kid="late"))


def test_a_very_late_answer_does_not_delay_the_next_fetch(certs, held_keys, monkeypatch) -> None:
    fetch, clock = certs
    verify, _, known = held_keys
    monkeypatch.setattr(cf_access, "_JWKS_FETCH_TIMEOUT", 0.1)
    clock.return_value = 300.0
    release = threading.Event()
    fetch.side_effect = lambda: release.wait(timeout=20) and fetch.return_value
    assert not verify(known)
    clock.return_value = 599.0
    release.set()
    _join_fetches()
    assert verify(known)
    fetch.assert_called_once()

    clock.return_value = 600.0
    monkeypatch.setattr(cf_access, "_JWKS_FETCH_TIMEOUT", 10)
    assert verify(known)
    assert fetch.call_count == 2


def test_a_slow_thread_start_counts_in_the_time_that_a_request_waits(certs, held_keys, monkeypatch) -> None:
    fetch, clock = certs
    verify, signer, _ = held_keys
    client = verify.keywords["jwks_client"]
    start, waits = client._start_fetch, []

    def slow_start(*args):
        start(*args)
        clock.return_value += 2.0

    monkeypatch.setattr(client, "_start_fetch", slow_start)
    monkeypatch.setattr(client._changed, "wait_for", lambda _done, timeout: waits.append(timeout))
    verify(_make(signer, kid="unknown"))
    _join_fetches()
    assert waits == [8.0]


def test_tokens_of_a_new_key_share_one_fetch(certs, held_keys) -> None:
    fetch, _ = certs
    verify, _, known = held_keys
    rotated = _key()
    release = threading.Event()
    waiting = _counted_waits(verify.keywords["jwks_client"])

    def held_fetch():
        assert release.wait(timeout=10)
        return _key_set(rotated, "new")

    fetch.side_effect = held_fetch
    with ThreadPoolExecutor(max_workers=4) as pool:
        sharing = []
        try:
            for _ in range(4):
                sharing.append(pool.submit(verify, _make(rotated, kid="new")))
                assert waiting.acquire(timeout=5)
            assert verify(known)
            assert not verify(_make(rotated, kid="unknown"))
        finally:
            release.set()
        assert all(token.result(timeout=5) for token in sharing)
    fetch.assert_called_once()


def test_a_dead_address_of_the_provider_leaves_time_for_the_next_one() -> None:
    assert cf_access._JWKS_SOCKET_TIMEOUT * 2 < cf_access._JWKS_FETCH_TIMEOUT
    assert cf_access.make_jwks_client(TEAM).timeout == cf_access._JWKS_SOCKET_TIMEOUT


def test_hung_fetches_take_at_most_three_threads(certs, held_keys, monkeypatch) -> None:
    fetch, clock = certs
    verify, _, known = held_keys
    monkeypatch.setattr(cf_access, "_JWKS_FETCH_TIMEOUT", 0.1)
    release = threading.Event()
    fetch.side_effect = lambda: release.wait(timeout=20) and fetch.return_value
    try:
        for _ in range(5):
            clock.return_value += 300.0
            assert not verify(known)
        assert fetch.call_count == 3
    finally:
        release.set()
    _join_fetches()
    clock.return_value += 5.0
    assert verify(known)
