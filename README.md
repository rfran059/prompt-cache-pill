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

## Adding a provider — nothing to change here

The plugin is generic; adding a provider never touches it:

- **Remote / OAuth** (OpenAI, Anthropic, …): core already gives them finite
  windows. Nothing to do.
- **Local endpoint** (Basalt on `127.0.0.1:8081`, llama.cpp, vLLM): the
  provider's own plugin sets one line on its profile —
  `profile.prompt_cache_local = True` — and the pill shows "Cache Hot
  (Local)" in light green. A local server runs the model itself, so its cache
  has no time-based expiry. That declaration belongs to the provider, never
  to this plugin; an undeclared loopback route renders "Cache Unknown".
- **Loopback router fronting a hosted API** (like CPA): the router's own
  plugin sets one line on its profiles — `profile.prompt_cache_upstream_expiry
  = True` — and this plugin honours it. That declaration belongs to the router
  plugin (only it knows the upstream contract), never to this one. A loopback
  route with no declaration (a custom proxy with no plugin) renders as
  "Cache Unknown": no window, never a guessed one.

## Desktop half — `desktop/plugin.js`

Paints the prompt-cache pill. Live: warm amber (fire), with the remaining
time. Cold: ice cyan (deepened in light themes). Local: "Cache Hot (Local)"
in light green — the gateway half marks a route whose provider declares it
genuinely local (`prompt_cache_local`) with a far-future warm-until (real
tiers never exceed 12h), and the desktop half renders the day-scale duration
as local. Unknown: "Cache Unknown" in the shell's tertiary ink — no window at
all (an undeclared loopback route whose expiry is not declared). The clock
produces identical windows for a local server and an undeclared router, so
only a declaration earns "local". The portal shell pins every chip to primary
ink, so the half injects scoped exceptions and a small observer that repaints
the pill after each render. The app copies this folder into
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
