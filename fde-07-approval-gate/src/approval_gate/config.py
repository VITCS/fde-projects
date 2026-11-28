"""Settings from environment variables. Defaults point at the local mocks."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env(k: str, d: str) -> str:
    return os.environ.get(k, d)


@dataclass
class Settings:
    temporal_address: str = field(default_factory=lambda: _env("TEMPORAL_ADDRESS", "127.0.0.1:7233"))
    temporal_namespace: str = field(default_factory=lambda: _env("TEMPORAL_NAMESPACE", "default"))
    task_queue: str = field(default_factory=lambda: _env("TASK_QUEUE", "purchase-approvals"))
    slack_api_url: str = field(default_factory=lambda: _env("SLACK_API_URL", "http://127.0.0.1:8091/api"))
    slack_bot_token: str = field(default_factory=lambda: _env("SLACK_BOT_TOKEN", "xoxb-dev-only"))
    slack_signing_secret: str = field(default_factory=lambda: _env("SLACK_SIGNING_SECRET", "dev-signing-secret"))
    slack_channel: str = field(default_factory=lambda: _env("SLACK_CHANNEL", "#purchase-approvals"))
    procurement_url: str = field(default_factory=lambda: _env("PROCUREMENT_URL", "http://127.0.0.1:8092"))
    directory_path: Path = field(default_factory=lambda: Path(_env("DIRECTORY_PATH", str(ROOT / "config" / "directory.json"))))
    # Bearer tokens for AI agents allowed to request purchases (dev only; use your IdP in production).
    agent_tokens: dict = field(default_factory=lambda: json.loads(_env("AGENT_TOKENS", '{"dev-agent-token": "procurement-agent"}')))
