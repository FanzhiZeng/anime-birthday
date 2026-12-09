"""Import the AniList popularity index into the local birthday calendar."""
from __future__ import annotations

import argparse
import json
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from anime_bday.config import load_config, now_tz, today_tz
from anime_bday.db import Database
from anime_bday.models import CharacterInfo
from anime_bday.sources.anilist import popular_characters
from anime_bday.sources.mock_data import get_mock_birthday_characters
from anime_bday.sources.zh_name import resolve_mainland_zh_name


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同步 AniList 热门角色生日索引")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--limit", type=int, default=4000)
    parser.add_argument("--mock", action="store_true", help="使用独立 mock 数据目录进行离线同步")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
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
        print(json.dumps(sync_index(db, candidates), ensure_ascii=False))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
