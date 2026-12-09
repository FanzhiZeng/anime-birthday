# 03 · REST API、安全规范与现代前端契约（v1.0）

> 本文档定义前后端接口契约、媒体鉴权边界、安全响应头，以及遵循 **Modern Web Guidance** 最佳实践的原生 ES Modules SPA 架构规范。前后端与多模型协作必须严格遵守字段命名与权限边界。

---

## 1. 通用 API 规范

- **基础路径**：`/api/...`，编码 UTF-8，请求/响应体均为 JSON（文件上传接口为 `multipart/form-data`）。
- **统一错误格式**：
  ```json
  {
    "error": {
      "code": "FORBIDDEN_GUEST_DOWNLOAD",
      "message": "游客仅可预览当日公开缩略图，请登录后下载原图。",
      "detail": null
    }
  }
  ```
- **标准状态码**：`200` 成功、`201` 创建成功、`202` 异步任务已入队、`400` 参数错误、`401` 未登录、`403` 权限不足/安全拦截、`404` 不存在、`409` 状态冲突、`413` 请求体过大、`429` 登录限流、`503` 衍生物暂未就绪。
- **请求体上限**：普通 API 为 128 KiB。仅 `POST /api/admin/runs/{run_id}/redraw` 的 `multipart/form-data` 允许 10 MiB 文件和 128 KiB 表单开销。媒体类型忽略大小写；声明长度或分块读取累计超过上限时返回 `413 TOO_LARGE`。

---

## 2. 安全、鉴权与防泄漏契约

### 2.1 Cookie Session 规范
- 系统**不开放公开自助注册**；普通用户账号仅由管理员在后台（`POST /api/admin/users`）或 CLI 创建；SMTP/Webhook 凭证仅放 `.env`，不提供前端明文密钥编辑接口。
- 密码采用 Python 标准库 `hashlib.scrypt` 加盐存储；Session Token 仅在服务端数据库存 SHA-256 摘要，浏览器 Cookie 存原始随机值。
- `anime-bday-web` 信任来自本机回环 `127.0.0.1`、`::1` 的反向代理转发头。Caddy/Nginx 应保留外部 `Host`，并按实际连接设置 `X-Forwarded-For` 与 `X-Forwarded-Proto`。直接运行 Uvicorn 时应使用同一可信代理列表。
- 登录按实际客户端 IP 统计最近 60 秒内的凭证失败次数。满 8 次后返回 `429 LOGIN_RATE_LIMIT`。成功登录不增加失败计数。全进程同时仅执行一次密码验证，验证槽忙时也返回 `429`，不计入失败次数。
- Cookie 属性：
  - **生产 HTTPS（`WEB_COOKIE_SECURE=true`）**：Cookie 名为 **`__Host-session`**，属性 `HttpOnly; Secure; SameSite=Lax; Path=/`（不设 `Domain`）。
  - **WSL/本地 HTTP 开发（`WEB_COOKIE_SECURE=false`）**：Cookie 名为 **`bday_session`**，属性 `HttpOnly; SameSite=Lax; Path=/`。
- **登出接口（`POST /api/auth/logout`）**：删除 DB session，过期 Cookie，并返回：
  ```http
  Clear-Site-Data: "cookies", "storage", "cache"
  ```

### 2.2 服务端安全中间件与 CSRF 防护
所有响应默认附加：
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: strict-origin-when-cross-origin`
- `X-Frame-Options: DENY`
- `Cross-Origin-Opener-Policy: same-origin-allow-popups`
- `Cross-Origin-Resource-Policy: same-origin`
- `Permissions-Policy: camera=(), geolocation=(), microphone=()`
- `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'`（因前端零内联脚本/样式，完全兼容静态无构建 SPA）

