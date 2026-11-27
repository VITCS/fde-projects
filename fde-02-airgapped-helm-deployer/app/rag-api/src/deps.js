// Clients for the three backing services. Every URL points INSIDE the cluster:
// there is no OpenAI key, no Hugging Face download, no telemetry endpoint.
import pg from "pg";

const env = (name, fallback) => {
  const v = process.env[name] ?? fallback;
  if (v === undefined) throw new Error(`Missing environment variable ${name}`);
  return v;
};

export const config = {
  port: Number(env("PORT", "8000")),
  qdrantUrl: env("QDRANT_URL", "http://localhost:6333"),
  qdrantApiKey: env("QDRANT_API_KEY", ""),
  collection: env("QDRANT_COLLECTION", "documents"),
  llmUrl: env("LLM_URL", "http://localhost:8080"),
  embedUrl: env("EMBED_URL", "http://localhost:8081"),
  maxTokens: Number(env("LLM_MAX_TOKENS", "256")),
};

// ---------- Postgres: the "system of record" for documents and audit ----------
export const db = new pg.Pool({
  host: env("PGHOST", "localhost"),
  port: Number(env("PGPORT", "5432")),
  user: env("PGUSER", "rag"),
  password: env("PGPASSWORD", ""),
  database: env("PGDATABASE", "rag"),
  max: 5,
  connectionTimeoutMillis: 5_000,
});

export async function migrate() {
  await db.query(`
    CREATE TABLE IF NOT EXISTS documents (
      id uuid PRIMARY KEY, source text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
    CREATE TABLE IF NOT EXISTS chunks (
      id uuid PRIMARY KEY, document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
      idx int NOT NULL, text text NOT NULL);
    CREATE TABLE IF NOT EXISTS queries (
      id bigserial PRIMARY KEY, question text NOT NULL, answer text NOT NULL,
      chunk_ids uuid[] NOT NULL, latency_ms int NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
  `);
}

// ---------- A small fetch wrapper: JSON in, JSON out, always with a timeout ----------
async function call(url, { method = "GET", body, headers = {}, timeoutMs = 60_000 } = {}) {
  const res = await fetch(url, {
    method,
    headers: { "content-type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(timeoutMs),
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${url} → ${res.status}: ${text.slice(0, 200)}`);
  // Not every endpoint speaks JSON (Qdrant's /readyz answers in plain text).
  const isJson = (res.headers.get("content-type") ?? "").includes("application/json");
  return isJson && text ? JSON.parse(text) : text;
}

// ---------- llama.cpp speaks the OpenAI API shape, but runs on our own pods ----------
export async function embed(texts) {
  const out = await call(`${config.embedUrl}/v1/embeddings`, { method: "POST", body: { input: texts, model: "embed" } });
  return out.data.sort((a, b) => a.index - b.index).map((d) => d.embedding);
}

export async function chat(messages) {
  const out = await call(`${config.llmUrl}/v1/chat/completions`, {
    method: "POST",
    body: { model: "chat", messages, temperature: 0, max_tokens: config.maxTokens },
    timeoutMs: 120_000, // CPU inference is slow; be patient
  });
  return out.choices[0].message.content.trim();
}

// ---------- Qdrant: the vector store (finds "chunks that mean something similar") ----------
const q = (path, opts = {}) =>
  call(`${config.qdrantUrl}${path}`, {
    ...opts,
    headers: config.qdrantApiKey ? { "api-key": config.qdrantApiKey } : {},
  });

export const qdrant = {
  async ensureCollection(dimension) {
    try {
      await q(`/collections/${config.collection}`);
    } catch (e) {
      if (!String(e.message).includes("404")) throw e;
      await q(`/collections/${config.collection}`, {
        method: "PUT",
        body: { vectors: { size: dimension, distance: "Cosine" } },
      });
    }
  },
  upsert: (points) => q(`/collections/${config.collection}/points?wait=true`, { method: "PUT", body: { points } }),
  remove: (ids) => q(`/collections/${config.collection}/points/delete?wait=true`, { method: "POST", body: { points: ids } }),
  async search(vector, limit) {
    const out = await q(`/collections/${config.collection}/points/query`, {
      method: "POST",
      body: { query: vector, limit, with_payload: true },
    });
    return out.result.points;
  },
};

/** Health of every dependency, for the readiness probe and for humans. */
export async function dependencyHealth() {
  const check = async (fn) => {
    try { await fn(); return "ok"; } catch (e) { return String(e.message).slice(0, 120); }
  };
  // All four checks run at the same time, so the probe answers quickly.
  const [postgres, qdrantStatus, llm, embedStatus] = await Promise.all([
    check(() => db.query("SELECT 1")),
    check(() => q("/readyz")),
    check(() => call(`${config.llmUrl}/health`, { timeoutMs: 3_000 })),
    check(() => call(`${config.embedUrl}/health`, { timeoutMs: 3_000 })),
  ]);
  return { postgres, qdrant: qdrantStatus, llm, embed: embedStatus };
}
