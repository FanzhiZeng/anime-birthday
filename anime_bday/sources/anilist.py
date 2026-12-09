from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from itertools import islice
from pathlib import Path
from typing import Any, Dict, List, Optional

from anime_bday.models import CharacterInfo

ANILIST_GRAPHQL_URL = "https://graphql.anilist.co"

QUERY_IS_BIRTHDAY = """
query ($page: Int, $perPage: Int) {
  Page(page: $page, perPage: $perPage) {
    pageInfo { hasNextPage }
    characters(isBirthday: true, sort: FAVOURITES_DESC) {
      id
      name { full native alternative }
      image { large medium }
      gender
      favourites
      description(asHtml: false)
      siteUrl
      dateOfBirth { year month day }
      media(perPage: 3, sort: POPULARITY_DESC) {
        nodes {
          title { romaji english native }
        }
      }
    }
  }
}
"""

QUERY_POPULAR_PAGE = """
query ($page: Int, $perPage: Int) {
  Page(page: $page, perPage: $perPage) {
    pageInfo { hasNextPage }
    characters(sort: FAVOURITES_DESC) {
      id
      name { full native alternative }
      image { large medium }
      gender
      favourites
      description(asHtml: false)
      siteUrl
      dateOfBirth { year month day }
      media(perPage: 3, sort: POPULARITY_DESC) {
        nodes {
          title { romaji english native }
        }
      }
    }
  }
}
"""

QUERY_SEARCH_CHARACTER = """
query ($search: String, $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    characters(search: $search, sort: FAVOURITES_DESC) {
      id
      name { full native alternative }
      image { large medium }
      gender
      favourites
      description(asHtml: false)
      siteUrl
      dateOfBirth { year month day }
      media(perPage: 3, sort: POPULARITY_DESC) {
        nodes {
          title { romaji english native }
        }
      }
    }
  }
}
"""


def _clean_description(raw: str | None) -> str:
    if not raw:
        return ""
    text = re.sub(r"~!.*?!~", "", raw, flags=re.S)
    text = re.sub(r"__([^_]+)__", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:900]