**Fetch Metadata 资源隔离（防 CSRF）**：
- 在鉴权中间件**之前**检查 `Sec-Fetch-Site` / `Sec-Fetch-Mode` / `Sec-Fetch-Dest`，并加响应头 `Vary: Sec-Fetch-Dest, Sec-Fetch-Mode, Sec-Fetch-Site`：
  - 对非 `GET`/`HEAD` 写请求，若携带 `Sec-Fetch-Site` 且值不为 `same-origin` 或 `none`，直接返回 `403`；
  - 对 `GET /api/unsubscribe` 放行 `cross-site` + `navigate`（邮件客户端点击链接）；
  - 缺失 `Sec-Fetch-Site` 时（如 curl/脚本客户端）允许继续，但写请求若带 Cookie 需校验 `Origin`/`Referer` 与外部请求同源（协议、主机和有效端口一致）。`WEB_COOKIE_SECURE=true` 时以 HTTPS 为外部协议；其余情况使用服务器经可信代理处理后的请求协议。

### 2.3 媒体文件与下载严格鉴权（杜绝游客拿原图）
首页、生日列表的套图摘要、角色详情及媒体接口共用 `docs/02` 第 3.3 节的发布判定。游客与会员只收到其可见范围内已发布的套图；通过显式 `run_id`、参考图或下载链接访问时同样校验。管理员可预览草稿。媒体响应使用 `Cache-Control: private, no-store`，每次请求按当前权限授权，`previous/` 与暂存文件不作为下载目标。

> **防 SPA 静态图不刷新约定**：API 返回的所有媒体 URL 均附带版本查询参数——单图/封面附带 `?v=<panel.version>`（如 `/api/media/runs/{run_id}/thumb/3?v=2`），合集与 ZIP 附带 `?v=<artifact_hash>`，确保当前文件路径固定时前端 `<img>` 在重绘或重拼后能立即拉取最新图像。

文件路由统一采用语义化路径，**绝不直接暴露 `data/runs/` 静态目录**：

以下七条媒体路由均支持 `HEAD`，沿用 `GET` 的权限、状态码和响应头。成功时 `Content-Length` 为文件字节数，响应体为空。

- `GET /api/media/avatars/{anilist_id}.webp`：公开本地角色头像。
- `GET /api/media/runs/{run_id}/thumb/{panel_index}`（`0..9`）：按角色权限校验 `run.published` / `date_str` 与 `panel.visibility`，返回 `480px` WebP 缩略图。
- `GET /api/media/runs/{run_id}/grid-thumb/{variant}`（`variant ∈ clean | poster`）：
  - `guest`：仅限 `run.date_str == today_in_tz` 且 `run.published == 1`，返回 `grid_public_{variant}_thumb_path`。
  - `member`：仅限 `run.published == 1`，返回 `grid_members_{variant}_thumb_path`。
  - `admin`：默认返回 `members` 视图（可传 `?scope=public` 预览游客效果）。
- `GET /api/media/runs/{run_id}/original/{panel_index}`（可选 `?download=1`）：**仅 `member` / `admin`**，游客一律 `403`。会员仅可取 `published=1` 且 `visibility IN ('public','members')` 的原图 PNG。
- `GET /api/media/runs/{run_id}/grid/{variant}`（`clean|poster`，可选 `?download=1`）：**仅 `member` / `admin`**，游客一律 `403`。
- `GET /api/media/runs/{run_id}/bundle`（可选 `?scope=admin` 仅管理员）：**仅 `member` / `admin`**，游客一律 `403`，返回 `Content-Disposition: attachment` 的 ZIP 包。
- `GET /api/media/runs/{run_id}/ref/{filename}`：**仅 `member` / `admin`**（展示参考图用，严格校验 `filename` 无路径分隔符）。

---

## 3. 完整 REST API 契约清单

### 3.1 认证与个人订阅

