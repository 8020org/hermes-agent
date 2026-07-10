# 8020 Agent Fork

This repository is the product fork of `NousResearch/Hermes-Agent` for the
8020 VPS product.

## Baseline

- Upstream: `https://github.com/NousResearch/Hermes-Agent.git`
- Local path: `/root/agent`
- Product branch after parity promotion: `8020/main`
- Current synchronization candidate: `sync/20260711-5e849942`
- Frozen upstream baseline commit:
  `5e849942c3b9d36fdd48c80e9d13cb66212d9731`
- Previous product baseline commit:
  `8e734810dfcb4f19eac2f442cb75b3962dfec728`
- Running stock image revision observed on 2026-07-09:
  `8e734810dfcb4f19eac2f442cb75b3962dfec728`
- Running stock image digest observed on 2026-07-09:
  `sha256:c3d395cbacc4b3e54abebac3e4ae8e29aab109fb1558d7b6c7d6c30c4763df0c`

The previous baseline commit matches the live container's baked
`/opt/hermes/.hermes_build_sha` and Docker image label
`org.opencontainers.image.revision`. The live container remains the rollback
runtime until the synchronization candidate passes the parity gate and is
promoted. Never merge a moving `upstream/main` into the product branch; replay
the small 8020 overlay onto a deliberately selected immutable commit.

## Remotes

`upstream` points to the original Nous Research repository.

`origin` is intentionally not configured yet. Creating the GitHub fork and
pushing this branch is an outside-world action and should happen only after
explicit operator approval.

Recommended remote shape once approved:

```bash
git remote add origin <8020-owned fork URL>
git push -u origin 8020/main
```

## Build Surfaces

Runtime/container:

```bash
docker build \
  --build-arg HERMES_GIT_SHA="$(git rev-parse HEAD)" \
  --label org.opencontainers.image.revision="$(git rev-parse HEAD)" \
  --label de.8020.hermes.upstream=5e849942c3b9d36fdd48c80e9d13cb66212d9731 \
  -t localhost/8020-hermes:$(git rev-parse HEAD) \
  .
```

Dashboard web UI:

```bash
npm ci
npm run build --workspace web
```

TUI/web-chat renderer:

```bash
npm ci
npm run build --workspace ui-tui
```

Python runtime checks should use Python 3.11-3.13. The VPS host currently has
Python 3.10, so prefer the Docker build or a managed Python/uv environment
rather than installing runtime dependencies directly into the host Python.

## Product Direction

8020 will treat this as a full product fork. The fork will eventually own the
agent runtime, dashboard web UI, TUI/session protocol, and the product-facing
`/apps/agent` app integration. `/root/8020` remains the deployment and runtime
orchestration repository for the VPS.

Keep the live VPS on the stock `nousresearch/hermes-agent` image until the
candidate builds, runs, and passes the complete parity smoke checks. The
deployment must then use the full product-SHA image tag and both OCI revision
labels; floating `latest` is not a valid showcase baseline.

## Nextcloud App Layout

The fork now carries the first Agent app scaffold:

- `nextcloud/agent`: the product-facing Nextcloud app with id `agent`, nav name
  `Agent`, and route ownership for `/apps/agent`.
- `nextcloud/agent-exapp`: the internal AppAPI backend scaffold with id
  `agent_backend`.

This split keeps the visible product route under normal Nextcloud app routing
while preserving a path to AppAPI/HaRP backend capabilities. It also avoids
making browser chat/WebSocket behavior depend on AppAPI proxy routes before
the runtime-routing slice has proved the right bridge.
