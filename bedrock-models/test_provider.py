"""Unit tests for BedrockProvider.

Cover the ModelProvider axis for Amazon Bedrock, including lazy SDK import.
``boto3`` is NOT installed in this dev environment; these tests substitute a
stub module into ``sys.modules`` before constructing the provider so the lazy
import inside ``start()`` resolves to the stub.

Key properties asserted:
- ``stream()`` emits EVENT_TEXT_CHUNKs then a terminal EVENT_COMPLETE carrying
  ``input_tokens``/``output_tokens`` from ``metadata.usage`` and a computed
  ``context_usage_pct``.
- The provider constructs and runs with NO credential (uses boto3's default
  credential chain).
- ``start()`` honors region + optional profile.
- The sync boto stream is driven off the event loop (a slow stream still yields
  incrementally, not all-at-once after a block).
"""

import sys
import types
from typing import Any

import pytest

from personalclaw.llm.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

pytestmark = pytest.mark.quick


# ── Fake boto3 ──────────────────────────────────────────────────────────


class _FakeBedrockClient:
    """Stand-in for the ``bedrock-runtime`` client.

    Records the last ``converse_stream`` request and returns a pre-canned
    event list under the ``stream`` key (the real EventStream is a sync
    iterable of dict events).
    """

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = events
        self.last_request: dict[str, Any] | None = None

    def converse_stream(self, **kwargs: Any) -> dict[str, Any]:
        self.last_request = kwargs
        return {"stream": list(self._events)}


class _FakeSession:
    """Stand-in for ``boto3.Session`` — records region/profile."""
    #: A boto3 session's events, where the app registers its egress guard's before-send hook.
    events = types.SimpleNamespace(register_first=lambda *_a, **_k: None)

    last_profile: str | None = "UNSET"

    def __init__(self, profile_name: str | None = None) -> None:
        type(self).last_profile = profile_name
        self._profile = profile_name

    def client(self, service: str, region_name: str | None = None, config=None) -> _FakeBedrockClient:
        assert service == "bedrock-runtime"
        type(self).last_region = region_name
        type(self).last_config = config
        return type(self).next_client


def _install_fake_boto3(monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]]) -> _FakeBedrockClient:
    """Inject a fake ``boto3`` module whose Session yields a client over *events*."""
    client = _FakeBedrockClient(events)
    _FakeSession.next_client = client  # type: ignore[attr-defined]
    _FakeSession.last_region = None  # type: ignore[attr-defined]
    _FakeSession.last_profile = "UNSET"  # type: ignore[attr-defined]
    fake = types.ModuleType("boto3")
    fake.Session = _FakeSession  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "boto3", fake)
    return client


def _text_event(text: str) -> dict[str, Any]:
    return {"contentBlockDelta": {"delta": {"text": text}}}


def _usage_event(in_tok: int, out_tok: int) -> dict[str, Any]:
    return {"metadata": {"usage": {"inputTokens": in_tok, "outputTokens": out_tok}}}


def _stop_event(reason: str = "end_turn") -> dict[str, Any]:
    """The ``messageStop`` a Converse answer ends with, before its ``metadata``."""
    return {"messageStop": {"stopReason": reason}}


# ── Tests ────────────────────────────────────────────────────────────────


def test_module_imports_without_boto3_and_registers_type() -> None:
    """Importing the app's provider module is SDK-free and registers the ``bedrock``
    type (the app loader imports provider.py, which triggers register_type)."""
    import provider  # noqa: F401  (app-local; registers on import)
    from personalclaw.sdk.model import get_default_registry

    assert get_default_registry().capability_of("bedrock").type == "bedrock"
    # boto3 must NOT be pulled in merely by importing the provider module.
    assert "boto3" not in sys.modules


@pytest.mark.asyncio
async def test_stream_emits_text_then_complete_with_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    from provider import BedrockProvider

    events = [
        _text_event("Hello"),
        _text_event(", world"),
        _stop_event(),
        _usage_event(120, 8),
    ]
    _install_fake_boto3(monkeypatch, events)

    # No credential argument — construction must succeed.
    provider = BedrockProvider(model="anthropic.claude-sonnet-4-20250514-v1:0", region="us-west-2")
    await provider.start()

    seen = [ev async for ev in provider.stream("hi")]

    text_chunks = [e for e in seen if e.kind == EVENT_TEXT_CHUNK]
    completes = [e for e in seen if e.kind == EVENT_COMPLETE]
    assert [e.text for e in text_chunks] == ["Hello", ", world"]
    assert len(completes) == 1
    done = completes[0]
    assert done.input_tokens == 120
    assert done.output_tokens == 8
    # 120 / 200000 * 100 = 0.06
    assert done.context_usage_pct == pytest.approx(0.06)
    assert provider.context_usage_pct() == pytest.approx(0.06)


@pytest.mark.asyncio
async def test_start_honors_region_and_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    from provider import BedrockProvider

    _install_fake_boto3(monkeypatch, [])
    provider = BedrockProvider(model="m", region="eu-central-1", profile_name="prod")
    await provider.start()
    assert _FakeSession.last_region == "eu-central-1"  # type: ignore[attr-defined]
    assert _FakeSession.last_profile == "prod"


@pytest.mark.asyncio
async def test_default_chain_when_no_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    from provider import BedrockProvider

    _install_fake_boto3(monkeypatch, [])
    provider = BedrockProvider(model="m")  # no profile → default chain
    await provider.start()
    # A no-profile provider must construct Session() without profile_name.
    assert _FakeSession.last_profile is None


def test_no_hardcoded_default_model_constant() -> None:
    """There is NO hardcoded default model id.
    The old ``DEFAULT_BEDROCK_MODEL`` constant (and the hardcoded value a later fix put in its place) are
    gone, and nothing picks a model in their place: a call names its binding or the
    instance's Default Model, or it is refused."""
    import provider as prov
    assert not hasattr(prov, "DEFAULT_BEDROCK_MODEL"), "no hardcoded default id may exist"
    assert not hasattr(prov, "_BEDROCK_FALLBACK_MODELS"), "no hardcoded fallback catalog may exist"


