// Minting the 5-minute agent access token (a signed JWT, RFC 9068 profile).
import { randomUUID } from "node:crypto";
import { SignJWT } from "jose";
import { ACCESS_TOKEN_TTL_SECONDS, BROKER_URL } from "../config.js";
import { audit } from "../shared/audit.js";
import { loadKey, privateKeyFor } from "../shared/keys.js";
import { issuedTokens, type Grant } from "./store.js";

export async function mintAgentToken(grant: Grant, scopes: string[], audience: string) {
  const key = loadKey("broker");
  const jti = randomUUID();
  const now = Math.floor(Date.now() / 1000);
  // Never outlive the permission slip it came from.
  const exp = Math.min(now + ACCESS_TOKEN_TTL_SECONDS, Math.floor(grant.expiresAt / 1000));
  const scope = scopes.join(" ");

  const token = await new SignJWT({
    scope, // what it may do
    client_id: grant.agentId, // which software is holding it
    act: { sub: grant.agentId }, // RFC 8693 "actor": the agent acting…
    grant_id: grant.id, // …under this permission slip…
    email: grant.userEmail,
  })
    .setProtectedHeader({ alg: "ES256", kid: key.kid, typ: "at+jwt" })
    .setIssuer(BROKER_URL)
    .setSubject(grant.userId) // …on behalf of this human
    .setAudience(audience) // only this API may accept it
    .setIssuedAt(now)
    .setNotBefore(now)
    .setExpirationTime(exp)
    .setJti(jti)
    .sign(await privateKeyFor("broker"));

  issuedTokens.set(jti, {
    jti, grantId: grant.id, userId: grant.userId, agentId: grant.agentId, scope, audience,
    issuedAt: now * 1000, expiresAt: exp * 1000,
  });
  audit({ service: "broker", action: "token.issued", actor: grant.agentId, onBehalfOf: grant.userId, detail: { jti, scope, exp } });
  return { token, jti, expiresIn: exp - now, scope };
}

/** The public half of our signing key, published so APIs can verify tokens. */
export const brokerJwks = () => ({ keys: [loadKey("broker").publicJwk] });
