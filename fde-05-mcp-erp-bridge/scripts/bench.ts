// What does the bridge actually buy you? Five measurements against the simulator.
//
//   1. Context size: raw SOAP XML vs the MCP tool result the model sees
//   2. Burst protection: 40 parallel agent calls vs an ERP with 4 work processes
//   3. Transient faults: 20% of ERP calls fail; reads with and without retries
//   4. Lost responses: a naive "retry on timeout" vs idempotency + reconciliation
//   5. Overhead: the bridge's own cost per call (ERP latency set to zero)
//
// Run: npm run bench
import { randomUUID } from "node:crypto";
import { startErp } from "../legacy-erp/server.ts";
import { loadConfig } from "../src/config.ts";
import { ErpGateway } from "../src/erp.ts";
import { buildServer } from "../src/index.ts";
import { MODERN_VERSION } from "../src/protocol.ts";
import { CircuitBreaker, SoapClient } from "../src/soap/client.ts";

process.env.LOG_LEVEL = "error";
const creds = { user: "BRIDGE_SVC", password: "init-dev-only" };
const meta = { "io.modelcontextprotocol/protocolVersion": MODERN_VERSION, "io.modelcontextprotocol/clientCapabilities": { elicitation: { form: {} } } };
const principal = { user: "bench", scopes: new Set(["erp:read", "erp:write"]) };
const pct = (n: number, d: number) => `${((100 * n) / d).toFixed(0)}%`;

function bridge(url: string) {
  const c = loadConfig();
  c.erp.url = url; c.dbPath = ":memory:"; c.rateLimitPerMinute = 1_000_000;
  const b = buildServer(c);
  let id = 1;
  const call = async (name: string, args: Record<string, unknown>, extra: Record<string, unknown> = {}) =>
    ((await b.server.handle({ jsonrpc: "2.0", id: id++, method: "tools/call", params: { name, arguments: args, ...extra, _meta: meta } },
      { principal, transport: "http", signal: new AbortController().signal })) as any).result;
  return { ...b, call };
}

// ── 1. context size ──
{
  const erp = await startErp({ port: 0, latencyScale: 0 });
  const b = bridge(erp.url);
  console.log("1. What the model has to read (bytes; ~4 bytes per token)");
  console.log(`   ${"call".padEnd(34)} ${"raw SOAP".padStart(9)} ${"MCP result".padStart(11)}  saving`);
  for (const [name, args, ops] of [
    ["erp_get_customer", { customerId: "100042" }, ["BAPI_CUSTOMER_GETDETAIL2"]],
    ["erp_list_orders", { customerId: "100042" }, ["BAPI_SALESORDER_GETLIST"]],
    ["erp_search_customers", { query: "er", limit: 10 }, ["Z_CUSTOMER_SEARCH"]],
  ] as const) {
    const before = b.soap.metrics.bytesIn;
    const r = await b.call(name, args as Record<string, unknown>);
    const soapBytes = b.soap.metrics.bytesIn - before;
    const mcpBytes = Buffer.byteLength(JSON.stringify(r.structuredContent));
    console.log(`   ${name.padEnd(34)} ${String(soapBytes).padStart(9)} ${String(mcpBytes).padStart(11)}  ${pct(soapBytes - mcpBytes, soapBytes)}  (${ops.join(",")})`);
  }
  b.store.close(); await erp.close();
}

// ── 2. burst protection ──
console.log("\n2. 40 parallel stock checks against an ERP with 4 work processes");
for (const max of [40, 4]) {
  const erp = await startErp({ port: 0, latencyScale: 0.5 });
  const gw = new ErpGateway(new SoapClient({ url: erp.url, ...creds, maxConcurrency: max, retries: 0 }));
  const t0 = performance.now();
  const r = await Promise.allSettled(Array.from({ length: 40 }, () => gw.checkStock("4711", "1000")));
  const ms = performance.now() - t0;
  const failed = r.filter((x) => x.status === "rejected").length;
  console.log(`   bridge limit ${String(max).padStart(2)}: ${String(40 - failed).padStart(2)}/40 succeeded, ERP refused ${erp.stats.noFreeWp} ("no free work process"), peak ERP load ${erp.stats.peakConcurrency}, ${(ms / 1000).toFixed(1)} s`);
  await erp.close();
}

