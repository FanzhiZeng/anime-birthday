"""SQLite storage shared by the CLI, web service and background workers."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from queue import Empty, Full, LifoQueue
from typing import Any

from PIL import Image

from anime_bday.config import AppConfig, now_tz


def default_checkpoints() -> dict:
    return {
        "schema_version": 1,
        "profile_refs": {"verified": False, "refs_sha256": "", "updated_at": None},
        "storyboard": {"verified": False, "input_fingerprint": "", "updated_at": None},
        "cover": {"verified": False, "version": 0, "image_sha256": "", "thumb_sha256": "",
                  "confirmed_version": 0},
        "panels": {},
        "artifacts": {"input_signature": "", "public_count": 0, "members_count": 0,
                      "public_grid_hash": "", "members_grid_hash": "", "members_zip_hash": "",
                      "admin_zip_hash": "", "verified_at": None},
        "pending_swap": None,
    }


def load_checkpoints(raw: str) -> dict:
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema_version", 1) != 1:
        raise ValueError("Unsupported checkpoints_json format")
    result = default_checkpoints()
    for name, value in data.items():
        if name not in result:
            raise ValueError(f"Unknown checkpoint section: {name}")
        if isinstance(result[name], dict):
            if not isinstance(value, dict):
                raise ValueError(f"Expected a checkpoint object for {name}")
            result[name].update(value)
        else:
            result[name] = value
    return result


def _canonical_json(data: dict) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def dump_checkpoints(data: dict) -> str:
    return _canonical_json(data)


def compute_publication_revision(run_row: sqlite3.Row | Mapping[str, Any],
                                 panel_rows: Iterable[sqlite3.Row | Mapping[str, Any]]) -> str:
    checkpoints = load_checkpoints(run_row["checkpoints_json"])
    data = {key: run_row[key] for key in ("style_preset", "theme_summary_zh", "social_copy_zh")}
    data.update(run_id=run_row["id"], include_cover_in_grid=int(run_row["include_cover_in_grid"]), panels=[])
    for row in sorted(panel_rows, key=lambda panel: panel["panel_index"]):
        index = row["panel_index"]
        record = checkpoints["cover"] if index == 0 else checkpoints["panels"].get(str(index), {})
        data["panels"].append({"index": index, "version": row["version"], "status": row["status"],
                               "scheduled_visibility": row["scheduled_visibility"],
                               "image_sha256": record.get("image_sha256", "")})
    return hashlib.sha256(_canonical_json(data).encode()).hexdigest()[:16]


def _has_committed_image(runs_dir: Path, panel: sqlite3.Row) -> bool:
    """Only restore a readable current image belonging to the committed panel version."""
    if not panel["image_path"]:
        return False
    root = runs_dir.resolve()
    try:
        run_dir = (root / panel["run_id"]).resolve()
        image = (run_dir / panel["image_path"]).resolve()
        if run_dir.parent != root or not image.is_relative_to(run_dir):
            return False
        checkpoints = load_checkpoints(panel["checkpoints_json"])
        index = panel["panel_index"]
        record = checkpoints["cover"] if index == 0 else checkpoints["panels"].get(str(index), {})
        digest = record.get("image_sha256")
        swap = checkpoints["pending_swap"]
        if swap and swap["panel_index"] == index and not digest:
            return False
        with image.open("rb") as stream:
            if digest:
                actual = hashlib.sha256()
                for block in iter(lambda: stream.read(65536), b""):
                    actual.update(block)
                if actual.hexdigest()[:16] != digest or record["version"] != panel["version"]:
                    return False
                stream.seek(0)
            with Image.open(stream, formats=["PNG"]) as png:
                png.verify()
        return True
    except (OSError, ValueError, KeyError, SyntaxError, Image.DecompressionBombError):
        return False


class Database:
    """Reuse a small number of idle connections; each checkout owns its transaction."""

    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.path = cfg.data_path / "anime_bday.db"
        self._idle: LifoQueue[sqlite3.Connection] = LifoQueue(maxsize=4)

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.executescript(
                "PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;"
                "PRAGMA busy_timeout=5000; PRAGMA synchronous=NORMAL;"
            )
        except BaseException:
            conn.close()
            raise
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        try:
            conn = self._idle.get_nowait()
        except Empty:
            conn = self._open()
        try:
            with conn:
                yield conn
            if conn.in_transaction:
                raise RuntimeError("SQLite checkout ended with an open transaction")
        except BaseException:
            conn.close()
            raise
        try:
            self._idle.put_nowait(conn)
        except Full:
            conn.close()

    def initialize(self) -> None:
        from anime_bday.auth import bootstrap_admin

        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        settings = asdict(self.cfg.scheduler)
        settings["updated_at"] = now_tz(settings["timezone"]).isoformat()
        with self.connection() as conn:
            # connection() commits schema creation and initial settings/accounts together.
            conn.executescript("BEGIN IMMEDIATE;\n" + schema)
            keys = ", ".join(settings)
            values = ", ".join(":" + name for name in settings)
            conn.execute(
                f"INSERT INTO scheduler_settings (id, {keys}) VALUES (1, {values}) "
                "ON CONFLICT(id) DO NOTHING", settings,
            )
            bootstrap_admin(conn, settings["updated_at"])

    def recover_interrupted(self) -> None:
        """Called by the worker owner at startup, never by other CLI clients."""
        timestamp = now_tz(self.cfg.scheduler.timezone).isoformat()
        reason = "Service restarted during execution"
        with self.connection() as conn:
            conn.execute("""UPDATE generation_requests SET status='approved',updated_at=?
                         WHERE status='running' AND id IN (SELECT request_id FROM jobs WHERE status='running')""",
                         (timestamp,))
            conn.execute(
                "UPDATE jobs SET status='interrupted', error=?, finished_at=? WHERE status='running'",
                (reason, timestamp),
            )
            conn.execute(
                "UPDATE runs SET status='interrupted', error=?, updated_at=? "
                "WHERE status IN ('planning','generating','composing')", (reason, timestamp),
            )
            panels = conn.execute(
                "SELECT p.*, r.checkpoints_json, r.engine FROM panels p JOIN runs r ON r.id=p.run_id "
                "WHERE p.status='running'"
            ).fetchall()
            for panel in panels:
                restored = _has_committed_image(self.cfg.data_path / "runs", panel)
                status = "failed"
                if restored:
                    status = "mock" if panel["engine"].endswith("mock") else "generated"
                conn.execute("UPDATE panels SET status=?, error=?, updated_at=? WHERE id=?",
                             (status, reason, timestamp, panel["id"]))

    def birthdays(self, mmdd: str, gender: str | None = None) -> list[sqlite3.Row]:
        preferred = self.cfg.pipeline.preferred_gender if gender is None else gender
        with self.connection() as conn:
            return conn.execute(
                "SELECT * FROM characters WHERE birthday_mmdd=? "
                "AND (?='any' OR lower(gender)=lower(?)) "
                "ORDER BY (manual_rank IS NULL), manual_rank, favourites DESC, id",
                (mmdd, preferred.lower(), preferred),
            ).fetchall()

    def character_runs(self, character_id: int, role: str, today: str) -> list[sqlite3.Row]:
        """Visible sets, newest first. The first row is the default detail view."""
        if role not in {"admin", "member", "guest"}:
            raise ValueError("Unknown role")
        with self.connection() as conn:
            return conn.execute(
                """SELECT r.* FROM runs r WHERE character_id=? AND
                   (?='admin' OR (published=1 AND (?='member' OR (date_str=? AND EXISTS (
                        SELECT 1 FROM characters c WHERE c.id=r.character_id
                            AND c.birthday_mmdd=substr(?,6,5))))
                    AND EXISTS (SELECT 1 FROM panels p WHERE p.run_id=r.id
                        AND (visibility='public' OR (?='member' AND visibility='members'))
                        AND p.status IN ('generated','mock'))))
                   ORDER BY created_at DESC, id DESC""",
                (character_id, role, role, today, today, role),
            ).fetchall()

    def close(self) -> None:
        """Close idle connections after the service has joined its workers."""
        while True:
            try:
                self._idle.get_nowait().close()
            except Empty:
                return
