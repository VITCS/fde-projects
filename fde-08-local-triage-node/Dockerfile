FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev && useradd -u 1000 node
USER node
EXPOSE 8097
CMD ["/app/.venv/bin/uvicorn", "triage_node.server_main:app", "--host", "0.0.0.0", "--port", "8097"]
