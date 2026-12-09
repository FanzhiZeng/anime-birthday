# 01 · 系统架构与产品需求规范（v1.0）

> 本文档是 **二次元生贺九宫格（Anime Birthday Pipeline v1.0）** 的唯一产品与架构基准，适配 **WSL 开发测试 + 1c2g 云服务器正式部署 + Codex ChatGPT 订阅额度生图** 场景，供团队及多模型（Antigravity + GPT 6.2 astra）协同开发使用。

---

## 1. 产品定位与核心约束

- **定位（A+B）**：面向个人与少数朋友日常浏览/下载，图片可打包下载，主页和角色详情页提供「复制文案」按钮，方便发布到小红书、抖音、B站。
- **后台使用方式**：一位管理员负责审图、发布和可见性设置，按顺序操作。定时发布、重绘和衍生物重建仍按持久化状态执行。
- **生图计费约束（CRITICAL，见 `AGENTS.md`）**：
  - 默认 `codex.image_mode: "subscription"`，严格使用 Codex CLI 内置 `$imagegen` / `image_gen`（走 `~/.codex/auth.json` 订阅额度），执行子进程时自动清除 `OPENAI_API_KEY` 与 `OPENAI_BASE_URL`。
  - 禁止在非 `MOCK_MODE` 下用 Pillow/SVG 绘制假图替代真实生图；禁止在非显式 `API_TOOL_MODE` 下调用付费 REST API。
- **服务器资源约束（1c2g 云服务器）**：
  - **零独立数据库进程**：SQLite（WAL 模式）单文件持久化，省去 MySQL/PostgreSQL 约 300–500 MB 内存。
  - **单 Worker + 单例角色任务队列**：`uvicorn --workers 1`，后端同一时刻最多执行 **1 个角色任务**（`job_concurrency = 1`），其余任务在 `jobs` 表持久化排队，防止多角色并发导致 OOM。
  - **零常驻 Bot 进程**：每日推送仅用 Python 标准库 `smtplib` + `urllib`，常驻内存增量 `0 MB`。
  - **2G Swap + Pillow 内存即时释放 + WebP 缩略图**：页面浏览统一加载 `480px` WebP 缩略图，省带宽与内存。
- **全局时区铁律**：
  - 严禁在业务逻辑中直接调用无时区 `date.today()` / `datetime.now()`（云服务器系统时区常为 UTC）。
  - 所有「今日日期」、游客当日边界、定时任务触发、`00:00` 自动公开与邮件推送时间，均强制使用 `zoneinfo.ZoneInfo(cfg.scheduler.timezone)`（默认 `Asia/Shanghai`）。

---

## 2. 已定稿的关键设计决策

