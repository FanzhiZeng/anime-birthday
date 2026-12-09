"""Import the AniList popularity index into the local birthday calendar."""
from __future__ import annotations

import argparse
import json
import io
import logging
import time
import tempfile
from collections.abc import Iterable
from datetime import date, timedelta
from pathlib import Path

from PIL import Image

from anime_bday.config import load_config, now_tz, today_tz
from anime_bday.db import Database
from anime_bday.models import CharacterInfo
from anime_bday.sources.anilist import popular_characters
from anime_bday.sources.mock_data import get_mock_birthday_characters
from anime_bday.sources.zh_name import resolve_mainland_zh_name
from anime_bday.sources.bangumi import enrich_with_bangumi
from anime_bday.sources.references import _download_image_bytes
from anime_bday.run_store import character_info, child, run_lock, timestamp


def sync_index(db: Database, candidates: Iterable[CharacterInfo]) -> dict[str, int]:
    preferred = db.cfg.pipeline.preferred_gender.lower()
    scanned = 0
    rows = []
    stamp = now_tz(db.cfg.scheduler.timezone).isoformat()
    for char in candidates:
        scanned += 1
        if preferred != "any" and char.gender.lower() != preferred:
            continue
        try:
            birthday = date(2000, char.birthday_month, char.birthday_day)
        except ValueError:
            continue
        char = resolve_mainland_zh_name(char, allow_network=False)
        rows.append((int(char.character_id), char.name_full, char.name_native, char.name_zh,
                     char.series_title, char.series_native, char.series_zh, birthday.month,
                     birthday.day, birthday.strftime("%m-%d"), char.gender, char.favourites,
                     char.description, char.image_url, char.site_url, stamp))
    with db.connection() as conn:
        conn.executemany(
            """INSERT INTO characters
               (anilist_id,name_full,name_native,name_zh,series_title,series_native,series_zh,
                birthday_month,birthday_day,birthday_mmdd,gender,favourites,description,
                avatar_url,anilist_url,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(anilist_id) DO UPDATE SET
                name_full=excluded.name_full,name_native=excluded.name_native,
                name_zh=COALESCE(NULLIF(characters.name_zh,''),excluded.name_zh),
                series_title=excluded.series_title,series_native=excluded.series_native,
                series_zh=COALESCE(NULLIF(characters.series_zh,''),excluded.series_zh),
                birthday_month=excluded.birthday_month,birthday_day=excluded.birthday_day,
                birthday_mmdd=excluded.birthday_mmdd,gender=excluded.gender,
                favourites=excluded.favourites,description=excluded.description,
                avatar_url=excluded.avatar_url,anilist_url=excluded.anilist_url,
                updated_at=excluded.updated_at""", rows,
        )
        covered = conn.execute(
            "SELECT count(DISTINCT birthday_mmdd) FROM characters WHERE ?='any' OR lower(gender)=?",
            (preferred, preferred),
        ).fetchone()[0]
    return {"scanned": scanned, "matched": len(rows), "covered_days": covered, "total_days": 366}


def ensure_character_zh_enriched(db, character_id, *, allow_network=True, mock=False, avatar_downloader=None):
    with run_lock(db, character_id, "enrich"):
        with db.connection() as conn:
            row = conn.execute("SELECT * FROM characters WHERE id=?", (character_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown character")
        avatar = row["avatar_path"]
        has_avatar = bool(avatar and child(db.cfg.data_path, avatar).is_file())
        if row["zh_enriched"] and (has_avatar or not row["avatar_url"]):
            return dict(row)
        char = character_info(row)
        online = allow_network and not mock
        errors = []
        enriched = bool(row["zh_enriched"])
        if not enriched:
            if online and db.cfg.sources.enable_bangumi_enrichment:
                char = enrich_with_bangumi(char, errors=errors)
            char = resolve_mainland_zh_name(char, allow_network=online, errors=errors)
            enriched = bool(char.name_zh) or (online and not errors)
        url = char.image_url or char.bangumi_image_url
        if url and not has_avatar and (avatar_downloader or online):
            raw = (avatar_downloader or _download_image_bytes)(url)
            avatar = f"avatars/anilist_{row['anilist_id']}.webp"
            target = child(db.cfg.data_path, avatar)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                staged = Path(tmp) / "avatar.webp"
                with Image.open(io.BytesIO(raw)) as img:
                    img.thumbnail((256, 256), Image.Resampling.LANCZOS)
                    img.convert("RGB").save(staged, "WEBP")
                staged.replace(target)
        stamp = timestamp(db)
        with db.connection() as conn:
            conn.execute("""UPDATE characters SET name_zh=?,series_zh=?,description_zh=?,bangumi_url=?,
                            avatar_path=?,zh_enriched=?,zh_enriched_at=?,updated_at=? WHERE id=?""",
                         (char.name_zh, char.series_zh, char.description_zh, char.bangumi_url, avatar,
                          int(enriched), (row["zh_enriched_at"] or stamp) if enriched else None, stamp, character_id))
            return dict(conn.execute("SELECT * FROM characters WHERE id=?", (character_id,)).fetchone())


def enrich_upcoming_characters(db, *, days=30, today=None, allow_network=True, mock=False):
    if not 0 <= days <= 366:
        raise ValueError("days must be in 0..366")
    today = today or today_tz(db.cfg.scheduler.timezone)
    enriched = 0
    errors = []
    for offset in range(days):
        for row in db.birthdays((today + timedelta(days=offset)).strftime("%m-%d")):
            if row["zh_enriched"] and (not row["avatar_url"] or
                    (row["avatar_path"] and child(db.cfg.data_path, row["avatar_path"]).is_file())):
                continue
            try:
                result = ensure_character_zh_enriched(db, row["id"], allow_network=allow_network, mock=mock)
                enriched += result["zh_enriched"]
            except OSError:
                errors.append(row["id"])
                logging.getLogger(__name__).warning("Enrichment failed for character %s", row["id"])
            if allow_network and not mock:
                time.sleep(1)
    return {"enriched": enriched, "failed_character_ids": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同步 AniList 热门角色生日索引")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--limit", type=int, default=4000)
    parser.add_argument("--enrich-days", type=int, default=30)
    parser.add_argument("--mock", action="store_true", help="使用独立 mock 数据目录进行离线同步")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
    if not 0 <= args.enrich_days <= 366:
        parser.error("--enrich-days must be in 0..366")
    cfg = load_config(args.config)
    if args.mock:
        cfg.pipeline.data_dir = str(cfg.data_path / "_mock")
        today = today_tz(cfg.scheduler.timezone)
        candidates = get_mock_birthday_characters(today.month, today.day)[:args.limit]
        for char in candidates:
            char.character_id = char.character_id.removeprefix("mock-")
    else:
        candidates = popular_characters(args.limit)
    db = Database(cfg)
    try:
        db.initialize()
        result = sync_index(db, candidates)
        result.update(enrich_upcoming_characters(db, days=args.enrich_days, mock=args.mock))
        print(json.dumps(result, ensure_ascii=False))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
