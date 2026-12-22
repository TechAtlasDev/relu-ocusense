FROM node:24-slim AS node

FROM python:3.12-slim

# git y node: herramientas del agente. bubblewrap y socat: aislamiento. chromium: capturas.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bubblewrap ca-certificates chromium curl fonts-liberation fonts-noto-color-emoji git procps ripgrep socat unzip \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv \
    && useradd --create-home --uid 1000 cuvo \
    && git config --system user.name CuVo \
    && git config --system user.email cuvo@localhost \
    && install -d -o cuvo -g cuvo /work

COPY --from=node /usr/local/bin/node /usr/local/bin/
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 WORKSPACE_DIR=/work/CuVo TZ=America/Lima

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache
COPY backend/app ./app
COPY backend/main.py ./

USER cuvo
CMD [".venv/bin/python", "main.py"]