@pytest.mark.asyncio
async def test_an_unpinned_provider_picks_no_model_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``start()`` never picks a model: an unpinned provider stays unpinned, and both of its
    calls are refused before anything is sent or kept. It used to take a Claude from live
    discovery at ``start()``, so an unbound call answered on a model nobody chose."""
    import provider as prov
    from personalclaw.sdk.model import ProviderResolutionError

    client = _install_fake_boto3(monkeypatch, [_text_event("never sent")])
    p = prov.BedrockProvider(model="")
    await p.start()
    assert p._model_id == ""
    for call in (lambda: p.stream("hi"), lambda: p.complete([{"role": "user", "content": "hi"}])):
        with pytest.raises(ProviderResolutionError, match="No model is chosen for this call"):
            async for _event in call():
                pass
    assert client.last_request is None, "no request went out"
    assert p._history == []


@pytest.mark.asyncio
async def test_system_prompt_and_history_forwarded(monkeypatch: pytest.MonkeyPatch) -> None:
    from provider import BedrockProvider

    client = _install_fake_boto3(
        monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)]
    )
    provider = BedrockProvider(model="m", system_prompt="Be terse.")
    await provider.start()
    _ = [ev async for ev in provider.stream("first")]

    req = client.last_request
    assert req is not None
    assert req["modelId"] == "m"
    assert req["system"] == [{"text": "Be terse."}]
    # User turn recorded in Converse content shape. (messages aliases the
    # provider's history list, which also gains the assistant turn after the
    # stream completes — so assert the user turn is present, not that it's last.)
    assert {"role": "user", "content": [{"text": "first"}]} in req["messages"]
    # And the assistant reply was appended to history for the next turn.
    assert {"role": "assistant", "content": [{"text": "ok"}]} in provider._history


def test_bedrock_declares_vision_capability() -> None:
    """Bedrock serves vision models (Nova, Claude, Gemma-VL, Qwen-VL) — its capability
    descriptor MUST advertise VISION, or resolve_provider_for_use_case can't build a
    provider for a bound image_modality model and vision/ocr nodes silently produce
    nothing (the video-extraction bug)."""
    from provider import BEDROCK_CAPABILITY
    from personalclaw.llm.capabilities import Capability

    assert Capability.VISION in BEDROCK_CAPABILITY.capabilities
    assert BEDROCK_CAPABILITY.supports_vision is True


def test_translate_messages_converts_image_blocks() -> None:
    """The multimodal content-block shape the knowledge vision nodes emit
    ({type:text} + {type:image_url, image_url:{url:data-url}}) must become Converse
    content blocks (text + {image:{format,source:{bytes}}}) — else a stringified list
    reaches the model as garbage and vision returns nothing."""
    import base64

    from provider import _translate_messages

    raw = b"\xff\xd8\xff\xe0jpegbytes"
    data_url = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
    messages = [{"role": "user", "content": [
        {"type": "text", "text": "describe"},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]}]
    _system, out = _translate_messages(messages)
    assert len(out) == 1
    blocks = out[0]["content"]
    assert {"text": "describe"} in blocks
    img = [b for b in blocks if "image" in b]
    assert len(img) == 1
    assert img[0]["image"]["format"] == "jpeg"
    assert img[0]["image"]["source"]["bytes"] == raw  # decoded, not the data-url string


def test_translate_messages_plain_string_unchanged() -> None:
    """A plain string content (the common case) still becomes one text block."""
    from provider import _translate_messages

    _system, out = _translate_messages([{"role": "user", "content": "hello"}])
    assert out == [{"role": "user", "content": [{"text": "hello"}]}]


def test_data_url_to_converse_image_normalises_and_rejects() -> None:
    from provider import _data_url_to_converse_image

    # jpg → jpeg
    import base64
    b = base64.b64encode(b"x").decode()
    assert _data_url_to_converse_image(f"data:image/jpg;base64,{b}")["image"]["format"] == "jpeg"
    # a non-data URL is rejected (None), never a corrupt block
    assert _data_url_to_converse_image("https://example.com/x.png") is None
    assert _data_url_to_converse_image("") is None


@pytest.mark.asyncio
async def test_factory_requires_no_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry factory builds a Bedrock provider with no credential_store."""
    from provider import _factory
    from personalclaw.llm.registry import ProviderEntry

    _install_fake_boto3(monkeypatch, [])
    entry = ProviderEntry(
        name="bedrock",
        type="bedrock",
        model="anthropic.claude-sonnet-4-20250514-v1:0",
        options={"region": "us-west-2", "profile": "dev"},
    )
    # No credential_store kwarg — must not raise CredentialMissing.
    provider = _factory(entry=entry)
    await provider.start()
    assert _FakeSession.last_region == "us-west-2"  # type: ignore[attr-defined]
    assert _FakeSession.last_profile == "dev"


@pytest.mark.asyncio
async def test_stream_always_sends_max_tokens_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unconfigured provider STILL sends ``inferenceConfig.maxTokens``.

    Omitting it lets Converse apply its low per-model default output cap, which
    truncates large streamed tool-call JSON (e.g. write_file with a big content)
    — the args then parse to ``{}`` and the tool reports a missing argument.
    """
    from provider import _DEFAULT_MAX_TOKENS, BedrockProvider

    client = _install_fake_boto3(
        monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)]
    )
    provider = BedrockProvider(model="m")  # no max_tokens configured
    await provider.start()
    _ = [ev async for ev in provider.stream("hi")]

    req = client.last_request
    assert req is not None
    assert req["inferenceConfig"]["maxTokens"] == _DEFAULT_MAX_TOKENS


@pytest.mark.asyncio
async def test_complete_sends_max_tokens_and_accumulates_large_tool_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """complete() (native-loop path) sends the cap AND accumulates a tool call's
    streamed input JSON across many fragments into one complete EVENT_TOOL_CALL."""
    from personalclaw.llm.base import EVENT_TOOL_CALL
    from provider import _DEFAULT_MAX_TOKENS, BedrockProvider

    # A write_file call whose `content` arrives as many input-JSON fragments —
    # the exact shape that truncates under a low default cap.
    big = "x" * 5000
    full_args = f'{{"path": "PLAN.md", "content": "{big}"}}'
    frags = [full_args[i : i + 64] for i in range(0, len(full_args), 64)]
    events: list[dict[str, Any]] = [
        {"contentBlockStart": {"contentBlockIndex": 0,
                               "start": {"toolUse": {"toolUseId": "tu1", "name": "write_file"}}}},
    ]
    events += [{"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolUse": {"input": f}}}}
               for f in frags]
    events += [
        {"contentBlockStop": {"contentBlockIndex": 0}},
        _stop_event("tool_use"),
        _usage_event(10, 2),
    ]
    client = _install_fake_boto3(monkeypatch, events)
    provider = BedrockProvider(model="m")
    await provider.start()

    seen = [ev async for ev in provider.complete([{"role": "user", "content": "build"}],
                                                  tools=[{"name": "write_file",
                                                          "description": "w",
                                                          "parameters": {"type": "object"}}])]

    assert client.last_request["inferenceConfig"]["maxTokens"] == _DEFAULT_MAX_TOKENS
    calls = [e for e in seen if e.kind == EVENT_TOOL_CALL]
    assert len(calls) == 1
    assert calls[0].tool_input == full_args  # reassembled intact, not truncated


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["stream", "complete"])
async def test_an_answer_cut_at_its_cap_says_so_on_its_terminal_event(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Core tells a model that ran out of output room from one that finished by the terminal
    event's stop reason. Converse names it in ``messageStop``, which this app never read, so a
    call that spent its whole cap on nothing read as a finished, healthy answer."""
    from provider import BedrockProvider

    events = [{"messageStop": {"stopReason": "max_tokens"}}, _usage_event(39_311, 8_192)]
    _install_fake_boto3(monkeypatch, events)
    provider = BedrockProvider(model="m")
    await provider.start()

    stream = (
        provider.stream("audit it")
        if path == "stream"
        else provider.complete([{"role": "user", "content": "audit it"}])
    )
    (done,) = [ev async for ev in stream if ev.kind == EVENT_COMPLETE]
    assert (done.stop_reason, done.output_tokens) == ("max_tokens", 8_192)


