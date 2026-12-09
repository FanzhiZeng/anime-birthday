# 02 · 数据库 Schema、状态机与本地存储规范（v1.0）

> 本文档定义项目的**唯一数据契约（Single Source of Truth）**。任何模型修改表结构、枚举值或文件命名规则前，必须先更新本文档。

---

## 1. 数据一致性原则

1. **SQLite 为唯一业务真相源**：所有角色信息、排期排序、生成任务、分镜状态、单图可见性、重绘版本、用户/订阅与队列状态均以 `data/anime_bday.db` 为准。
2. **磁盘 JSON 仅作执行上下文与导出物**：`run_dir/character_profile.json`、`run_dir/storyboard.json` 在调用 Codex 前由 DB 导出生成；v1.0 使用空库初始化。当前没有需要迁移的旧作品或需要兼容的历史下载链接。
3. **连接配置（每次打开连接必须执行）**：
   ```sql
   PRAGMA journal_mode = WAL;
   PRAGMA foreign_keys = ON;
   PRAGMA busy_timeout = 5000;
   PRAGMA synchronous = NORMAL;
   ```
4. **时间存储格式**：所有时间戳列统一存储带时区偏移的 ISO-8601 字符串（如 `2026-04-07T00:00:00+08:00`），日期列存储 `YYYY-MM-DD`，生日索引列存储 `MM-DD`。

---

## 2. SQLite 完整建表 DDL（共 9 张表）

