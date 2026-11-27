// One place for every setting. Every other file imports from here,
// so changing a URL or a lifetime never means hunting through the code.
import { existsSync } from "node:fs";
import path from "node:path";

// Load .env (built into Node >= 20.12, no "dotenv" package needed).
if (existsSync(".env")) process.loadEnvFile(".env");

const env = (name: string, fallback: string) => process.env[name] ?? fallback;

export const IDP_URL = env("IDP_URL", "http://localhost:4000");
export const BROKER_URL = env("BROKER_URL", "http://localhost:4001");
export const API_URL = env("API_URL", "http://localhost:4002");

export const port = (url: string) => Number(new URL(url).port);

// The broker is an OIDC "client" (relying party) of the enterprise IdP.
export const OIDC_CLIENT_ID = env("OIDC_CLIENT_ID", "delegation-broker");
export const OIDC_CLIENT_SECRET = env("OIDC_CLIENT_SECRET", "dev-only-secret");
export const OIDC_REDIRECT_URI = `${BROKER_URL}/callback/oidc`;

// SAML names things by "entity ID" instead of client ID.
export const SAML_IDP_ENTITY_ID = `${IDP_URL}/saml`;
export const SAML_IDP_SSO_URL = `${IDP_URL}/saml/login`;
export const SAML_SP_ENTITY_ID = `${BROKER_URL}/saml`;
export const SAML_ACS_URL = `${BROKER_URL}/saml/acs`;

// The Calendar API authenticates to the broker's /introspect with this.
export const RESOURCE_CLIENT_ID = "calendar-api";
export const RESOURCE_CLIENT_SECRET = env("RESOURCE_CLIENT_SECRET", "dev-only-secret");

// ---- The security heart of the project ----------------------------------
/** Agent access tokens live for exactly 5 minutes. */
export const ACCESS_TOKEN_TTL_SECONDS = 5 * 60;
/** A delegation grant (the user's permission slip) lasts at most 8 hours. */
export const MAX_GRANT_TTL_SECONDS = 8 * 60 * 60;
/** Agent login proofs (client assertions) must be younger than 60 seconds. */
export const MAX_ASSERTION_AGE_SECONDS = 60;
/** Asking for a scope you were never granted kills the whole grant. */
export const REVOKE_GRANT_ON_ESCALATION = true;

/** Security Event Token type the IdP sends when an employee is disabled. */
export const SET_ACCOUNT_DISABLED =
  "https://schemas.openid.net/secevent/risc/event-type/account-disabled";

export const KEYS_DIR = path.resolve(env("KEYS_DIR", ".keys"));
