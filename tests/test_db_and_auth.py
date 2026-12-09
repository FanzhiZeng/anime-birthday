import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import patch

from anime_bday.auth import create_user, has_role, login, logout, session_cookie, session_user
from anime_bday.config import AppConfig, load_config
from anime_bday.db import Database
from anime_bday.models import CharacterInfo
from anime_bday.pipeline import parse_target_date
from anime_bday.presets import PRESETS, get_preset
from anime_bday.sync_characters import sync_index


class FoundationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"ADMIN_USER": "", "ADMIN_PASS": ""})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = AppConfig(root_dir=Path(temp.name))
        self.db = Database(self.cfg)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.now = datetime(2026, 12, 9, 0, 30, tzinfo=timezone(timedelta(hours=8)))

    def test_schema_matches_contract_and_initialization_is_repeatable(self):
        docs = Path(__file__).resolve().parents[1] / "docs/02_database_and_storage_spec.md"
        ddl = docs.read_text(encoding="utf-8").split(chr(96) * 3 + "sql\n-- 1. ", 1)[1]
        expected = "-- 1. " + ddl.split(chr(96) * 3, 1)[0].strip()
        sql = Path(__file__).resolve().parents[1] / "anime_bday/schema.sql"
        self.assertEqual(sql.read_text(encoding="utf-8").strip(), expected)
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            conn.execute("UPDATE scheduler_settings SET top_z=3")
        self.db.initialize()
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT top_z FROM scheduler_settings").fetchone()[0], 3)
            tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='sqlite_sequence'")
            self.assertEqual(len(tables.fetchall()), 9)

    def test_calendar_order_and_incremental_sync(self):
        def candidate(i, gender="Female", day=29):
            return CharacterInfo("anilist", str(i), f"Person {i}", birthday_month=2,
                                 birthday_day=day, favourites=i, gender=gender)
        rows = [candidate(1), candidate(2), candidate(3), candidate(4, "Male"), candidate(5, day=30)]
        self.assertEqual(sync_index(self.db, rows)["matched"], 3)
        with self.db.connection() as conn:
            conn.execute("UPDATE characters SET manual_rank=1, name_zh='本地译名' WHERE anilist_id=1")
        sync_index(self.db, rows)
        calendar = self.db.birthdays("02-29")
        self.assertEqual([row["anilist_id"] for row in calendar], [1, 3, 2])
        self.assertEqual(calendar[0]["name_zh"], "本地译名")
        self.assertEqual(self.db.birthdays("02-28"), [])

    def test_subscriber_unique_email_and_rollback(self):
        query = ("INSERT INTO email_subscribers(email,unsubscribe_token,created_at,updated_at) "
                 "VALUES(?,?,'stamp','stamp')")
        with self.db.connection() as conn:
            conn.execute(query, ("a@example.org", "first"))
        with self.assertRaises(sqlite3.IntegrityError), self.db.connection() as conn:
            conn.execute(query, ("b@example.org", "second"))
            conn.execute(query, ("A@example.org", "third"))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM email_subscribers").fetchone()[0], 1)

    def test_bootstrap_roles_cookies_expiry_revocation(self):
        with patch.dict(os.environ, {"ADMIN_USER": "owner", "ADMIN_PASS": "first pass"}):
            self.db.initialize()
        with patch.dict(os.environ, {"ADMIN_USER": "owner", "ADMIN_PASS": "other pass"}):
            self.db.initialize()
        with self.db.connection() as conn:
            self.assertIsNone(login(conn, "owner", "other pass", self.now, 1))
            token = login(conn, "owner", "first pass", self.now, 1)
            self.assertIsNotNone(token)
            self.assertNotEqual(conn.execute("SELECT token FROM sessions").fetchone()[0], token)
            actor = session_user(conn, token, self.now.astimezone(timezone.utc))
            self.assertTrue(has_role(actor["role"], "member"))
            self.assertFalse(has_role("member", "admin"))
            self.assertFalse(has_role("guest", "member"))
            self.assertIsNone(session_user(conn, token, self.now + timedelta(days=1)))
            create_user(conn, "friend", "next pass", "member", self.now.isoformat())
            second = login(conn, "friend", "next pass", self.now, 1)
            logout(conn, second)
            self.assertIsNone(session_user(conn, second, self.now))
            third = login(conn, "friend", "next pass", self.now, 1)
            conn.execute("UPDATE users SET is_active=0 WHERE username='friend'")
            self.assertIsNone(session_user(conn, third, self.now))
        for secure, name in ((True, "__Host-session"), (False, "bday_session")):
            self.cfg.web.cookie_secure = secure
            cookie = SimpleCookie(session_cookie(self.cfg.web, token))[name]
            self.assertEqual(bool(cookie["secure"]), secure)
            self.assertEqual(cookie["path"], "/")
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Lax")
            self.assertEqual(SimpleCookie(session_cookie(self.cfg.web))[name]["max-age"], "0")

    def test_run_visibility_and_recovery(self):
        sync_index(self.db, [CharacterInfo("anilist", "1", "Alice", gender="Female",
                                          birthday_month=12, birthday_day=9)])
        with self.db.connection() as conn:
            for name, status, published, visibility, day in (
                ("prior", "completed", 1, "public", "2026-12-08"),
                ("today", "completed", 1, "public", "2026-12-09"),
                ("member", "completed", 1, "members", "2026-12-09"),
                ("active", "generating", 0, "hidden", "2026-12-09"),
                ("waiting", "awaiting_cover_confirm", 0, "hidden", "2026-12-09"),
            ):
                conn.execute("""INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,status,
                             published,created_at,updated_at) VALUES(?,1,?,'12-09','auto',?,?,?,?)""",
                             (name, day, status, published, day, day))
                conn.execute("""INSERT INTO panels(run_id,panel_index,visibility,status,updated_at)
                             VALUES(?,1,?,'generated',?)""", (name, visibility, day))
            for status in ("running", "queued"):
                conn.execute("INSERT INTO jobs(id,job_type,status,created_at) VALUES(?,'generate_full',?,?)",
                             (status, status, self.now.isoformat()))
        self.db.recover_interrupted()
        with self.db.connection() as conn:
            self.assertEqual(dict(conn.execute("SELECT id,status FROM jobs")),
                             {"queued": "queued", "running": "interrupted"})
            statuses = dict(conn.execute("SELECT id,status FROM runs"))
            self.assertEqual(statuses["active"], "interrupted")
            self.assertEqual(statuses["waiting"], "awaiting_cover_confirm")
        def selected(role):
            return [r["id"] for r in self.db.character_runs(1, role, "2026-12-09")]
        self.assertEqual(selected("guest"), ["today"])
        self.assertEqual(selected("member"), ["today", "member", "prior"])
        self.assertEqual(len(selected("admin")), 5)
        with self.db.connection() as conn:
            conn.execute("UPDATE characters SET birthday_day=8, birthday_mmdd='12-08'")
        self.assertEqual(selected("guest"), [])

    def test_timezone_and_presets(self):
        with patch("anime_bday.config.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: self.now.astimezone(tz)
            self.assertEqual(parse_target_date("today", "UTC")[0].day, 8)
            self.assertEqual(parse_target_date("today", "Asia/Shanghai")[0].day, 9)
        with patch.dict(os.environ, {"WEB_COOKIE_SECURE": "true"}):
            self.assertEqual(load_config().web.cookie_name, "__Host-session")
        self.assertEqual(len(PRESETS), 6)
        self.assertEqual(get_preset().id, "classic_cel")
        for style in PRESETS.values():
            self.assertIn(style.summary_zh, style.apply("birthday"))
        with self.assertRaises(ValueError):
            get_preset("missing")