// ── 3. transient faults ──
console.log("\n3. 200 reads while 20% of ERP calls fail with SYSTEM_FAILURE");
for (const retries of [0, 2]) {
  const erp = await startErp({ port: 0, latencyScale: 0.02, faultRate: 0.2 });
  const soap = new SoapClient({ url: erp.url, ...creds, retries, breaker: new CircuitBreaker(10_000) });
  const gw = new ErpGateway(soap);
  let ok = 0;
  for (let i = 0; i < 200; i++) await gw.checkStock("4711", "1000").then(() => ok++, () => {});
  console.log(`   retries=${retries}: ${pct(ok, 200)} succeeded, ${soap.metrics.calls} ERP calls (${soap.metrics.retries} retries)`);
  await erp.close();
}

// ── 4. lost responses ──
console.log("\n4. The ERP commits the order, then the response is lost (20 times)");
{
  const erp = await startErp({ port: 0, latencyScale: 0 });
  const gw = new ErpGateway(new SoapClient({ url: erp.url, ...creds }));
  const before = erp.state.orders.length;
  for (let i = 0; i < 20; i++) {
    erp.dropResponseAfter("BAPI_TRANSACTION_COMMIT");
    // The naive approach: "it timed out, so try again".
    await gw.createOrder("100042", [{ materialId: "4712", quantity: 1 }], "2027-02-01", `NAIVE-${i}`, "1000").catch(() =>
      gw.createOrder("100042", [{ materialId: "4712", quantity: 1 }], "2027-02-01", `NAIVE-${i}`, "1000"));
  }
  console.log(`   naive retry-on-timeout:          ${erp.state.orders.length - before} orders for 20 requests`);
  await erp.close();
}
{
  const erp = await startErp({ port: 0, latencyScale: 0 });
  const b = bridge(erp.url);
  const before = erp.state.orders.length;
  let reconciled = 0;
  for (let i = 0; i < 20; i++) {
    const args = { customerId: "100042", lines: [{ materialId: "4712", quantity: 1 }], requestedDelivery: "2027-02-01", idempotencyKey: randomUUID() };
    const first = await b.call("erp_create_sales_order", args);
    erp.dropResponseAfter("BAPI_TRANSACTION_COMMIT");
    const r = await b.call("erp_create_sales_order", args, { inputResponses: { confirm_write: { action: "accept", content: { confirm: true } } }, requestState: first.requestState });
    if (r.structuredContent?.reconciled) reconciled++;
    await b.call("erp_create_sales_order", args);   // and the agent retries anyway
  }
  console.log(`   bridge (idempotency + reconcile): ${erp.state.orders.length - before} orders for 20 requests (${reconciled} recovered by lookup)`);
  b.store.close(); await erp.close();
}

// ── 5. overhead ──
console.log("\n5. Bridge overhead per call (ERP latency = 0; 500 calls)");
{
  const erp = await startErp({ port: 0, latencyScale: 0 });
  const b = bridge(erp.url);
  const gw = new ErpGateway(new SoapClient({ url: erp.url, ...creds }));
  const time = async (fn: () => Promise<unknown>) => {
    const xs: number[] = [];
    for (let i = 0; i < 500; i++) { const t = performance.now(); await fn(); xs.push(performance.now() - t); }
    xs.sort((a, c) => a - c);
    return xs[Math.floor(xs.length / 2)];
  };
  const direct = await time(() => gw.checkStock("4711", "1000"));
  const viaMcp = await time(() => b.call("erp_check_stock", { materialId: "4711" }));
  console.log(`   direct SOAP p50 ${direct.toFixed(2)} ms · through MCP p50 ${viaMcp.toFixed(2)} ms · bridge adds ${(viaMcp - direct).toFixed(2)} ms`);
  console.log(`   (the real ERP adds 150–900 ms per call; the bridge's cost is noise next to it)`);
  b.store.close(); await erp.close();
}
