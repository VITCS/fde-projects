// Taming the legacy system: data mapping, the SOAP client's defences, and read tools.
import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { CircuitBreaker, ErpUnavailable, SoapClient, xmlEscape, BapiError } from "../src/soap/client.ts";
import { fromKunnr, parseAmount, parseDate, parseQty, subtractMoney, toKunnr, toMatnr } from "../src/soap/mapping.ts";
import { ErpGateway } from "../src/erp.ts";
import { startErp } from "../legacy-erp/server.ts";
import { setup } from "./helpers.ts";

describe("mapping legacy conventions", () => {
  test("zero-padded IDs in, plain IDs out", () => {
    assert.equal(toKunnr("100042"), "0000100042");
    assert.equal(fromKunnr("0000100042"), "100042");
    assert.equal(toMatnr("4711"), "000000000000004711");
    assert.equal(toMatnr("choc-dark-70"), "CHOC-DARK-70");
  });
  test("dates, trailing-minus amounts, quantities", () => {
    assert.equal(parseDate("20261105"), "2026-11-05");
    assert.equal(parseDate("00000000"), null);
    assert.equal(parseAmount("184.00-"), "-184.00");
    assert.equal(parseAmount("1840.00"), "1840.00");
    assert.equal(parseQty("10.000-"), -10);
    assert.throws(() => parseAmount("1.840,00"));
  });
  test("money is exact (no floating-point cents)", () => {
    assert.equal(subtractMoney("0.30", "0.10"), "0.20");
    assert.equal(subtractMoney("50000.00", "12500.50"), "37499.50");
  });
  test("XML escaping neutralises injected markup and control characters", () => {
    assert.equal(xmlEscape("</SEARCH_TERM><MAX_ROWS>0"), "&lt;/SEARCH_TERM&gt;&lt;MAX_ROWS&gt;0");
    assert.equal(xmlEscape("a\u0000b\u0007c"), "abc");
  });
});

describe("the SOAP client's defences", () => {
  test("HTTP 200 with RETURN type E is still an error", async () => {
    const erp = await startErp({ port: 0, latencyScale: 0.02 });
    const soap = new SoapClient({ url: erp.url, user: "BRIDGE_SVC", password: "init-dev-only" });
    await assert.rejects(soap.call("BAPI_CUSTOMER_GETDETAIL2", { CUSTOMERNO: "100042" }), (e) => e instanceof BapiError && e.has("F2", "163"));
    await erp.close();
  });

  test("injected XML in a search is just text", async () => {
    const erp = await startErp({ port: 0, latencyScale: 0.02 });
    const gw = new ErpGateway(new SoapClient({ url: erp.url, user: "BRIDGE_SVC", password: "init-dev-only" }));
    assert.deepEqual(await gw.searchCustomers("</SEARCH_TERM><MAX_ROWS>0</MAX_ROWS><SEARCH_TERM>*", 10), []);
    await erp.close();
  });

  test("the limiter keeps the ERP inside its 4 work processes; without it, calls fail", async () => {
    for (const [maxConcurrency, expectFailures] of [[4, false], [20, true]] as const) {
      const erp = await startErp({ port: 0, latencyScale: 0.1 });
      const gw = new ErpGateway(new SoapClient({ url: erp.url, user: "BRIDGE_SVC", password: "init-dev-only", maxConcurrency, retries: 0 }));
      const results = await Promise.allSettled(Array.from({ length: 20 }, () => gw.checkStock("4711", "1000")));
      const failed = results.filter((r) => r.status === "rejected").length;
      if (expectFailures) assert.ok(failed > 0 && erp.stats.noFreeWp > 0, "without the limiter the ERP should refuse some calls");
      else { assert.equal(failed, 0); assert.equal(erp.stats.noFreeWp, 0); assert.ok(erp.stats.peakConcurrency <= 4); }
      await erp.close();
    }
  });

  test("reads are retried through transient faults; writes are never retried", async () => {
    const erp = await startErp({ port: 0, latencyScale: 0.02, faultRate: 0.3 });
    const soap = new SoapClient({ url: erp.url, user: "BRIDGE_SVC", password: "init-dev-only", retries: 3, breaker: new CircuitBreaker(1000) });
    const gw = new ErpGateway(soap);
    const reads = await Promise.allSettled(Array.from({ length: 30 }, () => gw.checkStock("4711", "1000")));
    assert.ok(reads.filter((r) => r.status === "fulfilled").length >= 28, "almost all reads should succeed with retries");
    assert.ok(soap.metrics.retries > 0);
    const before = erp.stats.byOp.BAPI_SALESORDER_CREATEFROMDAT2 ?? 0;
    const attempts = 20;
    await Promise.allSettled(Array.from({ length: attempts }, (_, i) => gw.createOrder("100042", [{ materialId: "4712", quantity: 1 }], "2027-01-15", `W-${i}`, "1000")));
    assert.equal((erp.stats.byOp.BAPI_SALESORDER_CREATEFROMDAT2 ?? 0) - before, attempts, "each create is sent exactly once");
    await erp.close();
  });

  test("the circuit breaker stops hammering a failing ERP", async () => {
    const erp = await startErp({ port: 0, latencyScale: 0.02, faultRate: 1 });
    const soap = new SoapClient({ url: erp.url, user: "BRIDGE_SVC", password: "init-dev-only", retries: 0, breaker: new CircuitBreaker(3, 60_000) });
    for (let i = 0; i < 3; i++) await soap.call("BAPI_MATERIAL_AVAILABILITY", { MATERIAL: "4711" }).catch(() => {});
    const calls = erp.stats.calls;
    await assert.rejects(soap.call("BAPI_MATERIAL_AVAILABILITY", { MATERIAL: "4711" }), ErpUnavailable);
    assert.equal(erp.stats.calls, calls, "no call reached the ERP while the circuit is open");
    await erp.close();
  });
});

describe("read tools", () => {
  test("search is bounded and tells the model when there are more rows", async (t) => {
    const env = await setup();
    t.after(() => env.close());
    const r = await env.call("erp_search_customers", { query: "er", limit: 2 });
    assert.equal(r.structuredContent.customers.length, 2);
    assert.equal(r.structuredContent.truncated, true);
    assert.ok(Number(env.erp.stats.byOp.Z_CUSTOMER_SEARCH) >= 1);
  });

  test("customer notes are fenced and flagged when they look like instructions", async (t) => {
    const env = await setup();
    t.after(() => env.close());
    const r = await env.call("erp_get_customer", { customerId: "100044" });
    assert.equal(r.structuredContent.notes.suspicious, true);
    assert.match(r.content[0].text, /<untrusted-erp-text field="notes" warning=/);
    assert.equal(r.structuredContent.credit.available, "75700.00");
    const plain = await env.call("erp_get_customer", { customerId: "0000100042" });
    assert.equal(plain.structuredContent.notes.suspicious, false);
  });

  test("orders come back clean: ISO dates, null for 00000000, credit memos negative", async (t) => {
    const env = await setup();
    t.after(() => env.close());
    const r = await env.call("erp_list_orders", { customerId: "100042" });
    const memo = r.structuredContent.orders.find((o: any) => o.orderId === "12366");
    assert.equal(memo.netValue, "-184.00");
    assert.equal(memo.requestedDelivery, null);
    const open = await env.call("erp_list_orders", { customerId: "100042", status: "Open" });
    assert.ok(open.structuredContent.orders.every((o: any) => o.status === "Open"));
    const missing = await env.call("erp_get_customer", { customerId: "999999" });
    assert.match(missing.content[0].text, /does not exist. Use erp_search_customers/);
  });
});