| 方法与路径 | 权限 | 请求体 / 查询参数 | 响应摘要 |
| :--- | :---: | :--- | :--- |
| `GET /api/health` | 公开 | — | `{"ok": true, "timezone": "Asia/Shanghai", "today": "YYYY-MM-DD"}` |
| `POST /api/auth/login` | 公开 | `{"username": "...", "password": "..."}` | `200` + Set-Cookie + `{"user": {"id", "username", "role"}}` |
| `POST /api/auth/logout` | 公开 | — | `200` + `Clear-Site-Data` |
| `GET /api/auth/me` | 公开 | — | `{"authenticated": bool, "role": "guest|member|admin", "today": "YYYY-MM-DD", "user": {...}|null}` |
| `GET /api/presets` | 公开 | — | `{"presets": [{"id", "name_zh", "summary_zh", "is_default"}]}` |
| `GET /api/me/subscription` | Member+ | — | `{"email": "...", "nickname": "...", "is_active": bool}` |
| `PUT /api/me/subscription` | Member+ | `{"email": "a@b.com", "nickname": "...", "is_active": true}` | `200` 更新/绑定当前用户邮箱。邮箱被其他订阅记录占用时返回 `409 EMAIL_IN_USE`，包括管理员手动添加且未绑定账号的邮箱 |
| `GET /api/unsubscribe` | 公开 | `?token=<unsubscribe_token>` | 返回简洁 HTML 退订确认页，并将 `is_active = 0` |

### 3.2 公开与浏览接口

| 方法与路径 | 权限 | 查询参数 | 权限过滤与响应摘要 |
| :--- | :---: | :--- | :--- |
| `GET /api/home` | 公开 | `?limit=24&offset=0` | `{"today", "featured": [RunCard...], "gallery": [RunCard...]}`；游客严格只返 `date_str == today AND published == 1` 且至少 1 张 `public` 图的记录；`RunCard` 内所有图链接均为 WebP 缩略图，游客不返回 `download_urls` |
| `GET /api/birthdays` | 公开 | `?date=MM-DD`（省略为今日） | 游客若传非今日 `MM-DD` 返回 `403`（或强制忽略并提示锁定今日，契约规定返回 `403 FORBIDDEN_GUEST_DATE`）；返回按有效排序排列的角色列表，每项含 `latest_run_status`（`none`、`queued`、`awaiting_cover_confirm`、`generating`、`completed` 或 `partial`；管理员还可看到 `failed` 和 `interrupted`；游客与会员仅统计各自可见的已发布套图） |
| `GET /api/characters/{character_id}` | 公开 | `?run_id=<可选指定历史套图>` | 管理员额外获得 `revision`、发布审批记录与排期； 游客访问非今日生日角色返回 `403`；若该角色 `zh_enriched=0` 可触发后台/轻超时懒加载补全大陆中文名；返回 `character` 档案、`runs` 历史摘要列表、`active_run`（按角色过滤后的可见 `panels`、自适应合集 URL、文案；游客不返回原图/ZIP 下载链接与参考图） |

### 3.3 普通用户申请与任务进度

| 方法与路径 | 权限 | 请求体 / 查询参数 | 响应摘要 |
| :--- | :---: | :--- | :--- |
| `POST /api/requests/generate` | Member+ | `{"character_id": 12, "style_preset": "classic_cel", "comment": "想要樱花氛围"}` | `201` 创建 `generate_character` 申请（同角色已有待审批申请时返回 `409`） |
| `POST /api/requests/redraw` | Member+ | `{"run_id": "...", "panel_index": 3, "comment": "左手多了一根手指，改成双手捧蛋糕"}` | `201` 创建 `redraw_panel` 申请（仅允许针对该用户可见的 `panel_index` 提交） |
| `GET /api/requests/mine` | Member+ | — | 返回当前用户提交的申请历史与状态 |
| `GET /api/jobs` | Member+ | `?limit=20` | 返回持久化任务队列（排队中、运行中、最近完成）与实时 `progress`（阶段、百分比、各格状态）。管理员任务项另含 `character_id`，供队列链接到该套作品。 |

### 3.4 管理员接口（全部严格要求 `role == "admin"`）