| 决策项 | 最终方案 |
| :--- | :--- |
| **同角色多套生贺图** | 允许同角色按风格/日期生成多套（不同 `run_id`）；角色详情页默认展示最新有效套图，并支持切换历史套图。 |
| **自适应拼图与封面** | 默认仅拼可见分镜（`1–9` 张），封面独立展示；单次 `run` 提供 `include_cover_in_grid` 开关（默认 `false`），开启后封面作为首张参与拼图（最多 `10` 张）。 |
| **角色范围与性别约束** | 默认只收录、展示与生成**女性角色**（`config.yaml` 中 `pipeline.preferred_gender: "female"`，`anime-bday-sync` 与定时任务按 `gender = 'Female'` 过滤）。 |
| **本地角色库覆盖与防限流** | `anime-bday-sync` 扫描 AniList Top **4,000** 热门角色，仅入库含有效生日字段的女性角色（保障全年 366 天高覆盖）。中文名与头像采用「离线繁简清洗 + 优先限速补全未来 30 天 + 查看/生成时懒加载回写 SQLite」，避免批量 429 封禁。 |
| **账号创建与通知密钥边界** | 不开放公开自助注册，普通用户账号仅由管理员在后台创建（首次启动通过 `.env` 初始化管理员或用 `anime-bday-admin` CLI）。SMTP 与 Webhook 凭证仅配置于 `.env`，不入 SQLite，后台仅管理 `notify_time`、订阅名单与测试推送。 |
| **游客防原图泄漏** | **严格隔离**：游客仅可访问当日已发布且 `visibility='public'` 的 `480px` WebP 缩略图（单图与合集均限缩略图）；所有原图 PNG 与 ZIP 无论是否带 `?download=1` 一律返回 `403`。 |
| **Codex 生图策略与并发** | 角色级任务并发恒为 `1`。单任务内支持两种可配策略：`per_panel`（每格独立 `codex exec`，`max_concurrency` 默认 `1`，开 2G Swap 后可调 `2`）与 `batch_session`（单进程分批，默认 `batch_size=3`，1 个 session 内模型并行画 3 张，漏图自动回退 `per_panel` 单格补齐）。可在 WSL 实测后于 `config.yaml` 自由切换。 |
| **重绘版本文件管理** | 当前封面和分镜使用固定文件名，如 `cover/cover.png`、`panels/panel_03.png`。每套作品的 `previous/` 按 `<image_name>_<version>.<ext>` 保存被替换的版本，如 `previous/panel_03_1.png`。 |
| **普通用户申请审批** | 普通用户的「整套生图申请」与「单图附 Comment 重绘申请」全部进入 `generation_requests` 审批队列，管理员通过/采纳后才进入生图队列，保护订阅额度。 |

---

## 3. 整体技术架构

- **后端**：FastAPI + Uvicorn（单 worker，常驻 ~50–65 MB RAM），模块化拆分为 `db.py`、`auth.py`、`presets.py`、`sync_characters.py`、`codex_runner.py`、`grid_composer.py`、`scheduler.py`、`notifier.py`、`pipeline.py` 与 `web/` 路由层。
- **数据层**：SQLite 3（`data/anime_bday.db`，WAL 模式 + 外键约束），为**唯一业务真相源**；本地文件存放在 `data/avatars/` 与 `data/runs/<run_id>/`。
- **前端**：零构建、原生 **ES Modules SPA**（`<script type="module">`），遵循现代 Web Baseline 规范（原生 `<dialog>`、`popover`、CSS Scroll Snap 轮播等，详见 `docs/03_api_and_frontend_contract.md`）。

```mermaid
flowchart TB
  subgraph Client["前端 4 页面 ES Modules SPA（桌面/手机自适应）"]
    P1["主页 #/：轮播生贺角色 + 社媒文案复制"]
    P2["今日生日 #/today：本地角色排期列表"]
    P3["角色查看 #/character/:id：档案/多套切换/合集/下载/申请/重绘"]
    P4["管理后台 #/admin：审批/排期/定时/用户订阅/系统"]
  end

  subgraph Web["FastAPI 单 Worker 服务 (~55MB RAM)"]
    Sec["安全中间件（Fetch Metadata / CSP / Cookie Session / RBAC）"]
    Routes["Public / Member / Admin REST API + 媒体鉴权流"]
    Sched["30s 轻量心跳 + 单例持久队列（job_concurrency=1）"]
    Notify["Webhook + SMTP 邮件订阅推送"]
  end

  subgraph Engine["两阶段生图与自适应拼图引擎"]
    Sync["anime-bday-sync：AniList Top4000 有生日角色 + 懒加载大陆中文名"]
    StageA["Stage A：风格预设 + 角色档案 -> 分镜/文案 + 封面锚点 cover.png"]
    Gate{"需要人工确认封面？"}
    Wait["暂停 awaiting_cover_confirm（可重绘封面）"]
    StageB["Stage B：携带 cover 为首位 -i 参考图生成 9 宫格（batch_session / per_panel）"]
    Grid["自适应 N 图拼图（1..10张）+ public/members 双集 + WebP 缩略图 + ZIP"]
  end

  subgraph Store["本地持久化"]
    DB[("SQLite WAL: data/anime_bday.db")]
    FS["data/avatars/ & data/runs/<run_id>/"]
  end

  Client --> Sec --> Routes --> DB
  Routes --> Sched --> StageA --> Gate
  Gate -- "是" --> Wait --> StageB
  Gate -- "否" --> StageB
  StageB --> Grid --> FS
  Sched --> Notify
  Sync --> DB
```

