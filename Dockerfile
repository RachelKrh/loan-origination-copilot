# Northbridge SME Loan Origination Copilot: ONE image for the whole demo.
#   :8100  underwriter workbench (React UI + API, hosts the LangGraph agents)
#   :8000  mock bank systems (LOS, credit bureau, core banking, risk scorecard) - Swagger at /docs
#   :8200  policy RAG over the 412-page credit policy manual - Swagger at /docs
# Build:  docker build -t g1-banking-copilot .      Run:  docker run --rm -p 8100:8100 -p 8000:8000 -p 8200:8200 g1-banking-copilot

# ---- 1. React screens
FROM node:22.21.1-alpine AS ui
WORKDIR /ui
# optional corporate root CAs (behind TLS inspection); docker/certs/*.crt, see docker/certs/README.md
COPY docker/certs/ /certs/
RUN (cat /certs/*.crt > /certs/bundle.pem 2>/dev/null || true) && touch /certs/bundle.pem
ENV NODE_EXTRA_CA_CERTS=/certs/bundle.pem
COPY services/workbench/frontend/package.json services/workbench/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY services/workbench/frontend/ ./
RUN npm run build

# ---- 2. Python runtime (agents, RAG, mocks, backend)
FROM python:3.12.8-slim
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src:/app/services/policy_rag \
    DATA_DIR=/app/var CHECKPOINT_DB=/app/var/checkpoints.sqlite WORKBENCH_DB=/app/var/copilot.db \
    POLICY_SECTIONS_PATH=/app/var/cache/policy_sections.json CHROMA_PERSIST_DIRECTORY=/app/var/chroma \
    POLICY_ROOT=/app/data/policy MOCK_API_KEY=dev-key \
    LOS_BASE_URL=http://127.0.0.1:8000 BUREAU_BASE_URL=http://127.0.0.1:8000 \
    CORE_BANKING_BASE_URL=http://127.0.0.1:8000 SCORECARD_BASE_URL=http://127.0.0.1:8000 \
    RAG_BASE_URL=http://127.0.0.1:8200
COPY docker/certs/ /usr/local/share/ca-certificates/extra/
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tesseract-ocr curl \
 && update-ca-certificates && rm -rf /var/lib/apt/lists/*
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt UV_NATIVE_TLS=1
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY config ./config
COPY prompts ./prompts
COPY services ./services
COPY data ./data
COPY eval ./eval
COPY scripts ./scripts
COPY docker ./docker
RUN sed -i 's/\r$//' docker/start.sh   # tolerate Windows line endings after unzipping
COPY --from=ui /ui/dist ./services/workbench/frontend/dist
RUN uv sync --frozen --no-dev \
 && useradd -m -u 10001 app && mkdir -p /app/var/cache && chown -R app /app/var /app/services/policy_rag/runtime \
 && su app -c "python -m policy_rag.sections" \
 && rm -rf services/workbench/frontend/node_modules
USER app
EXPOSE 8100 8000 8200
HEALTHCHECK --interval=15s --timeout=5s --start-period=40s CMD curl -fs http://127.0.0.1:8100/api/health || exit 1
CMD ["sh", "/app/docker/start.sh"]
