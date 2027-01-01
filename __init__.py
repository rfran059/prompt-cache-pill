"""Prompt-cache clock: honour ``prompt_cache_upstream_expiry`` on loopback routes.

A provider profile (e.g. CLIProxyAPI) can declare ``prompt_cache_upstream_expiry`` when its
loopback URL fronts a hosted API whose prompt cache still expires on the upstream clock. Core
treats every local endpoint as "warm until evicted" (no estimated end), so the status-bar
live/cold pill never appears for such routes. This plugin wraps the clock's decision points in
``agent.prompt_cache_clock`` to take the coverage-based estimate for declaring routes instead,
and marks routes whose provider declares ``prompt_cache_local`` with a far-future warm-until so
the pill can tell "Cache Hot (Local)" from "Cache Unknown". Both declarations are plain
attributes on the provider's own profile, set by its own plugin — this one holds no provider
knowledge. Undeclared loopback routes keep no estimated end: the clock produces identical
windows for a local server and an undeclared router, so the pill renders them "Cache Unknown",
never a guessed local.

It lives in ``$HERMES_HOME/plugins``, outside the checkout, so it survives ``hermes update``
(unlike a checkout patch). If core ever grows a native ``declared_upstream_expiry`` helper,
``register`` no-ops. Wrappers delegate to the originals for every non-declaring route, so a
core change to the surrounding logic is inherited rather than forked.

Undeclared loopback routes keep no estimated end: the clock produces identical windows for a
genuinely local server and an undeclared router, and there is no non-hardcoded signal that
separates them. The pill renders them "Cache Unknown", never a guessed local.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_MARKER = "_prompt_cache_upstream_expiry_patched"
_ORIGINALS = "_prompt_cache_upstream_expiry_originals"
_TARGETS = ("_estimated_end", "_managed_idle_end", "_stored_window",
            "prompt_cache_warm_until", "stored_prompt_cache_warm_until",
            "render_prompt_cache_state")

#: A far-future ``warm_until`` marking a route whose provider declares it genuinely
#: local (``prompt_cache_local``): no expiry clock, warm until evicted. Real tiers
#: never exceed 12h; the desktop half renders the day-scale duration as
#: "Cache Hot (Local)". Consumers that read a warm-until for text (``/usage``,
#: ``/status``) get None instead via the ``render_prompt_cache_state`` wrapper.
#: Undeclared loopback routes (a router with no declaration) get no sentinel: the
#: clock produces identical windows for a local server and an undeclared router,
#: so the pill renders them "Cache Unknown", never a guessed local.
_LOCAL_SENTINEL_SECONDS = 10 * 365 * 24 * 3600


def _declared_flag(provider: str, base_url: str, flag: str) -> bool:
    """True when the route's own provider profile sets ``flag``.

    Resolves to exactly one profile — the named one, else the one claiming the host (a ``custom``
    endpoint) — never "any profile on this host": two profiles can share a loopback base URL, and
    a declaration on one must not bleed into the other. Declarations are set as plain attributes
    by the provider's own plugin (e.g. ``profile.prompt_cache_upstream_expiry = True``), so this
    plugin holds no provider knowledge.
    """
    try:
        from providers import get_provider_profile, list_providers, profile_for_host

        candidates = []
        if provider:
            named = get_provider_profile(str(provider).strip().lower())
            if named is not None:
                candidates.append(named)
        if base_url:
            hosted = profile_for_host(base_url)
            if hosted is not None:
                candidates.append(hosted)
        if base_url:
            # A provider plugin may register its profile under its own name with
            # its own base_url (no hostnames claim): match the exact base_url.
            target = str(base_url).rstrip("/")
            for candidate in list_providers():
                if str(getattr(candidate, "base_url", "") or "").rstrip("/") == target:
                    candidates.append(candidate)
                    break
        for profile in candidates:
            value = getattr(profile, flag, None)
            if value is not None:
                return bool(value)
        return False
    except Exception:  # noqa: BLE001 - a lookup failure must never break a turn
        return False


def _upstream_expiry(provider: str, base_url: str) -> bool:
    return _declared_flag(provider, base_url, "prompt_cache_upstream_expiry")


def _local_declared(provider: str, base_url: str) -> bool:
    return _declared_flag(provider, base_url, "prompt_cache_local")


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


def _is_local_window(clock, window, *, provider, base_url) -> bool:
    """A known window with no estimated end on a route whose provider declares it genuinely local.

    The declaration is the only distinction: the clock produces identical windows for a local
    server and an undeclared router, so without it the pill renders "Cache Unknown", never a
    guessed "local".
    """
    if window is None or window.confidence == clock.UNKNOWN or window.estimated_until is not None:
        return False
    try:
        from agent.model_metadata import is_local_endpoint

        return is_local_endpoint(base_url) and _local_declared(provider, base_url)
    except Exception:  # noqa: BLE001
        return False


def _make_warm_until(clock, original):
    def _warm_until(agent):
        result = original(agent)
        if result is not None:
            return result
        try:
            import time

            window = clock.cache_window(agent)
            if _is_local_window(clock, window, provider=str(getattr(agent, "provider", "") or ""),
                                base_url=str(getattr(agent, "base_url", "") or "")):
                return time.time() + _LOCAL_SENTINEL_SECONDS
        except Exception:  # noqa: BLE001 - the original None stands
            pass
        return None

    return _warm_until


def _make_stored_warm_until(clock, original):
    def _stored_warm_until(raw_clock, *, session_id, generation, saved_route=(None, None, None)):
        result = original(raw_clock, session_id=session_id, generation=generation, saved_route=saved_route)
        if result is not None:
            return result
        try:
            import time

            window = clock._stored_window(raw_clock, session_id=session_id, generation=generation,
                                          saved_route=saved_route)
            provider, base_url, _model = clock._route_key(*saved_route)
            if _is_local_window(clock, window, provider=provider, base_url=base_url):
                return time.time() + _LOCAL_SENTINEL_SECONDS
        except Exception:  # noqa: BLE001 - the original None stands
            pass
        return None

    return _stored_warm_until


def _make_render_prompt_cache_state(clock, original):
    def _render_prompt_cache_state(warm_until, *, now=None):
        try:
            import time

            if isinstance(warm_until, (int, float)) and not isinstance(warm_until, bool):
                if warm_until - (time.time() if now is None else now) > 30 * 24 * 3600:
                    return None  # the local sentinel: no expiry to report
        except Exception:  # noqa: BLE001
            pass
        return original(warm_until, now=now)

    return _render_prompt_cache_state


def register(ctx=None) -> None:
    """Wrap the clock's decision points. Idempotent; safe to call on reload."""
    try:
        import agent.prompt_cache_clock as clock
        import agent.prompt_caching as caching
    except Exception as exc:  # noqa: BLE001 - never fail discovery over an optional feature
        logger.warning("prompt-cache-pill: core modules unavailable (%s); skipping", exc)
        return

    if hasattr(caching, "declared_upstream_expiry"):
        logger.info("prompt-cache-pill: core already honours prompt_cache_upstream_expiry; no-op")
        return

    if getattr(clock, _MARKER, False):
        # Already patched (e.g. a plugin reload): restore every stored original so
        # the new wrappers replace, not nest, the old ones.
        for name, original in getattr(clock, _ORIGINALS, {}).items():
            setattr(clock, name, original)
        delattr(clock, _MARKER)

    originals = {name: getattr(clock, name) for name in _TARGETS}
    try:
        clock._estimated_end = _make_estimated_end(clock, originals["_estimated_end"])
        clock._managed_idle_end = _make_managed_idle_end(clock, originals["_managed_idle_end"])
        clock._stored_window = _make_stored_window(clock, originals["_stored_window"])
        clock.prompt_cache_warm_until = _make_warm_until(clock, originals["prompt_cache_warm_until"])
        clock.stored_prompt_cache_warm_until = _make_stored_warm_until(
            clock, originals["stored_prompt_cache_warm_until"])
        clock.render_prompt_cache_state = _make_render_prompt_cache_state(
            clock, originals["render_prompt_cache_state"])
    except Exception as exc:  # noqa: BLE001 - core shapes moved; leave it alone
        logger.warning("prompt-cache-pill: patch failed (%s); clock left unpatched", exc)
        return

    setattr(clock, _ORIGINALS, originals)
    setattr(clock, _MARKER, True)
    logger.info("prompt-cache-pill: patched prompt_cache_clock for prompt_cache_upstream_expiry")
