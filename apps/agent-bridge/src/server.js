import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { URL } from "node:url";
import { WebSocket, WebSocketServer } from "ws";

const HOST = process.env.AGENT_BRIDGE_HOST || "127.0.0.1";
const PORT = Number(process.env.AGENT_BRIDGE_PORT || "8026");
const TICKET_TTL_SECONDS = Number(process.env.AGENT_BRIDGE_TICKET_TTL_SECONDS || "30");
const MAX_TICKETS = Number(process.env.AGENT_BRIDGE_MAX_TICKETS || "256");
const RUNTIME_URL = stripTrailingSlash(
  process.env.HERMES_DASHBOARD_URL || "http://127.0.0.1:9119",
);
const RUNTIME_AUTH_MODE = (process.env.HERMES_DASHBOARD_AUTH_MODE || "basic").toLowerCase();
const NEXTCLOUD_USER_HEADER = "x-nextcloud-user-id";
const TRUSTED_ACTOR_HEADER = (
  process.env.HERMES_TRUSTED_ACTOR_HEADER || "x-hermes-actor-id"
).toLowerCase();
const NEXTCLOUD_UID_RE = /^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$/;
const HEADER_NAME_RE = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;
const UNTRUSTED_ACTOR_FIELDS = new Set([
  "actor",
  "actor_id",
  "user_id",
  "nextcloud_user_id",
  "x-nextcloud-user-id",
  "x-hermes-actor-id",
  TRUSTED_ACTOR_HEADER,
]);
const ALLOWED_WS_PATHS = new Set([
  "/api/pty",
  "/api/ws",
  "/api/pub",
  "/api/events",
  "/api/console",
]);

const tickets = new Map();
let runtimeCookie = "";
let runtimeCookieExpiresAt = 0;

if (
  !HEADER_NAME_RE.test(TRUSTED_ACTOR_HEADER)
  || !TRUSTED_ACTOR_HEADER.startsWith("x-")
) {
  throw new Error("HERMES_TRUSTED_ACTOR_HEADER is not a valid HTTP header name");
}

function stripTrailingSlash(value) {
  return String(value || "").replace(/\/+$/, "");
}

function secretFromEnv(name, fileName) {
  const direct = process.env[name];
  if (direct) return direct.trim();
  const path = process.env[fileName];
  if (!path) return "";
  return readFileSync(path, "utf8").trim();
}

function internalToken() {
  return secretFromEnv("AGENT_BRIDGE_INTERNAL_TOKEN", "AGENT_BRIDGE_INTERNAL_TOKEN_FILE");
}

function runtimeToken() {
  return secretFromEnv(
    "HERMES_DASHBOARD_SESSION_TOKEN",
    "HERMES_DASHBOARD_SESSION_TOKEN_FILE",
  );
}

function runtimeBasicUsername() {
  return secretFromEnv(
    "HERMES_DASHBOARD_BASIC_AUTH_USERNAME",
    "HERMES_DASHBOARD_BASIC_AUTH_USERNAME_FILE",
  );
}

function runtimeBasicPassword() {
  return secretFromEnv(
    "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD",
    "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_FILE",
  );
}

function safeEqual(a, b) {
  const left = Buffer.from(a || "");
  const right = Buffer.from(b || "");
  return left.length === right.length && timingSafeEqual(left, right);
}

function bearerToken(req) {
  const raw = req.headers.authorization || "";
  const match = /^Bearer\s+(.+)$/i.exec(String(raw));
  return match?.[1] || "";
}

function isInternalRequest(req) {
  const expected = internalToken();
  return expected !== "" && safeEqual(bearerToken(req), expected);
}

function canonicalActor(value) {
  if (Array.isArray(value)) return "";
  const uid = typeof value === "string" ? value : "";
  return NEXTCLOUD_UID_RE.test(uid) ? `nc:${uid}` : "";
}

function stripUntrustedActorFields(body, contentType = "") {
  if (!body || !String(contentType).toLowerCase().includes("application/json")) {
    return body;
  }
  let payload;
  try {
    payload = JSON.parse(body.toString("utf8"));
  } catch {
    return body;
  }
  if (!payload || Array.isArray(payload) || typeof payload !== "object") return body;
  let changed = false;
  for (const key of Object.keys(payload)) {
    if (UNTRUSTED_ACTOR_FIELDS.has(key.toLowerCase())) {
      delete payload[key];
      changed = true;
    }
  }
  return changed ? Buffer.from(JSON.stringify(payload)) : body;
}

