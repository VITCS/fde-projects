// In-cluster proofs, run by `helm test`:
//   node src/selftest.js egress   → every attempt to reach the internet MUST fail
//   node src/selftest.js smoke    → the RAG pipeline works end to end, fully offline
import net from "node:net";

const mode = process.argv[2];

/** Try to open a TCP connection. Resolves "connected", or the reason it failed. */
function tryConnect(host, port, timeoutMs = 4_000) {
  return new Promise((resolve) => {
    const socket = net.connect({ host, port });
    const done = (result) => { socket.destroy(); resolve(result); };
    socket.setTimeout(timeoutMs, () => done("blocked (timeout)"));
    socket.once("connect", () => done("CONNECTED"));
    socket.once("error", (e) => done(`blocked (${e.code})`));
  });
}

async function egress() {
  // Some policy engines (e.g. kindnet's) take a moment to program a brand-new
  // pod. Wait, so we test the steady state — the first seconds of a pod's life
  // are covered by the NETWORK layer (no gateways) and by "strict" mode on EKS.
  const delay = Number(process.env.EGRESS_TEST_DELAY_SECONDS ?? 0);
  if (delay > 0) await new Promise((r) => setTimeout(r, delay * 1000));
  const targets = [
    ["1.1.1.1", 443, "public IP (Cloudflare)"],
    ["8.8.8.8", 53, "public DNS (Google)"],
    ["huggingface.co", 443, "model hub"],
    ["registry-1.docker.io", 443, "Docker Hub"],
    ["api.openai.com", 443, "public LLM API"],
    ["kubernetes.default.svc", 443, "Kubernetes API (lateral movement)"],
  ];
  let leaks = 0;
  for (const [host, port, why] of targets) {
    const result = await tryConnect(host, port);
    if (result === "CONNECTED") leaks++;
    console.log(`${result === "CONNECTED" ? "✖ LEAK " : "✔ "} ${host}:${port} — ${why} → ${result}`);
  }
  if (leaks) { console.error(`\n${leaks} destination(s) reachable. The air gap is NOT closed.`); process.exit(1); }
  console.log("\nAll outbound destinations blocked. Zero public egress confirmed.");
}

async function smoke() {
  const base = process.env.RAG_URL ?? "http://localhost:8000";
  const post = async (path, body) => {
    const r = await fetch(`${base}${path}`, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(body), signal: AbortSignal.timeout(180_000),
    });
    if (!r.ok) throw new Error(`${path} → ${r.status} ${await r.text()}`);
    return r.json();
  };
  const fact = `Acme Bank rotates the vault master key every 90 days. Test run ${Date.now()}.`;
  const doc = await post("/documents", { text: fact, source: "helm-test" });
  console.log(`✔ stored document ${doc.id} (${doc.chunks} chunk)`);
  try {
    const res = await post("/ask", { question: "How often does Acme Bank rotate the vault master key?", k: 3 });
    console.log(`✔ answer in ${res.latencyMs} ms: ${res.answer}`);
    if (!res.sources.some((s) => s.documentId === doc.id)) throw new Error("retrieval did not return the document we just stored");
    if (!res.answer) throw new Error("empty answer from the LLM");
    console.log("✔ retrieval found the right document; the LLM answered — all inside the cluster.");
  } finally {
    // Clean up, so re-running `helm test` never finds an older copy of the same fact.
    await fetch(`${base}/documents/${doc.id}`, { method: "DELETE" });
    console.log(`✔ deleted test document ${doc.id}`);
  }
}

const run = { egress, smoke }[mode];
if (!run) { console.error("usage: node src/selftest.js <egress|smoke>"); process.exit(2); }
run().catch((e) => { console.error(`✖ ${e.message}`); process.exit(1); });
