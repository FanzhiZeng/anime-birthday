<div align="center">

# Anime Birthday Gallery · 二次元生贺画册

轻量级、可自托管的二次元女性角色生贺插画自动生成与画册系统

<p>
  <strong>简体中文</strong> ·
  <a href="./README_en.md">English</a>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-WAL-003B57?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite WAL" />
  <img src="https://img.shields.io/badge/Codex_CLI-Subscription-111111?style=flat-square" alt="Codex CLI Subscription" />
</p>

</div>

系统每日从本地 366 天角色库挑选寿星，自动采集参考图，依托 **Codex CLI（ChatGPT Plus / Pro 订阅内置 `$imagegen`，无需 `OPENAI_API_KEY`）** 规划并绘制覆盖全天时刻的系列生贺插画与封面，自动合成纯净版 / 海报版合集并打包下载，同时提供带权限隔离的轻量 Web 画册、管理后台与邮件 / Webhook 生日推送。

项目采用 **`uv`** 管理 Python 虚拟环境与命令行入口（`anime-bday-web` / `anime-bday-sync` / `anime-bday-admin` / `anime-bday`）。

---

## 核心特性

- **零 API 费用的两阶段生图管线**：默认使用 Codex ChatGPT 订阅模式（自动隔离 `OPENAI_API_KEY`），先规划分镜、社媒文案并生成封面作为视觉锚点，再以封面为首位参考图绘制系列分镜（支持逐格与批量生图、漏图自动单格补画），支持断点续跑与单格独立重绘（旧版自动归档至 `previous/`）。
- **本地 366 天角色库与风格预设**：通过 `anime-bday-sync` 从 AniList 建立本地 SQLite 角色库，按需懒加载 Bangumi / 萌娘百科大陆中文名与 WebP 头像；内置 6 套画风预设，支持后台自定义当日角色排期。
- **三角色权限隔离的轻量 Web 画册**：基于 FastAPI 与零构建原生 ES Modules SPA，关闭公开注册：
  - **游客**：浏览当日公开作品的 WebP 缩略图与社媒文案（不开放历史日期、原图 PNG 与 ZIP 下载）；
  - **会员**（管理员创建）：浏览全部历史作品、下载原图与合集 ZIP、一键复制社媒文案、提交整套生图或单图重绘申请、管理个人邮件订阅；
  - **管理员**：审批申请、封面确认与发布前审批、单图重绘与单图可见性控制（公开 / 会员 / 隐藏，合集与 ZIP 自动解耦重建）、排期调序、定时与通知配置、用户与磁盘维护。
- **提前生成、定时发布与推送通知**：Web 服务内置任务队列与定时心跳，支持提前生成草稿（默认隐藏）、目标日 00:00 自动或审后发布，以及到点通过 SMTP 邮件（含退订链接）与飞书 / 企微 / 钉钉 / Telegram Webhook 推送当日寿星。
- **轻量易部署**：单文件 SQLite（WAL 模式）+ 单进程单 Worker Uvicorn + 流式自适应拼图与缩略图，零前端构建工具与外部数据库依赖，配套一键初始化与无停机 SQLite 在线备份脚本。

---

## 本地 / WSL 零额度体验（Mock 模式）

无需登录 Codex 或消耗订阅额度，所有 Mock 数据完全隔离在 `data/_mock/` 下：

```bash
# 1. 克隆项目并同步锁定依赖（如需 Pixiv 官方 AppAPI 支持，可加 --extra pixiv）
git clone git@github.com:FanzhiZeng/anime-birthday.git
cd anime-birthday
uv sync --locked

# 2. 准备配置文件与初始管理员
cp .env.example .env
cp config.example.yaml config.yaml
# 编辑 .env 设置 ADMIN_USER、ADMIN_PASS，本地 HTTP 保持 WEB_COOKIE_SECURE=false

# 3. 同步 Mock 角色库并离线生成预览作品
uv run anime-bday-sync --mock
uv run anime-bday --mock

# 可选：体验手动确认模式（生成封面后暂停，再确认继续）
uv run anime-bday --mock --mode manual
uv run anime-bday --mock --run-id <上一条命令输出的 run_id> --confirm-cover

# 4. 启动 Mock Web 画册
uv run anime-bday-web --mock --host 127.0.0.1 --port 8787
```

浏览器打开 `http://127.0.0.1:8787/` 即可体验画册与管理后台（健康检查端点：`/api/health`）。

> **WSL 使用提示**：建议将 `config.yaml` 中的 `pipeline.data_dir` 设为 Linux 文件系统目录，并在同一 WSL 环境中访问运行中的 SQLite 数据库；如需在 Windows 侧查看数据，请先用在线备份脚本导出快照再打开。

---

## Linux 服务器正式部署（Git + uv + systemd）

### 1. 初始化运行环境

```bash
git clone git@github.com:FanzhiZeng/anime-birthday.git
cd anime-birthday
bash deploy/setup_linux.sh
```

脚本会自动安装中文字体（`fonts-noto-cjk`）、`uv`、Node.js 22 与 Codex CLI，执行 `uv sync --locked`，并检查系统 Swap 容量。

> **低内存主机提示**：建议通过 `swapon --show --bytes` 确认宿主机已启用至少 **2 GiB Swap**（并配置开机自动挂载；WSL 由 Windows 的 `.wslconfig` 管理），同时保持单 Worker 运行并将 `codex.max_concurrency` 保持为 `1`。

### 2. 登录 ChatGPT 订阅账号（无需 API Key）

- **方式 A：设备码登录（无头服务器推荐）**
  ```bash
  codex login --device-auth
  ```
- **方式 B：从本机同步凭证**
  ```bash
  scp ~/.codex/auth.json user@your-server:~/.codex/auth.json
  ```
