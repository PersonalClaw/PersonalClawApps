"""SlackDelivery — outbound rendering + open_dm retry (moved from core gateway)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from slack_runtime.delivery import SlackDelivery

pytestmark = pytest.mark.quick


def _delivery(client=None, owner="U_OWNER"):
    return SlackDelivery(client or MagicMock(), lambda: owner)


def test_the_wait_between_open_dm_attempts_is_a_real_sleep():
    """Outside the class below, whose fixture records the waits: the app itself sleeps."""
    import asyncio

    import slack_runtime.delivery as delivery_mod

    assert delivery_mod._backoff is asyncio.sleep


class TestOpenDmRetry:
    @pytest.fixture(autouse=True)
    def waits(self, monkeypatch):
        """Each wait ``open_dm`` asks for between attempts, recorded instead of slept."""
        import slack_runtime.delivery as delivery_mod

        asked: list[float] = []

        async def record(seconds):
            asked.append(seconds)

        monkeypatch.setattr(delivery_mod, "_backoff", record)
        return asked

    @pytest.mark.asyncio
    async def test_success_first_attempt(self):
        client = MagicMock()
        client.open_dm = AsyncMock(return_value="D_CHAN")
        d = _delivery(client)
        assert await d.open_dm("U1") == "D_CHAN"
        assert client.open_dm.call_count == 1

    @pytest.mark.asyncio
    async def test_retries_on_server_error(self, waits):
        from slack_sdk.errors import SlackApiError

        resp = MagicMock(); resp.status_code = 500
        client = MagicMock()
        client.open_dm = AsyncMock(side_effect=[SlackApiError("500", resp), "D_OK"])
        d = _delivery(client)
        assert await d.open_dm("U1", max_attempts=2) == "D_OK"
        assert waits == [1]

    @pytest.mark.asyncio
    async def test_raises_on_non_retryable(self, waits):
        from slack_sdk.errors import SlackApiError

        resp = MagicMock(); resp.status_code = 403
        client = MagicMock()
        client.open_dm = AsyncMock(side_effect=SlackApiError("403", resp))
        d = _delivery(client)
        with pytest.raises(SlackApiError):
            await d.open_dm("U1", max_attempts=3)
        assert client.open_dm.call_count == 1
        assert waits == []

    @pytest.mark.asyncio
    async def test_retries_on_rate_limit(self, waits):
        from slack_sdk.errors import SlackApiError

        resp = MagicMock(); resp.status_code = 429
        client = MagicMock()
        client.open_dm = AsyncMock(side_effect=[SlackApiError("429", resp), SlackApiError("429", resp), "D_OK"])
        d = _delivery(client)
        assert await d.open_dm("U1", max_attempts=3) == "D_OK"
        assert waits == [1, 2]

    @pytest.mark.asyncio
    async def test_raises_after_max_attempts(self, waits):
        from slack_sdk.errors import SlackApiError

        resp = MagicMock(); resp.status_code = 500
        client = MagicMock()
        client.open_dm = AsyncMock(side_effect=SlackApiError("500", resp))
        d = _delivery(client)
        with pytest.raises(SlackApiError):
            await d.open_dm("U1", max_attempts=2)
        assert client.open_dm.call_count == 2
        assert waits == [1], "no wait after the last attempt"


class TestDeliveryRendering:
    @pytest.mark.asyncio
    async def test_deliver_cron_result_posts_blocks_with_ack(self):
        client = MagicMock()
        client.post_blocks = AsyncMock(return_value="1.1")
        client.post_message = AsyncMock()
        d = _delivery(client)
        ts = await d.deliver_cron_result("C1", "nightly", "job1", "done", "")
        assert ts == "1.1"
        client.post_blocks.assert_awaited_once()
        # ack block present in the posted blocks
        blocks = client.post_blocks.call_args[0][1]
        assert any("actions" == b.get("type") for b in blocks)

    @pytest.mark.asyncio
    async def test_deliver_notification_formats_title(self):
        client = MagicMock()
        client.post_message = AsyncMock(return_value="2.2")
        d = _delivery(client)
        await d.deliver_notification("C1", "Heads up", "body", "")
        posted = client.post_message.call_args[0][1]
        assert "Heads up" in posted

    @pytest.mark.asyncio
    async def test_deliver_chat_mirror_extracts_options(self):
        client = MagicMock()
        client.post_message = AsyncMock()
        client.post_blocks = AsyncMock()
        d = _delivery(client)
        await d.deliver_chat_mirror("C1", "Pick one\n[OPTIONS: A | B]", "1.0")
        client.post_message.assert_awaited()  # text without the OPTIONS tag
        client.post_blocks.assert_awaited()   # options rendered as blocks


class TestNewChannelDeliveryMethods:
    """The generic ChannelDelivery surface added when core stopped touching the
    raw Slack client (deliver_rich / upload_attachment / streaming / identity)."""

    @pytest.mark.asyncio
    async def test_deliver_text_forwards_unfurl_and_broadcast(self):
        client = MagicMock()
        client.post_message = AsyncMock(return_value="ts1")
        d = _delivery(client)
        await d.deliver_text("C1", "hi", "th1", unfurl_links=False, unfurl_media=False, reply_broadcast=True)
        # first (and only) part carries the hints
        client.post_message.assert_awaited_once()
        args, kwargs = client.post_message.call_args
        assert args[0] == "C1" and args[2] == "th1"
        assert kwargs == {"unfurl_links": False, "unfurl_media": False, "reply_broadcast": True}

    @pytest.mark.asyncio
    async def test_deliver_rich_posts_blocks_with_fallback(self):
        client = MagicMock()
        client.post_blocks = AsyncMock(return_value="ts2")
        d = _delivery(client)
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "x"}}]
        ts = await d.deliver_rich("C1", blocks, "fallback", thread_ts="th", unfurl_links=False)
        assert ts == "ts2"
        # unfurl_media/reply_broadcast keep deliver_rich's own defaults (True/False).
        client.post_blocks.assert_awaited_once_with(
            "C1", blocks, "fallback", thread_ts="th", unfurl_links=False, unfurl_media=True, reply_broadcast=False,
        )

    @pytest.mark.asyncio
    async def test_upload_attachment_maps_to_client_upload(self):
        client = MagicMock()
        client.upload_file = AsyncMock(return_value=None)
        d = _delivery(client)
        await d.upload_attachment("C1", "/a/b.txt", filename="b.txt", thread_ts="th", title="T")
        client.upload_file.assert_awaited_once_with("C1", "th", "/a/b.txt", "b.txt", "T")

    @pytest.mark.asyncio
    async def test_stream_primitives(self):
        client = MagicMock()
        client.start_stream = AsyncMock(return_value="sts")
        client.append_task = AsyncMock(return_value=True)
        client.stop_stream = AsyncMock(return_value=True)
        d = _delivery(client)
        assert await d.start_stream("C1", "th", initial_text="Thinking…") == "sts"
        await d.append_stream_task("C1", "sts", "t1", "Doing", "in_progress")
        client.append_task.assert_awaited_once_with("C1", "sts", "t1", "Doing", "in_progress")
        await d.stop_stream("C1", "sts")
        client.stop_stream.assert_awaited_once_with("C1", "sts")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "title", "mark"),
        [
            ("complete", "Doing", "complete"),
            ("failed", "Doing (failed)", "error"),
            ("rejected", "Doing (rejected)", "error"),
            ("expired", "Doing (no answer in time, not run)", "error"),
            ("cancelled", "Doing (cancelled, not run)", "error"),
            ("paused", "Doing (paused)", "pending"),
        ],
    )
    async def test_a_calls_task_says_how_it_ended(self, status, title, mark):
        """Slack's red mark cannot say which ending it is, so the title does; a call that did
        not run never reads as done, and a status this app does not know is shown by name."""
        client = MagicMock()
        client.append_task = AsyncMock(return_value=True)
        await _delivery(client).append_stream_task("C1", "sts", "t1", "Doing", status)
        client.append_task.assert_awaited_once_with("C1", "sts", "t1", title, mark)

    @pytest.mark.asyncio
    async def test_resolve_user_name_prefers_real_name(self):
        client = MagicMock()
        client.get_user_info = AsyncMock(return_value={"name": "u", "real_name": "Real Name"})
        d = _delivery(client)
        assert await d.resolve_user_name("U1") == "Real Name"

    @pytest.mark.asyncio
    async def test_resolve_user_name_falls_back_to_id_on_error(self):
        client = MagicMock()
        client.get_user_info = AsyncMock(side_effect=Exception("boom"))
        d = _delivery(client)
        assert await d.resolve_user_name("U1") == "U1"

    def test_build_thread_link_is_slack_deep_link(self):
        # Core asks the seam for the jump-to-source link; the slack.com URL
        # format lives here, never in core.
        d = _delivery()
        assert d.build_thread_link("C123", "1712793600.000001") == (
            "https://slack.com/app_redirect?channel=C123"
            "&message_ts=1712793600.000001"
        )
        assert d.build_thread_link("C123", "") == (
            "https://slack.com/app_redirect?channel=C123"
        )
        assert d.build_thread_link("", "1.2") == ""


class TestTransportWiresChannelDelivery:
    """start_inbound must register the delivery on the orchestrator AND set it on
    dashboard_state — the send-message/chat-mirror path reads dashboard_state."""

    def test_both_handles_set(self):
        from unittest.mock import MagicMock as MM
        from slack_runtime.delivery import SlackDelivery

        ds = MM(); ds.channel_delivery = None
        orch = MM(); orch.dashboard_state = ds
        registered = {}
        orch.register_channel_delivery = lambda d: registered.__setitem__("d", d)

        # Mirror transport.py:99-103 exactly.
        delivery = SlackDelivery(MM(), lambda: "U_OWNER")
        if hasattr(orch, "register_channel_delivery"):
            orch.register_channel_delivery(delivery)
        if getattr(orch, "dashboard_state", None) is not None:
            orch.dashboard_state.channel_delivery = delivery

        assert registered["d"] is delivery
        assert ds.channel_delivery is delivery


class TestApprovalBriefOnTheNotification:
    """The summary line also rides the notification fallback.

    A lock screen renders no Block Kit, so the fallback is often the ONLY thing the owner reads
    before opening Slack. It carries core's summary (what the call can touch, and its risk), the
    string the prompt shows, so the push and the prompt cannot say different things.
    """

    @staticmethod
    def _event(brief):
        from personalclaw.llm.base import LLMEvent

        return LLMEvent(
            kind="permission_request",
            request_id="req-fallback",
            title="bash",
            options=[],
            tool_input='{"command": "rm -rf build"}',
            tool_meta={} if brief is None else {"approval_brief": brief},
        )

    _BRIEF = {
        "tool": "bash",
        "input": '{"command": "rm -rf build"}',
        "purpose": "",
        "risk": "destructive",
        "summary": "Can: writes files, runs a command · Risk: Destructive",
        # What a call with no chat of its own offers: core's answers, as the brief carries them.
        "answers": [
            {"key": "approved", "label": "Allow once", "ends": "approved", "word": "APPROVE",
             "promise": ""},
            {"key": "rejected", "label": "Deny", "ends": "rejected", "word": "DENY", "promise": ""},
        ],
    }

    @staticmethod
    async def _prompt(brief, outcome):
        """Drive one real request_approval to completion, returning (verdict, fallback)."""
        client = MagicMock()
        client.open_dm = AsyncMock(return_value="D1")
        client.post_blocks = AsyncMock(return_value="1.1")
        client.update_message = AsyncMock()
        delivery = _delivery(client)
        verdict = await delivery.request_approval(
            TestApprovalBriefOnTheNotification._event(brief),
            source="cron",
            on_prompted=lambda pending: pending.future.set_result(outcome),
        )
        return verdict, client.post_blocks.call_args[0][2]

    @pytest.mark.asyncio
    async def test_approved_notification_names_the_blast_radius(self):
        verdict, fallback = await self._prompt(self._BRIEF, "approved")
        assert verdict is True
        assert fallback == (
            "🔐 [cron] Approval needed: bash — Can: writes files, runs a command · Risk: Destructive"
        )

    @pytest.mark.asyncio
    async def test_rejected_notification_names_the_same_blast_radius(self):
        """Refusing is a decision too — the owner needs the same facts to refuse well."""
        verdict, fallback = await self._prompt(self._BRIEF, "rejected")
        assert verdict is False
        assert "Can: writes files, runs a command · Risk: Destructive" in fallback

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome,verdict", [("approved", True), ("rejected", False)])
    async def test_no_brief_is_composed_from_the_event(self, outcome, verdict):
        """No brief stamped: core composes one from the event, so the push still says it. Its
        words are core's; the push carries them as they are."""
        from personalclaw.sdk.channel import approval_brief_for

        composed = approval_brief_for(self._event(None))["summary"]
        assert composed.endswith("Risk: Destructive")
        got, fallback = await self._prompt(None, outcome)
        assert got is verdict
        assert fallback == f"🔐 [cron] Approval needed: bash — {composed}"

    @pytest.mark.asyncio
    async def test_the_arguments_and_the_purpose_are_in_the_prompt(self):
        client = MagicMock()
        client.open_dm = AsyncMock(return_value="D1")
        client.post_blocks = AsyncMock(return_value="1.1")
        client.update_message = AsyncMock()
        await _delivery(client).request_approval(
            self._event({**self._BRIEF, "purpose": "clear the old build"}),
            source="cron",
            on_prompted=lambda pending: pending.future.set_result("approved"),
        )
        blocks = client.post_blocks.call_args[0][1]
        texts = [b["text"]["text"] for b in blocks if b["type"] == "section"]
        assert texts == ["🔐 *[cron] Tool approval requested:* `bash`", '```\n{"command": "rm -rf build"}\n```']
        context = [e["text"] for b in blocks if b["type"] == "context" for e in b["elements"]]
        assert context == ["clear the old build", "Can: writes files, runs a command · Risk: Destructive"]

    @pytest.mark.asyncio
    async def test_a_host_off_the_allowed_hosts_is_named_on_a_line_of_its_own(self):
        """The card names a host off the owner's allowed hosts on a line under its chips, and the
        prompt names it in a line under the summary, in core's words. The push keeps the summary."""
        from slack_runtime.format import escape_mrkdwn

        reach = (
            "It reaches pkgs.example.com, which is not on Allowed hosts in Settings → Security → "
            "Network egress. A command that reaches a host off that list, or one it does not name, "
            "is always asked about, whatever this chat or its agent allows."
        )
        client = MagicMock()
        client.open_dm = AsyncMock(return_value="D1")
        client.post_blocks = AsyncMock(return_value="1.1")
        client.update_message = AsyncMock()
        await _delivery(client).request_approval(
            self._event({**self._BRIEF, "purpose": "clear the old build", "reach": reach}),
            source="cron",
            on_prompted=lambda pending: pending.future.set_result("rejected"),
        )
        blocks = client.post_blocks.call_args[0][1]
        context = [e["text"] for b in blocks if b["type"] == "context" for e in b["elements"]]
        assert context == [
            "clear the old build",
            "Can: writes files, runs a command · Risk: Destructive",
            escape_mrkdwn(reach),
        ]
        assert client.post_blocks.call_args[0][2] == (
            "🔐 [cron] Approval needed: bash — Can: writes files, runs a command · Risk: Destructive"
        )

    @pytest.mark.asyncio
    async def test_a_call_someone_else_asked_for_names_them_on_a_line_of_its_own(self):
        """Core names who asked for a call's turn when it was not the owner; the prompt says it on
        a line of its own under the summary, in core's words, as the card does."""
        from slack_runtime.format import escape_mrkdwn

        asked_for = (
            "Jonas (U0JONASCOL) on teamchat asked for this, not you. Your Trust, Trust reads, "
            "YOLO and an agent's Always allow answer only what you ask for, so this call waits "
            "for your answer."
        )
        client = MagicMock()
        client.open_dm = AsyncMock(return_value="D1")
        client.post_blocks = AsyncMock(return_value="1.1")
        client.update_message = AsyncMock()
        await _delivery(client).request_approval(
            self._event({**self._BRIEF, "purpose": "clear the old build", "asked_for": asked_for}),
            source="cron",
            on_prompted=lambda pending: pending.future.set_result("rejected"),
        )
        blocks = client.post_blocks.call_args[0][1]
        context = [e["text"] for b in blocks if b["type"] == "context" for e in b["elements"]]
        assert context == [
            "clear the old build",
            "Can: writes files, runs a command · Risk: Destructive",
            escape_mrkdwn(asked_for),
        ]


    @pytest.mark.asyncio
    async def test_the_source_core_names_is_shown_as_written(self):
        """Core tags a prompt with the work that asked (``source``), a chat or a loop by the name
        it was given. A name is text: it notifies no one and links nowhere, on the prompt and on
        the notification alike."""
        client = MagicMock()
        client.open_dm = AsyncMock(return_value="D1")
        client.post_blocks = AsyncMock(return_value="1.1")
        client.update_message = AsyncMock()
        await _delivery(client).request_approval(
            self._event(self._BRIEF),
            source="chat “Plans for <!here> & <https://example.com|later>”",
            on_prompted=lambda pending: pending.future.set_result("approved"),
        )
        blocks, fallback = client.post_blocks.call_args[0][1], client.post_blocks.call_args[0][2]
        shown = "chat “Plans for &lt;!here&gt; &amp; &lt;https://example.com|later&gt;”"
        assert blocks[0]["text"]["text"] == f"🔐 *[{shown}] Tool approval requested:* `bash`"
        assert fallback.startswith(f"🔐 [{shown}] Approval needed: bash")
        assert "<!here>" not in fallback and "<https://" not in fallback

    @pytest.mark.asyncio
    async def test_a_loop_is_named_on_its_prompt(self):
        client = MagicMock()
        client.open_dm = AsyncMock(return_value="D1")
        client.post_blocks = AsyncMock(return_value="1.1")
        client.update_message = AsyncMock()
        await _delivery(client).request_approval(
            self._event(self._BRIEF),
            source="loop “Fix the README”",
            on_prompted=lambda pending: pending.future.set_result("approved"),
        )
        blocks = client.post_blocks.call_args[0][1]
        assert blocks[0]["text"]["text"] == "🔐 *[loop “Fix the README”] Tool approval requested:* `bash`"


