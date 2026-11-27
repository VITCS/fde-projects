// Shared types and helpers for tools.
import type { Approvals } from "../approval.ts";
import { ApprovalError } from "../approval.ts";
import type { Config, Principal } from "../config.ts";
import { ErpGateway, NotFound } from "../erp.ts";
import { BapiError, ErpBusy, ErpUnavailable, SoapFault } from "../soap/client.ts";
import type { Store } from "../store.ts";

export interface ToolContext {
  erp: ErpGateway;
  store: Store;
  approvals: Approvals;
  config: Config;
  principal: Principal;
  clientName?: string;
  /** Modern client that declared elicitation support: we may ask the USER directly. */
  canElicit: boolean;
  inputResponses?: Record<string, any>;
  requestState?: string;
  progress(progress: number, total: number, message: string): void;
  signal: AbortSignal;
}

export type ToolResult =
  | { resultType: "complete"; content: { type: "text"; text: string }[]; structuredContent?: unknown; isError?: boolean }
  | { resultType: "input_required"; inputRequests?: Record<string, unknown>; requestState?: string };

export interface ToolDef {
  name: string;
  title: string;
  description: string;
  inputSchema: Record<string, unknown> & { type: "object" };
  outputSchema?: Record<string, unknown>;
  annotations: { title: string; readOnlyHint?: boolean; destructiveHint?: boolean; idempotentHint?: boolean; openWorldHint?: boolean };
  requiredScope: "erp:read" | "erp:write";
  handler(args: any, ctx: ToolContext): Promise<ToolResult>;
}

/** Success. The JSON is also put in the text block for clients that ignore structuredContent. */
export function ok(structured: unknown, lead?: string): ToolResult {
  const json = JSON.stringify(structured);
  return { resultType: "complete", content: [{ type: "text", text: lead ? `${lead}\n${json}` : json }], structuredContent: structured };
}

/**
 * A tool EXECUTION error (isError: true), written for the model: what went wrong and
 * what to do next. Protocol errors (JSON-RPC error codes) are for broken requests only.
 */
export function toolError(message: string, extra?: Record<string, unknown>): ToolResult {
  const structured = { error: message, ...extra };
  return { resultType: "complete", isError: true, content: [{ type: "text", text: message }], structuredContent: structured };
}

/** Translate everything the ERP layer can throw into an actionable tool error. */
export async function guard(fn: () => Promise<ToolResult>): Promise<ToolResult> {
  try {
    return await fn();
  } catch (e) {
    if (e instanceof NotFound) return toolError(`${e.message}. Use erp_search_customers to find the right ID.`, { code: "not_found" });
    if (e instanceof BapiError && e.has("V1", "042")) return toolError(`${e.message}. Someone is editing it in the ERP right now; try again in a minute or two.`, { code: "locked", retryAfterSeconds: 60 });
    if (e instanceof BapiError) return toolError(`The ERP rejected the request: ${e.message}`, { code: "erp_rejected", erpMessages: e.messages });
    if (e instanceof ApprovalError) return toolError(`Approval problem: ${e.message}`, { code: "approval_invalid" });
    if (e instanceof ErpBusy) return toolError("The ERP is busy right now. Wait a few seconds and try again; do not retry in a tight loop.", { code: "busy", retryAfterSeconds: 5 });
    if (e instanceof ErpUnavailable) return toolError(`The ERP is temporarily unavailable (${e.message}). Tell the user and try again later.`, { code: "unavailable", retryAfterSeconds: 15 });
    if (e instanceof SoapFault) return toolError(`The ERP had a system error (${e.code}). It is usually temporary; try again shortly.`, { code: "system_error", retryAfterSeconds: 5 });
    throw e;
  }
}