@pytest.mark.asyncio
async def test_a_finished_answer_says_how_it_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    from provider import BedrockProvider

    _install_fake_boto3(
        monkeypatch,
        [_text_event("ok"), {"messageStop": {"stopReason": "end_turn"}}, _usage_event(5, 1)],
    )
    provider = BedrockProvider(model="m")
    await provider.start()
    seen = [ev async for ev in provider.complete([{"role": "user", "content": "hi"}])]
    assert [ev.stop_reason for ev in seen if ev.kind == EVENT_COMPLETE] == ["end_turn"]



# ── An answer cut off before its messageStop ──


def _tool_start(index: int = 0, name: str = "write_file") -> dict[str, Any]:
    return {
        "contentBlockStart": {
            "contentBlockIndex": index,
            "start": {"toolUse": {"toolUseId": "tu1", "name": name}},
        }
    }


def _tool_input(fragment: str, index: int = 0) -> dict[str, Any]:
    delta = {"toolUse": {"input": fragment}}
    return {"contentBlockDelta": {"contentBlockIndex": index, "delta": delta}}


async def _read(events) -> tuple[list, BaseException | None]:
    seen: list = []
    try:
        async for event in events:
            seen.append(event)
    except Exception as exc:  # noqa: BLE001 — the test asserts on what it was
        return seen, exc
    return seen, None


