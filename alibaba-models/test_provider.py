"""Unit tests for the Alibaba Model Studio provider app.

The cohort contract: every model-provider bundle pins its OWN seams. For this
app that is the key/endpoint resolution helpers (config over env over regional
default), the chat factory injecting the per-instance endpoint, the app-owned
``image_gen`` media scanner (one adapter per ``alibaba`` config entry, including
the renamed-entry ``_original_type`` alias), and the image provider's request
shaping + response parsing. Vendor wire clients are stubbed into ``sys.modules``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from typing import Any

import pytest

import provider as prov  # app-local; registers type + catalogs on import

pytestmark = pytest.mark.quick


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def no_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALIBABA_API_KEY", raising=False)


# ── Resolution helpers ───────────────────────────────────────────────────────


def test_api_key_config_wins_over_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALIBABA_API_KEY", "ak-env")
    assert prov._resolve_api_key({"api_key": "ak-cfg"}) == "ak-cfg"
    assert prov._resolve_api_key({}) == "ak-env"


def test_api_key_empty_without_config_or_env(no_env_key: None) -> None:
    assert prov._resolve_api_key({}) == ""


def test_endpoint_falls_back_to_regional_default() -> None:
    assert prov._resolve_endpoint({}) == prov._DEFAULT_ENDPOINT
    assert prov._resolve_endpoint({"endpoint": "https://cn.example/v1"}) == "https://cn.example/v1"


# ── Chat factory: per-instance endpoint injection ────────────────────────────


class _FakeAsyncOpenAI:
    constructed: list[dict[str, Any]] = []

    def __init__(
        self, *, api_key: str, base_url: str | None = None, http_client: object = None
    ) -> None:
        type(self).constructed.append({"api_key": api_key, "base_url": base_url})

    async def close(self) -> None:
        pass


@pytest.fixture
def fake_openai(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    fake = types.ModuleType("openai")
    # The error a refused request is raised as, so the SDK does not retry it.
    fake.OpenAIError = type("OpenAIError", (Exception,), {})
    fake.AsyncOpenAI = _FakeAsyncOpenAI  # type: ignore[attr-defined]
    _FakeAsyncOpenAI.constructed = []
    monkeypatch.setitem(sys.modules, "openai", fake)
    return fake


def test_create_provider_injects_regional_endpoint(
    fake_openai: types.ModuleType, no_env_key: None
) -> None:
    prov.create_provider({"api_key": "ak-x"})
    assert _FakeAsyncOpenAI.constructed[-1]["base_url"] == prov._DEFAULT_ENDPOINT
    prov.create_provider({"api_key": "ak-x", "endpoint": "https://cn.example/v1"})
    assert _FakeAsyncOpenAI.constructed[-1]["base_url"] == "https://cn.example/v1"


# ── image_gen media scanner ──────────────────────────────────────────────────


def test_scanner_builds_one_adapter_per_alibaba_entry() -> None:
    entries = [
        {"name": "ali-main", "type": "alibaba", "options": {"api_key": "k1"}},
        {"name": "other", "type": "openai", "options": {}},
        # A renamed instance keeps its lineage via _original_type.
        {
            "name": "ali-renamed",
            "type": "custom",
            "options": {"_original_type": "alibaba", "endpoint": "https://cn.example/v1"},
        },
    ]
    adapters = prov._scan_image(entries)
    assert [a.name for a in adapters] == ["ali-main", "ali-renamed"]
    assert adapters[0]._api_key == "k1"
    assert adapters[1]._endpoint == "https://cn.example/v1"


# ── Image provider ───────────────────────────────────────────────────────────


def test_image_models_are_the_static_catalog() -> None:
    p = prov.AlibabaImageProvider()
    models = _run(p.list_models())
    assert len(models) == 4
    assert {m.name for m in models} == {
        "qwen-image-2.0",
        "qwen-image-2.0-pro",
        "wan2.7-image",
        "wan2.7-image-pro",
    }


def test_image_availability_tracks_key(no_env_key: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(prov.AlibabaImageProvider().is_available()) is False
    monkeypatch.setenv("ALIBABA_API_KEY", "ak-env")
    assert _run(prov.AlibabaImageProvider().is_available()) is True


# What an image call without a key says, and Settings → Models under an adapter that has none.
_NO_KEY = (
    "No Alibaba Model Studio API key is set. Add it in API Key on this Alibaba Model Studio "
    "instance in Settings → Providers, or set ALIBABA_API_KEY."
)


def test_generate_without_key_raises_before_network(
    no_env_key: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # This read "No Alibaba API key configured (set ALIBABA_API_KEY).", naming no setting.
    import aiohttp
    from personalclaw.sdk.image import ImageGenError

    def _no_network(*_a, **_k):
        raise AssertionError("no request may be sent")

    monkeypatch.setattr(aiohttp, "ClientSession", _no_network)
    with pytest.raises(ImageGenError) as ei:
        _run(prov.AlibabaImageProvider().generate("a fox", model="qwen-image-2.0"))
    assert str(ei.value) == _NO_KEY


def test_an_adapter_without_a_key_says_why_it_is_unavailable(no_env_key: None) -> None:
    # Settings → Models shows this under the adapter; with nothing to say it left the adapter
    # out, so an instance whose key was missing vanished with nothing saying why.
    assert _run(prov.AlibabaImageProvider().unavailable_reason()) == _NO_KEY
    assert _run(prov.AlibabaImageProvider(api_key="ak").unavailable_reason()) == ""


def test_generate_that_names_no_model_is_refused_before_network(monkeypatch) -> None:
    """Like chat, an image call names its model (the binding in Settings → Models). One that
    names none used to take qwen-image-2.0 in its place."""
    import aiohttp
    from personalclaw.sdk.image import ImageGenError

    def _no_network(*_a, **_k):
        raise AssertionError("no request may be sent")

    monkeypatch.setattr(aiohttp, "ClientSession", _no_network)
    with pytest.raises(ImageGenError, match="No model is chosen for this call"):
        _run(prov.AlibabaImageProvider(api_key="ak").generate("a fox"))


def test_edit_is_explicitly_unsupported() -> None:
    # This read "Alibaba image editing is not supported yet.", saying nothing of what works.
    from personalclaw.sdk.image import ImageGenError

    with pytest.raises(ImageGenError) as ei:
        _run(prov.AlibabaImageProvider(api_key="ak").edit("x", source_image="s"))
    assert str(ei.value) == (
        "Alibaba Model Studio can make a new image from a prompt, but it can't edit one here. To "
        "edit an image, choose a model that edits images under Image · Generation in Settings → "
        "Models."
    )


# A minimal aiohttp stand-in: ClientSession().post() used as nested async
# context managers, plus ClientTimeout. Records the request for assertions.
def _fake_aiohttp(monkeypatch: pytest.MonkeyPatch, status: int, payload: Any) -> list[dict]:
    calls: list[dict] = []

    class _Resp:
        def __init__(self) -> None:
            self.status = status

        async def text(self) -> str:
            return json.dumps(payload)

        async def __aenter__(self) -> "_Resp":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    class _Session:
        def __init__(self, *, timeout: Any = None) -> None:
            pass

        def post(self, url: str, *, headers: dict, json: dict) -> _Resp:
            calls.append({"url": url, "headers": headers, "body": json})
            return _Resp()

        async def __aenter__(self) -> "_Session":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    fake = types.ModuleType("aiohttp")
    fake.ClientSession = _Session  # type: ignore[attr-defined]
    fake.ClientTimeout = lambda total=None: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "aiohttp", fake)
    _sessions_are(monkeypatch, _Session)
    return calls


def _sessions_are(monkeypatch: pytest.MonkeyPatch, session: type) -> None:
    """The app's session is core's guarded one (``personalclaw.sdk.net.http_session``): here it is
    the stand-in, made with the options the app passed. What the guard decides is shown with the
    real one, below."""

    def _made(*, endpoint: str = "", model_provider: bool = False, **options: Any) -> Any:
        assert model_provider, "an image request is a model provider's"
        return session(**options)

    monkeypatch.setattr(prov, "http_session", _made)


def test_generate_parses_url_and_b64_results(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_aiohttp(
        monkeypatch,
        200,
        {"data": [{"url": "https://img/1.png"}, {"b64_json": "aGk="}, "junk-row"]},
    )
    p = prov.AlibabaImageProvider(api_key="ak", endpoint="https://cn.example/v1")
    results = _run(p.generate("a fox", model="qwen-image-2.0", size="1024x1024", n=2))
    assert [r.url for r in results] == ["https://img/1.png", ""]
    assert results[1].b64 == "aGk="
    req = calls[0]
    assert req["url"] == "https://cn.example/v1/images/generations"
    assert req["headers"]["Authorization"] == "Bearer ak"
    assert req["body"] == {"model": "qwen-image-2.0", "prompt": "a fox", "n": 2, "size": "1024x1024"}


def test_generate_raises_on_empty_and_on_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from personalclaw.sdk.image import ImageGenError

    # An answer without an image read "Alibaba returned no images.", with no next step.
    _fake_aiohttp(monkeypatch, 200, {"data": []})
    with pytest.raises(ImageGenError) as ei:
        _run(prov.AlibabaImageProvider(api_key="ak").generate("a fox", model="qwen-image-2.0"))
    assert str(ei.value) == (
        "Alibaba Model Studio answered the image request without an image. Try again; if it "
        "happens again, change the prompt or choose another model in Settings → Models. "
        'Details: {"data": []}'
    )

    _fake_aiohttp(monkeypatch, 429, {"error": {"message": "rate limited"}})
    with pytest.raises(ImageGenError, match="429.*rate limited"):
        _run(prov.AlibabaImageProvider(api_key="ak").generate("a fox", model="qwen-image-2.0"))


def test_error_detail_handles_json_and_garbage() -> None:
    assert prov._error_detail(json.dumps({"error": {"message": "bad key"}})) == "bad key"
    assert prov._error_detail("<html>gateway timeout</html>") == "<html>gateway timeout</html>"
    assert len(prov._error_detail("x" * 500)) == 200


# The next step for an image request refused as invalid or answered "not found".
_CHOOSE_ANOTHER = (
    "Choose another model in Settings → Models or change the size or options you asked for; if "
    "no model works, check Endpoint on this Alibaba Model Studio instance in Settings → "
    "Providers (under Advanced)."
)


@pytest.mark.parametrize(("status", "sentence"), [
    (401, "Alibaba Model Studio refused the API key for the image request (HTTP 401). Check API "
          "Key on this Alibaba Model Studio instance in Settings → Providers (or "
          "ALIBABA_API_KEY), that it may use this model, and that Endpoint (under Advanced) is "
          "in the key's region: a key works only in its own region."),
    (400, "Alibaba Model Studio refused the image request as invalid (HTTP 400). "
          + _CHOOSE_ANOTHER),
    (404, "Alibaba Model Studio answered the image request with HTTP 404 (not found). "
          + _CHOOSE_ANOTHER),
    (429, "Alibaba Model Studio's rate limit or quota stopped the image request (HTTP 429). "
          "Wait a minute and try again."),
    (500, "Alibaba Model Studio failed on its side (image request, HTTP 500). Try again in a "
          "few minutes."),
    (418, "Alibaba Model Studio's image request failed (HTTP 418). " + _CHOOSE_ANOTHER),
])
def test_a_failed_image_request_says_what_to_do_then_model_studios_words(
    monkeypatch: pytest.MonkeyPatch, status: int, sentence: str,
) -> None:
    """These read "failed (HTTP n):" and Model Studio's words, with no next step."""
    from personalclaw.sdk.image import ImageGenError

    _fake_aiohttp(monkeypatch, status, {"error": {"message": "upstream detail"}})
    with pytest.raises(ImageGenError) as ei:
        _run(prov.AlibabaImageProvider(api_key="ak").generate("a fox", model="qwen-image-2.0"))
    assert str(ei.value) == f"{sentence} Details: upstream detail"