def _post_graphql(query: str, variables: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        ANILIST_GRAPHQL_URL,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "anime-birthday-pipeline/0.1 (+https://github.com/local)",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("errors"):
        raise RuntimeError(f"AniList GraphQL error: {data['errors']}")
    return data.get("data", {})


def _parse_character(node: Dict[str, Any]) -> CharacterInfo:
    name = node.get("name") or {}
    dob = node.get("dateOfBirth") or {}
    image = node.get("image") or {}
    media_nodes = ((node.get("media") or {}).get("nodes")) or []
    series_title = ""
    series_native = ""
    if media_nodes:
        t = media_nodes[0].get("title") or {}
        series_title = t.get("english") or t.get("romaji") or t.get("native") or ""
        series_native = t.get("native") or t.get("romaji") or ""

    alts = [a for a in (name.get("alternative") or []) if isinstance(a, str) and a.strip()]
    return CharacterInfo(
        source="anilist",
        character_id=str(node.get("id", "")),
        name_full=(name.get("full") or "").strip(),
        name_native=(name.get("native") or "").strip(),
        series_title=series_title.strip(),
        series_native=series_native.strip(),
        birthday_month=int(dob.get("month") or 0),
        birthday_day=int(dob.get("day") or 0),
        gender=(node.get("gender") or "").strip(),
        favourites=int(node.get("favourites") or 0),
        description=_clean_description(node.get("description")),
        image_url=image.get("large") or image.get("medium") or "",
        site_url=node.get("siteUrl") or "",
        extra_tags=alts[:5],
    )


def _filter_by_gender(characters: List[CharacterInfo], preferred_gender: str) -> List[CharacterInfo]:
    pref = (preferred_gender or "any").strip().lower()
    if pref in ("any", "all", ""):
        return characters
    matched = [c for c in characters if c.gender.lower() == pref]
    return matched if matched else characters


def _retry_delay(header: str | None, attempt: int) -> float:
    if header:
        try:
            return max(0, int(header))
        except ValueError:
            try:
                return max(0, parsedate_to_datetime(header).timestamp() - time.time())
            except (TypeError, ValueError, OverflowError, OSError):
                pass
    return 2 ** attempt


def _popular_page(number: int) -> Dict[str, Any]:
    for attempt in range(4):
        try:
            return _post_graphql(QUERY_POPULAR_PAGE, {"page": number, "perPage": 50})["Page"]
        except urllib.error.HTTPError as exc:
            if attempt == 3 or exc.code not in (429, 500, 502, 503, 504):
                raise
            delay = _retry_delay(exc.headers.get("Retry-After") if exc.headers else None, attempt)
            if delay > 300:
                raise  # End this scan rather than retry before the server permits it.
            exc.close()
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 3:
                raise
            delay = 2 ** attempt
        time.sleep(delay)
    raise AssertionError("Unreachable retry state")


def popular_characters(limit: int):
    """Yield the first limit popularity-ranked entries before birthday filtering."""
    for offset in range(0, limit, 50):
        page = _popular_page(offset // 50 + 1)
        for node in islice(page["characters"], limit - offset):
            yield _parse_character(node)
        if not page["pageInfo"]["hasNextPage"]:
            break
        if offset + 50 < limit:
            time.sleep(0.7)


class AniListClient:
    def __init__(self, cache_dir: Path, cache_ttl_days: int = 30, index_pages: int = 20) -> None:
        self.cache_dir = cache_dir
        self.cache_path = cache_dir / "anilist_popular_cache.json"
        self.cache_ttl_days = cache_ttl_days
        self.index_pages = index_pages

    def fetch_today_fast(self, per_page: int = 30) -> List[CharacterInfo]:
        """Try AniList's server-side isBirthday: true filter for today's birthdays."""
        data = _post_graphql(QUERY_IS_BIRTHDAY, {"page": 1, "perPage": per_page})
        nodes = ((data.get("Page") or {}).get("characters")) or []
        return [_parse_character(n) for n in nodes]

    def search_character(self, name: str, limit: int = 10) -> List[CharacterInfo]:
        data = _post_graphql(QUERY_SEARCH_CHARACTER, {"search": name, "perPage": limit})
        nodes = ((data.get("Page") or {}).get("characters")) or []
        return [_parse_character(n) for n in nodes]

    def sync_popular_cache(self, max_pages: Optional[int] = None) -> List[Dict[str, Any]]:
        """Download top popular characters with birthdays into a local JSON cache."""
        pages = max_pages or self.index_pages
        collected = [c.to_dict() for c in popular_characters(pages * 50)
                     if c.birthday_month and c.birthday_day]

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": datetime.now().isoformat(),
            "count": len(collected),
            "characters": collected,
        }
        self.cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return collected

    def _load_or_sync_cache(self) -> List[CharacterInfo]:
        if self.cache_path.exists():
            try:
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                updated = datetime.fromisoformat(raw.get("updated_at", "2000-01-01T00:00:00"))
                if datetime.now() - updated < timedelta(days=self.cache_ttl_days):
                    return [CharacterInfo.from_dict(c) for c in raw.get("characters", [])]
            except Exception:
                pass
        rows = self.sync_popular_cache()
        return [CharacterInfo.from_dict(c) for c in rows]

    def get_birthday_characters(
        self,
        month: int,
        day: int,
        preferred_gender: str = "female",
        top_n: int = 10,
        is_today: bool = True,
    ) -> List[CharacterInfo]:
        candidates: List[CharacterInfo] = []

        # 1) Fast path for today via AniList isBirthday: true
        if is_today:
            try:
                fast = self.fetch_today_fast(per_page=max(30, top_n * 3))
                exact = [c for c in fast if c.birthday_month == month and c.birthday_day == day]
                candidates = exact if exact else fast
            except Exception:
                candidates = []

        # 2) Fallback / arbitrary-date lookup via cached popularity index
        if not candidates:
            all_chars = self._load_or_sync_cache()
            candidates = [
                c for c in all_chars if c.birthday_month == month and c.birthday_day == day
            ]
            # If no exact match in cache (rare date), pick closest birthday in cache
            if not candidates and all_chars:
                target_doy = month * 31 + day
                candidates = sorted(
                    all_chars,
                    key=lambda c: (
                        abs((c.birthday_month * 31 + c.birthday_day) - target_doy),
                        -c.favourites,
                    ),
                )[:top_n]

        candidates.sort(key=lambda c: c.favourites, reverse=True)
        filtered = _filter_by_gender(candidates, preferred_gender)
        return filtered[:top_n]