_WRITE = [{"name": "write_file", "description": "w", "parameters": {"type": "object"}}]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["stream", "complete"])
async def test_an_answer_cut_before_its_message_stop_is_cut_off(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A Converse stream that ends before its ``messageStop`` (a connection closed part way, a
    body cut short) was read as a finished answer: an EVENT_COMPLETE with no stop reason, and in
    ``complete()`` a call whose arguments never finished. Now the stream is cut off: what arrived
    is passed on, then it raises, and nothing that waits for the answer's end is emitted."""
    from personalclaw.llm.base import EVENT_TOOL_CALL
    from provider import BedrockProvider

    _install_fake_boto3(
        monkeypatch,
        [_text_event("Here is the first half"), _tool_start(), _tool_input('{"path": "PLAN')],
    )
    provider = BedrockProvider(model="m")
    await provider.start()
    events = (
        provider.stream("plan it")
        if path == "stream"
        else provider.complete([{"role": "user", "content": "plan it"}], tools=_WRITE)
    )
    seen, raised = await _read(events)

    assert [e.kind for e in seen] == [EVENT_TEXT_CHUNK], [e.kind for e in seen]
    assert not [e for e in seen if e.kind in (EVENT_TOOL_CALL, EVENT_COMPLETE)]
    assert type(raised).__name__ == "AnswerCutOff", raised
    assert str(raised) == (
        "the Bedrock stream for m ended before messageStop arrived: the answer was cut off"
    )


@pytest.mark.asyncio
async def test_a_call_that_failed_is_still_its_own_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream that RAISED ends before its messageStop too, and is said as what it was."""
    from provider import BedrockProvider

    class _Fails:
        def __iter__(self):
            yield _text_event("Here is")
            raise ConnectionResetError("the connection was reset")

    client = _install_fake_boto3(monkeypatch, [])
    client.converse_stream = lambda **_kw: {"stream": _Fails()}  # type: ignore[method-assign]
    provider = BedrockProvider(model="m")
    await provider.start()
    seen, raised = await _read(provider.complete([{"role": "user", "content": "hi"}]))

    assert [e.text for e in seen] == ["Here is"]
    assert isinstance(raised, ConnectionResetError), raised


@pytest.mark.asyncio
async def test_a_whole_answers_call_carries_how_the_answer_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from personalclaw.llm.base import EVENT_TOOL_CALL
    from provider import BedrockProvider

    events = [
        _tool_start(),
        _tool_input('{"path": "PLAN.md"}'),
        {"contentBlockStop": {"contentBlockIndex": 0}},
        _stop_event("tool_use"),
        _usage_event(10, 2),
    ]
    _install_fake_boto3(monkeypatch, events)
    provider = BedrockProvider(model="m")
    await provider.start()
    seen, raised = await _read(
        provider.complete([{"role": "user", "content": "plan it"}], tools=_WRITE)
    )

    assert raised is None, raised
    assert [e.kind for e in seen] == [EVENT_TOOL_CALL, EVENT_COMPLETE]
    assert (seen[0].title, seen[0].tool_input, seen[0].stop_reason) == (
        "write_file",
        '{"path": "PLAN.md"}',
        "tool_use",
    )
    assert seen[1].stop_reason == "tool_use"


# ── Friendly error mapping (data-retention policy restriction) ──

def test_friendly_bedrock_error_maps_data_retention():
    """A data-retention ValidationException becomes an actionable message naming
    the model (no per-request fix exists; the user must pick another model)."""
    from provider import _friendly_bedrock_error
    from personalclaw.llm.registry import ProviderResolutionError

    raw = Exception(
        "An error occurred (ValidationException) when calling the ConverseStream "
        "operation: The model returned the following errors: data retention mode "
        "'default' is not available for this model"
    )
    mapped = _friendly_bedrock_error(raw, "global.anthropic.claude-fable-5")
    assert isinstance(mapped, ProviderResolutionError)
    assert "global.anthropic.claude-fable-5" in str(mapped)
    assert "data-retention" in str(mapped) or "data retention" in str(mapped)


def test_friendly_bedrock_error_passes_through_other_errors():
    from provider import _friendly_bedrock_error

    raw = ValueError("some other failure")
    assert _friendly_bedrock_error(raw, "amazon.nova-pro-v1:0") is raw


# ── Provider-qualified model id stripping (active_models.json ref form) ──

def test_bare_model_id_strips_provider_prefix():
    """A chat session stores its model as "Provider:bare-id"; the SDK must get
    the bare id, or AWS replies "model identifier is invalid"."""
    from provider import _bare_model_id
    assert _bare_model_id("Bedrock:global.anthropic.claude-opus-4-8", "fb") == "global.anthropic.claude-opus-4-8"
    assert _bare_model_id("Bedrock:us.anthropic.claude-3-7-sonnet-20250219-v1:0", "fb") == "us.anthropic.claude-3-7-sonnet-20250219-v1:0"


def test_bare_model_id_preserves_real_ids_and_versions():
    """Never mangle a real id whose first colon is the version suffix, or a
    bare/unprefixed id."""
    from provider import _bare_model_id
    # version colon (no dotted vendor namespace before it) is preserved
    assert _bare_model_id("anthropic.claude-sonnet-4-20250514-v1:0", "fb") == "anthropic.claude-sonnet-4-20250514-v1:0"
    assert _bare_model_id("global.anthropic.claude-opus-4-8", "fb") == "global.anthropic.claude-opus-4-8"


def test_bare_model_id_empty_uses_fallback():
    from provider import _bare_model_id
    assert _bare_model_id("", "the-fallback") == "the-fallback"
    assert _bare_model_id(None, "the-fallback") == "the-fallback"


# ── MCP tool-name sanitization for Converse ──

def test_tool_names_sanitized_for_converse_and_reverse_mapped():
    """Bedrock's toolSpec.name must match [a-zA-Z0-9_-]+; MCP tools are
    slash-namespaced (mcp/GitHub/X). Names are sanitized in BOTH the toolConfig
    and historical toolUse blocks (they must agree), and the name Bedrock returns
    reverse-maps to the real tool id so the loop dispatches the right tool."""
    import re as _re
    from provider import (
        _build_tool_name_maps,
        _translate_messages,
        _translate_tools,
    )

    tools = [
        {"function": {"name": "mcp/search/fetch_page", "description": "d", "parameters": {}}},
        {"function": {"name": "mcp/search/delegate", "description": "d", "parameters": {}}},
        {"function": {"name": "read_file", "description": "d", "parameters": {}}},
    ]
    fwd, rev = _build_tool_name_maps(tools)

    cfg = _translate_tools(tools, fwd)
    names = [t["toolSpec"]["name"] for t in cfg["tools"]]
    for n in names:
        assert _re.fullmatch(r"[a-zA-Z0-9_-]+", n), f"illegal Bedrock tool name: {n!r}"
    # round-trip: every safe name reverses to a real name
    assert rev[fwd["mcp/search/fetch_page"]] == "mcp/search/fetch_page"
    assert fwd["read_file"] == "read_file"  # already-legal name untouched

    # historical toolUse uses the SAME safe name as the config (Bedrock rejects
    # a toolUse whose name isn't in the toolConfig)
    _sys, msgs = _translate_messages(
        [{"role": "assistant", "tool_calls": [
            {"id": "t1", "function": {"name": "mcp/search/fetch_page", "arguments": "{}"}}]}],
        fwd,
    )
    hist_names = [b["toolUse"]["name"] for m in msgs for b in m["content"] if "toolUse" in b]
    assert hist_names == [fwd["mcp/search/fetch_page"]]


def test_tool_name_sanitize_disambiguates_collisions():
    """Two distinct names that sanitize to the same string stay distinct."""
    from provider import _build_tool_name_maps
    fwd, rev = _build_tool_name_maps([
        {"function": {"name": "mcp/a/x"}},
        {"function": {"name": "mcp:a:x"}},  # also → mcp_a_x
    ])
    assert fwd["mcp/a/x"] != fwd["mcp:a:x"], "collision not disambiguated"
    assert len(rev) == 2  # both reversible


def test_orphan_tooluse_gets_synthetic_result():
    """An assistant toolUse with no following tool result (turn cancelled
    mid-inference) is paired with a synthetic toolResult so Converse accepts the
    replayed history instead of raising 'Expected toolResult blocks at …'."""
    from provider import _translate_messages

    # Goal-loop history shape: a cancelled turn left a dangling tool call, then
    # the next cycle's nudge appended a fresh user message.
    messages = [
        {"role": "system", "content": "be helpful"},
        {"role": "user", "content": "do the thing"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "tooluse_9ddQqs", "type": "function",
                 "function": {"name": "fs_read", "arguments": "{}"}}
            ],
        },
        {"role": "user", "content": "next cycle nudge"},  # orphaned the toolUse
    ]
    _sys, msgs = _translate_messages(messages)

    # The toolUse turn must be immediately followed by a user turn whose first
    # block is the matching toolResult.
    tooluse_idx = next(
        i for i, m in enumerate(msgs)
        if any("toolUse" in b for b in m["content"])
    )
    nxt = msgs[tooluse_idx + 1]
    assert nxt["role"] == "user"
    result_ids = [
        b["toolResult"]["toolUseId"] for b in nxt["content"] if "toolResult" in b
    ]
    assert "tooluse_9ddQqs" in result_ids
    # The original nudge text survives as its own later turn.
    assert any(
        any(b.get("text") == "next cycle nudge" for b in m["content"])
        for m in msgs
    )


def test_orphan_toolresult_is_dropped():
    """A toolResult that answers no preceding toolUse is dropped (Converse
    rejects an unmatched toolResult too)."""
    from provider import _translate_messages

    messages = [
        {"role": "user", "content": "hi"},
        {"role": "tool", "tool_call_id": "ghost", "content": "stale result"},
        {"role": "assistant", "content": "ok"},
    ]
    _sys, msgs = _translate_messages(messages)
    for m in msgs:
        for b in m.get("content", []):
            assert "toolResult" not in b, "orphan toolResult should be dropped"


def test_wellformed_tool_pair_unchanged():
    """A properly paired toolUse/toolResult history is left intact (no spurious
    synthetic results)."""
    from provider import _translate_messages

    messages = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "t1", "type": "function",
                 "function": {"name": "fs_read", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "file contents"},
        {"role": "assistant", "content": "done"},
    ]
    _sys, msgs = _translate_messages(messages)
    results = [
        b["toolResult"] for m in msgs for b in m["content"] if "toolResult" in b
    ]
    assert len(results) == 1
    assert results[0]["toolUseId"] == "t1"
    assert results[0]["content"][0]["text"] == "file contents"


def test_translate_messages_never_emits_empty_text_blocks() -> None:
    """Converse rejects the whole request when ANY text block is "" —
    ("text content blocks must be non-empty"). Empty texts occur legitimately
    (a tool that printed nothing, an empty user/assistant turn), so every
    emission site must map "" to a non-empty placeholder."""
    from provider import _translate_messages

    messages = [
        {"role": "user", "content": ""},
        {"role": "assistant", "content": None},
        {"role": "user", "content": [{"type": "text", "text": ""}]},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "t1", "type": "function",
                 "function": {"name": "fs_read", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": ""},
    ]
    _sys, msgs = _translate_messages(messages)
    for m in msgs:
        for b in m["content"]:
            if "text" in b:
                assert b["text"].strip(), f"empty text block leaked: {m}"
            if "toolResult" in b:
                for tb in b["toolResult"]["content"]:
                    if "text" in tb:
                        assert tb["text"].strip(), f"empty toolResult text leaked: {m}"


# ── Prompt caching: the Converse cachePoint translation ───────────────────────
#
# Core places a NEUTRAL `_cache_hint` marker on exactly one message and never learns
# Converse's syntax; this app turns that marker into a `cachePoint` content block. These
# tests pin the translation at the payload level, which is the substitute for a live
# multi-turn Bedrock drive (no usable Bedrock credentials in this environment).

_CACHE_POINT = {"cachePoint": {"type": "default"}}


def _blocks_with_cache_point(payload: object) -> int:
    """How many cachePoint blocks appear anywhere inside ``payload``."""
    if isinstance(payload, dict):
        return sum(
            (1 if key == "cachePoint" else 0) + _blocks_with_cache_point(value)
            for key, value in payload.items()
        )
    if isinstance(payload, list):
        return sum(_blocks_with_cache_point(item) for item in payload)
    return 0


def test_unhinted_messages_emit_no_cache_point() -> None:
    """The byte-identity floor: with no marker present, the translation is exactly what
    it was — an undeclared turn must not silently start paying for writes."""
    from provider import _translate_messages

    system, out = _translate_messages(
        [
            {"role": "system", "content": "stable head"},
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
    )
    assert system == [{"text": "stable head"}]
    assert out == [
        {"role": "user", "content": [{"text": "hello"}]},
        {"role": "assistant", "content": [{"text": "hi"}]},
    ]
    assert _blocks_with_cache_point(system) + _blocks_with_cache_point(out) == 0


def test_hinted_message_gets_a_cache_point_and_only_that_message() -> None:
    """The checkpoint follows the hinted message's blocks — and nothing else's."""
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import _translate_messages

    _system, out = _translate_messages(
        [
            {"role": "user", "content": "first", CACHE_HINT_KEY: {"generation": 0}},
            {"role": "assistant", "content": "second"},
        ]
    )
    assert out[0]["content"] == [{"text": "first"}, _CACHE_POINT]
    assert out[1]["content"] == [{"text": "second"}]
    assert _blocks_with_cache_point(out) == 1


def test_the_checkpoint_is_last_not_first() -> None:
    """Everything BEFORE a cachePoint is cached, so a checkpoint that led the block list
    would cache nothing at all."""
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import _translate_messages

    _system, out = _translate_messages(
        [
            {
                "role": "user",
                "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}],
                CACHE_HINT_KEY: {"generation": 3},
            }
        ]
    )
    blocks = out[0]["content"]
    assert blocks[-1] == _CACHE_POINT
    assert "cachePoint" not in blocks[0]
    assert blocks[:-1] == [{"text": "a"}, {"text": "b"}]


def test_hinted_system_message_puts_the_checkpoint_at_the_end_of_system() -> None:
    """Converse serves ``system`` ahead of ``messages[0]``, so a checkpoint there caches
    the whole stable head."""
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import _translate_messages

    system, out = _translate_messages(
        [
            {"role": "system", "content": "stable head", CACHE_HINT_KEY: {"generation": 0}},
            {"role": "user", "content": "go"},
        ]
    )
    assert system == [{"text": "stable head"}, _CACHE_POINT]
    assert _blocks_with_cache_point(out) == 0


def test_hinted_assistant_tool_calls_message_marks_its_last_block() -> None:
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import _translate_messages

    _system, out = _translate_messages(
        [
            {"role": "user", "content": "go"},
            {
                "role": "assistant",
                "content": "calling",
                "tool_calls": [{"id": "t1", "function": {"name": "ls", "arguments": "{}"}}],
                CACHE_HINT_KEY: {"generation": 0},
            },
            {"role": "tool", "tool_call_id": "t1", "content": "out"},
        ]
    )
    assistant = next(m for m in out if m["role"] == "assistant")
    assert assistant["content"][-1] == _CACHE_POINT
    assert "toolUse" in assistant["content"][-2]


@pytest.mark.parametrize("content", ["", None])
def test_a_hint_on_an_empty_span_is_a_no_op(content) -> None:
    """No block to follow ⇒ no checkpoint. Marking an empty system span would charge a
    cache write for nothing."""
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import _translate_messages

    system, _out = _translate_messages(
        [{"role": "system", "content": content, CACHE_HINT_KEY: {"generation": 0}}]
    )
    assert system == []


def test_a_hint_on_a_tool_result_is_a_no_op_and_keeps_the_group_contiguous() -> None:
    """Core never hints a tool result. If one ever arrived, degrading to "no checkpoint"
    costs a cache hit; splitting the merged toolResult turn would cost the request."""
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import _translate_messages

    _system, out = _translate_messages(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "t1", "function": {"name": "ls", "arguments": "{}"}},
                    {"id": "t2", "function": {"name": "cat", "arguments": "{}"}},
                ],
            },
            {"role": "tool", "tool_call_id": "t1", "content": "a", CACHE_HINT_KEY: {"generation": 0}},
            {"role": "tool", "tool_call_id": "t2", "content": "b"},
        ]
    )
    results = [m for m in out if m["role"] == "user"]
    assert len(results) == 1, "the two tool results must stay in ONE contiguous user turn"
    assert all("toolResult" in b for b in results[0]["content"])
    assert _blocks_with_cache_point(out) == 0


#: A per-turn note shaped like the one core's native loop writes: fenced as the runtime's.
_FENCED_NOTE = (
    "<system-note>\nThe runtime added this note; the user did not write it.\n\n"
    "[tool catalog] listed tools\n</system-note>"
)


def _turns_that_are_only_the_note(messages: list[dict], note: str) -> list[dict]:
    """Every turn whose whole content is the note: the note sent as a turn of its own."""
    return [
        m for m in messages if m.get("content") and all(b.get("text") == note for b in m["content"])
    ]


def test_the_volatile_turn_note_rides_the_last_user_turn_not_system() -> None:
    """Converse serves ``system`` first, so a note whose content changes every turn must
    not sit in the cacheable head — otherwise the prefix differs every turn and no
    checkpoint is ever read. It ends the request inside the user's own turn instead."""
    from provider import _translate_messages

    system, out = _translate_messages(
        [
            {"role": "system", "content": "stable head"},
            {"role": "user", "content": "go"},
            {"role": "system", "content": "turn 7 note", "_volatile": True},
        ]
    )
    assert system == [{"text": "stable head"}], "the volatile note must NOT be in system"
    assert out == [{"role": "user", "content": [{"text": "go"}, {"text": "turn 7 note"}]}]


def test_a_note_after_a_tool_result_rides_that_turn_never_as_a_turn_of_its_own() -> None:
    """The turn the note was answered in: she asked, the model saved it with a tool, the result
    came back. Carried as a user turn of its own, the catalog note was the newest thing she had
    "said", and the model replied to it in her chat. The last user turn is the tool result's, the
    result first, and the note follows it there."""
    from provider import _translate_messages

    _system, out = _translate_messages(
        [
            {"role": "user", "content": "Remember: the dishwasher goes left of the sink."},
            {"role": "system", "content": _FENCED_NOTE, "_volatile": True},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "t1", "function": {"name": "remember", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "t1", "content": "Saved."},
        ]
    )
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[-1]["content"] == [
        {"toolResult": {"toolUseId": "t1", "content": [{"text": "Saved."}]}},
        {"text": _FENCED_NOTE},
    ]
    assert out[0] == {
        "role": "user",
        "content": [{"text": "Remember: the dishwasher goes left of the sink."}],
    }
    assert _turns_that_are_only_the_note(out, _FENCED_NOTE) == []


def test_the_note_follows_the_cache_point_on_the_users_own_turn() -> None:
    """The first inference of a turn: the checkpoint closes the user's message, and the note,
    which changes every turn, comes after it — outside the cached prefix."""
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import _translate_messages

    _system, out = _translate_messages(
        [
            {"role": "user", "content": "go", CACHE_HINT_KEY: {"generation": 0}},
            {"role": "system", "content": "turn note", "_volatile": True},
        ]
    )
    assert out == [{"role": "user", "content": [{"text": "go"}, _CACHE_POINT, {"text": "turn note"}]}]


def test_a_note_rides_the_turn_the_orphan_repair_adds() -> None:
    """An interrupted tool call is answered by a synthetic result turn at the end; the note rides
    that turn too, rather than standing alone after it."""
    from provider import _ORPHAN_TOOL_RESULT_TEXT, _translate_messages

    _system, out = _translate_messages(
        [
            {"role": "user", "content": "go"},
            {"role": "system", "content": "turn note", "_volatile": True},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "t9", "function": {"name": "cat", "arguments": "{}"}}],
            },
        ]
    )
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[-1]["content"] == [
        {"toolResult": {"toolUseId": "t9", "content": [{"text": _ORPHAN_TOOL_RESULT_TEXT}]}},
        {"text": "turn note"},
    ]


