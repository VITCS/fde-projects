// Human approval for writes, carried in MCP's multi round-trip `requestState`.
//
// The spec: requestState is ATTACKER-CONTROLLED (it travels through the client). If it
// influences authorization or business logic, its integrity MUST be protected, and it
// SHOULD be bound to the principal, expire quickly, and identify the original request.
// So the token is an HMAC-signed claim set:
//
//   p  principal          another user can't redeem my approval
//   t  tool               an approval for "change date" can't create an order
//   d  arguments digest   the agent can't approve 1 crate and then send 100
//   f  fingerprint        what the human SAW (e.g. the simulated total)
//   n  nonce              single use, enforced in the Store
//   e  expiry             5 minutes by default
import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";

export interface ApprovalClaims { v: 1; p: string; t: string; d: string; f: string; n: string; e: number }

export class ApprovalError extends Error {}

/** Stable JSON: object keys sorted, so {a,b} and {b,a} hash the same. */
export function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value as object).sort().map((k) => `${JSON.stringify(k)}:${canonical((value as Record<string, unknown>)[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

export const digest = (value: unknown) => createHash("sha256").update(canonical(value)).digest("base64url");

export class Approvals {
  constructor(private secret: Buffer, private ttlMs: number) {}

  issue(principal: string, tool: string, args: unknown, fingerprint: string): { token: string; claims: ApprovalClaims } {
    const claims: ApprovalClaims = { v: 1, p: principal, t: tool, d: digest(args), f: fingerprint, n: randomBytes(16).toString("base64url"), e: Date.now() + this.ttlMs };
    const body = Buffer.from(JSON.stringify(claims)).toString("base64url");
    return { token: `${body}.${this.sign(body)}`, claims };
  }

  verify(token: unknown, principal: string, tool: string, args: unknown): ApprovalClaims {
    if (typeof token !== "string" || token.length > 2048) throw new ApprovalError("missing or malformed approval");
    const [body, sig] = token.split(".");
    if (!body || !sig) throw new ApprovalError("malformed approval");
    const expected = Buffer.from(this.sign(body));
    const given = Buffer.from(sig);
    if (expected.length !== given.length || !timingSafeEqual(expected, given)) throw new ApprovalError("approval signature is invalid (tampered or from another server)");
    const c = JSON.parse(Buffer.from(body, "base64url").toString()) as ApprovalClaims;
    if (c.v !== 1) throw new ApprovalError("unknown approval version");
    if (Date.now() > c.e) throw new ApprovalError("approval expired: ask the user again");
    if (c.p !== principal) throw new ApprovalError("approval belongs to a different user");
    if (c.t !== tool) throw new ApprovalError("approval was issued for a different tool");
    if (c.d !== digest(args)) throw new ApprovalError("arguments changed after the user approved them");
    return c;
  }

  private sign(body: string) {
    return createHmac("sha256", this.secret).update(body).digest("base64url");
  }
}
