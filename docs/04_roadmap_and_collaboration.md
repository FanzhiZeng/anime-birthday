# 04 · 里程碑计划与多模型协作开发指南（v1.0）

> 本文档面向 **开发者 + Antigravity + GPT 6.2 astra** 三方协作，明确开发/测试环境、M1–M4 里程碑拆解、并行分工边界（防文件冲突）、交接门禁与 1c2g 上线检查清单。

---

## 1. 开发、测试与部署环境约定

- **Windows 侧代码目录**：`d:\project\anime-birthday`
- **WSL 开发与实测环境**：`wsl -d luo`，项目路径 `/home/luo/project/anime-birthday`（独立 Git 克隆，通过 `git` 与 GitHub/Windows 同步；已配 `.venv`、`uv` 与 Linux 运行环境）
- **开发验证闭环**：
  1. 单元与集成测试（离线 Mock，零额度消耗）：
     ```bash
     uv run python -m unittest discover -s tests -v
     ```
  2. WSL 本地联调 Web 服务（HTTP 模式，`WEB_COOKIE_SECURE=false`）：
     ```bash
     uv run anime-bday-web --host 127.0.0.1 --port 8787
     ```
  3. WSL 真实 Codex 策略验证（测试 `batch_session` vs `per_panel` 落盘准确率）：
     ```bash
     uv run anime-bday --check-auth
     ```
- **跨平台注意事项**：
  - `.sh` 脚本与配置文件保持 LF 换行（已受 `.gitattributes` 约束）。
  - `.env`、`data/`、`logs/`、`~/.codex/auth.json` 严禁提交到 Git。

---

## 2. 模块文件全景与归属规划

```text
anime-birthday/
├── pyproject.toml                       # [M1] 新增 fastapi, uvicorn[standard], python-multipart；注册新 CLI
├── config.yaml / config.example.yaml    # [M1] 新增 scheduler / codex.strategy+batch_size / notify / web cookie 配置
├── .env.example                         # [M1] 新增 ADMIN_USER/PASS, WEB_COOKIE_SECURE, SMTP_*, WEBHOOK_*
├── docs/                                # 唯一规范文档（01~04）
├── anime_bday/
│   ├── config.py                        # [M1] 扩展配置 dataclass + 时区辅助函数 now_tz()/today_tz()
│   ├── presets.py                       # [M1][NEW] 6 套风格预设 + Prompt 注入器
│   ├── db.py                            # [M1][NEW] SQLite WAL 连接、9 表建表、CRUD、阶段凭据与成品审批记录
│   ├── auth.py                          # [M1][NEW] scrypt 密码哈希、Session Cookie、三角色 RBAC
│   ├── sync_characters.py               # [M2-A][NEW] anime-bday-sync：Top 4000 生日库 + 限速/懒加载大陆中文名与头像
│   ├── codex_runner.py                  # [M2-A][UPG] Stage A 规划+封面、Stage B (batch_session/per_panel)、单格重绘
│   ├── grid_composer.py                 # [M2-A][UPG] 自适应 1..10 图拼图（流式释放内存）、双可见集去重、WebP 缩略图、ZIP
│   ├── pipeline.py                      # [M2-A][UPG] 打通 DB/封面/自适应合集，保留现有 CLI 参数兼容
│   ├── scheduler.py                     # [M2-B][NEW] 持久化单例任务队列 + 30s 心跳（提前生成 + 00:00 自动公开 + 重启恢复）
│   ├── notifier.py                      # [M2-B][NEW] Webhook（飞书/企微/钉钉/TG）+ SMTP HTML 邮件批量订阅推送
│   └── web/
│       ├── app.py                       # [M3][NEW] FastAPI 主应用、lifespan、安全响应头与 Fetch Metadata 中间件
│       ├── deps.py                      # [M3][NEW] FastAPI RBAC 依赖注入（require_member / require_admin / media auth）
│       ├── routes_public.py             # [M3][NEW] 登录登出、主页、今日生日、角色查看、媒体安全流、一键退订
│       ├── routes_member.py             # [M3][NEW] 个人邮箱订阅、整套生图申请、单图 Comment 重绘申请、任务进度
│       ├── routes_admin.py              # [M3][NEW] 排期排序、生成/封面确认/重绘/可见性/提前发布、审批、定时、用户、清理
│       ├── server.py                    # [M3][UPG] 兼容层：anime-bday-web 入口改由 uvicorn 启动 app:app（workers=1）
│       └── static/                      # [M4][UPG] 原生 ES Modules 4 页面 SPA（遵循 docs/03 现代 Web 规范）
├── deploy/                              # [M4][UPG] 1c2g Swap 检查、systemd 单 worker 配置、SQLite 备份脚本
└── tests/
    ├── test_pipeline.py                 # 保留并升级兼容现有测试
    ├── test_db_and_auth.py              # [M1] SQLite 9 表 CRUD、排序、RBAC、Session、重启恢复测试
    ├── test_sync_and_engine.py          # [M2-A] Sync Mock、封面锚点、batch_session/per_panel、previous/ 归档重绘、自适应拼图测试
    ├── test_scheduler_and_notify.py     # [M2-B] 提前生成->隐藏->0点自动发布、单图 scheduled_visibility 保留、邮件/Webhook Mock 测试
    └── test_web_api_e2e.py              # [M3/M4] FastAPI 全接口、游客防原图 403、Fetch Metadata、审批重绘闭环 E2E 测试
```

