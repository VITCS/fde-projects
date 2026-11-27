# The API in a container: Python 3.12 + dependencies, running as a non-root user.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PATH="/opt/venv/bin:$PATH" \
    # Non-root with no home folder: every cache and key goes to the one writable volume.
    FASTEMBED_CACHE_PATH=/app/data/models HF_HOME=/app/data/models/hf HOME=/tmp KEYS_DIR=/app/data/keys
# Dependencies first (cached layer), then the code.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev && mkdir -p /app/data && chown 1000 /app/data
USER 1000
EXPOSE 8000
CMD ["secure-rag", "serve", "--host", "0.0.0.0"]