- 验证登录状态：
  ```bash
  uv run anime-bday --check-auth
  ```

### 3. 配置 `.env` 与 `config.yaml`

项目遵循「敏感凭证放 `.env`、常规参数放 `config.yaml`、排期策略可在后台在线修改」的原则：

- **`.env`**（首次初始化数据库前设置管理员账号；HTTPS 反代部署时务必开启安全 Cookie）：
  ```env
  ADMIN_USER=admin
  ADMIN_PASS=你的高强度密码
  WEB_COOKIE_SECURE=true

  # 可选：Pixiv 参考图凭证
  # PIXIV_REFRESH_TOKEN=

  # 可选：SMTP 邮件与 Webhook 生日推送凭证（见 .env.example）
  # SMTP_HOST=
  # SMTP_PORT=465
  # SMTP_USER=
  # SMTP_PASS=
  # SMTP_FROM=
  # WEBHOOK_FEISHU_URL=
  ```
- **`config.yaml`**（由 `config.example.yaml` 复制生成）：
  - 若启用通知推送，请填写 `notify.site_url` 为外部可访问的站点地址（用于邮件角色链接与退订链接）；
  - 可按需调整 `codex.strategy`（`per_panel` 或 `batch_session`）、`pipeline.data_dir` 与默认排期参数。

### 4. 首次同步角色库并创建账号

```bash
# 从 AniList 同步 366 天角色库，并补全未来 30 天大陆中文名与本地头像
uv run anime-bday-sync --limit 4000 --enrich-days 30

# 查看今日候选寿星
uv run anime-bday --list-today

# 可选：命令行创建普通会员账号（也可在 Web 管理后台创建）
uv run anime-bday-admin create-user friend1
```

### 5. 启用 systemd 常驻服务与 HTTPS 反代

Web 服务内置单例任务队列、定时发布与通知心跳，**只需启用 `anime-bday-web.service` 即可**（切勿同时启用旧版独立的 `anime-bday-daily.timer` 或外部生图 cron，以免重复触发任务）。

将 `deploy/systemd/anime-bday-web.service` 中的 `ubuntu` 和 `/opt/anime-birthday` 替换为实际用户名与项目目录后：

```bash
sudo cp deploy/systemd/anime-bday-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now anime-bday-web.service
```

配合 [deploy/Caddyfile.example](deploy/Caddyfile.example)（或 Nginx）反向代理本地 `127.0.0.1:8787` 并终结 HTTPS（反代需保留外部 `Host`，并传递 `X-Forwarded-For` 与 `X-Forwarded-Proto`）。

### 6. 定时在线备份 SQLite

以服务用户运行 `bash deploy/backup_db.sh`，脚本通过 SQLite 在线备份接口生成一致性快照，经 `PRAGMA quick_check` 校验通过后输出备份路径，并自动清理过期快照（默认保留最近 14 份，可通过正整数 `BACKUP_KEEP` 调整，如 `BACKUP_KEEP=30`）：

```bash
bash deploy/backup_db.sh
```

建议在服务用户的 crontab 中配置每日备份（默认目录为 `data/backups/`，自定义目录可传入源库路径与备份目录）：

```cron
15 2 * * * /bin/bash /opt/anime-birthday/deploy/backup_db.sh
```

> 数据库快照仅包含索引与业务记录；完整恢复作品需同时备份 `data/runs/` 与 `data/avatars/`。恢复前请先停止服务，保留旧目录后恢复快照与媒体文件，再重启服务。

---

## Docker 部署（可选）

使用前请先在宿主机准备好 `.env`、`config.yaml` 以及已完成登录的 `~/.codex/auth.json`：

```bash
cp .env.example .env
cp config.example.yaml config.yaml
# 编辑 .env 与 config.yaml 后启动容器（默认仅映射宿主机 127.0.0.1:8787）
docker compose up -d --build

# 首次启动后同步角色库
docker compose exec anime-bday-web uv run --locked anime-bday-sync --limit 4000 --enrich-days 30
```

> 若通过宿主机 Caddy / Nginx 反向代理容器端口，请注意容器内看到的代理来源地址可能不是 `127.0.0.1`；生产 HTTPS 部署请确保 `.env` 中 `WEB_COOKIE_SECURE=true`。

---

## 常用 CLI 速查

```bash
# Web 画册服务（单 Worker，内置队列与定时心跳）
uv run anime-bday-web --host 127.0.0.1 --port 8787
uv run anime-bday-web --mock --host 127.0.0.1 --port 8787

# 角色库增量同步与中文名/头像补全
uv run anime-bday-sync --limit 4000 --enrich-days 30
uv run anime-bday-sync --mock

# 账号管理（交互式设置密码）
uv run anime-bday-admin create-user alice
uv run anime-bday-admin create-user admin2 --role admin

# 手动触发 / 调试生图管线
uv run anime-bday --check-auth                      # 检查 Codex 订阅登录状态
uv run anime-bday --list-today                      # 查看今日候选寿星列表
uv run anime-bday --date 07-25 --pick 2             # 指定日期与顺位生成
uv run anime-bday --character "Frieren" --style watercolor_pastel
uv run anime-bday --mode manual                     # 封面确认模式
uv run anime-bday --run-id <RUN_ID> --confirm-cover # 确认封面并继续生成
uv run anime-bday --no-resume                       # 新建一套作品而不续跑已有草稿

# 运行全量自动化测试
uv run python -m unittest discover -s tests -v
```

---

## 项目文档

- [架构与需求说明](docs/01_architecture_and_requirements.md)
- [数据库与存储规范](docs/02_database_and_storage_spec.md)
- [REST API 与前端规范](docs/03_api_and_frontend_contract.md)
- [里程碑与上线检查清单](docs/04_roadmap_and_collaboration.md)
