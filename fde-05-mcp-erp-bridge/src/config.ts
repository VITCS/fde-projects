// All settings from environment variables. Defaults are for the local simulator ONLY.
import { randomBytes } from "node:crypto";
import path from "node:path";
import { log } from "./log.ts";

export interface Principal { user: string; scopes: Set<string> }

const env = (k: string, d: string) => process.env[k] ?? d;
const ROOT = path.resolve(import.meta.dirname, "..");

function tokens(): Map<string, Principal> {
  // Bearer tokens for the HTTP transport. In production these are short-lived JWTs from
  // your identity provider (Project 1's broker); here, a JSON map for local testing.
  const raw = env("BRIDGE_TOKENS", JSON.stringify({
    "dev-alice-token": { user: "alice", scopes: ["erp:read", "erp:write"] },
    "dev-viewer-token": { user: "viewer", scopes: ["erp:read"] },
  }));
  const parsed = JSON.parse(raw) as Record<string, { user: string; scopes: string[] }>;
  return new Map(Object.entries(parsed).map(([t, p]) => [t, { user: p.user, scopes: new Set(p.scopes) }]));
}

export function loadConfig() {
  let secret = process.env.APPROVAL_SECRET;
  if (!secret) {
    secret = randomBytes(32).toString("hex");
    log.warn("APPROVAL_SECRET not set: using a random one, so pending approvals do not survive a restart");
  }
  return {
    erp: {
      url: env("ERP_URL", "http://127.0.0.1:8090/sap/bc/soap/rfc"),
      user: env("ERP_USER", "BRIDGE_SVC"),
      password: env("ERP_PASSWORD", "init-dev-only"),
      maxConcurrency: Number(env("ERP_MAX_CONCURRENCY", "4")),   // = the ERP's dialog work processes
      timeoutMs: Number(env("ERP_TIMEOUT_MS", "8000")),
      defaultPlant: env("ERP_DEFAULT_PLANT", "1000"),
    },
    approvalSecret: Buffer.from(secret, "utf8"),
    approvalTtlMs: Number(env("APPROVAL_TTL_MS", "300000")),     // 5 minutes to say yes
    dbPath: env("BRIDGE_DB", path.join(ROOT, "data", "bridge.db")),
    stdioPrincipal: { user: env("BRIDGE_USER", "local-user"), scopes: new Set(env("BRIDGE_SCOPES", "erp:read erp:write").split(/\s+/)) } as Principal,
    http: {
      host: env("HTTP_HOST", "127.0.0.1"),                        // loopback unless you mean it
      port: Number(env("HTTP_PORT", "3005")),
      allowedOrigins: env("ALLOWED_ORIGINS", "").split(",").filter(Boolean),
      tokens: tokens(),
    },
    // Clients that cannot ask the user (no elicitation, or legacy protocol):
    //   "preview" → return a preview + single-use approval token; "deny" → writes refused.
    legacyWrites: env("LEGACY_WRITES", "preview") as "preview" | "deny",
    rateLimitPerMinute: Number(env("RATE_LIMIT_PER_MINUTE", "60")),
  };
}

export type Config = ReturnType<typeof loadConfig>;
