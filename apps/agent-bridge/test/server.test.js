import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import net from "node:net";
import { after, before, test } from "node:test";
import { WebSocket, WebSocketServer } from "ws";


const INTERNAL_TOKEN = "bridge-test-secret";
const TRUSTED_HEADER = "x-8020-trusted-actor";
let runtimeServer;
let runtimeWss;
let bridgeProcess;
let bridgeBase;
let runtimeRequests = [];
let runtimeUpgrades = [];

async function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close((error) => (error ? reject(error) : resolve(port)));
    });
  });
}

async function waitForHealthy(url, child) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error(`bridge exited with ${child.exitCode}`);
    try {
      const response = await fetch(`${url}/healthz`);
      if (response.ok) return;
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  throw new Error("bridge did not become healthy");
}

async function readBody(req) {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  return Buffer.concat(chunks);
}

function openWebSocket(url, headers = {}) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url, { headers });
    ws.once("open", () => resolve(ws));
    ws.once("unexpected-response", (_req, response) => {
      resolve({ statusCode: response.statusCode, close() {} });
    });
    ws.once("error", reject);
  });
}

before(async () => {
  const runtimePort = await freePort();
  const bridgePort = await freePort();

  runtimeWss = new WebSocketServer({ noServer: true });
  runtimeServer = createServer(async (req, res) => {
    const body = await readBody(req);
    runtimeRequests.push({ url: req.url, method: req.method, headers: req.headers, body });

    if (req.url === "/auth/password-login") {
      res.writeHead(200, {
        "content-type": "application/json",
        "set-cookie": "hermes_session=test-session; Path=/; HttpOnly",
      });
      res.end("{}");
      return;
    }
    if (req.url === "/api/auth/ws-ticket") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ ticket: "runtime-ticket" }));
      return;
    }
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
  });
  runtimeServer.on("upgrade", (req, socket, head) => {
    runtimeUpgrades.push({ url: req.url, headers: req.headers });
    runtimeWss.handleUpgrade(req, socket, head, (ws) => {
      runtimeWss.emit("connection", ws, req);
      setTimeout(() => ws.close(), 20);
    });
  });
  await new Promise((resolve) => runtimeServer.listen(runtimePort, "127.0.0.1", resolve));

  bridgeProcess = spawn(process.execPath, ["src/server.js"], {
    cwd: new URL("..", import.meta.url),
    env: {
      ...process.env,
      AGENT_BRIDGE_HOST: "127.0.0.1",
      AGENT_BRIDGE_PORT: String(bridgePort),
      AGENT_BRIDGE_INTERNAL_TOKEN: INTERNAL_TOKEN,
      HERMES_DASHBOARD_URL: `http://127.0.0.1:${runtimePort}`,
      HERMES_DASHBOARD_AUTH_MODE: "basic",
      HERMES_DASHBOARD_BASIC_AUTH_USERNAME: "agent-bridge",
      HERMES_DASHBOARD_BASIC_AUTH_PASSWORD: "runtime-password",
      HERMES_TRUSTED_ACTOR_HEADER: TRUSTED_HEADER,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  bridgeBase = `http://127.0.0.1:${bridgePort}`;
  await waitForHealthy(bridgeBase, bridgeProcess);
});

after(async () => {
  if (bridgeProcess && bridgeProcess.exitCode === null) {
    bridgeProcess.kill("SIGTERM");
    await new Promise((resolve) => bridgeProcess.once("exit", resolve));
  }
  runtimeWss?.close();
  if (runtimeServer) {
    await new Promise((resolve) => runtimeServer.close(resolve));
  }
});

test("REST uses the internal UID, strips client actor choices, and forwards canonical actor", async () => {
  runtimeRequests = [];
  const response = await fetch(`${bridgeBase}/api/sessions?limit=5&actor_id=nc%3Amallory`, {
    method: "POST",
    headers: {
      authorization: `Bearer ${INTERNAL_TOKEN}`,
      "content-type": "application/json",
      "x-nextcloud-user-id": "georg",
      [TRUSTED_HEADER]: "nc:mallory",
      "x-request-id": "request-123",
    },
    body: JSON.stringify({ title: "mine", actor_id: "nc:mallory", user_id: "mallory" }),
  });
  assert.equal(response.status, 200);

  const proxied = runtimeRequests.find((entry) => entry.url.startsWith("/api/sessions"));
  assert.ok(proxied);
  assert.equal(proxied.url, "/api/sessions?limit=5");
  assert.equal(proxied.headers[TRUSTED_HEADER], "nc:georg");
  assert.equal(proxied.headers["x-request-id"], "request-123");
  assert.deepEqual(JSON.parse(proxied.body), { title: "mine" });
});

test("REST rejects missing, invalid, or unauthenticated Nextcloud actors", async () => {
  const cases = [
    { expected: 401, headers: { "x-nextcloud-user-id": "georg" } },
    { expected: 403, headers: { authorization: `Bearer ${INTERNAL_TOKEN}` } },
    {
      expected: 403,
      headers: {
        authorization: `Bearer ${INTERNAL_TOKEN}`,
        "x-nextcloud-user-id": "nc:georg",
      },
    },
  ];
  for (const { expected, headers } of cases) {
    const response = await fetch(`${bridgeBase}/api/sessions`, { headers });
    assert.equal(response.status, expected);
  }

  const forgedTicket = await fetch(`${bridgeBase}/api/auth/ws-ticket`, {
    method: "POST",
    headers: {
      authorization: `Bearer ${INTERNAL_TOKEN}`,
      [TRUSTED_HEADER]: "nc:mallory",
    },
  });
  assert.equal(forgedTicket.status, 403);
});

test("WS ticket binds canonical actor and ignores upgrade header/query overrides", async () => {
  runtimeRequests = [];
  runtimeUpgrades = [];
  const ticketResponse = await fetch(`${bridgeBase}/api/auth/ws-ticket`, {
    method: "POST",
    headers: {
      authorization: `Bearer ${INTERNAL_TOKEN}`,
      "x-nextcloud-user-id": "georg",
    },
  });
  assert.equal(ticketResponse.status, 200);
  const { ticket } = await ticketResponse.json();

  const ws = await openWebSocket(
    `${bridgeBase.replace("http", "ws")}/api/ws?ticket=${ticket}&actor_id=nc%3Amallory&user_id=mallory`,
    { [TRUSTED_HEADER]: "nc:mallory", "x-nextcloud-user-id": "mallory" },
  );

  const deadline = Date.now() + 2000;
  while ((runtimeRequests.length === 0 || runtimeUpgrades.length === 0) && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  const mint = runtimeRequests.find((entry) => entry.url === "/api/auth/ws-ticket");
  assert.ok(mint);
  assert.equal(mint.headers[TRUSTED_HEADER], "nc:georg");
  assert.equal(runtimeUpgrades.length, 1);
  assert.equal(runtimeUpgrades[0].headers[TRUSTED_HEADER], "nc:georg");
  assert.equal(runtimeUpgrades[0].url, "/api/ws?ticket=runtime-ticket");
  ws.close();

  const replay = await openWebSocket(`${bridgeBase.replace("http", "ws")}/api/ws?ticket=${ticket}`);
  assert.equal(replay.statusCode, 401);
});
