// A small, defensive SOAP 1.1 client for a fragile legacy system.
//
// The ERP has 4 work processes, falls over under load, and sometimes takes seconds.
// An AI agent, on the other hand, happily fires 20 tool calls in parallel and retries
// whatever fails. This file is the shock absorber between the two:
//
//   Limiter         never more than N calls in flight (N = the ERP's work processes)
//   CircuitBreaker  after repeated system failures, stop calling for a while
//   timeouts        every call has a deadline and honours cancellation
//   retries         ONLY for reads, ONLY for transient system errors, with backoff
//   sessions        a cookie-carrying session for CREATE + COMMIT in one LUW
import { XMLParser } from "fast-xml-parser";
import { log } from "../log.ts";

export interface BapiMessage { type: "S" | "W" | "E" | "A"; id: string; number: string; message: string }

/** A system-level failure (SOAP Fault, HTTP 5xx, timeout, connection lost). */
export class SoapFault extends Error {
  constructor(public code: string, message: string, public retryable: boolean, public uncertain = false) {
    super(message);
  }
}
/** A business error: HTTP 200, but the RETURN table contains TYPE "E" or "A". */
export class BapiError extends Error {
  constructor(public messages: BapiMessage[]) {
    super(messages.filter((m) => m.type === "E" || m.type === "A").map((m) => m.message).join("; "));
  }
  has(id: string, number: string) { return this.messages.some((m) => m.id === id && m.number === number); }
}
export class ErpBusy extends Error {}
export class ErpUnavailable extends Error {}

const ENV = "http://schemas.xmlsoap.org/soap/envelope/";
const NS = "urn:acme:erp:rfc:functions";
const parser = new XMLParser({ removeNSPrefix: true, ignoreAttributes: true, parseTagValue: false, trimValues: true, isArray: (n) => n === "item" });

export type SoapValue = string | number | SoapValue[] | { [k: string]: SoapValue };

/** XML-escape EVERYTHING that came from outside. `</SEARCH_TERM><MAX_ROWS>0` must stay text. */
export const xmlEscape = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;")
    // Characters XML 1.0 cannot carry at all (control chars) are dropped, not escaped.
    .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, "");

export function toXml(fields: Record<string, SoapValue>): string {
  return Object.entries(fields).map(([k, v]) => {
    if (!/^[A-Z][A-Z0-9_]*$/.test(k)) throw new Error(`invalid SOAP field name ${k}`);   // names are never user input
    if (Array.isArray(v)) return `<${k}>${v.map((row) => `<item>${toXml(row as Record<string, SoapValue>)}</item>`).join("")}</${k}>`;
    if (typeof v === "object") return `<${k}>${toXml(v)}</${k}>`;
    return `<${k}>${xmlEscape(String(v))}</${k}>`;
  }).join("");
}

export class Limiter {
  private active = 0;
  private queue: (() => void)[] = [];
  peak = 0;
  constructor(private max: number, private maxQueue: number) {}
  async run<T>(fn: () => Promise<T>, signal?: AbortSignal): Promise<T> {
    if (this.active >= this.max) {
      if (this.queue.length >= this.maxQueue) throw new ErpBusy("ERP request queue is full");
      await new Promise<void>((resolve, reject) => {
        const go = () => { signal?.removeEventListener("abort", abort); resolve(); };
        const abort = () => { this.queue = this.queue.filter((q) => q !== go); reject(signal!.reason); };
        signal?.addEventListener("abort", abort, { once: true });
        this.queue.push(go);
      });
    }
    this.active++;
    this.peak = Math.max(this.peak, this.active);
    try { return await fn(); } finally {
      this.active--;
      this.queue.shift()?.();
    }
  }
  get stats() { return { active: this.active, queued: this.queue.length, peak: this.peak }; }
}

export class CircuitBreaker {
  private failures = 0;
  private openUntil = 0;
  constructor(private threshold = 5, private coolDownMs = 15_000) {}
  check() {
    if (Date.now() < this.openUntil) throw new ErpUnavailable(`ERP circuit open for another ${Math.ceil((this.openUntil - Date.now()) / 1000)} s after repeated failures`);
  }
  success() { this.failures = 0; }
  failure() {
    if (++this.failures >= this.threshold) {
      this.openUntil = Date.now() + this.coolDownMs;
      this.failures = 0;
      log.warn("circuit breaker opened", { coolDownMs: this.coolDownMs });
    }
  }
}

/** One stateful ERP session (an "LUW"): CREATE and COMMIT must share the cookie. */
export class SoapSession { cookie?: string }

export interface SoapClientOptions {
  url: string; user: string; password: string;
  maxConcurrency?: number; maxQueue?: number; timeoutMs?: number; retries?: number;
  breaker?: CircuitBreaker;
}

export interface CallOptions { signal?: AbortSignal; session?: SoapSession; retry?: boolean; allowErrors?: boolean }

