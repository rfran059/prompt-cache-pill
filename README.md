# prompt-cache-pill

One package, two halves. Both live in `$HERMES_HOME/plugins`, so they survive
`hermes update` (unlike a checkout patch).

## Gateway half — `__init__.py`

The prompt-cache clock treats every local endpoint as "warm until evicted" (no
estimated end), so the status-bar live/cold pill never appears for a loopback
URL that fronts a hosted API. `register()` wraps three decision points in
`agent.prompt_cache_clock` to take the coverage-based estimate when the route's
provider profile declares `prompt_cache_upstream_expiry`. Wrappers delegate to
the originals for every non-declaring route; the flag resolves to exactly one
profile (the named one, else the one claiming the host), so declarations never
bleed across profiles sharing a base URL. If core ever grows a native
`declared_upstream_expiry` helper, the plugin no-ops.

Provider- and model-agnostic: any provider plugin that sets the flag on its
profile is honoured (CLIProxyAPI already does). Genuinely local servers leave
it unset and keep their no-expiry behaviour.

## Desktop half — `desktop/plugin.js`

Paints the prompt-cache pill. Live: warm amber (fire). Cold: ice cyan (deepened
in light themes). Unknown state (no route clock — a local server, warm until
evicted): renamed from the bare tertiary "Cache" to "Cache Hot (Local)" in
light green (deepened in light themes). The portal shell pins every chip to
primary ink, so the half injects scoped exceptions and a small observer that
repaints the pill after each render. The app copies this folder into
`<hermes home>/desktop-plugins/` on rescan (Ctrl+K → "Reload desktop plugins")
and loads it like any other desktop plugin.

## Install

Copy this folder to `<hermes home>/plugins/prompt-cache-pill/` and enable it
(`hermes plugins enable prompt-cache-pill`), then reload desktop plugins.

## Tests

`tests/test_plugin.py` runs against the unpatched core and proves the gateway
half supplies the behaviour (declaring loopback → finite window; plain
loopback → none; saved-clock resolution; idempotent re-register;
provider/model-agnostic).
