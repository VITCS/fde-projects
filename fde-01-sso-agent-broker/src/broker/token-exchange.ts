// RFC 8693 OAuth 2.0 Token Exchange — the moment an agent trades
//   (its permission slip) + (proof it's really that agent)
// for a 5-minute, narrowly scoped access token.
import { decodeJwt, importJWK, jwtVerify } from "jose";
import { BROKER_URL, MAX_ASSERTION_AGE_SECONDS, REVOKE_GRANT_ON_ESCALATION } from "../config.js";
import { audit } from "../shared/audit.js";
import { findGrantByHandle, isGrantActive } from "./grants.js";
import { AGENTS, isAgentId, type AgentId } from "./policy.js";
import { revokeGrant } from "./revocation.js";
import { markSeenOnce } from "./store.js";
import { mintAgentToken } from "./token-service.js";

export const GRANT_TYPE_TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange";
export const TOKEN_TYPE_DELEGATION_GRANT = "urn:acme:params:oauth:token-type:delegation-grant";
export const TOKEN_TYPE_JWT = "urn:ietf:params:oauth:token-type:jwt";
export const TOKEN_TYPE_ACCESS_TOKEN = "urn:ietf:params:oauth:token-type:access_token";
export const TOKEN_ENDPOINT = `${BROKER_URL}/token`;

/** OAuth errors have standard names, so every client knows how to react. */
export class OAuthError extends Error {
  constructor(public code: string, public description: string, public status = 400) {
    super(description);
  }
}

/**
 * The agent proves who it is with a tiny JWT signed by ITS OWN private key
 * ("private_key_jwt", RFC 7523). No shared password to leak.
 */
export async function verifyAgentAssertion(assertion: string): Promise<AgentId> {
  let claimed: unknown;
  try { claimed = decodeJwt(assertion).sub; } catch { /* fall through */ }
  if (!isAgentId(claimed)) throw new OAuthError("invalid_client", "Unknown agent", 401);

  const key = await importJWK(AGENTS[claimed].publicJwk(), "ES256");
  let payload;
  try {
    ({ payload } = await jwtVerify(assertion, key, {
      algorithms: ["ES256"],
      issuer: claimed,
      subject: claimed,
      audience: TOKEN_ENDPOINT, // made for US, can't be replayed elsewhere
      maxTokenAge: `${MAX_ASSERTION_AGE_SECONDS}s`,
      requiredClaims: ["jti", "exp", "iat"],
    }));
  } catch (e) {
    throw new OAuthError("invalid_client", `Agent assertion rejected: ${(e as Error).message}`, 401);
  }
  // Each assertion works once. A copied one is useless.
  if (!markSeenOnce(`assertion:${payload.jti}`, payload.exp! * 1000)) {
    throw new OAuthError("invalid_client", "Assertion replay detected", 401);
  }
  return claimed;
}

export async function exchangeToken(form: Record<string, string | undefined>) {
  if (form.grant_type !== GRANT_TYPE_TOKEN_EXCHANGE) throw new OAuthError("unsupported_grant_type", "Use token exchange");
  if (form.subject_token_type !== TOKEN_TYPE_DELEGATION_GRANT || !form.subject_token) {
    throw new OAuthError("invalid_request", "subject_token must be a delegation grant");
  }
  if (form.actor_token_type !== TOKEN_TYPE_JWT || !form.actor_token) {
    throw new OAuthError("invalid_request", "actor_token must be the agent's signed JWT");
  }

  // 1. WHO is asking? (the robot)
  const agentId = await verifyAgentAssertion(form.actor_token);

  // 2. Is the permission slip real, theirs, and still valid?
  const grant = findGrantByHandle(form.subject_token);
  if (!grant || grant.agentId !== agentId) throw new OAuthError("invalid_grant", "Unknown delegation grant");
  if (!isGrantActive(grant)) throw new OAuthError("invalid_grant", `Grant is ${grant.revokedAt ? "revoked" : "expired"}`);

  // 3. WHERE will the token be used? Only APIs this agent is registered for.
  const audience = form.audience ?? form.resource;
  if (!audience || !(AGENTS[agentId].allowedAudiences as readonly string[]).includes(audience)) {
    throw new OAuthError("invalid_target", "Audience not allowed for this agent");
  }

  // 4. WHAT may it do? Ask for less (down-scoping) = fine. Ask for more = tripwire.
  const requested = (form.scope ?? "").split(" ").filter(Boolean);
  if (requested.length === 0) throw new OAuthError("invalid_scope", "Ask for at least one scope");
  const extra = requested.filter((s) => !grant.scopes.includes(s));
  if (extra.length > 0) {
    audit({ service: "broker", action: "token.escalation_attempt", actor: agentId, onBehalfOf: grant.userId, detail: { extra } });
    if (REVOKE_GRANT_ON_ESCALATION) revokeGrant(grant.id, `escalation attempt: ${extra.join(", ")}`, "policy-engine");
    throw new OAuthError("invalid_scope", `Not granted: ${extra.join(", ")}`);
  }

  // 5. All good → a 5-minute token for exactly what was asked.
  const minted = await mintAgentToken(grant, requested, audience);
  return {
    access_token: minted.token,
    issued_token_type: TOKEN_TYPE_ACCESS_TOKEN,
    token_type: "Bearer",
    expires_in: minted.expiresIn,
    scope: minted.scope,
  };
}
