// Streamable HTTP transport (2026-07-28): one endpoint, POST only, one request per POST.
// The reply is a single JSON object, or an SSE stream when the request asked for
// progress (request-scoped notifications first, the final response last).
//
// Security, in the order it is checked:
//   Origin      reject browsers from other sites (DNS rebinding) with 403
//   Bearer      who is calling (and their scopes) — 401 otherwise
//   headers     MCP-Protocol-Version / Mcp-Method / Mcp-Name MUST match the body,
//               so a gateway routing on headers can't be fooled (400, HeaderMismatch)
import http from "node:http";
import type { Config, Principal } from "../config.ts";
import { log } from "../log.ts";
import { ErrorCode, McpServer, MODERN_VERSION, type JsonRpcResponse, type TransportContext } from "../protocol.ts";

const MAX_BODY = 1_000_000;

/** Decode the =?base64?…?= sentinel the spec uses for non-ASCII header values. */
export function decodeHeaderValue(v: string): string {
  const m = /^=\?base64\?(.*)\?=$/.exec(v);
  return m ? Buffer.from(m[1], "base64").toString("utf8") : v;
}

function statusFor(res: JsonRpcResponse): number {
  if (!("error" in res)) return 200;
  switch (res.error.code) {
    case ErrorCode.MethodNotFound: return 404;
    case ErrorCode.InternalError: return 500;
    default: return 400;   // parse, invalid request/params, header mismatch, version, capability
  }
}

export function serveHttp(server: McpServer, config: Config): Promise<http.Server> {
  const reply = (res: http.ServerResponse, status: number, body?: unknown, headers: Record<string, string> = {}) => {
    res.writeHead(status, body === undefined ? headers : { "content-type": "application/json", ...headers });
    res.end(body === undefined ? undefined : JSON.stringify(body));
  };
  const rpcError = (code: number, message: string, id: unknown = null) => ({ jsonrpc: "2.0", id, error: { code, message } });

  const srv = http.createServer(async (req, res) => {
    const url = new URL(req.url ?? "/", "http://localhost");
    if (url.pathname !== "/mcp") return reply(res, 404, { error: "not found" });

    // 1. Origin: a web page on another site must not be able to drive a local MCP server.
    const origin = req.headers.origin;
    if (origin && !config.http.allowedOrigins.includes(origin)) return reply(res, 403, rpcError(ErrorCode.InvalidRequest, "Origin not allowed"));

    // No GET stream and no DELETE in 2026-07-28 (sessions and server-initiated streams are gone).
    if (req.method !== "POST") return reply(res, 405, undefined, { allow: "POST" });

    // 2. Authentication. (Production: verify a short-lived JWT from your IdP; see Project 1.)
    const token = /^Bearer (.+)$/.exec(req.headers.authorization ?? "")?.[1];
    const principal: Principal | undefined = token ? config.http.tokens.get(token) : undefined;
    if (!principal) return reply(res, 401, rpcError(ErrorCode.InvalidRequest, "Missing or invalid bearer token"), { "www-authenticate": 'Bearer realm="mcp"' });

    if (!(req.headers["content-type"] ?? "").includes("application/json")) return reply(res, 415, rpcError(ErrorCode.InvalidRequest, "Content-Type must be application/json"));

    let raw = "";
    for await (const chunk of req) {
      raw += chunk;
      if (raw.length > MAX_BODY) return reply(res, 413, rpcError(ErrorCode.InvalidRequest, "Request body too large"));
    }
    let msg: any;
    try { msg = JSON.parse(raw); } catch { return reply(res, 400, rpcError(ErrorCode.ParseError, "Parse error")); }

    // Notifications get 202 and no body.
    if (msg && typeof msg === "object" && !Array.isArray(msg) && msg.id === undefined) return reply(res, 202);

    // 3. Header ↔ body consistency for modern requests.
    const headerVersion = req.headers["mcp-protocol-version"] as string | undefined;
    const bodyVersion = msg?.params?._meta?.["io.modelcontextprotocol/protocolVersion"];
    if (bodyVersion !== undefined) {
      const mismatch = (why: string) => reply(res, 400, rpcError(ErrorCode.HeaderMismatch, `Header mismatch: ${why}`, msg?.id ?? null));
      if (headerVersion !== bodyVersion) return mismatch(`MCP-Protocol-Version header '${headerVersion ?? "(missing)"}' does not match body '${bodyVersion}'`);
      if (bodyVersion === MODERN_VERSION) {
        const method = req.headers["mcp-method"] as string | undefined;
        if (method !== msg.method) return mismatch(`Mcp-Method header '${method ?? "(missing)"}' does not match body '${msg.method}'`);
        if (["tools/call", "resources/read", "prompts/get"].includes(msg.method)) {
          const name = req.headers["mcp-name"] as string | undefined;
          const bodyName = msg.params?.name ?? msg.params?.uri;
          if (name === undefined || decodeHeaderValue(name) !== bodyName) return mismatch(`Mcp-Name header does not match body '${bodyName}'`);
        }
      }
    }

    // Closing the response stream = cancellation of this request.
    const controller = new AbortController();
    res.on("close", () => { if (!res.writableFinished) controller.abort(new Error("client disconnected")); });

    // Progress requested and the client accepts SSE → stream; otherwise one JSON object.
    const wantsStream = msg?.params?._meta?.progressToken !== undefined && (req.headers.accept ?? "").includes("text/event-stream");
    let streaming = false;
    const startStream = () => {
      if (streaming) return;
      streaming = true;
      res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache", "x-accel-buffering": "no" });
    };
    const ctx: TransportContext = {
      principal, transport: "http", headerVersion, signal: controller.signal,
      notify: wantsStream ? (method, params) => {
        if (controller.signal.aborted) return;
        startStream();
        res.write(`event: message\ndata: ${JSON.stringify({ jsonrpc: "2.0", method, params })}\n\n`);
      } : undefined,
    };

    const response = await server.handle(msg, ctx);
    if (controller.signal.aborted || !response) return;
    if (streaming) {
      res.end(`event: message\ndata: ${JSON.stringify(response)}\n\n`);
    } else {
      reply(res, statusFor(response), response);
    }
  });

  return new Promise((resolve) => {
    srv.listen(config.http.port, config.http.host, () => {
      log.info("MCP server ready on Streamable HTTP", { url: `http://${config.http.host}:${(srv.address() as { port: number }).port}/mcp` });
      resolve(srv);
    });
  });
}
