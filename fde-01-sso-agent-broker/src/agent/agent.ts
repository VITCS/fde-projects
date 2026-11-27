// A demo AI agent (a "non-human identity"). Usage:
//   npm run agent -- <grant-handle>              one run: read, then try to write
//   npm run agent -- <grant-handle> --watch      keep working every 15s (try revoking!)
//   npm run agent -- <grant-handle> --escalate   misbehave: ask for mail:send
import { randomUUID } from "node:crypto";
import { SignJWT, decodeJwt } from "jose";
import { API_URL, BROKER_URL } from "../config.js";
import { loadKey, privateKeyFor } from "../shared/keys.js";

const AGENT_ID = "calendar-assistant";
const [handle, ...flags] = process.argv.slice(2);
if (!handle?.startsWith("dgr_")) {
  console.error("Usage: npm run agent -- <grant-handle>   (copy it from the broker after approving)");
  process.exit(1);
}

/** Step A: prove "I am calendar-assistant" by signing a 60-second JWT with my private key. */
async function clientAssertion() {
  return new SignJWT({})
    .setProtectedHeader({ alg: "ES256", kid: loadKey("agent-calendar-assistant").kid })
    .setIssuer(AGENT_ID)
    .setSubject(AGENT_ID)
    .setAudience(`${BROKER_URL}/token`)
    .setIssuedAt()
    .setExpirationTime("60s")
    .setJti(randomUUID()) // unique, so the broker can block replays
    .sign(await privateKeyFor("agent-calendar-assistant"));
}

/** Step B: trade (grant handle + proof) for a 5-minute token with just `scope`. */
async function getToken(scope: string): Promise<string | null> {
  const r = await fetch(`${BROKER_URL}/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "urn:ietf:params:oauth:grant-type:token-exchange",
      subject_token: handle,
      subject_token_type: "urn:acme:params:oauth:token-type:delegation-grant",
      actor_token: await clientAssertion(),
      actor_token_type: "urn:ietf:params:oauth:token-type:jwt",
      audience: API_URL,
      scope,
    }),
  });
  const body = (await r.json()) as Record<string, string>;
  if (!r.ok) {
    console.log(`  ✖ broker said ${r.status} ${body.error}: ${body.error_description}`);
    return null;
  }
  const c = decodeJwt(body.access_token); // decoding ≠ verifying; we just peek
  console.log(`  ✔ got token jti=${String(c.jti).slice(0, 8)}… scope="${c.scope}" for ${c.sub} (expires in ${body.expires_in}s)`);
  return body.access_token;
}

/** Step C: call the API like any OAuth client. */
async function callApi(token: string, method: "GET" | "POST") {
  const r = await fetch(`${API_URL}/calendar/events`, {
    method,
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: method === "POST" ? JSON.stringify({ title: "Prep notes (booked by agent)", start: "2026-12-03T09:00:00Z" }) : undefined,
  });
  const text = await r.text();
  console.log(`  → ${method} /calendar/events: ${r.status} ${text.slice(0, 160)}`);
}

async function runOnce() {
  console.log(`\n[${new Date().toLocaleTimeString()}] 🤖 ${AGENT_ID} starting a task`);
  const read = await getToken("calendar:read"); // ask for the LEAST we need
  if (read) {
    await callApi(read, "GET");
    await callApi(read, "POST"); // wrong scope on purpose → expect 403
  }
  const write = await getToken("calendar:write"); // only if the user granted it
  if (write) await callApi(write, "POST");
}

if (flags.includes("--escalate")) {
  console.log("😈 Asking for mail:send, which the user never granted…");
  await getToken("mail:send");
  console.log("Now try a normal request — the grant should be dead:");
  await getToken("calendar:read");
} else if (flags.includes("--watch")) {
  await runOnce();
  setInterval(runOnce, 15_000);
} else {
  await runOnce();
}
