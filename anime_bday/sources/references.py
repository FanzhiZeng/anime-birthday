from __future__ import annotations

import io
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from anime_bday.config import AppConfig
from anime_bday.models import CharacterInfo, ReferenceImage

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _download_image_bytes(
    url: str,
    referer: Optional[str] = None,
    cookie: Optional[str] = None,
    timeout: int = 25,
) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept": "image/*,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _save_normalized_png(raw_bytes: bytes, dest_path: Path, max_side: int = 1280) -> bool:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img = img.convert("RGB")
            w, h = img.size
            if w < 120 or h < 120:
                return False
            scale = min(1.0, max_side / float(max(w, h)))
            if scale < 1.0:
                img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(dest_path, format="PNG")
            return True
    except Exception:
        return False


def _fetch_pixiv_candidates(
    character: CharacterInfo,
    cfg: AppConfig,
    limit: int = 4,
) -> List[Tuple[str, str, int]]:
    """
    Return list of (image_url, title, bookmark_score) from Pixiv.
    Supports:
      1) pixivpy3 with PIXIV_REFRESH_TOKEN (if installed & configured)
      2) Pixiv Web AJAX search with PIXIV_PHPSESSID cookie (if configured)
    """
    keyword = character.name_native or character.name_full
    if not keyword:
        return []

    results: List[Tuple[str, str, int]] = []

    # Method 1: pixivpy3 AppAPI
    if cfg.pixiv_refresh_token:
        try:
            from pixivpy3 import AppPixivAPI  # type: ignore

            api = AppPixivAPI()
            api.auth(refresh_token=cfg.pixiv_refresh_token)
            res = api.search_illust(keyword, search_target="partial_match_for_tags", sort="popular_desc")
            illusts = getattr(res, "illusts", None) or []
            # Sort by total_bookmarks just in case
            illusts = sorted(illusts, key=lambda x: int(getattr(x, "total_bookmarks", 0)), reverse=True)
            for item in illusts:
                if getattr(item, "x_restrict", 0) != 0:
                    continue
                if getattr(item, "sanity_level", 2) > 4:
                    continue
                image_urls = getattr(item, "image_urls", None) or {}
                url = image_urls.get("large") or image_urls.get("medium") or ""
                if url:
                    results.append((url, str(getattr(item, "title", "")), int(getattr(item, "total_bookmarks", 0))))
                if len(results) >= limit:
                    return results
        except Exception:
            pass

    # Method 2: Pixiv Web AJAX with PHPSESSID
    if cfg.pixiv_phpsessid:
        try:
            q = urllib.parse.quote(keyword)
            api_url = (
                f"https://www.pixiv.net/ajax/search/illustrations/{q}"
                f"?word={q}&order=popular_d&mode=safe&p=1&s_mode=s_tag&type=illust"
            )
            req = urllib.request.Request(
                api_url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Referer": "https://www.pixiv.net/",
                    "Cookie": f"PHPSESSID={cfg.pixiv_phpsessid}",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            illust_data = (((data.get("body") or {}).get("illust") or {}).get("data")) or []
            for item in illust_data:
                if item.get("xRestrict", 0) != 0:
                    continue
                url = item.get("url") or ""
                if url:
                    results.append((url, str(item.get("title", "")), int(item.get("bookmarkCount", 0))))
                if len(results) >= limit:
                    return results
        except Exception:
            pass

    return results


def _to_booru_tag(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\s]+", "", name.lower()).strip()
    return re.sub(r"\s+", "_", cleaned)


def _fetch_safebooru_candidates(character: CharacterInfo, limit: int = 4) -> List[Tuple[str, str, int, str]]:
    """
    Zero-auth SFW anime character art fallback via Safebooru / Danbooru.
    Returns list of (image_url, title, score, source_name).
    """
    results: List[Tuple[str, str, int, str]] = []
    full = character.name_full.strip()
    if not full:
        return results

    parts = full.split()
    tag_variants = [_to_booru_tag(full)]
    if len(parts) == 2:
        tag_variants.append(_to_booru_tag(f"{parts[1]} {parts[0]}"))

    # 1) Try Danbooru general-rated high-score solo art first
    for tag in tag_variants:
        if not tag:
            continue
        try:
            tags_q = urllib.parse.quote(f"{tag} solo rating:g order:score")
            url = f"https://danbooru.donmai.us/posts.json?tags={tags_q}&limit={limit * 2}"
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                posts = json.loads(resp.read().decode("utf-8"))
            if isinstance(posts, list):
                for post in posts:
                    img_url = post.get("large_file_url") or post.get("file_url") or ""
                    if img_url and img_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                        results.append(
                            (img_url, f"Danbooru #{post.get('id', '')}", int(post.get("score", 0)), "danbooru")
                        )
                    if len(results) >= limit:
                        return results
        except Exception:
            continue

    # 2) Fallback to Safebooru JSON API
    for tag in tag_variants:
        if not tag:
            continue
        try:
            tags_q = urllib.parse.quote(f"{tag} solo")
            url = f"https://safebooru.org/index.php?page=dapi&s=post&q=index&json=1&tags={tags_q}&limit={limit * 2}"
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("utf-8").strip()
                posts = json.loads(text) if text else []
            if isinstance(posts, list):
                posts.sort(key=lambda p: int(p.get("score") or 0), reverse=True)
                for post in posts:
                    img_url = post.get("sample_url") or post.get("file_url") or ""
                    if not img_url and post.get("directory") and post.get("image"):
                        img_url = f"https://safebooru.org/images/{post['directory']}/{post['image']}"
                    if img_url and img_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                        results.append(
                            (img_url, f"Safebooru #{post.get('id', '')}", int(post.get("score") or 0), "safebooru")
                        )
                    if len(results) >= limit:
                        return results
        except Exception:
            continue

    return results


def _create_mock_reference(character: CharacterInfo, dest_path: Path, index: int) -> ReferenceImage:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    palettes = [
        ((38, 33, 62), (255, 130, 178), (255, 224, 150)),
        ((26, 46, 68), (120, 210, 255), (255, 180, 210)),
        ((54, 34, 58), (255, 168, 128), (195, 160, 255)),
    ]
    bg, accent1, accent2 = palettes[(index - 1) % len(palettes)]
    img = Image.new("RGB", (640, 800), bg)
    draw = ImageDraw.Draw(img)

    # Decorative background circles
    draw.ellipse((-80, -80, 360, 360), fill=(bg[0] + 18, bg[1] + 16, bg[2] + 24))
    draw.ellipse((340, 440, 760, 860), fill=(bg[0] + 14, bg[1] + 20, bg[2] + 28))
    # Stylized silhouette card frame
    draw.rounded_rectangle((44, 44, 596, 756), radius=32, outline=accent1, width=5)
    # Stylized anime portrait placeholder emblem
    draw.ellipse((215, 150, 425, 360), fill=accent2)
    draw.pieslice((160, 360, 480, 680), start=180, end=360, fill=accent1)

    font = ImageFont.load_default()
    label = f"MOCK REF #{index}\n{character.name_full}\n({character.series_title})"
    draw.multiline_text((76, 610), label, fill=(255, 255, 255), font=font, spacing=8)
    img.save(dest_path, format="PNG")
    return ReferenceImage(
        index=index,
        source="mock",
        local_path=str(dest_path),
        original_url="",
        title=f"Mock Reference #{index} ({character.display_name})",
        score=1000 - index * 100,
    )


def collect_reference_images(
    character: CharacterInfo,
    ref_dir: Path,
    cfg: AppConfig,
    mock: bool = False,
) -> List[ReferenceImage]:
    """
    Collect up to cfg.sources.max_reference_images SFW reference images:
      1) Official portrait from AniList / Bangumi
      2) Pixiv popular illustrations (if credentials provided)
      3) Safebooru / Danbooru high-score SFW art fallback
    """
    ref_dir.mkdir(parents=True, exist_ok=True)
    max_refs = max(1, cfg.sources.max_reference_images)

    if mock:
        return [
            _create_mock_reference(character, ref_dir / f"ref_{i:02d}_mock.png", i)
            for i in range(1, min(max_refs, 2) + 1)
        ]

    collected: List[ReferenceImage] = []
    seen_urls: set[str] = set()

    def try_add(
        url: str,
        source: str,
        title: str,
        score: int = 0,
        referer: Optional[str] = None,
    ) -> bool:
        if not url or url in seen_urls or len(collected) >= max_refs:
            return False
        seen_urls.add(url)
        idx = len(collected) + 1
        dest = ref_dir / f"ref_{idx:02d}_{source}.png"
        try:
            raw = _download_image_bytes(url, referer=referer)
            if _save_normalized_png(raw, dest):
                collected.append(
                    ReferenceImage(
                        index=idx,
                        source=source,
                        local_path=str(dest),
                        original_url=url,
                        title=title,
                        score=score,
                    )
                )
                return True
        except Exception:
            return False
        return False

    # 1) Official portrait(s)
    if character.image_url:
        try_add(character.image_url, "anilist", f"{character.display_name} 官方立绘 (AniList)", score=character.favourites)
    if len(collected) < max_refs and character.bangumi_image_url:
        try_add(character.bangumi_image_url, "bangumi", f"{character.display_name} 官方立绘 (Bangumi)", score=character.favourites)

    # 2) Pixiv popular fanart
    if len(collected) < max_refs and cfg.sources.enable_pixiv:
        for url, title, score in _fetch_pixiv_candidates(character, cfg, limit=max_refs + 2):
            try_add(url, "pixiv", title or "Pixiv 热门插画", score=score, referer="https://www.pixiv.net/")
            if len(collected) >= max_refs:
                break

    # 3) Safebooru / Danbooru SFW popular art fallback
    if len(collected) < max_refs and cfg.sources.enable_booru_fallback:
        for url, title, score, src in _fetch_safebooru_candidates(character, limit=max_refs + 2):
            try_add(url, src, title, score=score)
            if len(collected) >= max_refs:
                break

    return collected
