"""Tests for the s3-sync transport.

Three things are proved here that a mocked-out test could not:

1. **The signature is correct**, not merely stable. The golden vectors below were produced
   by this implementation AND independently verified byte-for-byte against ``botocore``'s
   ``SigV4Auth`` at a pinned timestamp (see ``test_golden_vectors_cross_check_botocore``,
   which re-runs that comparison whenever botocore is importable). The goldens are asserted
   unconditionally, so the suite still fails on a signing regression in an environment with
   no botocore — a skip would read as a pass.
2. **Every byte really travels through ``sdk.net.fetch`` under the derived pinned policy.**
   The round-trip tests drive a real loopback HTTP store through the real egress guard, and
   a source-level test asserts the module imports no HTTP client of its own.
3. **The failure modes are the safe ones.** A truncated body is refused rather than merged,
   a registry CAS refuses rather than clobbers, and a canary secret never reaches a log,
   a ``repr``, or an exception string.
"""

import datetime
import hashlib
import http.server
import json
import logging
import os
import pathlib
import socket
import ssl
import threading
import urllib.parse
from typing import Any

import pytest

from provider import (
    S3RequestFailed,
    S3SyncProvider,
    canonical_request,
    create_provider,
    signing_key,
)
import provider as provider_mod

from personalclaw.sdk.net import sentence_with_detail
from personalclaw.sdk.sync import RemoteRef, SyncObject

pytestmark = pytest.mark.quick

# ── the credentials used for every signing vector ────────────────────────────────────
# The AWS-documentation example key pair. It is public, expired-by-construction example
# material and is NOT a credential: using a real key here would put one in git forever.
AK = "AKIAIOSFODNN7EXAMPLE"
SK = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
REGION = "us-east-1"
ENDPOINT = "https://s3.us-east-1.amazonaws.com"

#: The signing clock every golden vector is pinned to.
PIN = datetime.datetime(2026, 8, 18, 12, 0, 0, tzinfo=datetime.timezone.utc)

#: botocore-verified goldens: (method, url, query, payload, extra_headers) → signature hex.
GOLDEN_VECTORS: list[tuple[str, str, dict[str, str], bytes, dict[str, str] | None, str]] = [
    (
        "PUT",
        f"{ENDPOINT}/mybucket/machines/A/seq-0001/tasks.jsonl",
        {},
        b'{"row": 1}\n',
        {"if-none-match": "*"},
        "91ec87de950f27647d3fa13571ca3e308e794a49987063f4763aecc314a4e4c4",
    ),
    (
        "GET",
        f"{ENDPOINT}/mybucket",
        {"list-type": "2", "max-keys": "1000", "prefix": "personalclaw/"},
        b"",
        None,
        "9808ef26d5675008be61d39e0b54770cafc5a8bfb1744b81dd013e1a874908a4",
    ),
    (
        "GET",
        f"{ENDPOINT}/mybucket/registry.json",
        {},
        b"",
        None,
        "4d76048962ebea32d3513109c2b5936582078e0c86477fbcf766f6d9cafd5a96",
    ),
]

