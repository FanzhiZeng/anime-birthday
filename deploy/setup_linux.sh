#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

echo "=== [1/4] 安装系统基础包（中文字体 Noto CJK、curl）==="
if command -v apt-get >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y fonts-noto-cjk curl util-linux
elif command -v dnf >/dev/null 2>&1; then
  sudo dnf install -y google-noto-sans-cjk-ttc curl util-linux
fi

echo "=== [2/4] 检查并安装 uv（Python 环境管理）==="
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi
echo "uv 版本: $(uv --version)"

echo "=== [3/4] 检查并安装 Node.js 与 OpenAI Codex CLI ==="
NVM_BIN="$(ls -d "${HOME}/.nvm/versions/node"/*/bin 2>/dev/null | sort -V | tail -n 1 || true)"
export PATH="${NVM_BIN:+${NVM_BIN}:}${HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin:${PATH:-}"

if ! command -v node >/dev/null 2>&1; then
  echo "未检测到 Node.js，正在安装 Node.js 22 LTS..."
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi

if ! command -v codex >/dev/null 2>&1; then
  echo "正在全局安装 @openai/codex ..."
  sudo npm install -g @openai/codex
else
  echo "已检测到 Codex CLI: $(codex --version || true)"
fi

echo "=== [4/4] 使用 uv 同步 Python 环境与初始化配置 ==="
uv sync

if [ ! -f .env ]; then
  cp .env.example .env
  echo "已生成 .env，请编辑设置 WEB_AUTH_USER / WEB_AUTH_PASS（公网保护）"
fi
chmod +x deploy/run_daily.sh

echo ""
echo "✅ 环境初始化完成！接下来确认 ChatGPT 订阅账号登录（无需 API Key）："
echo "   方法 A（推荐无头服务器）：codex login --device-auth"
echo "   方法 B（从本机导入凭证）：scp ~/.codex/auth.json <服务器>:~/.codex/auth.json"
echo "   检查登录状态：uv run anime-bday --check-auth"
