// Delegation grants: the user's signed-off permission slip for one agent.
import { createHash, randomBytes, randomUUID } from "node:crypto";
import { MAX_GRANT_TTL_SECONDS } from "../config.js";
import { audit } from "../shared/audit.js";
import { delegableScopes, type AgentId } from "./policy.js";
import { grants, type Grant, type Session } from "./store.js";

const sha256 = (s: string) => createHash("sha256").update(s).digest("hex");

export function createGrant(
  user: Session, agentId: AgentId, requestedScopes: string[], ttlSeconds: number,
): { grant: Grant; handle: string } {
  // Re-check on the server: never trust the checkboxes the browser sent.
  const allowed = delegableScopes(user.groups, agentId);
  const scopes = requestedScopes.filter((s) => allowed.includes(s));
  if (scopes.length === 0) throw new Error("No delegable scopes selected");

  const ttl = Math.min(Math.max(ttlSeconds, 60), MAX_GRANT_TTL_SECONDS);
  // The handle is a secret like a password: shown once, stored only as a hash.
  const handle = `dgr_${randomBytes(32).toString("base64url")}`;
  const grant: Grant = {
    id: `grant_${randomUUID().slice(0, 8)}`,
    userId: user.userId,
    userEmail: user.email,
    agentId,
    scopes,
    createdAt: Date.now(),
    expiresAt: Date.now() + ttl * 1000,
    handleHash: sha256(handle),
  };
  grants.set(grant.id, grant);
  audit({ service: "broker", action: "grant.created", actor: user.userId, detail: { grantId: grant.id, agentId, scopes, ttl } });
  return { grant, handle };
}

export function findGrantByHandle(handle: string): Grant | undefined {
  const h = sha256(handle);
  for (const g of grants.values()) if (g.handleHash === h) return g;
}

export const isGrantActive = (g: Grant) => !g.revokedAt && g.expiresAt > Date.now();

export const grantsForUser = (userId: string) =>
  [...grants.values()].filter((g) => g.userId === userId).sort((a, b) => b.createdAt - a.createdAt);