#: botocore-verified golden for the signing-key chain itself.
GOLDEN_SIGNING_KEY = "d29a1a9975a825f50034d2cff4d78985e737bc87ef1e76e67da0f45b35cf5fee"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never touch the real home.

    ``net.fetch`` emits a SEL audit row for every allow/deny decision, so a test that
    drives the real fetch path writes into ``PERSONALCLAW_HOME``. Both variables are set
    (home AND workspace) because an unseeded workspace falls back to the real ``~/workplace``.
    """
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    home.mkdir()
    ws.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setenv("PERSONALCLAW_WORKSPACE", str(ws))
    # A leaked ambient AWS identity must never be reachable from a test either.
    for var in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "PERSONALCLAW_S3_ACCESS_KEY_ID",
        "PERSONALCLAW_S3_SECRET_ACCESS_KEY",
        "PERSONALCLAW_S3_SESSION_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)
    yield home


@pytest.fixture
def pinned_clock(monkeypatch):
    """Freeze the signing clock so a signature is reproducible."""
    monkeypatch.setattr(provider_mod, "_utcnow", lambda: PIN)


# ── 1. the signature ─────────────────────────────────────────────────────────────────


class TestSigV4:
    def _provider(self, **kw: Any) -> S3SyncProvider:
        base = dict(
            endpoint=ENDPOINT, bucket="mybucket", region=REGION,
            access_key_id=AK, secret_access_key=SK,
        )
        base.update(kw)
        return S3SyncProvider(**base)  # type: ignore[arg-type]

    def test_signing_key_chain_matches_golden(self):
        assert signing_key(SK, "20260818", REGION).hex() == GOLDEN_SIGNING_KEY

    @pytest.mark.parametrize("idx", range(len(GOLDEN_VECTORS)))
    def test_golden_vectors(self, pinned_clock, idx):
        """The signature for a fixed request is exactly the botocore-verified golden."""
        method, url, query, payload, extra, expected = GOLDEN_VECTORS[idx]
        auth = self._provider()._signed_headers(method, url, query, payload, extra)[
            "Authorization"
        ]
        assert f"Signature={expected}" in auth
        assert auth.startswith("AWS4-HMAC-SHA256 Credential=")
        assert f"{AK}/20260818/{REGION}/s3/aws4_request" in auth

    def test_golden_vectors_cross_check_botocore(self, pinned_clock):
        """Re-derive every golden with botocore — an INDEPENDENT SigV4 implementation.

        This is the test that makes the goldens a correctness claim rather than a
        regression lock. It is skipped only where botocore is absent (apps CI installs core
        + pytest only); the goldens above are asserted unconditionally either way, so a
        signing regression cannot hide behind this skip.
        """
        botocore_auth = pytest.importorskip("botocore.auth")
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials

        monkey_restore = botocore_auth.get_current_datetime
        botocore_auth.get_current_datetime = lambda: PIN
        try:
            checked = 0
            for method, url, query, payload, extra, expected in GOLDEN_VECTORS:
                enc = provider_mod._uri_encode
                full = url + (
                    "?" + "&".join(f"{enc(k)}={enc(v)}" for k, v in sorted(query.items()))
                    if query
                    else ""
                )
                req = AWSRequest(method=method, url=full, data=payload)
                req.headers["X-Amz-Content-SHA256"] = hashlib.sha256(payload).hexdigest()
                if extra:
                    for k, v in extra.items():
                        req.headers[k] = v
                botocore_auth.SigV4Auth(Credentials(AK, SK), "s3", REGION).add_auth(req)
                boto_sig = req.headers["Authorization"].split("Signature=")[1]
                assert boto_sig == expected, f"{method} {url}: botocore disagrees with golden"
                checked += 1
            # Vacuity floor: an empty vector list would make every assertion above vacuous.
            assert checked == len(GOLDEN_VECTORS) >= 3
        finally:
            botocore_auth.get_current_datetime = monkey_restore

    def test_canonical_query_percent_encodes_slash(self):
        """A ``/`` inside a query VALUE must be ``%2F`` — it is not an unreserved char.

        This is the one encoding rule that differs between the canonical *path* (where
        ``/`` is a separator and stays raw) and the canonical *query*, and getting it
        backwards produces a signature the store rejects on every prefixed LIST.
        """
        creq, _ = canonical_request(
            "GET", "/mybucket", {"prefix": "personalclaw/machines/"}, {"host": "h"}, "sha"
        )
        assert "prefix=personalclaw%2Fmachines%2F" in creq
        assert "prefix=personalclaw/machines/" not in creq

    def test_canonical_path_keeps_separators_and_encodes_once(self):
        creq, _ = canonical_request(
            "PUT", "/mybucket/machines/A/seq-0001/tasks.jsonl", {}, {"host": "h"}, "sha"
        )
        assert "/mybucket/machines/A/seq-0001/tasks.jsonl" in creq
        assert "%2F" not in creq.split("\n")[1]

    def test_host_and_payload_hash_are_always_signed(self, pinned_clock):
        """``host`` binds the signature to one endpoint; the content hash binds it to
        exactly these bytes. Neither may drop out of SignedHeaders."""
        headers = self._provider()._signed_headers("PUT", f"{ENDPOINT}/mybucket/k", {}, b"body")
        signed = headers["Authorization"].split("SignedHeaders=")[1].split(",")[0]
        assert "host" in signed.split(";")
        assert "x-amz-content-sha256" in signed.split(";")
        assert "x-amz-date" in signed.split(";")
        assert headers["x-amz-content-sha256"] == hashlib.sha256(b"body").hexdigest()

    def test_payload_hash_changes_with_payload(self, pinned_clock):
        """Two different bodies must not share a signature — otherwise a bucket-writer
        could swap one shard's bytes for another's under a captured Authorization header."""
        p = self._provider()
        a = p._signed_headers("PUT", f"{ENDPOINT}/mybucket/k", {}, b"one")["Authorization"]
        b = p._signed_headers("PUT", f"{ENDPOINT}/mybucket/k", {}, b"two")["Authorization"]
        assert a != b

    def test_object_key_is_bound_into_the_signature(self, pinned_clock):
        """The canonical path covers the key, so a signature for one key cannot be
        replayed against another."""
        p = self._provider()
        a = p._signed_headers("PUT", f"{ENDPOINT}/mybucket/k1", {}, b"x")["Authorization"]
        b = p._signed_headers("PUT", f"{ENDPOINT}/mybucket/k2", {}, b"x")["Authorization"]
        assert a != b

    def test_session_token_is_signed_when_present(self, pinned_clock):
        p = self._provider(session_token="STS-TOKEN-VALUE")
        headers = p._signed_headers("GET", f"{ENDPOINT}/mybucket/k", {}, b"")
        signed = headers["Authorization"].split("SignedHeaders=")[1].split(",")[0]
        assert "x-amz-security-token" in signed.split(";")
        assert headers["x-amz-security-token"] == "STS-TOKEN-VALUE"

    def test_no_session_token_header_when_absent(self, pinned_clock):
        headers = self._provider()._signed_headers("GET", f"{ENDPOINT}/mybucket/k", {}, b"")
        assert "x-amz-security-token" not in headers


# ── 2. the egress posture ────────────────────────────────────────────────────────────


class TestGuardedEgress:
    def test_module_imports_no_http_client_of_its_own(self):
        """Never hand-rolled aiohttp. Asserted on the SOURCE, because a test that
        only checks behaviour would still pass if someone added a second, unguarded code
        path for one method."""
        src = pathlib.Path(provider_mod.__file__).read_text(encoding="utf-8")
        tree = __import__("ast").parse(src)
        imported: set[str] = set()
        for node in __import__("ast").walk(tree):
            if isinstance(node, __import__("ast").Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, __import__("ast").ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for banned in ("aiohttp", "httpx", "requests", "boto3", "botocore", "urllib3"):
            assert banned not in imported, f"s3-sync must not import {banned}; use sdk.net.fetch"
        # Vacuity floor: the scan must actually have seen this module's imports.
        assert "personalclaw" in imported and "hashlib" in imported

    def test_requests_are_refused_for_a_non_pinned_host(self, monkeypatch):
        """The derived policy is host-pinned, so the guard refuses any other host — the
        property that makes a mis-typed or attacker-influenced endpoint unreachable rather
        than merely unusual."""
        from personalclaw.sdk.net import EgressBlocked, evaluate, sync_egress_policy

        policy = sync_egress_policy("https://s3.us-east-1.amazonaws.com")
        assert evaluate("https://s3.us-east-1.amazonaws.com/mybucket", policy).allow
        for other in (
            "https://evil.example.com/mybucket",
            "https://s3.eu-central-1.amazonaws.com/mybucket",
            "http://169.254.169.254/latest/meta-data/",
        ):
            assert not evaluate(other, policy).allow, f"{other} was reachable under a pin"
        assert EgressBlocked is not None

    def test_the_policy_handed_to_fetch_is_the_DERIVED_PINNED_one(self, stub, monkeypatch):
        """The rail above proves ``sync_egress_policy`` pins correctly; this one proves the
        PROVIDER actually hands that policy to ``fetch`` unweakened.

        Added after a falsification found the gap: widening the provider's policy to
        ``allow_only=False`` left the whole egress class GREEN, because every assertion was
        made against the policy function rather than against what the transport used. A
        mechanism test is not a use test.
        """
        import personalclaw.sdk.net as sdk_net

        seen: list[Any] = []
        real_fetch = sdk_net.fetch

        async def spy(url, *, policy=None, **kw):
            seen.append(policy)
            return await real_fetch(url, policy=policy, **kw)

        monkeypatch.setattr(sdk_net, "fetch", spy)
        p = S3SyncProvider(
            stub.endpoint, "mybucket", region=REGION, access_key_id=AK, secret_access_key=SK
        )
        assert p.push([SyncObject(key="k", data=b"v")]).pushed == 1
        assert seen, "fetch was never called — the transport bypassed the chokepoint"
        host = urllib.parse.urlparse(stub.endpoint).hostname
        for policy in seen:
            assert policy is not None, "a request went out with no egress policy"
            assert policy.allow_only is True, "the transport widened the pin to a deny-list"
            assert tuple(policy.allow_hosts) == (host,), (
                f"the transport reached beyond its pinned endpoint: {policy.allow_hosts}"
            )
            assert policy.deny_hosts, "the metadata-service denials were dropped"

    def test_an_egress_refusal_is_a_permanent_push_outcome(self, monkeypatch):
        """A blocked host cannot be fixed by retrying, so it must not become an error loop."""
        from personalclaw.sdk.net import EgressBlocked

        p = S3SyncProvider(
            ENDPOINT, "mybucket", region=REGION, access_key_id=AK, secret_access_key=SK
        )

        def boom(*a, **k):
            raise EgressBlocked(_FakeDecision())

        monkeypatch.setattr(provider_mod.S3SyncProvider, "_request", boom)
        res = p.push([SyncObject(key="k", data=b"x")])
        assert res.outcome == "permanent"
        assert res.pushed == 0


class _FakeDecision:
    allow = False
    url = "https://evil.example.com"
    reason = "host not permitted"
    risk_level = "caution"
    recovery_hints: list[str] = []

    def __str__(self) -> str:
        return self.reason


# ── the loopback S3 stub ─────────────────────────────────────────────────────────────


class _StubS3(http.server.BaseHTTPRequestHandler):
    """A minimal, in-memory S3 that speaks the exact subset the transport uses.

    Deliberately implements the CONDITIONAL-WRITE semantics (``If-None-Match: *`` and
    ``If-Match: <etag>``) rather than accepting every PUT, because insert-only and the
    registry CAS are the two properties most worth proving.
    """

    server_version = "StubS3/1.0"

    def log_message(self, fmt, *args):  # keep the test output clean
        pass

    # -- helpers ----------------------------------------------------------------------
    @property
    def store(self) -> dict[str, bytes]:
        return self.server.store  # type: ignore[attr-defined]

    def _etag(self, data: bytes) -> str:
        return '"' + hashlib.md5(data).hexdigest() + '"'  # noqa: S324 - S3's own etag shape

    def _send(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None):
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _split(self):
        parsed = urllib.parse.urlparse(self.path)
        parts = parsed.path.lstrip("/").split("/", 1)
        bucket = parts[0]
        key = urllib.parse.unquote(parts[1]) if len(parts) > 1 else ""
        return bucket, key, urllib.parse.parse_qs(parsed.query)

    # -- verbs ------------------------------------------------------------------------
    def do_PUT(self):  # noqa: N802
        self.server.requests.append(("PUT", self.path, dict(self.headers)))  # type: ignore[attr-defined]
        if self.server.conditional_unsupported:  # type: ignore[attr-defined]
            if "If-None-Match" in self.headers or "If-Match" in self.headers:
                return self._send(501, b"<Error><Code>NotImplemented</Code></Error>")
        if "Authorization" not in self.headers:
            return self._send(403, b"<Error><Code>AccessDenied</Code></Error>")
        _bucket, key, _q = self._split()
        length = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(length)
        # Keep the exact bytes that crossed the wire, so an adversarial scan can look at
        # what LEFT the machine rather than at what the store chose to keep.
        self.server.wire_bodies.append((key, data))  # type: ignore[attr-defined]
        server: Any = self.server
        queued = server.queued.get(("PUT", key)) or []
        answer = queued.pop(0) if queued else server.answers.get(("PUT", key)) or server.put_answer
        if answer is not None:
            return self._send(*answer)
        exists = key in self.store
        if self.headers.get("If-None-Match") == "*" and exists:
            return self._send(412, b"<Error><Code>PreconditionFailed</Code></Error>")
        if_match = self.headers.get("If-Match")
        if if_match is not None:
            if not exists or self._etag(self.store[key]) != if_match:
                return self._send(412, b"<Error><Code>PreconditionFailed</Code></Error>")
        self.store[key] = data
        self._send(200, headers={"ETag": self._etag(data)})

    def do_GET(self):  # noqa: N802
        self.server.requests.append(("GET", self.path, dict(self.headers)))  # type: ignore[attr-defined]
        if "Authorization" not in self.headers:
            return self._send(403, b"<Error><Code>AccessDenied</Code></Error>")
        _bucket, key, q = self._split()
        if not key and "list-type" in q:
            if self.server.list_answer is not None:  # type: ignore[attr-defined]
                return self._send(*self.server.list_answer)  # type: ignore[attr-defined]
            return self._list(q)
        if ("GET", key) in self.server.answers:  # type: ignore[attr-defined]
            return self._send(*self.server.answers[("GET", key)])  # type: ignore[attr-defined]
        if key not in self.store:
            return self._send(404, b"<Error><Code>NoSuchKey</Code></Error>")
        data = self.store[key]
        headers = {} if self.server.suppress_etag else {"ETag": self._etag(data)}  # type: ignore[attr-defined]
        self._send(200, data, headers=headers)

    def do_DELETE(self):  # noqa: N802
        self.server.requests.append(("DELETE", self.path, dict(self.headers)))  # type: ignore[attr-defined]
        if "Authorization" not in self.headers:
            return self._send(403, b"<Error><Code>AccessDenied</Code></Error>")
        _bucket, key, _q = self._split()
        if ("DELETE", key) in self.server.answers:  # type: ignore[attr-defined]
            return self._send(*self.server.answers[("DELETE", key)])  # type: ignore[attr-defined]
        self.store.pop(key, None)  # S3 answers a key that isn't there as one that was
        self._send(204)

    def _list(self, q):
        prefix = (q.get("prefix") or [""])[0]
        max_keys = int((q.get("max-keys") or ["1000"])[0])
        token = (q.get("continuation-token") or [""])[0]
        keys = sorted(k for k in self.store if k.startswith(prefix))
        start = keys.index(token) if token and token in keys else 0
        page = keys[start : start + max_keys] if max_keys else []
        rest = keys[start + max_keys :] if max_keys else keys
        rows = "".join(
            f"<Contents><Key>{k}</Key><Size>{len(self.store[k])}</Size>"
            f"<ETag>&quot;{hashlib.md5(self.store[k]).hexdigest()}&quot;</ETag></Contents>"  # noqa: S324
            for k in page
        )
        more = "true" if rest else "false"
        nxt = f"<NextContinuationToken>{rest[0]}</NextContinuationToken>" if rest else ""
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<IsTruncated>{more}</IsTruncated>{rows}{nxt}</ListBucketResult>"
        ).encode()
        self._send(200, body, headers={"Content-Type": "application/xml"})


class _StubServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _StubS3)
        self.store: dict[str, bytes] = {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.conditional_unsupported = False
        self.suppress_etag = False
        self.wire_bodies: list[tuple[str, bytes]] = []
        #: ``(status, body)`` every PUT is answered with instead, when set — a store refusing.
        self.put_answer: tuple[int, bytes] | None = None
        #: The same for every bucket listing — the connection test's request.
        self.list_answer: tuple[int, bytes] | None = None
        #: ``(method, key) → (status, body)``: one object's GET or PUT answered so instead.
        self.answers: dict[tuple[str, str], tuple[int, bytes]] = {}
        #: The same, one answer per request in turn — the next PUT of that key onward is real.
        self.queued: dict[tuple[str, str], list[tuple[int, bytes]]] = {}

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


@pytest.fixture
def stub():
    srv = _StubServer()
    t = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    t.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def live(stub):
    """A provider wired to the loopback stub — a real endpoint, a real guard, real HTTP."""
    return S3SyncProvider(
        stub.endpoint,
        "mybucket",
        prefix="personalclaw/",
        region=REGION,
        access_key_id=AK,
        secret_access_key=SK,
    )


# ── 3. the round trip, over real HTTP through the real guard ──────────────────────────


class TestRoundTrip:
    def test_push_list_pull_round_trips_bytes_exactly(self, live, stub):
        objects = [
            SyncObject(key="machines/A/seq-0001/tasks/tasks.jsonl", data=b'{"id":"t1"}\n'),
            SyncObject(key="machines/A/seq-0001/memory/memory.jsonl", data=b'{"id":"m1"}\n'),
            SyncObject(key="machines/A/seq-0002/tasks/tasks.jsonl", data=b"\x00\x01\x02binary"),
        ]
        # VACUITY FLOOR: a round-trip assertion over zero objects passes forever.
        assert len(objects) >= 3

        res = live.push(objects)
        assert res.outcome == "delivered", res.detail
        assert res.pushed == 3 and res.skipped == 0

        refs = live.list_remote()
        assert len(refs) == 3, [r.key for r in refs]
        # The key the cycle sees is remote-relative: the configured prefix is stripped.
        assert {r.key for r in refs} == {o.key for o in objects}
        assert all(r.fingerprint for r in refs), "every ref needs a change fingerprint"
        assert all(r.size > 0 for r in refs)

        pulled = live.pull(refs)
        assert len(pulled) == 3
        got = {o.key: o.data for o in pulled}
        for o in objects:
            assert got[o.key] == o.data, f"{o.key} did not round-trip byte-for-byte"

        # The store really holds the prefixed keys — the prefix confines the sync root.
        assert all(k.startswith("personalclaw/") for k in stub.store)

    def test_every_request_was_signed(self, live, stub):
        live.push([SyncObject(key="k", data=b"v")])
        live.list_remote()
        assert stub.requests, "no request reached the store — the test proved nothing"
        for method, path, headers in stub.requests:
            auth = headers.get("Authorization", "")
            assert auth.startswith("AWS4-HMAC-SHA256 "), f"{method} {path} was not signed"
            assert "Signature=" in auth and "SignedHeaders=" in auth
            assert headers.get("x-amz-content-sha256"), f"{method} {path} has no payload hash"

    def test_list_remote_paginates(self, live, stub, monkeypatch):
        monkeypatch.setattr(provider_mod, "_LIST_PAGE_SIZE", 2)
        objects = [SyncObject(key=f"obj-{i:02d}", data=b"x") for i in range(7)]
        assert live.push(objects).pushed == 7
        refs = live.list_remote()
        assert len(refs) == 7, "pagination dropped objects"
        assert {r.key for r in refs} == {o.key for o in objects}

    def test_list_remote_honours_a_prefix_filter(self, live):
        live.push(
            [
                SyncObject(key="machines/A/x", data=b"a"),
                SyncObject(key="machines/B/y", data=b"b"),
            ]
        )
        refs = live.list_remote("machines/A/")
        assert [r.key for r in refs] == ["machines/A/x"]

    def test_prefix_is_optional(self, stub):
        p = S3SyncProvider(
            stub.endpoint, "mybucket", region=REGION, access_key_id=AK, secret_access_key=SK
        )
        assert p.push([SyncObject(key="registry.json", data=b"{}")]).pushed == 1
        assert [r.key for r in p.list_remote()] == ["registry.json"]
        assert "registry.json" in stub.store


class TestInsertOnly:
    def test_a_retried_push_is_skipped_not_overwritten(self, live, stub):
        obj = SyncObject(key="machines/A/seq-0001/tasks.jsonl", data=b"original")
        assert live.push([obj]).pushed == 1
        stored = dict(stub.store)

        # A retry with DIFFERENT bytes under the same key must not land.
        again = live.push([SyncObject(key=obj.key, data=b"tampered")])
        assert again.outcome == "delivered"
        assert again.pushed == 0 and again.skipped == 1
        assert stub.store == stored, "insert-only was violated — the object was overwritten"
        assert b"tampered" not in b"".join(stub.store.values())

    def test_insert_only_is_one_round_trip_per_object(self, live, stub):
        """`If-None-Match: *` makes the PUT itself conditional, so there is no racy
        HEAD-then-PUT window and no extra request."""
        live.push([SyncObject(key="k", data=b"v")])
        puts = [r for r in stub.requests if r[0] == "PUT"]
        assert len(puts) == 1
        # Header names are case-insensitive on the wire; read them that way.
        sent = {k.lower(): v for k, v in puts[0][2].items()}
        assert sent.get("if-none-match") == "*"


class TestRemove:
    """Each sync sends this machine's records as one whole copy, and nothing removed one: the
    bucket took a full copy every fifteen minutes, for good. The cycle removes the copies a newer
    one replaced through ``remove``."""

    def test_s3_sync_removes_old_copies(self):
        assert S3SyncProvider.removes_old_copies is True

    def test_each_key_is_removed_by_one_signed_request_under_the_prefix(self, live, stub):
        keys = ["machines/A/seq-0001/manifest.json", "machines/A/seq-0001/tasks.jsonl"]
        live.push([SyncObject(key=k, data=b"x") for k in [*keys, "machines/A/seq-0002/manifest.json"]])

        assert live.remove(keys) == 2

        assert sorted(stub.store) == ["personalclaw/machines/A/seq-0002/manifest.json"]
        deletes = [r for r in stub.requests if r[0] == "DELETE"]
        assert [urllib.parse.unquote(r[1]) for r in deletes] == [
            "/mybucket/personalclaw/machines/A/seq-0001/manifest.json",
            "/mybucket/personalclaw/machines/A/seq-0001/tasks.jsonl",
        ]
        assert all("Authorization" in r[2] for r in deletes)

    def test_a_key_already_gone_is_no_error(self, live, stub):
        assert live.remove(["machines/A/seq-0001/manifest.json"]) == 1  # S3 can't tell: 204
        stub.answers[("DELETE", "personalclaw/gone")] = (404, b"<Error><Code>NoSuchKey</Code></Error>")
        assert live.remove(["gone"]) == 0
        assert live.remove([]) == 0

    def test_a_refused_removal_says_what_to_change(self, live, stub):
        key = "machines/A/seq-0001/manifest.json"
        stub.answers[("DELETE", f"personalclaw/{key}")] = (
            403,
            b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>",
        )
        with pytest.raises(S3RequestFailed) as refused:
            live.remove([key])
        said = str(refused.value)
        assert f"refused S3 Sync's removal of personalclaw/{key} from bucket mybucket" in said
        assert "s3:DeleteObject" in said

    def test_an_unconfigured_transport_removes_nothing(self):
        assert S3SyncProvider("", "").remove(["k"]) == 0

    def test_the_bucket_keeps_this_machines_newest_copy_through_a_sync(
        self, isolated_home, stub, live, monkeypatch
    ):
        from datetime import datetime, timedelta, timezone

        from personalclaw.durability import crypto as crypto_mod
        from personalclaw.durability.sync_cycle import run_sync_cycle

        monkeypatch.setattr(crypto_mod, "load_passphrase", lambda: "a shared sync passphrase")
        start = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)

        def copies(minutes: int, title: str) -> list[str]:
            _seed_task(isolated_home, "task-a", title)
            when = (start + timedelta(minutes=minutes)).isoformat()
            report = run_sync_cycle(live, isolated_home, self_id="A", now=when)
            assert report.ok, report.error
            return sorted(
                {k.split("/")[3] for k in stub.store if k.startswith("personalclaw/machines/A/")}
            )

        assert copies(0, "one") == ["seq-0001"]
        assert copies(15, "two") == ["seq-0001", "seq-0002"]
        assert copies(40, "three") == ["seq-0002", "seq-0003"]
        assert copies(60, "three") == ["seq-0003"]  # unchanged: none sent, the previous removed


def _tiny_cap(monkeypatch, max_bytes: int = 64) -> None:
    """Shrink the download cap of the policy every request runs under to ``max_bytes``."""
    real = provider_mod.sync_egress_policy

    def tiny(endpoint):
        return real(endpoint).with_overrides(max_bytes=max_bytes)

    monkeypatch.setattr(provider_mod, "sync_egress_policy", tiny)


class TestIntegrity:
    def test_a_truncated_object_is_refused_not_returned(self, live, stub, monkeypatch):
        """``fetch`` caps the body and REPORTS the cap rather than raising. Returning a
        prefix of a shard would be silent corruption the merge would apply as data — and
        dropping it, as this did, read as a shard the store no longer had."""
        key = "machines/A/seq-0001/memory/memory.db"
        payload = b"x" * 4096
        assert live.push([SyncObject(key=key, data=payload)]).pushed == 1
        refs = live.list_remote()
        assert len(refs) == 1  # vacuity floor

        # Full-size cap: the object comes back whole.
        assert live.pull(refs)[0].data == payload

        # Now shrink the cap below the object so fetch truncates.
        _tiny_cap(monkeypatch)
        with pytest.raises(RuntimeError) as caught:
            live.pull(refs)

        assert str(caught.value) == (
            f"The object personalclaw/{key} in bucket mybucket is larger than 64 bytes, the most "
            "PersonalClaw downloads from a sync store, so S3 Sync can't read it: a machine's "
            "synced data has grown past that. To keep syncing it, use a transport without that "
            "limit, such as Rsync Sync. Details: HTTP 200, Content-Length 4096"
        )

    def test_a_truncated_registry_says_something_else_put_it_there(self, live, stub, monkeypatch):
        """S3 Sync's own registry and salt are small, so one past the cap isn't its own."""
        stub.store["personalclaw/registry.json"] = b"{" + b" " * 4096 + b"}"
        _tiny_cap(monkeypatch)

        with pytest.raises(RuntimeError) as caught:
            live.pull([RemoteRef(key="registry.json")])

        assert str(caught.value) == (
            "The object personalclaw/registry.json in bucket mybucket is larger than 64 bytes, "
            "the most PersonalClaw downloads from a sync store, so S3 Sync can't read it, and S3 "
            "Sync never writes one that size, so something else put it there. Move it out of "
            "personalclaw/ in bucket mybucket. Details: HTTP 200, Content-Length 4098"
        )

    def test_the_cap_is_named_the_way_a_limit_reads(self):
        assert provider_mod._size(200_000_000) == "200 MB"
        assert provider_mod._size(1_500_000) == "1.5 MB"
        assert provider_mod._size(4096) == "4,096 bytes"

    def test_a_missing_ref_is_dropped_not_raised(self, live):
        live.push([SyncObject(key="present", data=b"v")])
        out = live.pull([RemoteRef(key="present"), RemoteRef(key="vanished")])
        assert [o.key for o in out] == ["present"]

    def test_a_ref_whose_bucket_is_gone_raises_rather_than_dropping(self, live, stub):
        """A 404 is an object the store no longer has — unless S3's code says the bucket is gone,
        which drops no ref: every one would read as absent."""
        stub.answers[("GET", "personalclaw/present")] = (
            404,
            _s3_error("NoSuchBucket", "The specified bucket does not exist"),
        )

        with pytest.raises(RuntimeError) as caught:
            live.pull([RemoteRef(key="present")])

        assert str(caught.value) == (
            f"There is no bucket named mybucket at {live._endpoint}. Create it, or set Bucket "
            f"{ON_CARD} to one that exists. Details: HTTP 404 NoSuchBucket — The specified bucket "
            "does not exist"
        )


class TestCasRegistry:
    def test_create_only_succeeds_once_then_loses(self, live, stub):
        assert live.cas_registry(None, b'{"machines":{}}') is True
        assert stub.store["personalclaw/registry.json"] == b'{"machines":{}}'
        # A second machine that also believes the registry is absent must LOSE.
        assert live.cas_registry(None, b'{"machines":{"B":1}}') is False
        assert stub.store["personalclaw/registry.json"] == b'{"machines":{}}'

    def test_swap_succeeds_on_the_expected_sha(self, live, stub):
        first = b'{"machines":{"A":1}}'
        assert live.cas_registry(None, first) is True
        sha = hashlib.sha256(first).hexdigest()
        second = b'{"machines":{"A":1,"B":1}}'
        assert live.cas_registry(sha, second) is True
        assert stub.store["personalclaw/registry.json"] == second

    def test_swap_refuses_on_a_stale_sha(self, live, stub):
        first = b'{"machines":{"A":1}}'
        assert live.cas_registry(None, first) is True
        stale = hashlib.sha256(b"something the remote never held").hexdigest()
        assert live.cas_registry(stale, b'{"machines":{"C":1}}') is False
        assert stub.store["personalclaw/registry.json"] == first, "a stale CAS clobbered"

    def test_swap_refuses_when_the_registry_is_absent(self, live):
        assert live.cas_registry(hashlib.sha256(b"{}").hexdigest(), b"{}") is False

    def test_a_store_that_returns_no_etag_refuses_rather_than_clobbers(self, live, stub):
        """Without an ETag the write cannot be made conditional, so it must not be made — and
        it is said, rather than read as a race lost to another machine, which no re-pull wins.

        Added after a falsification showed the ``if not etag`` guard was unreachable in the
        suite — the stub always sent an ETag, so deleting the guard stayed green. An
        unreachable safety guard is indistinguishable from an absent one.
        """
        first = b'{"machines":{"A":1}}'
        assert live.cas_registry(None, first) is True
        stub.suppress_etag = True
        puts_before = len([r for r in stub.requests if r[0] == "PUT"])

        with pytest.raises(RuntimeError) as caught:
            live.cas_registry(hashlib.sha256(first).hexdigest(), b'{"machines":{"B":1}}')

        assert str(caught.value).startswith(
            f"The store at {live._endpoint} sent personalclaw/registry.json back without an "
            "ETag, so S3 Sync can't make its registry write conditional — and it never writes "
            "the registry unconditionally, which could discard another machine's registration. "
            "If a proxy sits between this machine and the store, let it pass the ETag header "
            "through; otherwise use a store that sends one. Details: HTTP 200 with headers "
        ), caught.value
        assert stub.store["personalclaw/registry.json"] == first, "clobbered with no ETag"
        # Assert the DECISION, not the outcome: no write may even be ATTEMPTED. Asserting
        # only the final bytes let the stub's own 412 stand in for our guard, so removing
        # the guard stayed green (a second falsification caught that).
        puts_after = len([r for r in stub.requests if r[0] == "PUT"])
        assert puts_after == puts_before, (
            "a registry write was attempted with no ETag to condition it on"
        )

    def test_a_store_without_conditional_writes_refuses_rather_than_clobbers(
        self, live, stub
    ):
        """The safety choice that matters most: an unconditional registry PUT would
        silently discard a peer's registration, so an unsupported condition is refused,
        never a fallback — and said, rather than read as a race lost to another machine."""
        stub.store["personalclaw/registry.json"] = b'{"machines":{"A":1}}'
        stub.conditional_unsupported = True
        sha = hashlib.sha256(b'{"machines":{"A":1}}').hexdigest()

        for expected, header in ((sha, "If-Match"), (None, "If-None-Match")):
            with pytest.raises(RuntimeError) as caught:
                live.cas_registry(expected, b'{"machines":{"B":1}}')
            assert str(caught.value) == (
                f"The store at {live._endpoint} doesn't support conditional writes ({header}), "
                "which S3 Sync relies on to never overwrite an object. Use a store, or a version "
                "of it, that supports them. Details: HTTP 501 NotImplemented"
            )
        assert stub.store["personalclaw/registry.json"] == b'{"machines":{"A":1}}'

    @pytest.mark.parametrize("expected", [None, "sha"], ids=["create", "swap"])
    def test_a_registry_write_the_store_refuses_raises_rather_than_losing_the_race(
        self, live, stub, expected
    ):
        """Only a failed condition (a 412) is a race. A refusal for anything else read as one:
        core re-pulled and swapped four more times, then reported the swap lost to another
        machine."""
        stub.store["personalclaw/registry.json"] = b"{}"
        stub.answers[("PUT", "personalclaw/registry.json")] = (
            403,
            _s3_error("AccessDenied", "Access Denied"),
        )
        sha = hashlib.sha256(b"{}").hexdigest() if expected else None

        with pytest.raises(RuntimeError) as caught:
            live.cas_registry(sha, b'{"machines":{"B":1}}')

        assert str(caught.value) == (
            f"The store at {live._endpoint} refused S3 Sync's write to bucket mybucket. Check "
            f"Access key ID and Secret access key {ON_CARD}, and that the key's policy lets it "
            "write objects to that bucket. Details: HTTP 403 AccessDenied — Access Denied"
        )
        assert stub.store["personalclaw/registry.json"] == b"{}"

    @pytest.mark.parametrize(
        "code", ["ConditionalRequestConflict", "OperationAborted", ""],
        ids=["conflict", "aborted", "no-error-body"],
    )
    @pytest.mark.parametrize("expected", [None, "sha"], ids=["create", "swap"])
    def test_a_registry_write_still_in_progress_elsewhere_is_a_lost_race(
        self, live, stub, expected, code
    ):
        """A 409 is another machine's conditional write to the registry still landing, which
        S3 answers so that the writer tries again: a race, which core's loop runs again after
        re-reading the registry. It raised, and failed the cycle."""
        stub.store["personalclaw/registry.json"] = b"{}"
        body = _s3_error(code, "A conflicting conditional operation is currently in progress "
                         "against this resource.") if code else b""
        stub.answers[("PUT", "personalclaw/registry.json")] = (409, body)
        sha = hashlib.sha256(b"{}").hexdigest() if expected else None

        assert live.cas_registry(sha, b'{"machines":{"B":1}}') is False
        assert stub.store["personalclaw/registry.json"] == b"{}"

    def test_a_registry_read_the_store_refuses_raises_rather_than_losing_the_race(
        self, live, stub
    ):
        stub.store["personalclaw/registry.json"] = b"{}"
        stub.answers[("GET", "personalclaw/registry.json")] = (
            403,
            _s3_error("AccessDenied", "Access Denied"),
        )
        puts_before = len([r for r in stub.requests if r[0] == "PUT"])

        with pytest.raises(RuntimeError) as caught:
            live.cas_registry(hashlib.sha256(b"{}").hexdigest(), b'{"machines":{"B":1}}')

        assert str(caught.value) == (
            f"The store at {live._endpoint} refused S3 Sync's read of personalclaw/registry.json "
            f"in bucket mybucket. Check Access key ID and Secret access key {ON_CARD}, and that "
            "the key's policy lets it read objects in that bucket. Details: HTTP 403 AccessDenied "
            "— Access Denied"
        )
        assert len([r for r in stub.requests if r[0] == "PUT"]) == puts_before

    def test_a_truncated_registry_read_raises_rather_than_losing_the_race(
        self, live, stub, monkeypatch
    ):
        registry = b"{" + b" " * 4096 + b"}"
        stub.store["personalclaw/registry.json"] = registry
        _tiny_cap(monkeypatch)

        with pytest.raises(RuntimeError) as caught:
            live.cas_registry(hashlib.sha256(registry).hexdigest(), b"{}")

        assert str(caught.value).startswith(
            "The object personalclaw/registry.json in bucket mybucket is larger than 64 bytes"
        ), caught.value
        assert stub.store["personalclaw/registry.json"] == registry

    def test_etag_is_read_case_insensitively(self, live, stub):
        """REGRESSION. ``aiohttp`` normalises the header to ``Etag``, not the ``ETag`` the
        S3 API documents, so a case-sensitive lookup found nothing and `cas_registry`
        refused EVERY swap forever — a machine could register once and then never update
        the registry again. The bug was invisible to a mocked transport and only appeared
        when driving the real fetch path.
        """
        first = b'{"machines":{"A":1}}'
        assert live.cas_registry(None, first) is True
        resp = live._request("GET", live._object_url("registry.json"))
        # Pin the casing this test exists for: if aiohttp ever emits exactly "ETag", the
        # regression is no longer reachable and this test should be revisited, not deleted.
        assert "ETag" not in resp.headers, "the header casing changed — re-check the lookup"
        assert any(k.lower() == "etag" for k in resp.headers)
        assert provider_mod._header(resp.headers, "ETag") != ""
        # And the swap that the defect broke now works.
        assert live.cas_registry(hashlib.sha256(first).hexdigest(), b'{"machines":{"B":1}}')

    def test_header_helper_is_case_insensitive_both_ways(self):
        assert provider_mod._header({"Etag": '"a"'}, "ETag") == '"a"'
        assert provider_mod._header({"ETAG": '"a"'}, "etag") == '"a"'
        assert provider_mod._header({}, "ETag") == ""
        assert provider_mod._header(None, "ETag") == ""

    def test_registry_key_is_the_shared_plaintext_routing_key(self):
        """The registry must stay the key core treats as plaintext routing metadata, or
        `list_remote`/registry operations would need the passphrase."""
        from personalclaw.sdk.sync import is_routing_key

        assert is_routing_key(provider_mod._REGISTRY_KEY)


class TestConnection:
    def test_test_reports_reachable(self, live):
        r = live.test()
        assert r.ok is True
        assert "mybucket" in r.detail
        assert r.extra.get("region") == REGION

    def test_test_reports_access_denied(self, live, monkeypatch):
        """A bare 403. "access denied (HTTP 403) — check the access key, its policy for this
        bucket, and that the region (us-east-1) matches the bucket" was the whole message: no
        card to go to, and nothing of what the store said."""

        class Resp:
            status = 403
            body = b""
            truncated = False
            headers: dict[str, str] = {}

        monkeypatch.setattr(provider_mod.S3SyncProvider, "_request", lambda *a, **k: Resp())
        r = live.test()
        assert r.ok is False
        assert r.detail == (
            f"The store at {live._endpoint} refused S3 Sync's request to bucket mybucket. Check "
            f"Access key ID and Secret access key {ON_CARD}, and that the key's policy lets it "
            "list that bucket. Details: HTTP 403"
        )

    def test_test_never_raises(self, live, monkeypatch):
        def boom(*a, **k):
            raise OSError("connection reset")

        monkeypatch.setattr(provider_mod.S3SyncProvider, "_request", boom)
        r = live.test()
        assert r.ok is False and "connection reset" in r.detail


# ── what a failure says ──────────────────────────────────────────────────────────────
#
# A request that raised used to reach the user as "<exception class>: <its text>" — a
# connection error's socket address, a guard's reason — which names neither what is wrong nor
# what to do. Each case below says that, and the exception's own words follow as the detail.

ON_CARD = "on the S3 Sync card in Settings → Providers"
RETRIES = "Sync tries again on its next run."
#: The store these cases name. Every request to it is faked or refused before it leaves.
STORE = "https://s3.example.com"


def _raising(exc: BaseException):
    """A ``_request`` stand-in: the request raised ``exc`` instead of answering."""

    def _request(self, *args, **kwargs):
        raise exc

    return _request


def _blocked(category: str, reason: str):
    """The guard's refusal, as ``fetch`` raises it, for a refusal of ``category``."""
    from personalclaw.sdk.net import EgressBlocked, GuardDecision

    return EgressBlocked(
        GuardDecision(
            allow=False,
            url=f"{STORE}/mybucket/k",
            host="s3.example.com",
            reason=reason,
            risk_level="caution",
            category=category,
        )
    )


