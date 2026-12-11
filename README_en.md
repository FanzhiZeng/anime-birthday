<div align="center">

# Anime Birthday Gallery

A lightweight, self-hosted automated birthday illustration pipeline and web gallery for female anime characters

<p>
  <a href="./README.md">简体中文</a> ·
  <strong>English</strong>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-WAL-003B57?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite WAL" />
  <img src="https://img.shields.io/badge/Codex_CLI-Subscription-111111?style=flat-square" alt="Codex CLI Subscription" />
</p>

</div>

Each day, the system picks birthday characters from a local 366-day character library, gathers reference artwork, and uses **Codex CLI (ChatGPT Plus / Pro subscription with built-in `$imagegen` — no `OPENAI_API_KEY` required)** to plan and illustrate a full-day birthday series plus a cover image. It automatically composes clean and poster collections, packages downloadable ZIP bundles, and serves a role-isolated lightweight web gallery, admin dashboard, and scheduled email / webhook birthday notifications.

Python dependencies and CLI entrypoints (`anime-bday-web` / `anime-bday-sync` / `anime-bday-admin` / `anime-bday`) are managed with **`uv`**.

---

## Key Features

- **Zero-API-Cost Two-Stage Illustration Pipeline**: Defaults to Codex ChatGPT subscription mode (automatically isolating `OPENAI_API_KEY`). Stage A plans the storyboard, social caption, and cover artwork as a visual anchor; Stage B generates the series panels using the cover as the primary reference (supporting both per-panel and batch-session generation with automatic single-panel fallback), complete with resume support and independent per-panel redraws (archiving prior versions under `previous/`).
- **Local 366-Day Character Library & Style Presets**: Builds a local SQLite index from AniList via `anime-bday-sync` with on-demand Chinese localization and WebP avatars from Bangumi / Moegirl. Includes 6 anime art style presets and custom daily ordering from the admin panel.
- **Role-Isolated Lightweight Web Gallery**: Built with FastAPI and a zero-build native ES Modules SPA with public self-registration disabled:
  - **Guest**: Views today's public WebP thumbnails and social captions only (historical dates, full-resolution PNGs, and ZIP downloads are blocked);
  - **Member** (admin-created): Browses full history, downloads original PNGs and ZIP bundles, copies social captions in one click, submits generation or panel-redraw requests, and manages personal email subscriptions;
  - **Admin**: Reviews member requests, confirms covers and final releases, triggers per-panel redraws and visibility updates (`public` / `members` / `hidden`, with decoupled collection & ZIP rebuilds), reorders birthday schedules, configures automation & notifications, and manages users and disk cleanup.
- **Advance Generation, Scheduled Publishing & Notifications**: The web service embeds a single-worker job queue and scheduler heartbeat supporting advance draft generation (hidden by default), midnight (`00:00`) automatic or post-approval publishing, and scheduled SMTP email (with one-click unsubscribe links) plus Feishu / WeCom / DingTalk / Telegram webhooks.
- **Lightweight & Easy to Deploy**: Single-file SQLite (WAL mode) + single-process single-worker Uvicorn + streaming adaptive collages and thumbnails. Zero frontend build tools or external database servers required, shipped with one-step Linux setup and zero-downtime SQLite online backup scripts.

---

## Quick Try Locally / on WSL (Mock Mode, Zero Quota Usage)

No Codex login or subscription quota needed — all mock data is isolated under `data/_mock/`:

```bash
# 1. Clone and install locked dependencies (add --extra pixiv for official Pixiv AppAPI support)
git clone git@github.com:FanzhiZeng/anime-birthday.git
cd anime-birthday
uv sync --locked

# 2. Prepare environment and configuration files
cp .env.example .env
cp config.example.yaml config.yaml
# Edit .env to set ADMIN_USER and ADMIN_PASS; keep WEB_COOKIE_SECURE=false for local HTTP

# 3. Sync the mock character calendar and generate an offline preview set
uv run anime-bday-sync --mock
uv run anime-bday --mock

# Optional: try manual confirmation mode (pauses after cover generation until confirmed)
uv run anime-bday --mock --mode manual
uv run anime-bday --mock --run-id <run_id from the previous command> --confirm-cover

# 4. Start the mock web gallery
uv run anime-bday-web --mock --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787/` in your browser to explore the gallery and admin panel (health endpoint: `/api/health`).

> **WSL Tip**: Point `pipeline.data_dir` in `config.yaml` to a directory on the Linux filesystem and inspect active SQLite files from within the same WSL environment. To inspect data from Windows, export an online backup snapshot first.

---

## Production Deployment on Linux (Git + uv + systemd)

### 1. Bootstrap the Runtime Environment

```bash
git clone git@github.com:FanzhiZeng/anime-birthday.git
cd anime-birthday
bash deploy/setup_linux.sh
```

The script installs CJK fonts (`fonts-noto-cjk`), `uv`, Node.js 22, and Codex CLI, runs `uv sync --locked`, and checks system swap capacity.

> **Low-Memory Host Tip**: Verify with `swapon --show --bytes` that the host has at least **2 GiB of Swap** enabled (and mounted persistently across reboots; on WSL, configure `.wslconfig` on Windows). Keep the web server single-worker and leave `codex.max_concurrency` at `1`.

### 2. Sign In to Your ChatGPT Subscription (No API Key)

- **Option A — Device Auth (Recommended for headless servers)**
  ```bash
  codex login --device-auth
  ```
- **Option B — Copy credentials from an already signed-in machine**
  ```bash
  scp ~/.codex/auth.json user@your-server:~/.codex/auth.json
  ```
