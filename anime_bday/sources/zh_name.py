from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from anime_bday.models import CharacterInfo

USER_AGENT = "anime-birthday-pipeline/0.2 (zh-cn character localization)"

# Common Traditional -> Simplified fallback characters frequently seen in anime names
_T2S_MAP = str.maketrans(
    "愛櫻澤繪遙瀨紅夢藍鈴蘭葉蓮華輝龍鳳劍銀鐵鋼風雲電雷雪霧霜靈魂聖惡魔神亞爾瑪麗絲娜維羅薩諾馬貝凱傑克漢萊賽達爾斯歐亞伊奧烏"
    "國學園會長團員戰士師團長姬樣宮殿門間開關東廣萬與為無從來對時見說語話讀寫書畫樂點燈煙際記憶願望禮物快樂慶祝歲",
    "爱樱泽绘遥濑红梦蓝铃兰叶莲华辉龙凤剑银铁钢风云电雷雪雾霜灵魂圣恶魔神亚尔玛丽丝娜维罗萨诺马贝凯杰克汉莱赛达尔斯欧亚伊奥乌"
    "国学园会长团员战士师团长姬样宫殿门间开关东广万与为无从来对时见说语话读写书画乐点灯烟际记忆愿望礼物快乐庆祝岁",
)

# Common Japanese kana / non-Simplified markers
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")


def has_cjk(text: str) -> bool:
    return bool(text and _HAN_RE.search(text))


def is_clean_zh_cn(text: str) -> bool:
    """True if string contains Chinese Han characters and no Japanese Hiragana/Katakana."""
    t = (text or "").strip()
    return bool(t) and has_cjk(t) and not _KANA_RE.search(t)


def normalize_zh_cn(text: str) -> str:
    """Clean brackets/notes and convert common Traditional characters to Simplified Chinese."""
    t = (text or "").strip()
    # Strip trailing parenthetical disambiguations like "（作品名）" or "(Character)"
    t = re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", t).strip()
    t = t.translate(_T2S_MAP)
    return t


def _http_get_json(url: str, timeout: int = 12) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _query_wikidata_zh_cn(query: str, errors: list[Exception] | None = None) -> Tuple[str, str]:
    """
    Query Wikidata for Mainland China (`zh-cn`) label.
    Returns (zh_cn_name, zh_cn_desc).
    """
    if not query.strip():
        return "", ""
    try:
        q = urllib.parse.quote(query.strip())
        search_url = (
            f"https://www.wikidata.org/w/api.php?action=wbsearchentities"
            f"&search={q}&language=ja&uselang=zh-cn&format=json&limit=5"
        )
        data = _http_get_json(search_url)
        items = data.get("search") or []
        if not items:
            search_url_en = (
                f"https://www.wikidata.org/w/api.php?action=wbsearchentities"
                f"&search={q}&language=en&uselang=zh-cn&format=json&limit=5"
            )
            data = _http_get_json(search_url_en)
            items = data.get("search") or []

        if not items:
            return "", ""

        entity_ids = [it["id"] for it in items[:4] if it.get("id")]
        if not entity_ids:
            return "", ""

        ent_url = (
            "https://www.wikidata.org/w/api.php?action=wbgetentities"
            f"&ids={'|'.join(entity_ids)}&props=labels|descriptions&languages=zh-cn|zh-hans|zh&format=json"
        )
        ent_data = _http_get_json(ent_url).get("entities") or {}
        for eid in entity_ids:
            ent = ent_data.get(eid) or {}
            labels = ent.get("labels") or {}
            descs = ent.get("descriptions") or {}
            # Strictly prioritize Mainland China zh-cn > zh-hans > zh
            for lang in ("zh-cn", "zh-hans", "zh"):
                val = (labels.get(lang) or {}).get("value", "")
                if is_clean_zh_cn(val):
                    desc = (descs.get("zh-cn") or descs.get("zh-hans") or descs.get("zh") or {}).get("value", "")
                    return normalize_zh_cn(val), desc
    except Exception as exc:
        if errors is not None:
            errors.append(exc)
        return "", ""
    return "", ""


def _query_zhwiki_cn(query: str, errors: list[Exception] | None = None) -> str:
    """Query zh.wikipedia with variant=zh-cn (MediaWiki Mainland China converter)."""
    if not query.strip():
        return ""
    try:
        q = urllib.parse.quote(query.strip())
        url = (
            "https://zh.wikipedia.org/w/api.php?action=query&list=search"
            f"&srsearch={q}&srlimit=3&format=json&variant=zh-cn"
        )
        data = _http_get_json(url)
        hits = ((data.get("query") or {}).get("search")) or []
        if not hits:
            return ""
        title = hits[0].get("title", "")
        # Resolve exact zh-cn converted displaytitle via parse/info
        t_q = urllib.parse.quote(title)
        conv_url = (
            "https://zh.wikipedia.org/w/api.php?action=query"
            f"&titles={t_q}&converttitles=1&variant=zh-cn&format=json"
        )
        conv_data = _http_get_json(conv_url)
        pages = ((conv_data.get("query") or {}).get("pages")) or {}
        for page in pages.values():
            cand = str(page.get("title") or "").strip()
            if is_clean_zh_cn(cand):
                return normalize_zh_cn(cand)
        if is_clean_zh_cn(title):
            return normalize_zh_cn(title)
    except Exception as exc:
        if errors is not None:
            errors.append(exc)
        return ""
    return ""


def resolve_mainland_zh_name(character: CharacterInfo, allow_network: bool = True, *,
                             errors: list[Exception] | None = None) -> CharacterInfo:
    """
    Guarantee Mainland China Simplified Chinese name (`character.name_zh`) as much as possible:
      1) Keep existing clean zh-cn name (normalized to Simplified Chinese)
      2) Query Wikidata (`zh-cn` / `zh-hans`) using native + full name
      3) Query Chinese Wikipedia (`variant=zh-cn`)
      4) If still missing, `codex_runner` storyboard schema also requires Codex to return
         `character_name_zh_cn` and writes it back into `character.name_zh`!
    """
    if is_clean_zh_cn(character.name_zh):
        character.name_zh = normalize_zh_cn(character.name_zh)
        return character

    if allow_network:
        queries: List[str] = []
        if character.name_native:
            queries.append(character.name_native)
            compact = re.sub(r"[\s・･]+", "", character.name_native)
            if compact and compact != character.name_native:
                queries.append(compact)
        if character.name_full:
            queries.append(character.name_full)

        # Tier 2: Wikidata zh-cn
        for q in queries:
            zh_name, zh_desc = _query_wikidata_zh_cn(q, errors)
            if is_clean_zh_cn(zh_name):
                character.name_zh = zh_name
                if zh_desc and not character.description_zh:
                    character.description_zh = zh_desc
                return character

        # Tier 3: zh.wikipedia variant=zh-cn
        for q in queries[:2]:
            hint = f"{q} {character.series_title}".strip() if character.series_title else q
            zh_name = _query_zhwiki_cn(hint, errors)
            if is_clean_zh_cn(zh_name) and len(zh_name) <= 16:
                character.name_zh = zh_name
                return character

    # Last heuristic fallback if native name is purely Kanji (no kana), e.g., 五条悟 / 牧瀬紅莉栖
    if not character.name_zh and is_clean_zh_cn(character.name_native):
        character.name_zh = normalize_zh_cn(character.name_native)

    return character