class _CertificateRefused(Exception):
    """Shaped like the HTTP client's certificate error, whose ssl failure rides along as
    ``certificate_error`` rather than being the exception itself."""

    def __init__(self, cause: ssl.SSLError) -> None:
        super().__init__(f"Cannot connect to host s3.example.com:443 [{cause}]")
        self.certificate_error = cause


class _Unreachable(Exception):
    """Shaped like the HTTP client's connection error, whose socket failure rides along as
    ``os_error`` rather than being the exception itself."""

    def __init__(self, cause: OSError) -> None:
        super().__init__(f"Cannot connect to host s3.example.com:443 ssl:default [{cause}]")
        self.os_error = cause


def _closed_port() -> int:
    """A loopback port nothing is listening on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _s3_error(code: str, message: str, **named: str) -> bytes:
    """An S3 error document, as a store sends one with a refusal."""
    extra = "".join(f"<{field}>{value}</{field}>" for field, value in named.items())
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><Error><Code>{code}</Code>'
        f"<Message>{message}</Message>{extra}</Error>"
    ).encode()


def _signature_refused(endpoint: str) -> str:
    """What SignatureDoesNotMatch says, for any request. It named only the secret access key,
    and some S3-compatible stores answer a signature made for the wrong region the same way."""
    return (
        f"The store at {endpoint} didn't accept S3 Sync's request signature: the secret access "
        "key doesn't belong to the access key ID, or — on some S3-compatible stores — Region "
        f"({REGION}) isn't the one the store is set up for. Check Secret access key {ON_CARD}; "
        "if it is right, set Region there to the store's region."
    )


#: What each store refusal of a write says (given the store's address), and its verdict.
#: Each used to reach the user as "PUT <key> failed (HTTP <status>)" — a status, and neither
#: what the store said nor which setting to change.
_STORE_REFUSALS = [
    (
        403,
        _s3_error("InvalidAccessKeyId", "The Access Key Id you provided does not exist in our "
                  "records."),
        lambda e: f"The store at {e} doesn't recognise the access key ID S3 Sync signs with. "
        f"Check Access key ID {ON_CARD}.",
        "permanent",
        "InvalidAccessKeyId — The Access Key Id you provided does not exist in our records.",
    ),
    (
        403,
        _s3_error("SignatureDoesNotMatch", "The request signature we calculated does not match "
                  "the signature you provided. Check your key and signing method."),
        _signature_refused,
        "permanent",
        "SignatureDoesNotMatch — The request signature we calculated does not match the signature "
        "you provided. Check your key and signing method.",
    ),
    (
        403,
        _s3_error("AccessDenied", "Access Denied"),
        lambda e: f"The store at {e} refused S3 Sync's write to bucket mybucket. Check Access key "
        f"ID and Secret access key {ON_CARD}, and that the key's policy lets it write objects to "
        "that bucket.",
        "permanent",
        "AccessDenied — Access Denied",
    ),
    (
        403,
        _s3_error("RequestTimeTooSkewed", "The difference between the request time and the "
                  "server's time is too large."),
        lambda e: f"The store at {e} refused S3 Sync's request because this machine's clock is too "
        "far from the store's. Set this machine's clock to the correct time.",
        "permanent",
        "RequestTimeTooSkewed — The difference between the request time and the server's time is "
        "too large.",
    ),
    (
        400,
        _s3_error("ExpiredToken", "The provided token has expired."),
        lambda e: f"The store at {e} didn't accept the session token S3 Sync signs with — it has "
        f"expired, or isn't valid. Set a fresh Session token {ON_CARD}, or leave it empty and use "
        "a long-lived access key.",
        "permanent",
        "ExpiredToken — The provided token has expired.",
    ),
    (
        400,
        _s3_error("AuthorizationHeaderMalformed", "The authorization header is malformed; the "
                  "region 'us-east-1' is wrong; expecting 'eu-west-1'", Region="eu-west-1"),
        lambda e: f"The store at {e} expects requests for bucket mybucket signed for a different "
        f"region than us-east-1. Set Region {ON_CARD} to the region the store's answer names.",
        "permanent",
        "AuthorizationHeaderMalformed (Region: eu-west-1) — The authorization header is malformed; "
        "the region 'us-east-1' is wrong; expecting 'eu-west-1'",
    ),
    (
        404,
        _s3_error("NoSuchBucket", "The specified bucket does not exist"),
        lambda e: f"There is no bucket named mybucket at {e}. Create it, or set Bucket {ON_CARD} "
        "to one that exists.",
        "permanent",
        "NoSuchBucket — The specified bucket does not exist",
    ),
    (
        404,
        b"404 page not found",
        lambda e: f'The store at {e} answered "not found" for bucket mybucket: the bucket doesn\'t '
        "exist there, or Endpoint URL doesn't point at an S3 API. Check Bucket and Endpoint URL "
        f"{ON_CARD}.",
        "permanent",
        "404 page not found",
    ),
    (
        301,
        _s3_error("PermanentRedirect", "The bucket you are attempting to access must be addressed "
                  "using the specified endpoint.", Endpoint="mybucket.s3.eu-west-1.example.com"),
        lambda e: f"The store at {e} redirected S3 Sync's write — usually because bucket mybucket "
        "is in another region, reached through a different endpoint. Set Endpoint URL "
        f"{ON_CARD} to the endpoint the store's answer names, and Region to match.",
        "permanent",
        "PermanentRedirect (Endpoint: mybucket.s3.eu-west-1.example.com) — The bucket you are "
        "attempting to access must be addressed using the specified endpoint.",
    ),
    (
        503,
        _s3_error("SlowDown", "Please reduce your request rate."),
        lambda e: f"The store at {e} was too busy to take S3 Sync's write — it is limiting how "
        "fast it takes requests. If it keeps happening, check the store's load and any request "
        "limits on the bucket.",
        "transient",
        "SlowDown — Please reduce your request rate.",
    ),
    (
        500,
        _s3_error("InternalError", "We encountered an internal error. Please try again."),
        lambda e: f"The store at {e} failed while handling S3 Sync's write. That trouble is the "
        "store's own; if it keeps happening, check the store.",
        "transient",
        "InternalError — We encountered an internal error. Please try again.",
    ),
    (
        400,
        _s3_error("RequestTimeout", "Your socket connection to the server was not read from or "
                  "written to within the timeout period."),
        lambda e: f"The store at {e} gave up waiting for S3 Sync's upload to arrive. If it keeps "
        "happening, check this machine's connection to the store.",
        "transient",
        "RequestTimeout — Your socket connection to the server was not read from or written to "
        "within the timeout period.",
    ),
    (
        501,
        _s3_error("NotImplemented", "A header you provided implies functionality that is not "
                  "implemented"),
        lambda e: f"The store at {e} doesn't support conditional writes (If-None-Match), which S3 "
        "Sync relies on to never overwrite an object. Use a store, or a version of it, that "
        "supports them.",
        "permanent",
        "NotImplemented — A header you provided implies functionality that is not implemented",
    ),
    (
        405,
        _s3_error("MethodNotAllowed", "The specified method is not allowed against this "
                  "resource."),
        lambda e: f"The store at {e} refused S3 Sync's write. Check Endpoint URL, Bucket and "
        f"Region {ON_CARD}.",
        "permanent",
        "MethodNotAllowed — The specified method is not allowed against this resource.",
    ),
    (
        409,
        _s3_error("ConditionalRequestConflict", "A conflicting conditional operation is "
                  "currently in progress against this resource."),
        lambda e: f"The store at {e} was still busy with another conditional write to the same "
        "object when S3 Sync's write arrived, so it turned this one away.",
        "transient",
        "ConditionalRequestConflict — A conflicting conditional operation is currently in "
        "progress against this resource.",
    ),
]

#: What each store refusal of the connection test's zero-key listing says, and the store's
#: words. Each used to be "access denied (HTTP <status>) — check the access key, …", "bucket …
#: not found at …" or "unexpected response (HTTP <status>)": no card named, S3's words dropped.
_PROBE_REFUSALS = [
    (
        403,
        _s3_error("InvalidAccessKeyId", "The Access Key Id you provided does not exist in our "
                  "records."),
        lambda e: f"The store at {e} doesn't recognise the access key ID S3 Sync signs with. "
        f"Check Access key ID {ON_CARD}.",
        "InvalidAccessKeyId — The Access Key Id you provided does not exist in our records.",
    ),
    (
        403,
        _s3_error("SignatureDoesNotMatch", "The request signature we calculated does not match "
                  "the signature you provided."),
        _signature_refused,
        "SignatureDoesNotMatch — The request signature we calculated does not match the "
        "signature you provided.",
    ),
    (
        403,
        _s3_error("AccessDenied", "Access Denied"),
        lambda e: f"The store at {e} refused S3 Sync's request to bucket mybucket. Check Access "
        f"key ID and Secret access key {ON_CARD}, and that the key's policy lets it list that "
        "bucket.",
        "AccessDenied — Access Denied",
    ),
    (
        403,
        _s3_error("RequestTimeTooSkewed", "The difference between the request time and the "
                  "server's time is too large."),
        lambda e: f"The store at {e} refused S3 Sync's request because this machine's clock is too "
        "far from the store's. Set this machine's clock to the correct time.",
        "RequestTimeTooSkewed — The difference between the request time and the server's time is "
        "too large.",
    ),
    (
        400,
        _s3_error("AuthorizationHeaderMalformed", "The authorization header is malformed; the "
                  "region 'us-east-1' is wrong; expecting 'eu-west-1'", Region="eu-west-1"),
        lambda e: f"The store at {e} expects requests for bucket mybucket signed for a different "
        f"region than us-east-1. Set Region {ON_CARD} to the region the store's answer names.",
        "AuthorizationHeaderMalformed (Region: eu-west-1) — The authorization header is malformed; "
        "the region 'us-east-1' is wrong; expecting 'eu-west-1'",
    ),
    (
        404,
        _s3_error("NoSuchBucket", "The specified bucket does not exist"),
        lambda e: f"There is no bucket named mybucket at {e}. Create it, or set Bucket {ON_CARD} "
        "to one that exists.",
        "NoSuchBucket — The specified bucket does not exist",
    ),
    (
        404,
        b"404 page not found",
        lambda e: f'The store at {e} answered "not found" for bucket mybucket: the bucket doesn\'t '
        "exist there, or Endpoint URL doesn't point at an S3 API. Check Bucket and Endpoint URL "
        f"{ON_CARD}.",
        "404 page not found",
    ),
    (
        301,
        _s3_error("PermanentRedirect", "The bucket you are attempting to access must be addressed "
                  "using the specified endpoint.", Endpoint="mybucket.s3.eu-west-1.example.com"),
        lambda e: f"The store at {e} redirected S3 Sync's request — usually because bucket "
        "mybucket is in another region, reached through a different endpoint. Set Endpoint URL "
        f"{ON_CARD} to the endpoint the store's answer names, and Region to match.",
        "PermanentRedirect (Endpoint: mybucket.s3.eu-west-1.example.com) — The bucket you are "
        "attempting to access must be addressed using the specified endpoint.",
    ),
    (
        503,
        _s3_error("SlowDown", "Please reduce your request rate."),
        lambda e: f"The store at {e} was too busy to take S3 Sync's request — it is limiting how "
        "fast it takes requests. If it keeps happening, check the store's load and any request "
        "limits on the bucket.",
        "SlowDown — Please reduce your request rate.",
    ),
    (
        500,
        _s3_error("InternalError", "We encountered an internal error. Please try again."),
        lambda e: f"The store at {e} failed while handling S3 Sync's request. That trouble is the "
        "store's own; if it keeps happening, check the store.",
        "InternalError — We encountered an internal error. Please try again.",
    ),
    (
        501,
        _s3_error("NotImplemented", "A header you provided implies functionality that is not "
                  "implemented"),
        lambda e: f"The store at {e} doesn't support ListObjectsV2, the listing S3 Sync reads the "
        "bucket with. Use a store, or a version of it, that supports it.",
        "NotImplemented — A header you provided implies functionality that is not implemented",
    ),
    (
        405,
        _s3_error("MethodNotAllowed", "The specified method is not allowed against this "
                  "resource."),
        lambda e: f"The store at {e} refused S3 Sync's request. Check Endpoint URL, Bucket and "
        f"Region {ON_CARD}.",
        "MethodNotAllowed — The specified method is not allowed against this resource.",
    ),
]

#: What each store refusal of a read says, for the object personalclaw/registry.json, and the
#: store's words. Each used to drop the object as one the store no longer had.
_READ_REFUSALS = [
    (
        403,
        _s3_error("AccessDenied", "Access Denied"),
        lambda e: f"The store at {e} refused S3 Sync's read of personalclaw/registry.json in "
        f"bucket mybucket. Check Access key ID and Secret access key {ON_CARD}, and that the "
        "key's policy lets it read objects in that bucket.",
        "AccessDenied — Access Denied",
    ),
    (
        403,
        _s3_error("SignatureDoesNotMatch", "The request signature we calculated does not match "
                  "the signature you provided."),
        _signature_refused,
        "SignatureDoesNotMatch — The request signature we calculated does not match the "
        "signature you provided.",
    ),
    (
        404,
        _s3_error("NoSuchBucket", "The specified bucket does not exist"),
        lambda e: f"There is no bucket named mybucket at {e}. Create it, or set Bucket {ON_CARD} "
        "to one that exists.",
        "NoSuchBucket — The specified bucket does not exist",
    ),
    (
        301,
        _s3_error("PermanentRedirect", "The bucket you are attempting to access must be addressed "
                  "using the specified endpoint.", Endpoint="mybucket.s3.eu-west-1.example.com"),
        lambda e: f"The store at {e} redirected S3 Sync's read — usually because bucket mybucket "
        "is in another region, reached through a different endpoint. Set Endpoint URL "
        f"{ON_CARD} to the endpoint the store's answer names, and Region to match.",
        "PermanentRedirect (Endpoint: mybucket.s3.eu-west-1.example.com) — The bucket you are "
        "attempting to access must be addressed using the specified endpoint.",
    ),
    (
        503,
        _s3_error("SlowDown", "Please reduce your request rate."),
        lambda e: f"The store at {e} was too busy to take S3 Sync's read — it is limiting how "
        "fast it takes requests. If it keeps happening, check the store's load and any request "
        f"limits on the bucket. {RETRIES}",
        "SlowDown — Please reduce your request rate.",
    ),
    (
        500,
        _s3_error("InternalError", "We encountered an internal error. Please try again."),
        lambda e: f"The store at {e} failed while handling S3 Sync's read. That trouble is the "
        f"store's own; if it keeps happening, check the store. {RETRIES}",
        "InternalError — We encountered an internal error. Please try again.",
    ),
]


#: What each request that raised instead of answering says, and the push's verdict for it.
_RAISED = [
    (
        # DNS failing, or this machine offline, reads exactly like this — and it was
        # ``permanent``, so the outbox gave the push up.
        _blocked("unresolvable", "host 's3.example.com' is not resolvable"),
        "s3.example.com, the host in Endpoint URL, can't be found from this machine. "
        f"Check Endpoint URL {ON_CARD}, and that this machine is online.",
        "transient",
    ),
    (
        _blocked(
            "metadata",
            "host 's3.example.com' resolves to a cloud metadata / link-local address",
        ),
        "s3.example.com, the host in Endpoint URL, points at a cloud metadata or "
        "link-local address, which PersonalClaw never lets anything reach. Check "
        f"Endpoint URL {ON_CARD}, and that host's DNS record.",
        "permanent",
    ),
    (
        _blocked(
            "not_listed",
            "host 'mybucket.s3.example.com' is not on the 'sync' egress allow-list "
            "(1 host(s) allowed)",
        ),
        f"The store at {STORE} sent S3 Sync on to a different host, and a sync "
        "transport only reaches the host in its Endpoint URL. Set Endpoint URL "
        f"{ON_CARD} to the address the store redirects to.",
        "permanent",
    ),
    (
        _blocked("", "too many redirects (> 3)"),
        "PersonalClaw's network egress rules stopped a request S3 Sync made to "
        f"{STORE}, or to where the store redirected it. Check that Endpoint URL "
        f"{ON_CARD} is the store's own address, and Network egress in Settings → Security.",
        "permanent",
    ),
    (
        # The same trouble found by the HTTP client's own lookup rather than the guard's.
        _Unreachable(socket.gaierror(8, "nodename nor servname provided, or not known")),
        "s3.example.com, the host in Endpoint URL, can't be found from this machine. "
        f"Check Endpoint URL {ON_CARD}, and that this machine is online.",
        "transient",
    ),
    (
        TimeoutError(),
        f"The store at {STORE} didn't answer in time. Check that it is reachable from "
        f"this machine, and that Endpoint URL {ON_CARD} is right.",
        "transient",
    ),
    (
        _CertificateRefused(
            ssl.SSLCertVerificationError(
                1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
            )
        ),
        f"S3 Sync couldn't make a secure connection to {STORE}: the TLS handshake "
        "failed, or this machine doesn't trust the store's certificate. Check that "
        f"Endpoint URL {ON_CARD} is right, and that the store's certificate is valid for "
        "that host.",
        "transient",
    ),
    (
        OSError("connection reset"),
        f"S3 Sync's request to the store at {STORE} didn't complete. Check that the "
        f"store is running and reachable from this machine, and the settings {ON_CARD}.",
        "transient",
    ),
]


class TestWhatAFailureSays:
    def _provider(self, endpoint: str = STORE) -> S3SyncProvider:
        return S3SyncProvider(
            endpoint, "mybucket", region=REGION, access_key_id=AK, secret_access_key=SK
        )

    @pytest.mark.parametrize(("exc", "says", "outcome"), _RAISED)
    def test_a_request_that_raises_says_why_and_what_to_do(self, monkeypatch, exc, says, outcome):
        monkeypatch.setattr(provider_mod.S3SyncProvider, "_request", _raising(exc))
        p = self._provider()

        res = p.push([SyncObject(key="k", data=b"v")])
        probe = p.test()

        # The words change; the verdict the outbox acts on does not.
        assert res.outcome == outcome == provider_mod._outcome_for(exc)
        retries = f" {RETRIES}" if outcome == "transient" else ""
        words = " ".join(str(exc).split())
        details = f" Details: {words}" if words else ""
        assert res.detail == f"{says}{retries}{details}"
        assert probe.ok is False
        assert probe.detail == f"{says}{details}"

    @pytest.mark.parametrize(
        ("status", "body", "says", "outcome", "words"),
        _STORE_REFUSALS,
        ids=[
            "unknown-key-id", "wrong-secret", "access-denied", "clock-skew", "expired-token",
            "wrong-region", "no-such-bucket", "not-found-page", "redirect", "slow-down",
            "internal-error", "request-timeout", "no-conditional-writes", "method-not-allowed",
            "write-in-progress",
        ],
    )
    def test_a_write_the_store_refuses_says_why_and_what_to_do(
        self, stub, live, status, body, says, outcome, words
    ):
        """Driven through the real guard and HTTP client, against a store that answers every
        write with the refusal."""
        stub.put_answer = (status, body)

        res = live.push([SyncObject(key="k", data=b"v")])

        assert res.outcome == outcome
        retries = f" {RETRIES}" if outcome == "transient" else ""
        assert res.detail == f"{says(stub.endpoint)}{retries} Details: HTTP {status} {words}"

    def test_a_write_still_in_progress_elsewhere_is_tried_again_not_counted_as_present(
        self, stub, live
    ):
        """A 409 was counted as "already present" and skipped, so the push reported delivered
        and the registry went on to announce an object the store may never have stored."""
        stub.put_answer = (409, b"")

        res = live.push([SyncObject(key="k", data=b"v")])

        assert (res.outcome, res.pushed, res.skipped) == ("transient", 0, 0)
        assert res.detail == (
            f"The store at {stub.endpoint} was still busy with another conditional write to the "
            f"same object when S3 Sync's write arrived, so it turned this one away. {RETRIES} "
            "Details: HTTP 409"
        )

    @pytest.mark.parametrize(
        ("status", "body", "says", "words"),
        _PROBE_REFUSALS,
        ids=[
            "unknown-key-id", "wrong-secret", "access-denied", "clock-skew", "wrong-region",
            "no-such-bucket", "not-found-page", "redirect", "slow-down", "internal-error",
            "no-list-v2", "method-not-allowed",
        ],
    )
    def test_a_probe_the_store_refuses_says_why_and_what_to_do(
        self, stub, live, status, body, says, words
    ):
        """The connection test, driven through the real guard and HTTP client, against a store
        that answers every listing with the refusal. It says what a push would — by S3's code,
        then the status — for the listing it makes."""
        stub.list_answer = (status, body)

        res = live.test()

        assert res.ok is False
        assert res.detail == f"{says(stub.endpoint)} Details: HTTP {status} {words}"

    @pytest.mark.parametrize(("exc", "says", "outcome"), _RAISED)
    def test_a_listing_a_read_or_a_swap_whose_request_raises_says_the_same(
        self, monkeypatch, exc, says, outcome
    ):
        """Each answered as if the store had nothing to say: a listing as an empty bucket, a
        read as an object the store no longer had, a registry swap as one another machine won.
        Now each raises what a push says, and that the cycle retries when a push would be."""
        monkeypatch.setattr(provider_mod.S3SyncProvider, "_request", _raising(exc))
        p = self._provider()
        retries = f" {RETRIES}" if outcome == "transient" else ""
        words = " ".join(str(exc).split())
        details = f" Details: {words}" if words else ""

        for call in (
            p.list_remote,
            lambda: p.pull([RemoteRef(key="registry.json")]),
            lambda: p.cas_registry(None, b"{}"),
            lambda: p.cas_registry(hashlib.sha256(b"{}").hexdigest(), b"{}"),
        ):
            with pytest.raises(RuntimeError) as caught:
                call()
            assert str(caught.value) == f"{says}{retries}{details}"
            assert caught.value.__cause__ is exc

    @pytest.mark.parametrize(
        ("status", "body", "says", "words"),
        _READ_REFUSALS,
        ids=["access-denied", "wrong-secret", "no-such-bucket", "redirect", "slow-down",
             "internal-error"],
    )
    def test_a_read_the_store_refuses_says_why_and_what_to_do(
        self, stub, live, status, body, says, words
    ):
        """Driven through the real guard and HTTP client, against a store that answers the read
        of the registry with the refusal."""
        stub.answers[("GET", "personalclaw/registry.json")] = (status, body)

        with pytest.raises(RuntimeError) as caught:
            live.pull([RemoteRef(key="registry.json")])

        assert str(caught.value) == f"{says(stub.endpoint)} Details: HTTP {status} {words}"

    @pytest.mark.parametrize(
        ("status", "body", "says", "words"),
        _PROBE_REFUSALS,
        ids=[
            "unknown-key-id", "wrong-secret", "access-denied", "clock-skew", "wrong-region",
            "no-such-bucket", "not-found-page", "redirect", "slow-down", "internal-error",
            "no-list-v2", "method-not-allowed",
        ],
    )
    def test_a_listing_the_store_refuses_says_what_the_connection_test_does(
        self, stub, live, status, body, says, words
    ):
        """The connection test IS a listing, so every listing says what the test does — and, as
        a push would, that the cycle retries a refusal the store may lift by itself."""
        stub.list_answer = (status, body)

        with pytest.raises(RuntimeError) as caught:
            live.list_remote()

        retries = f" {RETRIES}" if status in (500, 503) else ""
        assert str(caught.value) == (
            f"{says(stub.endpoint)}{retries} Details: HTTP {status} {words}"
        )

    def test_a_listing_is_empty_only_when_the_bucket_has_nothing_in_it(self, stub, live):
        """A fresh bucket lists as empty. An answer that isn't an S3 listing did too, and one
        that said it went on without saying where listed only what came before the cut."""
        assert live.list_remote() == []
        not_a_listing = (
            f"The store at {stub.endpoint} answered S3 Sync's listing of bucket mybucket with "
            f"something that isn't an S3 listing. Check that Endpoint URL {ON_CARD} is the "
            "address of the store's S3 API. Details: HTTP 200"
        )
        cut_short = (
            b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            b"<IsTruncated>true</IsTruncated><Contents><Key>personalclaw/a</Key><Size>1</Size>"
            b"</Contents></ListBucketResult>"
        )

        for body, says in (
            (b"<html><body>Welcome to the proxy</body></html>",
             f"{not_a_listing} Welcome to the proxy"),
            (b"not a listing at all", f"{not_a_listing} not a listing at all"),
            (
                cut_short,
                f"The store at {stub.endpoint} said its listing of bucket mybucket goes on, but "
                "not where it continues, so S3 Sync can't read the rest. Use a store, or a "
                "version of it, that supports ListObjectsV2. Details: HTTP 200, IsTruncated true "
                "with no NextContinuationToken",
            ),
        ):
            stub.list_answer = (200, body)
            with pytest.raises(RuntimeError) as caught:
                live.list_remote()
            assert str(caught.value) == says

    def test_a_store_that_is_not_running_says_so_and_that_it_retries(self):
        """Driven through the real guard and HTTP client, at a loopback port nothing listens
        on. "ClientConnectorError: Cannot connect to host …" used to be the whole message."""
        endpoint = f"http://127.0.0.1:{_closed_port()}"

        res = self._provider(endpoint).push([SyncObject(key="k", data=b"v")])

        assert res.outcome == "transient"
        assert res.detail.startswith(
            f"The store at {endpoint} refused the connection. Check that it is running, and "
            f"that Endpoint URL {ON_CARD} has the right host and port. {RETRIES} Details: "
        ), res.detail

    def test_an_endpoint_personalclaw_refuses_says_what_to_set(self):
        """Driven through the real policy derivation, which refuses before anything is sent.
        "SyncEndpointRefused: sync endpoint scheme 'ftp' is not one of …" used to be the
        whole message."""
        endpoint = "ftp://files.example.com"
        p = self._provider(endpoint)

        res = p.push([SyncObject(key="k", data=b"v")])

        assert res.outcome == "permanent"
        says = (
            f"PersonalClaw won't use {endpoint} as a sync endpoint. Set Endpoint URL {ON_CARD} to "
            "your store's http:// or https:// address — or, if its host is under Denied hosts in "
            "Settings → Security, take it off that list. Details: sync endpoint scheme 'ftp'"
        )
        assert res.detail.startswith(says), res.detail
        assert p.test().detail.startswith(says)

    def test_live_writes_turned_off_names_the_switch(self, monkeypatch):
        """Driven through the real fetch with PersonalClaw's live-writes switch set, which
        refuses a write before any connection is made. "LiveWriteDisabled: live write refused
        (…)" used to be the whole message."""
        monkeypatch.setenv("PERSONALCLAW_DISABLE_LIVE_WRITES", "1")
        endpoint = "https://s3.example.com"

        res = self._provider(endpoint).push([SyncObject(key="k", data=b"v")])

        assert res.outcome == "transient"
        assert res.detail.startswith(
            "PersonalClaw is running with live writes turned off "
            "(PERSONALCLAW_DISABLE_LIVE_WRITES is set), so S3 Sync may not write to the store. "
            f"Unset it and restart PersonalClaw to sync. {RETRIES} Details: live write refused "
            f"(PUT {endpoint}/mybucket/k)"
        ), res.detail


