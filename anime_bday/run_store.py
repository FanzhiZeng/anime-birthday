"""Paths, snapshots and locks shared by the M2 workers."""
import hashlib
import json
import threading
from pathlib import Path
from weakref import WeakValueDictionary

from PIL import Image

from anime_bday.config import now_tz
from anime_bday.models import CharacterInfo


_locks = WeakValueDictionary()
_guard = threading.Lock()


def run_lock(db, run_id, purpose):
    key = (str(db.path.resolve()), run_id, purpose)
    with _guard:
        return _locks.setdefault(key, threading.RLock())


def child(root, relative):
    path = Path(relative)
    result = (root / path).resolve()
    if path.is_absolute() or result == root.resolve() or not result.is_relative_to(root.resolve()):
        raise ValueError("Invalid relative artifact path")
    return result


def run_directory(db, run_id):
    if not run_id or Path(run_id).name != run_id or "\\" in run_id:
        raise ValueError("Invalid run id")
    parent = (db.cfg.data_path / "runs").resolve()
    path = child(parent, run_id)
    if path != parent / run_id:
        raise ValueError("Invalid run directory")
    return path


def timestamp(db):
    return now_tz(db.cfg.scheduler.timezone).isoformat()


def signature(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()[:16]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            h.update(block)
    return h.hexdigest()[:16]


def thumbnail(source, target, size=480):
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as image:
        image.thumbnail((size, size), Image.Resampling.LANCZOS)
        image.convert("RGB").save(target, "WEBP", quality=85)


def character_info(row):
    return CharacterInfo.from_dict(dict(dict(row), source="anilist", character_id=str(row["anilist_id"]),
                                         image_url=row["avatar_url"], site_url=row["anilist_url"]))


def snapshot(conn, run_id):
    run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        raise ValueError(f"Unknown run: {run_id}")
    panels = conn.execute("SELECT * FROM panels WHERE run_id=? ORDER BY panel_index", (run_id,)).fetchall()
    return dict(run), [dict(p) for p in panels]


def create_run(conn, character, target, *, mode, style, now, mock=False, include_cover=False):
    from datetime import datetime, time
    from uuid import uuid4

    slug = character_info(character).slug
    rid = f"{target.isoformat()}_{slug}_{style}_{uuid4().hex[:12]}"
    publish_at = datetime.combine(target, time.min, now.tzinfo).isoformat() if target > now.date() else None
    conn.execute("""INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                  status,publish_at,include_cover_in_grid,created_at,updated_at)
                  VALUES(?,?,?,?,?,?,?,'queued',?,?,?,?)""",
                 (rid, character["id"], target.isoformat(), character["birthday_mmdd"], style, mode,
                  "codex-mock" if mock else "codex", publish_at, int(include_cover), now.isoformat(), now.isoformat()))
    return rid
