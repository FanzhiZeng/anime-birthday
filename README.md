# Anime Birthday 9-Grid Pipeline（二次元角色「生日的一天」九宫格自动生成管线）

部署在云服务器上每天自动运行的二次元生贺图管线：获取当日人气最高寿星 → 抓取官图/Pixiv/Safebooru 参考图 → 由 **Codex CLI（绑定 ChatGPT Plus / Pro 订阅额度，无需 `OPENAI_API_KEY`）** 规划「该角色生日的一天」9 宫格分镜并通过内置 **`$imagegen`** 结合参考图 `-i` 生成 9 张生贺图 → 自动拼接 **3×3 九宫格（纯净版 + 海报版）** 并打包 ZIP → 通过轻量 Web 画廊随时浏览和下载。

项目采用 **`uv`** 管理 Python 虚拟环境与命令行入口（`anime-bday` / `anime-bday-web`）。

---

## 核心特性（云服务器 + ChatGPT 订阅额度专属优化）

- **纯 ChatGPT 订阅额度生图（零 API 费用）**：默认 `codex.image_mode: "subscription"`，执行 `codex exec` 时会自动屏蔽子进程中的 `OPENAI_API_KEY`，强制走 `~/.codex/auth.json` 的 ChatGPT 订阅 OAuth 会话与内置 `$imagegen` 生图能力。
- **逐格生成 + 断点续跑（`per_panel` + 默认 `--resume`）**：先规划 `storyboard.json`，再逐张生成 `panel_01.png` ~ `panel_09.png`（带可配置冷却间隔 `panel_cooldown_seconds` 避免触发 Plus 滚动限流）；万一中途遇限流，再次运行自动跳过已生成的图片，不浪费订阅额度。
- **分镜落盘与归档**：M2 从每次尝试的独立暂存目录校验 PNG，成功后更新 `panels/panel_XX.png`。重绘前一版保存在该套作品的 `previous/` 下。
- **Web 访问权限**：游客可预览当日公开缩略图；会员登录后可下载可见作品并提交生图申请；管理员审批、排期和管理用户。登录使用 HTTP-only 会话 Cookie。
- **Linux 中文字体开箱即用**：一键脚本和 Dockerfile 自动安装 `fonts-noto-cjk`，海报版九宫格中文标题不乱码。

---

## WSL / Linux 云服务器快速部署（Git + uv）

### 1. 克隆仓库并一键初始化环境
```bash
git clone git@github.com:FanzhiZeng/anime-birthday.git
cd anime-birthday
bash deploy/setup_linux.sh
```
> 若本机/WSL 已有 `uv` 与 `codex`，只需执行 `uv sync` 即可完成环境准备。如需启用 Pixiv 官方 AppAPI 支持，可执行 `uv sync --extra pixiv`。

### 2. 登录你的 ChatGPT 订阅账号（无需 API Key）
- **方式 A：设备码登录（无头云服务器最推荐）**
  ```bash
  codex login --device-auth
  ```
- **方式 B：从已登录机器同步凭证**
  ```bash
  scp ~/.codex/auth.json user@your-server:~/.codex/auth.json
  ```
- 验证订阅登录状态：
  ```bash
  uv run anime-bday --check-auth
  ```

### 3. 配置初始管理员

首次初始化数据库前在 `.env` 设置管理员账号。本地 HTTP 使用以下 Cookie 设置；部署 HTTPS 时将 `WEB_COOKIE_SECURE` 改为 `true`。
```env
ADMIN_USER=admin
ADMIN_PASS=你的高强度密码
WEB_COOKIE_SECURE=false
# 可选：Pixiv 热门参考图凭证
# PIXIV_REFRESH_TOKEN=
```

