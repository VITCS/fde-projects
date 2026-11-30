# FDE Projects

The code for every project in **[FDE Academy](https://github.com/VITCS/fde-academy)**: 12 Forward Deployed
Engineer projects, explained like you're five and built like you're senior. One folder per project;
each one is self-contained, with its own README, setup and tests.

| # | Project | Shows | Stack |
| --- | --- | --- | --- |
| 01 | [Enterprise SSO & Agent Delegation Broker](fde-01-sso-agent-broker) | You can pass enterprise security reviews and manage non-human identities | TypeScript, OIDC, SAML, RFC 8693 |
| 02 | [One-Click Air-Gapped Helm Deployer](fde-02-airgapped-helm-deployer) | You can deploy to banks, hospitals and governments that ban public cloud APIs | Helm, Terraform, Kubernetes, llama.cpp |
| 03 | [Unstructured Legacy Ingestor](fde-03-legacy-ingestor) | You can fuel AI with the messy reality of enterprise data | Python, Tesseract, COBOL/EBCDIC, Qdrant |
| 04 | [Row-Level Secure RAG Engine](fde-04-row-level-secure-rag) | You prevent internal data leaks at the retrieval layer | Python, PostgreSQL RLS, pgvector |
| 05 | [Raw MCP-to-ERP Bridge](fde-05-mcp-erp-bridge) | You give AI standardized hands on the customer's systems of record | TypeScript, MCP, JSON-RPC, SOAP |
| 06 | [Deterministic PII Unmasking Proxy](fde-06-pii-unmasking-proxy) | You satisfy strict compliance teams without breaking the model's reasoning | Python, AES-GCM, HMAC tokens, streaming |
| 07 | [Async Temporal Approval Gate](fde-07-approval-gate) | You build legally accountable, crash-resilient autonomous systems | Python, Temporal, Slack, FastAPI |
| 08 | [Local Quantized Triage Node](fde-08-local-triage-node) | You know how to bring the model to the data when the data is too hot to move | Python, Ollama, vLLM, AWQ |
| 09 | [Department-Level FinOps & ROI Dashboard](fde-09-finops-roi-dashboard) | You prevent enterprise churn by quantifying ROI in the customer's own metrics | Python, OpenTelemetry, SQLite, statistics |
| 10 | [Historical Shadow Replay Harness](fde-10-shadow-replay-harness) | You prove the AI works on their data, not just generic public benchmarks | Python, Ollama, evaluation, statistics |

Projects 07–12 are on the way.

```bash
git clone https://github.com/VITCS/fde-projects.git
cd fde-projects/fde-05-mcp-erp-bridge   # or any other project
```

Each folder is exported from the FDE Academy site repo, where the walkthroughs live.