---

## 4. 核心功能模块规范

### 4.1 风格预设系统（`anime_bday/presets.py`）

内置 **6 套**二次元风格预设（留空默认 `classic_cel`），分别注入到 Stage A 规划、封面 Prompt 与 9 格分镜 Prompt：

| Preset ID | 中文名称 | 视觉特征关键词 |
| :--- | :--- | :--- |
| `classic_cel` *(默认)* | 日系官方贺图风 | 明快高精赛璐璐、通透高光、轻小说/官方生贺立绘质感 |
| `cinematic_glow` | 剧场版电影光影 | 新海诚式高饱和天空与晚霞、丁达尔光束、电影景深 |
| `watercolor_soft` | 治愈水彩绘本风 | 柔和手绘水彩笔触、淡雅水彩纸纹、温暖童话氛围 |
| `chibi_sticker` | Q版手账萌系风 | 二头身可爱 Q 版、甜点与手账贴纸元素，适合社媒 |
| `fashion_magazine` | 时尚杂志封面风 | 潮流私服穿搭、精致棚拍布光、杂志大片质感 |
| `retro_90s` | 90年代复古赛璐璐 | 柔和胶片颗粒、经典复古动画色阶与怀旧光晕 |

### 4.2 两阶段封面锚点生成与单格重绘（`codex_runner.py`）

1. **Stage A（规划 + 封面锚点）**：
   - 输入角色档案、参考图（官图 + Pixiv/Safebooru）与选定 `style_preset`。
   - Codex 输出结构化 JSON：中国大陆简体中文名/作品名校验、`theme_summary_zh`、适配小红书/抖音/B站的 `social_copy_zh`（含话题标签）、`cover_prompt`（统一今日定妆造型）及 `panels[1..9]` 分镜。
   - 调用 `$imagegen` 生成封面锚点图 `cover/cover.png`（写入 `panels` 表 `panel_index=0`）。
2. **确认门控**：
   - `mode = "manual"`：任务暂停在 `awaiting_cover_confirm`。管理员在界面预览封面，可点击「确认封面并继续生成九宫格」，或修改 `cover_prompt` / 增删上传参考图 / 切换风格预设后「重绘封面」（更新 `cover/cover.png`，归档上一版）。
   - `mode = "auto"` 且 `scheduler_settings.auto_confirm_cover = 1`：自动标记 `cover_confirmed = 1` 直接进入 Stage B；若 `auto_confirm_cover = 0`，则同样停在 `awaiting_cover_confirm` 等待人工确认。
3. **Stage B（以封面为锚点生成 9 宫格）**：
   - 强制把当前有效 `cover/cover.png` 放在 `-i` 参考图列表首位，再附 1–2 张官图参考图。
   - **策略 1：`batch_session`**（单进程低内存）：按 `batch_size`（默认 `3`）拆批，每次仅启 1 个 `codex exec` 进程，在单个 session 内并行调用 `image_gen` 生成本批 3 张并按分镜编号写入本次尝试的暂存目录；每批结束后校验磁盘有效图，若有缺失自动回退 `per_panel` 单格补齐。
   - **策略 2：`per_panel`**（最稳兜底）：按 `max_concurrency`（默认 `1`，有 2G Swap 可调 `2`）逐格或小并发调用 `codex exec`，带错峰启动与失败重试。