```sql
-- 1. 用户表（管理员与普通成员；订阅状态不在此冗余，统一归 email_subscribers）
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    username        TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,               -- 格式: scrypt$<n>$<r>$<p>$<salt_b64>$<hash_b64>
    role            TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

-- 2. Cookie 会话表
CREATE TABLE IF NOT EXISTS sessions (
    token           TEXT PRIMARY KEY,            -- secrets.token_urlsafe(32) 的 SHA-256 哈希
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);

-- 3. 邮件订阅唯一真相源表（支持已登录用户绑定，也支持管理员直接添加朋友邮箱）
CREATE TABLE IF NOT EXISTS email_subscribers (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    email             TEXT NOT NULL UNIQUE COLLATE NOCASE,
    user_id           INTEGER UNIQUE REFERENCES users(id) ON DELETE SET NULL,
    nickname          TEXT NOT NULL DEFAULT '',
    is_active         INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    unsubscribe_token TEXT NOT NULL UNIQUE,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_email_subscribers_active ON email_subscribers(is_active);

-- 4. 本地预处理角色库（AniList Top 4000 含生日角色 + 增量/懒加载大陆简体中文名）
CREATE TABLE IF NOT EXISTS characters (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    anilist_id      INTEGER NOT NULL UNIQUE,
    name_full       TEXT NOT NULL,
    name_native     TEXT NOT NULL DEFAULT '',
    name_zh         TEXT NOT NULL DEFAULT '',
    series_title    TEXT NOT NULL DEFAULT '',
    series_native   TEXT NOT NULL DEFAULT '',
    series_zh       TEXT NOT NULL DEFAULT '',
    birthday_month  INTEGER NOT NULL CHECK (birthday_month BETWEEN 1 AND 12),
    birthday_day    INTEGER NOT NULL CHECK (birthday_day BETWEEN 1 AND 31),
    birthday_mmdd   TEXT NOT NULL,               -- 'MM-DD'
    gender          TEXT NOT NULL DEFAULT '',    -- 'Female' | 'Male' | ''
    favourites      INTEGER NOT NULL DEFAULT 0,
    manual_rank     INTEGER,                     -- 管理员手动排序（NULL 表示走 favourites DESC）
    description     TEXT NOT NULL DEFAULT '',
    description_zh  TEXT NOT NULL DEFAULT '',
    avatar_url      TEXT NOT NULL DEFAULT '',
    avatar_path     TEXT NOT NULL DEFAULT '',    -- 相对 data/ 的路径，如 'avatars/anilist_12345.webp'
    anilist_url     TEXT NOT NULL DEFAULT '',
    bangumi_url     TEXT NOT NULL DEFAULT '',
    zh_enriched     INTEGER NOT NULL DEFAULT 0 CHECK (zh_enriched IN (0, 1)),
    zh_enriched_at  TEXT,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_characters_mmdd_rank
    ON characters(birthday_mmdd, (manual_rank IS NULL), manual_rank, favourites DESC);
CREATE INDEX IF NOT EXISTS idx_characters_zh_enriched
    ON characters(zh_enriched, birthday_mmdd);

-- 5. 生贺套图任务表（允许同角色按风格/日期存在多套 run）
CREATE TABLE IF NOT EXISTS runs (
    id                              TEXT PRIMARY KEY,   -- 例: 2026-04-07_frieren_classic_cel_a1b2c3
    character_id                    INTEGER NOT NULL REFERENCES characters(id) ON DELETE RESTRICT,
    date_str                        TEXT NOT NULL,      -- 目标生日日期 YYYY-MM-DD
    birthday_mmdd                   TEXT NOT NULL,      -- MM-DD
    style_preset                    TEXT NOT NULL DEFAULT 'classic_cel',
    mode                            TEXT NOT NULL CHECK (mode IN ('auto', 'manual')),
    engine                          TEXT NOT NULL DEFAULT 'codex',
    status                          TEXT NOT NULL CHECK (status IN (
                                        'queued', 'planning', 'awaiting_cover_confirm',
                                        'generating', 'composing', 'completed',
                                        'partial', 'failed', 'interrupted'
                                    )),
    cover_confirmed                 INTEGER NOT NULL DEFAULT 0 CHECK (cover_confirmed IN (0, 1)),
    include_cover_in_grid           INTEGER NOT NULL DEFAULT 0 CHECK (include_cover_in_grid IN (0, 1)),
    publish_at                      TEXT,               -- 提前生成时为 '<date_str>T00:00:00+08:00'；即时公开时可为 NULL
    publish_approved_by             INTEGER REFERENCES users(id) ON DELETE SET NULL,
    publish_approved_at             TEXT,               -- 管理员对当前手动成品的审批时间
    checkpoints_json                TEXT NOT NULL DEFAULT '{}', -- 第 3.2 节固定 Schema 的阶段凭据与摘要
    artifacts_dirty                 INTEGER NOT NULL DEFAULT 0 CHECK (artifacts_dirty IN (0, 1)), -- 1 表示派生合集/ZIP 待重建
    published                       INTEGER NOT NULL DEFAULT 0 CHECK (published IN (0, 1)),
    theme_summary_zh                TEXT NOT NULL DEFAULT '',
    social_copy_zh                  TEXT NOT NULL DEFAULT '',
    references_json                 TEXT NOT NULL DEFAULT '[]',
    -- 以下路径均存储相对 run_dir 的 POSIX 相对路径，便于迁移与安全校验
    grid_public_clean_path          TEXT NOT NULL DEFAULT '',
    grid_public_clean_thumb_path    TEXT NOT NULL DEFAULT '',
    grid_public_poster_path         TEXT NOT NULL DEFAULT '',
    grid_public_poster_thumb_path   TEXT NOT NULL DEFAULT '',
    grid_members_clean_path         TEXT NOT NULL DEFAULT '',
    grid_members_clean_thumb_path   TEXT NOT NULL DEFAULT '',
    grid_members_poster_path        TEXT NOT NULL DEFAULT '',
    grid_members_poster_thumb_path  TEXT NOT NULL DEFAULT '',
    bundle_members_zip_path         TEXT NOT NULL DEFAULT '',
    bundle_admin_zip_path           TEXT NOT NULL DEFAULT '',
    codex_log_path                  TEXT NOT NULL DEFAULT '',
    error                           TEXT NOT NULL DEFAULT '',
    created_by                      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at                      TEXT NOT NULL,
    updated_at                      TEXT NOT NULL,
    CHECK (published = 0 OR (status = 'completed' AND (mode = 'auto' OR publish_approved_at IS NOT NULL)))
);
CREATE INDEX IF NOT EXISTS idx_runs_character_created ON runs(character_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_date_published ON runs(date_str, published, status);
CREATE INDEX IF NOT EXISTS idx_runs_pending_publish ON runs(published, publish_at);

-- 6. 图片表（统一管理封面与 9 宫格：panel_index=0 为封面锚点图，1..9 为分镜）
CREATE TABLE IF NOT EXISTS panels (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id                  TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    panel_index             INTEGER NOT NULL CHECK (panel_index BETWEEN 0 AND 9),
    time_label              TEXT NOT NULL DEFAULT '',   -- 封面为 'COVER'，分镜为 '07:30'..'23:00'
    title_zh                TEXT NOT NULL DEFAULT '',
    title_en                TEXT NOT NULL DEFAULT '',
    caption_zh              TEXT NOT NULL DEFAULT '',
    mood                    TEXT NOT NULL DEFAULT '',
    outfit                  TEXT NOT NULL DEFAULT '',
    prompt                  TEXT NOT NULL DEFAULT '',
    ref_paths_json          TEXT NOT NULL DEFAULT '[]', -- 相对 run_dir 的参考图列表
    image_path              TEXT NOT NULL DEFAULT '',   -- 相对 run_dir，如 'panels/panel_03.png' 或 'cover/cover.png'
    thumb_path              TEXT NOT NULL DEFAULT '',   -- 相对 run_dir，如 'thumbs/panel_03.webp'
    visibility              TEXT NOT NULL DEFAULT 'hidden' CHECK (visibility IN ('public', 'members', 'hidden')),
    scheduled_visibility    TEXT NOT NULL DEFAULT 'public' CHECK (scheduled_visibility IN ('public', 'members', 'hidden')),
    status                  TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'generated', 'mock', 'failed')),
    version                 INTEGER NOT NULL DEFAULT 1,
    history_json            TEXT NOT NULL DEFAULT '[]', -- 旧版本记录 [{"version":1,"image_path":"...","thumb_path":"...","replaced_at":"..."}]
    error                   TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL,
    UNIQUE (run_id, panel_index)
);
CREATE INDEX IF NOT EXISTS idx_panels_run_vis ON panels(run_id, visibility, panel_index);

-- 7. 持久化任务队列与进度表（防止 1c2g 重启丢失队列或卡死僵尸任务）
CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    job_type        TEXT NOT NULL CHECK (job_type IN (
                        'generate_stage_a', 'generate_stage_b', 'generate_full',
                        'redraw_panel', 'sync_characters'
                    )),
    run_id          TEXT REFERENCES runs(id) ON DELETE SET NULL,
    character_id    INTEGER REFERENCES characters(id) ON DELETE SET NULL,
    request_id      INTEGER,                     -- 关联 generation_requests.id（逻辑外键避免循环依赖）
    status          TEXT NOT NULL CHECK (status IN (
                        'queued', 'running', 'completed', 'failed', 'interrupted', 'cancelled'
                    )),
    payload_json    TEXT NOT NULL DEFAULT '{}',
    progress_json   TEXT NOT NULL DEFAULT '{}',  -- {"stage":"generating","percent":45,"message":"...","panel_states":{"0":"done",...}}
    error           TEXT NOT NULL DEFAULT '',
    created_by      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status_created ON jobs(status, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_jobs_run_id ON jobs(run_id);

-- 8. 普通用户申请表（整套生图申请 & 单图附 Comment 重绘申请）
CREATE TABLE IF NOT EXISTS generation_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_type    TEXT NOT NULL CHECK (request_type IN ('generate_character', 'redraw_panel')),
    character_id    INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    run_id          TEXT REFERENCES runs(id) ON DELETE CASCADE,
    panel_index     INTEGER CHECK (panel_index IS NULL OR (panel_index BETWEEN 0 AND 9)),
    requested_by    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    style_preset    TEXT NOT NULL DEFAULT 'classic_cel',
    comment         TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                        'pending', 'approved', 'running', 'completed', 'rejected'
                    )),
    reviewed_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    review_note     TEXT NOT NULL DEFAULT '',
    linked_job_id   TEXT REFERENCES jobs(id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_requests_status_created ON generation_requests(status, created_at DESC);

-- 9. 定时任务与通知全局配置表（单例表 id=1）
CREATE TABLE IF NOT EXISTS scheduler_settings (
    id                          INTEGER PRIMARY KEY CHECK (id = 1),
    enabled                     INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    lead_days                   INTEGER NOT NULL DEFAULT 1 CHECK (lead_days BETWEEN 0 AND 14),
    run_time                    TEXT NOT NULL DEFAULT '03:00',       -- HH:MM
    top_z                       INTEGER NOT NULL DEFAULT 1 CHECK (top_z BETWEEN 1 AND 10),
    default_style_preset        TEXT NOT NULL DEFAULT 'classic_cel',
    auto_confirm_cover          INTEGER NOT NULL DEFAULT 1 CHECK (auto_confirm_cover IN (0, 1)),
    notify_time                 TEXT NOT NULL DEFAULT '08:00',       -- HH:MM
    timezone                    TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    last_triggered_target_date  TEXT NOT NULL DEFAULT '',            -- YYYY-MM-DD 防重入
    last_notified_date          TEXT NOT NULL DEFAULT '',            -- YYYY-MM-DD 防重复推送
    updated_at                  TEXT NOT NULL
);
```