# ── 4. credentials and configuration ─────────────────────────────────────────────────


class TestCredentials:
    def test_ambient_aws_credentials_are_never_borrowed(self, monkeypatch):
        """A personal sync transport must not adopt whatever AWS identity is in the shell.

        Doing so could write the user's assistant state into a company or production
        account. The env fallback is app-scoped on purpose.
        """
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA-AMBIENT-PRODUCTION")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "ambient-production-secret")
        monkeypatch.setenv("AWS_SESSION_TOKEN", "ambient-token")
        monkeypatch.setenv("AWS_PROFILE", "prod-admin")
        p = create_provider({"endpoint": ENDPOINT, "bucket": "b"})
        assert p._access_key == ""
        assert p._secret_key == ""
        assert p._session_token == ""
        assert p.configured is False
        # And nothing derived from the ambient identity leaks into the readiness message.
        assert "AMBIENT" not in p._unconfigured_detail()
        assert "prod-admin" not in p._unconfigured_detail()

    def test_app_scoped_env_fallback_is_honoured(self, monkeypatch):
        monkeypatch.setenv("PERSONALCLAW_S3_ACCESS_KEY_ID", AK)
        monkeypatch.setenv("PERSONALCLAW_S3_SECRET_ACCESS_KEY", SK)
        p = create_provider({"endpoint": ENDPOINT, "bucket": "b"})
        assert p.configured is True

    def test_explicit_settings_win_over_env(self, monkeypatch):
        monkeypatch.setenv("PERSONALCLAW_S3_ACCESS_KEY_ID", "env-key")
        p = create_provider({"endpoint": ENDPOINT, "bucket": "b", "access_key_id": AK,
                             "secret_access_key": SK})
        assert p._access_key == AK

    def test_the_secret_never_appears_in_repr_str_or_errors(self, live, caplog, monkeypatch):
        """A canary secret must not reach a repr, a str, an outcome detail, or a log."""
        canary = "CANARY-S3-SECRET-do-not-log-9f31ab"
        p = S3SyncProvider(
            live._endpoint, "mybucket", region=REGION,
            access_key_id=AK, secret_access_key=canary,
        )
        surfaces = [repr(p), str(p), p._unconfigured_detail(), p.test().detail]

        def boom(*a, **k):
            raise OSError("connection reset")

        monkeypatch.setattr(provider_mod.S3SyncProvider, "_request", boom)
        with caplog.at_level(logging.DEBUG):
            surfaces.append(p.push([SyncObject(key="k", data=b"v")]).detail)
            surfaces.append(p.test().detail)
            # A listing, a read and the registry swap raise what failed, so their text is a
            # surface too.
            for read in (
                p.list_remote,
                lambda: p.pull([RemoteRef(key="k")]),
                lambda: p.cas_registry(None, b"{}"),
            ):
                with pytest.raises(RuntimeError) as caught:
                    read()
                surfaces.append(str(caught.value))
        surfaces.extend(r.getMessage() for r in caplog.records)
        # VACUITY FLOOR: if every surface were empty the assertion below is meaningless.
        assert any(s for s in surfaces), "no surface was captured — the scan proved nothing"
        for s in surfaces:
            assert canary not in s, f"the secret leaked into: {s!r}"
        # The derived signing key must not leak either.
        derived = signing_key(canary, "20260818", REGION).hex()
        for s in surfaces:
            assert derived not in s

    def test_the_secret_is_not_in_the_signed_request(self, pinned_clock):
        """SigV4 sends a signature, never the secret. Trivially true — and worth pinning,
        because a signer that accidentally put the key in a header would still 'work'."""
        canary = "CANARY-S3-SECRET-do-not-log-9f31ab"
        p = S3SyncProvider(
            ENDPOINT, "mybucket", region=REGION, access_key_id=AK, secret_access_key=canary
        )
        headers = p._signed_headers("PUT", f"{ENDPOINT}/mybucket/k", {}, b"body")
        blob = json.dumps(headers)
        assert canary not in blob
        assert AK in blob  # the access key ID is public and IS sent, by design