| 分类 | 方法与路径 | 请求 / 说明 |
| :--- | :--- | :--- |
| **排期排序** | `GET /api/admin/birthdays/{mmdd}/order` | 返回该日完整角色顺序与 `manual_rank` |
| | `PUT /api/admin/birthdays/{mmdd}/order` | `{"character_ids": [101, 45, 88, ...]}` 批量写入 `manual_rank = 1..N`（支持传 `{"reset": true}` 清除手动排序恢复人气降序） |
| **生成与封面** | `POST /api/admin/runs` | `{"character_id": 12, "date_str": "2026-04-07", "style_preset": "classic_cel", "mode": "manual", "include_cover_in_grid": false, "mock": false}` → `202` 入队 Stage A（或全流程） |
| | `POST /api/admin/runs/{run_id}/confirm-cover` | 确认当前封面锚点图，`202` 入队 Stage B 生成 9 宫格 |
| | `POST /api/admin/runs/{run_id}/resume` | 对 `interrupted`/`partial`/`failed` 的 run 按阶段凭据恢复，`202` 返回已入队或正在恢复的 job；待确认封面与待审成品保留原状态 |
| | `PATCH /api/admin/runs/{run_id}` | 修改 `include_cover_in_grid`、`social_copy_zh`、`theme_summary_zh`。单独修改 `social_copy_zh` 后更新页面文案，沿用已有图片、合集与 ZIP；变更拼图开关时触发独立重建 |
| | `POST /api/admin/runs/{run_id}/rebuild-artifacts` | 手动触发或重试该套图的独立衍生物（缩略图/合集/ZIP）重建（不进入 Codex 生图队列），返回最新产物状态 |
| | `POST /api/admin/runs/{run_id}/approve-publication` | 审批当前已完成的手动成品（管理员可在审批前先重绘或隐藏任意格）。请求携带管理员预览时取得的 `revision`（计算公式见 `docs/02` §3.2）；版本变更、模式或状态不符返回 `409`。成功返回 `200` 和 `published`、`publish_approved_at`、`publish_at`；已到期则发布，未来日期按排期等待 |
| | `POST /api/admin/runs/{run_id}/publish-now` | 对具备发布资格的套图跳过排期；部分成功、未完成或手动成品未审时返回 `409`，并发变更导致本次未能发布时返回 `409 STATE_CONFLICT`；发布成功或重复发布同一已发布成品均返回 `200` 和 `published=true` |
| | `DELETE /api/admin/runs/{run_id}` | 删除指定套图及磁盘目录（运行中任务或切换写锁期间禁止删除返回 `409 RUN_BUSY`） |
| **单格重绘** | `POST /api/admin/runs/{run_id}/redraw` | `multipart/form-data`：`panel_index` (`0..9`), `prompt`, `style_preset`(可选，仅封面), `ref_paths_json`(勾选列表), `upload_ref`(可选新上传参考图文件, 限 10MB, PNG/JPEG/WebP), `request_id`(可选，关联采纳的会员申请) → `202` 入队。**若套图已发布，入队即自动将该格设为 `hidden` 并触发独立衍生物重建，重绘完成后保持 `hidden` 等待管理员审阅后手动恢复可见**；封面重绘只更新索引 0，已有九格继续有效，管理员可另行指定某格重绘。同格已在重绘时返回 `409 RUN_BUSY` |
| **单图可见性** | `PATCH /api/admin/runs/{run_id}/panels/{panel_index}/visibility` | `{"visibility": "public|members|hidden", "scheduled_visibility": "public|members|hidden"}` → **同步落库 + 独立 `ArtifactRebuilder` 重建**（默认等待轻量重建完成返回 `200` 及最新产物与 `artifacts_dirty`；不阻塞于 Codex 生图队列）。草稿更新 `scheduled_visibility`；已发布图收紧权限时在事务内立即停用受影响单图及旧派生指针并置 `artifacts_dirty=1`（重建期间或失败后，原本有权但暂缺有效产物的请求返回 `404`，越权请求返回 `403`），全部替代文件校验通过且输入签名未变时一次原子切换。可见性提交后若重建失败或重试后产物仍过期，返回 `503 ARTIFACT_REBUILD_FAILED`。`error.detail` 包含 `visibility_saved: true`、`artifacts_dirty: 1` 与 `retry_url`；客户端向该 URL 发 `POST` 重试重建 |
| **审批队列** | `GET /api/admin/requests` | `?status=pending` 返回所有待审批/历史申请（附带原图缩略图、原 Prompt、申请者信息）。申请项包含 `character_name`；`pending_runs` 列出待确认封面和待最终审批的套图，包含 `id`、`character_id`、`character_name`、`date_str` 与 `status`，可直接进入角色审阅页。 |
| | `POST /api/admin/requests/{id}/approve` | 对 `generate_character` 直接创建 manual/auto run 入队；对 `redraw_panel` 可传修订后 `prompt` 或在前端带入重绘弹窗提交 `redraw` 接口 |
| | `POST /api/admin/requests/{id}/reject` | `{"review_note": "..."}` 驳回申请 |
| **定时与通知** | `GET /api/admin/scheduler` | 获取 `scheduler_settings`、下次触发时间、当前心跳健康状态 |
| | `PUT /api/admin/scheduler` | 修改 `enabled`, `lead_days`, `run_time`, `top_z`, `default_style_preset`, `auto_confirm_cover`, `notify_time`, `timezone` |
| | `POST /api/admin/scheduler/run-now` | 立即按当前 `lead_days` + `top_z` 规则试跑一次（可传 `{"dry_run": true}` 仅预览将选中的角色） |
| | `POST /api/admin/test-notify` | `{"channel": "webhook|email|all", "to_email": "..."}` 测试 Webhook 与 SMTP 连通性 |
| **用户与订阅** | `GET /api/admin/users` / `POST` / `PATCH /api/admin/users/{id}` | 新增朋友账号、启用/禁用、重置密码 |
| | `GET /api/admin/subscribers` / `POST` / `DELETE /api/admin/subscribers/{id}` | 查看、手动添加或移除邮件订阅人 |
| **系统与维护** | `GET /api/admin/system` | 返回 Codex 登录状态、SQLite 角色数 `characters` 和生日覆盖天数 `covered_days`（按当前 `pipeline.preferred_gender` 筛选，`any` 计入全部性别；全年基数 `total_days=366`）、磁盘空间占用与可清理旧版重绘图大小 |
| | `POST /api/admin/sync-characters` | `{"limit": 4000, "enrich_days": 30, "mock": false}` → `202` 入队后台增量同步 |
| | `POST /api/admin/storage/cleanup` | 清理历史重绘旧版本图片释放 1c2g 磁盘 |

