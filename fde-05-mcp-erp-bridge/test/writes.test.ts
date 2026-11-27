// Safe writes: approval through multi round-trip requests, every way to abuse it,
// idempotency, and reconciliation after a lost response.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { afterEach, beforeEach, describe, test } from "node:test";
import { alice, future, setup, viewer, type Env } from "./helpers.ts";

let env: Env;
beforeEach(async () => { env = await setup(); });
afterEach(async () => { await env.close(); });

const order = (over: Record<string, unknown> = {}) => ({
  customerId: "100042", lines: [{ materialId: "4711", quantity: 10 }], requestedDelivery: future(), idempotencyKey: randomUUID(), ...over,
});
const ordersFor = (ref: string) => env.erp.state.orders.filter((o) => o.BSTKD === ref);
const accept = { confirm_write: { action: "accept", content: { confirm: true } } };

/** First call: expect input_required. */
async function ask(args: Record<string, unknown>) {
  const r = await env.call("erp_create_sales_order", args);
  assert.equal(r.resultType, "input_required", JSON.stringify(r));
  return r;
}

describe("approval via multi round-trip (modern client with elicitation)", () => {
  test("first call asks the USER and writes nothing; confirming creates exactly one order", async () => {
    const args = order();
    const first = await ask(args);
    const form = first.inputRequests.confirm_write;
    assert.equal(form.method, "elicitation/create");
    assert.match(form.params.message, /10 × Rye flour 25 kg .* = 184\.00 EUR/);
    assert.equal(form.params.requestedSchema.properties.confirm.type, "boolean");
    assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 0);

    const done = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.equal(done.structuredContent.status, "created");
    assert.equal(done.structuredContent.netValue, "184.00");
    assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 1);
    const outcomes = (env.store.recentAudit() as any[]).map((a) => a.outcome);
    assert.deepEqual(outcomes.slice(0, 2), ["written", "approval_requested"]);
  });

  test("declining (or not ticking confirm) writes nothing", async () => {
    for (const answer of [{ action: "decline" }, { action: "accept", content: { confirm: false } }, { action: "cancel" }]) {
      const args = order();
      const first = await ask(args);
      const r = await env.call("erp_create_sales_order", args, { extra: { inputResponses: { confirm_write: answer }, requestState: first.requestState } });
      assert.equal(r.structuredContent.status, "cancelled");
      assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 0);
    }
  });

  test("a tampered requestState is rejected", async () => {
    const args = order();
    const first = await ask(args);
    const [body, sig] = first.requestState.split(".");
    const claims = JSON.parse(Buffer.from(body, "base64url").toString());
    claims.p = "alice"; claims.e = Date.now() + 999_999_999;
    const forged = `${Buffer.from(JSON.stringify(claims)).toString("base64url")}.${sig}`;
    const r = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: forged } });
    assert.equal(r.isError, true);
    assert.match(r.content[0].text, /signature is invalid/);
  });

  test("the agent can't change the arguments after the user approved", async () => {
    const args = order();
    const first = await ask(args);
    const r = await env.call("erp_create_sales_order", { ...args, lines: [{ materialId: "4711", quantity: 400 }] },
      { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.equal(r.isError, true);
    assert.match(r.content[0].text, /arguments changed after the user approved/);
  });

  test("another user can't redeem my approval", async () => {
    const args = order();
    const first = await ask(args);
    const bob = { user: "bob", scopes: new Set(["erp:read", "erp:write"]) };
    const r = await env.call("erp_create_sales_order", args, { principal: bob, extra: { inputResponses: accept, requestState: first.requestState } });
    assert.match(r.content[0].text, /different user/);
  });

  test("an expired approval is rejected", async () => {
    await env.close();
    env = await setup({}, (c) => { c.approvalTtlMs = 1; });
    const args = order();
    const first = await ask(args);
    await new Promise((r) => setTimeout(r, 10));
    const r = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.match(r.content[0].text, /expired/);
  });

  test("if the ERP's answer changed since approval (price), the user must approve again", async () => {
    const args = order();
    const first = await ask(args);
    env.erp.state.materials.find((m) => m.MATNR.endsWith("4711"))!.PRICE = 19.9;
    const r = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.equal(r.structuredContent.code, "approval_stale");
    assert.match(r.content[0].text, /184\.00 EUR → 199\.00 EUR/);
  });

  test("business errors stop at the preview: the user is never asked", async () => {
    const credit = await env.call("erp_create_sales_order", order({ customerId: "100043", lines: [{ materialId: "4711", quantity: 20 }] }));
    assert.equal(credit.isError, true);
    assert.match(credit.content[0].text, /Credit limit exceeded/);
    const blocked = await env.call("erp_create_sales_order", order({ customerId: "100045" }));
    assert.match(blocked.content[0].text, /blocked for sales orders/);
    const locked = await env.call("erp_change_delivery_date", { customerId: "100042", orderId: "12361", requestedDelivery: future(), idempotencyKey: randomUUID() });
    assert.match(locked.content[0].text, /being processed by JSMITH/);
  });
});

