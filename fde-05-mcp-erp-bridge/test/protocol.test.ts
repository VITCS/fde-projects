// The protocol itself: JSON-RPC rules and MCP 2026-07-28 semantics, plus legacy fallback.
import assert from "node:assert/strict";
import { after, before, describe, test } from "node:test";
import { ErrorCode, LEGACY_VERSIONS, MODERN_VERSION } from "../src/protocol.ts";
import { alice, setup, type Env } from "./helpers.ts";

let env: Env;
before(async () => { env = await setup(); });
after(async () => { await env.close(); });

describe("modern (stateless) requests", () => {
  test("server/discover advertises versions, capabilities, identity and cache hints", async () => {
    const { result } = await env.rpc("server/discover");
    assert.equal(result.resultType, "complete");
    assert.ok(result.supportedVersions.includes(MODERN_VERSION));
    assert.ok(result.capabilities.tools);
    assert.equal(result._meta["io.modelcontextprotocol/serverInfo"].name, "acme-erp-bridge");
    assert.equal(typeof result.ttlMs, "number");
    assert.equal(result.cacheScope, "public");
  });

  test("a request without _meta is malformed (-32602)", async () => {
    const res: any = await env.server.handle({ jsonrpc: "2.0", id: 1, method: "tools/list" }, env.ctx());
    assert.equal(res.error.code, ErrorCode.InvalidParams);
  });

  test("missing clientCapabilities is malformed (-32602)", async () => {
    const res: any = await env.server.handle({ jsonrpc: "2.0", id: 1, method: "tools/list", params: { _meta: { "io.modelcontextprotocol/protocolVersion": MODERN_VERSION } } }, env.ctx());
    assert.equal(res.error.code, ErrorCode.InvalidParams);
  });

  test("an unknown version gets UnsupportedProtocolVersion with the supported list", async () => {
    const res: any = await env.server.handle({ jsonrpc: "2.0", id: 7, method: "tools/list", params: { _meta: { "io.modelcontextprotocol/protocolVersion": "1900-01-01", "io.modelcontextprotocol/clientCapabilities": {} } } }, env.ctx());
    assert.equal(res.error.code, ErrorCode.UnsupportedProtocolVersion);
    assert.equal(res.error.data.requested, "1900-01-01");
    assert.ok(res.error.data.supported.includes(MODERN_VERSION));
    assert.equal(res.id, 7);
  });

  test("unknown methods are -32601; ping no longer exists in modern MCP", async () => {
    assert.equal((await env.rpc("does/not/exist")).error.code, ErrorCode.MethodNotFound);
    assert.equal((await env.rpc("ping")).error.code, ErrorCode.MethodNotFound);
  });

  test("tools/list is deterministic and cacheable", async () => {
    const a = (await env.rpc("tools/list")).result, b = (await env.rpc("tools/list")).result;
    assert.deepEqual(a.tools.map((t: any) => t.name), b.tools.map((t: any) => t.name));
    assert.equal(a.tools.length, 6);
    assert.ok(a.ttlMs > 0);
    for (const t of a.tools) assert.equal(t.inputSchema.type, "object");
    assert.equal(a.tools.find((t: any) => t.name === "erp_get_customer").annotations.readOnlyHint, true);
  });

  test("an unknown tool is a protocol error; bad arguments are a TOOL error the model can fix", async () => {
    assert.equal((await env.rpc("tools/call", { name: "erp_delete_everything", arguments: {} })).error.code, ErrorCode.InvalidParams);
    const bad = await env.call("erp_search_customers", { query: "x", limit: 500, sql: "DROP TABLE" });
    assert.equal(bad.isError, true);
    assert.match(bad.content[0].text, /must NOT have fewer than 2 characters/);
    assert.match(bad.content[0].text, /must be <= 25/);
    assert.match(bad.content[0].text, /additional properties \(sql\)/);
  });

  test("resources: glossary, a customer, and -32602 for unknown URIs", async () => {
    const g = (await env.rpc("resources/read", { uri: "erp://glossary" })).result;
    assert.match(g.contents[0].text, /ERP conventions/);
    const c = JSON.parse((await env.rpc("resources/read", { uri: "erp://customers/100042" })).result.contents[0].text);
    assert.equal(c.name, "Riverside Bakery GmbH");
    assert.equal((await env.rpc("resources/read", { uri: "erp://customers/999999" })).error.code, ErrorCode.InvalidParams);
    assert.equal((await env.rpc("resources/templates/list")).result.resourceTemplates.length, 2);
  });
});

describe("JSON-RPC rules", () => {
  test("notifications get no response", async () => {
    assert.equal(await env.server.handle({ jsonrpc: "2.0", method: "notifications/initialized" }, env.ctx()), null);
  });
  test("batches and null ids are invalid requests", async () => {
    assert.equal(((await env.server.handle([{ jsonrpc: "2.0", id: 1, method: "tools/list" }], env.ctx())) as any).error.code, ErrorCode.InvalidRequest);
    assert.equal(((await env.server.handle({ jsonrpc: "2.0", id: null, method: "tools/list" }, env.ctx())) as any).error.code, ErrorCode.InvalidRequest);
    assert.equal(((await env.server.handle({ id: 1, method: "tools/list" }, env.ctx())) as any).error.code, ErrorCode.InvalidRequest);
  });
});

describe("legacy clients (initialize handshake)", () => {
  test("initialize negotiates a legacy version; later requests need no _meta", async () => {
    const t = env.ctx(alice, { transport: "stdio" });
    const init: any = await env.server.handle({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "old-client" } } }, t);
    assert.equal(init.result.protocolVersion, "2025-11-25");
    assert.ok(init.result.capabilities.tools);
    const list: any = await env.server.handle({ jsonrpc: "2.0", id: 2, method: "tools/list" }, t);
    assert.equal(list.result.tools.length, 6);
    assert.deepEqual((await env.server.handle({ jsonrpc: "2.0", id: 3, method: "ping" }, t) as any).result.resultType, "complete");
  });
  test("an unknown legacy version is answered with the newest legacy version we speak", async () => {
    const init: any = await env.server.handle({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2024-01-01", capabilities: {} } }, env.ctx(alice, { transport: "stdio" }));
    assert.equal(init.result.protocolVersion, LEGACY_VERSIONS[0]);
  });
});