def _aiohttp_that_answers(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    """Like ``_fake_aiohttp``, but ``answer`` is a ``(status, body text)`` pair sent as it is,
    or an exception the request raises the way the HTTP library would."""

    class _Resp:
        def __init__(self) -> None:
            self.status = 0 if isinstance(answer, BaseException) else answer[0]

        async def text(self) -> str:
            return answer[1]

        async def __aenter__(self) -> "_Resp":
            if isinstance(answer, BaseException):
                raise answer
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    class _Session:
        def __init__(self, *, timeout: Any = None) -> None:
            pass

        def post(self, url: str, *, headers: dict, json: dict) -> _Resp:
            return _Resp()

        async def __aenter__(self) -> "_Session":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    fake = types.ModuleType("aiohttp")
    fake.ClientSession = _Session  # type: ignore[attr-defined]
    fake.ClientTimeout = lambda total=None: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "aiohttp", fake)
    _sessions_are(monkeypatch, _Session)


@pytest.mark.parametrize(("answer", "sentence"), [
    (ConnectionRefusedError(111, "Connect call failed"),
     "The connection to Alibaba Model Studio failed during the image request. Check this "
     "computer's internet connection and Endpoint on this Alibaba Model Studio instance in "
     "Settings → Providers (under Advanced), then try again. Details: [Errno 111] Connect call "
     "failed"),
    ((200, "<html>gateway page</html>"),
     "Alibaba Model Studio's answer to the image request could not be read. Try again in a "
     "moment; if it keeps happening, check Endpoint on this Alibaba Model Studio instance in "
     "Settings → Providers (under Advanced). Details: Expecting value: line 1 column 1 (char 0)"),
    (RuntimeError("server disconnected"),
     "The image request to Alibaba Model Studio failed unexpectedly. Try again in a moment. "
     "Details: server disconnected"),
    # This read "Alibaba image generation timed out.", with no next step.
    (asyncio.TimeoutError(),
     "Alibaba Model Studio didn't answer the image request within 120 seconds. Try again in a "
     "moment; if it keeps timing out, choose another model in Settings → Models."),
])
def test_an_image_request_without_a_usable_answer_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch, answer: Any, sentence: str,
) -> None:
    # These read "request failed:" and the error's words, with no next step.
    from personalclaw.sdk.image import ImageGenError

    _aiohttp_that_answers(monkeypatch, answer)
    with pytest.raises(ImageGenError) as ei:
        _run(prov.AlibabaImageProvider(api_key="ak").generate("a fox", model="qwen-image-2.0"))
    assert str(ei.value) == sentence