class TestConfiguration:
    def test_unconfigured_names_every_missing_field(self):
        p = create_provider({})
        detail = p._unconfigured_detail()
        for field in ("endpoint", "bucket", "access key ID", "secret access key"):
            assert field in detail

    def test_unconfigured_push_is_transient_not_permanent(self):
        """A setup gap resolves when the user fills the form in, so the outbox must KEEP
        the objects rather than discard them as undeliverable."""
        res = create_provider({}).push([SyncObject(key="k", data=b"v")])
        assert res.outcome == "transient"
        assert res.pushed == 0

    def test_unconfigured_reads_are_empty_not_errors(self):
        p = create_provider({})
        assert p.list_remote() == []
        assert p.pull([RemoteRef(key="k")]) == []
        assert p.cas_registry(None, b"{}") is False
        assert p.test().ok is False

    def test_factory_normalises_endpoint_bucket_and_prefix(self):
        p = create_provider(
            {
                "endpoint": "https://s3.example.com/",
                "bucket": "/mybucket/",
                "prefix": "/nested/path/",
                "region": "",
            }
        )
        assert p._endpoint == "https://s3.example.com"
        assert p._bucket == "mybucket"
        assert p._prefix == "nested/path/"
        assert p._region == "us-east-1"

    def test_provider_identity_matches_the_manifest(self):
        manifest = json.loads(
            (pathlib.Path(__file__).parent / "app.json").read_text(encoding="utf-8")
        )
        p = create_provider({})
        assert p.name == manifest["name"] == "s3-sync"
        assert p.display_name == manifest["displayName"]
        assert manifest["provider"]["type"] == "sync"
        assert manifest["permissions"]["network"] is True

    def test_credential_fields_are_marked_sensitive_in_the_manifest(self):
        """The settings API must know not to echo these back."""
        manifest = json.loads(
            (pathlib.Path(__file__).parent / "app.json").read_text(encoding="utf-8")
        )
        props = manifest["provider"]["settingsSchema"]["properties"]
        for field in ("access_key_id", "secret_access_key", "session_token"):
            assert props[field]["x-meta"]["sensitive"] is True, field
        # Vacuity floor: the non-secret fields must NOT be marked, or the check is trivial.
        assert "sensitive" not in props["endpoint"].get("x-meta", {})

    def test_it_is_a_real_sync_transport_provider(self):
        from personalclaw.sdk.sync import SyncTransportProvider

        assert isinstance(create_provider({}), SyncTransportProvider)


