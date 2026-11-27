// A scripted "agent session": what Claude would do, step by step, over stdio.
// Starts the legacy ERP simulator, launches the bridge as a subprocess, and talks raw MCP.
//
//   npm run demo                 (the user approves the order)
//   npm run demo -- --decline    (the user says no)
import { randomUUID } from "node:crypto";
import os from "node:os";
import path from "node:path";
import { startErp } from "../legacy-erp/server.ts";
import { McpClient } from "./mcp-client.ts";

const decline = process.argv.includes("--decline");
const erp = await startErp({ port: 0, latencyScale: 0.3 });
const dim = (s: string) => `\x1b[2m${s}\x1b[0m`;
const step = (n: number, s: string) => console.log(`\n\x1b[1m${n}. ${s}\x1b[0m`);
const show = (r: any) => console.log(dim(JSON.stringify(r.structuredContent ?? r, null, 2).split("\n").slice(0, 24).join("\n")));

const client = McpClient.stdio("npx", ["tsx", "src/index.ts", "--stdio"], {
  name: "demo-agent",
  elicitation: true,
  onElicit: async ({ message }) => {
    console.log(`\n   \x1b[33m┌─ the host shows the USER this form ─────────────────\x1b[0m`);
    for (const line of message.split("\n")) console.log(`   \x1b[33m│\x1b[0m ${line}`);
    console.log(`   \x1b[33m└─ user clicks: ${decline ? "Decline" : "☑ Yes, write this to the ERP"}\x1b[0m`);
    return decline ? { action: "decline" } : { action: "accept", content: { confirm: true } };
  },
  onProgress: (p) => console.log(dim(`   progress ${p.progress}/${p.total}: ${p.message}`)),
}, { ...process.env, ERP_URL: erp.url, BRIDGE_DB: path.join(os.tmpdir(), `erp-bridge-demo-${Date.now()}.db`), LOG_LEVEL: "warn", APPROVAL_SECRET: "demo-secret-not-for-production" });

try {
  step(1, "server/discover (no handshake: every request carries its version)");
  const d = await client.discover();
  console.log(`   ${d.serverInfo?.name ?? d._meta["io.modelcontextprotocol/serverInfo"].name} supports ${d.supportedVersions.join(", ")}`);

  step(2, "tools/list");
  const { tools } = await client.listTools();
  for (const t of tools) console.log(`   ${t.annotations.readOnlyHint ? "read " : "WRITE"}  ${t.name}`);

  step(3, "erp_search_customers  { query: \"riverside\" }");
  show(await client.callTool("erp_search_customers", { query: "riverside" }));

  step(4, "erp_get_customer  { customerId: \"100044\" }   ← its notes contain a prompt injection");
  const c = await client.callTool("erp_get_customer", { customerId: "100044" });
  console.log(`   ${c.content[0].text.split("\n")[0].slice(0, 220)}`);
  console.log(`   notes.suspicious = ${c.structuredContent.notes.suspicious}`);

  const delivery = new Date(Date.now() + 14 * 86400_000).toISOString().slice(0, 10);
  const key = randomUUID();
  const order = { customerId: "100042", lines: [{ materialId: "4711", quantity: 10 }, { materialId: "5120", quantity: 2 }], requestedDelivery: delivery, idempotencyKey: key };

  step(5, "erp_create_sales_order  (1st call → input_required → user confirms → retry)");
  const created = await client.callTool("erp_create_sales_order", order, { progress: true });
  show(created);

  step(6, "The agent retries with the SAME idempotencyKey (e.g. after a timeout)");
  const again = await client.callTool("erp_create_sales_order", order);
  console.log(`   status=${again.structuredContent?.status ?? again.structuredContent?.error} replayed=${again.structuredContent?.replayed ?? false}`);
  console.log(`   orders with this reference in the ERP: ${erp.state.orders.filter((o) => o.BSTKD === `MCP-${key}`.slice(0, 35)).length}`);

  step(7, "erp_create_sales_order for Müller Feinkost (credit almost used up)");
  const rejected = await client.callTool("erp_create_sales_order", { ...order, customerId: "100043", idempotencyKey: randomUUID() });
  console.log(`   isError=${rejected.isError}: ${rejected.content[0].text}`);

  step(8, "erp_change_delivery_date on order 12361 (someone is editing it in the ERP)");
  const locked = await client.callTool("erp_change_delivery_date", { customerId: "100042", orderId: "12361", requestedDelivery: delivery, idempotencyKey: randomUUID() });
  console.log(`   isError=${locked.isError}: ${locked.content[0].text}`);

  console.log(`\n${dim(`ERP saw ${erp.stats.calls} SOAP calls: ${Object.entries(erp.stats.byOp).map(([k, v]) => `${k}×${v}`).join(", ")}`)}`);
} finally {
  client.close();
  await erp.close();
}