---

## 3. 分阶段里程碑与双模型协作分工

### 协作铁律（开发与测试分离：GPT 6.2 astra 开发 ↔ Antigravity 审阅与测试）

1. **角色分离（测开分离）**：
   - **GPT 6.2 astra（主力开发）**：负责按 `docs/01~04` 实现各里程碑生产代码并在独立分支提交（无需自行编写大规模单元测试，可保留最小自检）。
   - **Antigravity（独立 Code Review + 单元测试负责人）**：负责按契约逐行 Review 代码，输出问题清单到 `review.md`，并在对应分支独立编写和运行全面单元测试/边界测试（`tests/`），确保开发者不“自审自测”。
2. **契约先行，严禁私自改字段**：表列名以 `docs/02_database_and_storage_spec.md` 为准，API 路由与 JSON 字段以 `docs/03_api_and_frontend_contract.md` 为准。确实需要微调时，必须先改文档并记录在交接说明中。
3. **测试即合并门禁**：每个里程碑须经 Antigravity Review 通过且独立编写的全量 `unittest` 在本地/WSL 全部通过后，再合并回 `main`。

---

### Milestone 1（单模型收口）：数据底座、配置与权限层
- **建议执行方**：单模型独立完成（推荐由当前熟悉全库的模型一气呵成）。
- **改动文件**：`pyproject.toml`、`config.yaml`、`config.example.yaml`、`.env.example`、`anime_bday/config.py`、`anime_bday/presets.py`、`anime_bday/db.py`、`anime_bday/auth.py`、`tests/test_db_and_auth.py`。
- **关键交付**：
  - 安装 FastAPI/Uvicorn/python-multipart 依赖，注册 `anime-bday-sync`、`anime-bday-admin` CLI；
  - 实现 9 张表幂等建表、WAL 连接池、`now_tz()`/`today_tz()` 时区工具。v1.0 从空库启动，旧作品迁移与旧链接兼容不列入交付；
  - 实现 `scrypt` 密码哈希、Cookie Session、`ADMIN_USER/PASS` 自动初始化与 `anime-bday-admin create-user` CLI；
  - 实现 6 套风格预设模块。
- **验收门禁**：`test_db_and_auth.py` 全绿，覆盖当日排序优先级、多套 run 选择、Session 过期、`email_subscribers` 唯一性、Crash Recovery 状态重置。

---

### Milestone 2（可双模型并行，文件零重叠）：生图拼图引擎 × 调度通知引擎

M1 合并后，可将后端核心拆为完全不重叠的两条轨道，由 **Antigravity** 与 **GPT 6.2 astra** 并行开发：

