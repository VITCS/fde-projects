"""Settings from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]


def _env(k: str, d: str) -> str:
    return os.environ.get(k, d)


@dataclass
class Settings:
    backend: str = field(default_factory=lambda: _env("BACKEND", "ollama"))            # "ollama" | "vllm"
    model: str = field(default_factory=lambda: _env("MODEL", "qwen3:8b"))
    model_url: str = field(default_factory=lambda: _env("MODEL_URL", "http://127.0.0.1:11434"))
    model_timeout_s: float = field(default_factory=lambda: float(_env("MODEL_TIMEOUT_S", "20")))
    # How many tickets the GPU works on at once. vLLM batches them; more slots = more throughput,
    # until the KV cache runs out (see scripts/sizing.py).
    gpu_slots: int = field(default_factory=lambda: int(_env("GPU_SLOTS", "4")))
    cloud_url: str = field(default_factory=lambda: _env("CLOUD_URL", "http://127.0.0.1:8098/v1"))
    cloud_model: str = field(default_factory=lambda: _env("CLOUD_MODEL", "cloud-model"))
    cloud_api_key: str = field(default_factory=lambda: _env("CLOUD_API_KEY", ""))
    node_token: str = field(default_factory=lambda: _env("NODE_TOKEN", "dev-node-token"))
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(ROOT / "data"))))

    def allowed_hosts(self) -> set[str]:
        return {urlparse(self.model_url).hostname or "", urlparse(self.cloud_url).hostname or ""}