4. **单格重绘（`panel_index ∈ 0..9`）**：
   - 支持编辑 `prompt`、增减参考图勾选、上传新参考图（保存到 `run_dir/references/upload_<ts>.png`）。
   - 重绘封面仅更新封面及引用它的产物。已有分镜继续有效，管理员可按需点选个别分镜重绘。
   - **仅影响单张图及其关联衍生物**：
     - 若对**已发布套图**发起单格重绘，入队时即立刻将该格 `visibility` 设为 `hidden`（并立即触发独立衍生物重建器停用并重拼含该图的合集/ZIP），**套图其余已发布图片继续在线不下架**。
     - 重绘在独立暂存目录生成并校验新图后，归档上一版至 `previous/`、原子替换当前图并递增 `version`，**新图保持 `hidden` 状态**供管理员审阅：满意则手动切回 `public` 或 `members`（自动触发衍生物重建），不满意可继续提交意见再次重绘；若重绘失败则保留原图与状态。
     - 若对**未发布草稿**发起单格重绘，完成后直接更新该格与草稿 `revision`，管理员可继续重绘其他格或将任意格的 `scheduled_visibility` 设为 `hidden`，全部满意后再执行成品发布审批。
   - 各阶段恢复与文件切换顺序见 `docs/02` 第 3、4 节。

### 4.3 单图可见性与自适应 N 图拼图（`grid_composer.py`）

- **三级可见性**（适用于 `panel_index = 0..9` 每张图）：
  - `public`：所有人可见；进入公开合集与登录合集。
  - `members`：仅 `member` 和 `admin` 可见；仅进入登录合集，绝不出现在公开合集。
  - `hidden`：仅 `admin` 可见（带半透明隐藏角标）；自动从公开合集、登录合集与会员 ZIP 中剔除。
- **自适应网格布局（`N = 0..10`）**：
  - `N = 0`：不生成合集文件，前端显示“当前无可见图片”。
  - `1`：`1×1` 单张精装；`2`：`1×2` 双联画；`3`：`1×3` 三联画（海报版支持 1 大 + 2 小杂志式）；`4`：`2×2`；`5`：上 `2` 下 `3` 居中；`6`：`2×3` 六宫格；`7`：上 `2` 中 `3` 下 `2`；`8`：上 `3` 中 `2` 下 `3`；`9`：`3×3` 九宫格；`10`（开启 `include_cover_in_grid` 且全可见）：顶部居中封面焦点 + 下方 `3×3`。
- **1c2g 内存与磁盘优化**：
  - **单张流式粘贴**：每次仅打开 1 张图 `resize` 后贴到大画布并立即 `close()`，不把 9–10 张大图同时常驻内存；合集导出完成后显式 `close()` 再画下一套。
  - **双集智能去重**：当某次 `run` 的 `public` 可见图集合与 `public+members` 集合完全一致时（无 `members` 专属图），`members` 合集直接复用 `public` 合集文件，省一半 CPU、内存与磁盘。

### 4.4 定时生成、00:00 自动公开与每日推送（`scheduler.py` + `notifier.py`）

