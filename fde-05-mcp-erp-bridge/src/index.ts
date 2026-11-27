// Entry point:  tsx src/index.ts --stdio   (launched by an MCP client)
//               tsx src/index.ts --http    (a shared service on http://127.0.0.1:3005/mcp)
import { Approvals } from "./approval.ts";
import { loadConfig, type Config } from "./config.ts";
import { ErpGateway } from "./erp.ts";
import { McpServer } from "./protocol.ts";
import { SoapClient } from "./soap/client.ts";
import { Store } from "./store.ts";
import { serveHttp } from "./transports/http.ts";
import { serveStdio } from "./transports/stdio.ts";

export function buildServer(config: Config = loadConfig()) {
  const soap = new SoapClient({
    url: config.erp.url, user: config.erp.user, password: config.erp.password,
    maxConcurrency: config.erp.maxConcurrency, timeoutMs: config.erp.timeoutMs,
  });
  const erp = new ErpGateway(soap);
  const store = new Store(config.dbPath);
  const approvals = new Approvals(config.approvalSecret, config.approvalTtlMs);
  return { server: new McpServer({ erp, store, approvals, config }), soap, erp, store, config };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const { server, config } = buildServer();
  if (process.argv.includes("--http")) await serveHttp(server, config);
  else serveStdio(server, config.stdioPrincipal);
}