---

## 4. 前端模块化 SPA 架构与现代 Web 规范

`GET /` 返回应用的 HTML 入口。`HEAD /` 同样返回 `200`、HTML 媒体类型和页面的 `Content-Length`，响应体为空，可用于部署探测。

### 4.1 原生 ES Modules 目录结构（零构建工具，禁止写 2000 行单文件）

```text
anime_bday/web/static/
├── index.html                  # 极简 App Shell（顶栏导航 + 视图挂载点 + 共享 <dialog> 容器 + <script type="module" src="/static/js/main.js">）
├── css/
│   ├── tokens.css              # 颜色/间距/排版变量、浅色/深色主题与 prefers-reduced-motion
│   ├── base.css                # Reset、按钮、表单、无障碍 focus-visible、visually-hidden
│   ├── components.css          # <dialog>、popover、Carousel、卡片、自适应网格、Toast
│   └── pages.css               # 4 大页面与后台 5 Tab 布局（含 Container Queries）
└── js/
    ├── main.js                 # 启动入口、加载 /api/auth/me、初始化路由与全局弹窗回退
    ├── api.js                  # 统一 fetch 封装、错误处理、FormData 上传
    ├── store.js                # 轻量响应式状态（当前用户/角色、风格预设、任务轮询）
    ├── router.js               # Hash 路由（#/、#/today、#/character/:id、#/admin）
    ├── components/
    │   ├── carousel.js         # 原生 Scroll-Snap 轮播组件
    │   ├── dialog.js           # 原生 <dialog> 管理 + closedby Safari 回退
    │   ├── lightbox.js         # 高清灯箱弹窗
    │   ├── redraw_modal.js     # 管理员重绘 / 会员 Comment 重绘申请弹窗
    │   └── job_banner.js       # 实时任务队列与 9 格进度条组件
    └── pages/
        ├── home.js             # 主页（轮播 + 文案一键复制 + 历史生贺墙）
        ├── today.js            # 今日生日（日期选择 + 排序列表 + 状态徽章）
        ├── character.js        # 角色查看（多套切换 + 封面确认台 + 自适应合集 + 可见性切换）
        └── admin.js            # 管理后台（审批与队列 / 排期排序 / 定时与推送 / 用户订阅 / 系统维护）
```

