"""Contract + behaviour tests for the inbox-github-notifications provider.

Contract: personalclaw.sdk.inbox:MessageSourceProvider

No network: behaviour tests stub ``_fetch_notifications`` and assert the mapping,
checkpointing, filtering and failure rules, and the egress tests replace the SDK's
guarded ``fetch`` so no socket opens.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from personalclaw.sdk.net import FetchResponse
from provider import GithubApiError, InboxGithubNotificationsProvider, create_provider

pytestmark = pytest.mark.quick

_HERE = Path(__file__).resolve().parent

CONTRACT_METHODS = (
    "add_reaction",
    "get_channel_history",
    "poll",
    "resolve_user_name",
    "send_reply",
    "source_name",
)


def _thread(
    thread_id: str = "1001",
    repo: str = "acme/widgets",
    reason: str = "review_requested",
    title: str = "Fix the flux capacitor",
    updated_at: str = "2026-09-02T12:00:00Z",
) -> dict:
    return {
        "id": thread_id,
        "reason": reason,
        "updated_at": updated_at,
        "repository": {"full_name": repo},
        "subject": {
            "title": title,
            "type": "PullRequest",
            "url": f"https://api.github.example/repos/{repo}/pulls/42",
        },
    }


def _returns(value):
    """An async ``_fetch_notifications`` stub that answers every call with *value*."""

    async def _fetch(since: str):
        return value

    return _fetch


# ── Contract shape ────────────────────────────────────────────────────────


def test_factory_returns_the_provider() -> None:
    assert isinstance(create_provider({}), InboxGithubNotificationsProvider)


def test_factory_accepts_no_config() -> None:
    assert isinstance(create_provider(None), InboxGithubNotificationsProvider)


def test_nothing_abstract_is_left() -> None:
    assert not getattr(
        InboxGithubNotificationsProvider, "__abstractmethods__", frozenset()
    )


def test_registers_under_the_app_name() -> None:
    provider = create_provider({})
    assert provider.name == "inbox-github-notifications"
    assert provider.source_name == "inbox-github-notifications"


def test_every_contract_method_is_declared() -> None:
    for name in CONTRACT_METHODS:
        assert name in vars(
            InboxGithubNotificationsProvider
        ), f"{name} is not implemented"


def test_settings_reach_the_provider() -> None:
    assert create_provider({"timeout_secs": 5})._timeout == 5


# ── The manifest: what the Store discloses before install ─────────────────


def _manifest() -> dict:
    return json.loads((_HERE / "app.json").read_text(encoding="utf-8"))


def test_the_manifest_declares_its_network_reach() -> None:
    """Every poll calls GitHub, so the install consent must say the app uses the network."""
    assert _manifest()["permissions"]["network"] is True


def test_the_token_is_a_masked_setting() -> None:
    """Declared sensitive, so no route that shows settings ever returns it."""
    token = _manifest()["provider"]["settingsSchema"]["properties"]["token"]
    assert token["x-meta"]["sensitive"] is True
    # And its help says what is true of THIS app: notifications need an account.
    assert "anonymous" not in token["x-meta"]["help"].lower()


def test_the_token_help_names_the_token_github_takes() -> None:
    """GitHub's notifications API takes only a personal access token (classic), with the
    notifications scope. A fine-grained token, the kind GitHub recommends, reads nothing, so the
    setting's help and the README both name the classic token and its scope."""
    help_text = _manifest()["provider"]["settingsSchema"]["properties"]["token"]["x-meta"]["help"]
    readme = (_HERE / "README.md").read_text(encoding="utf-8")
    for where, text in (("the token's help in app.json", help_text), ("README.md", readme)):
        assert "personal access token (classic)" in text, where
        assert re.search(r"`?notifications`? scope", text), where


# ── Behaviour: poll mapping + checkpoints ─────────────────────────────────


def _poll(provider, watched=None, checkpoints=None):
    return asyncio.run(provider.poll(watched or [], checkpoints or {}, "owner"))


def test_no_token_returns_empty_and_keeps_checkpoints() -> None:
    rows, cps = _poll(create_provider({}), checkpoints={"github": "X"})
    assert rows == []
    assert cps == {"github": "X"}


def test_a_missing_token_is_said_once_not_every_poll(caplog) -> None:
    """🔴 Red before: the inbox polls every minute, and each poll without a token logged a
    warning, sixty lines an hour for a token the owner simply had not set yet."""
    provider = create_provider({})
    with caplog.at_level("WARNING"):
        for _ in range(3):
            _poll(provider)
    said = [r for r in caplog.records if "no token configured" in r.getMessage()]
    assert len(said) == 1, [r.getMessage() for r in said]