#### 轨道 M2-A：本地角色库、两阶段生图与自适应拼图
- **独占文件**：`anime_bday/sync_characters.py`、`anime_bday/codex_runner.py`、`anime_bday/grid_composer.py`、`anime_bday/pipeline.py`、`tests/test_sync_and_engine.py`。
- **关键交付**：
  - `anime-bday-sync`：扫描 AniList Top 4000 仅入库含生日角色，输出 366 天覆盖报告；支持 `--enrich-days 30` 限速补全未来 30 天大陆中文名与本地 WebP 头像 + `ensure_character_zh_enriched()` 懒加载单角色补全 + `--mock` 离线模式；
  - `codex_runner.py`：实现 Stage A（输出 `social_copy_zh` + `cover_prompt` + 9 格分镜 + 生成 `cover/cover.png`）、Stage B（强制 `cover` 为 `-i` 首图，支持 `batch_session(batch_size=3)` 漏图自动回退 `per_panel`）、以及单格重绘 `redraw_single_panel`（按本次尝试收图，当前路径固定，旧版归档至 `previous/`）；
  - `grid_composer.py`：实现 `1..10` 张自适应拼图（流式打开/关闭图片防 OOM）、`public` 与 `members` 双集智能去重、480px WebP 缩略图、按可见范围打包 ZIP、旧合集自动清理，以及**与 Codex 生图队列完全解耦的轻量 `ArtifactRebuilder`**（按 `run_id` 串行锁 + 输入签名比对防并发旧结果覆盖）。
- **验收门禁**：Mock 模式完整跑通「同步角色 → Stage A 生成封面 → 重绘封面(v2) → Stage B 9 格 → 单格重绘(v2) → 分别按 1/4/6/8/9/10 张可见图重拼 → 校验 `hidden` 不进合集/ZIP、`members` 不进 `public` 合集」。

- **封面独立重绘验收**。九格生成后重绘封面并重启服务，核对九张分镜的文件摘要、版本及 `cover_version` 均与重绘前一致，恢复过程对这九格的生图调用次数为零。管理员随后仅重绘第 3 格，验证其余八格未被改动。
- **恢复与归档验收**。分别在规划完成、封面待确认、部分分镜已提交和只缺 ZIP 时中断，核对恢复后的调用记录：已完成阶段零重复调用。连续重绘第 3 格两次，逐一核对当前图、`previous/panel_03_1.png`、`previous/panel_03_2.png` 的内容；模拟切换时崩溃，验证重试后版本、数据库和文件一致。

#### 轨道 M2-B：单例持久队列、定时发布与推送通知
- **独占文件**：`anime_bday/scheduler.py`、`anime_bday/notifier.py`、`tests/test_scheduler_and_notify.py`。
- **关键交付**：
  - `scheduler.py`：基于 `jobs` 表的单例生图工作线程（`job_concurrency=1`），对外暴露 `enqueue_job()` 与进度回调落盘接口（通过依赖注入调用 M2-A 的引擎函数，Mock 测试时可直接注入桩函数）；服务启动自检同时扫描 `artifacts_dirty=1` 的套图交由独立 `ArtifactRebuilder` 自动恢复（不与 Codex 生图队列争抢）；
  - 30 秒心跳线程：执行「提前 `x` 天在 `y` 时按排序取 `top_z` 入队（初始隐藏）」+「到目标日零点复核完成状态、手动成品审批与产物就绪条件，满足后按预定可见范围发布」+「到 `notify_time` 触发推送」；
  - `notifier.py`：标准库 `urllib` Webhook（飞书/企微/钉钉/Telegram）与 `smtplib` HTML 邮件推送（内嵌 CID 缩略图、大陆中文名、社媒文案、直达链接、退订 Token）。
- **验收门禁**：模拟自动任务提前 1 天成功生成 → 校验游客/会员不可见 → 管理员把第 3 格 `scheduled_visibility` 改为 `hidden` → 模拟跨 00:00 触发发布 → 校验剩余 8 格自动公开成 8 图合集、第 3 格仍隐藏；Mock SMTP/Webhook 验证发信与防重复触发。另测自动任务零点只有 7/9 张仍为草稿，补齐后发布；手动任务完成后继续待审，审批早于零点则等到零点，审批晚于零点则当时发布。

#### M2 编程接口契约（已落盘至 `gemini/v2-test` 的 TDD 单元测试）

为了实现严格的测开分离，M2 单元测试已预先定义好以下公开模块入口（详见 `tests/test_sync_and_engine.py` 与 `tests/test_scheduler_and_notify.py`），GPT 开发 M2 时请对齐以下签名：

