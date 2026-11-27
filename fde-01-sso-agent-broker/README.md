# FDE Project 1: Enterprise SSO & Agent Delegation Broker

An **OIDC/SAML bridge** that lets an employee sign in with company SSO and then
delegate narrow powers to an AI agent. The agent gets **5-minute, strictly scoped
JWTs** and loses them **automatically** when something goes wrong.

> **What it proves:** you can pass an enterprise security review and you know how to manage non-human identities.

```
 ┌──────────────┐  OIDC / SAML   ┌────────────────────┐  5-min JWT   ┌──────────────┐
 │  Mock IdP    │ ─────────────▶ │  Delegation Broker │ ───────────▶ │ Calendar API │
 │  :4000       │  login + SET   │  :4001             │  (agent)     │ :4002        │
 │ (Okta/Entra) │ ─ deprovision ▶│ consent · exchange │ ◀─introspect─│              │
 └──────────────┘                │ revoke · audit     │              └──────────────┘
                                 └─────────▲──────────┘
                                           │ RFC 8693 token exchange
                                           │ (grant handle + private_key_jwt)
                                    ┌──────┴───────┐
                                    │  AI agent    │
                                    │  (CLI)       │
                                    └──────────────┘
```

## Quick start

Requires **Node.js 20.12 or newer**.

```bash
npm install
npm run setup      # creates .env + signing keys in .keys/
npm run dev        # starts IdP :4000, broker :4001, API :4002
```

1. Open http://localhost:4001 and **Sign in with Acme SSO** (OIDC or SAML). Pick Alice.
2. Approve the delegation to **Calendar Assistant**. Copy the `npm run agent -- dgr_…` line.
3. In a second terminal, paste it and run it. The agent reads and writes Alice's calendar.
4. Try breaking things:
   - `npm run agent -- dgr_… --watch`, then click **Revoke token** or **Revoke grant** in the dashboard.
   - `npm run agent -- dgr_… --escalate`: the agent asks for `mail:send` and the tripwire kills the grant.
   - Open http://localhost:4000 and **Deprovision** Alice. The IdP sends a signed security event and every token dies.

```bash
npm test           # 8 end-to-end security tests
npm run typecheck
```

## What's inside

| Path | What it does |
| --- | --- |
| `src/config.ts` | All settings, including `ACCESS_TOKEN_TTL_SECONDS = 300` |
| `src/shared/keys.ts` | Generates and loads the RS256/ES256 key pairs |
| `src/idp/*` | Mock enterprise IdP: OIDC (code + PKCE), SAML, and an admin console that sends RISC events |
| `src/broker/oidc-login.ts` | OIDC relying party: state, nonce, PKCE, ID-token checks |
| `src/broker/saml-login.ts` | SAML ACS with signature-wrapping defences and replay cache |
| `src/broker/policy.ts` | Scope catalogue, agent registry, delegation = agent ∩ user |
| `src/broker/grants.ts` | Delegation grants (handles stored as hashes) |
| `src/broker/token-exchange.ts` | RFC 8693 exchange with a private_key_jwt agent login |
| `src/broker/token-service.ts` | Mints RFC 9068 `at+jwt` access tokens with `act` claim |
| `src/broker/revocation.ts` | Revoke a token, a grant, or everything for a user |
| `src/broker/security-events.ts` | Receives signed SETs (RFC 8417/8935) from the IdP |
| `src/resource/server.ts` | Calendar API: offline JWT check + introspection + scope check |
| `src/agent/agent.ts` | The demo AI agent |
| `test/e2e.test.ts` | Full-flow security tests |

## Going to production

- Delete `src/idp/` and set `IDP_URL` to your Okta, Entra ID or Auth0 tenant. Register the broker as an OIDC web app with redirect URI `${BROKER_URL}/callback/oidc`.
- Move `store.ts` Maps to Redis or Postgres. Move keys to a KMS or HSM and rotate them (that's what `kid` is for).
- Serve everything over HTTPS and set `NODE_ENV=production` (this turns on secure cookies).
- Subscribe to your IdP's Shared Signals (SSF/CAEP/RISC) stream instead of the mock push.

Part of the **FDE Academy** series.
