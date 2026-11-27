// An append-only audit trail. Security reviewers always ask:
// "Can you prove which agent did what, for whom, and when?" — this is the answer.
export interface AuditEvent {
  at: string; // ISO timestamp
  service: "idp" | "broker" | "api";
  action: string; // e.g. "token.issued", "grant.revoked"
  actor: string; // who did it (a user id or an agent id)
  onBehalfOf?: string; // the human the agent was acting for
  detail?: Record<string, unknown>;
}

const events: AuditEvent[] = [];

export function audit(e: Omit<AuditEvent, "at">) {
  const event = { at: new Date().toISOString(), ...e };
  events.push(event);
  if (events.length > 500) events.shift(); // keep memory bounded in the demo
  // One JSON object per line: the format log tools (Splunk, Datadog…) ingest.
  console.log(JSON.stringify(event));
}

export const recentAudit = (n = 25) => events.slice(-n).reverse();