| 模块 | 公开函数 / 类 | 关键职责 |
| :--- | :--- | :--- |
| `sync_characters.py` | `ensure_character_zh_enriched(db, character_id, *, allow_network=True, mock=False, avatar_downloader=None)` | 单角色懒加载大陆中文名与 `<=256px` 本地 WebP 头像（幂等） |
| `sync_characters.py` | `enrich_upcoming_characters(db, *, days=30, today=None, allow_network=True, mock=False)` | 补全未来 N 天女性角色（支持跨年），CLI 支持 `--enrich-days` |
| `codex_runner.py` | `plan_and_generate_cover(db, run_id, *, mock=False, progress_cb=None)` | Stage A 规划、文案、封面锚点与确认门控 |
| `codex_runner.py` | `generate_panels_from_cover(db, run_id, *, mock=False, progress_cb=None, batch_gen_fn=None, single_gen_fn=None)` | Stage B（封面为首位 `-i`；`batch_session` 漏图回退 `per_panel`；封面换版不作废旧分镜） |
| `codex_runner.py` | `redraw_single_panel(db, run_id, panel_index, *, prompt=None, ref_paths=None, style_preset=None, mock=False, progress_cb=None, single_gen_fn=None)` | 单格重绘（独立暂存、归档 `previous/<name>_<ver>.<ext>`、已发布套图保持在线且该格保持 `hidden`） |
| `grid_composer.py` | `compose_adaptive_grid(images, *, output_clean, output_poster, output_clean_thumb, output_poster_thumb, character, grid_cfg, date_str, include_cover=False)` | `1..10` 张自适应拼图 + `<=480px` WebP 缩略图（流式释放内存） |
| `grid_composer.py` | `ArtifactRebuilder(db).rebuild_run(run_id)` & `cleanup_previous_versions(db, run_id=None)` | 解耦衍生物重建（双集去重、ZIP 不含 `social_copy_zh`、旧图清理跳过 `pending_swap`） |
| `scheduler.py` | `SchedulerService(db, *, stage_a_fn=None, stage_b_fn=None, redraw_fn=None, sync_fn=None, rebuilder=None, notifier_fn=None, clock_fn=None)` | `.startup_reconcile()`、`.enqueue_job(...)`、`.start()/.stop()`、`.tick_advance_generation(now)`、`.tick_publish_due(now)`、`.try_publish_run(run_id, *, now, skip_schedule=False)`、`.tick_notifications(now)` |
| `notifier.py` | `send_daily_notifications(db, *, target_date, site_url="", smtp_factory=None, http_post=None)` & `send_test_notification(...)` | 仅推当日已发布 `public` 寿星、HTML 邮件含退订 Token、Webhook 隔离失败、未配置静默跳过 |

---

### Milestone 3：FastAPI 全套路由与安全鉴权层
- **建议执行方**：单模型收口联调 M2-A 与 M2-B。
- **改动文件**：`anime_bday/web/app.py`、`anime_bday/web/deps.py`、`anime_bday/web/routes_public.py`、`anime_bday/web/routes_member.py`、`anime_bday/web/routes_admin.py`、`anime_bday/web/server.py`、`tests/test_web_api_e2e.py`。
- **关键交付**：
  - 完整实现 `docs/03` 中全部 REST API 与媒体安全流；
  - 在 `POST /api/auth/login` 调用 scrypt 前限制验证并发和登录尝试频率，按 1 核 2 GB 的内存预算验收；
  - 启用安全响应头、`__Host-session`/`bday_session` Cookie、登出 `Clear-Site-Data`、Fetch Metadata 中间件；
  - 升级 `anime-bday-web` 入口为单 Worker Uvicorn，支持原有 `--host`/`--port` 参数。
- **验收门禁**：`test_web_api_e2e.py` 全绿，重点验证：
  - 当前有一套已发布作品，同角色新建的待审套图仅管理员可预览；非管理员页面、媒体接口和推送仍只展示已发布作品。提前发布未完成或未审批套图返回 `409`。手动套图九格完成后，管理员先隐藏第 9 格或重绘第 3 格再审批发布，验证最终按最新状态发布 8 图/9 图合集。
  - 已发布套图发起第 3 格重绘：入队即把第 3 格设为 `hidden` 并通过独立重建器刷新为 8 图合集（整套不下架，且不被另一角色的生图队列阻塞）；重绘完成后第 3 格仍为 `hidden` 供管理员审图，满意后手动改回 `public` 即自动重建回 9 图合集。
  - 已发布图从公开改为隐藏，在重建暂停、失败及服务重启后检查原链接，所有受影响的旧合集、缩略图和 ZIP 均已停用（`artifacts_dirty=1`）。启动恢复或手动重试成功后一次启用新产物并检查 ZIP 成员。另测两次连续修改权限时旧重建结果无法生效。
  - 游客请求非今日生日列表返回 `403`；
  - 游客请求原图 PNG 或 ZIP（无论是否带 `?download=1`）一律 `403`；
  - 游客访问 `public` 缩略图返回 `200`，访问 `members`/`hidden` 缩略图返回 `403`；
  - 普通用户提交整套生图申请 & 单图 Comment 重绘申请 → 管理员审批采纳 → 上传参考图重绘 → 申请单变为 `completed`。

