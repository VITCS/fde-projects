// A minimal MCP 2026-07-28 client, written by hand (no SDK), to see the protocol plainly.
// It does what a host like Claude does under the hood:
//   * puts protocolVersion + clientCapabilities in every request's _meta
//   * on resultType "input_required": asks the user (onElicit) and RETRIES the same
//     request with a NEW id, the answers, and the server's requestState echoed back
import { spawn, type ChildProcess } from "node:child_process";
import readline from "node:readline";

export const VERSION = "2026-07-28";

export interface ClientOptions {
  name?: string;
  /** Declare elicitation support (the server may then ask the user to confirm writes). */
  elicitation?: boolean;
  /** Called when the server needs the user's input. Return the ElicitResult. */
  onElicit?: (request: { message: string; requestedSchema: unknown }) => Promise<{ action: "accept" | "decline" | "cancel"; content?: Record<string, unknown> }>;
  onProgress?: (p: { progress: number; total?: number; message?: string }) => void;
}

type Send = (msg: Record<string, unknown>) => Promise<any>;

export class McpClient {
  private nextId = 1;
  constructor(private send: Send, private o: ClientOptions = {}) {}

  private meta(extra: Record<string, unknown> = {}) {
    return {
      "io.modelcontextprotocol/protocolVersion": VERSION,
      "io.modelcontextprotocol/clientInfo": { name: this.o.name ?? "raw-demo-client", version: "1.0.0" },
      "io.modelcontextprotocol/clientCapabilities": this.o.elicitation ? { elicitation: { form: {} } } : {},
      ...extra,
    };
  }

  async request(method: string, params: Record<string, unknown> = {}, metaExtra: Record<string, unknown> = {}): Promise<any> {
    const res = await this.send({ jsonrpc: "2.0", id: this.nextId++, method, params: { ...params, _meta: this.meta(metaExtra) } });
    if (res.error) throw Object.assign(new Error(`${res.error.code}: ${res.error.message}`), { rpc: res.error });
    return res.result;
  }

  discover() { return this.request("server/discover"); }
  listTools() { return this.request("tools/list"); }

  /** Call a tool, following multi round-trip "input_required" results until complete. */
  async callTool(name: string, args: Record<string, unknown>, opts: { progress?: boolean; maxRounds?: number } = {}) {
    let extra: Record<string, unknown> = {};
    for (let round = 0; round < (opts.maxRounds ?? 3); round++) {
      const result = await this.request("tools/call", { name, arguments: args, ...extra },
        opts.progress ? { progressToken: `p-${this.nextId}` } : {});
      if (result.resultType !== "input_required") return result;
      const inputResponses: Record<string, unknown> = {};
      for (const [key, req] of Object.entries<any>(result.inputRequests ?? {})) {
        if (req.method !== "elicitation/create" || !this.o.onElicit) throw new Error(`cannot fulfil input request ${req.method}`);
        inputResponses[key] = await this.o.onElicit(req.params);
      }
      // Retry: same tool and arguments, new id, the answers, and requestState verbatim.
      extra = { inputResponses, ...(result.requestState ? { requestState: result.requestState } : {}) };
    }
    throw new Error("too many input rounds");
  }

  // ── transports ──

  static http(url: string, token: string, o: ClientOptions = {}) {
    let client!: McpClient;
    const send: Send = async (msg) => {
      const params = msg.params as Record<string, any>;
      const headers: Record<string, string> = {
        "content-type": "application/json",
        accept: "application/json, text/event-stream",
        authorization: `Bearer ${token}`,
        "mcp-protocol-version": VERSION,
        "mcp-method": String(msg.method),
      };
      const name = params?.name ?? params?.uri;
      if (name !== undefined) headers["mcp-name"] = /^[\x21-\x7e]+$/.test(name) ? name : `=?base64?${Buffer.from(name).toString("base64")}?=`;
      const res = await fetch(url, { method: "POST", headers, body: JSON.stringify(msg) });
      if ((res.headers.get("content-type") ?? "").includes("text/event-stream")) {
        // Read SSE events: notifications first, the response last.
        let final: any;
        for (const block of (await res.text()).split("\n\n")) {
          const data = block.split("\n").filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("");
          if (!data) continue;
          const m = JSON.parse(data);
          if (m.method === "notifications/progress") o.onProgress?.(m.params);
          else final = m;
        }
        return final;
      }
      return res.json();
    };
    client = new McpClient(send, o);
    return client;
  }

  static stdio(command: string, args: string[], o: ClientOptions = {}, env: NodeJS.ProcessEnv = process.env) {
    const child: ChildProcess = spawn(command, args, { stdio: ["pipe", "pipe", "inherit"], env });
    const waiting = new Map<number | string, (m: any) => void>();
    readline.createInterface({ input: child.stdout! }).on("line", (line) => {
      const m = JSON.parse(line);
      if (m.method === "notifications/progress") o.onProgress?.(m.params);
      else if (m.id !== undefined) { waiting.get(m.id)?.(m); waiting.delete(m.id); }
    });
    const send: Send = (msg) => new Promise((resolve) => {
      waiting.set(msg.id as number, resolve);
      child.stdin!.write(JSON.stringify(msg) + "\n");
    });
    const client = new McpClient(send, o);
    return Object.assign(client, { close: () => { child.stdin!.end(); child.kill(); } });
  }
}
