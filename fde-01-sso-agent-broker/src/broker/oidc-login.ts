// "Sign in with Acme SSO" via OpenID Connect, Authorization Code + PKCE.
// The broker is the Relying Party (RP); the IdP is the OpenID Provider (OP).
import { Router } from "express";
import { createHash, randomBytes } from "node:crypto";
import { createRemoteJWKSet, jwtVerify } from "jose";
import { IDP_URL, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, OIDC_REDIRECT_URI } from "../config.js";
import { audit } from "../shared/audit.js";
import { startSession } from "./session.js";

interface Discovery { authorization_endpoint: string; token_endpoint: string; jwks_uri: string; issuer: string }

let discovery: Discovery | undefined;
let idpKeys: ReturnType<typeof createRemoteJWKSet> | undefined;

/** Read the IdP's /.well-known/openid-configuration once and remember it. */
async function getDiscovery() {
  if (!discovery) {
    const r = await fetch(`${IDP_URL}/.well-known/openid-configuration`);
    if (!r.ok) throw new Error(`IdP discovery failed: ${r.status}`);
    discovery = (await r.json()) as Discovery;
    if (discovery.issuer !== IDP_URL) throw new Error("Issuer mismatch in discovery document");
    idpKeys = createRemoteJWKSet(new URL(discovery.jwks_uri)); // fetches + caches keys
  }
  return { d: discovery, keys: idpKeys! };
}

const random = () => randomBytes(32).toString("base64url");
// Login attempts in flight, keyed by `state`. Each lives 5 minutes.
const pending = new Map<string, { verifier: string; nonce: string; expiresAt: number }>();

export const oidcLogin = Router();

oidcLogin.get("/login/oidc", async (_req, res) => {
  const { d } = await getDiscovery();
  const state = random(); // anti-CSRF: ties the callback to THIS browser
  const nonce = random(); // anti-replay: ties the ID token to THIS login
  const verifier = random(); // PKCE secret, never leaves the broker
  const challenge = createHash("sha256").update(verifier).digest("base64url");
  pending.set(state, { verifier, nonce, expiresAt: Date.now() + 5 * 60_000 });
  res.cookie("oidc_state", state, { httpOnly: true, sameSite: "lax", maxAge: 5 * 60_000 });

  const url = new URL(d.authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: OIDC_CLIENT_ID,
    redirect_uri: OIDC_REDIRECT_URI,
    scope: "openid email profile",
    state, nonce,
    code_challenge: challenge,
    code_challenge_method: "S256",
  }).toString();
  res.redirect(url.toString());
});

oidcLogin.get("/callback/oidc", async (req, res) => {
  const { code, state } = req.query as Record<string, string>;
  const flow = pending.get(state);
  pending.delete(state);
  if (!flow || flow.expiresAt < Date.now() || req.cookies.oidc_state !== state) {
    return res.status(400).send("Invalid or expired login state. Start again.");
  }
  res.clearCookie("oidc_state");

  const { d, keys } = await getDiscovery();
  // Back-channel (server-to-server): trade the code for tokens.
  const tokenRes = await fetch(d.token_endpoint, {
    method: "POST",
    headers: {
      "content-type": "application/x-www-form-urlencoded",
      authorization: "Basic " + Buffer.from(`${OIDC_CLIENT_ID}:${OIDC_CLIENT_SECRET}`).toString("base64"),
    },
    body: new URLSearchParams({
      grant_type: "authorization_code", code, redirect_uri: OIDC_REDIRECT_URI, code_verifier: flow.verifier,
    }),
  });
  if (!tokenRes.ok) return res.status(401).send(`Token exchange failed: ${await tokenRes.text()}`);
  const { id_token } = (await tokenRes.json()) as { id_token: string };

  // Never trust an ID token you haven't verified: signature, issuer, audience, expiry, nonce.
  const { payload } = await jwtVerify(id_token, keys, {
    issuer: d.issuer, audience: OIDC_CLIENT_ID, algorithms: ["RS256"],
  });
  if (payload.nonce !== flow.nonce) return res.status(401).send("Nonce mismatch");

  startSession(res, {
    userId: payload.sub!,
    email: String(payload.email),
    name: String(payload.name),
    groups: (payload.groups as string[]) ?? [],
    via: "oidc",
  });
  audit({ service: "broker", action: "login.oidc", actor: payload.sub! });
  res.redirect("/");
});
