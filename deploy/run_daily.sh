#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

mkdir -p logs
TODAY="$(date +%F)"
LOG_FILE="$PROJECT_DIR/logs/${TODAY}.log"
LOCK_FILE="$PROJECT_DIR/logs/.daily.lock"

# 确保 uv 与 nvm/npm 全局目录在 PATH 中（systemd 默认 PATH 较精简）
NVM_BIN="$(ls -d "${HOME}/.nvm/versions/node"/*/bin 2>/dev/null | sort -V | tail -n 1 || true)"
export PATH="${HOME}/.local/bin:${HOME}/.cargo/bin:${NVM_BIN:+${NVM_BIN}:}/usr/local/bin:/usr/bin:/bin:${HOME}/.npm-global/bin:${PATH:-}"

# 防止并发重入导致重复消耗 ChatGPT 订阅额度
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "[$(date '+%F %T')] 已有生贺管线任务在运行，本次跳过。" | tee -a "$LOG_FILE"
  exit 0
fi

{
  echo "=== [$(date '+%F %T')] Starting Anime Birthday 9-Grid Pipeline (uv + Codex Subscription) ==="
  if command -v uv >/dev/null 2>&1; then
    uv run anime-bday "$@"
  else
    "$PROJECT_DIR/.venv/bin/python" -m anime_bday.pipeline "$@"
  fi
  EXIT_CODE=$?
  echo "=== [$(date '+%F %T')] Finished with exit code ${EXIT_CODE} ==="
  exit "$EXIT_CODE"
} 2>&1 | tee -a "$LOG_FILE"
