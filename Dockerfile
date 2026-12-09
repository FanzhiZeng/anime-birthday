FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    PATH="/root/.local/bin:${PATH}"

# 安装中文字体 (Noto CJK)、uv、Node.js 22 与 Codex CLI
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates gnupg fonts-noto-cjk tzdata util-linux \
    && curl -LsSf https://astral.sh/uv/install.sh | sh \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" > /etc/apt/sources.list.d/nodesource.list \
    && apt-get update && apt-get install -y --no-install-recommends nodejs \
    && npm install -g @openai/codex \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml uv.lock .python-version README.md ./
COPY anime_bday ./anime_bday
RUN uv sync --locked --no-dev

COPY . .
RUN chmod +x deploy/run_daily.sh deploy/backup_db.sh

EXPOSE 8787
CMD ["uv", "run", "--locked", "anime-bday-web", "--host", "0.0.0.0", "--port", "8787"]