export interface CallResult { data: Record<string, any>; messages: BapiMessage[]; bytes: number }

export class SoapClient {
  readonly limiter: Limiter;
  readonly breaker: CircuitBreaker;
  readonly metrics = { calls: 0, retries: 0, faults: 0, timeouts: 0, busyRejected: 0, bytesIn: 0 };
  private auth: string;

  constructor(private o: SoapClientOptions) {
    this.limiter = new Limiter(o.maxConcurrency ?? 4, o.maxQueue ?? 100);
    this.breaker = o.breaker ?? new CircuitBreaker();
    this.auth = "Basic " + Buffer.from(`${o.user}:${o.password}`).toString("base64");
  }

  async call(op: string, params: Record<string, SoapValue>, opts: CallOptions = {}): Promise<CallResult> {
    const attempts = opts.retry ? 1 + (this.o.retries ?? 2) : 1;
    for (let attempt = 1; ; attempt++) {
      try {
        return await this.once(op, params, opts);
      } catch (e) {
        // Only reads ever get here with attempts > 1, so even an "uncertain" failure is safe to retry.
        const retryable = e instanceof SoapFault && e.retryable;
        if (!retryable || attempt >= attempts || opts.signal?.aborted) throw e;
        this.metrics.retries++;
        const backoff = 150 * 2 ** (attempt - 1) + Math.random() * 100;   // 150, 300 ms (+ jitter)
        log.debug("retrying ERP call", { op, attempt, backoff: Math.round(backoff) });
        await new Promise((r) => setTimeout(r, backoff));
      }
    }
  }

  private async once(op: string, params: Record<string, SoapValue>, opts: CallOptions): Promise<CallResult> {
    this.breaker.check();
    return this.limiter.run(async () => {
      this.metrics.calls++;
      const body = `<?xml version="1.0" encoding="utf-8"?><soapenv:Envelope xmlns:soapenv="${ENV}" xmlns:urn="${NS}">` +
        `<soapenv:Header/><soapenv:Body><urn:${op}>${toXml(params)}</urn:${op}></soapenv:Body></soapenv:Envelope>`;
      const timeout = AbortSignal.timeout(this.o.timeoutMs ?? 8_000);
      const signal = opts.signal ? AbortSignal.any([opts.signal, timeout]) : timeout;
      const headers: Record<string, string> = {
        "content-type": "text/xml; charset=utf-8",
        soapaction: `"${NS}:${op}"`,
        authorization: this.auth,
      };
      if (opts.session?.cookie) headers.cookie = opts.session.cookie;

      let res: Response;
      try {
        res = await fetch(this.o.url, { method: "POST", headers, body, signal });
      } catch (e) {
        if (opts.signal?.aborted) throw e;                   // the caller cancelled: not the ERP's fault
        this.breaker.failure();
        const timedOut = timeout.aborted;
        if (timedOut) this.metrics.timeouts++;
        // After a write was SENT, a lost response is "uncertain": the ERP may have done it.
        throw new SoapFault(timedOut ? "TIMEOUT" : "CONNECTION_LOST", `${op}: ${timedOut ? "timed out" : (e as Error).message}`, true, true);
      }
      const text = await res.text();
      this.metrics.bytesIn += Buffer.byteLength(text);
      const setCookie = res.headers.get("set-cookie");
      if (setCookie && opts.session) opts.session.cookie = setCookie.split(";")[0];

      if (res.status === 401) throw new SoapFault("LOGON_FAILED", "ERP rejected the service user's credentials", false);
      const doc = parser.parse(text);
      const fault = doc?.Envelope?.Body?.Fault;
      if (fault || !res.ok) {
        this.metrics.faults++;
        const code = String(fault?.faultstring ?? `HTTP_${res.status}`);
        const detail = fault?.detail ? String(Object.values(fault.detail)[0]) : text.slice(0, 200);
        const retryable = code === "RFC_ERROR_SYSTEM_FAILURE" || res.status >= 500;
        if (retryable) this.breaker.failure();
        throw new SoapFault(code, detail, retryable);
      }
      this.breaker.success();
      const data = doc?.Envelope?.Body?.[`${op}Response`] ?? {};
      const raw = data.RETURN?.item ?? (data.RETURN && typeof data.RETURN === "object" ? [data.RETURN] : []);
      const messages: BapiMessage[] = raw
        .map((r: any) => ({ type: r.TYPE, id: r.ID ?? "", number: r.NUMBER ?? "", message: r.MESSAGE ?? "" }))
        .filter((m: BapiMessage) => m.message);
      // The classic trap: HTTP 200 with an error inside.
      if (!opts.allowErrors && messages.some((m) => m.type === "E" || m.type === "A")) throw new BapiError(messages);
      return { data, messages, bytes: Buffer.byteLength(text) };
    }, opts.signal);
  }
}
