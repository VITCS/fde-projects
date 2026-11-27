// Taking access away — manually, or automatically when something smells wrong.
import { audit } from "../shared/audit.js";
import { isGrantActive } from "./grants.js";
import { endAllSessionsFor } from "./session.js";
import { grants, issuedTokens } from "./store.js";

/** Kill one 5-minute token right now. */
export function revokeToken(jti: string, reason: string, actor: string) {
  const t = issuedTokens.get(jti);
  if (!t || t.revokedAt) return false;
  t.revokedAt = Date.now();
  t.revokedReason = reason;
  audit({ service: "broker", action: "token.revoked", actor, onBehalfOf: t.userId, detail: { jti, reason } });
  return true;
}

/** Tear up the permission slip AND every token minted from it. */
export function revokeGrant(grantId: string, reason: string, actor: string) {
  const g = grants.get(grantId);
  if (!g || g.revokedAt) return false;
  g.revokedAt = Date.now();
  g.revokedReason = reason;
  for (const t of issuedTokens.values()) if (t.grantId === grantId) revokeToken(t.jti, reason, actor);
  audit({ service: "broker", action: "grant.revoked", actor, onBehalfOf: g.userId, detail: { grantId, reason } });
  return true;
}

/** The big red button: the IdP says this person is gone. */
export function revokeEverythingForUser(userId: string, reason: string, actor: string) {
  let count = 0;
  for (const g of grants.values()) if (g.userId === userId && revokeGrant(g.id, reason, actor)) count++;
  endAllSessionsFor(userId);
  audit({ service: "broker", action: "user.revoked_all", actor, onBehalfOf: userId, detail: { grantsRevoked: count, reason } });
  return count;
}

/** The question every API asks: "is this token STILL good?" */
export function isTokenActive(jti: string): boolean {
  const t = issuedTokens.get(jti);
  if (!t || t.revokedAt || t.expiresAt <= Date.now()) return false;
  const g = grants.get(t.grantId);
  return !!g && isGrantActive(g);
}
