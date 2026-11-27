// Translating 15-year-old ERP conventions into JSON an AI model (and a human) can read.
// Every function here exists because getting it wrong is a real, common bug.

/** "ALPHA conversion": numeric IDs are stored zero-padded. "100042" → "0000100042". */
export function toKunnr(id: string): string {
  const t = id.trim();
  return /^\d{1,10}$/.test(t) ? t.padStart(10, "0") : t.toUpperCase();
}
export const fromKunnr = (k: string) => (/^\d+$/.test(k) ? k.replace(/^0+(?=\d)/, "") : k);

/** Material numbers: numeric ones padded to 18, alphanumeric ones upper-cased as-is. */
export function toMatnr(id: string): string {
  const t = id.trim();
  return /^\d{1,18}$/.test(t) ? t.padStart(18, "0") : t.toUpperCase();
}
export const fromMatnr = fromKunnr;
export const toVbeln = (id: string) => (/^\d{1,10}$/.test(id.trim()) ? id.trim().padStart(10, "0") : id.trim());
export const fromVbeln = fromKunnr;

/** "20261105" → "2026-11-05"; "00000000" or "" → null (the ERP's way of saying "no date"). */
export function parseDate(d: string | undefined): string | null {
  if (!d || /^0+$/.test(d)) return null;
  if (!/^\d{8}$/.test(d)) throw new Error(`unexpected ERP date ${d}`);
  return `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}`;
}
export const toSapDate = (iso: string) => iso.replace(/-/g, "");

/**
 * "184.00-" → "-184.00". Money stays a decimal STRING: 0.1 + 0.2 !== 0.3 in floating point,
 * and an agent summing invoices must not invent cents.
 */
export function parseAmount(a: string | undefined): string {
  const s = (a ?? "").trim();
  if (!s) return "0.00";
  const negative = s.endsWith("-");
  const digits = negative ? s.slice(0, -1) : s;
  if (!/^\d+(\.\d+)?$/.test(digits)) throw new Error(`unexpected ERP amount ${a}`);
  return negative ? `-${digits}` : digits;
}

export const parseQty = (q: string | undefined) => Number((q ?? "0").replace(/-$/, "")) * ((q ?? "").endsWith("-") ? -1 : 1);
export const flag = (x: string | undefined) => x === "X";

/** Exact decimal subtraction on 2-decimal money strings, via integer cents. */
export function subtractMoney(a: string, b: string): string {
  const cents = (s: string) => Math.round(Number(s) * 100);
  const r = cents(a) - cents(b);
  return (r < 0 ? "-" : "") + (Math.abs(r) / 100).toFixed(2);
}