describe("idempotency and reconciliation", () => {
  test("retrying with the same idempotencyKey returns the first result and never writes twice", async () => {
    const args = order();
    const first = await ask(args);
    const a = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    const b = await env.call("erp_create_sales_order", args);                       // a blind retry, no approval at all
    const c = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.equal(b.structuredContent.replayed, true);
    assert.equal(b.structuredContent.orderId, a.structuredContent.orderId);
    assert.equal(c.structuredContent.orderId, a.structuredContent.orderId);
    assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 1);
  });

  test("the same key with different arguments is a conflict", async () => {
    const args = order();
    const first = await ask(args);
    await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    const r = await env.call("erp_create_sales_order", { ...args, lines: [{ materialId: "4712", quantity: 1 }] });
    assert.equal(r.structuredContent.code, "idempotency_conflict");
  });

  test("response lost after COMMIT: the bridge looks the order up instead of guessing", async () => {
    const args = order();
    const first = await ask(args);
    env.erp.dropResponseAfter("BAPI_TRANSACTION_COMMIT");     // the ERP saves it; the bridge never hears back
    const r = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.equal(r.structuredContent.status, "created");
    assert.equal(r.structuredContent.reconciled, true);
    assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 1);
    const again = await env.call("erp_create_sales_order", args);
    assert.equal(again.structuredContent.replayed, true);
    assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 1);
  });

  test("a write that failed cleanly frees the key, but its approval can't be replayed", async () => {
    const args = order();
    const first = await ask(args);
    env.erp.faultNext("BAPI_SALESORDER_CREATEFROMDAT2");       // a clean system error: nothing was written
    const failed = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.equal(failed.structuredContent.code, "system_error");
    const replay = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: first.requestState } });
    assert.equal(replay.structuredContent.code, "approval_replayed");
    const fresh = await ask(args);                              // the key is free again: a NEW approval works
    const ok = await env.call("erp_create_sales_order", args, { extra: { inputResponses: accept, requestState: fresh.requestState } });
    assert.equal(ok.structuredContent.status, "created");
    assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 1);
  });

  test("an approval works once (single-use nonce), even with a valid signature", async () => {
    const issued = env.server["deps"].approvals.issue("alice", "erp_create_sales_order", { a: 1 }, "f");
    assert.equal(env.store.redeem(issued.claims.n, issued.claims.e), true);
    assert.equal(env.store.redeem(issued.claims.n, issued.claims.e), false);
  });
});

describe("clients that can't ask the user, and permissions", () => {
  test("no elicitation → preview + approval token; the token only fits the exact arguments", async () => {
    const args = order();
    const preview = await env.call("erp_create_sales_order", args, { caps: {} });
    assert.equal(preview.resultType, "complete");
    assert.equal(preview.structuredContent.status, "approval_required");
    assert.equal(ordersFor(`MCP-${args.idempotencyKey}`.slice(0, 35)).length, 0);
    const token = preview.structuredContent.approvalToken;
    const swapped = await env.call("erp_create_sales_order", { ...args, customerId: "100048", approvalToken: token }, { caps: {} });
    assert.match(swapped.content[0].text, /arguments changed/);
    const done = await env.call("erp_create_sales_order", { ...args, approvalToken: token }, { caps: {} });
    assert.equal(done.structuredContent.status, "created");
  });

  test("LEGACY_WRITES=deny refuses writes from clients that can't ask the user", async () => {
    await env.close();
    env = await setup({}, (c) => { c.legacyWrites = "deny"; });
    const r = await env.call("erp_create_sales_order", order(), { caps: {} });
    assert.equal(r.structuredContent.code, "approval_unsupported");
  });

  test("a read-only user can read but not write", async () => {
    assert.equal((await env.call("erp_get_customer", { customerId: "100042" }, { principal: viewer })).isError, undefined);
    const w = await env.call("erp_create_sales_order", order(), { principal: viewer });
    assert.equal(w.structuredContent.code, "forbidden");
    assert.ok((env.store.recentAudit() as any[]).some((a) => a.outcome === "forbidden" && a.principal === "viewer"));
    void alice;
  });

  test("a looping agent is rate limited", async () => {
    await env.close();
    env = await setup({}, (c) => { c.rateLimitPerMinute = 3; });
    for (let i = 0; i < 3; i++) await env.call("erp_check_stock", { materialId: "4711" });
    assert.equal((await env.call("erp_check_stock", { materialId: "4711" })).structuredContent.code, "rate_limited");
  });
});
