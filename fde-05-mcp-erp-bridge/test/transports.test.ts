// Transports: Streamable HTTP rules, stdio framing + cancellation, and interoperability
// with the official MCP SDK client (which, as of v1.32, speaks the legacy protocol).
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import readline from "node:readline";
import type { Server } from "node:http";
import { after, before, describe, test } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { McpClient, VERSION } from "../client/mcp-client.ts";
import { ErrorCode } from "../src/protocol.ts";
import { serveHttp } from "../src/transports/http.ts";
import { future, setup, type Env } from "./helpers.ts";

let env: Env, srv: Server, url: string;
before(async () => {
  env = await setup();
  srv = await serveHttp(env.server, env.config);
  url = `http://127.0.0.1:${(srv.address() as { port: number }).port}/mcp`;
});
after(async () => { srv.close(); await env.close(); });

const body = (method: string, params: Record<string, unknown> = {}) => JSON.stringify({ jsonrpc: "2.0", id: 1, method, params: { ...params, _meta: env.meta({}) } });
const headers = (over: Record<string, string> = {}) => ({
  "content-type": "application/json", accept: "application/json, text/event-stream", authorization: "Bearer dev-alice-token",
  "mcp-protocol-version": VERSION, "mcp-method": "tools/list", ...over,
});

describe("Streamable HTTP", () => {
  test("a well-formed request works", async () => {
    const r = await fetch(url, { method: "POST", headers: headers(), body: body("tools/list") });
    assert.equal(r.status, 200);
    assert.equal((await r.json()).result.tools.length, 6);
  });

  test("GET and DELETE are 405 (no streams, no sessions in 2026-07-28)", async () => {
    assert.equal((await fetch(url, { headers: headers() })).status, 405);
    assert.equal((await fetch(url, { method: "DELETE", headers: headers() })).status, 405);
  });

  test("a foreign Origin is 403 (DNS rebinding); a missing token is 401", async () => {
    assert.equal((await fetch(url, { method: "POST", headers: headers({ origin: "https://evil.example" }), body: body("tools/list") })).status, 403);
    const h = headers(); delete (h as Record<string, string>).authorization;
    const r = await fetch(url, { method: "POST", headers: h, body: body("tools/list") });
    assert.equal(r.status, 401);
    assert.match(r.headers.get("www-authenticate") ?? "", /Bearer/);
  });

  test("headers must match the body (HeaderMismatch -32020, HTTP 400)", async () => {
    const cases = [
      headers({ "mcp-method": "tools/call" }),
      headers({ "mcp-protocol-version": "2025-11-25" }),
    ];
    for (const h of cases) {
      const r = await fetch(url, { method: "POST", headers: h, body: body("tools/list") });
      assert.equal(r.status, 400);
      assert.equal((await r.json()).error.code, ErrorCode.HeaderMismatch);
    }
    const call = body("tools/call", { name: "erp_check_stock", arguments: { materialId: "4711" } });
    const wrongName = await fetch(url, { method: "POST", headers: headers({ "mcp-method": "tools/call", "mcp-name": "erp_create_sales_order" }), body: call });
    assert.equal((await wrongName.json()).error.code, ErrorCode.HeaderMismatch);
    const encoded = await fetch(url, { method: "POST", headers: headers({ "mcp-method": "tools/call", "mcp-name": `=?base64?${Buffer.from("erp_check_stock").toString("base64")}?=` }), body: call });
    assert.equal(encoded.status, 200, "base64-sentinel header values are decoded before comparing");
  });

  test("status codes follow the error: unknown method 404, unsupported version 400", async () => {
    const r = await fetch(url, { method: "POST", headers: headers({ "mcp-method": "nope" }), body: body("nope") });
    assert.equal(r.status, 404);
    const v = JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: { _meta: { "io.modelcontextprotocol/protocolVersion": "1999-01-01", "io.modelcontextprotocol/clientCapabilities": {} } } });
    const rv = await fetch(url, { method: "POST", headers: headers({ "mcp-protocol-version": "1999-01-01" }), body: v });
    assert.equal(rv.status, 400);
    assert.equal((await rv.json()).error.code, ErrorCode.UnsupportedProtocolVersion);
  });

  test("notifications are 202 with no body; session ids are ignored, never minted", async () => {
    const n = await fetch(url, { method: "POST", headers: headers({ "mcp-session-id": "abc" }), body: JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) });
    assert.equal(n.status, 202);
    assert.equal(await n.text(), "");
    const r = await fetch(url, { method: "POST", headers: headers({ "mcp-session-id": "abc" }), body: body("tools/list") });
    assert.equal(r.headers.get("mcp-session-id"), null);
  });

  test("progress streams over SSE; the full write flow works over HTTP", async () => {
    const progress: string[] = [];
    const client = McpClient.http(url, "dev-alice-token", {
      elicitation: true,
      onElicit: async () => ({ action: "accept", content: { confirm: true } }),
      onProgress: (p) => progress.push(`${p.progress}/${p.total}`),
    });
    const r = await client.callTool("erp_create_sales_order", { customerId: "100042", lines: [{ materialId: "4712", quantity: 3 }], requestedDelivery: future(), idempotencyKey: randomUUID() }, { progress: true });
    assert.equal(r.structuredContent.status, "created");
    assert.deepEqual(progress, ["1/3", "2/3", "3/3"]);
  });
});

