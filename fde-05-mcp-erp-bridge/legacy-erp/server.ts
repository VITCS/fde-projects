// A simulator of a 15-year-old on-prem ERP exposing SAP-style BAPIs over SOAP 1.1.
// It is deliberately awkward, the way real legacy systems are:
//
//  * HTTP 200 does NOT mean success: business errors come back in a RETURN table
//    (TYPE "E"), only system errors are SOAP Faults.
//  * IDs are zero-padded (customer "100042" does not exist, "0000100042" does).
//  * Dates are YYYYMMDD and "00000000" means "no date". Negative amounts are "184.00-".
//  * Booleans are "X" or "". Numbers are strings.
//  * Only 4 work processes: a 5th concurrent call gets "no free work process".
//  * Writes are not saved until a separate BAPI_TRANSACTION_COMMIT call in the SAME
//    stateful session (cookie sap-contextid). Uncommitted work is rolled back after 60 s.
//  * Some documents are locked by other users.
//  * MAX_ROWS = 0 means "return everything" (slowly).
//
// Run standalone: npm run erp   (or import startErp() in tests).
import http from "node:http";
import { randomBytes } from "node:crypto";
import { XMLParser } from "fast-xml-parser";
import { seed, type ErpState, type Order } from "./data.ts";

export interface ErpOptions {
  port?: number;
  latencyScale?: number;     // 1 = realistic (150-900 ms), 0.02 for fast tests
  faultRate?: number;        // probability of a random SYSTEM_FAILURE fault
  workProcesses?: number;    // concurrent calls the ERP can serve
  user?: string;
  password?: string;
}

export interface ErpHandle {
  url: string;
  state: ErpState;
  stats: { calls: number; peakConcurrency: number; noFreeWp: number; faults: number; byOp: Record<string, number> };
  /** Test hook: process the next call to `op` normally, then drop the connection (a timeout after success). */
  dropResponseAfter(op: string): void;
  /** Test hook: the next call to `op` fails with a SOAP Fault before doing anything. */
  faultNext(op: string): void;
  close(): Promise<void>;
}

const NS = "urn:acme:erp:rfc:functions";
const parser = new XMLParser({
  removeNSPrefix: true,      // <urn:Z_CUSTOMER_SEARCH> → Z_CUSTOMER_SEARCH
  ignoreAttributes: true,
  parseTagValue: false,      // keep "0000100042" a string; never turn it into the number 100042
  trimValues: true,
  isArray: (name) => name === "item",
});

const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const amount = (n: number) => (n < 0 ? `${Math.abs(n).toFixed(2)}-` : n.toFixed(2));
const qty = (n: number) => n.toFixed(3);
const today = () => new Date().toISOString().slice(0, 10).replace(/-/g, "");

type Value = string | number | Record<string, unknown>[] | Record<string, unknown>;
function toXml(fields: Record<string, Value>): string {
  return Object.entries(fields).map(([k, v]) => {
    if (Array.isArray(v)) return `<${k}>${v.map((row) => `<item>${toXml(row as Record<string, Value>)}</item>`).join("")}</${k}>`;
    if (typeof v === "object") return `<${k}>${toXml(v as Record<string, Value>)}</${k}>`;
    return `<${k}>${esc(String(v))}</${k}>`;
  }).join("");
}

const envelope = (op: string, fields: Record<string, Value>) =>
  `<?xml version="1.0" encoding="utf-8"?><soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/">` +
  `<soap-env:Header/><soap-env:Body><n0:${op}Response xmlns:n0="${NS}">${toXml(fields)}</n0:${op}Response></soap-env:Body></soap-env:Envelope>`;

const fault = (code: string, text: string) =>
  `<?xml version="1.0" encoding="utf-8"?><soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/"><soap-env:Body>` +
  `<soap-env:Fault><faultcode>soap-env:Server</faultcode><faultstring>${esc(code)}</faultstring><detail><${code}>${esc(text)}</${code}></detail></soap-env:Fault></soap-env:Body></soap-env:Envelope>`;

const ret = (type: "S" | "W" | "E" | "A", id: string, number: string, message: string) => ({ TYPE: type, ID: id, NUMBER: number, MESSAGE: message });
const list = <T>(v: T | T[] | undefined): T[] => (v === undefined || v === "" ? [] : Array.isArray(v) ? v : [v]);

