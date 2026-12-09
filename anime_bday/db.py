"""SQLite storage shared by the CLI, web service and background workers."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from queue import Empty, Full, LifoQueue

from anime_bday.config import AppConfig, now_tz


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
        finally:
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
            conn.execute(
                "UPDATE jobs SET status='interrupted', error=?, finished_at=? WHERE status='running'",
                (reason, timestamp),
            )
            conn.execute(
                "UPDATE runs SET status='interrupted', error=?, updated_at=? "
                "WHERE status IN ('planning','generating','composing')", (reason, timestamp),
            )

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
