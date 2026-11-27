// WHO may let WHICH agent do WHAT. This file is what a security reviewer reads first.
import { loadKey } from "../shared/keys.js";
import { API_URL } from "../config.js";

/** Every permission ("scope") the Calendar API understands. */
export const SCOPES: Record<string, { description: string; requiresGroup?: string }> = {
  "calendar:read": { description: "See your calendar events" },
  "calendar:write": { description: "Create calendar events for you", requiresGroup: "calendar-power-users" },
  "mail:send": { description: "Send email as you", requiresGroup: "exec-assistants" },
};

/** Registered non-human identities (AI agents). Each has its own public key. */
export const AGENTS = {
  "calendar-assistant": {
    name: "Calendar Assistant 🤖",
    // The most this agent may EVER ask for, no matter who delegates to it.
    allowedScopes: ["calendar:read", "calendar:write"],
    // Which APIs ("audiences") its tokens may be used at.
    allowedAudiences: [API_URL],
    publicJwk: () => loadKey("agent-calendar-assistant").publicJwk,
  },
} as const;

export type AgentId = keyof typeof AGENTS;
export const isAgentId = (id: unknown): id is AgentId =>
  typeof id === "string" && Object.hasOwn(AGENTS, id);

/** Can this user hold this scope themselves? */
export function userHasScope(groups: string[], scope: string) {
  const def = SCOPES[scope];
  return !!def && (!def.requiresGroup || groups.includes(def.requiresGroup));
}

/**
 * The golden rule of delegation: an agent gets the INTERSECTION of
 *   (what the agent is allowed) ∩ (what the human is allowed).
 * A robot can never hold more power than the person who sent it.
 */
export function delegableScopes(groups: string[], agentId: AgentId): string[] {
  return AGENTS[agentId].allowedScopes.filter((s) => userHasScope(groups, s));
}
