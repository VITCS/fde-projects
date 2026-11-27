# FDE Project 5: Raw MCP-to-ERP Bridge

A Model Context Protocol server, written by hand (JSON-RPC 2.0, no SDK), that wraps a
15-year-old on-prem SAP-style SOAP API so AI agents can **safely read and write** records
in the system of record.

> **What it proves:** you give AI standardized hands to touch the customer's actual systems of record.

```
 Claude / any MCP client
   │  JSON-RPC 2.0 · MCP 2026-07-28 (stateless) or 2025-11-25 (initialize handshake)
   │  stdio  or  Streamable HTTP (Origin check · Bearer · header ↔ body validation · SSE progress)
   ▼
 protocol.ts    server/discover · tools/list · tools/call · resources/* · versions · errors
 tools/         4 read tools · 2 write tools · JSON Schema 2020-12 validation · scopes · rate limit
 write.ts       preview (ERP dry run) → ASK THE USER (MRTR input_required + elicitation)
                → verify signed requestState → single-use → idempotency key → write → reconcile
 erp.ts         allow-listed BAPIs only · zero-padded IDs · YYYYMMDD · "184.00-" · Decimal strings
 soap/client.ts limiter (4 work processes) · circuit breaker · timeouts · retries for reads only
   ▼  SOAP 1.1 over HTTP, Basic auth, stateful session cookie for CREATE + COMMIT
 legacy-erp/    the simulator: HTTP 200 with errors inside, locks, faults, slow searches
```

## Quick start (Node 22.13+)

```bash
npm install
npm test          # 51 tests, ~3 s, incl. interop with the official MCP SDK client
npm run demo      # a scripted agent session over stdio: read, approve, write, retry, reject
npm run bench     # what the bridge buys you, measured
```

Run it for real:

```bash
npm run erp                   # terminal 1: the legacy ERP on :8090
npm run start:http            # terminal 2: MCP over HTTP on http://127.0.0.1:3005/mcp
```

Claude Code (stdio, launched per user):

```bash
claude mcp add acme-erp --env ERP_URL=http://127.0.0.1:8090/sap/bc/soap/rfc --env APPROVAL_SECRET=change-me -- npx tsx /path/to/05-mcp-erp-bridge/src/index.ts --stdio
```

## Measured (npm run bench)

| | Without | With the bridge |
| --- | --- | --- |
| 40 parallel calls, ERP has 4 work processes | 4/40 succeed | 40/40, ERP refusals 0 |
| 200 reads, 20% transient ERP faults | 82% succeed | 99% (46 retries) |
| 20 orders whose commit response is lost, agent retries | 40 orders created | 20 (all recovered by lookup) |
| Bytes the model reads (customer / orders / search) | 685 / 1208 / 959 | 318 / 702 / 543 |
| Overhead per call | | +0.10 ms (the ERP itself: 150–900 ms) |

Mutation-tested: removing the argument-digest check, the single-use check, the idempotent
replay, the Origin check, or allowing write retries each makes the suite fail.

Part of the **FDE Academy** series.
