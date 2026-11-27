// The human-facing pages: sign in, approve an agent (consent), watch & revoke.
import { Router } from "express";
import { IDP_URL } from "../config.js";
import { audit, recentAudit } from "../shared/audit.js";
import { esc, page } from "../shared/html.js";
import { createGrant, grantsForUser, isGrantActive } from "./grants.js";
import { AGENTS, SCOPES, delegableScopes, isAgentId, userHasScope } from "./policy.js";
import { revokeGrant, revokeToken } from "./revocation.js";
import { currentSession, endSession } from "./session.js";
import { grants, issuedTokens, type Session } from "./store.js";

export const dashboard = Router();

const secondsLeft = (ms: number) => Math.max(0, Math.round((ms - Date.now()) / 1000));
const fmt = (s: number) => (s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m` : `${Math.floor(s / 60)}m ${s % 60}s`);

dashboard.get("/", (req, res) => {
  const s = currentSession(req);
  if (!s) {
    return res.send(page("Agent Delegation Broker", `
      <h1>🔐 Agent Delegation Broker</h1>
      <p>Sign in with your company account, then let an AI agent act for you —
      with tokens that live <b>5 minutes</b>, carry <b>only the scopes you approve</b>,
      and die the moment anything looks wrong.</p>
      <div class="card">
        <a class="btn" href="/login/oidc">Sign in with Acme SSO (OIDC)</a>
        <a class="btn" href="/login/saml" style="background:#0f766e">Sign in with Acme SSO (SAML)</a>
      </div>
      <p><small>IT admin console (mock IdP): <a href="${IDP_URL}">${IDP_URL}</a></small></p>`));
  }
  res.send(page("Agent Delegation Broker", `
    <h1>🔐 Agent Delegation Broker</h1>
    <div class="card">Signed in as <b>${esc(s.name)}</b> (${esc(s.email)}) via <span class="pill">${s.via.toUpperCase()}</span>
      ${s.groups.map((g) => `<span class="pill">${esc(g)}</span>`).join("")}
      <form method="post" action="/logout" style="float:right"><button class="ghost">Sign out</button></form></div>
    ${consentCard(s)}
    <div id="live">${liveSection(s)}</div>
    <script>
      // Refresh the live section every 3s so you can watch tokens tick down.
      setInterval(async () => {
        const html = await (await fetch(location.href)).text();
        const fresh = new DOMParser().parseFromString(html, "text/html").getElementById("live");
        if (fresh) document.getElementById("live").innerHTML = fresh.innerHTML;
      }, 3000);
    </script>`));
});

function consentCard(s: Session) {
  return Object.entries(AGENTS).map(([agentId, agent]) => {
    const allowed = delegableScopes(s.groups, agentId as keyof typeof AGENTS);
    const boxes = agent.allowedScopes.map((scope) => {
      const ok = userHasScope(s.groups, scope);
      return `<label style="display:block;margin:.3rem 0;${ok ? "" : "opacity:.5"}">
        <input type="checkbox" name="scopes" value="${scope}" ${ok ? "checked" : "disabled"}>
        <code>${scope}</code> — ${esc(SCOPES[scope].description)}
        ${ok ? "" : `<small>(you lack group <code>${SCOPES[scope].requiresGroup}</code>)</small>`}</label>`;
    }).join("");
    return `<div class="card"><h2 style="margin-top:0">Delegate to ${esc(agent.name)}</h2>
      ${allowed.length ? `<form method="post" action="/delegate"><input type="hidden" name="agentId" value="${agentId}">
        ${boxes}
        <p>For how long? <select name="ttl"><option value="900">15 minutes</option><option value="3600" selected>1 hour</option>
        <option value="28800">8 hours (max)</option></select></p>
        <button>Approve delegation</button></form>` : "<p>You have no scopes this agent could use.</p>"}</div>`;
  }).join("");
}

function liveSection(s: Session) {
  const rows = grantsForUser(s.userId).map((g) => {
    const active = isGrantActive(g);
    const tokens = [...issuedTokens.values()].filter((t) => t.grantId === g.id).sort((a, b) => b.issuedAt - a.issuedAt);
    const tokenRows = tokens.map((t) => {
      const left = secondsLeft(t.expiresAt);
      const status = t.revokedAt ? `<span class="pill bad">revoked</span>` : left === 0 ? `<span class="pill">expired</span>` : `<span class="pill ok">live · ${fmt(left)}</span>`;
      return `<tr><td><code>${t.jti.slice(0, 8)}…</code></td><td>${t.scope}</td><td>${status}</td>
        <td>${!t.revokedAt && left > 0 ? `<form method="post" action="/tokens/${t.jti}/revoke"><button class="danger">Revoke token</button></form>` : esc(t.revokedReason ?? "")}</td></tr>`;
    }).join("");
    return `<div class="card">
      <b>${esc(AGENTS[g.agentId].name)}</b> <code>${g.id}</code>
      ${active ? `<span class="pill ok">active · ${fmt(secondsLeft(g.expiresAt))} left</span>` : `<span class="pill bad">${g.revokedAt ? "revoked" : "expired"}</span>`}
      <div>${g.scopes.map((x) => `<span class="pill">${x}</span>`).join("")}</div>
      ${g.revokedReason ? `<p><small>Reason: ${esc(g.revokedReason)}</small></p>` : ""}
      ${active ? `<form method="post" action="/grants/${g.id}/revoke"><button class="danger">Revoke grant + all its tokens</button></form>` : ""}
      ${tokens.length ? `<table><tr><th>Token (jti)</th><th>Scope</th><th>Status</th><th></th></tr>${tokenRows}</table>` : "<p><small>No tokens minted yet. Run the agent!</small></p>"}
    </div>`;
  }).join("");
  const log = recentAudit(15).map((e) => `<tr><td><small>${e.at.slice(11, 19)}</small></td><td><code>${e.action}</code></td>
    <td>${esc(e.actor)}${e.onBehalfOf ? ` <small>for ${esc(e.onBehalfOf)}</small>` : ""}</td></tr>`).join("");
  return `<h2>Your delegations</h2>${rows || "<p>None yet.</p>"}
    <h2>Audit log</h2><div class="card"><table>${log}</table></div>`;
}

dashboard.post("/delegate", (req, res) => {
  const s = currentSession(req);
  if (!s) return res.redirect("/");
  const { agentId, ttl } = req.body as { agentId: string; ttl: string };
  const scopes = ([] as string[]).concat(req.body.scopes ?? []);
  if (!isAgentId(agentId)) return res.status(400).send("Unknown agent");
  try {
    const { grant, handle } = createGrant(s, agentId, scopes, Number(ttl));
    res.send(page("Grant created", `<h1>✅ Delegation approved</h1>
      <div class="card"><p>${esc(AGENTS[agentId].name)} may now use <b>${grant.scopes.join(", ")}</b> for you.</p>
      <p>Give this <b>one-time-visible</b> grant handle to the agent. It is useless without the agent's private key,
      and you can revoke it any time.</p>
      <pre>npm run agent -- ${handle}</pre>
      <a class="btn" href="/">Back to dashboard</a></div>`));
  } catch (e) {
    res.status(400).send((e as Error).message);
  }
});

dashboard.post("/grants/:id/revoke", (req, res) => {
  const s = currentSession(req);
  const g = grants.get(req.params.id);
  if (!s || !g || g.userId !== s.userId) return res.status(404).send("Not found"); // only YOUR grants
  revokeGrant(g.id, "revoked by user", s.userId);
  res.redirect("/");
});

dashboard.post("/tokens/:jti/revoke", (req, res) => {
  const s = currentSession(req);
  const t = issuedTokens.get(req.params.jti);
  if (!s || !t || t.userId !== s.userId) return res.status(404).send("Not found");
  revokeToken(t.jti, "revoked by user", s.userId);
  res.redirect("/");
});

dashboard.post("/logout", (req, res) => {
  const s = currentSession(req);
  if (s) audit({ service: "broker", action: "logout", actor: s.userId });
  // Design choice: signing out of the dashboard does NOT revoke agent grants.
  // The agent keeps working on the task you gave it; revoke explicitly if you want.
  endSession(req, res);
  res.redirect("/");
});
