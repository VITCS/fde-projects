# FDE Project 2: One-Click Air-Gapped Helm Deployer

Terraform + Helm + shell scripts that deploy a complete AI stack (**Postgres**,
**Qdrant** vector store, **llama.cpp** LLM + embeddings, and a **RAG API**) into an
isolated network with **zero public egress**.

> **What it proves:** you can deploy to banks, hospitals and governments that ban public cloud APIs.

```
 CONNECTED SIDE (your laptop / CI)            │ AIR GAP │        INSIDE (customer)
                                               │         │
 airgap.env ──► scripts/bundle.sh ──► ai-stack-bundle-1.0.0-linux-amd64.tar.gz ──► scripts/install.sh
   pinned images     • download + verify models│  USB /  │  • verify SHA256SUMS
   model SHA-256s    • build rag-api + model   │  diode  │  • load + push → private registry
                       images                  │  / S3   │  • helm install (restricted namespace)
                     • pull + save everything  │         │  • helm test: zero egress + offline RAG
                     • completeness check      │         │
```

Inside the cluster:

```
                 ┌──────────────┐  5432  ┌──────────┐
  client pods ──►│   rag-api    │──────► │ postgres │   documents, chunks, audit log
 (ai-stack/      │   :8000      │  6333  ├──────────┤
  client=true)   │              │──────► │  qdrant  │   vectors
                 │              │  8080  ├──────────┤
                 │              │──────► │ llm-chat │   Qwen2.5-0.5B (llama.cpp)
                 │              │  8080  ├──────────┤
                 │              │──────► │llm-embed │   bge-small (llama.cpp)
                 └──────────────┘        └──────────┘
   NetworkPolicy: default-deny in AND out; only these arrows + DNS are allowed.
```

## Quick start (local simulation, about 10 minutes)

You need **Docker** (8 GB RAM), **kind**, **kubectl** and **helm**. For the cloud part you also need **terraform**.

```bash
make demo     # kind cluster → cut the internet → build bundle → install → prove
```

`make demo` runs these steps, which you can also run one at a time:

| Step | What it does |
| --- | --- |
| `make kind-up` | Creates a kind cluster and a private registry on `localhost:5001` |
| `make cut-cable` | Firewalls the nodes: only private IPv4/IPv6 ranges are reachable |
| `make bundle` | Builds `dist/ai-stack-bundle-*.tar.gz` (images, model weights, chart, installer) |
| `make install` | Verifies checksums, pushes to the registry, `helm install`, `helm test` |
| `make verify` | Proves nodes can't reach Docker Hub or Hugging Face, or pull public images |

Then talk to it:

```bash
kubectl -n ai port-forward svc/ai-rag-api 8000:80
curl -s localhost:8000/documents -H 'content-type: application/json' \
  -d '{"text":"Our SOC 2 audit window opens on 1 March.","source":"handbook"}'
curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question":"When does the SOC 2 audit window open?"}'
curl -s -X DELETE localhost:8000/documents/<id>   # erase text + vectors
```

Clean up with `make down`.

## The real thing (AWS)

```bash
cd terraform && cp terraform.tfvars.example terraform.tfvars   # edit it
terraform init && terraform apply
terraform output next_steps                                    # your runbook
```

This creates a VPC with **no internet gateway, no NAT gateway and no IPv6**. It adds VPC
endpoints for ECR, STS, EC2, EKS, Logs, KMS, SSM and S3 (with a narrowed policy), a
**private-only EKS cluster** with KMS-encrypted secrets and NetworkPolicy enforcement,
**immutable** ECR repositories, an encrypted bundle bucket, VPC Flow Logs, and a jump host
reachable only through SSM Session Manager.

Build the bundle for x86 servers with `PLATFORM=linux/amd64 make bundle`.

`make tf-check` validates everything **offline** with a mock AWS provider. It fails if
anyone adds an internet gateway, a NAT gateway, a public EKS endpoint, a public IP, a
mutable registry, or IMDSv1.

## Layout

```
airgap.env                 bill of materials: pinned images + model SHA-256s
app/rag-api/               the RAG API (Node, one dependency: pg) + in-cluster self-tests
models/Dockerfile          packages model weights as an OCI image
charts/ai-stack/           the Helm chart (no sub-chart dependencies, on purpose)
scripts/                   bundle, install, kind-up, cut-the-cable, verify, kind-down
terraform/                 isolated VPC + private EKS + ECR + endpoints + policy tests
terraform/k8s/             EKS extras: gp3 StorageClass + values-eks.yaml
```

Part of the **FDE Academy** series.