interface Pending { orders: Order[]; changes: { vbeln: string; vdatu: string }[]; expires: number }

export function startErp(opts: ErpOptions = {}): Promise<ErpHandle> {
  const o = { port: 8090, latencyScale: 1, faultRate: 0, workProcesses: 4, user: "BRIDGE_SVC", password: "init-dev-only", ...opts };
  const state = seed();
  const stats: ErpHandle["stats"] = { calls: 0, peakConcurrency: 0, noFreeWp: 0, faults: 0, byOp: {} };
  const contexts = new Map<string, Pending>();     // stateful sessions (sap-contextid)
  const dropAfter = new Set<string>();
  const faultOnce = new Set<string>();
  let active = 0;

  const sleep = (base: number, jitter: number) => new Promise((r) => setTimeout(r, (base + Math.random() * jitter) * o.latencyScale));

  // ── the business logic of each "function module" ──
  const findCustomer = (id: string) => state.customers.find((c) => c.KUNNR === id);
  const findMaterial = (id: string) => state.materials.find((m) => m.MATNR === id);

  function simulate(p: Record<string, any>) {
    const partner = list(p.ORDER_PARTNERS?.item).find((x: any) => x.PARTN_ROLE === "AG");
    const customer = partner ? findCustomer(partner.PARTN_NUMB) : undefined;
    const items = list(p.ORDER_ITEMS_IN?.item);
    const RETURN: ReturnType<typeof ret>[] = [];
    if (!customer) return { RETURN: [ret("E", "V1", "382", `Sold-to party ${partner?.PARTN_NUMB ?? ""} does not exist`)] };
    if (customer.SPERR === "X") RETURN.push(ret("E", "VP", "201", `Customer ${customer.KUNNR} is blocked for sales orders`));
    const out = items.map((it: any, i: number) => {
      const m = findMaterial(it.MATERIAL);
      const q = Number(it.REQ_QTY);
      if (!m) { RETURN.push(ret("E", "V1", "076", `Material ${it.MATERIAL} does not exist`)); return null; }
      if (!(q > 0)) { RETURN.push(ret("E", "V1", "319", `Enter a positive quantity for item ${(i + 1) * 10}`)); return null; }
      const plant = p.ORDER_HEADER_IN?.PLANT || "1000";
      const avail = (m.STOCK[plant] ?? 0) >= q;
      if (!avail) RETURN.push(ret("W", "V1", "501", `Only ${qty(m.STOCK[plant] ?? 0)} of ${m.MAKTX} available in plant ${plant}`));
      return { ITM_NUMBER: String((i + 1) * 10).padStart(6, "0"), MATERIAL: m.MATNR, SHORT_TEXT: m.MAKTX, REQ_QTY: qty(q), NET_VALUE: amount(m.PRICE * q), CURRENCY: customer.WAERS, AVAIL: avail ? "X" : "" };
    }).filter(Boolean) as Record<string, string>[];
    const total = out.reduce((s, r) => s + Number(r.NET_VALUE), 0);
    const creditOk = customer.SKFOR + total <= customer.KLIMK;
    if (!creditOk) RETURN.push(ret("E", "VK", "021", `Credit limit exceeded: exposure ${amount(customer.SKFOR + total)} > limit ${amount(customer.KLIMK)} ${customer.WAERS}`));
    return { ORDER_ITEMS_OUT: out, NET_VALUE: amount(total), CURRENCY: customer.WAERS, CREDIT_OK: creditOk ? "X" : "", RETURN, customer, total };
  }

  function handle(op: string, p: Record<string, any>, ctx: Pending | undefined, newCtx: () => Pending): Record<string, Value> {
    switch (op) {
      case "Z_CUSTOMER_SEARCH": {
        const term = String(p.SEARCH_TERM ?? "").toLowerCase();
        const re = new RegExp("^" + term.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*") + "$");
        const max = Number(p.MAX_ROWS ?? 0);
        let hits = state.customers.filter((c) => re.test(c.NAME1.toLowerCase()) || re.test(c.KUNNR) || re.test(c.ORT01.toLowerCase()));
        if (max > 0) hits = hits.slice(0, max);
        return { CUSTOMERS: hits.map((c) => ({ KUNNR: c.KUNNR, NAME1: c.NAME1, ORT01: c.ORT01, LAND1: c.LAND1, SPERR: c.SPERR })), RETURN: [] };
      }
      case "BAPI_CUSTOMER_GETDETAIL2": {
        const c = findCustomer(String(p.CUSTOMERNO ?? ""));
        if (!c) return { RETURN: [ret("E", "F2", "163", `Customer ${p.CUSTOMERNO ?? ""} has not been created`)] };
        return {
          CUSTOMERADDRESS: { CUSTOMER: c.KUNNR, NAME: c.NAME1, STREET: c.STRAS, CITY: c.ORT01, COUNTRY: c.LAND1 },
          CUSTOMERCREDIT: { CRED_LIMIT: amount(c.KLIMK), EXPOSURE: amount(c.SKFOR), CURRENCY: c.WAERS, BLOCKED: c.SPERR },
          Z_NOTES: c.NOTES,
          RETURN: [],
        };
      }
      case "BAPI_SALESORDER_GETLIST": {
        const id = String(p.CUSTOMER_NUMBER ?? "");
        if (!findCustomer(id)) return { SALES_ORDERS: [], RETURN: [ret("E", "F2", "163", `Customer ${id} has not been created`)] };
        const from = String(p.DOCUMENT_DATE ?? "00000000"), to = String(p.DOCUMENT_DATE_TO ?? "99991231");
        const rows = state.orders.filter((x) => x.KUNNR === id && x.AUDAT >= from && x.AUDAT <= to)
          .map((x) => ({ SD_DOC: x.VBELN, DOC_DATE: x.AUDAT, REQ_DATE: x.VDATU, NET_VAL_HD: amount(x.NETWR), CURRENCY: x.WAERS, DOC_STATUS: x.STATUS, PURCH_NO: x.BSTKD }));
        return { SALES_ORDERS: rows, RETURN: [] };
      }
      case "BAPI_MATERIAL_AVAILABILITY": {
        const m = findMaterial(String(p.MATERIAL ?? ""));
        const plant = String(p.PLANT ?? "1000");
        if (!m) return { RETURN: [ret("E", "M3", "305", `Material ${p.MATERIAL ?? ""} does not exist`)] };
        return { AV_QTY_PLT: qty(m.STOCK[plant] ?? 0), DIALOGFLAG: "", MATERIAL_TEXT: m.MAKTX, RETURN: [] };
      }
      case "BAPI_SALESORDER_SIMULATE": {
        const { customer: _c, total: _t, ...rest } = simulate(p);
        return rest as Record<string, Value>;
      }
      case "BAPI_SALESORDER_CREATEFROMDAT2": {
        const sim = simulate(p);
        if (sim.RETURN.some((r) => r.TYPE === "E" || r.TYPE === "A") || !sim.customer) return { SALESDOCUMENT: "", RETURN: sim.RETURN };
        const vbeln = String(state.nextVbeln++).padStart(10, "0");
        const order: Order = {
          VBELN: vbeln, KUNNR: sim.customer.KUNNR, AUDAT: today(), VDATU: String(p.ORDER_HEADER_IN?.REQ_DATE_H ?? "00000000"),
          NETWR: sim.total ?? 0, WAERS: sim.customer.WAERS, STATUS: "Open", BSTKD: String(p.ORDER_HEADER_IN?.PURCH_NO_C ?? ""),
          ITEMS: (sim.ORDER_ITEMS_OUT ?? []).map((r) => ({ POSNR: r.ITM_NUMBER, MATNR: r.MATERIAL, KWMENG: Number(r.REQ_QTY), NETWR: Number(r.NET_VALUE) })),
        };
        (ctx ?? newCtx()).orders.push(order);
        // Like the real thing: "saved" before it is committed. It is NOT in the database yet.
        return { SALESDOCUMENT: vbeln, RETURN: [...sim.RETURN, ret("S", "V1", "311", `Standard Order ${Number(vbeln)} has been saved`)] };
      }
      case "BAPI_SALESORDER_CHANGE": {
        const vbeln = String(p.SALESDOCUMENT ?? "");
        const order = state.orders.find((x) => x.VBELN === vbeln);
        if (!order) return { RETURN: [ret("E", "V1", "302", `SD document ${vbeln} is not in the database or has been archived`)] };
        if (order.LOCKED_BY) return { RETURN: [ret("E", "V1", "042", `Sales document ${Number(vbeln)} is currently being processed by ${order.LOCKED_BY}`)] };
        if (order.STATUS !== "Open") return { RETURN: [ret("E", "V1", "520", `Sales document ${Number(vbeln)} is completed and cannot be changed`)] };
        // SIMULATION = "X": run every check (locks, status) but save nothing. A test run.
        if (p.SIMULATION === "X") return { RETURN: [ret("S", "V1", "000", `Simulation: order ${Number(vbeln)} can be changed`)] };
        (ctx ?? newCtx()).changes.push({ vbeln, vdatu: String(p.ORDER_HEADER_IN?.REQ_DATE_H ?? order.VDATU) });
        return { RETURN: [ret("S", "V1", "311", `Standard Order ${Number(vbeln)} has been saved`)] };
      }
      case "BAPI_TRANSACTION_COMMIT": {
        if (ctx) {
          state.orders.push(...ctx.orders);
          for (const ch of ctx.changes) { const ord = state.orders.find((x) => x.VBELN === ch.vbeln); if (ord) ord.VDATU = ch.vdatu; }
          ctx.orders = []; ctx.changes = [];
        }
        return { RETURN: ret("S", "", "", "") as unknown as Record<string, unknown> };
      }
      case "BAPI_TRANSACTION_ROLLBACK": {
        if (ctx) { ctx.orders = []; ctx.changes = []; }
        return { RETURN: ret("S", "", "", "") as unknown as Record<string, unknown> };
      }
      default:
        throw Object.assign(new Error(`Function module ${op} not found`), { soapCode: "FU_NOT_FOUND" });
    }
  }

  const latency: Record<string, [number, number]> = {
    Z_CUSTOMER_SEARCH: [250, 400], BAPI_CUSTOMER_GETDETAIL2: [150, 250], BAPI_SALESORDER_GETLIST: [300, 600],
    BAPI_MATERIAL_AVAILABILITY: [150, 200], BAPI_SALESORDER_SIMULATE: [400, 500], BAPI_SALESORDER_CREATEFROMDAT2: [500, 400],
    BAPI_SALESORDER_CHANGE: [350, 300], BAPI_TRANSACTION_COMMIT: [200, 300], BAPI_TRANSACTION_ROLLBACK: [50, 50],
  };

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url ?? "/", "http://erp");
    if (req.method === "GET" && url.searchParams.has("wsdl")) {
      res.writeHead(200, { "content-type": "text/xml" }).end(wsdl());
      return;
    }
    if (req.method !== "POST" || url.pathname !== "/sap/bc/soap/rfc") { res.writeHead(404).end(); return; }
    const expected = "Basic " + Buffer.from(`${o.user}:${o.password}`).toString("base64");
    if (req.headers.authorization !== expected) {
      res.writeHead(401, { "www-authenticate": 'Basic realm="SAP NetWeaver Application Server"' }).end("Logon failed");
      return;
    }

    let body = "";
    for await (const chunk of req) body += chunk;
    stats.calls++;
    active++;
    stats.peakConcurrency = Math.max(stats.peakConcurrency, active);
    try {
      if (active > o.workProcesses) {
        stats.noFreeWp++;
        await sleep(30, 20);
        res.writeHead(500, { "content-type": "text/xml" }).end(fault("RFC_ERROR_SYSTEM_FAILURE", "No free work process available (all dialog work processes busy)"));
        return;
      }
      const doc = parser.parse(body);
      const bodyEl = doc?.Envelope?.Body ?? {};
      const op = Object.keys(bodyEl)[0] ?? "";
      const params = (bodyEl[op] ?? {}) as Record<string, any>;
      stats.byOp[op] = (stats.byOp[op] ?? 0) + 1;

      const [base, jitter] = latency[op] ?? [200, 200];
      const unbounded = op === "Z_CUSTOMER_SEARCH" && Number(params.MAX_ROWS ?? 0) === 0;
      await sleep(unbounded ? base * 6 : base, jitter);

      if (faultOnce.delete(op) || Math.random() < o.faultRate) {
        stats.faults++;
        res.writeHead(500, { "content-type": "text/xml" }).end(fault("RFC_ERROR_SYSTEM_FAILURE", "SYSTEM_FAILURE: Database connection temporarily lost (SQL error 1033)"));
        return;
      }

      // Stateful session: cookie sap-contextid keeps an "LUW" open between CREATE and COMMIT.
      const cookie = /sap-contextid=([A-Za-z0-9]+)/.exec(req.headers.cookie ?? "")?.[1];
      let ctxId = cookie && contexts.has(cookie) && contexts.get(cookie)!.expires > Date.now() ? cookie : undefined;
      const newCtx = () => {
        ctxId = randomBytes(12).toString("hex");
        const c: Pending = { orders: [], changes: [], expires: Date.now() + 60_000 };
        contexts.set(ctxId, c);
        return c;
      };
      const result = handle(op, params, ctxId ? contexts.get(ctxId) : undefined, newCtx);
      const headers: Record<string, string> = { "content-type": "text/xml; charset=utf-8" };
      if (ctxId) headers["set-cookie"] = `sap-contextid=${ctxId}; Path=/sap; HttpOnly`;

      if (dropAfter.delete(op)) { req.socket.destroy(); return; }   // the work happened; the caller never hears back
      res.writeHead(200, headers).end(envelope(op, result));
    } catch (e) {
      const err = e as Error & { soapCode?: string };
      res.writeHead(500, { "content-type": "text/xml" }).end(fault(err.soapCode ?? "RFC_ERROR_SYSTEM_FAILURE", err.message));
    } finally {
      active--;
    }
  });

  // Expired, uncommitted sessions are rolled back, like a timed-out LUW.
  const sweeper = setInterval(() => { for (const [k, v] of contexts) if (v.expires < Date.now()) contexts.delete(k); }, 5_000);
  sweeper.unref();

  return new Promise((resolve) => {
    server.listen(o.port, "127.0.0.1", () => {
      const addr = server.address() as { port: number };
      resolve({
        url: `http://127.0.0.1:${addr.port}/sap/bc/soap/rfc`,
        state, stats,
        dropResponseAfter: (op) => dropAfter.add(op),
        faultNext: (op) => faultOnce.add(op),
        close: () => new Promise((r) => { clearInterval(sweeper); server.closeAllConnections(); server.close(() => r()); }),
      });
    });
  });
}

