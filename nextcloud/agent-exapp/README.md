# Agent ExApp Backend

This directory contains the Nextcloud External App entry point for the Agent
fork and its private runtime bridge.

The transitional PHP wrapper in `../agent` still owns the browser-visible
`/apps/agent` route. This package uses the internal app id `agent_backend` so
it can coexist while the fork moves toward a complete ExApp product.

## Shape

- `appinfo/info.xml` declares the Nextcloud app metadata and External App Docker
  install metadata.
- `Dockerfile` builds a small Python/FastAPI ExApp container and bundles `frpc`
  for HaRP routing.
- `start.sh` starts HaRP/FRP when the deploy daemon injects `HP_*` variables,
  then starts the placeholder ExApp service.
- `healthcheck.sh` verifies the AppAPI heartbeat endpoint.
- `ex_app/lib/main.py` exposes a minimal AppAPI lifecycle surface.

Current endpoints:

- `GET /heartbeat` for AppAPI/deploy-daemon liveness.
- `GET /health` for operator checks through the authenticated route.
- `GET|POST|PUT|PATCH|DELETE /api/{path}` proxies authenticated API requests to
  the private Agent bridge.

For API requests, `AppAPIAuthMiddleware` verifies the AppAPI signature and
stores the authenticated Nextcloud UID in the ASGI request scope. The ExApp
uses only that scope value, never a browser header, query parameter, or JSON
field, and passes the raw UID to the authenticated bridge. The bridge owns
canonical `nc:<uid>` conversion.

## Build

Build from the repository root so the Dockerfile can copy this package:

```bash
docker build -f nextcloud/agent-exapp/Dockerfile -t 8020-agent-backend:dev .
```

The image intentionally contains no production secrets. Runtime credentials,
provider tokens, AppAPI shared secrets, and persistent agent state should be
injected by the Nextcloud AppAPI deploy daemon or the host deployment layer.

## Manual Smoke Run

```bash
docker run --rm -p 23000:23000 8020-agent-backend:dev
curl -fsS http://127.0.0.1:23000/heartbeat
curl -fsS http://127.0.0.1:23000/health
```

Manual runs do not exercise AppAPI authentication or HaRP. They only prove that
the placeholder container starts and exposes the lifecycle endpoints.

The service defaults to `APPAPI_AUTH_MODE=auto`: it enables
`nc-py-api` request authentication when Nextcloud/AppAPI connection variables
are present, and skips that middleware for local smoke runs. Set
`APPAPI_AUTH_MODE=required` in a real deployment if you want startup/import
problems to fail closed while wiring AppAPI.

## AppAPI Registration Sketch

The concrete registration command depends on the target Nextcloud deployment and
AppAPI deploy daemon. The intended flow is:

1. Build or publish `8020-agent-backend:dev`.
2. Install/register this app through Nextcloud AppAPI using `appinfo/info.xml`.
3. Let the deploy daemon inject the `HP_*` variables and app shared secret.
4. Confirm `/heartbeat` succeeds and `/health` is reachable through AppAPI.

Do not put tokens, OAuth credentials, provider keys, or persistent runtime data
in this directory. Keep runtime state under the host deployment path, not in the
source tree.

## HaRP Notes

`start.sh` is compatible with HaRP-style deployments that provide:

- `HP_SHARED_KEY`
- `HP_FRP_ADDRESS`
- `HP_FRP_PORT`
- optional client certificates at `/certs/frp`

When those variables are present, the script writes `/frpc.toml` and starts
`frpc` before the FastAPI service. The proxy targets the local TCP listener on
`127.0.0.1:${APP_PORT}` so later runtime bridge work can add REST, streaming,
and WebSocket routes without changing the basic HaRP bootstrap.

## Migration Direction

Later slices should replace the placeholder API with:

- the Agent web UI asset/runtime serving path;
- session and WebSocket adaptation for `/apps/agent`;
- Nextcloud user attribution and permission-aware context tools;
- approval-gated action endpoints for external effects;
- durable runtime configuration mounted from deployment state, not baked into
  the image.
