// The ERP gateway: one typed method per ALLOW-LISTED business function.
//
// There is deliberately no "call any BAPI" method. An agent gets exactly these
// operations, with clean names and clean data, and nothing else the ERP can do.
import { BapiError, SoapClient, SoapSession, type BapiMessage } from "./soap/client.ts";
import {
  flag, fromKunnr, fromMatnr, fromVbeln, parseAmount, parseDate, parseQty, subtractMoney,
  toKunnr, toMatnr, toSapDate, toVbeln,
} from "./soap/mapping.ts";

export class NotFound extends Error {}

export interface Customer {
  customerId: string; name: string; street: string; city: string; country: string; blocked: boolean;
  credit: { limit: string; exposure: string; available: string; currency: string };
  notes: string;
}
export interface CustomerSummary { customerId: string; name: string; city: string; country: string; blocked: boolean }
export interface Order {
  orderId: string; orderDate: string | null; requestedDelivery: string | null; netValue: string; currency: string;
  status: string; customerReference: string;
}
export interface OrderLine { materialId: string; quantity: number }
export interface Simulation {
  items: { line: number; materialId: string; description: string; quantity: number; netValue: string; available: boolean }[];
  netValue: string; currency: string; creditOk: boolean;
  warnings: string[]; errors: string[];
}

const SALES_ORG = "1000";

export class ErpGateway {
  constructor(readonly soap: SoapClient) {}

  async searchCustomers(query: string, limit: number, signal?: AbortSignal): Promise<CustomerSummary[]> {
    // Wildcards are ours to add; the agent's text is literal. MAX_ROWS is ALWAYS set:
    // 0 means "everything" to this ERP, which is slow and floods the model's context.
    const term = `*${query.replace(/\*/g, "").trim()}*`;
    const { data } = await this.soap.call("Z_CUSTOMER_SEARCH", { SEARCH_TERM: term, MAX_ROWS: limit }, { signal, retry: true });
    return (data.CUSTOMERS?.item ?? []).map((c: any) => ({
      customerId: fromKunnr(c.KUNNR), name: c.NAME1, city: c.ORT01, country: c.LAND1, blocked: flag(c.SPERR),
    }));
  }

  async getCustomer(id: string, signal?: AbortSignal): Promise<Customer> {
    try {
      const { data } = await this.soap.call("BAPI_CUSTOMER_GETDETAIL2", { CUSTOMERNO: toKunnr(id) }, { signal, retry: true });
      const a = data.CUSTOMERADDRESS, c = data.CUSTOMERCREDIT;
      const limit = parseAmount(c.CRED_LIMIT), exposure = parseAmount(c.EXPOSURE);
      return {
        customerId: fromKunnr(a.CUSTOMER), name: a.NAME, street: a.STREET, city: a.CITY, country: a.COUNTRY,
        blocked: flag(c.BLOCKED),
        credit: { limit, exposure, available: subtractMoney(limit, exposure), currency: c.CURRENCY },
        notes: String(data.Z_NOTES ?? ""),
      };
    } catch (e) {
      if (e instanceof BapiError && e.has("F2", "163")) throw new NotFound(`Customer ${id} does not exist`);
      throw e;
    }
  }

  async listOrders(customerId: string, from?: string, to?: string, signal?: AbortSignal): Promise<Order[]> {
    try {
      const { data } = await this.soap.call("BAPI_SALESORDER_GETLIST", {
        CUSTOMER_NUMBER: toKunnr(customerId), SALES_ORGANIZATION: SALES_ORG,
        DOCUMENT_DATE: from ? toSapDate(from) : "00000000", DOCUMENT_DATE_TO: to ? toSapDate(to) : "99991231",
      }, { signal, retry: true });
      return (data.SALES_ORDERS?.item ?? []).map((o: any) => ({
        orderId: fromVbeln(o.SD_DOC), orderDate: parseDate(o.DOC_DATE), requestedDelivery: parseDate(o.REQ_DATE),
        netValue: parseAmount(o.NET_VAL_HD), currency: o.CURRENCY, status: o.DOC_STATUS, customerReference: o.PURCH_NO ?? "",
      }));
    } catch (e) {
      if (e instanceof BapiError && e.has("F2", "163")) throw new NotFound(`Customer ${customerId} does not exist`);
      throw e;
    }
  }