- Verify login status:
  ```bash
  uv run anime-bday --check-auth
  ```

### 3. Configure `.env` and `config.yaml`

Configuration follows a strict separation: **secrets in `.env`**, **defaults in `config.yaml`**, and **runtime scheduling editable in the admin UI**:

- **`.env`** (set the initial admin account before first DB initialization; enable secure cookies behind HTTPS):
  ```env
  ADMIN_USER=admin
  ADMIN_PASS=your-strong-password
  WEB_COOKIE_SECURE=true

  # Optional: Pixiv reference credentials
  # PIXIV_REFRESH_TOKEN=

  # Optional: SMTP email & Webhook notification credentials (see .env.example)
  # SMTP_HOST=
  # SMTP_PORT=465
  # SMTP_USER=
  # SMTP_PASS=
  # SMTP_FROM=
  # WEBHOOK_FEISHU_URL=
  ```
- **`config.yaml`** (copied from `config.example.yaml`):
  - Set `notify.site_url` to your public HTTPS gallery URL if notifications are enabled (used for character and unsubscribe links);
  - Optionally adjust `codex.strategy` (`per_panel` or `batch_session`), `pipeline.data_dir`, and default scheduling settings.

### 4. Initial Character Sync & User Creation

```bash
# Sync the 366-day character library from AniList and enrich the next 30 days with localized names & avatars
uv run anime-bday-sync --limit 4000 --enrich-days 30

# List today's birthday candidates
uv run anime-bday --list-today

# Optional: create a member account via CLI (can also be created in the Admin UI)
uv run anime-bday-admin create-user friend1
```

### 5. Enable the systemd Service & HTTPS Reverse Proxy

Because the web service embeds the single-worker job queue, scheduled publishing, and notification heartbeat, **only enable `anime-bday-web.service`** (do not enable legacy `anime-bday-daily.timer` or external generation crons, which would cause duplicate runs).

Replace `ubuntu` and `/opt/anime-birthday` in `deploy/systemd/anime-bday-web.service` with your server user and project path, then run:

```bash
sudo cp deploy/systemd/anime-bday-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now anime-bday-web.service
```

Place [deploy/Caddyfile.example](deploy/Caddyfile.example) (or Nginx) in front of `127.0.0.1:8787` for HTTPS termination (preserve external `Host` and pass `X-Forwarded-For` and `X-Forwarded-Proto`).

### 6. Scheduled Online SQLite Backups

Run `bash deploy/backup_db.sh` as the service user. It uses SQLite's online backup API to create a consistent snapshot, validates it with `PRAGMA quick_check`, prints the snapshot path, and prunes old snapshots (keeping the latest 14 by default; override with a positive integer `BACKUP_KEEP`, e.g. `BACKUP_KEEP=30`):

```bash
bash deploy/backup_db.sh
```

Schedule daily backups in the service user's crontab (defaults to `data/backups/`; pass custom source DB and backup directory as positional arguments if needed):

```cron
15 2 * * * /bin/bash /opt/anime-birthday/deploy/backup_db.sh
```

> Database snapshots contain metadata and records only; back up `data/runs/` and `data/avatars/` as well for full media recovery. Stop the service before restoring, keep the old data directory aside, restore both the snapshot and media, then restart the service.

---

## Docker Deployment (Optional)

Prepare `.env`, `config.yaml`, and a signed-in `~/.codex/auth.json` on the host before starting the container:

```bash
cp .env.example .env
cp config.example.yaml config.yaml
# Edit .env and config.yaml, then start (binds host 127.0.0.1:8787 by default)
docker compose up -d --build

# Run initial character sync inside the container
docker compose exec anime-bday-web uv run --locked anime-bday-sync --limit 4000 --enrich-days 30
```

> When reverse-proxying a container port from host Caddy/Nginx, note that the proxy peer IP seen inside the container may differ from `127.0.0.1`. Keep `WEB_COOKIE_SECURE=true` in `.env` for HTTPS deployments.

---

## CLI Quick Reference

```bash
# Web gallery server (single worker with embedded queue & scheduler heartbeat)
uv run anime-bday-web --host 127.0.0.1 --port 8787
uv run anime-bday-web --mock --host 127.0.0.1 --port 8787

# Incremental character library sync & localization/avatar enrichment
uv run anime-bday-sync --limit 4000 --enrich-days 30
uv run anime-bday-sync --mock

# User account management (interactive password prompt)
uv run anime-bday-admin create-user alice
uv run anime-bday-admin create-user admin2 --role admin

# Manual generation & debugging
uv run anime-bday --check-auth                      # Check Codex subscription login status
uv run anime-bday --list-today                      # List today's birthday candidates
uv run anime-bday --date 07-25 --pick 2             # Generate for a specific date & rank
uv run anime-bday --character "Frieren" --style watercolor_pastel
uv run anime-bday --mode manual                     # Manual cover-confirmation mode
uv run anime-bday --run-id <RUN_ID> --confirm-cover # Confirm cover and continue
uv run anime-bday --no-resume                       # Start a fresh run instead of resuming

# Run the full automated test suite
uv run python -m unittest discover -s tests -v
```

---

## Documentation (Chinese)

- [Architecture & Requirements](docs/01_architecture_and_requirements.md)
- [Database & Storage Specification](docs/02_database_and_storage_spec.md)
- [REST API & Frontend Contract](docs/03_api_and_frontend_contract.md)
- [Roadmap & Launch Checklist](docs/04_roadmap_and_collaboration.md)
