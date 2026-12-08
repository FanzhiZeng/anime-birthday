from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


def slugify_name(name: str, fallback: str = "character") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return cleaned[:48] or fallback


@dataclass
class CharacterInfo:
    source: str
    character_id: str
    name_full: str
    name_native: str = ""
    name_zh: str = ""
    series_title: str = ""
    series_native: str = ""
    series_zh: str = ""
    birthday_month: int = 1
    birthday_day: int = 1
    gender: str = ""
    favourites: int = 0
    description: str = ""
    description_zh: str = ""
    image_url: str = ""
    site_url: str = ""
    bangumi_url: str = ""
    bangumi_image_url: str = ""
    extra_tags: List[str] = field(default_factory=list)

    @property
    def display_name(self) -> str:
        return self.name_zh or self.name_native or self.name_full

    @property
    def slug(self) -> str:
        return slugify_name(self.name_full or self.name_native, f"char-{self.character_id}")

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["display_name"] = self.display_name
        data["slug"] = self.slug
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CharacterInfo":
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class ReferenceImage:
    index: int
    source: str  # "anilist", "bangumi", "pixiv", "safebooru", "danbooru", "mock"
    local_path: str
    original_url: str = ""
    title: str = ""
    score: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PanelSpec:
    index: int  # 1..9
    time_label: str  # e.g. "07:30"
    title_zh: str  # e.g. "清晨醒来"
    title_en: str  # e.g. "Morning Wake-up"
    caption_zh: str  # Short story line for UI
    prompt: str  # Detailed English prompt for GPT Image
    mood: str = ""
    outfit: str = ""
    image_path: str = ""
    status: str = "pending"  # pending | generated | mock | failed
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PanelSpec":
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class RunManifest:
    run_id: str
    date_str: str  # YYYY-MM-DD
    birthday_mmdd: str  # MM-DD
    engine: str  # codex | direct | mock
    status: str  # running | completed | partial | failed
    created_at: str
    character: Dict[str, Any]
    references: List[Dict[str, Any]] = field(default_factory=list)
    panels: List[Dict[str, Any]] = field(default_factory=list)
    grid_clean_path: str = ""
    grid_poster_path: str = ""
    bundle_zip_path: str = ""
    codex_log_path: str = ""
    theme_summary_zh: str = ""
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
