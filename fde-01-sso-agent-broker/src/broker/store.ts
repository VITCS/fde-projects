// The broker's memory. In-memory Maps keep the demo dependency-free;
// in production these become Redis (fast revocation checks) or Postgres.
import type { AgentId } from "./policy.js";

export interface Session {
  id: string;
  userId: string; // immutable IdP id, e.g. "u-alice"
  email: string;
  name: string;
  groups: string[];
  via: "oidc" | "saml";
  createdAt: number;
}

/** A user's permission slip: "agent X may do Y for me until Z". */
export interface Grant {
  id: string;
  userId: string;
  userEmail: string;
  agentId: AgentId;
  scopes: string[];
  createdAt: number;
  expiresAt: number;
  handleHash: string; // we store only a HASH of the secret handle, like a password
  revokedAt?: number;
  revokedReason?: string;
}

/** Every 5-minute token we ever minted, so we can revoke it before it expires. */
export interface IssuedToken {
  jti: string; // unique token id
  grantId: string;
  userId: string;
  agentId: AgentId;
  scope: string;
  audience: string;
  issuedAt: number;
  expiresAt: number;
  revokedAt?: number;
  revokedReason?: string;
}

export const sessions = new Map<string, Session>();
export const grants = new Map<string, Grant>();
export const issuedTokens = new Map<string, IssuedToken>();

/** One-time ids we've already seen (agent assertions, SAML assertions, events). */
const seen = new Map<string, number>();
export function markSeenOnce(id: string, expiresAtMs: number): boolean {
  if (seen.has(id)) return false; // replay!
  seen.set(id, expiresAtMs);
  return true;
}

// Housekeeping: forget expired tokens and replay ids once they can't matter.
setInterval(() => {
  const now = Date.now();
  for (const [k, t] of issuedTokens) if (t.expiresAt < now - 60_000) issuedTokens.delete(k);
  for (const [k, exp] of seen) if (exp < now) seen.delete(k);
}, 30_000).unref();