function stripUntrustedActorQuery(url) {
  for (const key of [...url.searchParams.keys()]) {
    if (UNTRUSTED_ACTOR_FIELDS.has(key.toLowerCase())) {
      url.searchParams.delete(key);
    }
  }
  return url;
}

function sendJson(res, status, body) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "content-length": Buffer.byteLength(payload),
  });
  res.end(payload);
}

function mintTicket(metadata = {}) {
  while (tickets.size >= MAX_TICKETS) {
    const oldest = tickets.keys().next().value;
    if (!oldest) break;
    tickets.delete(oldest);
  }

  const ticket = randomBytes(32).toString("base64url");
  tickets.set(ticket, {
    expiresAt: Date.now() + TICKET_TTL_SECONDS * 1000,
    metadata,
  });
  return ticket;
}

function consumeTicket(ticket) {
  pruneTickets();
  const entry = tickets.get(ticket);
  tickets.delete(ticket);
  if (!entry || entry.expiresAt < Date.now()) return null;
  return entry;
}

function pruneTickets() {
  const now = Date.now();
  for (const [ticket, entry] of tickets) {
    if (entry.expiresAt < now) tickets.delete(ticket);
  }
}

function normalizeIncomingPath(pathname) {
  if (pathname.startsWith("/apps/agent/api/")) {
    return pathname.slice("/apps/agent".length);
  }
  return pathname;
}

function copyHeaders(headers, allowed) {
  const result = {};
  for (const [key, value] of headers.entries()) {
    if (allowed.has(key.toLowerCase())) result[key] = value;
  }
  return result;
}

function setCookieHeader(headers) {
  if (typeof headers.getSetCookie === "function") {
    return headers.getSetCookie();
  }
  const raw = headers.get("set-cookie");
  return raw ? [raw] : [];
}

function cookieHeaderFromSetCookie(headers) {
  return setCookieHeader(headers)
    .map((cookie) => cookie.split(";", 1)[0])
    .filter(Boolean)
    .join("; ");
}

async function runtimeLogin() {
  if (RUNTIME_AUTH_MODE !== "basic") return "";
  const username = runtimeBasicUsername();
  const password = runtimeBasicPassword();
  if (!username || !password) {
    throw new Error("runtime basic auth is not configured");
  }

  const response = await fetch(`${RUNTIME_URL}/auth/password-login`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      accept: "application/json",
      "x-forwarded-prefix": "/apps/agent",
    },
    body: JSON.stringify({
      provider: "basic",
      username,
      password,
      next: "/",
    }),
    redirect: "manual",
  });

  if (!response.ok) {
    throw new Error(`runtime password login failed: HTTP ${response.status}`);
  }

  const cookie = cookieHeaderFromSetCookie(response.headers);
  if (!cookie) {
    throw new Error("runtime password login returned no session cookie");
  }

  runtimeCookie = cookie;
  runtimeCookieExpiresAt = Date.now() + 5 * 60 * 1000;
  return runtimeCookie;
}

async function runtimeSessionCookie() {
  if (RUNTIME_AUTH_MODE !== "basic") return "";
  if (runtimeCookie && runtimeCookieExpiresAt > Date.now()) return runtimeCookie;
  return runtimeLogin();
}

async function runtimeFetch(pathWithQuery, init = {}, retry = true) {
  const headers = new Headers(init.headers || {});
  headers.set("x-forwarded-prefix", "/apps/agent");

  if (RUNTIME_AUTH_MODE === "basic") {
    headers.set("cookie", await runtimeSessionCookie());
  } else if (runtimeToken()) {
    headers.set("x-hermes-session-token", runtimeToken());
  }

  const response = await fetch(`${RUNTIME_URL}${pathWithQuery}`, {
    ...init,
    headers,
    redirect: "manual",
  });

  if (response.status === 401 && retry && RUNTIME_AUTH_MODE === "basic") {
    runtimeCookie = "";
    runtimeCookieExpiresAt = 0;
    return runtimeFetch(pathWithQuery, init, false);
  }

  return response;
}