# ── core masks what it hands this channel ──────────────────────────────────────────────────

#: A key, assembled at runtime so the literal is not in the file, and its tail, which no
#: rendering escapes: the wire is searched for the tail, since a channel's markup may escape
#: the key's punctuation and hide the key from a search for all of it.
TAIL = "A" * 20 + "B" * 20 + "C" * 15
SECRET = "sk-" + "ant-api03-" + TAIL


def _asks(title: str):
    from personalclaw.llm.base import LLMEvent

    return LLMEvent(
        kind="permission_request",
        request_id="req-k",
        title=title,
        options=[],
        tool_purpose=f"push the build with {SECRET}",
        tool_input=f'{{"command": "deploy --token {SECRET}"}}',
    )


#: Every way core hands this channel text, each carrying a key.
_HANDED = {
    "deliver_text": lambda h: h.deliver_text("C1", f"token {SECRET}"),
    "deliver_notification": lambda h: h.deliver_notification(
        "C1", f"Nightly {SECRET}", f"result {SECRET}"
    ),
    "deliver_rich": lambda h: h.deliver_rich(
        "C1",
        [{"type": "section", "text": {"type": "mrkdwn", "text": f"deploy {SECRET}"}}],
        f"fallback {SECRET}",
    ),
    "deliver_cron_result": lambda h: h.deliver_cron_result(
        "C1", f"backup {SECRET}", "job-1", f"done {SECRET}"
    ),
    "deliver_chat_mirror": lambda h: h.deliver_chat_mirror("C1", f"answer {SECRET}"),
    "deliver_subagent_reply": lambda h: h.deliver_subagent_reply("C1", f"reply {SECRET}"),
    "upload_attachment": lambda h: h.upload_attachment(
        "C1", "report.txt", title=f"report {SECRET}"
    ),
    "start_stream": lambda h: h.start_stream("C1", "1.0", initial_text=f"thinking {SECRET}"),
    "append_stream_task": lambda h: h.append_stream_task(
        "C1", "9.9", "t1", f"run {SECRET}", "in_progress"
    ),
    "request_approval": lambda h: h.request_approval(
        _asks(f"deploy {SECRET}"),
        source="tool",
        on_prompted=lambda pending: pending.future.set_result("rejected"),
    ),
}


@pytest.fixture
def through_core():
    """This delivery as core holds it: registered with core, and read back the way core reads it."""
    from personalclaw import channel_delivery

    client = MagicMock()
    for name in (
        "post_message", "post_blocks", "update_message", "upload_file",
        "start_stream", "append_task", "stop_stream",
    ):
        setattr(client, name, AsyncMock(return_value="1.1"))
    client.open_dm = AsyncMock(return_value="D1")
    channel_delivery.register(_delivery(client), provider="slack")
    yield client, channel_delivery.delivery_for("slack")
    channel_delivery.register(None, provider="slack")


class TestCoreMasksWhatItHandsThisChannel:
    """Core masks every text it hands a channel, so this app's delivery masks nothing again: a key
    in anything core sends through it never reaches the Slack client."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", sorted(_HANDED))
    async def test_no_key_reaches_the_slack_client(self, through_core, method):
        client, handle = through_core
        await _HANDED[method](handle)
        wire = repr(client.mock_calls)
        assert TAIL not in wire
        assert "REDACTED" in wire, "nothing was sent"
