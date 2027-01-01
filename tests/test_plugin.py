"""Tests for the cache-clock-upstream-expiry plugin.

Runs against the *unpatched* core: the plugin's register() is what supplies the
``prompt_cache_upstream_expiry`` behaviour. Scenarios mirror the core fix's
contract — a loopback route whose profile declares upstream expiry gets a finite
window; a plain loopback route keeps no time-based expiry; a saved clock written
before the flag was honoured resolves on a declaring route.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import providers as _providers
from agent.prompt_cache_clock import (
    CacheEvent, cache_window, event_to_json, prompt_cache_is_cold, prompt_cache_warm_until,
    record_attempt_sent, record_cache_response, stored_prompt_cache_warm_until,
)
from agent.usage_pricing import normalize_usage
from providers import register_provider
from providers.base import ProviderProfile

PLUGIN_DIR = Path(__file__).resolve().parents[1]
T0 = 1_000.0
LOOPBACK_URL = "http://127.0.0.1:8888/v1"
_READ = {"prompt_tokens": 4200, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 4096}}


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "cache_clock_upstream_expiry_plugin", PLUGIN_DIR / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def patched(monkeypatch):
    """Register the plugin, then restore the three wrapped clock functions after."""
    import agent.prompt_cache_clock as clock

    originals = (clock._estimated_end, clock._managed_idle_end, clock._stored_window)
    plugin = _load_plugin()
    plugin.register(None)
    assert getattr(clock, "_prompt_cache_upstream_expiry_patched", False), "plugin did not patch"
    yield plugin
    clock._estimated_end, clock._managed_idle_end, clock._stored_window = originals
    if hasattr(clock, "_prompt_cache_upstream_expiry_patched"):
        delattr(clock, "_prompt_cache_upstream_expiry_patched")


@pytest.fixture
def registry(monkeypatch):
    """Snapshot both registries so a test-time registration never leaks."""
    _providers._discover_providers()
    monkeypatch.setattr(_providers, "_REGISTRY", dict(_providers._REGISTRY))
    monkeypatch.setattr(_providers, "_ALIASES", dict(_providers._ALIASES))
    monkeypatch.setattr(_providers, "_PROVIDER_LIST_CACHE", None)


def _loopback_agent(name, upstream_expiry, local=False):
    profile = ProviderProfile(name=name, auth_type="api_key", base_url=LOOPBACK_URL)
    profile.prompt_cache_upstream_expiry = upstream_expiry  # after construction, as a provider plugin declares it
    profile.prompt_cache_local = local
    register_provider(profile)
    return SimpleNamespace(
        provider=name, base_url=LOOPBACK_URL, model="gpt-test", api_mode="chat_completions",
        session_id="s1", _cache_ttl=None, _use_prompt_caching=False, _session_db=None,
        context_compressor=SimpleNamespace(compression_count=0),
    )


def _turn(agent, raw_usage, *, sent_at, monkeypatch):
    import agent.prompt_cache_clock as clock

    monkeypatch.setattr(clock.time, "time", lambda: sent_at)
    record_attempt_sent(agent, {"messages": [{"role": "user", "content": "hi"}]})
    usage = normalize_usage(raw_usage, provider=agent.provider, api_mode=agent.api_mode)
    return record_cache_response(agent, usage, model=agent.model, provider=agent.provider,
                                 base_url=agent.base_url, api_mode=agent.api_mode)


def _stored_event(provider, model, *, estimated_until=None):
    route = (provider, LOOPBACK_URL, model)
    return event_to_json(CacheEvent(
        route=route, destination=route, route_class="openai_spec", requested_ttl=None, sent_at=T0,
        read_tokens=4096, write_tokens=0, tier="30m", confidence="declared", reason="openai_spec_30m",
        coverage={"30m": T0 + 1800}, guaranteed_until=T0 + 1800, estimated_until=estimated_until,
        session_id="s1", generation=0,
    ))


def test_a_loopback_route_declaring_upstream_expiry_gets_a_finite_cache_end(patched, registry, monkeypatch):
    agent = _loopback_agent("cpa-loopback", True)
    event = _turn(agent, _READ, sent_at=T0, monkeypatch=monkeypatch)
    assert (event.route_class, event.confidence, event.reason) == ("openai_spec", "declared", "openai_spec_30m")
    assert (event.guaranteed_until, event.estimated_until) == (T0 + 1800, T0 + 1800)
    assert cache_window(agent).estimated_until == T0 + 1800
    assert prompt_cache_warm_until(agent) == T0 + 1800
    assert not prompt_cache_is_cold(agent, now=T0 + 1799)
    assert prompt_cache_is_cold(agent, now=T0 + 1800)


def test_a_plain_loopback_route_keeps_no_time_based_expiry(patched, registry, monkeypatch):
    agent = _loopback_agent("plain-loopback", False)
    event = _turn(agent, _READ, sent_at=T0, monkeypatch=monkeypatch)
    assert event.guaranteed_until == T0 + 1800
    assert event.estimated_until is None
    assert prompt_cache_warm_until(agent) is None
    assert not prompt_cache_is_cold(agent, now=T0 + 10 * 3600)


def test_a_declared_local_route_reports_the_local_sentinel(patched, registry, monkeypatch):
    """A route whose provider declares it genuinely local reads as far-future, so the pill
    can tell "local" from "unknown" without guessing a lifetime."""
    import time

    import agent.prompt_cache_clock as clock

    agent = _loopback_agent("local-server", False, local=True)
    _turn(agent, _READ, sent_at=T0, monkeypatch=monkeypatch)
    warm = clock.prompt_cache_warm_until(agent)
    assert warm is not None and warm - time.time() > 30 * 24 * 3600


def test_an_undeclared_loopback_route_never_gets_the_local_sentinel(patched, registry, monkeypatch):
    """Without a declaration the clock's window is identical to a local server's, so the
    pill must not claim "local": it renders "Cache Unknown"."""
    import agent.prompt_cache_clock as clock

    agent = _loopback_agent("undeclared-router", False)
    _turn(agent, _READ, sent_at=T0, monkeypatch=monkeypatch)
    assert clock.prompt_cache_warm_until(agent) is None


def test_a_declaring_loopback_route_never_gets_the_local_sentinel(patched, registry, monkeypatch):
    import agent.prompt_cache_clock as clock

    agent = _loopback_agent("cpa-loopback", True)
    _turn(agent, _READ, sent_at=T0, monkeypatch=monkeypatch)
    assert clock.prompt_cache_warm_until(agent) == T0 + 1800


def test_a_saved_local_window_reports_the_local_sentinel(patched, registry):
    import agent.prompt_cache_clock as clock

    _loopback_agent("local-server", False, local=True)
    raw = _stored_event("local-server", "gpt-test", estimated_until=None)
    import time

    warm = clock.stored_prompt_cache_warm_until(raw, session_id="s1", generation=0,
                                                saved_route=("local-server", LOOPBACK_URL, "gpt-test"))
    assert warm is not None and warm - time.time() > 30 * 24 * 3600


def test_a_saved_clock_without_an_estimate_is_resolved_on_a_declaring_loopback_route(patched, registry):
    _loopback_agent("cpa-loopback", True)
    raw = _stored_event("cpa-loopback", "gpt-test", estimated_until=None)
    assert stored_prompt_cache_warm_until(raw, session_id="s1", generation=0,
                                          saved_route=("cpa-loopback", LOOPBACK_URL, "gpt-test")) == T0 + 1800

    _loopback_agent("plain-loopback", False)
    plain = _stored_event("plain-loopback", "gpt-test")
    assert stored_prompt_cache_warm_until(plain, session_id="s1", generation=0,
                                          saved_route=("plain-loopback", LOOPBACK_URL, "gpt-test")) is None


def test_second_register_replaces_not_nests(patched, registry, monkeypatch):
    """A reload re-installs the wrappers on the true originals, so behavior is unchanged."""
    import agent.prompt_cache_clock as clock

    patched.register(None)
    assert getattr(clock, "_prompt_cache_upstream_expiry_patched", False)
    agent = _loopback_agent("cpa-loopback", True)
    event = _turn(agent, _READ, sent_at=T0, monkeypatch=monkeypatch)
    assert event.estimated_until == T0 + 1800


def test_plugin_is_model_and_provider_agnostic(patched, registry, monkeypatch):
    """Any provider name and model: the flag on the profile is all that matters."""
    agent = _loopback_agent("some-other-proxy", True)
    agent.model = "claude-sonnet-4-5"
    event = _turn(agent, _READ, sent_at=T0, monkeypatch=monkeypatch)
    assert event.estimated_until == T0 + 1800
    assert prompt_cache_warm_until(agent) == T0 + 1800