async function upstreamWsUrl(reqUrl, actorId) {
  const incoming = new URL(reqUrl, "http://agent-bridge.local");
  const path = normalizeIncomingPath(incoming.pathname);
  if (!ALLOWED_WS_PATHS.has(path)) return null;

  const base = new URL(RUNTIME_URL);
  base.protocol = base.protocol === "https:" ? "wss:" : "ws:";
  base.pathname = path;
  base.search = incoming.search;
  base.searchParams.delete("ticket");
  stripUntrustedActorQuery(base);
  if (RUNTIME_AUTH_MODE === "basic") {
    const ticket = await mintRuntimeWsTicket(actorId);
    base.searchParams.set("ticket", ticket);
  } else {
    base.searchParams.set("token", runtimeToken());
  }
  return base;
}

async function mintRuntimeWsTicket(actorId) {
  const response = await runtimeFetch("/api/auth/ws-ticket", {
    method: "POST",
    headers: {
      accept: "application/json",
      [TRUSTED_ACTOR_HEADER]: actorId,
    },
  });
  if (!response.ok) {
    throw new Error(`runtime ws-ticket failed: HTTP ${response.status}`);
  }
  const payload = await response.json();
  if (!payload?.ticket) {
    throw new Error("runtime ws-ticket response had no ticket");
  }
  return payload.ticket;
}

async function proxyRuntimeRest(req, res, path) {
  if (!isInternalRequest(req)) {
    sendJson(res, 401, { error: "unauthorized" });
    return;
  }

  const actorId = canonicalActor(req.headers[NEXTCLOUD_USER_HEADER]);
  if (!actorId) {
    sendJson(res, 403, { error: "verified_nextcloud_actor_required" });
    return;
  }

  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const rawBody = chunks.length > 0 ? Buffer.concat(chunks) : undefined;
  const body = stripUntrustedActorFields(rawBody, req.headers["content-type"] || "");

  const incoming = new URL(req.url || "/", "http://agent-bridge.local");
  stripUntrustedActorQuery(incoming);
  const targetPath = `${path}${incoming.search}`;
  const headers = {};
  for (const name of ["accept", "content-type"]) {
    const value = req.headers[name];
    if (value) headers[name] = Array.isArray(value) ? value.join(", ") : value;
  }
  headers[TRUSTED_ACTOR_HEADER] = actorId;
  if (req.headers["x-request-id"]) {
    headers["x-request-id"] = Array.isArray(req.headers["x-request-id"])
      ? req.headers["x-request-id"][0]
      : req.headers["x-request-id"];
  }

  let response;
  try {
    response = await runtimeFetch(targetPath, {
      method: req.method,
      headers,
      body,
    });
  } catch (error) {
    sendJson(res, 502, {
      error: "runtime_proxy_failed",
      message: error.message,
    });
    return;
  }

  const downstreamHeaders = copyHeaders(
    response.headers,
    new Set(["cache-control", "content-disposition", "content-type", "etag", "last-modified"]),
  );
  res.writeHead(response.status, downstreamHeaders);
  const buffer = Buffer.from(await response.arrayBuffer());
  res.end(buffer);
}

function publicHash(value) {
  return createHash("sha256").update(value || "").digest("hex").slice(0, 12);
}

const server = createServer((req, res) => {
  const url = new URL(req.url || "/", "http://agent-bridge.local");

  if (req.method === "GET" && url.pathname === "/healthz") {
    sendJson(res, 200, {
      status: "ok",
      service: "agent-bridge",
      runtime_configured: RUNTIME_URL !== "",
      runtime_auth_mode: RUNTIME_AUTH_MODE,
      runtime_token_configured: runtimeToken() !== "",
      runtime_basic_configured: runtimeBasicUsername() !== "" && runtimeBasicPassword() !== "",
    });
    return;
  }

  if (req.method === "POST" && normalizeIncomingPath(url.pathname) === "/api/auth/ws-ticket") {
    if (!isInternalRequest(req)) {
      sendJson(res, 401, {
        error: "unauthorized",
      });
      return;
    }

    const actorId = canonicalActor(req.headers[NEXTCLOUD_USER_HEADER]);
    if (!actorId) {
      sendJson(res, 403, {
        error: "verified_nextcloud_actor_required",
      });
      return;
    }

    if (RUNTIME_AUTH_MODE !== "basic" && runtimeToken() === "") {
      sendJson(res, 503, {
        error: "runtime_token_not_configured",
      });
      return;
    }

    const ticket = mintTicket({
      actorId,
      request: req.headers["x-request-id"] || "",
    });
    sendJson(res, 200, {
      ticket,
      ttl_seconds: TICKET_TTL_SECONDS,
    });
    return;
  }

  const normalizedPath = normalizeIncomingPath(url.pathname);
  if (normalizedPath.startsWith("/api/")) {
    proxyRuntimeRest(req, res, normalizedPath);
    return;
  }

  sendJson(res, 404, {
    error: "not_found",
  });
});