---

## 3. 核心状态机与业务规则

### 3.1 `runs.status` 流转

```text
queued -> planning -> awaiting_cover_confirm --(管理员确认封面)--> generating -> composing -> completed | partial
                  \--(mode='auto' 且 auto_confirm_cover=1)-------> generating -> composing -> completed | partial
任意活跃阶段出错 -> failed
服务重启时残留的 planning / generating / composing -> interrupted（支持管理员一键续跑）
```

- **角色详情页默认展示哪一个 `run`？**
  - 游客筛选今日已发布且至少有一张公开图的套图；会员筛选已发布且至少有一张可见图的套图。对该角色过滤后的集合按 `created_at DESC, id DESC` 排序，首条为默认套图，其余可切换。管理员可查看全部草稿及审批状态。
- **当日角色有效排序查询（固定写法，默认 `preferred_gender='female'` 时附加 `AND gender = 'Female'`）**：
  ```sql
  SELECT * FROM characters
  WHERE birthday_mmdd = ?
    AND (? = 'any' OR LOWER(gender) = LOWER(?))
  ORDER BY (manual_rank IS NULL) ASC, manual_rank ASC, favourites DESC, id ASC;
  ```

### 3.2 阶段完成凭据与恢复动作

服务启动时先协调磁盘与数据库，再接受媒体请求。把正在执行的 job 和处于 `planning / generating / composing` 的 run 标记为 `interrupted`；保留排队任务和人工待确认状态。恢复操作在同一套图上串行执行，重复点击或重启只保留一份有效工作。

