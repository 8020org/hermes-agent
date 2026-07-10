# Agent Nextcloud Shell App

This app owns the product-facing `/apps/agent` route.

It is intentionally a small Nextcloud PHP shell around the forked agent web UI.
The browser should authenticate through Nextcloud, then this app can load the
copied web UI bundle and route API/WebSocket traffic through server-side bridge
code. Runtime/provider credentials must stay server-side.

The internal External App backend lives separately in `../agent-exapp` so the
visible route can remain `/apps/agent` even if AppAPI proxy routes are used for
background capabilities.

## Local Install Shape

For a Nextcloud development container, mount or copy this directory as:

```text
custom_apps/agent
```

Then enable it with:

```sh
occ app:enable agent
```

The first route is:

```text
/apps/agent
```

The page currently renders a placeholder mount point. The next slice copies the
existing web UI build into this shell and boots it with `window.__AGENT_CONFIG__`.

## Web UI Build

Build the existing web UI directly into the app static directory:

```sh
HERMES_WEB_ASSET_BASE_PATH=/apps/agent/js/web/ \
HERMES_WEB_OUT_DIR=../nextcloud/agent/js/web \
npm run build --workspace web
```

The template reads `js/web/.vite/manifest.json`, loads the emitted CSS and
module entry, and injects `window.__HERMES_BASE_PATH__ = "/apps/agent"` before
the bundle starts.

## Runtime REST Proxy

The shell app proxies `/apps/agent/api/...` to a private runtime URL configured
server-side. No runtime token is read from browser JavaScript.

Expected system config keys:

```text
agent.runtime_url
agent.runtime_session_token
agent.runtime_session_token_file
agent.bridge_url
agent.bridge_internal_token
agent.bridge_internal_token_file
```

`agent.runtime_session_token` and `agent.runtime_session_token_file` are
optional, mutually substitutable ways to provide the upstream
`X-Hermes-Session-Token` header from the server. Prefer the file form when the
deployment can mount a secret from `/opt/8020`.

WebSocket upgrades are deliberately rejected by this PHP proxy. Chat PTY,
gateway, pub/sub, and events WebSockets are handled by the Agent bridge/edge
route. The copied UI runs in ticket mode (`window.__HERMES_AUTH_REQUIRED__ =
true`), so it asks `/apps/agent/api/auth/ws-ticket` for a browser-safe ticket.
The PHP app mints that ticket through the private bridge using
`agent.bridge_url` and a server-side bridge token.
