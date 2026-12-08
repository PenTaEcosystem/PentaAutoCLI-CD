# PentaAutoCLI-CD v2 — Linux Sandbox (Python 3.12 + Node 22 + Biome v2 + tsc + ast-grep + Ruff + Git)
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PENTA_AGY_MODEL=gemini-4-hydrogen-xhigh \
    PENTA_CLAUDE_MODEL=opus \
    PENTA_CLAUDE_EFFORT=high \
    PENTA_CLAUDE_RETRY_EFFORT=xhigh \
    PATH="/app/node_modules/.bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl ca-certificates gnupg build-essential \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key \
       | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" \
       > /etc/apt/sources.list.d/nodesource.list \
    && apt-get update && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python & Node toolchains in separate cached layers (--ignore-scripts skips lefthook in image build)
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

# Allow mounted host worktrees/repos inside Linux container without git dubious-ownership errors
RUN git config --global --add safe.directory '*' \
    && git config --global user.name "PentaAutoCLI" \
    && git config --global user.email "pentaautocli@localhost"

COPY cli.py biome.json sgconfig.yml lefthook.yml ./
COPY engine ./engine
COPY gates ./gates
COPY web ./web

EXPOSE 8080

CMD ["python", "-m", "uvicorn", "web.server:app", "--host", "0.0.0.0", "--port", "8080"]
