// Test helpers: an in-process ERP simulator + a bridge wired to it, and shortcuts to
// send raw JSON-RPC messages straight into McpServer.handle().
import { startErp, type ErpOptions } from "../legacy-erp/server.ts";
import { loadConfig, type Config, type Principal } from "../src/config.ts";
import { buildServer } from "../src/index.ts";
import { MODERN_VERSION, type TransportContext } from "../src/protocol.ts";

export const alice: Principal = { user: "alice", scopes: new Set(["erp:read", "erp:write"]) };
export const viewer: Principal = { user: "viewer", scopes: new Set(["erp:read"]) };
export const future = (days = 14) => new Date(Date.now() + days * 86400_000).toISOString().slice(0, 10);

export async function setup(erpOpts: ErpOptions = {}, cfg: (c: Config) => void = () => {}) {
  process.env.LOG_LEVEL ??= "error";
  const erp = await startErp({ port: 0, latencyScale: 0.02, ...erpOpts });
  const config = loadConfig();
  config.erp.url = erp.url;
  config.dbPath = ":memory:";
  config.approvalSecret = Buffer.from("test-secret");
  config.http.port = 0;
  cfg(config);
  const built = buildServer(config);
  let id = 1;

  const meta = (caps: Record<string, unknown> = { elicitation: { form: {} } }, extra: Record<string, unknown> = {}) => ({
    "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
    "io.modelcontextprotocol/clientInfo": { name: "test", version: "1" },
    "io.modelcontextprotocol/clientCapabilities": caps,
    ...extra,
  });
  const ctx = (principal = alice, over: Partial<TransportContext> = {}): TransportContext =>
    ({ principal, transport: "http", signal: new AbortController().signal, ...over });

  /** A modern request with _meta filled in. */
  const rpc = (method: string, params: Record<string, unknown> = {}, opts: { principal?: Principal; caps?: Record<string, unknown>; ctx?: Partial<TransportContext> } = {}) =>
    built.server.handle({ jsonrpc: "2.0", id: id++, method, params: { ...params, _meta: meta(opts.caps) } }, ctx(opts.principal, opts.ctx)) as Promise<any>;

  /** tools/call, returning the result (or throwing on a protocol error). */
  const call = async (name: string, args: Record<string, unknown>, opts: { principal?: Principal; caps?: Record<string, unknown>; extra?: Record<string, unknown> } = {}) => {
    const res = await rpc("tools/call", { name, arguments: args, ...opts.extra }, opts);
    if (res.error) throw Object.assign(new Error(res.error.message), { rpc: res.error });
    return res.result;
  };

  // `erp` = the simulator (tests inspect its state); the bridge's gateway stays at built.erp → `gateway`.
  return { ...built, gateway: built.erp, erp, config, rpc, call, meta, ctx, close: async () => { built.store.close(); await erp.close(); } };
}

export type Env = Awaited<ReturnType<typeof setup>>;
