// Durable server-side state, in SQLite (node:sqlite, built into Node 22.13+).
//
// MCP 2026-07-28 is stateless at the PROTOCOL level, but safe writes still need memory:
//   idempotency  the same idempotencyKey twice → the same result, never a second order
//   redeemed     an approval can be used at most once (the spec says single-use MUST be
//                enforced server-side; a signed token alone can be replayed until it expires)
//   audit        who did what, through which client, with which ERP document numbers
import { DatabaseSync } from "node:sqlite";
import fs from "node:fs";
import path from "node:path";

export type IdemState =
  | { state: "new" }
  | { state: "replay"; result: unknown }
  | { state: "pending"; reference: string; ageMs: number }
  | { state: "conflict" };

export class Store {
  private db: DatabaseSync;

  constructor(file: string) {
    if (file !== ":memory:") fs.mkdirSync(path.dirname(file), { recursive: true });
    this.db = new DatabaseSync(file);
    this.db.exec(`
      PRAGMA journal_mode = WAL;
      CREATE TABLE IF NOT EXISTS idempotency (
        principal TEXT NOT NULL, key TEXT NOT NULL, request_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending', 'done')),
        reference TEXT NOT NULL DEFAULT '', result TEXT, created_at INTEGER NOT NULL,
        PRIMARY KEY (principal, key));
      CREATE TABLE IF NOT EXISTS redeemed (nonce TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, principal TEXT NOT NULL, client TEXT,
        tool TEXT NOT NULL, args_hash TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT);`);
  }

  /** Look up a key. "conflict" = same key, different arguments (a client bug, or an attack). */
  check(principal: string, key: string, hash: string): IdemState {
    const row = this.db.prepare("SELECT request_hash, status, reference, result, created_at FROM idempotency WHERE principal = ? AND key = ?")
      .get(principal, key) as { request_hash: string; status: string; reference: string; result: string; created_at: number } | undefined;
    if (!row) return { state: "new" };
    if (row.request_hash !== hash) return { state: "conflict" };
    if (row.status === "done") return { state: "replay", result: JSON.parse(row.result) };
    return { state: "pending", reference: row.reference, ageMs: Date.now() - row.created_at };
  }

  /** Claim the key BEFORE calling the ERP. The primary key makes a concurrent duplicate fail here. */
  begin(principal: string, key: string, hash: string, reference: string): boolean {
    try {
      this.db.prepare("INSERT INTO idempotency (principal, key, request_hash, status, reference, created_at) VALUES (?, ?, ?, 'pending', ?, ?)")
        .run(principal, key, hash, reference, Date.now());
      return true;
    } catch {
      return false;
    }
  }

  complete(principal: string, key: string, result: unknown) {
    this.db.prepare("UPDATE idempotency SET status = 'done', result = ? WHERE principal = ? AND key = ?").run(JSON.stringify(result), principal, key);
  }

  /** The ERP definitely did NOT do it: free the key so a retry can try again. */
  release(principal: string, key: string) {
    this.db.prepare("DELETE FROM idempotency WHERE principal = ? AND key = ? AND status = 'pending'").run(principal, key);
  }

  /** Mark an approval nonce as used. Returns false if it was already used. */
  redeem(nonce: string, expiresAt: number): boolean {
    this.db.prepare("DELETE FROM redeemed WHERE expires_at < ?").run(Date.now());
    try {
      this.db.prepare("INSERT INTO redeemed (nonce, expires_at) VALUES (?, ?)").run(nonce, expiresAt);
      return true;
    } catch {
      return false;
    }
  }

  audit(e: { principal: string; client?: string; tool: string; argsHash: string; outcome: string; detail?: unknown }) {
    this.db.prepare("INSERT INTO audit (at, principal, client, tool, args_hash, outcome, detail) VALUES (?, ?, ?, ?, ?, ?, ?)")
      .run(new Date().toISOString(), e.principal, e.client ?? null, e.tool, e.argsHash, e.outcome, e.detail === undefined ? null : JSON.stringify(e.detail));
  }

  recentAudit(limit = 20) {
    return this.db.prepare("SELECT at, principal, client, tool, outcome, detail FROM audit ORDER BY id DESC LIMIT ?").all(limit);
  }

  close() { this.db.close(); }
}
