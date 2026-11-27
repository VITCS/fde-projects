// A MOCK enterprise Identity Provider (IdP) — a stand-in for Okta, Entra ID,
// Ping or Google Workspace. It speaks both OIDC and SAML, and it can tell the
// broker "this employee was deprovisioned" with a signed Security Event Token.
//
// In production you DELETE this folder and point IDP_URL at the real IdP.
import express from "express";
import { createHash, randomBytes, randomUUID, timingSafeEqual } from "node:crypto";
import { SignJWT } from "jose";
import {
  BROKER_URL, IDP_URL, OIDC_CLIENT_ID, SET_ACCOUNT_DISABLED, OIDC_CLIENT_SECRET, OIDC_REDIRECT_URI,
  SAML_ACS_URL, SAML_IDP_ENTITY_ID, SAML_SP_ENTITY_ID,
} from "../config.js";
import { audit } from "../shared/audit.js";
import { esc, page } from "../shared/html.js";
import { loadKey, privateKeyFor } from "../shared/keys.js";
import { buildSignedSamlResponse } from "./saml.js";
import { directory, findUser } from "./users.js";

// Registered OIDC clients. Real IdPs keep this in an admin console.
const clients = {
  [OIDC_CLIENT_ID]: { secret: OIDC_CLIENT_SECRET, redirectUris: [OIDC_REDIRECT_URI] },
};

interface PendingCode {
  userId: string; clientId: string; redirectUri: string;
  nonce: string; codeChallenge: string; expiresAt: number;
}
const codes = new Map<string, PendingCode>(); // one-time authorization codes

const safeEqual = (a: string, b: string) =>
  a.length === b.length && timingSafeEqual(Buffer.from(a), Buffer.from(b));

export function createIdpApp() {
  const app = express();
  app.use(express.urlencoded({ extended: false }));

  // ---------- OIDC discovery: "here is everything about me" ----------
  app.get("/.well-known/openid-configuration", (_req, res) => {
    res.json({
      issuer: IDP_URL,
      authorization_endpoint: `${IDP_URL}/authorize`,
      token_endpoint: `${IDP_URL}/token`,
      jwks_uri: `${IDP_URL}/jwks`,
      response_types_supported: ["code"],
      code_challenge_methods_supported: ["S256"],
      id_token_signing_alg_values_supported: ["RS256"],
      token_endpoint_auth_methods_supported: ["client_secret_basic", "client_secret_post"],
    });
  });

  // Public keys only. Anyone may download these to CHECK signatures.
  app.get("/jwks", (_req, res) => res.json({ keys: [loadKey("idp").publicJwk] }));

  // ---------- Step 1 of login: show the "who are you?" screen ----------
  app.get("/authorize", (req, res) => {
    const q = req.query as Record<string, string>;
    const client = clients[q.client_id];
    // Never redirect to a URL we don't know: that's how tokens get stolen.
    if (!client || !client.redirectUris.includes(q.redirect_uri)) {
      return res.status(400).send("Unknown client_id or redirect_uri");
    }
    if (q.response_type !== "code" || q.code_challenge_method !== "S256" || !q.code_challenge) {
      return res.status(400).send("Only response_type=code with PKCE S256 is allowed");
    }
    const hidden = ["client_id", "redirect_uri", "state", "nonce", "code_challenge"]
      .map((k) => `<input type="hidden" name="${k}" value="${esc(q[k] ?? "")}">`).join("");
    res.send(loginPage("OIDC", "/authorize/login", hidden));
  });

  // ---------- Step 2: user picked → hand back a one-time code ----------
  app.post("/authorize/login", (req, res) => {
    const b = req.body as Record<string, string>;
    const user = findUser(b.userId);
    if (!user?.active) return res.status(403).send(page("Blocked", "<h1>Account disabled</h1>", "#b91c1c"));
    const client = clients[b.client_id];
    if (!client || !client.redirectUris.includes(b.redirect_uri)) return res.status(400).send("Bad client");

    const code = randomBytes(32).toString("base64url");
    codes.set(code, {
      userId: user.id, clientId: b.client_id, redirectUri: b.redirect_uri,
      nonce: b.nonce, codeChallenge: b.code_challenge, expiresAt: Date.now() + 60_000,
    });
    audit({ service: "idp", action: "oidc.login", actor: user.id });
    const back = new URL(b.redirect_uri);
    back.searchParams.set("code", code);
    back.searchParams.set("state", b.state);
    res.redirect(back.toString());
  });

  // ---------- Step 3: the broker trades the code for an ID token ----------
  app.post("/token", async (req, res) => {
    const b = req.body as Record<string, string>;
    // Client authentication: HTTP Basic header, or id/secret in the form body.
    let [id, secret] = [b.client_id, b.client_secret];
    const basic = req.headers.authorization?.match(/^Basic (.+)$/);
    if (basic) [id, secret] = Buffer.from(basic[1], "base64").toString().split(":");
    const client = clients[id];
    if (!client || !secret || !safeEqual(secret, client.secret)) {
      return res.status(401).json({ error: "invalid_client" });
    }

    const pending = codes.get(b.code);
    codes.delete(b.code); // single use, even if the checks below fail
    if (!pending || pending.expiresAt < Date.now() || pending.clientId !== id || pending.redirectUri !== b.redirect_uri) {
      return res.status(400).json({ error: "invalid_grant" });
    }
    // PKCE: hash(verifier) must equal the challenge we saw in step 1.
    const hashed = createHash("sha256").update(b.code_verifier ?? "").digest("base64url");
    if (hashed !== pending.codeChallenge) return res.status(400).json({ error: "invalid_grant", error_description: "PKCE failed" });

    const user = findUser(pending.userId)!;
    const key = loadKey("idp");
    const idToken = await new SignJWT({
      email: user.email, name: user.name, groups: user.groups, nonce: pending.nonce,
    })
      .setProtectedHeader({ alg: "RS256", kid: key.kid })
      .setIssuer(IDP_URL).setAudience(id).setSubject(user.id)
      .setIssuedAt().setExpirationTime("5m")
      .sign(await privateKeyFor("idp"));
    res.json({ token_type: "Bearer", id_token: idToken, access_token: randomUUID(), expires_in: 300 });
  });

  // ---------- SAML: same idea, older XML format ----------
  app.get("/saml/login", (req, res) => {
    const relay = `<input type="hidden" name="RelayState" value="${esc(req.query.RelayState ?? "")}">`;
    res.send(loginPage("SAML", "/saml/login", relay));
  });

  app.post("/saml/login", (req, res) => {
    const user = findUser(req.body.userId);
    if (!user?.active) return res.status(403).send(page("Blocked", "<h1>Account disabled</h1>", "#b91c1c"));
    const xml = buildSignedSamlResponse({
      user, issuer: SAML_IDP_ENTITY_ID, audience: SAML_SP_ENTITY_ID,
      acsUrl: SAML_ACS_URL, privatePem: loadKey("idp").privatePem,
    });
    audit({ service: "idp", action: "saml.login", actor: user.id });
    // The browser carries the assertion to the broker with an auto-submitting form.
    res.send(page("Signing you in…", `
      <form id="f" method="post" action="${esc(SAML_ACS_URL)}">
        <input type="hidden" name="SAMLResponse" value="${Buffer.from(xml).toString("base64")}">
        <input type="hidden" name="RelayState" value="${esc(req.body.RelayState ?? "")}">
        <noscript><button>Continue</button></noscript>
      </form><script>document.getElementById('f').submit()</script>`));
  });

  // ---------- Admin console: deprovision = automatic revocation trigger ----------
  app.get("/", (_req, res) => {
    const rows = directory.map((u) => `<tr><td>${esc(u.name)}<br><small>${esc(u.email)}</small></td>
      <td>${u.groups.map((g) => `<span class="pill">${esc(g)}</span>`).join("")}</td>
      <td>${u.active ? '<span class="pill ok">active</span>' : '<span class="pill bad">disabled</span>'}</td>
      <td><form method="post" action="/admin/users/${u.id}/${u.active ? "deprovision" : "reactivate"}">
        <button class="${u.active ? "danger" : "ghost"}">${u.active ? "Deprovision" : "Reactivate"}</button></form></td></tr>`).join("");
    res.send(page("Acme IdP admin", `<h1>🏢 Acme Corp Identity Provider</h1>
      <p>This mock plays the role of Okta / Entra ID. Deprovisioning a user sends a signed
      <b>account-disabled</b> security event to the broker, which instantly revokes every agent token for that person.</p>
      <div class="card"><table><tr><th>User</th><th>Groups</th><th>Status</th><th></th></tr>${rows}</table></div>`, "#0f766e"));
  });

  app.post("/admin/users/:id/:action", async (req, res) => {
    const user = findUser(req.params.id);
    if (!user) return res.status(404).send("No such user");
    user.active = req.params.action === "reactivate";
    audit({ service: "idp", action: `user.${req.params.action}`, actor: "it-admin", detail: { user: user.id } });
    if (!user.active) await sendAccountDisabledEvent(user.id, user.email);
    res.redirect("/");
  });

  return app;
}