def test_multiple_volatile_notes_ship_once_each_in_order() -> None:
    from provider import _translate_messages

    _system, out = _translate_messages(
        [
            {"role": "user", "content": "go"},
            {"role": "system", "content": "note A", "_volatile": True},
            {"role": "system", "content": "note B", "_volatile": True},
        ]
    )
    assert out == [{"role": "user", "content": [{"text": "go"}, {"text": "note A"}, {"text": "note B"}]}]


# ── Posture declaration + cache-usage reporting ──────────────────────────────


def test_bedrock_declares_explicit_on_both_the_capability_and_the_instance() -> None:
    """The declarative twin and the instance the factory returns must agree: a capability
    promising cache reads while the provider places no marker is worse than NONE."""
    from personalclaw.sdk.model import PromptCache
    from provider import BEDROCK_CAPABILITY, BedrockProvider

    assert BEDROCK_CAPABILITY.prompt_cache is PromptCache.EXPLICIT
    assert BedrockProvider.prompt_cache is PromptCache.EXPLICIT
    assert BedrockProvider(model="m").prompt_cache is PromptCache.EXPLICIT


def test_read_cache_usage_maps_converse_fields_and_tolerates_junk() -> None:
    from provider import _read_cache_usage

    assert _read_cache_usage(
        {"inputTokens": 9, "cacheReadInputTokens": 1234, "cacheWriteInputTokens": 56}
    ) == (56, 1234)
    assert _read_cache_usage({}) == (0, 0)  # an uncached turn omits the keys
    assert _read_cache_usage({"cacheReadInputTokens": None}) == (0, 0)
    assert _read_cache_usage({"cacheReadInputTokens": "nope"}) == (0, 0)
    assert _read_cache_usage({"cacheReadInputTokens": -5}) == (0, 0)