@pytest.mark.parametrize("body", [
    "[]", '"a string"', "7", "null",   # JSON that is not an object: these raised AttributeError
    '{"data": null}', '{"data": "x"}',  # a "data" that is not a list: TypeError, or "no images"
])
def test_an_answer_that_is_not_an_image_result_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch, body: str,
) -> None:
    from personalclaw.sdk.image import ImageGenError

    _aiohttp_that_answers(monkeypatch, (200, body))
    with pytest.raises(ImageGenError) as ei:
        _run(prov.AlibabaImageProvider(api_key="ak").generate("a fox", model="qwen-image-2.0"))
    assert str(ei.value) == (
        "Alibaba Model Studio answered the image request, but not with an image result. Try "
        "again in a moment; if it keeps happening, check Endpoint on this Alibaba Model Studio "
        f"instance in Settings → Providers (under Advanced). Details: {body}"
    )


def test_a_media_call_that_names_no_model_is_refused_and_sends_nothing():
    """An image call names its model (the image binding in Settings → Models). One that names
    none is refused with the SDK's sentence before anything is sent. Its edit is not built
    (it says so whatever the model)."""
    from pathlib import Path

    from apps_testkit.model_wire import (
        media_adapters,
        media_refusal_expected,
        media_refusal_report,
    )

    adapters = media_adapters(
        Path(__file__).parent,
        prov.create_provider,
        scanners=(prov._scan_image,),
    )
    report = asyncio.run(media_refusal_report(adapters, edit=False))
    assert report == media_refusal_expected(adapters, edit=False)


