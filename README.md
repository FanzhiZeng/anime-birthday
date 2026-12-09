# Anime Birthday 9-Grid Pipeline（二次元角色「生日的一天」九宫格自动生成管线）

部署在云服务器上每天自动运行的二次元生贺图管线：获取当日人气最高寿星 → 抓取官图/Pixiv/Safebooru 参考图 → 由 **Codex CLI（绑定 ChatGPT Plus / Pro 订阅额度，无需 `OPENAI_API_KEY`）** 规划「该角色生日的一天」9 宫格分镜并通过内置 **`$imagegen`** 结合参考图 `-i` 生成 9 张生贺图 → 自动拼接 **3×3 九宫格（纯净版 + 海报版）** 并打包 ZIP → 通过轻量 Web 画廊随时浏览和下载。

项目采用 **`uv`** 管理 Python 虚拟环境与命令行入口（`anime-bday` / `anime-bday-web`）。

---

## 核心特性（云服务器 + ChatGPT 订阅额度专属优化）

- **纯 ChatGPT 订阅额度生图（零 API 费用）**：默认 `codex.image_mode: "subscription"`，执行 `codex exec` 时会自动屏蔽子进程中的 `OPENAI_API_KEY`，强制走 `~/.codex/auth.json` 的 ChatGPT 订阅 OAuth 会话与内置 `$imagegen` 生图能力。
- **逐格生成 + 断点续跑（`per_panel` + 默认 `--resume`）**：先规划 `storyboard.json`，再逐张生成 `panel_01.png` ~ `panel_09.png`（带可配置冷却间隔 `panel_cooldown_seconds` 避免触发 Plus 滚动限流）；万一中途遇限流，再次运行自动跳过已生成的图片，不浪费订阅额度。
- **分镜落盘与归档**：M2 从每次尝试的独立暂存目录校验 PNG，成功后更新 `panels/panel_XX.png`。重绘前一版保存在该套作品的 `previous/` 下。
- **公网 Web 访问保护**：在 `.env` 中设置 `WEB_AUTH_USER` 和 `WEB_AUTH_PASS` 即可开启 HTTP Basic Auth，防止陌生人点击网页「手动生成」消耗你的订阅额度。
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

### 3. 配置 Web 密码保护（公网部署推荐）
编辑 `.env`（无需填 `OPENAI_API_KEY`）：
```env
WEB_AUTH_USER=admin
WEB_AUTH_PASS=你的高强度密码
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

# 启动轻量 Web 画廊（浏览器访问 http://127.0.0.1:8787 ）
uv run anime-bday-web --host 0.0.0.0 --port 8787
```

M2 命令行输出作品目录和发布状态。正式运行使用 `data/anime_bday.db` 与 `data/runs/`，Mock 预览使用 `data/_mock/`。手动任务生成结束后等待成品审批。当前 Web 画廊读取旧版 manifest，SQLite 作品的 Web 审批与下载属于 M3。

使用 M2 提前生成、到期发布和通知时，运行一个 `uv run anime-bday --scheduler` 常驻进程。已有 daily.timer 或 cron 定时生成的部署应先停用旧触发器。配置 `notify.site_url` 为收件人可访问的站点地址，SMTP 和 Webhook 凭证放入本地 `.env`。

### 5. 启用 systemd 常驻 Web 画廊 + 每日定时生成
将 `deploy/systemd/*.service` 中的 `ubuntu` 和 `/opt/anime-birthday-pipeline` 替换为你云服务器的实际用户名和目录，然后：
```bash
sudo cp deploy/systemd/anime-bday-web.service /etc/systemd/system/
sudo cp deploy/systemd/anime-bday-daily.service /etc/systemd/system/
sudo cp deploy/systemd/anime-bday-daily.timer /etc/systemd/system/

sudo systemctl daemon-reload
sudo systemctl enable --now anime-bday-web.service anime-bday-daily.timer
systemctl list-timers anime-bday-daily.timer
```
配合 `deploy/Caddyfile.example`（或 Nginx）反向代理 `127.0.0.1:8787`，即可通过 HTTPS 域名访问和下载每日生贺九宫格。

---

## Docker 部署（可选）
```bash
docker compose up -d --build
# 宿主机 crontab 每日 08:00 触发容器内生成：
# 0 8 * * * docker exec anime-bday-web uv run anime-bday >> /opt/anime-birthday/logs/cron.log 2>&1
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