按阶段在 `runs.checkpoints_json` 持久化输入版本、已验证结果的标识或摘要。原图逐格记录索引、输入指纹、路径及内容摘要。恢复时核对数据库记录与实际文件，按依赖顺序从首个缺失或失效的阶段继续。保留已校验的独立分镜。已落盘但未提交的结果，须能由本次尝试的持久记录核实来源，才可直接补记。

| 阶段 | 完成凭据 | 中断后动作 |
| :--- | :--- | :--- |
| 档案与参考图 | 角色档案、选用的参考图清单和对应文件已验证 | 从 DB 重新导出已有档案，只补缺失参考图。 |
| 分镜规划 | 主题、文案、封面提示词及索引 1–9 各一条的有效分镜已提交 | 复用已验证规划。只有规划缺失或输入失效时重新规划。 |
| 封面与确认 | 当前封面可解码，版本与记录一致；确认绑定该版封面 | 复用已有封面，按模式恢复确认流程。待人工确认时保持等待。 |
| 九格生成 | 各格可解码，摘要与本格记录一致，`cover_version` 记录绘制时使用的封面版本 | 仅补缺失、损坏或本格生成输入被明确修改的格。封面换版时保留已成功分镜及其原 `cover_version`。管理员手动重绘某格时使用当前已确认的封面。 |
| 缩略图、合集与 ZIP | 每个预期文件的输入摘要与内容匹配，ZIP 成员与目标可见集一致；空合集记为预期空集 | 复用已验证的中间结果，只补失败的导出。若仅缺 ZIP，本次生图调用次数为零。 |
| 成品审批与发布 | 成功状态、手动审批记录（如需）、排期和生效产物指针已提交 | 成品待审则继续等待；已获资格时重新检查到期条件。重复发布返回当前结果。 |

