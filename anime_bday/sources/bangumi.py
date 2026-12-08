from __future__ import annotations

import json
import urllib.request
from typing import Any, Dict, List, Optional

from anime_bday.models import CharacterInfo

BGM_SEARCH_URL = "https://api.bgm.tv/v0/search/characters"
BGM_CHAR_URL = "https://api.bgm.tv/v0/characters/{char_id}"


def _bgm_request(url: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 15) -> Dict[str, Any]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "anime-birthday-pipeline/0.1 (local personal birthday art tool)",
    }
    data = None
    method = "GET"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
        method = "POST"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_zh_name(infobox: List[Dict[str, Any]]) -> str:
    for item in infobox or []:
        key = str(item.get("key", "")).strip()
        if key in ("简体中文名", "中文名"):
            val = item.get("value")
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def enrich_with_bangumi(character: CharacterInfo) -> CharacterInfo:
    """Enrich an AniList CharacterInfo with Chinese name, summary, and Bangumi portrait."""
    keyword = character.name_native or character.name_full
    if not keyword:
        return character

    try:
        res = _bgm_request(BGM_SEARCH_URL, {"keyword": keyword, "filter": {"nsfw": False}})
        items = res.get("data") or []
        if not items and character.name_full and character.name_full != keyword:
            res = _bgm_request(
                BGM_SEARCH_URL,
                {"keyword": character.name_full, "filter": {"nsfw": False}},
            )
            items = res.get("data") or []
        if not items:
            return character

        # Prefer exact birthday match if available
        chosen = items[0]
        for item in items[:5]:
            if (
                item.get("birth_mon") == character.birthday_month
                and item.get("birth_day") == character.birthday_day
            ):
                chosen = item
                break

        char_id = chosen.get("id")
        detail = chosen
        if char_id:
            try:
                detail = _bgm_request(BGM_CHAR_URL.format(char_id=char_id))
            except Exception:
                detail = chosen

        zh_name = _extract_zh_name(detail.get("infobox") or [])
        if zh_name:
            character.name_zh = zh_name
        elif detail.get("name") and not character.name_native:
            character.name_native = str(detail["name"]).strip()

        summary = str(detail.get("summary") or "").strip()
        if summary:
            character.description_zh = summary[:900]

        images = detail.get("images") or {}
        large = images.get("large") or images.get("medium") or ""
        if large:
            character.bangumi_image_url = large

        if char_id:
            character.bangumi_url = f"https://bgm.tv/character/{char_id}"
    except Exception:
        # Enrichment is best-effort; never fail the pipeline
        return character

    return character