@pytest.mark.asyncio
async def test_complete_sends_the_cache_point_on_the_wire_and_reports_cache_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end at the payload level: a marked multi-turn history reaches Converse
    carrying exactly one ``cachePoint``, and the terminal event reports the cache read
    Converse returned. This is what a live Bedrock-Anthropic drive would show, asserted
    against the request the provider actually built."""
    from personalclaw.sdk.model import CACHE_HINT_KEY
    from provider import BedrockProvider

    events: list[dict[str, Any]] = [
        _text_event("second turn"),
        _stop_event(),
        {
            "metadata": {
                "usage": {
                    "inputTokens": 12,
                    "outputTokens": 3,
                    "cacheReadInputTokens": 4096,
                    "cacheWriteInputTokens": 0,
                }
            }
        },
    ]
    client = _install_fake_boto3(monkeypatch, events)
    provider = BedrockProvider(model="anthropic.claude-sonnet-4-v1:0")
    await provider.start()

    # A second turn: stable head + a completed first exchange, marker on the trailing
    # stable message, plus the per-turn volatile note core appends every turn.
    messages = [
        {"role": "system", "content": "stable assembled context"},
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "second question", CACHE_HINT_KEY: {"generation": 0}},
        {"role": "system", "content": "turn 2 note", "_volatile": True},
    ]
    seen = [ev async for ev in provider.complete(messages)]

    request = client.last_request
    assert request is not None
    assert _blocks_with_cache_point(request) == 1, "exactly one checkpoint per request"
    # The volatile note ends the user's turn, AFTER the checkpoint, so it is outside the
    # cached span — and the system head stayed stable.
    assert request["system"] == [{"text": "stable assembled context"}]
    assert request["messages"][-1] == {
        "role": "user",
        "content": [{"text": "second question"}, _CACHE_POINT, {"text": "turn 2 note"}],
    }

    done = [e for e in seen if e.kind == EVENT_COMPLETE]
    assert len(done) == 1
    assert done[0].cache_read_tokens == 4096
    assert done[0].cache_creation_tokens == 0


# ── Per-call sampling settings (best-of-N) + the served window ─────────


def _bedrock_built(options: dict, **build_kwargs: Any):
    from personalclaw.llm.registry import ProviderEntry
    from provider import _factory

    entry = ProviderEntry(name="bedrock", type="bedrock", model="m", options=options)
    return _factory(entry=entry, **build_kwargs)


@pytest.mark.asyncio
async def test_a_per_call_temperature_and_output_budget_reach_inference_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """best-of-N builds each candidate with a ``temperature`` build kwarg and core derives a
    per-model ``max_tokens``; Converse takes both in ``inferenceConfig``. The factory dropped
    both, so core reported every candidate "not sent at its requested temperature"."""
    client = _install_fake_boto3(
        monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)]
    )
    provider = _bedrock_built({"region": "us-west-2"}, temperature=0.8, max_tokens=2048)
    assert provider.sampling_temperature == 0.8

    await provider.start()
    _ = [ev async for ev in provider.stream("hi")]

    assert client.last_request["inferenceConfig"] == {"maxTokens": 2048, "temperature": 0.8}


def test_a_configured_max_tokens_wins_and_the_declared_zero_is_not_a_cap() -> None:
    from provider import _DEFAULT_MAX_TOKENS

    assert _bedrock_built({"max_tokens": 512}, max_tokens=2048)._max_tokens == 512
    # The schema's declared default is 0 ("leave it to the model"): never a zero-token ceiling.
    assert _bedrock_built({"max_tokens": 0}, max_tokens=2048)._max_tokens == 2048
    assert _bedrock_built({"max_tokens": 0})._max_tokens == _DEFAULT_MAX_TOKENS


# ── The output cap a model that thinks gets when the instance sets none ──
#
# Thinking counts against ``maxTokens``. At 8,192 a Claude model that reasons at length spent the
# whole cap before it wrote a word, and the turn ended with "the model ran out of output room".

#: The cap a Claude model that thinks is sent when the instance sets none.
_THINKING_DEFAULT = 64_000

#: Claude models that think on every request, with no reasoning effort sent, in the id forms a
#: binding names them by: an inference profile, a bare foundation-model id, a versioned suffix.
_THINKS_BY_DEFAULT = [
    "global.anthropic.claude-opus-5-5",
    "us.anthropic.claude-sonnet-5-5",
    "anthropic.claude-haiku-5-5-v1:0",
    "global.anthropic.claude-fable-5-1",
]


async def _cap_sent(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    *,
    path: str = "complete",
    options: dict | None = None,
    effort: str = "",
    per_call: int | None = None,
    **build_kwargs: Any,
) -> int:
    """The ``maxTokens`` one call to *model* carries, built the way core builds a bound model.
    *per_call* is the cap core asks for that one request (``complete``'s ``max_tokens``)."""
    from personalclaw.llm.registry import ProviderEntry
    from provider import _factory

    client = _install_fake_boto3(monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)])
    entry = ProviderEntry(name="bedrock", type="bedrock", model="", options={"max_tokens": 0, **(options or {})})
    built = _factory(entry=entry, model=model, **build_kwargs)
    await built.start()
    events = (
        built.stream("hi")
        if path == "stream"
        else built.complete(
            [{"role": "user", "content": "hi"}],
            reasoning_effort=effort,
            **({} if per_call is None else {"max_tokens": per_call}),
        )
    )
    _ = [ev async for ev in events]
    return client.last_request["inferenceConfig"]["maxTokens"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["complete", "stream"])