describe("stdio", () => {
  test("newline-delimited JSON, parse errors answered, cancellation silences the request", async () => {
    const child = spawn("npx", ["tsx", "src/index.ts", "--stdio"], {
      stdio: ["pipe", "pipe", "ignore"],
      env: { ...process.env, ERP_URL: env.erp.url, BRIDGE_DB: ":memory:", LOG_LEVEL: "error", APPROVAL_SECRET: "t" },
    });
    const lines: any[] = [];
    readline.createInterface({ input: child.stdout! }).on("line", (l) => lines.push(JSON.parse(l)));
    const send = (m: unknown) => child.stdin!.write((typeof m === "string" ? m : JSON.stringify(m)) + "\n");
    const waitFor = async (pred: (m: any) => boolean, ms = 8000) => {
      const t0 = Date.now();
      while (Date.now() - t0 < ms) { const m = lines.find(pred); if (m) return m; await new Promise((r) => setTimeout(r, 25)); }
      return undefined;
    };
    send("{not json");
    assert.equal((await waitFor((m) => m.error?.code === ErrorCode.ParseError))?.id, null);
    send({ jsonrpc: "2.0", id: "a", method: "server/discover", params: { _meta: env.meta({}) } });
    assert.ok((await waitFor((m) => m.id === "a"))?.result.supportedVersions);
    // A slow call (unbounded search is slow), cancelled immediately: no response may follow.
    send({ jsonrpc: "2.0", id: "slow", method: "tools/call", params: { name: "erp_list_orders", arguments: { customerId: "100042" }, _meta: env.meta({}) } });
    send({ jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId: "slow", reason: "user pressed stop" } });
    assert.equal(await waitFor((m) => m.id === "slow", 1500), undefined);
    child.kill();
  });
});

describe("interoperability with the official MCP SDK client (legacy protocol)", () => {
  test("stdio: handshake, tools, a read and a guarded write", async () => {
    const c = new Client({ name: "official-sdk", version: "1.32.2" });
    await c.connect(new StdioClientTransport({
      command: "npx", args: ["tsx", "src/index.ts", "--stdio"], stderr: "ignore",
      env: { ...process.env, ERP_URL: env.erp.url, BRIDGE_DB: ":memory:", LOG_LEVEL: "error", APPROVAL_SECRET: "t" } as Record<string, string>,
    }));
    assert.equal(c.getServerVersion()?.name, "acme-erp-bridge");
    assert.equal((await c.listTools()).tools.length, 6);
    const r: any = await c.callTool({ name: "erp_get_customer", arguments: { customerId: "100042" } });
    assert.equal(r.structuredContent.name, "Riverside Bakery GmbH");
    const w: any = await c.callTool({ name: "erp_create_sales_order", arguments: { customerId: "100042", lines: [{ materialId: "4711", quantity: 1 }], requestedDelivery: future(), idempotencyKey: randomUUID() } });
    assert.equal(w.structuredContent.status, "approval_required", "legacy clients get the preview-token flow");
    await c.close();
  });

  test("Streamable HTTP: handshake, tools, a read and a resource", async () => {
    const c = new Client({ name: "official-sdk", version: "1.32.2" });
    await c.connect(new StreamableHTTPClientTransport(new URL(url), { requestInit: { headers: { authorization: "Bearer dev-alice-token" } } }));
    assert.equal((await c.listTools()).tools.length, 6);
    const r: any = await c.callTool({ name: "erp_check_stock", arguments: { materialId: "4711" } });
    assert.equal(r.structuredContent.available, 420);
    const res = await c.readResource({ uri: "erp://glossary" });
    assert.match((res.contents[0] as { text: string }).text, /ERP conventions/);
    await c.close();
  });
});
