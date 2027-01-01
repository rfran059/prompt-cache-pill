"""Prompt-cache clock: honour ``prompt_cache_upstream_expiry`` on loopback routes.

A provider profile (e.g. CLIProxyAPI) can declare ``prompt_cache_upstream_expiry`` when its
loopback URL fronts a hosted API whose prompt cache still expires on the upstream clock. Core
treats every local endpoint as "warm until evicted" (no estimated end), so the status-bar
live/cold pill never appears for such routes. This plugin wraps the three decision points in
``agent.prompt_cache_clock`` to take the coverage-based estimate for declaring routes instead.

It lives in ``$HERMES_HOME/plugins``, outside the checkout, so it survives ``hermes update``
(unlike a checkout patch). If core ever grows a native ``declared_upstream_expiry`` helper,
``register`` no-ops. Wrappers delegate to the originals for every non-declaring route, so a
core change to the surrounding logic is inherited rather than forked.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_MARKER = "_prompt_cache_upstream_expiry_patched"
_config_cache: dict = {"mtime": None, "urls": ()}


def _declared_urls() -> tuple[str, ...]:
    """Loopback base URLs the user declared (in config) as fronting hosted APIs.

    Generic by design: no provider names or ports are baked into the plugin.
    ``prompt_cache_pill.upstream_expiry_urls`` accepts a list or a
    comma-separated string; the cache is keyed on the config file's mtime.
    """
    try:
        import os
        from pathlib import Path

        from hermes_cli.config import load_config

        cfg_path = Path(os.environ.get("HERMES_HOME", "")) / "config.yaml"
        mtime = cfg_path.stat().st_mtime if cfg_path.exists() else None
        if _config_cache["mtime"] == mtime:
            return _config_cache["urls"]
        value = load_config().get("prompt_cache_pill", {}).get("upstream_expiry_urls")
        if isinstance(value, str):
            urls = tuple(u.strip() for u in value.split(",") if u.strip())
        elif isinstance(value, (list, tuple)):
            urls = tuple(str(u).strip() for u in value if str(u).strip())
        else:
            urls = ()
        _config_cache["mtime"] = mtime
        _config_cache["urls"] = urls
        return urls
    except Exception:  # noqa: BLE001 - a config failure must never break a turn
        return ()


def _same_host(url_a: str, url_b: str) -> bool:
    """True when both URLs name the same host:port (path and scheme aside)."""
    try:
        from urllib.parse import urlparse

        a, b = urlparse(url_a), urlparse(url_b)
        return bool(a.netloc and a.netloc == b.netloc)
    except Exception:  # noqa: BLE001
        return False


def _upstream_expiry(provider: str, base_url: str) -> bool:
    """True when the route's cache expires on an upstream clock.

    Two declarations, either sufficient: the route's own provider profile
    declares ``prompt_cache_upstream_expiry``, or the user declared the base
    URL in config. Resolves to exactly one profile — the named one, else the
    one claiming the host (a ``custom`` endpoint) — never "any profile on
    this host": two profiles can share a loopback base URL, and a declaration
    on one must not bleed into the other.
    """
    try:
        from providers import get_provider_profile, profile_for_host

        profile = None
        if provider:
            profile = get_provider_profile(str(provider).strip().lower())
        if profile is None and base_url:
            profile = profile_for_host(base_url)
        if profile is not None and getattr(profile, "prompt_cache_upstream_expiry", False):
            return True
    except Exception:  # noqa: BLE001 - a lookup failure must never break a turn
        pass
    if base_url:
        for declared in _declared_urls():
            if _same_host(base_url, declared):
                return True
    return False


def _make_estimated_end(clock, original):
    def _estimated_end(coverage, *, provider, base_url, retention, at, previous, carried, idle_from):
        try:
            from agent.model_metadata import is_local_endpoint

            if (coverage and is_local_endpoint(base_url)
                    and clock.declared_cache_spec(provider, base_url) is None
                    and _upstream_expiry(provider, base_url)):
                # A loopback route fronting a hosted API: the cache expires on the
                # upstream clock, so take the coverage-based estimate (the branch
                # the local rule would otherwise skip).
                estimated = max(coverage.values())
                if isinstance(retention, str) and retention in clock._RETENTION_SECONDS:
                    estimated = max(estimated, at + clock._RETENTION_SECONDS[retention])
                if carried and previous is not None and previous.estimated_until is not None:
                    estimated = max(estimated, previous.estimated_until)
                return estimated
        except Exception:  # noqa: BLE001 - fall through to the original decision
            pass
        return original(coverage, provider=provider, base_url=base_url, retention=retention,
                        at=at, previous=previous, carried=carried, idle_from=idle_from)

    return _estimated_end


def _make_managed_idle_end(clock, original):
    def _managed_idle_end(provider, base_url, idle_from):
        try:
            if _upstream_expiry(provider, base_url):
                return None  # hosted clock, not Hermes' managed server
        except Exception:  # noqa: BLE001
            pass
        return original(provider, base_url, idle_from)

    return _managed_idle_end


def _make_stored_window(clock, original):
    from dataclasses import replace as _replace

    def _stored_window(raw_clock, *, session_id, generation, saved_route=(None, None, None)):
        window = original(raw_clock, session_id=session_id, generation=generation,
                          saved_route=saved_route)
        try:
            if window is not None and window.estimated_until is None and window.confidence != clock.UNKNOWN:
                provider, base_url, _model = clock._route_key(*saved_route)
                if _upstream_expiry(str(provider or ""), str(base_url or "")):
                    est = window.guaranteed_until
                    if est is None and window.coverage:
                        est = max(window.coverage.values())
                    if est is not None:
                        return _replace(window, estimated_until=est)
        except Exception:  # noqa: BLE001 - the saved window stands as it was
            pass
        return window

    return _stored_window


def register(ctx=None) -> None:
    """Patch ``agent.prompt_cache_clock`` so declaring loopback routes get a finite window."""
    try:
        import agent.prompt_cache_clock as clock
        import agent.prompt_caching as caching
    except Exception as exc:  # noqa: BLE001 - never fail discovery over an optional feature
        logger.warning("prompt-cache-pill: core modules unavailable (%s); skipping", exc)
        return
    if getattr(clock, _MARKER, False):
        return  # already patched (a reload)
    if hasattr(caching, "declared_upstream_expiry"):
        logger.info("prompt-cache-pill: core already honours prompt_cache_upstream_expiry; no-op")
        return
    try:
        clock._estimated_end = _make_estimated_end(clock, clock._estimated_end)
        clock._managed_idle_end = _make_managed_idle_end(clock, clock._managed_idle_end)
        clock._stored_window = _make_stored_window(clock, clock._stored_window)
    except Exception as exc:  # noqa: BLE001 - core shapes moved; leave it alone
        logger.warning("prompt-cache-pill: patch failed (%s); clock left unpatched", exc)
        return
    setattr(clock, _MARKER, True)
    logger.info("prompt-cache-pill: patched prompt_cache_clock for prompt_cache_upstream_expiry")