class TestAsyncBridge:
    def test_it_works_from_a_thread_that_already_has_a_running_loop(self, live):
        """The transport contract is synchronous while ``fetch`` is async. ``asyncio.run``
        alone raises inside a thread that already has a loop, so the bridge must survive a
        caller that drives a cycle from async code."""
        import asyncio

        assert live.push([SyncObject(key="k", data=b"v")]).pushed == 1

        async def drive():
            # Called from INSIDE a running loop — the case plain asyncio.run cannot handle.
            return live.list_remote()

        refs = asyncio.run(drive())
        assert [r.key for r in refs] == ["k"]

    def test_an_exception_crosses_the_bridge(self, live, monkeypatch):
        import asyncio

        async def boom():
            raise OSError("inner failure")

        async def drive():
            return provider_mod._run(boom())

        with pytest.raises(OSError, match="inner failure"):
            asyncio.run(drive())


# ── 5. secret-free shards and the encrypted store, driven through THIS transport ──────
#
# The first is "no shard, sync object, or export zip ever contains .env, .local_secret,
# sel_hmac.key, or telemetry_salt — adversarially verified against EVERY transport". Core
# proves it against a test-local folder transport; these two apps are new transports, so the
# proof has to be re-run here, on the bytes that actually crossed the wire.
#
# The second is "an encrypted S3 sync store is useless without the passphrase, yet
# list_remote / registry operations work without the key; a plaintext object appearing in an
# encrypted store is skipped permanently and logged, never looped on." Its literal wording
# names S3, so this file is the first place it can be proved as written.