- **提前生成**：每 30 秒心跳检查 `scheduler_settings`。当当前北京时间达到 `run_time`（`y`）且目标日 `target_date = today + lead_days`（`x`）未触发过时，按目标日期当前有效排序（`manual_rank ASC NULLS LAST, favourites DESC`）取前 `top_z`（`z`）位在目标日尚未有已完成/进行中 `run` 的角色入队。
- **整套发布条件**。新建套图一律为草稿（`published=0`）。封面确认只启动九格生成；成品须有已确认封面、九张成功分镜，以及按预定可见范围校验完毕的缩略图、合集和 ZIP。手动任务九格完成后停留在草稿审阅态，管理员可自由选择**重绘任意单格**或**直接把不满意的格设为 `hidden`（如发布八图合集）**，确认满意后再执行成品审批；自动任务成功完成后直接具备发布资格。部分成功、失败或仍在生成的套图继续留在后台。
- **发布时间**。未来日期的套图最早于目标日当地零点按排期发布；已到期的套图在首次满足上述条件时发布。管理员可对具备资格的套图执行「提前发布」。发布时应用每张图的 `scheduled_visibility`；首页、详情、媒体下载与推送读取同一已发布结果。
- **衍生物重建与生图队列完全解耦**。修改单图可见性、重绘隐藏/恢复可见或切换 `include_cover_in_grid` 时，走**独立的轻量级衍生物重建器（`ArtifactRebuilder`，仅跑 Pillow + ZIP，1–2 秒完成）**，绝不与耗时的 Codex 生图队列（`job_concurrency=1`）互相阻塞。收紧可见范围时在事务内立即停用受影响的旧产物指针并置 `artifacts_dirty=1`，全部替代文件写好并校验输入签名一致后一次原子切换；重建失败或服务重启时继续拒绝旧产物，并在启动自检或手动重试时自动补齐。
- **每日推送（`notify_time`，默认 `08:00`）**：
  - `scheduler_settings.enabled` 控制提前生成。暂停提前生成期间，已具备资格的作品仍按排期发布，当日已发布的公开作品仍按通知时间推送。
  - 汇总当日所有 `published = 1` 且至少有 1 张 `public` 图的寿星，向已配置 Webhook（飞书 / 企业微信 / 钉钉 / Telegram）和 `email_subscribers` 中所有 `is_active = 1` 的邮箱发送 HTML 生贺邮件（内嵌 CID WebP/JPEG 缩略图、大陆中文名、角色简介、社媒文案、网页链接与签名一键退订链接）。

---

## 5. 三角色 RBAC 权限矩阵

| 能力 / 资源 | 游客（`guest`） | 普通用户（`member`） | 管理员（`admin`） |
| :--- | :---: | :---: | :---: |
| 主页轮播与作品墙 | **仅限当日（Asia/Shanghai）已发布 `public` 角色** | 全部已发布历史 | 全部（含未发布草稿） |
| 今日生日角色列表 | **仅限当日，锁定不可切换日期** | 全年 366 天可浏览 | 全年 366 天可浏览 |
| 角色详情与图片浏览 | **仅限当日角色，仅看 `public` 480px WebP 缩略图** | 全部角色，可看 `public+members` 图与文案复制 | 全部角色，含 `hidden` 标记图 |
| 下载原图 PNG / 高清合集 / ZIP | **禁止（一律 403）** | 允许（仅打包 `public+members`） | 允许（含全部/按范围） |
| 申请整套生图 / 附 Comment 申请重绘单图 | 禁止（401） | 允许（进入审批队列） | 直接发起生成/重绘 |
| 绑定邮箱 & 开关每日邮件订阅 | 禁止（401） | 允许 | 允许 |
| 封面确认 / 单图可见性 / 单格重绘 / 提前发布 | 禁止（403） | 禁止（403） | 允许 |
| 管理后台（排期排序/审批/定时/用户/订阅/同步/清理） | 禁止（403） | 禁止（403） | 允许 |

---

## 6. 环境映射（WSL 开发测试 → 1c2g 云服务器部署）

| 维度 | WSL 开发测试环境（`wsl -d luo`） | 1c2g 生产云服务器 |
| :--- | :--- | :--- |
| 项目路径 | `/home/luo/project/anime-birthday`（Windows 侧对照目录 `d:\project\anime-birthday`） | `/opt/anime-birthday`（或自定义目录） |
| 访问协议与 Cookie | HTTP `127.0.0.1:8787`，`WEB_COOKIE_SECURE=false`，Cookie 名 `bday_session` | Caddy/Nginx HTTPS 反代，`WEB_COOKIE_SECURE=true`，Cookie 名 `__Host-session` |
| Codex 策略验证 | 先用 `--mock` 跑全量单测，再用真实订阅实测 `batch_session` vs `per_panel` | 按 WSL 实测结论配置 `codex.strategy` 与 2G Swap |
| 启动方式 | `uv run anime-bday-web --host 127.0.0.1 --port 8787` | `systemd` 托管 `uvicorn anime_bday.web.app:app --host 127.0.0.1 --port 8787 --workers 1` |