### 4. 测试运行与启动 Web 画廊
```bash
# 运行自动化测试
uv run python -m unittest discover -s tests -v

# M2 首次使用时同步生日角色库、补全近期角色，再从 SQLite 查看今日排期
uv run anime-bday-sync --limit 4000 --enrich-days 30
uv run anime-bday --list-today

# 离线 Mock 生成一套九宫格预览（不消耗订阅额度）
uv run anime-bday --mock

# 手动任务先停在封面确认。用上一条命令输出的 run_id 继续
uv run anime-bday --mock --mode manual
uv run anime-bday --mock --run-id RUN_ID --confirm-cover

# 真实消耗 ChatGPT 订阅额度生成今日寿星 9 宫格
./deploy/run_daily.sh

# 启动单 worker FastAPI 服务，健康检查位于 /api/health
uv run anime-bday-web --host 127.0.0.1 --port 8787
```

打开 `http://127.0.0.1:8787/` 进入生贺画册。主页与生日历可进入角色详情；使用管理员账号登录后可进入管理后台。单机预览使用 `uv run anime-bday-web --mock`，与 `anime-bday --mock` 共用隔离的 `data/_mock/`。正式数据保存在 `data/anime_bday.db` 和 `data/runs/`。接口见 [API 契约](docs/03_api_and_frontend_contract.md)。

在 WSL 中运行时，建议将 `pipeline.data_dir` 设为 Linux 文件系统中的目录，并在同一 WSL 环境查询运行中的 SQLite 数据库。需要在 Windows 查看记录时，先导出在线备份，再打开快照。

Web 服务内置生成队列、定时发布和通知心跳。已有独立 scheduler、daily.timer 或 cron 的部署应先停用旧触发器。配置 `notify.site_url` 为收件人可访问的站点地址，SMTP 和 Webhook 凭证放入本地 `.env`。

### 5. 启用 systemd 常驻 Web 画廊 + 每日定时生成

1 核 2 GB VPS 上先用 `swapon --show --bytes` 检查总 Swap，配置至少 2 GiB。交换空间须在宿主机启用并配置为重启后自动挂载；WSL 由 Windows 的 `.wslconfig` 管理。保持单 worker，`codex.max_concurrency` 初始设为 1。

将 `deploy/systemd/*.service` 中的 `ubuntu` 和 `/opt/anime-birthday-pipeline` 替换为你云服务器的实际用户名和目录，然后：
```bash
sudo cp deploy/systemd/anime-bday-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now anime-bday-web.service
```
配合 `deploy/Caddyfile.example`（或 Nginx）反向代理 `127.0.0.1:8787`，即可通过 HTTPS 域名访问和下载每日生贺九宫格。

### 6. 在线备份 SQLite

以服务用户运行 `bash deploy/backup_db.sh`，脚本通过 SQLite 在线备份接口生成一致快照，完成校验后打印备份路径。默认目录为 `data/backups/`，自定义数据目录时可传入源数据库和备份目录。可在服务用户的 crontab 中设置每日备份，例如：

```cron
15 2 * * * /bin/bash /opt/anime-birthday-pipeline/deploy/backup_db.sh
```

每个源库使用独立备份目录。脚本默认保留最近 14 份快照，新快照通过校验后才清理旧快照。例如，`BACKUP_KEEP=30 bash deploy/backup_db.sh` 保留 30 份。`BACKUP_KEEP` 须为正整数。

数据库快照仅包含索引与业务记录；恢复作品还需要备份对应的 `data/runs/` 与 `data/avatars/`。恢复前停服务，保留完整旧数据目录，将快照恢复到新目录中的 `anime_bday.db` 并配套恢复媒体，再启动服务。

---

## Docker 部署（可选）
```bash
docker compose up -d --build
```

---

## 常用 CLI 参数
```bash
uv run anime-bday --check-auth                 # 检查 Codex 订阅登录状态
uv run anime-bday --list-today                 # 查看今日候选寿星列表
uv run anime-bday --date 07-25 --pick 2        # 指定日期与人气顺位
uv run anime-bday --character "Makise Kurisu"  # 手动指定角色生成
uv run anime-bday                              # 默认开启断点续跑，补齐缺失分镜
uv run anime-bday --no-resume                  # 强制忽略已有分镜全部重画
```