def test_threads_map_to_inbox_rows() -> None:
    p = create_provider({"token": "t"})
    p._fetch_notifications = _returns([_thread()])
    rows, cps = _poll(p)
    (row,) = rows
    assert row.id == "1001"
    assert row.channel_id == "acme/widgets"
    assert row.thread_id == "42"
    assert row.text == "[review_requested] PullRequest: Fix the flux capacitor"
    assert row.kind == "message"
    assert row.timestamp > 0
    assert cps["github"] == "2026-09-02T12:00:00Z"


def test_mention_reason_maps_to_mention_kind() -> None:
    p = create_provider({"token": "t"})
    p._fetch_notifications = _returns([_thread(reason="mention")])
    rows, _ = _poll(p)
    assert rows[0].kind == "mention"


def test_checkpoint_is_the_newest_updated_at() -> None:
    p = create_provider({"token": "t"})
    p._fetch_notifications = _returns(
        [
            _thread(thread_id="1", updated_at="2026-09-02T10:00:00Z"),
            _thread(thread_id="2", updated_at="2026-09-02T14:00:00Z"),
            _thread(thread_id="3", updated_at="2026-09-02T12:00:00Z"),
        ]
    )
    _, cps = _poll(p)
    assert cps["github"] == "2026-09-02T14:00:00Z"


def test_checkpoint_is_passed_through_as_since() -> None:
    seen = {}
    p = create_provider({"token": "t"})

    async def fetch(since):
        seen["since"] = since
        return []

    p._fetch_notifications = fetch
    _poll(p, checkpoints={"github": "2026-09-01T00:00:00Z"})
    assert seen["since"] == "2026-09-01T00:00:00Z"


def test_watched_channels_filter_by_repo() -> None:
    p = create_provider({"token": "t"})
    p._fetch_notifications = _returns(
        [
            _thread(thread_id="1", repo="acme/widgets"),
            _thread(thread_id="2", repo="other/repo"),
        ]
    )
    rows, _ = _poll(p, watched=["acme/widgets"])
    assert [r.id for r in rows] == ["1"]


def test_filtered_threads_still_advance_the_checkpoint() -> None:
    """The high-water mark tracks what was SEEN, not what was kept — otherwise
    a filtered-out newest thread would be re-fetched forever."""
    p = create_provider({"token": "t"})
    p._fetch_notifications = _returns(
        [_thread(thread_id="1", repo="other/repo", updated_at="2026-09-02T15:00:00Z")]
    )
    rows, cps = _poll(p, watched=["acme/widgets"])
    assert rows == []
    assert cps["github"] == "2026-09-02T15:00:00Z"


def test_empty_first_poll_plants_a_high_water_mark() -> None:
    p = create_provider({"token": "t"})
    p._fetch_notifications = _returns([])
    _, cps = _poll(p)
    assert cps["github"]  # planted, so history never floods later


def test_a_poll_that_cant_reach_github_says_so_and_keeps_the_checkpoint() -> None:
    """🔴 Red before: it returned no rows, and the Inbox read "last checked just now"."""
    p = create_provider({"token": "t"})

    async def boom(since):
        raise OSError("down")

    p._fetch_notifications = boom
    checkpoints = {"github": "keep-me"}
    with pytest.raises(GithubApiError) as refused:
        _poll(p, checkpoints=checkpoints)
    assert str(refused.value) == "GitHub couldn't be reached (down)."
    assert checkpoints == {"github": "keep-me"}


def test_read_only_surface_says_so() -> None:
    p = create_provider({"token": "t"})
    assert asyncio.run(p.send_reply("c", "text")) is False
    assert asyncio.run(p.add_reaction("c", "ts", "eyes")) is False
    assert asyncio.run(p.get_channel_history("c", "0")) == []
    assert asyncio.run(p.resolve_user_name("someone")) == "someone"


# ── Egress: every request goes through the SDK's guarded fetch ─────────────


class _FetchRecorder:
    """Stands in for ``personalclaw.sdk.net.fetch`` and records what it was asked to do."""

    def __init__(self, status: int = 200, body: object = None, headers=None) -> None:
        self.calls: list[dict] = []
        self._status = status
        self._headers = dict(headers or {})
        self._body = json.dumps(body if body is not None else []).encode("utf-8")

    async def __call__(self, url, *, policy, method="GET", headers=None, data=None):
        self.calls.append(
            {"url": url, "policy": policy, "method": method, "headers": headers}
        )
        return FetchResponse(
            url=url, status=self._status, headers=self._headers, body=self._body
        )


