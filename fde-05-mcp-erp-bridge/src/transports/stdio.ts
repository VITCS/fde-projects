// stdio transport: newline-delimited JSON-RPC over the process's stdin/stdout.
// The client launches this process (Claude Desktop, Claude Code, an IDE). Rules:
//   * one JSON message per line, UTF-8, no embedded newlines
//   * STDOUT is ONLY for protocol messages; logs go to STDERR
//   * cancellation: the client sends notifications/cancelled with the requestId
//   * requests may arrive interleaved; they are handled concurrently
import readline from "node:readline";
import type { Principal } from "../config.ts";
import { log } from "../log.ts";
import { ErrorCode, McpServer, type TransportContext } from "../protocol.ts";

export function serveStdio(server: McpServer, principal: Principal) {
  const inflight = new Map<string | number, AbortController>();
  const pending = new Set<Promise<void>>();
  // Legacy handshake state lives for the process (that is what legacy stdio defines).
  const conn: Pick<TransportContext, "legacy"> = {};
  const send = (msg: unknown) => process.stdout.write(JSON.stringify(msg) + "\n");

  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on("line", (line) => {
    const work = handleLine(line);
    pending.add(work);
    void work.finally(() => pending.delete(work));
  });

  async function handleLine(line: string) {
    if (!line.trim()) return;
    let msg: any;
    try {
      msg = JSON.parse(line);
    } catch {
      send({ jsonrpc: "2.0", id: null, error: { code: ErrorCode.ParseError, message: "Parse error" } });
      return;
    }
    if (msg?.method === "notifications/cancelled") {
      inflight.get(msg.params?.requestId)?.abort(new Error(msg.params?.reason ?? "cancelled by client"));
      return;
    }
    const controller = new AbortController();
    if (msg?.id !== undefined && msg?.id !== null) inflight.set(msg.id, controller);
    const ctx: TransportContext = {
      principal, transport: "stdio", signal: controller.signal,
      get legacy() { return conn.legacy; },
      set legacy(v) { conn.legacy = v; },
      notify: (method, params) => { if (!controller.signal.aborted) send({ jsonrpc: "2.0", method, params }); },
    };
    try {
      const res = await server.handle(msg, ctx);
      // After cancellation the server MUST NOT send further messages for that request.
      if (res && !controller.signal.aborted) send(res);
    } finally {
      inflight.delete(msg?.id);
    }
  }
  // The client closed stdin: finish what's in flight (answers may still be wanted), then exit.
  rl.on("close", async () => {
    await Promise.allSettled([...pending]);
    log.info("stdin closed, exiting");
    process.exit(0);
  });
  log.info("MCP server ready on stdio", { user: principal.user });
}
