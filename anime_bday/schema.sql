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