#### `runs.checkpoints_json` 固定 Schema（双模型必须严格一致）

```json
{
  "schema_version": 1,
  "profile_refs": {
    "verified": true,
    "refs_sha256": "<sha256_hex_16>",
    "updated_at": "2026-04-07T03:00:10+08:00"
  },
  "storyboard": {
    "verified": true,
    "input_fingerprint": "<sha256_hex_16>",
    "updated_at": "2026-04-07T03:01:00+08:00"
  },
  "cover": {
    "verified": true,
    "version": 1,
    "image_sha256": "<sha256_hex_16>",
    "thumb_sha256": "<sha256_hex_16>",
    "confirmed_version": 1
  },
  "panels": {
    "1": {
      "version": 1,
      "cover_version": 1,
      "input_fingerprint": "<sha256_hex_16>",
      "image_sha256": "<sha256_hex_16>",
      "thumb_sha256": "<sha256_hex_16>"
    }
  },
  "artifacts": {
    "input_signature": "<sha256_hex_16>",
    "public_count": 9,
    "members_count": 9,
    "public_grid_hash": "<h8>",
    "members_grid_hash": "<h8>",
    "members_zip_hash": "<h8>",
    "admin_zip_hash": "<h8>",
    "verified_at": "2026-04-07T03:08:00+08:00"
  },
  "pending_swap": null
}
```

- `pending_swap`：仅在单格重绘切换文件期间写入 `{"panel_index": 3, "old_version": 1, "new_version": 2, "new_sha256": "...", "staging_dir": "..."}`，切换事务提交后置为 `null`；若切换中途崩溃，启动自检据此完成补提交或安全回滚。
- `social_copy_zh` 用于页面复制和通知。会员与管理员 ZIP 均排除社媒文案，包括元数据中的该字段；衍生物的 `input_signature` 不包含该文案。
- **成品审批乐观锁 `revision` 计算公式（固定）**：
  对以下字段按 `json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))` 序列化后取 `SHA-256` 前 16 位十六进制小写字符：
  ```json
  {
    "run_id": "<run.id>",
    "style_preset": "<run.style_preset>",
    "include_cover_in_grid": 0,
    "theme_summary_zh": "<run.theme_summary_zh>",
    "social_copy_zh": "<run.social_copy_zh>",
    "panels": [
      {
        "index": 0,
        "version": 1,
        "status": "generated",
        "scheduled_visibility": "public",
        "image_sha256": "<from checkpoints_json>"
      }
    ]
  }
  ```
  其中 `panels` 固定按 `index = 0..9` 升序排列。

### 3.3 成品审批、发布、重绘与解耦衍生物重建