#### M3 编程接口契约（已落盘至 `gemini/v3-test` 的 TDD 端到端测试）

`tests/test_web_api_e2e.py` 使用零额外依赖的标准库 ASGI 驱动（不依赖 `httpx`）直接测试 FastAPI 应用，请对齐以下应用工厂入口与响应字段约定（其余 REST 路径与状态码严格遵循 `docs/03`）：

- `anime_bday.web.app.create_app(cfg: AppConfig | None = None, *, start_background: bool = False, clock_fn=None, notifier_fn=None, mock: bool = False) -> FastAPI`
  - 在 `lifespan` 启动时执行 `db.initialize()` 与 `scheduler.startup_reconcile()`，并将 `db`、`scheduler`、`rebuilder` 挂到 `app.state`；`start_background=True` 时启动后台 worker/心跳线程，关闭时释放连接与线程。
- 模块级默认导出 `anime_bday.web.app.app`（供 `uvicorn anime_bday.web.app:app --workers 1` 启动）。
- 关键响应包裹键：`GET /api/requests/mine` 返回 `{"requests": [...]}`，`POST /api/requests/redraw` 返回 `{"request": {...}}`，`POST /api/admin/runs` 返回 `{"run_id": ..., "job_id": ...}`，`GET /api/admin/birthdays/{mmdd}/order` 返回 `{"characters": [...]}`，`GET /api/admin/users` 返回 `{"users": [...]}`，`POST /api/admin/users` 返回 `{"user": {...}}`，`POST /api/admin/subscribers` 返回 `{"subscriber": {...}}`。

---

### Milestone 4：原生 ES Modules 四页面前端 & 1c2g 部署调优
- **建议执行方**：可由单个模型集中写完，或按「公共组件 + 主页/今日页」与「角色详情页 + 管理员后台」拆分。
- **改动文件**：`anime_bday/web/static/**`、`deploy/setup_linux.sh`、`deploy/systemd/anime-bday-web.service`、`deploy/backup_db.sh`、`README.md`。
- **关键交付**：
  - 严格按 `docs/03` 第 4 节规范实现 4 页面模块化前端（原生 `<dialog>` + Safari 回退、Scroll-Snap 轮播、图片 `fetchpriority`/`loading="lazy"`、零 `innerHTML` 拼接）；
  - 在主页和角色详情页切换套图，验证「复制文案」获取当前作品的完整文案。仅编辑文案后再次复制应得到新内容；会员与管理员 ZIP 均不含文案（含元数据），两个 ZIP 的内容摘要保持原值。
  - 后台 5 个 Tab 完整可用（生成申请、手动成品审批与实时队列 / 生日排期调序 / 定时任务与通知 / 用户与邮件订阅 / 角色库同步与旧图清理）；
  - 部署脚本补充 2GB Swap 自动检测与引导、`uvicorn --workers 1`、`sqlite3 .backup` 备份脚本。
- **验收门禁**：在 WSL 启动服务进行完整人工/浏览器走查（桌面 + 手机视口、三角色切换、真实 Codex 订阅测试 `batch_session` 跑 1 套完整角色）。

#### M4 前端与部署契约（已落盘至 `gemini/v4-test` 的 TDD 验收测试）

`tests/test_m4_frontend_and_deploy.py` 独立验证 M4 的前端模块化架构、现代 Web 规范、API 对齐与 1c2g 部署脚本（不锁死内部 JS 函数名或配色样式），GPT 开发 M4 时请对齐：