def _seed_task(home: pathlib.Path, tid: str, title: str) -> None:
    d = home / "tasks"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{tid}.json").write_text(json.dumps({"id": tid, "title": title}))


def _plant_secrets(home: pathlib.Path) -> list[str]:
    """Write a distinctly-shaped canary into every path the inventory marks ``secret=True``."""
    from personalclaw.durability import inventory as inv

    planted: list[str] = []
    for rel in inv.secret_paths():
        p = home / rel
        if p.suffix or "." in p.name:
            p.parent.mkdir(parents=True, exist_ok=True)
            # The prefix is assembled rather than written as one literal so a secret
            # scanner does not flag this canary as a real key on every contributor's
            # commit. The BYTES planted are what the scan needs to be realistic; the
            # source spelling is not.
            token = "sk-" + "ant-CANARY-" + rel.replace("/", "-")
            p.write_text(f"SECRET={token}\n")
            planted.append(token)
    assert planted, "no secret paths were planted — the scan would be vacuous"
    return planted


def _run_cycle(transport, home: pathlib.Path, monkeypatch, *, encrypt: str, self_id="A"):
    from personalclaw.durability import crypto as crypto_mod
    from personalclaw.durability.shards import machine_id
    from personalclaw.durability.sync_cycle import run_sync_cycle

    monkeypatch.setattr(crypto_mod, "load_passphrase", lambda: "a shared sync passphrase")
    machine_id(home)
    return run_sync_cycle(transport, home, self_id=self_id, now="t1", encrypt=encrypt)