1. **草稿初始态**：所有新建 `run` 初始 `published=0`、`artifacts_dirty=0`，其下图片初始 `visibility='hidden'`，`scheduled_visibility` 保存发布后的目标范围（默认 `'public'`）。未来日期按配置时区计算目标日零点写入 `publish_at`；当日或过去日期置 `NULL`。比较时间时按实际时刻判断。
2. **完成判定**：`completed` 表示规划有效、封面已确认、九张原图均成功，且按目标可见范围应生成的衍生物均通过校验。少一张（`partial`）即使能拼图也不能发布；**9 张全部生成成功后，管理员可主动将任意张设为 `hidden`（例如发布 8 图合集）或重绘任意格**。Mock 仅用于隔离的测试或预览。
3. **手动两道确认与发布审批**：
   - 手动套图（`mode='manual'`）先经「封面确认」启动九格生成；九格完成后保持草稿态（`status='completed', published=0`），管理员可在审阅页自由重绘单格或将不满意的格设为 `hidden`，满意后再调用 `approve-publication` 写入 `publish_approved_by / publish_approved_at`。
   - 自动套图（`mode='auto'`）在 `completed` 时自动具备发布资格。
4. **已发布套图的单格重绘规则（只影响单张图，整套不下架）**：
   - 无论 `mode='manual'` 还是 `mode='auto'`，对**已发布套图**发起某格重绘（`panel_index ∈ 0..9`）时：
     - **入队即隐藏**：在同一事务中将该格 `visibility` 与 `scheduled_visibility` 立即改为 `'hidden'`，清空受影响范围的旧合集/ZIP 指针并置 `artifacts_dirty = 1`，立即触发**独立衍生物重建器**生成剔除该格后的新合集与 ZIP。套图保持 `published = 1`、`status = 'completed'`，其余已发布图片不受影响。
     - **重绘完成后保持隐藏待审**：新图在暂存目录校验通过后归档旧版至 `previous/`、原子替换当前图并递增 `version`，**`visibility` 仍保持 `'hidden'`**（不自动重新公开，也不撤回整套的 `published` 标记）。管理员审图满意后，手动调用可见性接口将该格切回 `'public'` 或 `'members'`（自动触发衍生物重建）；不满意则可继续填意见再次重绘。
     - **重绘失败**：保留当前已有文件与版本，保持 `'hidden'` 状态等待管理员重试或手动恢复。
   - 对**未发布草稿**重绘单格时，由于套图本身尚未发布，重绘完成仅更新该格版本与草稿 `revision`（若此前已有过未到点审批 `publish_approved_at`，则清除旧审批需按新 `revision` 重新审批）。
5. **发布触发**：完成、审批、到点心跳和提前发布共用同一判定。具备资格且 `publish_at` 为空或已到达时，在确认衍生物最新且校验通过后，在一个事务内激活产物指针、应用 `scheduled_visibility` 到 `visibility` 并置 `published=1, artifacts_dirty=0`。管理员「提前发布」仅跳过时间条件；零点仍缺图或缺审批时继续等待，条件补齐后发布。
6. **可见性变更与解耦衍生物重建（`ArtifactRebuilder`）**：
   - 衍生物重建（合集图、合集缩略图、ZIP）运行在**独立于 Codex 生图队列的轻量重建器**中（按 `run_id` 串行加锁，不阻塞且不被 10 分钟生图任务阻塞）。
   - **已发布套图收紧权限**（如 `public → members` / `hidden`，或 `members → hidden`）：在同一 DB 事务内更新单图 `visibility`（同步写入 `scheduled_visibility`），**立即清空受影响范围的 `grid_*` / `bundle_*` 指针**并置 `artifacts_dirty = 1`；随后触发 `ArtifactRebuilder` 在暂存目录构建替代产物，待全部校验通过且比对当前输入签名（`input_signature`）未被并发修改后，一次事务原子提交新指针并置 `artifacts_dirty = 0`。若并发有更新的权限修改，旧重建结果直接丢弃不生效；若重建失败或重启中断，受影响旧指针保持为空（`artifacts_dirty = 1`），由服务启动自检或管理员重试恢复。
   - **已发布套图放宽权限**（如重绘满意后 `hidden → public`）或**切换 `include_cover_in_grid`**：在同一事务置 `artifacts_dirty = 1` 并立即触发 `ArtifactRebuilder` 重建后原子切换指针（放宽权限期间不清空原有合法旧产物，避免无谓 404）。
   - **未发布草稿修改可见性**：仅更新 `scheduled_visibility` 并置 `artifacts_dirty = 1`，由 `ArtifactRebuilder` 按预定范围更新草稿预览合集。

