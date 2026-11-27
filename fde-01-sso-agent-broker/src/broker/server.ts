// Wiring the broker together: pages, login routes, and the OAuth endpoints.
import express from "express";
import cookieParser from "cookie-parser";
import { timingSafeEqual } from "node:crypto";
import { jwtVerify, importJWK } from "jose";
import { BROKER_URL, RESOURCE_CLIENT_ID, RESOURCE_CLIENT_SECRET } from "../config.js";
import { audit } from "../shared/audit.js";
import { loadKey } from "../shared/keys.js";
import { dashboard } from "./dashboard.js";
import { oidcLogin } from "./oidc-login.js";
import { isTokenActive } from "./revocation.js";
import { samlLogin } from "./saml-login.js";
import { securityEvents } from "./security-events.js";
import { brokerJwks } from "./token-service.js";
import { GRANT_TYPE_TOKEN_EXCHANGE, OAuthError, exchangeToken } from "./token-exchange.js";

export function createBrokerApp() {
  const app = express();
  app.use(cookieParser());
  app.use(securityEvents); // needs the raw body, so it goes before urlencoded
  app.use(express.urlencoded({ extended: false }));

  app.use(dashboard);
  app.use(oidcLogin);
  app.use(samlLogin);

  // Public discovery: how clients & APIs learn to talk to us (RFC 8414).
  app.get("/.well-known/oauth-authorization-server", (_req, res) => {
    res.json({
      issuer: BROKER_URL,
      token_endpoint: `${BROKER_URL}/token`,
      introspection_endpoint: `${BROKER_URL}/introspect`,
      jwks_uri: `${BROKER_URL}/.well-known/jwks.json`,
      grant_types_supported: [GRANT_TYPE_TOKEN_EXCHANGE],
      token_endpoint_auth_methods_supported: ["private_key_jwt"],
    });
  });
  app.get("/.well-known/jwks.json", (_req, res) => res.json(brokerJwks()));

  // RFC 8693 Token Exchange — agents come here every few minutes.
  app.post("/token", async (req, res) => {
    res.set("Cache-Control", "no-store"); // tokens must never be cached
    try {
      res.json(await exchangeToken(req.body));
    } catch (e) {
      if (e instanceof OAuthError) {
        audit({ service: "broker", action: "token.denied", actor: "agent", detail: { error: e.code, description: e.description } });
        return res.status(e.status).json({ error: e.code, error_description: e.description });
      }
      throw e;
    }
  });

  // RFC 7662 Introspection — APIs ask "is this token still alive?"
  app.post("/introspect", async (req, res) => {
    const basic = req.headers.authorization?.match(/^Basic (.+)$/);
    const [id, secret] = basic ? Buffer.from(basic[1], "base64").toString().split(":") : [];
    const expected = Buffer.from(RESOURCE_CLIENT_SECRET);
    if (id !== RESOURCE_CLIENT_ID || !secret || secret.length !== expected.length || !timingSafeEqual(Buffer.from(secret), expected)) {
      return res.status(401).json({ error: "invalid_client" });
    }
    try {
      const key = await importJWK(loadKey("broker").publicJwk, "ES256");
      const { payload } = await jwtVerify(String(req.body.token), key, { issuer: BROKER_URL, typ: "at+jwt" });
      if (!payload.jti || !isTokenActive(payload.jti)) return res.json({ active: false });
      res.json({ active: true, ...payload });
    } catch {
      res.json({ active: false }); // never explain WHY to the caller
    }
  });

  return app;
}
