from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from anime_bday.auth import (
    create_user,
    has_role,
    hash_password,
    login,
    logout,
    main as auth_cli_main,
    session_cookie,
    session_user,
    verify_password,
)
from anime_bday.config import AppConfig, load_config
from anime_bday.db import (
    Database,
    compute_publication_revision,
    default_checkpoints,
    dump_checkpoints,
    load_checkpoints,
)
from anime_bday.models import CharacterInfo
from anime_bday.pipeline import parse_target_date
from anime_bday.presets import DEFAULT_STYLE, PRESETS, get_preset, list_presets
from anime_bday.sources.anilist import popular_characters
from anime_bday.sync_characters import main as sync_cli_main, sync_index


def _write_png(path: Path, color: tuple[int, int, int] = (240, 120, 160)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), color)
    img.save(path, format="PNG")
    img.close()
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


class FoundationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        env = patch.dict(os.environ, {"ADMIN_USER": "", "ADMIN_PASS": "", "WEB_COOKIE_SECURE": ""})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = AppConfig(root_dir=self.root)
        self.db = Database(self.cfg)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.now = datetime(2026, 12, 9, 0, 30, tzinfo=timezone(timedelta(hours=8)))

    # ------------------------------------------------------------------
    # 1. Schema Contract, Constraints & Connection Pool Hygiene
    # ------------------------------------------------------------------
    def test_schema_matches_contract_and_initialization_is_repeatable(self) -> None:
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
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name!='sqlite_sequence'"
            ).fetchall()
            self.assertEqual(len(tables), 9)

    def test_schema_check_constraints_enforce_publication_and_singleton_invariants(self) -> None:
        sync_index(
            self.db,
            [CharacterInfo("anilist", "10", "Frieren", gender="Female", birthday_month=12, birthday_day=9)],
        )
        stamp = self.now.isoformat()

        # Partial run cannot be marked published=1
        with self.assertRaises(sqlite3.IntegrityError), self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,status,published,created_at,updated_at)
                   VALUES('r-partial',1,'2026-12-09','12-09','auto','partial',1,?,?)""",
                (stamp, stamp),
            )

        # Manual completed run without publish_approved_at cannot be published=1
        with self.assertRaises(sqlite3.IntegrityError), self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,status,published,created_at,updated_at)
                   VALUES('r-manual-unapproved',1,'2026-12-09','12-09','manual','completed',1,?,?)""",
                (stamp, stamp),
            )

        # Manual completed run WITH publish_approved_at succeeds
        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,status,
                                    publish_approved_at,published,artifacts_dirty,created_at,updated_at)
                   VALUES('r-manual-ok',1,'2026-12-09','12-09','manual','completed',?,1,0,?,?)""",
                (stamp, stamp, stamp),
            )

        # Panel index outside 0..9 rejected
        with self.assertRaises(sqlite3.IntegrityError), self.db.connection() as conn:
            conn.execute(
                "INSERT INTO panels(run_id,panel_index,updated_at) VALUES('r-manual-ok',10,?)",
                (stamp,),
            )

        # Singleton scheduler_settings rejects id=2
        with self.assertRaises(sqlite3.IntegrityError), self.db.connection() as conn:
            conn.execute("INSERT INTO scheduler_settings(id,updated_at) VALUES(2,?)", (stamp,))

    def test_connection_pool_reuses_healthy_and_discards_failed_connections(self) -> None:
        with self.db.connection() as conn1:
            first_id = id(conn1)
            conn1.execute("SELECT 1")

        with self.db.connection() as conn2:
            self.assertEqual(id(conn2), first_id)

        with self.assertRaises(RuntimeError):
            with self.db.connection() as bad_conn:
                failed_id = id(bad_conn)
                bad_conn.execute(
                    "INSERT INTO email_subscribers(email,unsubscribe_token,created_at,updated_at) "
                    "VALUES('rollback@example.org','tok-rb','s','s')"
                )
                raise RuntimeError("boom")

        # Transaction was rolled back AND bad_conn was closed (not returned to pool)
        with self.assertRaises(sqlite3.ProgrammingError):
            bad_conn.execute("SELECT 1")
        with self.db.connection() as fresh_conn:
            self.assertNotEqual(id(fresh_conn), failed_id)
            cnt = fresh_conn.execute("SELECT COUNT(*) FROM email_subscribers").fetchone()[0]
            self.assertEqual(cnt, 0)

        # Connections exceeding pool capacity (maxsize=4) are closed cleanly on release
        held = []
        opened = []
        for _ in range(5):
            cm = self.db.connection()
            conn = cm.__enter__()
            held.append(cm)
            opened.append(conn)
        for cm in held:
            cm.__exit__(None, None, None)
        closed_count = 0
        for conn in opened:
            try:
                conn.execute("SELECT 1")
            except sqlite3.ProgrammingError:
                closed_count += 1
        self.assertEqual(closed_count, 1)

    def test_subscriber_unique_email_and_rollback(self) -> None:
        query = (
            "INSERT INTO email_subscribers(email,unsubscribe_token,created_at,updated_at) "
            "VALUES(?,?,'stamp','stamp')"
        )
        with self.db.connection() as conn:
            conn.execute(query, ("a@example.org", "first"))
        with self.assertRaises(sqlite3.IntegrityError), self.db.connection() as conn:
            conn.execute(query, ("b@example.org", "second"))
            conn.execute(query, ("A@example.org", "third"))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM email_subscribers").fetchone()[0], 1)

    # ------------------------------------------------------------------
    # 2. Checkpoints JSON & Publication Revision Contract
    # ------------------------------------------------------------------
    def test_checkpoints_helpers_validate_and_roundtrip(self) -> None:
        empty = load_checkpoints("{}")
        self.assertEqual(empty, default_checkpoints())
        self.assertEqual(empty["schema_version"], 1)
        self.assertIsNone(empty["pending_swap"])

        empty["cover"]["verified"] = True
        empty["cover"]["version"] = 2
        empty["cover"]["image_sha256"] = "0123456789abcdef"
        empty["panels"]["3"] = {
            "version": 1,
            "cover_version": 1,
            "input_fingerprint": "aaaa1111bbbb2222",
            "image_sha256": "fedcba9876543210",
            "thumb_sha256": "1111222233334444",
        }
        dumped = dump_checkpoints(empty)
        self.assertEqual(load_checkpoints(dumped), empty)

        for bad_raw in (
            "[]",
            '{"schema_version": 2}',
            '{"schema_version": 1, "unknown_key": {}}',
            '{"schema_version": 1, "cover": "not-a-dict"}',
        ):
            with self.assertRaises(ValueError):
                load_checkpoints(bad_raw)

    def test_compute_publication_revision_contract_determinism_and_sensitivity(self) -> None:
        cp = default_checkpoints()
        cp["cover"]["image_sha256"] = "cov0000000000001"
        cp["panels"]["1"] = {"version": 1, "cover_version": 1, "image_sha256": "pan0000000000001"}
        cp["panels"]["2"] = {"version": 1, "cover_version": 1, "image_sha256": "pan0000000000002"}

        base_run = {
            "id": "2026-12-09_alice_classic_cel_abc123",
            "style_preset": "classic_cel",
            "include_cover_in_grid": 0,
            "theme_summary_zh": "生日主题",
            "social_copy_zh": "祝爱丽丝生日快乐 #二次元",
            "checkpoints_json": dump_checkpoints(cp),
        }
        panel0 = {"panel_index": 0, "version": 1, "status": "generated", "scheduled_visibility": "public", "visibility": "hidden"}
        panel1 = {"panel_index": 1, "version": 1, "status": "generated", "scheduled_visibility": "public", "visibility": "hidden"}
        panel2 = {"panel_index": 2, "version": 1, "status": "generated", "scheduled_visibility": "members", "visibility": "hidden"}

        rev_a = compute_publication_revision(base_run, [panel2, panel0, panel1])
        rev_b = compute_publication_revision(base_run, [panel0, panel1, panel2])
        self.assertEqual(len(rev_a), 16)
        self.assertEqual(rev_a, rev_b)

        # Matches exact docs/02 §3.2 canonical JSON SHA-256 formula
        expected_obj = {
            "run_id": base_run["id"],
            "style_preset": "classic_cel",
            "include_cover_in_grid": 0,
            "theme_summary_zh": "生日主题",
            "social_copy_zh": "祝爱丽丝生日快乐 #二次元",
            "panels": [
                {"index": 0, "version": 1, "status": "generated", "scheduled_visibility": "public", "image_sha256": "cov0000000000001"},
                {"index": 1, "version": 1, "status": "generated", "scheduled_visibility": "public", "image_sha256": "pan0000000000001"},
                {"index": 2, "version": 1, "status": "generated", "scheduled_visibility": "members", "image_sha256": "pan0000000000002"},
            ],
        }
        expected_rev = hashlib.sha256(
            json.dumps(expected_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16]
        self.assertEqual(rev_a, expected_rev)

        # Runtime visibility alone does NOT change revision
        panel1_vis = {**panel1, "visibility": "public"}
        self.assertEqual(compute_publication_revision(base_run, [panel0, panel1_vis, panel2]), rev_a)

        # Changing any audited field MUST change revision
        self.assertNotEqual(compute_publication_revision({**base_run, "social_copy_zh": "新文案"}, [panel0, panel1, panel2]), rev_a)
        self.assertNotEqual(compute_publication_revision({**base_run, "include_cover_in_grid": 1}, [panel0, panel1, panel2]), rev_a)
        self.assertNotEqual(compute_publication_revision(base_run, [panel0, {**panel1, "scheduled_visibility": "hidden"}, panel2]), rev_a)
        self.assertNotEqual(compute_publication_revision(base_run, [panel0, {**panel1, "version": 2}, panel2]), rev_a)

        cp2 = load_checkpoints(base_run["checkpoints_json"])
        cp2["panels"]["1"]["image_sha256"] = "pan0000000000999"
        self.assertNotEqual(
            compute_publication_revision({**base_run, "checkpoints_json": dump_checkpoints(cp2)}, [panel0, panel1, panel2]),
            rev_a,
        )

    # ------------------------------------------------------------------
    # 3. Crash Recovery (Jobs, Runs & Published Single-Panel Redraw)
    # ------------------------------------------------------------------
    def test_run_visibility_and_recovery(self) -> None:
        sync_index(
            self.db,
            [CharacterInfo("anilist", "1", "Alice", gender="Female", birthday_month=12, birthday_day=9)],
        )
        with self.db.connection() as conn:
            for name, status, published, visibility, day in (
                ("prior", "completed", 1, "public", "2026-12-08"),
                ("today", "completed", 1, "public", "2026-12-09"),
                ("member", "completed", 1, "members", "2026-12-09"),
                ("active", "generating", 0, "hidden", "2026-12-09"),
                ("waiting", "awaiting_cover_confirm", 0, "hidden", "2026-12-09"),
            ):
                conn.execute(
                    """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,status,
                                        published,created_at,updated_at)
                       VALUES(?,1,?,'12-09','auto',?,?,?,?)""",
                    (name, day, status, published, day, day),
                )
                conn.execute(
                    "INSERT INTO panels(run_id,panel_index,visibility,status,updated_at) VALUES(?,1,?,'generated',?)",
                    (name, visibility, day),
                )
            for status in ("running", "queued"):
                conn.execute(
                    "INSERT INTO jobs(id,job_type,status,created_at) VALUES(?,'generate_full',?,?)",
                    (status, status, self.now.isoformat()),
                )

        self.db.recover_interrupted()
        with self.db.connection() as conn:
            self.assertEqual(
                dict(conn.execute("SELECT id,status FROM jobs")),
                {"queued": "queued", "running": "interrupted"},
            )
            statuses = dict(conn.execute("SELECT id,status FROM runs"))
            self.assertEqual(statuses["active"], "interrupted")
            self.assertEqual(statuses["waiting"], "awaiting_cover_confirm")

        def selected(role: str) -> list[str]:
            return [r["id"] for r in self.db.character_runs(1, role, "2026-12-09")]

        self.assertEqual(selected("guest"), ["today"])
        self.assertEqual(selected("member"), ["today", "member", "prior"])
        self.assertEqual(len(selected("admin")), 5)

        with self.assertRaises(ValueError):
            self.db.character_runs(1, "superuser", "2026-12-09")

        with self.db.connection() as conn:
            conn.execute("UPDATE characters SET birthday_day=8, birthday_mmdd='12-08'")
        self.assertEqual(selected("guest"), [])

    def test_recover_interrupted_reconciles_running_panels_on_published_redraw(self) -> None:
        sync_index(
            self.db,
            [CharacterInfo("anilist", "7", "Kurisu", gender="Female", birthday_month=7, birthday_day=25)],
        )
        run_id = "2026-07-25_kurisu_classic_cel_a1"
        run_dir = self.cfg.data_path / "runs" / run_id

        valid_digest = _write_png(run_dir / "panels" / "panel_01.png")
        corrupt_path = run_dir / "panels" / "panel_02.png"
        corrupt_path.parent.mkdir(parents=True, exist_ok=True)
        corrupt_path.write_bytes(b"not-a-valid-png")
        wrong_digest_path = run_dir / "panels" / "panel_03.png"
        _write_png(wrong_digest_path, (10, 20, 30))
        _write_png(self.cfg.data_path / "runs" / "outside.png")

        cp = default_checkpoints()
        cp["panels"]["1"] = {"version": 2, "cover_version": 1, "image_sha256": valid_digest}
        cp["panels"]["2"] = {"version": 1, "cover_version": 1, "image_sha256": ""}
        cp["panels"]["3"] = {"version": 1, "cover_version": 1, "image_sha256": "0000000000000000"}
        cp["pending_swap"] = {"panel_index": 5, "old_version": 1, "new_version": 2}
        _write_png(run_dir / "panels" / "panel_05.png")

        mock_run_id = "2026-07-25_kurisu_mock_b2"
        mock_digest = _write_png(self.cfg.data_path / "runs" / mock_run_id / "cover" / "cover.png")
        mock_cp = default_checkpoints()
        mock_cp["cover"]["version"] = 1
        mock_cp["cover"]["image_sha256"] = mock_digest

        stamp = self.now.isoformat()
        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,engine,status,
                                    published,checkpoints_json,created_at,updated_at)
                   VALUES(?,1,'2026-07-25','07-25','auto','codex','completed',1,?,?,?)""",
                (run_id, dump_checkpoints(cp), stamp, stamp),
            )
            # Panel 1: valid committed PNG + matching digest & version -> restored to 'generated'
            # Panel 2: corrupt PNG bytes -> 'failed'
            # Panel 3: digest mismatch -> 'failed'
            # Panel 4: path traversal attempt -> 'failed'
            # Panel 5: pending_swap with no committed digest -> 'failed'
            # Panel 6: empty image_path -> 'failed'
            for idx, img_rel, ver in (
                (1, "panels/panel_01.png", 2),
                (2, "panels/panel_02.png", 1),
                (3, "panels/panel_03.png", 1),
                (4, "../outside.png", 1),
                (5, "panels/panel_05.png", 1),
                (6, "", 1),
            ):
                conn.execute(
                    """INSERT INTO panels(run_id,panel_index,image_path,visibility,status,version,updated_at)
                       VALUES(?,?,?,'hidden','running',?,?)""",
                    (run_id, idx, img_rel, ver, stamp),
                )

            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,engine,status,
                                    published,checkpoints_json,created_at,updated_at)
                   VALUES(?,1,'2026-07-25','07-25','auto','codex-mock','completed',1,?,?,?)""",
                (mock_run_id, dump_checkpoints(mock_cp), stamp, stamp),
            )
            conn.execute(
                """INSERT INTO panels(run_id,panel_index,image_path,visibility,status,version,updated_at)
                   VALUES(?,0,'cover/cover.png','hidden','running',1,?)""",
                (mock_run_id, stamp),
            )

        self.db.recover_interrupted()

        with self.db.connection() as conn:
            # Published runs stay completed!
            self.assertEqual(conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0], "completed")
            panel_states = dict(
                conn.execute("SELECT panel_index, status FROM panels WHERE run_id=? ORDER BY panel_index", (run_id,))
            )
            self.assertEqual(
                panel_states,
                {1: "generated", 2: "failed", 3: "failed", 4: "failed", 5: "failed", 6: "failed"},
            )
            mock_status = conn.execute(
                "SELECT status FROM panels WHERE run_id=? AND panel_index=0", (mock_run_id,)
            ).fetchone()[0]
            self.assertEqual(mock_status, "mock")

    # ------------------------------------------------------------------
    # 4. Auth, Sessions, Throttle Touch & Admin CLI
    # ------------------------------------------------------------------
    def test_bootstrap_roles_cookies_expiry_revocation_and_touch_throttle(self) -> None:
        # Partial env config must fail fast
        with patch.dict(os.environ, {"ADMIN_USER": "only_user", "ADMIN_PASS": ""}):
            with self.assertRaises(ValueError):
                self.db.initialize()

        with patch.dict(os.environ, {"ADMIN_USER": "owner", "ADMIN_PASS": "first pass"}):
            self.db.initialize()
        # Second initialize must NOT overwrite existing admin
        with patch.dict(os.environ, {"ADMIN_USER": "owner", "ADMIN_PASS": "other pass"}):
            self.db.initialize()

        # Password hashing invariants
        with self.assertRaises(ValueError):
            hash_password("")
        encoded = hash_password("s3cr3t!")
        self.assertTrue(verify_password("s3cr3t!", encoded))
        self.assertFalse(verify_password("wrong", encoded))
        self.assertFalse(verify_password("s3cr3t!", "md5$1$2$3$a$b"))
        self.assertFalse(verify_password("s3cr3t!", "malformed"))

        with self.db.connection() as conn:
            self.assertIsNone(login(conn, "owner", "other pass", self.now, 1))
            # Leading/trailing whitespace normalized on login just like create_user
            token = login(conn, "  owner  ", "first pass", self.now, 1)
            self.assertIsNotNone(token)
            stored_token = conn.execute("SELECT token, last_seen_at FROM sessions").fetchone()
            self.assertNotEqual(stored_token["token"], token)
            initial_seen = stored_token["last_seen_at"]

            # touch=False does NOT write last_seen_at even after 10 minutes
            actor_ro = session_user(conn, token, self.now + timedelta(minutes=10), touch=False)
            self.assertEqual(actor_ro["username"], "owner")
            self.assertEqual(
                conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0],
                initial_seen,
            )

            # touch=True within 5 minutes does NOT write last_seen_at (prevents 1c2g write contention)
            actor_near = session_user(conn, token, self.now + timedelta(minutes=4, seconds=59))
            self.assertEqual(actor_near["role"], "admin")
            self.assertEqual(
                conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0],
                initial_seen,
            )

            # touch=True at >= 5 minutes DOES update last_seen_at (also across UTC timezone)
            after_five = (self.now + timedelta(minutes=5)).astimezone(timezone.utc)
            actor_touch = session_user(conn, token, after_five)
            self.assertEqual(actor_touch["username"], "owner")
            self.assertEqual(
                conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0],
                after_five.isoformat(),
            )

            # RBAC hierarchy
            self.assertTrue(has_role("admin", "member"))
            self.assertTrue(has_role("member", "guest"))
            self.assertFalse(has_role("member", "admin"))
            self.assertFalse(has_role("guest", "member"))
            self.assertFalse(has_role("unknown", "guest"))

            # Expired session: touch=False returns None without deleting; touch=True deletes
            expired_at = self.now + timedelta(days=1)
            self.assertIsNone(session_user(conn, token, expired_at, touch=False))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)
            self.assertIsNone(session_user(conn, token, expired_at, touch=True))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

            # Member creation, logout, and deactivation
            create_user(conn, "  friend  ", "next pass", "member", self.now.isoformat())
            second = login(conn, "friend", "next pass", self.now, 1)
            logout(conn, second)
            self.assertIsNone(session_user(conn, second, self.now))

            third = login(conn, "friend", "next pass", self.now, 1)
            conn.execute("UPDATE users SET is_active=0 WHERE username='friend'")
            self.assertIsNone(session_user(conn, third, self.now))

        # Cookie attributes for HTTPS (__Host-session) vs HTTP (bday_session)
        for secure, name in ((True, "__Host-session"), (False, "bday_session")):
            self.cfg.web.cookie_secure = secure
            cookie = SimpleCookie(session_cookie(self.cfg.web, token))[name]
            self.assertEqual(bool(cookie["secure"]), secure)
            self.assertEqual(cookie["path"], "/")
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Lax")
            self.assertEqual(SimpleCookie(session_cookie(self.cfg.web))[name]["max-age"], "0")

    def test_admin_cli_create_user(self) -> None:
        cfg_file = self.root / "config.yaml"
        cfg_file.write_text(f"pipeline:\n  data_dir: '{(self.root / 'data').as_posix()}'\n", encoding="utf-8")

        with patch("getpass.getpass", side_effect=["pw123", "pw123"]):
            rc = auth_cli_main(["--config", str(cfg_file), "create-user", "alice", "--role", "member"])
        self.assertEqual(rc, 0)

        # Duplicate username exits with non-zero
        with patch("getpass.getpass", side_effect=["pw123", "pw123"]):
            with self.assertRaises(SystemExit) as ctx:
                auth_cli_main(["--config", str(cfg_file), "create-user", "alice", "--role", "member"])
            self.assertEqual(ctx.exception.code, 1)

        # Password mismatch exits with parser error (code 2)
        with patch("getpass.getpass", side_effect=["pw123", "other"]):
            with self.assertRaises(SystemExit) as ctx:
                auth_cli_main(["--config", str(cfg_file), "create-user", "bob"])
            self.assertEqual(ctx.exception.code, 2)

    # ------------------------------------------------------------------
    # 5. Config Validation, Timezone & Presets
    # ------------------------------------------------------------------
    def test_timezone_presets_and_config_validation(self) -> None:
        with patch("anime_bday.config.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: self.now.astimezone(tz)
            self.assertEqual(parse_target_date("today", "UTC")[0].day, 8)
            self.assertEqual(parse_target_date("today", "Asia/Shanghai")[0].day, 9)

        with patch.dict(os.environ, {"WEB_COOKIE_SECURE": "true"}):
            self.assertEqual(load_config().web.cookie_name, "__Host-session")
        with patch.dict(os.environ, {"WEB_COOKIE_SECURE": "maybe"}):
            with self.assertRaises(ValueError):
                load_config()

        # Invalid config bounds must raise ValueError immediately at load_config()
        invalid_yamls = [
            "codex:\n  strategy: single_session\n",
            "codex:\n  image_mode: invalid\n",
            "codex:\n  batch_size: 0\n",
            "codex:\n  max_concurrency: true\n",
            "web:\n  session_days: 0\n",
            "scheduler:\n  lead_days: 15\n",
            "scheduler:\n  top_z: 0\n",
            "scheduler:\n  run_time: '24:00'\n",
            "scheduler:\n  notify_time: '8:00'\n",
            "scheduler:\n  default_style_preset: nonexistent\n",
            "scheduler:\n  timezone: Mars/Olympus\n",
        ]
        for idx, content in enumerate(invalid_yamls):
            bad_cfg = self.root / f"bad_{idx}.yaml"
            bad_cfg.write_text(content, encoding="utf-8")
            with self.subTest(bad_yaml=content.strip()):
                with self.assertRaises(ValueError):
                    load_config(bad_cfg)

        # Presets contract
        self.assertEqual(len(PRESETS), 6)
        self.assertEqual(get_preset().id, DEFAULT_STYLE)
        for style in PRESETS.values():
            applied = style.apply("Draw a birthday cake   ")
            self.assertTrue(applied.startswith("Draw a birthday cake\n"))
            self.assertIn(style.prompt_en, applied)
        with self.assertRaises(ValueError):
            get_preset("missing")

        api_presets = list_presets()
        self.assertEqual(len(api_presets), 6)
        self.assertEqual(sum(1 for p in api_presets if p["is_default"]), 1)
        for item in api_presets:
            self.assertEqual(set(item.keys()), {"id", "name_zh", "summary_zh", "is_default"})

    # ------------------------------------------------------------------
    # 6. Calendar Ordering, Incremental Sync & AniList Rate-Limit Retry
    # ------------------------------------------------------------------
    def test_calendar_order_and_incremental_sync(self) -> None:
        def candidate(i: int, gender: str = "Female", day: int = 29, fav: int | None = None) -> CharacterInfo:
            return CharacterInfo(
                "anilist",
                str(i),
                f"Person {i}",
                birthday_month=2,
                birthday_day=day,
                favourites=i if fav is None else fav,
                gender=gender,
            )

        rows = [candidate(1), candidate(2), candidate(3), candidate(4, "Male"), candidate(5, day=30)]
        res = sync_index(self.db, rows)
        self.assertEqual(res, {"scanned": 5, "matched": 3, "covered_days": 1, "total_days": 366})

        with self.db.connection() as conn:
            conn.execute("UPDATE characters SET manual_rank=1, name_zh='本地译名' WHERE anilist_id=1")

        # Re-sync updates favourites while preserving manual_rank and localized name_zh
        updated_rows = [candidate(1, fav=50), candidate(2, fav=99), candidate(3, fav=80)]
        sync_index(self.db, updated_rows)

        calendar = self.db.birthdays("02-29")
        self.assertEqual([row["anilist_id"] for row in calendar], [1, 2, 3])
        self.assertEqual(calendar[0]["name_zh"], "本地译名")
        self.assertEqual(calendar[0]["favourites"], 50)
        self.assertEqual(self.db.birthdays("02-28"), [])

    def test_anilist_popular_characters_retries_429_and_5xx(self) -> None:
        def _http_err(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
            hdrs = {"Retry-After": retry_after} if retry_after is not None else {}
            return urllib.error.HTTPError(
                "https://graphql.anilist.co", code, "err", hdrs, io.BytesIO(b"")
            )

        def _page_resp(char_id: int, has_next: bool) -> dict:
            return {
                "Page": {
                    "pageInfo": {"hasNextPage": has_next},
                    "characters": [
                        {
                            "id": char_id,
                            "name": {"full": f"Heroine {char_id}", "native": "", "alternative": []},
                            "gender": "Female",
                            "favourites": 100,
                            "dateOfBirth": {"month": 4, "day": 7},
                            "image": {},
                            "media": {"nodes": []},
                        }
                    ],
                }
            }

        future_http_date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=3), usegmt=True)
        sleeps: list[float] = []

        # Retry 429 (numeric), 429 (HTTP-date), and 503 before succeeding on page 1
        side_effects = [
            _http_err(429, "2"),
            _http_err(429, future_http_date),
            _http_err(503),
            _page_resp(101, has_next=False),
        ]
        with patch("anime_bday.sources.anilist._post_graphql", side_effect=side_effects), patch(
            "anime_bday.sources.anilist.time.sleep", side_effect=sleeps.append
        ):
            chars = list(popular_characters(50))

        self.assertEqual([c.character_id for c in chars], ["101"])
        self.assertEqual(len(sleeps), 3)
        self.assertEqual(sleeps[0], 2)
        self.assertGreaterEqual(sleeps[1], 0)
        self.assertLessEqual(sleeps[1], 10)
        self.assertEqual(sleeps[2], 4)  # 2 ** attempt (attempt=2)

        # Excessive Retry-After (>300s) aborts without sleeping
        with patch("anime_bday.sources.anilist._post_graphql", side_effect=_http_err(429, "600")), patch(
            "anime_bday.sources.anilist.time.sleep"
        ) as mock_sleep:
            with self.assertRaises(urllib.error.HTTPError):
                list(popular_characters(50))
            mock_sleep.assert_not_called()

        # Non-retryable 400 fails immediately without sleeping
        with patch("anime_bday.sources.anilist._post_graphql", side_effect=_http_err(400)), patch(
            "anime_bday.sources.anilist.time.sleep"
        ) as mock_sleep:
            with self.assertRaises(urllib.error.HTTPError):
                list(popular_characters(50))
            mock_sleep.assert_not_called()

    def test_sync_cli_mock_isolates_database(self) -> None:
        cfg_file = self.root / "sync.yaml"
        cfg_file.write_text(f"pipeline:\n  data_dir: '{(self.root / 'data').as_posix()}'\n", encoding="utf-8")
        with patch("builtins.print") as mock_print:
            rc = sync_cli_main(["--config", str(cfg_file), "--mock", "--limit", "2"])
        self.assertEqual(rc, 0)
        payload = json.loads(mock_print.call_args[0][0])
        self.assertEqual(payload["scanned"], 2)
        self.assertTrue((self.root / "data" / "_mock" / "anime_bday.db").exists())


if __name__ == "__main__":
    unittest.main()