/** Push a signed Security Event Token (RFC 8417 + RFC 8935) to the broker. */
async function sendAccountDisabledEvent(userId: string, email: string) {
  const key = loadKey("idp");
  const set = await new SignJWT({
    events: { [SET_ACCOUNT_DISABLED]: { subject: { format: "iss_sub", iss: IDP_URL, sub: userId, email } } },
  })
    .setProtectedHeader({ alg: "RS256", kid: key.kid, typ: "secevent+jwt" })
    .setIssuer(IDP_URL).setAudience(BROKER_URL).setIssuedAt().setJti(randomUUID())
    .sign(await privateKeyFor("idp"));
  try {
    const r = await fetch(`${BROKER_URL}/events`, {
      method: "POST", headers: { "content-type": "application/secevent+jwt" }, body: set,
    });
    audit({ service: "idp", action: "security_event.sent", actor: "idp", detail: { userId, status: r.status } });
  } catch (err) {
    audit({ service: "idp", action: "security_event.failed", actor: "idp", detail: { userId, err: String(err) } });
  }
}

function loginPage(protocol: string, action: string, hiddenInputs: string) {
  const buttons = directory.map((u) => `<form method="post" action="${action}">${hiddenInputs}
      <input type="hidden" name="userId" value="${u.id}">
      <button ${u.active ? "" : "disabled"} style="margin:.25rem 0;width:100%;text-align:left">
        Sign in as <b>${esc(u.name)}</b> &lt;${esc(u.email)}&gt; ${u.active ? "" : "(disabled)"}</button></form>`).join("");
  return page("Acme SSO", `<h1>🏢 Acme Corp Single Sign-On</h1>
    <p>Protocol: <span class="pill">${protocol}</span> — a real IdP would ask for a password + MFA here.
    This mock lets you pick an employee.</p><div class="card">${buttons}</div>`, "#0f766e");
}