- **SPA 入口**：`GET /` 直接返回 `200 text/html`（`anime_bday/web/static/index.html`，移除 M3 临时 `/api/home` 重定向），且严格遵守 `script-src 'self'` CSP（零内联 `<script>`、零 `on*=` 事件属性、零外部 CDN 引用）。
- **模块化目录与导入图**：按 `docs/03` §4.1 拆分 `css/{tokens,base,components,pages}.css` 与 `js/{main,api,store,router}.js`、`js/components/{carousel,dialog,lightbox,redraw_modal,job_banner}.js`、`js/pages/{home,today,character,admin}.js`，所有模块自 `main.js` 可达、通过 `node --check` 语法检查且单文件不超过 1000 行。
- **Modern Web Guidance 与零 XSS**：原生 `<dialog>` + `.showModal()`（不手写 `role="dialog"` / `aria-modal`、不锁 `html`/`body` 滚动，用 `dialog:modal` & `dialog::backdrop` 的 `overscroll-behavior: contain`、`closedby="any"`/`"none"` + Safari `closedBy` 坐标回退 + `returnValue = ''`、原生 `popover`）；原生 Scroll-Snap 轮播（`scroll-snap-type: x mandatory`、`overscroll-behavior-x: contain`、`scroll-behavior: smooth` 仅置于 `@media (prefers-reduced-motion: no-preference)`、`scrollend` + `scroll` 回退）；图片 `fetchpriority="high"/"low"`、`loading="lazy"` 与 `aspect-ratio`；严禁 `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval`；主页与角色页支持 `social_copy_zh` 复制（`navigator.clipboard` + `execCommand` 兜底）。
- **1c2g 部署与备份**：`deploy/setup_linux.sh` 校验/引导 2GB Swap 并更新为 `ADMIN_USER`/`ADMIN_PASS`（移除旧 `WEB_AUTH_*`）；新增 `deploy/backup_db.sh` 使用 SQLite 在线 `.backup`；`README.md` 补齐 1c2g 上线步骤（Swap、`WEB_COOKIE_SECURE`、`anime-bday-sync`、`backup_db.sh`）。

---

## 4. 每次模型交接标准模板

每次换模型（如 Antigravity 交棒给 GPT 6.2 astra，或反向交接）时，只需在对话里附上以下 4 条信息即可无缝衔接：

1. **当前完成的里程碑与分支/Commit**：例如 `M1 完成，commit abc1234`。
2. **待接手任务与独占文件范围**：例如 `请按 docs/01~04 实现 M2-B（仅修改 scheduler.py、notifier.py 和 test_scheduler_and_notify.py）`。
3. **契约变更记录**：若无变更写“严格遵循 `docs/02` 与 `docs/03`，无契约变更”；若有微调先更新对应文档并在此列明。
4. **测试结果**：`uv run python -m unittest discover -s tests -v` 的通过情况。

---

## 5. 1c2g 云服务器上线检查清单

- [ ] 服务器已启用至少 `2GB Swap`（`swapon --show` 可见）
- [ ] `systemd` 服务使用 `--workers 1` 启动 Uvicorn，且已停止旧版独立的 `anime-bday-daily.timer`（避免与内置心跳双重触发）
- [ ] `.env` 已配置强密码 `ADMIN_USER` / `ADMIN_PASS`、生产 HTTPS 反代下设置 `WEB_COOKIE_SECURE=true`
- [ ] 已在服务器完成 `codex login --device-auth` 且 `uv run anime-bday --check-auth` 返回 `logged_in: true`
- [ ] 已执行一次 `uv run anime-bday-sync --limit 4000 --enrich-days 30` 建立本地角色库
- [ ] 已在后台测试 Webhook / SMTP 邮件发送并确认退订链接可用
- [ ] 已配置 `deploy/backup_db.sh` 每日定时备份 `data/anime_bday.db`

---

## 6. v1.1+ 后续演进储备（v1.0 暂不做，已留好扩展位）

1. **中国区热度加权**：引入 Bangumi 收藏数 / 萌娘百科热度字段优化初始排序。
2. **小红书/抖音专属导出**：新增 3:4 竖版首图海报、统一底部日期条/轻水印导出。
3. **单格历史版本回退（Undo Redraw）**：直接复用 `panels.history_json` 已有结构，一键切回任意历史版本。
4. **对象存储归档（Cloudflare R2 / 阿里云 OSS）**：支持将历史原图归档至对象存储释放云服务器磁盘。
