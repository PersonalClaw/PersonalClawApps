"""Unit tests for the together model provider app.

The OpenAI SDK is stubbed (construction triggers its lazy import); these tests assert
the app's spec wiring — the registered TYPE, the default base URL, api-key env
fallback, and that both the config-path and registry-path factories build a provider
pinned to the right endpoint.
"""

from __future__ import annotations

import sys
import types

import pytest


@pytest.fixture(autouse=True)
def _stub_openai(monkeypatch):
    fake = types.ModuleType("openai")
    # The error a refused request is raised as, so the SDK does not retry it.
    fake.OpenAIError = type("OpenAIError", (Exception,), {})

    class _AsyncOpenAI:
        def __init__(self, **kw):
            self.kw = kw

    fake.AsyncOpenAI = _AsyncOpenAI
    monkeypatch.setitem(sys.modules, "openai", fake)
    yield


import provider as prov  # app-local; registers type + catalog on import

from personalclaw.llm.registry import ProviderEntry, get_default_registry
from personalclaw.llm.capabilities import Capability

pytestmark = pytest.mark.quick


def test_type_and_catalog_registered():
    reg = get_default_registry()
    assert reg.capability_of("together").type == "together"
    assert reg.catalog_of("together") is not None


def test_spec_defaults():
    assert prov.SPEC.type == "together"
    assert prov.SPEC.default_base_url == "https://api.together.xyz/v1"
    assert prov.SPEC.api_key_env == "TOGETHER_API_KEY"
    assert prov.SPEC.default_model == ""  # de-hardcoded: discovery-resolved, no baked id
    assert Capability.CHAT in prov.SPEC.capabilities


def test_create_provider_uses_default_endpoint(monkeypatch):
    monkeypatch.setenv("TOGETHER_API_KEY", "test-key")
    p = prov.create_provider({})
    assert p._base_url == "https://api.together.xyz/v1"
    assert p._model == ""  # unpinned → empty at construction; resolved from /v1/models at start()


def test_create_provider_config_overrides(monkeypatch):
    monkeypatch.delenv("TOGETHER_API_KEY", raising=False)
    p = prov.create_provider({"api_key": "k", "model": "custom-model", "endpoint": "https://proxy/v1"})
    assert p._base_url == "https://proxy/v1"
    assert p._model == "custom-model"


def test_registry_build(monkeypatch):
    reg = get_default_registry()
    if not any(e.name == "together-inst" for e in reg.list_entries()):
        reg.register_entry(ProviderEntry(
            name="together-inst", type="together", model="m",
            options={"api_key": "k"},
            declared_capabilities=frozenset({Capability.CHAT}),
        ))
    p = reg.build("together-inst")
    assert p._base_url == "https://api.together.xyz/v1"