### 4.2 现代 Web 最佳实践硬性约定（基于 Modern Web Guidance）

> **浏览器支持基线策略**：默认以 **Baseline Widely Available** 为安全基线；对于 Newly Available / Limited Availability 特性（如 `closedby`、`scrollend`、`popover`），采用渐进增强或轻量 `< 20` 行原生特性检测回退，不引入重量级第三方前端库。

1. **弹窗、灯箱与确认框（原生 `<dialog>`）**：
   - 全部模态交互（灯箱、登录框、重绘弹窗、删除确认框）统一使用原生 `<dialog>` + `showModal()`，**严禁**手动加 `role="dialog"`、`aria-modal`、手写焦点陷阱或 `Esc` 监听。
   - 禁止通过给 `html`/`body` 设置 `overflow: hidden` 锁滚动；统一使用：
     ```css
     dialog:modal { overscroll-behavior: contain; }
     dialog::backdrop { overflow: hidden; overscroll-behavior: contain; }
     ```
   - 灯箱与信息窗使用 `closedby="any"` 开启点击遮罩轻关闭，并在 `dialog.js` 中对不支持 `'closedBy' in HTMLDialogElement.prototype` 的浏览器（Safari）挂载基于 `getBoundingClientRect()` 的 `pointerdown`/`pointerup` 坐标回退（防止拖选文本误关）。
   - 含未保存编辑的表单弹窗（如重绘 Prompt 编辑、定时配置）使用 `closedby="none"` + `cancel` 事件保护；`close` 监听读取 `dialog.returnValue` 后立刻清空 `dialog.returnValue = ''`。
   - 下拉操作菜单与轻提示统一用语义元素 + 原生 `popover` 属性（不做成 `<dialog>`）。
2. **主页轮播（原生 CSS Scroll Snap）**：
   - 轨道采用 `display: flex; overflow-x: auto; scroll-snap-type: x mandatory; overscroll-behavior-x: contain;`（仅设单轴避免锁死页面纵向滚动），`scroll-behavior: smooth` 必须包裹在 `@media (prefers-reduced-motion: no-preference)` 内。
   - 上/下页与圆点指示器统一用原生 `<button>`（最小可点击热区 `24×24px`），激活态圆点不得仅靠颜色区分（需配合宽度/描边变化）；通过 `aria-roledescription="carousel"` / `"slide"` 与隐藏的 `role="status" aria-live="polite"` 播报当前帧。
   - 滚动定格监听优先用 `scrollend`，不支持时自动降级为防抖 `scroll` 监听；支持暂停自动轮播（鼠标悬停、键盘聚焦或 `prefers-reduced-motion: reduce` 时自动暂停）。
3. **图片加载性能（LCP / CLS / 带宽优化）**：
   - 首屏轮播第 1 张图（LCP）加 `fetchpriority="high"`，**严禁**同时加 `loading="lazy"`。
   - 轮播中首屏不可见的其余帧加 `fetchpriority="low" loading="lazy"`。
   - 首屏以下画廊卡片仅加 `loading="lazy"`（不加 `fetchpriority="low"`，确保滚入视口时按正常优先级加载）。
   - 所有图片必须声明 `width`/`height` 或 `aspect-ratio: 1 / 1` 防止布局抖动（CLS）。
4. **DOM 安全（零 XSS 风险）**：
   - **禁止**将接口返回的任何角色名、简介、Prompt、用户 `comment` 或社媒文案拼接进 `innerHTML` / `outerHTML`；统一使用 `document.createElement` + `textContent`（或 `<template>` 克隆 + `textContent` 填充）。
   - 主页和角色详情页在当前可见作品的非空社媒文案旁提供「复制文案」按钮。点击复制该套图的 `social_copy_zh` 全文（含换行与话题标签），成功后提示「已复制」。复制社媒文案使用 `navigator.clipboard.writeText`，并提供本地 HTTP 环境的 `textarea + execCommand` 兜底提示。
