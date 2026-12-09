from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict
from zoneinfo import ZoneInfo

import yaml

from anime_bday.presets import PRESETS

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(env_path: Path | None = None) -> None:
    """Minimal .env loader (does not overwrite existing environment variables)."""
    path = env_path or (PROJECT_ROOT / ".env")
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass
class PipelineSettings:
    engine: str = "codex"
    preferred_gender: str = "female"
    top_candidates: int = 10
    data_dir: str = "data"
    log_dir: str = "logs"


@dataclass
class SourceSettings:
    anilist_cache_ttl_days: int = 30
    anilist_index_pages: int = 20
    enable_bangumi_enrichment: bool = True
    max_reference_images: int = 3
    enable_pixiv: bool = True
    enable_booru_fallback: bool = True


@dataclass
class CodexSettings:
    binary: str = "codex"
    image_mode: str = "subscription"  # "subscription" | "api_tool"
    strategy: str = "per_panel"
    batch_size: int = 3
    unset_openai_api_key: bool = True
    model: str = ""
    sandbox: str = "workspace-write"
    max_concurrency: int = 1
    stagger_seconds: float = 1.5
    panel_cooldown_seconds: int = 2
    timeout_seconds: int = 420
    panel_retries: int = 1


@dataclass
class GptImageSettings:
    model: str = "gpt-image-1.5"
    size: str = "1024x1024"
    quality: str = "high"
    max_refs_per_call: int = 3
    max_retries: int = 2
    timeout_seconds: int = 180


@dataclass
class GridSettings:
    tile_size: int = 1024
    clean_gap: int = 16
    poster_gap: int = 24
    clean_bg_color: str = "#FFFDF9"
    poster_bg_color: str = "#16161E"
    accent_color: str = "#FF7BA9"
    font_path: str = ""


@dataclass
class WebSettings:
    host: str = "127.0.0.1"
    port: int = 8787
    cookie_secure: bool = False
    session_days: int = 7

    @property
    def cookie_name(self) -> str:
        return "__Host-session" if self.cookie_secure else "bday_session"


@dataclass
class SchedulerSettings:
    timezone: str = "Asia/Shanghai"
    enabled: bool = True
    lead_days: int = 1
    run_time: str = "03:00"
    top_z: int = 1
    default_style_preset: str = "classic_cel"
    auto_confirm_cover: bool = True
    notify_time: str = "08:00"


@dataclass
class NotifySettings:
    site_url: str = ""


def now_tz(timezone: str = "Asia/Shanghai") -> datetime:
    return datetime.now(ZoneInfo(timezone))


def today_tz(timezone: str = "Asia/Shanghai") -> date:
    return now_tz(timezone).date()


@dataclass
class AppConfig:
    root_dir: Path = PROJECT_ROOT
    pipeline: PipelineSettings = field(default_factory=PipelineSettings)
    sources: SourceSettings = field(default_factory=SourceSettings)
    codex: CodexSettings = field(default_factory=CodexSettings)
    gpt_image: GptImageSettings = field(default_factory=GptImageSettings)
    grid: GridSettings = field(default_factory=GridSettings)
    web: WebSettings = field(default_factory=WebSettings)
    scheduler: SchedulerSettings = field(default_factory=SchedulerSettings)
    notify: NotifySettings = field(default_factory=NotifySettings)

    @property
    def data_path(self) -> Path:
        p = Path(self.pipeline.data_dir)
        return p if p.is_absolute() else (self.root_dir / p)

    @property
    def log_path(self) -> Path:
        p = Path(self.pipeline.log_dir)
        return p if p.is_absolute() else (self.root_dir / p)

    @property
    def openai_api_key(self) -> str:
        return os.environ.get("OPENAI_API_KEY", "").strip()

    @property
    def openai_base_url(self) -> str:
        return os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")

    @property
    def pixiv_refresh_token(self) -> str:
        return os.environ.get("PIXIV_REFRESH_TOKEN", "").strip()

    @property
    def pixiv_phpsessid(self) -> str:
        return os.environ.get("PIXIV_PHPSESSID", "").strip()

    @property
    def codex_binary(self) -> str:
        return os.environ.get("CODEX_BIN", "").strip() or self.codex.binary

    @property
    def web_auth_user(self) -> str:
        return os.environ.get("WEB_AUTH_USER", "").strip()

    @property
    def web_auth_pass(self) -> str:
        return os.environ.get("WEB_AUTH_PASS", "").strip()


def _merge_dataclass(instance: Any, overrides: Dict[str, Any]) -> None:
    if not isinstance(overrides, dict):
        return
    for key, value in overrides.items():
        if hasattr(instance, key) and value is not None:
            setattr(instance, key, value)


def _validate_config(cfg: AppConfig) -> None:
    if cfg.codex.strategy not in ("per_panel", "batch_session"):
        raise ValueError("codex.strategy must be per_panel or batch_session")
    if cfg.codex.image_mode not in ("subscription", "api_tool"):
        raise ValueError("codex.image_mode must be subscription or api_tool")
    for key, value in (("codex.batch_size", cfg.codex.batch_size),
                       ("codex.max_concurrency", cfg.codex.max_concurrency),
                       ("web.session_days", cfg.web.session_days)):
        if type(value) is not int or value < 1:
            raise ValueError(f"{key} must be a positive integer")
    s = cfg.scheduler
    if type(s.lead_days) is not int or not 0 <= s.lead_days <= 14:
        raise ValueError("scheduler.lead_days must be an integer from 0 to 14")
    if type(s.top_z) is not int or not 1 <= s.top_z <= 10:
        raise ValueError("scheduler.top_z must be an integer from 1 to 10")
    for key in ("run_time", "notify_time"):
        value = getattr(s, key)
        if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValueError(f"scheduler.{key} must be an HH:MM string")
    if not isinstance(s.default_style_preset, str) or s.default_style_preset not in PRESETS:
        raise ValueError("Unknown scheduler.default_style_preset")
    try:
        ZoneInfo(s.timezone)
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError(f"Invalid scheduler.timezone: {s.timezone}") from exc


def load_config(config_path: Path | None = None) -> AppConfig:
    load_dotenv()
    cfg = AppConfig()
    path = config_path or (PROJECT_ROOT / "config.yaml")
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        _merge_dataclass(cfg.pipeline, raw.get("pipeline", {}))
        _merge_dataclass(cfg.sources, raw.get("sources", {}))
        _merge_dataclass(cfg.codex, raw.get("codex", {}))
        _merge_dataclass(cfg.gpt_image, raw.get("gpt_image", {}))
        _merge_dataclass(cfg.grid, raw.get("grid", {}))
        _merge_dataclass(cfg.web, raw.get("web", {}))
        _merge_dataclass(cfg.scheduler, raw.get("scheduler", {}))
        _merge_dataclass(cfg.notify, raw.get("notify", {}))
    secure = os.environ.get("WEB_COOKIE_SECURE", "").strip().lower()
    if secure:
        if secure not in {"true", "false", "1", "0"}:
            raise ValueError("WEB_COOKIE_SECURE must be true or false")
        cfg.web.cookie_secure = secure in {"true", "1"}
    _validate_config(cfg)
    return cfg