@pytest.mark.parametrize("model", _THINKS_BY_DEFAULT)
async def test_a_claude_model_that_thinks_by_default_gets_room_to_think_and_answer(
    monkeypatch: pytest.MonkeyPatch, model: str, path: str
) -> None:
    """🔴 Red before: with Max Output Tokens 0 these were sent 8,192, which their thinking alone
    could spend. They get 64,000, half the ceiling of every Claude model that thinks here."""
    assert await _cap_sent(monkeypatch, model, path=path) == _THINKING_DEFAULT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model", ["global.anthropic.claude-opus-4-7", "us.anthropic.claude-sonnet-4-6"]
)
async def test_a_claude_model_asked_for_a_reasoning_effort_gets_room_to_think(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    """🔴 Red before: an effort turns adaptive thinking on for a Claude model that takes it, and
    the request still carried 8,192."""
    assert await _cap_sent(monkeypatch, model, effort="high") == _THINKING_DEFAULT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "effort"),
    [
        # An older Claude that thinks only when asked, asked for nothing.
        ("us.anthropic.claude-sonnet-4-20250514-v1:0", ""),
        # It takes a thinking budget, never adaptive thinking, so it declares no levels and a
        # level asked of it is sent no thinking.
        ("us.anthropic.claude-sonnet-4-20250514-v1:0", "high"),
        # Not Claude: no thinking is sent to it, an effort or not.
        ("amazon.nova-pro-v1:0", ""),
        ("amazon.nova-pro-v1:0", "high"),
        # A later minor version is not taken for a listed one.
        ("global.anthropic.claude-opus-5-50", ""),
    ],
)
async def test_a_request_that_does_not_think_keeps_8192(
    monkeypatch: pytest.MonkeyPatch, model: str, effort: str
) -> None:
    assert await _cap_sent(monkeypatch, model, effort=effort) == 8_192


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["", "high"])
async def test_an_instances_max_output_tokens_wins_over_the_thinking_default(
    monkeypatch: pytest.MonkeyPatch, effort: str
) -> None:
    """The setting is sent as it is, above or below 64,000, and also when core asks a budget of
    its own for the call. This held before as well: it keeps the thinking default from ever
    overriding what the owner set."""
    model = "global.anthropic.claude-opus-5-5"
    assert await _cap_sent(monkeypatch, model, options={"max_tokens": 4000}, effort=effort) == 4000
    assert await _cap_sent(monkeypatch, model, options={"max_tokens": 64000}, effort=effort) == 64000
    assert (
        await _cap_sent(monkeypatch, model, options={"max_tokens": 4000}, effort=effort, max_tokens=2048)
        == 4000
    )


# ── The room core asks for one call, and each model's ceiling ──
#
# After a tool call cut at its output limit, core asks the next request of the turn for twice the
# room, on a provider that declares ``takes_output_cap``. Bedrock refuses a request above its
# model's ceiling, so the cap is held to it, and a model whose ceiling is not known is sent what it
# would be sent anyway.


def test_it_declares_the_per_call_cap_exactly_when_core_sends_one() -> None:
    """On a PersonalClaw that sends no per-call cap, the declaration would claim what nothing
    uses. ``requiresCoreFeatures`` does not list the feature: the app works without it."""
    import json
    from pathlib import Path

    from personalclaw.sdk.features import core_has
    from provider import BedrockProvider

    assert BedrockProvider.takes_output_cap is core_has("per-call-output-cap")
    manifest = json.loads((Path(__file__).parent / "app.json").read_text())
    assert "per-call-output-cap" not in manifest["requiresCoreFeatures"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "per_call"),
    [
        ("global.anthropic.claude-opus-5-5", 128_000),  # twice a cut at the thinking default
        ("global.anthropic.claude-opus-5-5", 100_000),
        ("us.anthropic.claude-sonnet-4-6", 16_384),  # twice a cut at 8,192, no thinking asked
        ("anthropic.claude-sonnet-4-5-20250929-v1:0", 16_384),
        ("us.anthropic.claude-haiku-4-5-20251001-v1:0", 64_000),
        ("us.anthropic.claude-opus-4-1-20250805-v1:0", 16_384),
        ("us.anthropic.claude-sonnet-4-20250514-v1:0", 16_384),  # a date is not a minor version
    ],
)
async def test_a_cap_core_asks_for_one_call_is_sent(
    monkeypatch: pytest.MonkeyPatch, model: str, per_call: int
) -> None:
    """🔴 Red before: ``complete`` took no cap for one request, so a call cut at its output limit
    was tried again with the same room and tended to be cut again."""
    assert await _cap_sent(monkeypatch, model, per_call=per_call) == per_call


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "options", "per_call", "ceiling"),
    [
        ("global.anthropic.claude-opus-5-5", {}, 256_000, 128_000),
        ("global.anthropic.claude-fable-5-1", {}, 256_000, 128_000),
        ("anthropic.claude-opus-4-5-20251101-v1:0", {}, 128_000, 64_000),
        ("us.anthropic.claude-haiku-4-5-20251001-v1:0", {}, 128_000, 64_000),
        ("us.anthropic.claude-opus-4-1-20250805-v1:0", {}, 64_000, 32_000),
        # A set cap above the ceiling would be refused outright: it is held to the ceiling too.
        ("global.anthropic.claude-opus-5-5", {"max_tokens": 200_000}, None, 128_000),
        ("anthropic.claude-sonnet-4-5-20250929-v1:0", {"max_tokens": 100_000}, None, 64_000),
    ],
)
async def test_no_cap_is_sent_above_the_models_ceiling(
    monkeypatch: pytest.MonkeyPatch, model: str, options: dict, per_call: int | None, ceiling: int
) -> None:
    assert await _cap_sent(monkeypatch, model, options=options, per_call=per_call) == ceiling


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "anyway"),
    [
        ("amazon.nova-pro-v1:0", 8_192),
        ("us.anthropic.claude-opus-4-20250514-v1:0", 8_192),  # Opus 4: no page gives its ceiling
        ("global.anthropic.claude-opus-5-50", 8_192),  # a later minor version is not its major
    ],
)
async def test_a_model_whose_ceiling_is_not_known_is_sent_what_it_would_be_anyway(
    monkeypatch: pytest.MonkeyPatch, model: str, anyway: int
) -> None:
    """A larger cap could be one the model refuses, which would end the turn on an error instead
    of on the note that the call was cut."""
    assert await _cap_sent(monkeypatch, model, per_call=16_384) == anyway


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        "global.anthropic.claude-opus-5-50",  # a later minor version than the table names
        "global.anthropic.claude-opus-6",
        "global.anthropic.claude-sonnet-5-7",
    ],
)
async def test_a_model_that_thinks_with_no_ceiling_listed_keeps_32000(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    """PersonalClaw's rule says these think adaptively, so a reasoning effort is sent to them, but
    this app does not know their ceiling. 64,000 could be more than one allows; 32,000, sent to
    every model that thought before, is not."""
    assert await _cap_sent(monkeypatch, model, effort="high") == 32_000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model", ["us.anthropic.claude-opus-4-1-20250805-v1:0", "us.anthropic.claude-opus-4-20250514-v1:0"]
)
async def test_an_older_claude_asked_to_think_is_never_sent_more_than_it_allows(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    """Opus 4 and 4.1 allow 32,000. They take a thinking budget, not adaptive thinking, so a
    reasoning effort asked of them is sent no thinking, and the request keeps 8,192."""
    client = _install_fake_boto3(monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)])
    provider = _bedrock_built({}, model=model)
    await provider.start()

    _ = [ev async for ev in provider.complete([{"role": "user", "content": "hi"}], reasoning_effort="high")]

    assert client.last_request["inferenceConfig"]["maxTokens"] == 8_192 <= 32_000
    assert "additionalModelRequestFields" not in client.last_request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "build_kwargs", "kept"),
    [
        ({"max_tokens": 4000}, {}, 4000),  # the instance's Max Output Tokens
        ({}, {"max_tokens": 2048}, 2048),  # the budget core built the provider with
    ],
)
async def test_a_cap_the_provider_was_built_with_wins_over_one_asked_for_one_call(
    monkeypatch: pytest.MonkeyPatch, options: dict, build_kwargs: dict, kept: int
) -> None:
    model = "global.anthropic.claude-opus-5-5"
    sent = await _cap_sent(monkeypatch, model, options=options, per_call=100_000, **build_kwargs)
    assert sent == kept


