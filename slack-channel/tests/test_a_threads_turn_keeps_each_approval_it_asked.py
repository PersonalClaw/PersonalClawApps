"""A thread's turn keeps each approval it asked, as it ended, in the conversation's log.

A thread this app runs asks the owner about its calls on the thread's own prompt, so
PersonalClaw's chat never writes those approvals' rows, and its memory passes read a turn's
approval rows to tell the owner's Deny of a change to her memory: they give nothing of such a turn
to anything that keeps memory. A turn saved without them read as if she had refused nothing, so
what she had just refused to keep could still be learned from her words.

Each approval the turn asks is now handed to its save (``save_conversation_turn(…,
approvals=…)``, core's ``approvals-in-turns``), as it ended: pressed, unanswered, or never asked
because core offered no answers.

Driven where a thread's turn asks (``handle_message``), with this app's Slack double and a model
runtime that asks about one call, against core's conversation log and its memory passes.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from slack_helpers import MockSlackClient, set_owner
from test_a_threads_call_runs_unasked_only_when_personalclaw_says_so import (
    _asked,
    _AsksOnce,
    _reached,
)
from test_slack_handler import FakeSessionManager

import slack_runtime.handler as H
from personalclaw.history import ConversationLog
from personalclaw.own_words import her_turns

pytestmark = pytest.mark.quick

OWNER = "U0OWNER"
DM = "D0OWNER"
THREAD = "1700000400.000100"
WORDS = "Remember that my sister's birthday is May 3."
REMEMBER = {"title": "memory_remember", "tool_input": json.dumps({"content": WORDS})}


@pytest.fixture(autouse=True)
def _the_owners_dm(monkeypatch):
    set_owner(OWNER)
    H.set_allowed_users({OWNER})
    for kept in (H._pending_approvals, H._ended_prompts, H._thread_agents):
        kept.clear()
    monkeypatch.setattr(H, "approval_window_secs", lambda: 60.0)
    monkeypatch.setattr(H, "_said_no_answers", False)
    yield
    for kept in (H._pending_approvals, H._ended_prompts, H._thread_agents):
        kept.clear()
    set_owner("")
    H.set_allowed_users(set())


@pytest.fixture
def log(tmp_path: Path) -> ConversationLog:
    return ConversationLog(base_dir=tmp_path / "sessions")


def _turn(
    runtime: _AsksOnce, slack: MockSlackClient, log: ConversationLog, **how: object
) -> asyncio.Future:
    return asyncio.ensure_future(
        H.handle_message(
            slack, FakeSessionManager(runtime), DM, WORDS, None, THREAD, OWNER,
            conversation_log=log, **how,
        )
    )


def _rows(log: ConversationLog) -> list[dict]:
    return log.read_messages(THREAD)


def _endings(rows: list[dict]) -> list[tuple[str, str]]:
    asked = [r for r in rows if r["role"] == "permission"]
    return [(r["content"], json.loads(r["cls"])["resolved"]) for r in asked]


def _shown(rows: list[dict]) -> list[str]:
    """What a memory pass is shown of the conversation's words (``her_turns``)."""
    return [str(r["content"]) for r in her_turns(rows) if r["role"] in ("user", "assistant")]


async def _pressed(action: str, log: ConversationLog, **how: object) -> list[dict]:
    slack, runtime = MockSlackClient(), _AsksOnce(**REMEMBER)
    turn = _turn(runtime, slack, log, **how)
    prompt = await _asked(slack, runtime)
    await H.handle_interaction(DM, prompt["ts"], action, user_id=OWNER)
    await asyncio.wait_for(turn, timeout=5)
    return _rows(log)


@pytest.mark.asyncio
async def test_her_reject_of_a_memory_change_keeps_her_turn_from_memory(log):
    """🔴 Red before: the turn was saved with no approval row, so the memory pass was shown the
    words she had just refused to keep."""
    rows = await _pressed("reject_tool", log)
    assert [r["role"] for r in rows] == ["user", "permission", "assistant"]
    assert _endings(rows) == [("memory_remember", "rejected")]
    assert _shown(rows) == [], "a memory pass is shown what she refused to keep"


@pytest.mark.asyncio
async def test_a_channel_in_review_keeps_her_reject_with_its_draft(log):
    """A channel in review saves the turn with its draft: the same rows go with it."""
    from slack_runtime.settings import ACTIVATION_REVIEW

    rows = await _pressed("reject_tool", log, channel_activation=ACTIVATION_REVIEW)
    assert _endings(rows) == [("memory_remember", "rejected")]
    assert _shown(rows) == []


@pytest.mark.asyncio
async def test_her_approve_is_kept_and_leaves_her_turn_hers(log):
    rows = await _pressed("approve_tool", log)
    assert _endings(rows) == [("memory_remember", "approved")]
    assert WORDS in _shown(rows)


@pytest.mark.asyncio
async def test_an_approval_nobody_answered_is_kept_as_expired(log, monkeypatch):
    monkeypatch.setattr(H, "approval_window_secs", lambda: 0.05)
    slack, runtime = MockSlackClient(), _AsksOnce(**REMEMBER)
    turn = _turn(runtime, slack, log)
    await _reached(runtime, turn)
    await asyncio.wait_for(turn, timeout=5)
    rows = _rows(log)
    assert _endings(rows) == [("memory_remember", "expired")]
    assert WORDS in _shown(rows), "nobody refused anything"


@pytest.mark.asyncio
async def test_an_approval_core_offered_no_answers_for_is_kept_as_cancelled(log, monkeypatch):
    """A core with no answers to offer ends the call unasked: nobody decided, as for a stop."""
    from slack_runtime import delivery as D

    brief = {"title": "memory_remember", "answers": []}
    monkeypatch.setattr(H, "approval_brief_for", lambda event, **_asked: dict(brief))
    monkeypatch.setattr(D, "approval_brief_for", lambda event, **_asked: dict(brief))
    slack, runtime = MockSlackClient(), _AsksOnce(**REMEMBER)
    turn = _turn(runtime, slack, log)
    await _reached(runtime, turn)
    await asyncio.wait_for(turn, timeout=5)
    assert runtime.rejected == ["req-1"]
    assert _endings(_rows(log)) == [("memory_remember", "cancelled")]


@pytest.mark.asyncio
async def test_a_turn_that_asked_nothing_saves_no_approval_row(log):
    """The control: a call the chat's grant approves is never asked, so nothing is kept for it."""
    from unittest.mock import patch

    slack, runtime = MockSlackClient(), _AsksOnce(**REMEMBER)
    with patch.object(H, "chat_grant", lambda *_a: "yolo"):
        turn = _turn(runtime, slack, log)
        await _reached(runtime, turn)
        await asyncio.wait_for(turn, timeout=5)
    assert runtime.approved == ["req-1"]
    assert [r["role"] for r in _rows(log)] == ["user", "assistant"]


def test_the_app_asks_for_a_core_that_keeps_them() -> None:
    manifest = json.loads((Path(__file__).parents[1] / "app.json").read_text())
    assert "approvals-in-turns" in manifest["requiresCoreFeatures"]