---

## 4. 本地磁盘目录与归档命名规范

> **命名原则**：当前生效的单图与封面**不带版本号**（固定文件名 `cover/cover.png`、`panels/panel_01.png`、`thumbs/panel_01.webp`）；**仅 `previous/` 目录下被替换的历史归档文件带版本号后缀**（如 `previous/panel_03_1.png`）。数据库中的 `panels.version` 仅用于计数归档序号及前端 URL 刷新（`?v=<version>`）。

```text
data/
├── anime_bday.db                          # SQLite 主库（附带 -wal / -shm）
├── backups/                               # sqlite3 .backup 每日备份目录
├── avatars/
│   └── anilist_<anilist_id>.webp          # 压缩后的 256px WebP 本地头像
└── runs/
    └── <run_id>/                          # 例: 2026-04-07_frieren_classic_cel_a1b2c3
        ├── character_profile.json         # Codex 上下文导出
        ├── storyboard.json                # Stage A 规划原始备份
        ├── codex_events.log               # Codex 执行日志
        ├── references/
        │   ├── ref_01_anilist.png
        │   ├── ref_02_pixiv.png
        │   └── upload_<ts>_<hex>.png      # 管理员单格重绘临时上传参考图
        ├── cover/cover.png                # 当前封面
        ├── panels/
        │   ├── panel_01.png               # 当前九格使用固定文件名
        │   ├── ...
        │   └── panel_09.png
        ├── previous/                      # 仅存本 run 被替换的图片；版本号从 1 起
        │   ├── cover_1.png
        │   ├── cover_1.webp
        │   ├── panel_03_1.png
        │   └── panel_03_1.webp
        ├── thumbs/
        │   ├── cover.webp
        │   ├── panel_01.webp
        │   ├── grid_public_clean_v<h8>.webp
        │   ├── grid_public_poster_v<h8>.webp
        │   ├── grid_members_clean_v<h8>.webp
        │   └── grid_members_poster_v<h8>.webp
        ├── grids/                         # 高清 PNG 合集（仅 member/admin 可下载）
        │   ├── grid_public_clean_v<h8>.png
        │   ├── grid_public_poster_v<h8>.png
        │   ├── grid_members_clean_v<h8>.png   # 若与 public 集合相同，DB 直接复用 public 路径不重复写盘
        │   └── grid_members_poster_v<h8>.png
        └── bundles/
            ├── bundle_members_v<h8>.zip   # 仅含 public+members 可见原图和合集
            └── bundle_admin_v<h8>.zip     # 按需包含全部原图、参考图及已剔除社媒文案的元数据
```

- **路径安全约束**：
  - 数据库内所有 `*_path` 列均存储**相对 `run_dir`（或 `data/`）的 POSIX 相对路径**，禁止存绝对路径（方便在 WSL 与云服务器之间迁移 `data/` 目录）。
  - 任何文件读写与下载接口必须先 `resolve()` 并校验 `target.is_relative_to(base_dir)`。
- **重绘提交顺序**。每次尝试使用独立暂存目录；从本次输出验证 PNG 并生成缩略图。记录预期旧版、新版和摘要，在单套图写锁内把旧原图与缩略图归档到 `previous/<image_name>_<version>.<ext>`，再原子替换各当前文件。原图和缩略图共享版本号。数据库事务提交新版本、摘要与 `history_json` 后才开放新版本读取。未完成切换期间阻止读取混合版本；重启时按持久记录完成提交或恢复旧版。重试使用已有的同摘要归档，不覆盖不同内容。
- **旧版本文件清理**。新指针生效后可删除无人引用的旧合集及 ZIP。单图历史仅由管理员清理，跳过尚在切换的文件；按成功删除的归档更新 `history_json`。下载路由和会员 ZIP 只引用获授权的当前文件。

