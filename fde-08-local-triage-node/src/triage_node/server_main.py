"""ASGI entry point for containers: `uvicorn triage_node.server_main:app`."""

from .config import Settings
from .server import create_app

app = create_app(Settings())
