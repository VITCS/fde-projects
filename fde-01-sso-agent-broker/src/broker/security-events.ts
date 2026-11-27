// Receiving signed Security Event Tokens from the IdP (RFC 8417 / RFC 8935).
// This is the "automatic" in automatic revocation: when HR offboards someone,
// the IdP pushes an event and every agent acting for them loses access in seconds.
import express, { Router } from "express";
import { createRemoteJWKSet, jwtVerify } from "jose";
import { BROKER_URL, IDP_URL, SET_ACCOUNT_DISABLED } from "../config.js";
import { audit } from "../shared/audit.js";
import { revokeEverythingForUser } from "./revocation.js";
import { markSeenOnce } from "./store.js";

const idpKeys = createRemoteJWKSet(new URL(`${IDP_URL}/jwks`));

interface SubjectId { format: string; sub?: string; email?: string }

export const securityEvents = Router();

securityEvents.post(
  "/events",
  express.text({ type: "application/secevent+jwt" }), // body is a raw JWT string
  async (req, res) => {
    try {
      const { payload } = await jwtVerify(String(req.body), idpKeys, {
        issuer: IDP_URL,
        audience: BROKER_URL,
        typ: "secevent+jwt", // a login ID token can't be passed off as an event
        algorithms: ["RS256"],
        maxTokenAge: "5m",
        requiredClaims: ["jti", "iat"],
      });
      if (!markSeenOnce(`set:${payload.jti}`, Date.now() + 10 * 60_000)) {
        return res.status(202).end(); // duplicate delivery — already handled
      }
      const events = (payload.events ?? {}) as Record<string, { subject?: SubjectId }>;
      const disabled = events[SET_ACCOUNT_DISABLED];
      if (disabled?.subject?.sub) {
        const n = revokeEverythingForUser(disabled.subject.sub, "IdP: account disabled", "idp-security-event");
        audit({ service: "broker", action: "security_event.processed", actor: "idp", onBehalfOf: disabled.subject.sub, detail: { grantsRevoked: n } });
      }
      res.status(202).end(); // RFC 8935: 202 Accepted
    } catch (e) {
      audit({ service: "broker", action: "security_event.rejected", actor: "unknown", detail: { error: (e as Error).message } });
      res.status(400).json({ err: "invalid_request", description: (e as Error).message });
    }
  },
);