function wsdl() {
  const ops = ["Z_CUSTOMER_SEARCH", "BAPI_CUSTOMER_GETDETAIL2", "BAPI_SALESORDER_GETLIST", "BAPI_MATERIAL_AVAILABILITY",
    "BAPI_SALESORDER_SIMULATE", "BAPI_SALESORDER_CREATEFROMDAT2", "BAPI_SALESORDER_CHANGE", "BAPI_TRANSACTION_COMMIT", "BAPI_TRANSACTION_ROLLBACK"];
  return `<?xml version="1.0" encoding="utf-8"?>
<wsdl:definitions xmlns:wsdl="http://schemas.xmlsoap.org/wsdl/" xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/" xmlns:tns="${NS}" targetNamespace="${NS}">
  <wsdl:portType name="ACME_ERP_RFC">
${ops.map((op) => `    <wsdl:operation name="${op}"><wsdl:input message="tns:${op}"/><wsdl:output message="tns:${op}Response"/></wsdl:operation>`).join("\n")}
  </wsdl:portType>
  <wsdl:service name="ACME_ERP"><wsdl:port name="rfc" binding="tns:binding"><soap:address location="/sap/bc/soap/rfc"/></wsdl:port></wsdl:service>
</wsdl:definitions>`;
}

// Standalone mode.
if (import.meta.url === `file://${process.argv[1]}`) {
  const port = Number(process.env.ERP_PORT ?? 8090);
  const erp = await startErp({ port, faultRate: Number(process.env.ERP_FAULT_RATE ?? 0), latencyScale: Number(process.env.ERP_LATENCY_SCALE ?? 1) });
  console.log(`Legacy ERP (SOAP 1.1) listening on ${erp.url}   WSDL: ${erp.url}?wsdl`);
  console.log(`Customers: ${erp.state.customers.map((c) => c.KUNNR).join(", ")}`);
}
