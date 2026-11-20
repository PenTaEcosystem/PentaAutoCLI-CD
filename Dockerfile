# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS node_base
FROM golang:1.23-bookworm AS go_base
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/home/workbench/.local/bin:/opt/venv/bin:/usr/local/go/bin:/app/node_modules/.bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends \
      git \
      ca-certificates \
      curl \
    && rm -rf /var/lib/apt/lists/*

# Node 22+ (Biome v2 + TS --experimental-strip-types) and Go 1.23
COPY --from=node_base /usr/local/bin/node /usr/local/bin/node
COPY --from=node_base /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=go_base /usr/local/go /usr/local/go
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -sf /usr/local/go/bin/go /usr/local/bin/go \
 && ln -sf /usr/local/go/bin/gofmt /usr/local/bin/gofmt \
 && printf 'export PATH="/home/workbench/.local/bin:/opt/venv/bin:/usr/local/go/bin:/app/node_modules/.bin:$PATH"\n' > /etc/profile.d/workbench-path.sh

# Non-root user so os.chmod(S_IREAD) on .readonly-context-* enforces kernel-level read-only safety
RUN groupadd -g 1000 workbench \
 && useradd -m -u 1000 -g workbench -s /bin/bash workbench \
 && mkdir -p /app && chown workbench:workbench /app

WORKDIR /app

COPY --chown=workbench:workbench requirements.txt ./
RUN python -m venv "${VIRTUAL_ENV}" \
 && "${VIRTUAL_ENV}/bin/pip" install --upgrade pip \
 && "${VIRTUAL_ENV}/bin/pip" install -r requirements.txt \
 && chown -R workbench:workbench "${VIRTUAL_ENV}"

COPY --chown=workbench:workbench package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund \
 && chown -R workbench:workbench /app/node_modules

COPY --chown=workbench:workbench . .
# Normalize Windows CRLF checkouts so Linux Biome ("lineEnding": "auto") and bash scripts run cleanly
RUN find run.sh cli.py biome.json sgconfig.yml engine web gates -type f \
      \( -name "*.py" -o -name "*.ts" -o -name "*.js" -o -name "*.json" -o -name "*.sh" -o -name "*.yml" -o -name "*.grit" -o -name "*.html" \) \
      -exec sed -i 's/\r$//' {} + \
 && chmod +x run.sh \
 && chown workbench:workbench /app

USER workbench

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/board/projects', timeout=3)"

CMD ["python", "-m", "uvicorn", "web.server:app", "--host", "0.0.0.0", "--port", "8080"]
