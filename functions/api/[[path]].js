/**
 * Cloudflare Pages Function: TradingView Super-Analyst Auth + R2 API (/api/*)
 *
 * Erforderliche Bindings in Cloudflare Pages -> Settings:
 *   - R2 Bucket: DATA_BUCKET
 *   - Secret:    TELEGRAM_BOT_TOKEN
 *   - Secret:    AUTH_JWT_SECRET
 *   - Secret:    WRITE_TOKEN
 * Optional Env Vars:
 *   - ADMIN_TELEGRAM_IDS (kommagetrennt, Fallback falls Policy noch nicht hochgeladen)
 *   - R2_KEY_PREFIX      (z. B. "trading/" falls R2-Bucket mit EVCC geteilt wird)
 */

const COOKIE_NAME = "trading_session";
const SESSION_TTL_SEC = 7 * 86400; // 7 Tage
const TELEGRAM_AUTH_MAX_AGE_SEC = 600; // 10 Minuten
const MAX_UPLOAD_BYTES = 25 * 1024 * 1024; // 25 MiB
const POLICY_KEY = "_private/auth_policy.json";

const TRADER_READ_JSON_KEYS = new Set(["market_analysis_db.json", "history.json", "rsi_divergences.json"]);
const ADMIN_READ_JSON_KEYS = new Set([
  "market_analysis_db.json",
  "history.json",
  "ai_quota_state.json",
  "gemini_execution_log.json",
  "backtest_results.json",
  "strategy_lab_results.json",
  "custom_strategies_report.json",
  "x_audit_results.json",
  "evo_lab_status.json",
  "degencoder_single_study.json",
  "rsi_divergences.json",
]);
const TRADER_ALLOWED_DB_KEYS = new Set([
  "timestamp",
  "total_analyzed",
  "long_count",
  "short_count",
  "neutral_count",
  "assets",
  "watchlists",
  "last_quotes_update",
  "last_quotes_update_str",
  "user_positions",
  "user_positions_history",
]);

const encoder = new TextEncoder();
const decoder = new TextDecoder();

function r2Key(env, key) {
  const rawPrefix = env.R2_KEY_PREFIX !== undefined ? env.R2_KEY_PREFIX : "trading/";
  const prefix = String(rawPrefix).replace(/^\/+/, "");
  return prefix ? `${prefix.replace(/\/+$/, "")}/${key}` : key;
}

function jsonResponse(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0, private",
      Pragma: "no-cache",
      "X-Content-Type-Options": "nosniff",
      ...extraHeaders,
    },
  });
}

