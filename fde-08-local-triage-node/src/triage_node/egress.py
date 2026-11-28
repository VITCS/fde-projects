"""Network egress control inside the process: an allowlist of hosts.

The node is meant to run with NO internet. The real control is the network (a firewall,
a Kubernetes NetworkPolicy, an internal-only Docker network). This is the second layer:
every HTTP client the node creates goes through this transport, and a request to any host
not on the list fails before a single byte leaves.
"""

from __future__ import annotations

import httpx


class EgressDenied(httpx.TransportError):
    pass


class AllowlistTransport(httpx.AsyncBaseTransport):
    def __init__(self, allowed_hosts: set[str], inner: httpx.AsyncBaseTransport | None = None):
        self.allowed = {h.lower() for h in allowed_hosts}
        self.inner = inner or httpx.AsyncHTTPTransport()
        self.denied: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").lower()
        if host not in self.allowed:
            self.denied.append(host)
            raise EgressDenied(f"egress to {host!r} is not allowed", request=request)
        return await self.inner.handle_async_request(request)
