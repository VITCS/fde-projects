// The tool registry: definitions in a FIXED order (the spec asks for deterministic
// tools/list output, which also keeps LLM prompt caches warm) plus argument validation.
import { Ajv2020 } from "ajv/dist/2020.js";
import { readTools } from "./read.ts";
import { writeTools } from "./write.ts";
import type { ToolDef } from "./types.ts";

export const tools: ToolDef[] = [...readTools, ...writeTools];
export const toolByName = new Map(tools.map((t) => [t.name, t]));

// JSON Schema 2020-12 is MCP's default dialect. Formats are checked by our own patterns too.
const ajv = new Ajv2020({ allErrors: true, strict: true, useDefaults: true, formats: { date: /^\d{4}-\d{2}-\d{2}$/ } });
const validators = new Map(tools.map((t) => [t.name, ajv.compile(t.inputSchema)]));

/** Validate (and fill defaults into) a tool call's arguments. Returns readable problems. */
export function validateArgs(name: string, args: unknown): { ok: true; args: Record<string, unknown> } | { ok: false; problems: string[] } {
  const copy = structuredClone(args ?? {}) as Record<string, unknown>;
  const validate = validators.get(name)!;
  if (validate(copy)) return { ok: true, args: copy };
  return {
    ok: false,
    problems: (validate.errors ?? []).map((e) => `${e.instancePath || "arguments"} ${e.message}${e.params && "additionalProperty" in e.params ? ` (${e.params.additionalProperty})` : ""}`),
  };
}

/** The public shape of a tool for tools/list (no handler, no internal fields). */
export const describe = (t: ToolDef) => ({
  name: t.name, title: t.title, description: t.description,
  inputSchema: t.inputSchema, ...(t.outputSchema ? { outputSchema: t.outputSchema } : {}), annotations: t.annotations,
});