# ── The owner's Network egress settings ──────────────────────────────────────


def test_an_image_request_to_a_host_the_owner_denied_is_never_sent() -> None:
    """🔴 Red before: the image request went through an aiohttp session of the app's own, which
    asked no guard, so with the endpoint's host on Denied hosts in Settings → Security → Network
    egress the prompt was sent to it all the same. Now the request is refused before anything is
    sent, in the words that name the setting and the host. The real session and guard, against a
    stand-in on this computer."""
    from apps_testkit.egress import HOST, ProviderHost, owner_egress
    from personalclaw.sdk.image import ImageGenError

    owner_egress(deny_hosts=[HOST])
    with ProviderHost(json.dumps({"data": [{"b64_json": "aGk="}]})) as host:
        provider = prov.AlibabaImageProvider(api_key="ak", endpoint=f"{host.url}/v1")
        with pytest.raises(ImageGenError) as ei:
            _run(provider.generate("a fox", model="qwen-image-2.0"))

    assert str(ei.value) == (
        f"{host.url}/v1/images/generations was not reached: {HOST} is on Denied hosts in "
        "Settings → Security → Network egress."
    )
    assert host.requests == []


def test_an_image_request_to_her_own_endpoint_is_sent() -> None:
    """The endpoint she set on the instance is hers to point anywhere, her own computer included,
    with nothing on Allowed hosts."""
    from apps_testkit.egress import ProviderHost

    with ProviderHost(json.dumps({"data": [{"b64_json": "aGk="}]})) as host:
        provider = prov.AlibabaImageProvider(api_key="ak", endpoint=f"{host.url}/v1")
        results = _run(provider.generate("a fox", model="qwen-image-2.0"))

    assert [r.b64 for r in results] == ["aGk="]
    assert [(r["method"], r["path"]) for r in host.requests] == [
        ("POST", "/v1/images/generations")
    ]