def test_a_poll_goes_through_the_guard_with_the_connector_policy(monkeypatch) -> None:
    recorder = _FetchRecorder(body=[_thread()])
    monkeypatch.setattr("personalclaw.sdk.net.fetch", recorder)
    p = create_provider({"token": "tok", "timeout_secs": 7})
    rows, _ = _poll(p, checkpoints={"github": "2026-09-01T00:00:00Z"})
    assert [r.id for r in rows] == ["1001"]
    (call,) = recorder.calls
    parts = urlsplit(call["url"])
    assert (
        f"{parts.scheme}://{parts.netloc}{parts.path}"
        == "https://api.github.com/notifications"
    )
    assert parse_qs(parts.query)["since"] == ["2026-09-01T00:00:00Z"]
    assert call["method"] == "GET"
    assert call["policy"].name == "connector"
    assert call["policy"].timeout_s == 7.0
    # The token travels in a header, never in the URL.
    assert call["headers"]["Authorization"] == "Bearer tok"
    assert "tok" not in call["url"]


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_token_names_the_token_and_where_to_change_it(monkeypatch, status) -> None:
    """🔴 Red before: the poll returned no rows, so the Inbox read "last checked just now" while
    nothing arrived."""
    monkeypatch.setattr("personalclaw.sdk.net.fetch", _FetchRecorder(status=status))
    p = create_provider({"token": "bad"})
    checkpoints = {"github": "keep-me"}
    with pytest.raises(GithubApiError) as refused:
        _poll(p, checkpoints=checkpoints)
    assert str(refused.value) == (
        f"GitHub refused the token (HTTP {status}). Check GitHub Token in Settings → Providers "
        "→ GitHub Notifications Inbox."
    )
    assert checkpoints == {"github": "keep-me"}


class _Frozen(__import__("datetime").datetime):
    """The clock at 2026-11-03 10:00 UTC, for an answer that says when in seconds from now."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 3, 10, 0, tzinfo=tz)


@pytest.mark.parametrize("status", [403, 429])
def test_a_rate_limit_says_so_and_until_when(monkeypatch, status) -> None:
    headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1793700000"}
    monkeypatch.setattr(
        "personalclaw.sdk.net.fetch", _FetchRecorder(status=status, headers=headers)
    )
    with pytest.raises(GithubApiError) as limited:
        _poll(create_provider({"token": "t"}))
    assert str(limited.value) == (
        f"GitHub is limiting how often this token reads (HTTP {status}) until 10:00 UTC."
    )


def test_a_secondary_rate_limit_is_a_limit_not_a_refused_token(monkeypatch) -> None:
    """GitHub's secondary limit answers 403 with retry-after, and may leave some of the primary
    one: it is said as a limit, until when from retry-after, never as a token to enter again."""
    import provider as ghn

    monkeypatch.setattr(ghn, "datetime", _Frozen)
    # Every answer carries the primary window's reset time; retry-after comes first.
    headers = {
        "Retry-After": "120",
        "X-RateLimit-Remaining": "4321",
        "X-RateLimit-Reset": "1793703600",  # 11:00 UTC, the primary window's end
    }
    monkeypatch.setattr(
        "personalclaw.sdk.net.fetch", _FetchRecorder(status=403, headers=headers)
    )
    with pytest.raises(GithubApiError) as limited:
        _poll(create_provider({"token": "t"}))
    assert str(limited.value) == (
        "GitHub is limiting how often this token reads (HTTP 403) until 10:02 UTC."
    )


def test_another_status_says_github_couldnt_be_read(monkeypatch) -> None:
    monkeypatch.setattr("personalclaw.sdk.net.fetch", _FetchRecorder(status=502))
    with pytest.raises(GithubApiError) as failed:
        _poll(create_provider({"token": "t"}))
    assert str(failed.value) == "GitHub couldn't be read (HTTP 502)."


def test_doctor_doesnt_call_a_saved_token_one_github_takes() -> None:
    """🔴 Red before: "set — your notifications are read with it", for a token GitHub refused."""
    from app_cli import _token_line

    line = _token_line({"token": "saved"})
    assert "read with it" not in line.detail
    assert "the Inbox says so if GitHub refuses it" in line.detail


def test_the_app_opens_no_socket_of_its_own() -> None:
    """The guard is the ONE way out: no module of this app imports an HTTP client or a socket."""
    banned = {"urllib.request", "http.client", "socket", "requests", "httpx", "aiohttp"}
    found: dict[str, list[str]] = {}
    for path in sorted(_HERE.glob("*.py")):
        if path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        mods = [
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        ] + [
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ]
        hits = sorted(m for m in mods if m in banned)
        if hits:
            found[path.name] = hits
    assert found == {}