const wss = new WebSocketServer({ noServer: true });

server.on("upgrade", async (req, socket, head) => {
  const incoming = new URL(req.url || "/", "http://agent-bridge.local");
  const path = normalizeIncomingPath(incoming.pathname);

  if (!ALLOWED_WS_PATHS.has(path)) {
    socket.write("HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }

  const ticket = incoming.searchParams.get("ticket") || "";
  const ticketEntry = consumeTicket(ticket);
  if (!ticketEntry) {
    socket.write("HTTP/1.1 401 Unauthorized\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }

  const actorId = ticketEntry.metadata?.actorId || "";
  if (!actorId.startsWith("nc:")) {
    socket.write("HTTP/1.1 401 Unauthorized\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }

  if (RUNTIME_AUTH_MODE !== "basic" && runtimeToken() === "") {
    socket.write("HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }

  let target;
  try {
    target = await upstreamWsUrl(req.url || "/", actorId);
  } catch (err) {
    console.error(JSON.stringify({
      level: "error",
      message: "failed to prepare upstream websocket",
      error: err.message,
      path,
    }));
    socket.write("HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }
  if (!target) {
    socket.write("HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }

  wss.handleUpgrade(req, socket, head, (client) => {
    const upstream = new WebSocket(target, {
      headers: {
        "x-forwarded-prefix": "/apps/agent",
        [TRUSTED_ACTOR_HEADER]: actorId,
      },
    });

    let opened = false;
    const pendingClientFrames = [];

    upstream.on("open", () => {
      opened = true;
      while (pendingClientFrames.length > 0 && upstream.readyState === WebSocket.OPEN) {
        const [data, isBinary] = pendingClientFrames.shift();
        upstream.send(data, { binary: isBinary });
      }
    });

    client.on("message", (data, isBinary) => {
      if (upstream.readyState === WebSocket.OPEN) {
        upstream.send(data, { binary: isBinary });
      } else if (upstream.readyState === WebSocket.CONNECTING) {
        pendingClientFrames.push([data, isBinary]);
      }
    });

    upstream.on("message", (data, isBinary) => {
      if (client.readyState === WebSocket.OPEN) {
        client.send(data, { binary: isBinary });
      }
    });

    let closing = false;
    const safeCloseCode = (code) => {
      // RFC 6455 reserves 1005, 1006, and 1015; ws reports them locally but
      // they must not be sent in a close frame.
      if (!Number.isInteger(code) || code < 1000 || code >= 5000) return 1000;
      if (code === 1005 || code === 1006 || code === 1015) return 1000;
      return code;
    };

    const closeBoth = (code = 1000, reason = "") => {
      closing = true;
      const closeCode = safeCloseCode(code);
      if (client.readyState === WebSocket.OPEN) {
        client.close(closeCode, reason);
      } else if (client.readyState === WebSocket.CONNECTING) {
        client.terminate();
      }
      if (upstream.readyState === WebSocket.OPEN) {
        upstream.close(closeCode, reason);
      } else if (upstream.readyState === WebSocket.CONNECTING) {
        upstream.terminate();
      }
    };

    client.on("close", (code, reason) => closeBoth(code, reason));
    upstream.on("close", (code, reason) => closeBoth(code, reason));
    upstream.on("error", (err) => {
      if (closing) return;
      console.error(
        JSON.stringify({
          level: "error",
          message: "upstream websocket failed",
          path,
          target: `${target.protocol}//${target.host}${target.pathname}`,
          runtime_token_hash: publicHash(runtimeToken()),
          error: err.message,
          opened,
        }),
      );
      closeBoth(1011, "upstream websocket failed");
    });
    client.on("error", () => closeBoth(1011, "client websocket failed"));
  });
});

setInterval(pruneTickets, Math.max(1, TICKET_TTL_SECONDS) * 1000).unref();

server.listen(PORT, HOST, () => {
  console.log(`agent-bridge listening on http://${HOST}:${PORT}`);
});