function b64urlEncode(bytes) {
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function b64urlDecode(str) {
  let padded = String(str || "").replace(/-/g, "+").replace(/_/g, "/");
  while (padded.length % 4) padded += "=";
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function constantTimeBytesEqual(a, b) {
  if (!(a instanceof Uint8Array) || !(b instanceof Uint8Array) || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

async function timingSafeStringEqual(provided, expected) {
  if (typeof provided !== "string" || typeof expected !== "string" || !expected) return false;
  const [hashA, hashB] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(provided)),
    crypto.subtle.digest("SHA-256", encoder.encode(expected)),
  ]);
  return constantTimeBytesEqual(new Uint8Array(hashA), new Uint8Array(hashB));
}

function toHex(bytes) {
  return Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

async function verifyTelegramPayload(payload, botToken) {
  if (!payload || typeof payload !== "object" || !botToken) return false;
  const hash = String(payload.hash || "").trim().toLowerCase();
  const id = String(payload.id || "").trim();
  const authDate = Number(payload.auth_date);
  if (!hash || !id || !Number.isFinite(authDate) || !/^[0-9a-f]{64}$/.test(hash)) {
    return false;
  }

  const nowSec = Math.floor(Date.now() / 1000);
  if (authDate > nowSec + 300 || nowSec - authDate > TELEGRAM_AUTH_MAX_AGE_SEC) {
    return false;
  }

  const allowedFields = ["auth_date", "first_name", "id", "last_name", "photo_url", "username"];
  const lines = [];
  for (const key of allowedFields.sort()) {
    const val = payload[key];
    if (val !== undefined && val !== null && String(val) !== "") {
      lines.push(`${key}=${String(val)}`);
    }
  }
  const dataCheckString = lines.join("\n");

  const secretKeyBytes = await crypto.subtle.digest("SHA-256", encoder.encode(botToken));
  const hmacKey = await crypto.subtle.importKey(
    "raw",
    secretKeyBytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sigBuf = await crypto.subtle.sign("HMAC", hmacKey, encoder.encode(dataCheckString));
  return timingSafeStringEqual(hash, toHex(new Uint8Array(sigBuf)));
}

async function signSessionToken(claims, secret) {
  const headerB64 = b64urlEncode(encoder.encode(JSON.stringify({ alg: "HS256", typ: "JWT" })));
  const payloadB64 = b64urlEncode(encoder.encode(JSON.stringify(claims)));
  const signingInput = `${headerB64}.${payloadB64}`;
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(signingInput)));
  return `${signingInput}.${b64urlEncode(sig)}`;
}

async function verifySessionToken(token, secret) {
  if (!token || !secret || typeof token !== "string") return null;
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const [headerB64, payloadB64, sigB64] = parts;
  try {
    const key = await crypto.subtle.importKey(
      "raw",
      encoder.encode(secret),
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign"]
    );
    const expectedSig = new Uint8Array(
      await crypto.subtle.sign("HMAC", key, encoder.encode(`${headerB64}.${payloadB64}`))
    );
    if (!constantTimeBytesEqual(b64urlDecode(sigB64), expectedSig)) return null;
    const claims = JSON.parse(decoder.decode(b64urlDecode(payloadB64)));
    const nowSec = Math.floor(Date.now() / 1000);
    if (!claims || !claims.sub || !claims.exp || nowSec >= Number(claims.exp)) return null;
    return claims;
  } catch {
    return null;
  }
}

function getCookie(request, name) {
  const raw = request.headers.get("Cookie") || "";
  for (const part of raw.split(";")) {
    const idx = part.indexOf("=");
    if (idx === -1) continue;
    if (part.slice(0, idx).trim() === name) {
      try {
        return decodeURIComponent(part.slice(idx + 1).trim());
      } catch {
        return "";
      }
    }
  }
  return "";
}

function buildSessionCookie(token, maxAgeSec) {
  return `${COOKIE_NAME}=${encodeURIComponent(token)}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAgeSec}`;
}

async function loadAuthPolicy(env) {
  try {
    const obj = await env.DATA_BUCKET.get(r2Key(env, POLICY_KEY));
    if (obj) {
      const parsed = await obj.json();
      if (parsed && typeof parsed === "object") return parsed;
    }
  } catch {
    // fallback below
  }
  const envAdmins = String(env.ADMIN_TELEGRAM_IDS || "")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
  return { admin_chat_ids: envAdmins, admin_usernames: [], authorized_users: {} };
}

function evaluateUserRole(user, policy, env) {
  const uid = String(user.id || user.sub || "").trim();
  if (!uid) return null;

  const envAdmins = String(env.ADMIN_TELEGRAM_IDS || "")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
  const cfgAdminIds = Array.isArray(policy.admin_chat_ids) ? policy.admin_chat_ids.map((x) => String(x).trim()) : [];

  // Autorisierung ausschliesslich ueber unveraenderliche numerische Telegram-ID
  if (envAdmins.includes(uid) || cfgAdminIds.includes(uid)) {
    return "admin";
  }

  const authUsers = policy.authorized_users && typeof policy.authorized_users === "object" ? policy.authorized_users : {};
  for (const udata of Object.values(authUsers)) {
    const udataChatId = String((udata && udata.chat_id) || "").trim();
    if (udataChatId && udataChatId === uid) {
      return udata && udata.role === "admin" ? "admin" : "trader";
    }
  }
  return null;
}

async function requireAuthenticatedUser(request, env) {
  if (!env.DATA_BUCKET || !env.AUTH_JWT_SECRET) return null;
  const token = getCookie(request, COOKIE_NAME);
  if (!token) return null;
  const claims = await verifySessionToken(token, env.AUTH_JWT_SECRET);
  if (!claims) return null;
  const policy = await loadAuthPolicy(env);
  const liveRole = evaluateUserRole(claims, policy, env);
  if (!liveRole) return null;
  return {
    user: {
      id: String(claims.sub),
      username: claims.username || "",
      first_name: claims.first_name || "Trader",
      photo_url: claims.photo_url || "",
      role: liveRole,
    },
    policy,
  };
}

function filterMarketDbForUser(db, user, policy) {
  const isAdmin = user.role === "admin";
  if (isAdmin) {
    return {
      ...db,
      auth_config: {
        admin_usernames: Array.isArray(policy.admin_usernames) ? policy.admin_usernames : [],
        authorized_users: policy.authorized_users || {},
      },
    };
  }

  const filtered = {};
  for (const field of TRADER_ALLOWED_DB_KEYS) {
    if (Object.prototype.hasOwnProperty.call(db, field)) {
      filtered[field] = db[field];
    }
  }
  if (Array.isArray(filtered.user_positions)) {
    filtered.user_positions = filtered.user_positions.filter(
      (p) => p && String(p.user_id || "").trim() === user.id
    );
  }
  if (Array.isArray(filtered.user_positions_history)) {
    filtered.user_positions_history = filtered.user_positions_history.filter(
      (p) => p && String(p.user_id || "").trim() === user.id
    );
  }
  return filtered;
}

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const path = url.pathname;
  const method = request.method.toUpperCase();

  if (path === "/api/health") {
    if (method !== "GET" && method !== "HEAD") return jsonResponse({ error: "method_not_allowed" }, 405);
    const configured = Boolean(
      env.DATA_BUCKET && env.TELEGRAM_BOT_TOKEN && env.AUTH_JWT_SECRET && env.WRITE_TOKEN
    );
    return jsonResponse({ ok: true, service: "trading-pages-api", configured }, 200);
  }

  if (path === "/api/auth/telegram") {
    if (method !== "POST") return jsonResponse({ error: "method_not_allowed" }, 405);
    if (!env.DATA_BUCKET || !env.TELEGRAM_BOT_TOKEN || !env.AUTH_JWT_SECRET) {
      return jsonResponse({ error: "server_misconfigured" }, 500);
    }
    let payload;
    try {
      payload = await request.json();
    } catch {
      return jsonResponse({ error: "invalid_json" }, 400);
    }
    if (!(await verifyTelegramPayload(payload, env.TELEGRAM_BOT_TOKEN))) {
      return jsonResponse({ error: "invalid_telegram_signature" }, 403);
    }

    const policy = await loadAuthPolicy(env);
    const role = evaluateUserRole(payload, policy, env);
    if (!role) return jsonResponse({ error: "not_authorized" }, 403);

    const nowSec = Math.floor(Date.now() / 1000);
    const user = {
      id: String(payload.id),
      username: String(payload.username || "").replace(/^@/, ""),
      first_name: String(payload.first_name || payload.username || "Trader"),
      photo_url: String(payload.photo_url || ""),
      role,
    };
    const token = await signSessionToken(
      {
        sub: user.id,
        username: user.username,
        first_name: user.first_name,
        photo_url: user.photo_url,
        role: user.role,
        iat: nowSec,
        exp: nowSec + SESSION_TTL_SEC,
      },
      env.AUTH_JWT_SECRET
    );
    return jsonResponse(
      { authenticated: true, user },
      200,
      { "Set-Cookie": buildSessionCookie(token, SESSION_TTL_SEC) }
    );
  }

  if (path === "/api/auth/session") {
    if (method !== "GET") return jsonResponse({ error: "method_not_allowed" }, 405);
    const authCtx = await requireAuthenticatedUser(request, env);
    if (!authCtx) {
      return jsonResponse(
        { authenticated: false },
        401,
        { "Set-Cookie": buildSessionCookie("", 0) }
      );
    }
    return jsonResponse({ authenticated: true, user: authCtx.user }, 200);
  }

  if (path === "/api/auth/logout") {
    if (method !== "POST") return jsonResponse({ error: "method_not_allowed" }, 405);
    return jsonResponse({ ok: true }, 200, { "Set-Cookie": buildSessionCookie("", 0) });
  }

  // Upload vom Pi (PUT /api/ingest/<key>)
  if (path.startsWith("/api/ingest/")) {
    if (method !== "PUT") return jsonResponse({ error: "method_not_allowed" }, 405);
    if (!env.DATA_BUCKET || !env.WRITE_TOKEN) return jsonResponse({ error: "server_misconfigured" }, 500);

    const authHeader = request.headers.get("Authorization") || "";
    const m = authHeader.match(/^Bearer\s+(.+)$/i);
    const token = m ? m[1].trim() : "";
    if (!(await timingSafeStringEqual(token, env.WRITE_TOKEN))) {
      return jsonResponse({ error: "unauthorized" }, 401);
    }

    const subKey = path.slice("/api/ingest/".length).replace(/^\/+/, "");
    const isSvg = /^charts\/[A-Za-z0-9._-]+\.svg$/.test(subKey);
    const isAllowedJson = subKey === "_auth_policy.json" || ADMIN_READ_JSON_KEYS.has(subKey);
    if (!isSvg && !isAllowedJson) {
      return jsonResponse({ error: "invalid_ingest_key" }, 400);
    }

    const bodyText = await request.text();
    if (!bodyText) return jsonResponse({ error: "empty_body" }, 400);
    const byteLength = encoder.encode(bodyText).byteLength;
    if (byteLength > MAX_UPLOAD_BYTES) {
      return jsonResponse({ error: "payload_too_large" }, 413);
    }

    const updatedAt = new Date().toISOString();
    if (isSvg) {
      await env.DATA_BUCKET.put(r2Key(env, subKey), bodyText, {
        httpMetadata: { contentType: "image/svg+xml; charset=utf-8", cacheControl: "no-store" },
        customMetadata: { updatedAt },
      });
      return jsonResponse({ ok: true, key: subKey, bytes: byteLength, updated_at: updatedAt }, 200);
    }

    let parsed;
    try {
      parsed = JSON.parse(bodyText);
    } catch {
      return jsonResponse({ error: "invalid_json" }, 400);
    }

    if (subKey === "_auth_policy.json") {
      await env.DATA_BUCKET.put(r2Key(env, POLICY_KEY), JSON.stringify(parsed), {
        httpMetadata: { contentType: "application/json; charset=utf-8", cacheControl: "no-store" },
        customMetadata: { updatedAt },
      });
      return jsonResponse({ ok: true, key: POLICY_KEY, bytes: byteLength, updated_at: updatedAt }, 200);
    }

    if (subKey === "market_analysis_db.json" && parsed && typeof parsed === "object") {
      // auth_config niemals aus market_analysis_db.json uebernehmen oder ausliefern
      delete parsed.auth_config;
    }

    await env.DATA_BUCKET.put(r2Key(env, subKey), JSON.stringify(parsed), {
      httpMetadata: { contentType: "application/json; charset=utf-8", cacheControl: "no-store" },
      customMetadata: { updatedAt },
    });
    return jsonResponse({ ok: true, key: subKey, bytes: byteLength, updated_at: updatedAt }, 200);
  }

  // Geschuetzter Datenabruf (GET /api/data/<key>)
  if (path.startsWith("/api/data/")) {
    if (method !== "GET" && method !== "HEAD") return jsonResponse({ error: "method_not_allowed" }, 405);
    const authCtx = await requireAuthenticatedUser(request, env);
    if (!authCtx) return jsonResponse({ error: "unauthorized" }, 401);

    const subKey = path.slice("/api/data/".length).replace(/^\/+/, "");
    const isSvg = /^charts\/[A-Za-z0-9._-]+\.svg$/.test(subKey);

    if (isSvg) {
      const obj = await env.DATA_BUCKET.get(r2Key(env, subKey));
      if (!obj) return jsonResponse({ error: "not_found" }, 404);
      return new Response(method === "HEAD" ? null : obj.body, {
        status: 200,
        headers: {
          "Content-Type": "image/svg+xml; charset=utf-8",
          "Cache-Control": "no-store, private",
          "X-Content-Type-Options": "nosniff",
          "Content-Security-Policy": "sandbox",
        },
      });
    }

    if (!ADMIN_READ_JSON_KEYS.has(subKey)) {
      return jsonResponse({ error: "not_found" }, 404);
    }
    if (authCtx.user.role !== "admin" && !TRADER_READ_JSON_KEYS.has(subKey)) {
      return jsonResponse({ error: "forbidden" }, 403);
    }

    const obj = await env.DATA_BUCKET.get(r2Key(env, subKey));
    if (!obj) return jsonResponse({ error: "no_data_yet" }, 404);
    if (method === "HEAD") return new Response(null, { status: 200 });

    if (subKey === "market_analysis_db.json") {
      const db = await obj.json();
      return jsonResponse(filterMarketDbForUser(db, authCtx.user, authCtx.policy), 200);
    }

    return new Response(obj.body, {
      status: 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0, private",
        "X-Content-Type-Options": "nosniff",
      },
    });
  }

  return jsonResponse({ error: "not_found" }, 404);
}
