// The protected "Acme Calendar API" — the thing the agent actually wants to use.
// It trusts the broker's tokens, and nothing else.
import express, { type NextFunction, type Request, type Response } from "express";
import { createRemoteJWKSet, jwtVerify, type JWTPayload } from "jose";
import { API_URL, BROKER_URL, RESOURCE_CLIENT_ID, RESOURCE_CLIENT_SECRET } from "../config.js";
import { audit } from "../shared/audit.js";

// Download (and cache) the broker's public keys.
const brokerKeys = createRemoteJWKSet(new URL(`${BROKER_URL}/.well-known/jwks.json`));

interface AgentClaims extends JWTPayload { scope: string; client_id: string; act: { sub: string }; email: string }
type AuthedRequest = Request & { claims?: AgentClaims };

const events: { id: number; title: string; owner: string; start: string; createdBy?: string }[] = [
  { id: 1, title: "Quarterly security review", owner: "u-alice", start: "2026-12-01T10:00:00Z" },
  { id: 2, title: "Customer onsite: Globex", owner: "u-alice", start: "2026-12-02T14:00:00Z" },
  { id: 3, title: "Pipeline review", owner: "u-bob", start: "2026-12-01T09:00:00Z" },
];

/** Gatekeeper: run before every route. `scope` = the permission this route needs. */
const requireScope = (scope: string) => async (req: AuthedRequest, res: Response, next: NextFunction) => {
  const fail = (status: number, error: string, description: string) => {
    // RFC 6750: tell the client in a standard header what went wrong.
    res.set("WWW-Authenticate", `Bearer error="${error}", error_description="${description}", scope="${scope}"`);
    res.status(status).json({ error, error_description: description });
  };
  const token = req.headers.authorization?.match(/^Bearer (.+)$/)?.[1];
  if (!token) return fail(401, "invalid_token", "Missing bearer token");

  // Check 1 — offline, fast: signature, issuer, audience, expiry, type.
  let claims: AgentClaims;
  try {
    ({ payload: claims } = (await jwtVerify(token, brokerKeys, {
      issuer: BROKER_URL, audience: API_URL, typ: "at+jwt", algorithms: ["ES256"], clockTolerance: 5,
    })) as { payload: AgentClaims });
  } catch (e) {
    return fail(401, "invalid_token", (e as Error).message);
  }

  // Check 2 — online: has it been revoked in the last 5 minutes?
  const r = await fetch(`${BROKER_URL}/introspect`, {
    method: "POST",
    headers: {
      "content-type": "application/x-www-form-urlencoded",
      authorization: "Basic " + Buffer.from(`${RESOURCE_CLIENT_ID}:${RESOURCE_CLIENT_SECRET}`).toString("base64"),
    },
    body: new URLSearchParams({ token }),
  });
  const { active } = (await r.json()) as { active: boolean };
  if (!active) return fail(401, "invalid_token", "Token has been revoked");

  // Check 3 — does it carry the permission THIS route needs?
  if (!claims.scope.split(" ").includes(scope)) return fail(403, "insufficient_scope", `Requires ${scope}`);

  req.claims = claims;
  next();
};

export function createResourceApp() {
  const app = express();
  app.use(express.json());

  app.get("/calendar/events", requireScope("calendar:read"), (req: AuthedRequest, res) => {
    const c = req.claims!;
    audit({ service: "api", action: "calendar.list", actor: c.act.sub, onBehalfOf: c.sub });
    // Data is filtered by the HUMAN (sub), not the agent: the agent sees only Alice's calendar.
    res.json({ actingFor: c.email, agent: c.act.sub, events: events.filter((e) => e.owner === c.sub) });
  });

  app.post("/calendar/events", requireScope("calendar:write"), (req: AuthedRequest, res) => {
    const c = req.claims!;
    const event = {
      id: events.length + 1,
      title: String(req.body?.title ?? "Untitled"),
      start: String(req.body?.start ?? new Date().toISOString()),
      owner: c.sub!,
      createdBy: `${c.act.sub} on behalf of ${c.email}`, // provenance for humans
    };
    events.push(event);
    audit({ service: "api", action: "calendar.create", actor: c.act.sub, onBehalfOf: c.sub, detail: { id: event.id } });
    res.status(201).json(event);
  });

  app.get("/", (_req, res) => res.json({ service: "Acme Calendar API", auth: "Bearer tokens from the broker only" }));
  return app;
}
