"""ASGI entry point: `uvicorn finops_roi.server_main:app`."""

from .config import Settings
from .server import create_app

app = create_app(Settings())