@pytest.mark.asyncio
async def test_the_room_rides_only_the_request_it_was_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _install_fake_boto3(monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)])
    provider = _bedrock_built({}, model="global.anthropic.claude-opus-5-5")
    await provider.start()
    messages = [{"role": "user", "content": "hi"}]

    sent = []
    for per_call in (128_000, None):
        _ = [ev async for ev in provider.complete(messages, max_tokens=per_call)]
        sent.append(client.last_request["inferenceConfig"]["maxTokens"])

    assert sent == [128_000, _THINKING_DEFAULT]


@pytest.mark.asyncio
async def test_behind_cores_spend_guard_the_room_reaches_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Core wraps every model it hands the native loop in its spend guard, which passes a per-call
    cap on only to a provider that declares it takes one."""
    from personalclaw.sdk.features import core_has

    if not core_has("per-call-output-cap"):
        pytest.skip("this PersonalClaw sends no per-call cap")
    from personalclaw.guardrails.model_call import ModelCallGuard

    client = _install_fake_boto3(monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)])
    provider = _bedrock_built({}, model="global.anthropic.claude-opus-5-5")
    await provider.start()
    guard = ModelCallGuard(provider, use_case="loops", provider_name="bedrock", model="m")
    assert guard.takes_output_cap is True

    messages = [{"role": "user", "content": "hi"}]
    _ = [ev async for ev in guard.complete(messages, max_tokens=128_000)]

    assert client.last_request["inferenceConfig"]["maxTokens"] == 128_000


@pytest.mark.asyncio
async def test_extended_thinking_drops_the_custom_temperature(monkeypatch: pytest.MonkeyPatch) -> None:
    """Thinking on Anthropic-on-Bedrock rejects a custom temperature, so a reasoning turn sends
    none; the output cap still goes."""
    client = _install_fake_boto3(monkeypatch, [_stop_event(), _usage_event(10, 2)])
    provider = _bedrock_built(
        {}, temperature=0.8, max_tokens=2048, model="global.anthropic.claude-opus-4-7"
    )
    await provider.start()

    _ = [ev async for ev in provider.complete([{"role": "user", "content": "q"}], reasoning_effort="high")]

    assert client.last_request["inferenceConfig"] == {"maxTokens": 2048}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model", ["m", "amazon.nova-pro-v1:0", "us.anthropic.claude-sonnet-4-20250514-v1:0"]
)
async def test_a_level_a_model_does_not_declare_keeps_its_temperature(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    """🔴 Red before: any level asked of any model dropped the temperature and sent thinking
    fields, which a model that declares no levels refuses. Nothing of the level is sent to it, so
    its turn samples at the temperature it was asked for."""
    client = _install_fake_boto3(monkeypatch, [_stop_event(), _usage_event(10, 2)])
    provider = _bedrock_built({}, temperature=0.8, max_tokens=2048, model=model)
    await provider.start()

    messages = [{"role": "user", "content": "q"}]
    _ = [ev async for ev in provider.complete(messages, reasoning_effort="high")]

    assert client.last_request["inferenceConfig"] == {"maxTokens": 2048, "temperature": 0.8}
    assert "additionalModelRequestFields" not in client.last_request


@pytest.mark.asyncio
async def test_no_per_call_temperature_sends_none(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _install_fake_boto3(
        monkeypatch, [_text_event("ok"), _stop_event(), _usage_event(10, 2)]
    )
    provider = _bedrock_built({})
    assert provider.sampling_temperature is None
    await provider.start()
    _ = [ev async for ev in provider.stream("hi")]
    assert "temperature" not in client.last_request["inferenceConfig"]


@pytest.mark.asyncio
async def test_the_served_window_is_left_to_the_resolver() -> None:
    """Bedrock publishes no served window (``GetFoundationModel`` carries no token limits and
    Converse reports usage, not the limit), so the provider answers "cannot say" and core's
    resolver takes the declared window, then the catalog card, then the table."""
    assert await _bedrock_built({}).served_context_window() is None


def test_the_readme_documents_every_setting_as_the_manifest_says_it() -> None:
    """Max Output Tokens had no row, and the region's row named a region the code did not use."""
    import json
    from pathlib import Path

    here = Path(__file__).parent
    props = json.loads((here / "app.json").read_text())["provider"]["settingsSchema"]["properties"]
    readme = (here / "README.md").read_text()
    missing = [
        key for key, prop in props.items()
        if f"| `{key}` | {prop['x-meta']['label']} | {prop['x-meta']['help']} |" not in readme
    ]
    assert missing == []


def test_the_max_tokens_help_names_the_cap_a_zero_sends() -> None:
    """It said 0 leaves the cap to the model's own default; a cap is always sent."""
    import json
    from pathlib import Path

    from provider import _DEFAULT_MAX_TOKENS, _THINKING_MAX_TOKENS

    props = json.loads((Path(__file__).parent / "app.json").read_text())["provider"][
        "settingsSchema"]["properties"]
    assert (
        f"else up to {_THINKING_MAX_TOKENS} to a Claude model that thinks (its thinking counts against "
        f"the cap) and {_DEFAULT_MAX_TOKENS} to any other."
    ) in props["max_tokens"]["x-meta"]["help"]
    assert _bedrock_built({"max_tokens": 0})._max_tokens == _DEFAULT_MAX_TOKENS
    assert _bedrock_built({"max_tokens": 0}, max_tokens=2048)._max_tokens == 2048