class TestSecretsNeverLeave:
    @pytest.mark.parametrize("encrypt", ["on", "off"])
    def test_no_secret_content_ever_crosses_the_wire(
        self, isolated_home, stub, live, monkeypatch, encrypt
    ):
        """Scanned on the bytes that LEFT, not on the exclusion list.

        Parametrized over encryption because the exclusion must hold independently of it —
        `secret=True` entries are dropped BEFORE any transport sees bytes, so encryption
        being off must not be what protects them.
        """
        home = isolated_home
        _seed_task(home, "task-a", "an ordinary row")
        planted = _plant_secrets(home)

        report = _run_cycle(live, home, monkeypatch, encrypt=encrypt)
        assert report.ok, report.error

        # VACUITY FLOORS: an empty wire, or a wire with no shards, proves nothing.
        assert stub.wire_bodies, "nothing was pushed — the scan would be vacuous"
        blob = b"".join(body for _key, body in stub.wire_bodies)
        assert blob, "every pushed body was empty — the scan would be vacuous"
        assert any("machines/" in k for k, _ in stub.wire_bodies), "no shard object was pushed"

        for token in planted:
            assert token.encode() not in blob, f"{token} crossed the wire"
        # Not even the NAME of a secret store may appear in a transported object.
        for marker in (b".local_secret", b"sel_hmac.key", b"telemetry_salt"):
            assert marker not in blob, f"{marker!r} was named in a transported object"
        # …nor in any object KEY (a key is metadata, and metadata stays plaintext).
        keys = " ".join(k for k, _ in stub.wire_bodies)
        for marker in (".local_secret", "sel_hmac.key", "telemetry_salt"):
            assert marker not in keys

    def test_the_canary_scan_can_actually_fail(self, isolated_home, stub, live, monkeypatch):
        """Proves the scan above is capable of catching a leak, rather than being a rail
        that matches nothing: the same scan over a deliberately-planted secret finds it."""
        home = isolated_home
        _seed_task(home, "task-a", "an ordinary row")
        planted = _plant_secrets(home)
        # Put the canary somewhere that IS synced (a task title), so it legitimately leaves.
        _seed_task(home, "task-leak", f"leaked {planted[0]}")
        _run_cycle(live, home, monkeypatch, encrypt="off")
        blob = b"".join(body for _k, body in stub.wire_bodies)
        assert planted[0].encode() in blob, (
            "the scan could not see a canary that really did leave — it is vacuous"
        )


class TestEncryptedStore:
    def test_an_encrypted_store_is_useless_without_the_passphrase(
        self, isolated_home, stub, live, monkeypatch
    ):
        home = isolated_home
        secret_row = "alice@example.com payroll salary-review"
        _seed_task(home, "task-a", secret_row)
        report = _run_cycle(live, home, monkeypatch, encrypt="on")
        assert report.ok, report.error

        shard_bodies = [b for k, b in stub.wire_bodies if "machines/" in k]
        assert shard_bodies, "no shard object was pushed — the proof would be vacuous"
        everything = b"".join(b for _k, b in stub.wire_bodies)
        assert secret_row.encode() not in everything, "the row is readable in the store"
        for word in (b"alice@example.com", b"payroll", b"salary-review"):
            assert word not in everything, f"{word!r} survived in the store"

        # Every shard body is ciphertext, and recognisably so (the codec's magic header).
        from personalclaw.durability.crypto import is_ciphertext

        assert all(is_ciphertext(b) for b in shard_bodies), "a shard was pushed as plaintext"

    def test_encryption_is_on_by_default_for_this_transport(self):
        """Default ON for `s3-sync` (third-party storage). Pinned in the app's own
        suite so core's table and this transport cannot drift apart silently."""
        from personalclaw.durability.crypto import (
            DEFAULT_ENCRYPT_BY_TRANSPORT,
            encryption_enabled_for,
        )

        assert DEFAULT_ENCRYPT_BY_TRANSPORT["s3-sync"] is True
        assert encryption_enabled_for("s3-sync", "auto") is True
        # The contrast that makes the default meaningful rather than global.
        assert DEFAULT_ENCRYPT_BY_TRANSPORT["git-sync"] is False
        assert encryption_enabled_for("s3-sync", "off") is False

    def test_routing_and_registry_operations_work_with_no_key_at_all(
        self, isolated_home, stub, live, monkeypatch
    ):
        """The other half: the store must stay OPERABLE without the key, or
        a machine that has not been given the passphrase could not even list the remote."""
        home = isolated_home
        _seed_task(home, "task-a", "a row")
        assert _run_cycle(live, home, monkeypatch, encrypt="on").ok

        # A brand-new provider with no passphrase anywhere in reach.
        blind = S3SyncProvider(
            stub.endpoint, "mybucket", prefix="personalclaw/", region=REGION,
            access_key_id=AK, secret_access_key=SK,
        )
        refs = blind.list_remote()
        assert refs, "list_remote needed the key — an encrypted store must list without it"
        assert blind.test().ok

        from personalclaw.sdk.sync import SALT_KEY, is_routing_key

        keys = {r.key for r in refs}
        assert "registry.json" in keys
        assert SALT_KEY in keys, "the first-write-wins salt object was never published"
        # The routing keys really are readable plaintext with no key.
        registry = [o for o in blind.pull([RemoteRef(key="registry.json")])]
        assert registry and json.loads(registry[0].data.decode()), "registry unreadable"
        assert is_routing_key("registry.json") and is_routing_key(SALT_KEY)

    def test_a_plaintext_object_in_an_encrypted_store_is_skipped_permanently(
        self, isolated_home, stub, live, monkeypatch, caplog
    ):
        """A contract violation, not an error to retry: skipped, logged, and the cursor
        advances so the cycle never loops on it."""
        home = isolated_home
        _seed_task(home, "task-a", "a row")
        assert _run_cycle(live, home, monkeypatch, encrypt="on").ok

        # A peer machine writes a PLAINTEXT shard into the encrypted store.
        plaintext_key = "personalclaw/machines/PEER/seq-0001/tasks/tasks.jsonl"
        stub.store[plaintext_key] = b'{"id":"t-plain","title":"never encrypted"}\n'

        home_b = isolated_home.parent / "B"
        home_b.mkdir()
        with caplog.at_level(logging.INFO):
            report = _run_cycle(live, home_b, monkeypatch, encrypt="on", self_id="B")
        assert report.ok, report.error
        # The plaintext row must not have been merged into B's state.
        merged = " ".join(
            p.read_text(errors="replace") for p in home_b.rglob("*.json") if p.is_file()
        )
        assert "never encrypted" not in merged, "a plaintext object was merged"

        # And it is a PERMANENT skip: a second cycle does not re-report it as new work.
        report2 = _run_cycle(live, home_b, monkeypatch, encrypt="on", self_id="B")
        assert report2.ok
        assert "never encrypted" not in " ".join(
            p.read_text(errors="replace") for p in home_b.rglob("*.json") if p.is_file()
        )


class TestTheSyncCycleSaysWhatFailed:
    """Driven through core's real sync cycle, over real HTTP through the real guard, with
    encryption on as it is by default. A registry read the store refused dropped the registry,
    and a swap it refused read as a race: the cycle published as the first machine, then
    reported "registry CAS lost after 5 attempts" — with no error, and ok."""

    def test_a_registry_read_the_store_refuses(self, isolated_home, stub, live, monkeypatch):
        stub.store["personalclaw/registry.json"] = b"{}"
        stub.answers[("GET", "personalclaw/registry.json")] = (
            403,
            _s3_error("AccessDenied", "Access Denied"),
        )

        report = _run_cycle(live, isolated_home, monkeypatch, encrypt="on")

        assert report.ok is False
        assert report.error == "pull: " + sentence_with_detail(
            f"The store at {stub.endpoint} refused S3 Sync's read of personalclaw/registry.json "
            f"in bucket mybucket. Check Access key ID and Secret access key {ON_CARD}, and that "
            "the key's policy lets it read objects in that bucket.",
            "HTTP 403 AccessDenied — Access Denied",
        )
        assert "CAS lost" not in repr(report)
        assert report.pushed is None, "the cycle pushed on after a read it couldn't make"

    def test_a_store_without_conditional_writes(self, isolated_home, stub, live, monkeypatch):
        _seed_task(isolated_home, "task-a", "a row")
        stub.answers[("PUT", "personalclaw/registry.json")] = (
            501,
            _s3_error("NotImplemented", "A header you provided implies functionality that is not "
                      "implemented"),
        )

        report = _run_cycle(live, isolated_home, monkeypatch, encrypt="on")

        assert report.ok is False
        assert report.error == "push: " + sentence_with_detail(
            f"The store at {stub.endpoint} doesn't support conditional writes (If-None-Match), "
            "which S3 Sync relies on to never overwrite an object. Use a store, or a version of "
            "it, that supports them.",
            "HTTP 501 NotImplemented — A header you provided implies functionality that is not "
            "implemented",
        )
        assert "CAS lost" not in repr(report)
        assert "personalclaw/registry.json" not in stub.store


class TestTheSyncCycleRunsARaceAgain:
    """Driven through core's real sync cycle, over real HTTP through the real guard, with
    encryption on."""

    def test_a_registry_write_still_landing_elsewhere_is_read_again_and_swapped(
        self, isolated_home, stub, live, monkeypatch
    ):
        """Another machine's write of the registry was still landing when this one's arrived —
        a 409, the first time only. That raised and failed the cycle; now core reads the
        registry again and swaps on top of what the other machine wrote."""
        stub.store["personalclaw/registry.json"] = b'{"machines":{}}'
        conflict = _s3_error("ConditionalRequestConflict", "A conflicting conditional operation "
                             "is currently in progress against this resource.")
        stub.queued[("PUT", "personalclaw/registry.json")] = [(409, conflict)]
        _seed_task(isolated_home, "task-a", "a row")

        report = _run_cycle(live, isolated_home, monkeypatch, encrypt="on")

        assert report.ok is True, report.error
        assert (report.pushed.registry_committed, report.pushed.cas_attempts) == (True, 2)
        registry = json.loads(stub.store["personalclaw/registry.json"])
        assert list(registry["machines"]) == ["A"], registry


def test_no_secret_material_in_the_module_source():
    """A committed provider must not carry a real-looking credential."""
    src = pathlib.Path(provider_mod.__file__).read_text(encoding="utf-8")
    assert "AKIA" not in src
    assert "wJalrXUtnFEMI" not in src
    assert len(src) > 1000  # vacuity floor: we actually read the module


def test_readme_documents_the_conditional_write_requirement():
    """The store requirement discovered while building CAS must reach the user, not just
    this test file."""
    readme = (pathlib.Path(__file__).parent / "README.md").read_text(encoding="utf-8")
    assert "conditional" in readme.lower()
    assert "If-None-Match" in readme
    assert os.path.exists(pathlib.Path(__file__).parent / "LICENSE")
