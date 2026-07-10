# Agent Bridge

WebSocket-capable private bridge for the Agent Nextcloud app.

The browser never receives runtime session tokens. The authenticated Nextcloud
app calls `POST /api/auth/ws-ticket` on this bridge with a server-side bearer
token, receives a short-lived single-use browser ticket, and returns it to the
web UI. Caddy forwards only WebSocket upgrade requests for known Agent runtime
paths to this bridge. The bridge consumes the ticket and dials the private
runtime dashboard with the server-side `X-Hermes-Session-Token` equivalent as
an upstream `?token=...` query parameter.

## Environment

```text
AGENT_BRIDGE_HOST=0.0.0.0
AGENT_BRIDGE_PORT=8026
AGENT_BRIDGE_INTERNAL_TOKEN_FILE=/run/secrets/agent_bridge_internal_token
HERMES_DASHBOARD_URL=http://host.docker.internal:9119
HERMES_DASHBOARD_AUTH_MODE=basic
HERMES_DASHBOARD_BASIC_AUTH_USERNAME=agent-bridge
HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_FILE=/run/secrets/hermes_dashboard_basic_auth_password
AGENT_BRIDGE_TICKET_TTL_SECONDS=30
```

`AGENT_BRIDGE_INTERNAL_TOKEN` and `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD` can be
used instead of their file variants for local development only. Prefer secret
files under `/opt/8020` in deployment.
