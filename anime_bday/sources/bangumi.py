from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Dict, List, Optional

from anime_bday.models import CharacterInfo
from anime_bday.sources.zh_name import is_clean_zh_cn, normalize_zh_cn

BGM_SEARCH_URL = "https://api.bgm.tv/v0/search/characters"
BGM_CHAR_URL = "https://api.bgm.tv/v0/characters/{char_id}"


def _bgm_request(url: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 15) -> Dict[str, Any]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "anime-birthday-pipeline/0.2 (local personal birthday art tool)",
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
    """
    Extract Mainland China Simplified Chinese name from Bangumi infobox.
    Prioritizes explicit Mainland / Simplified entries over HK/TW variants.
    """
    priority_keys = ("简体中文名", "中文名", "别名")
    fallback_candidates: List[str] = []

    for target_key in priority_keys:
        for item in infobox or []:
            key = str(item.get("key", "")).strip()
            if key != target_key:
                continue
            val = item.get("value")
            if isinstance(val, str) and val.strip():
                if target_key in ("简体中文名", "中文名") and is_clean_zh_cn(val):
                    return normalize_zh_cn(val)
                if is_clean_zh_cn(val):
                    fallback_candidates.append(normalize_zh_cn(val))
            elif isinstance(val, list):
                # Prefer explicit Mainland ("大陆" / "简体") alias if present
                for sub in val:
                    if not isinstance(sub, dict):
                        continue
                    k_sub = str(sub.get("k") or "").strip()
                    v_sub = str(sub.get("v") or "").strip()
                    if not v_sub:
                        continue
                    if any(tag in k_sub for tag in ("大陆", "简体", "中译")) and is_clean_zh_cn(v_sub):
                        return normalize_zh_cn(v_sub)
                    if not any(tag in k_sub for tag in ("港", "台", "粤", "英", "日", "罗马")) and is_clean_zh_cn(v_sub):
                        fallback_candidates.append(normalize_zh_cn(v_sub))

    return fallback_candidates[0] if fallback_candidates else ""


def enrich_with_bangumi(character: CharacterInfo, *, errors: list[Exception] | None = None) -> CharacterInfo:
    """Enrich an AniList CharacterInfo with Mainland Chinese name, summary, and Bangumi portrait."""
    search_terms: List[str] = []
    if character.name_native:
        search_terms.append(character.name_native)
        compact = re.sub(r"[\s・･]+", "", character.name_native)
        if compact and compact != character.name_native:
            search_terms.append(compact)
    if character.name_full:
        search_terms.append(character.name_full)
    if not search_terms:
        return character

    try:
        items: List[Dict[str, Any]] = []
        for kw in search_terms:
            res = _bgm_request(BGM_SEARCH_URL, {"keyword": kw, "filter": {"nsfw": False}})
            items = res.get("data") or []
            if items:
                break
        if not items:
            return character

        # Prefer exact birthday match if available
        chosen = items[0]
        for item in items[:6]:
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
            except Exception as exc:
                if errors is not None:
                    errors.append(exc)
                detail = chosen

        zh_name = _extract_zh_name(detail.get("infobox") or [])
        if zh_name:
            character.name_zh = zh_name
        elif is_clean_zh_cn(str(detail.get("name") or "")):
            character.name_zh = normalize_zh_cn(str(detail["name"]))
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
    except Exception as exc:
        if errors is not None:
            errors.append(exc)
        return character

    return character