  async checkStock(materialId: string, plant: string, signal?: AbortSignal) {
    try {
      const { data } = await this.soap.call("BAPI_MATERIAL_AVAILABILITY", { MATERIAL: toMatnr(materialId), PLANT: plant, UNIT: "EA" }, { signal, retry: true });
      return { materialId: fromMatnr(toMatnr(materialId)), description: data.MATERIAL_TEXT ?? "", plant, available: parseQty(data.AV_QTY_PLT) };
    } catch (e) {
      if (e instanceof BapiError && e.has("M3", "305")) throw new NotFound(`Material ${materialId} does not exist`);
      throw e;
    }
  }

  private orderParams(customerId: string, lines: OrderLine[], delivery: string, reference: string, plant: string) {
    return {
      ORDER_HEADER_IN: { DOC_TYPE: "TA", SALES_ORG: SALES_ORG, PLANT: plant, REQ_DATE_H: toSapDate(delivery), PURCH_NO_C: reference },
      ORDER_PARTNERS: [{ PARTN_ROLE: "AG", PARTN_NUMB: toKunnr(customerId) }],
      ORDER_ITEMS_IN: lines.map((l) => ({ MATERIAL: toMatnr(l.materialId), REQ_QTY: l.quantity })),
    };
  }

  /** Dry run: prices, availability, credit check. Changes nothing. */
  async simulateOrder(customerId: string, lines: OrderLine[], delivery: string, plant: string, signal?: AbortSignal): Promise<Simulation> {
    const { data, messages } = await this.soap.call("BAPI_SALESORDER_SIMULATE",
      this.orderParams(customerId, lines, delivery, "", plant), { signal, retry: true, allowErrors: true });
    return {
      items: (data.ORDER_ITEMS_OUT?.item ?? []).map((i: any) => ({
        line: Number(i.ITM_NUMBER), materialId: fromMatnr(i.MATERIAL), description: i.SHORT_TEXT, quantity: parseQty(i.REQ_QTY),
        netValue: parseAmount(i.NET_VALUE), available: flag(i.AVAIL),
      })),
      netValue: parseAmount(data.NET_VALUE), currency: data.CURRENCY ?? "", creditOk: flag(data.CREDIT_OK),
      warnings: messages.filter((m) => m.type === "W").map((m) => m.message),
      errors: messages.filter((m) => m.type === "E" || m.type === "A").map((m) => m.message),
    };
  }

  /**
   * Create + commit in ONE stateful session. Never retried automatically: if the
   * response is lost, the caller must reconcile (findOrderByReference) instead.
   */
  async createOrder(customerId: string, lines: OrderLine[], delivery: string, reference: string, plant: string, signal?: AbortSignal) {
    const session = new SoapSession();
    const { data, messages } = await this.soap.call("BAPI_SALESORDER_CREATEFROMDAT2",
      this.orderParams(customerId, lines, delivery, reference, plant), { signal, session });
    const vbeln = String(data.SALESDOCUMENT ?? "");
    if (!vbeln) throw new BapiError(messages.length ? messages : [{ type: "E", id: "", number: "", message: "ERP returned no document number" } as BapiMessage]);
    await this.commit(session, signal);
    return { orderId: fromVbeln(vbeln), messages: messages.map((m) => m.message) };
  }

  async changeDeliveryDate(orderId: string, delivery: string, signal?: AbortSignal, opts: { simulate?: boolean } = {}) {
    const session = new SoapSession();
    await this.soap.call("BAPI_SALESORDER_CHANGE", {
      SALESDOCUMENT: toVbeln(orderId), ORDER_HEADER_IN: { REQ_DATE_H: toSapDate(delivery) }, ORDER_HEADER_INX: { UPDATEFLAG: "U", REQ_DATE_H: "X" },
      SIMULATION: opts.simulate ? "X" : "",          // test run: checks locks and status, saves nothing
    }, { signal, session, retry: opts.simulate });
    if (!opts.simulate) await this.commit(session, signal);
    return { orderId: fromVbeln(toVbeln(orderId)), requestedDelivery: delivery };
  }

  /** Did a previous (maybe timed-out) attempt already create this order? Match on our reference. */
  async findOrderByReference(customerId: string, reference: string, signal?: AbortSignal): Promise<Order | undefined> {
    const orders = await this.listOrders(customerId, undefined, undefined, signal);
    return orders.find((o) => o.customerReference === reference);
  }

  private async commit(session: SoapSession, signal?: AbortSignal) {
    try {
      // WAIT = "X": return only after the update task has written to the database.
      await this.soap.call("BAPI_TRANSACTION_COMMIT", { WAIT: "X" }, { signal, session });
    } catch (e) {
      // Best effort: discard the LUW so nothing half-done lingers. The original error is what matters.
      await this.soap.call("BAPI_TRANSACTION_ROLLBACK", {}, { session }).catch(() => {});
      throw e;
    }
  }
}
