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

if ! SWAP_BYTES="$(swapon --show=SIZE --bytes --noheadings 2>/dev/null | awk '{total += $1} END {printf "%.0f", total + 0}')"; then
  echo "无法读取 Swap 容量，请在宿主机确认是否已配置至少 2 GiB。"
elif (( SWAP_BYTES < 2 * 1024 * 1024 * 1024 )); then
  echo "当前 Swap 小于 2 GiB。1 核 2 GB VPS 请先在主机配置交换空间，再启动真实生图任务。"
  echo "用 swapon --show --bytes 核对容量，参考 README 的 1c2g 上线步骤。"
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
uv sync --locked

if [ ! -f .env ]; then
  install -m 600 .env.example .env
  echo "已生成 .env，请设置 ADMIN_USER / ADMIN_PASS；HTTPS 部署时设置 WEB_COOKIE_SECURE=true"
fi
chmod +x deploy/run_daily.sh deploy/backup_db.sh

echo ""
echo "✅ 环境初始化完成！接下来确认 ChatGPT 订阅账号登录（无需 API Key）："
echo "   方法 A（推荐无头服务器）：codex login --device-auth"
echo "   方法 B（从本机导入凭证）：scp ~/.codex/auth.json <服务器>:~/.codex/auth.json"
echo "   检查登录状态：uv run anime-bday --check-auth"
