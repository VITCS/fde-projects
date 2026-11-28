"""The local model: one call per ticket returns triage AND contextual PII, as JSON.

Two backends speak to the same model family:
  * vLLM (production): an AWQ 4-bit 8B model on one NVIDIA GPU, OpenAI-compatible API,
    JSON-schema-constrained decoding ("guided decoding").
  * Ollama (development): a 4-bit GGUF of the same model on a laptop, native /api/chat
    with a JSON-schema `format`.

Both get the same prompt, the same schema and thinking switched OFF: triage needs a fast
label, not a page of reasoning. The model returns PII as STRINGS, not offsets (models are
bad at counting characters); we find the strings in the text ourselves.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from .models import Category, ModelVerdict, Sensitivity, Urgency

# One array per kind of personal data. Specific questions ("list every person's name")
# get far better recall from an 8B model than one generic "list all PII" field (measured:
# see the tutorial's "What broke" section).
PII_FIELDS = {
    "people": ("NAME", "full names or first names of real people mentioned, including the writer and family members"),
    "addresses": ("ADDRESS", "street addresses"),
    "health": ("HEALTH", "medical conditions, diagnoses, symptoms, side effects, treatments, medications"),
    "secrets": ("CREDENTIAL", "passwords, PINs, security answers, one-time codes"),
    "ids": ("ACCOUNT", "account, member, policy, patient or MRN numbers"),
    "birthdates": ("DOB", "dates of birth"),
}

_str_list = {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 120}}
SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": [c.value for c in Category]},
        "urgency": {"type": "string", "enum": [u.value for u in Urgency]},
        "sensitivity": {"type": "string", "enum": [s.value for s in Sensitivity]},
        **{f: _str_list for f in PII_FIELDS},
        "summary": {"type": "string", "maxLength": 160},
    },
    "required": ["category", "urgency", "sensitivity", *PII_FIELDS, "summary"],
}

SYSTEM = """You are a triage and privacy screen running inside a company's own network.
Read one customer message and return JSON only.

category: billing | technical | account_access | medical_claim | fraud_report | legal | general
urgency: critical (safety, active fraud happening now, outage for many users) | high (money lost, locked out, deadline soon) | normal | low (questions, feature requests)
sensitivity:
  restricted   = mentions health/medical details, a legal dispute/lawsuit/subpoena, a password/PIN/security answer, or a child
  confidential = contains other personal data (names, addresses, emails, phones, account or ID numbers)
  public       = no personal data at all

Copy personal data EXACTLY as written, character for character, into these lists (empty list if none):
""" + "\n".join(f"  {k}: {v[1]}" for k, v in PII_FIELDS.items()) + """
Company names, product names, invoice and order numbers are NOT personal data. Never invent anything.
summary: one short line describing the request WITHOUT any personal data."""


class Backend(Protocol):
    name: str

    async def complete(self, text: str) -> tuple[str, dict]:
        """Returns (raw JSON text, stats)."""


@dataclass
class OllamaBackend:
    model: str = "qwen3:8b"
    url: str = "http://127.0.0.1:11434"
    timeout_s: float = 30.0
    transport: httpx.AsyncBaseTransport | None = None

    @property
    def name(self) -> str:
        return f"ollama:{self.model}"

    async def complete(self, text: str) -> tuple[str, dict]:
        body = {"model": self.model, "stream": False, "think": False, "format": SCHEMA,
                "options": {"temperature": 0, "num_ctx": 4096},
                "keep_alive": "30m",   # keep weights resident: loading takes seconds, inference milliseconds
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]}
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as http:
            r = await http.post(f"{self.url}/api/chat", json=body)
        r.raise_for_status()
        d = r.json()
        return d["message"]["content"], {
            "prompt_tokens": d.get("prompt_eval_count", 0), "output_tokens": d.get("eval_count", 0),
            "prefill_ms": d.get("prompt_eval_duration", 0) / 1e6, "decode_ms": d.get("eval_duration", 0) / 1e6,
            "load_ms": d.get("load_duration", 0) / 1e6}


@dataclass
class VLLMBackend:
    """vLLM's OpenAI-compatible server, e.g. serving Qwen/Qwen3-8B-AWQ."""
    model: str = "Qwen/Qwen3-8B-AWQ"
    url: str = "http://127.0.0.1:8000/v1"
    timeout_s: float = 30.0
    transport: httpx.AsyncBaseTransport | None = None

    @property
    def name(self) -> str:
        return f"vllm:{self.model}"

    async def complete(self, text: str) -> tuple[str, dict]:
        body = {"model": self.model, "temperature": 0, "max_tokens": 600,
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "triage", "schema": SCHEMA}},
                "chat_template_kwargs": {"enable_thinking": False}}
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as http:
            r = await http.post(f"{self.url}/chat/completions", json=body)
        r.raise_for_status()
        d = r.json()
        u = d.get("usage", {})
        return d["choices"][0]["message"]["content"], {"prompt_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)}


class ModelError(Exception):
    pass


async def ask(backend: Backend, text: str) -> tuple[ModelVerdict, dict]:
    """One model call, validated. Anything off (timeout, bad JSON, wrong enum) → ModelError."""
    t = time.perf_counter()
    try:
        raw, stats = await backend.complete(text)
    except (httpx.HTTPError, KeyError, ValueError) as e:
        raise ModelError(f"model call failed: {type(e).__name__}: {e}") from e
    stats["model_ms"] = (time.perf_counter() - t) * 1000
    try:
        verdict = ModelVerdict.model_validate(json.loads(raw))
    except ValueError as e:
        raise ModelError(f"model returned invalid output: {str(e)[:200]}") from e
    return verdict, stats
