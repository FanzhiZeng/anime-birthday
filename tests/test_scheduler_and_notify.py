"""Independent TDD unit tests for Milestone 2-B:
- anime_bday.scheduler (single-worker persistent queue, startup reconcile + decoupled dirty artifact rebuild,
  advance generation x days / y time / top-z female, 00:00 auto-publish & manual approval gate, daily notify tick)
- anime_bday.notifier (Webhook Feishu/WeChat/DingTalk/Telegram + SMTP HTML email with CID thumb & unsubscribe token)

Expected M2-B public callables (see docs/04_roadmap_and_collaboration.md §M2 接口契约):
- scheduler.SchedulerService(db, *, stage_a_fn=None, stage_b_fn=None, redraw_fn=None, sync_fn=None,
                             rebuilder=None, notifier_fn=None, clock_fn=None)
    - .startup_reconcile() -> dict
    - .enqueue_job(job_type, *, run_id=None, character_id=None, request_id=None, payload=None, created_by=None) -> str
    - .run_next_job() -> bool  (and background worker thread via .start() / .stop())
    - .tick_advance_generation(now: datetime, *, dry_run: bool = False) -> dict
    - .tick_publish_due(now: datetime) -> dict
    - .try_publish_run(run_id: str, *, now: datetime, skip_schedule: bool = False) -> dict
    - .tick_notifications(now: datetime) -> dict
- notifier.send_daily_notifications(db, *, target_date: str, site_url: str = "", smtp_factory=None, http_post=None) -> dict
- notifier.send_test_notification(db, *, channel: str = "all", to_email: str = "", smtp_factory=None, http_post=None) -> dict
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from anime_bday.auth import create_user
from anime_bday.config import AppConfig
from anime_bday.db import Database, default_checkpoints, dump_checkpoints
from anime_bday.models import CharacterInfo
from anime_bday.sync_characters import sync_index

SHANGHAI = timezone(timedelta(hours=8))


def _write_png(path: Path, color: tuple[int, int, int] = (255, 160, 190)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (128, 128), color)
    img.save(path, format="PNG")
    img.close()
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _write_webp(path: Path, color: tuple[int, int, int] = (255, 160, 190)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (128, 128), color)
    img.save(path, format="WEBP")
    img.close()


class M2SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        env = patch.dict(os.environ, {"ADMIN_USER": "", "ADMIN_PASS": ""})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = AppConfig(root_dir=self.root)
        self.db = Database(self.cfg)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.now = datetime(2026, 4, 6, 3, 5, tzinfo=SHANGHAI)

        sync_index(
            self.db,
            [
                CharacterInfo("anilist", "101", "Char A", name_zh="角色甲", series_zh="作品A", birthday_month=4, birthday_day=7, gender="Female", favourites=100),
                CharacterInfo("anilist", "102", "Char B", name_zh="角色乙", series_zh="作品B", birthday_month=4, birthday_day=7, gender="Female", favourites=500),
                CharacterInfo("anilist", "103", "Char C", name_zh="角色丙", series_zh="作品C", birthday_month=4, birthday_day=7, gender="Female", favourites=300),
                CharacterInfo("anilist", "104", "Male Top", name_zh="男主", series_zh="作品D", birthday_month=4, birthday_day=7, gender="Male", favourites=9999),
            ],
        )
        with self.db.connection() as conn:
            self.admin_id = create_user(conn, "admin", "pw123", "admin", self.now.isoformat())

    def _seed_run_with_panels(
        self,
        run_id: str,
        *,
        character_id: int = 1,
        date_str: str = "2026-04-07",
        mode: str = "auto",
        status: str = "completed",
        publish_at: str | None = "2026-04-07T00:00:00+08:00",
        publish_approved_at: str | None = None,
        published: int = 0,
        ok_panels: int = 9,
        artifacts_dirty: int = 0,
    ) -> None:
        run_dir = self.cfg.data_path / "runs" / run_id
        cp = default_checkpoints()
        stamp = self.now.isoformat()
        cov_d = _write_png(run_dir / "cover/cover.png")
        _write_webp(run_dir / "thumbs/cover.webp")
        cp["cover"].update(verified=True, version=1, image_sha256=cov_d, confirmed_version=1)

        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,cover_confirmed,publish_at,publish_approved_by,publish_approved_at,
                                    published,artifacts_dirty,social_copy_zh,checkpoints_json,created_at,updated_at)
                   VALUES(?,?,?,'04-07','classic_cel',?,'codex-mock',?,1,?,?,?, ?,?,'生日快乐！ #生贺',?,?,?)""",
                (
                    run_id,
                    character_id,
                    date_str,
                    mode,
                    status,
                    publish_at,
                    self.admin_id if publish_approved_at else None,
                    publish_approved_at,
                    published,
                    artifacts_dirty,
                    dump_checkpoints(cp),
                    stamp,
                    stamp,
                ),
            )
            conn.execute(
                """INSERT INTO panels(run_id,panel_index,time_label,image_path,thumb_path,
                                      visibility,scheduled_visibility,status,version,updated_at)
                   VALUES(?,0,'COVER','cover/cover.png','thumbs/cover.webp','hidden','public','generated',1,?)""",
                (run_id, stamp),
            )
            for i in range(1, 10):
                st = "generated" if i <= ok_panels else "failed"
                img_rel = f"panels/panel_{i:02d}.png" if st == "generated" else ""
                th_rel = f"thumbs/panel_{i:02d}.webp" if st == "generated" else ""
                if st == "generated":
                    d = _write_png(run_dir / img_rel)
                    _write_webp(run_dir / th_rel)
                    cp["panels"][str(i)] = {"version": 1, "cover_version": 1, "image_sha256": d}
                conn.execute(
                    """INSERT INTO panels(run_id,panel_index,time_label,image_path,thumb_path,
                                          visibility,scheduled_visibility,status,version,updated_at)
                       VALUES(?,?,?, ?,?, 'hidden','public',?,1,?)""",
                    (run_id, i, f"{7+i:02d}:30", img_rel, th_rel, st, stamp),
                )
            conn.execute("UPDATE runs SET checkpoints_json=? WHERE id=?", (dump_checkpoints(cp), run_id))

    def test_single_worker_queue_enforces_job_concurrency_1(self) -> None:
        from anime_bday.scheduler import SchedulerService

        active = 0
        max_active = 0
        lock = threading.Lock()
        done_evt = threading.Event()
        executed: list[str] = []

        def slow_stage_a(db, run_id, **kwargs):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.08)
            with lock:
                executed.append(run_id)
                active -= 1
                if len(executed) == 2:
                    done_evt.set()

        self._seed_run_with_panels("run-q1", status="queued", ok_panels=0)
        self._seed_run_with_panels("run-q2", status="queued", ok_panels=0)

        svc = SchedulerService(self.db, stage_a_fn=slow_stage_a)
        svc.start()
        self.addCleanup(svc.stop)

        j1 = svc.enqueue_job("generate_stage_a", run_id="run-q1", character_id=1)
        j2 = svc.enqueue_job("generate_stage_a", run_id="run-q2", character_id=2)
        self.assertTrue(done_evt.wait(timeout=5.0), "Queued jobs did not finish callback execution in time")
        self.assertEqual(max_active, 1, "job_concurrency MUST strictly be 1")
        self.assertEqual(executed, ["run-q1", "run-q2"])

        deadline = time.monotonic() + 5.0
        last_rows: dict[str, tuple[str, str]] = {}
        while time.monotonic() < deadline:
            with self.db.connection() as conn:
                rows = conn.execute(
                    "SELECT id, status, error FROM jobs WHERE id IN (?,?)", (j1, j2)
                ).fetchall()
            last_rows = {r["id"]: (r["status"], r["error"]) for r in rows}
            for jid, (st, err) in last_rows.items():
                if st in ("failed", "interrupted", "cancelled"):
                    self.fail(f"Job {jid} ended in terminal non-completed state {st!r}: {err}")
            if last_rows.get(j1, ("", ""))[0] == "completed" and last_rows.get(j2, ("", ""))[0] == "completed":
                break
            time.sleep(0.02)
        else:
            self.fail(f"Timed out waiting for jobs to commit completed status; last observed: {last_rows}")

        self.assertEqual({jid: st for jid, (st, _) in last_rows.items()}, {j1: "completed", j2: "completed"})

    def test_startup_reconcile_recovers_interrupted_and_rebuilds_dirty_artifacts_independently(self) -> None:
        from anime_bday.scheduler import SchedulerService

        self._seed_run_with_panels(
            "run-dirty",
            published=1,
            publish_at=None,
            artifacts_dirty=1,
            status="completed",
        )
        rebuilt: list[str] = []
        fake_rebuilder = MagicMock()
        fake_rebuilder.rebuild_run.side_effect = lambda rid: rebuilt.append(rid)

        svc = SchedulerService(self.db, rebuilder=fake_rebuilder)
        svc.startup_reconcile()

        self.assertEqual(rebuilt, ["run-dirty"])

    def test_advance_generation_respects_lead_days_run_time_manual_rank_top_z_and_dedup(self) -> None:
        from anime_bday.scheduler import SchedulerService

        # Set manual_rank=1 on Char A (anilist 101, fav=100) so order is [101, 102, 103]
        with self.db.connection() as conn:
            conn.execute("UPDATE characters SET manual_rank=1 WHERE anilist_id=101")
            conn.execute(
                "UPDATE scheduler_settings SET enabled=1, lead_days=1, run_time='03:00', top_z=2 WHERE id=1"
            )

        svc = SchedulerService(self.db)

        # Before 03:00 -> no-op
        res_early = svc.tick_advance_generation(datetime(2026, 4, 6, 2, 59, tzinfo=SHANGHAI))
        self.assertEqual(res_early["enqueued"], 0)

        # At 03:05 on 2026-04-06 -> target_date is 2026-04-07, picks top_z=2 female chars [101, 102]
        res = svc.tick_advance_generation(datetime(2026, 4, 6, 3, 5, tzinfo=SHANGHAI))
        self.assertEqual(res["enqueued"], 2)
        self.assertEqual(res["target_date"], "2026-04-07")

        with self.db.connection() as conn:
            runs = conn.execute(
                """SELECT r.*, c.anilist_id FROM runs r JOIN characters c ON c.id=r.character_id
                   WHERE r.date_str='2026-04-07' ORDER BY r.created_at, r.id"""
            ).fetchall()
            self.assertEqual([r["anilist_id"] for r in runs], [101, 102])
            for r in runs:
                self.assertEqual(r["mode"], "auto")
                self.assertEqual(r["published"], 0)
                self.assertEqual(r["publish_at"], "2026-04-07T00:00:00+08:00")

        # Repeated tick same day ->防重入 (last_triggered_target_date == '2026-04-07') -> 0 enqueued
        res_dup = svc.tick_advance_generation(datetime(2026, 4, 6, 3, 10, tzinfo=SHANGHAI))
        self.assertEqual(res_dup["enqueued"], 0)

    def test_midnight_auto_publish_preserves_admin_hidden_panel_and_blocks_partial_runs(self) -> None:
        """Contract docs/04 M2-B:
        - Auto run completed 1 day early stays hidden until 00:00; admin hiding panel 3 keeps panel 3 hidden at 00:00.
        - Auto run with 7/9 (partial) stays draft at 00:00; once completed, publishes.
        """
        from anime_bday.scheduler import SchedulerService

        rebuilt: list[str] = []
        fake_rebuilder = MagicMock()
        fake_rebuilder.rebuild_run.side_effect = lambda rid: rebuilt.append(rid)

        self._seed_run_with_panels("run-auto-ready", character_id=1, status="completed", ok_panels=9)
        self._seed_run_with_panels("run-auto-partial", character_id=2, status="partial", ok_panels=7)

        # Admin marks panel 3 to remain hidden even after 00:00
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE panels SET scheduled_visibility='hidden' WHERE run_id='run-auto-ready' AND panel_index=3"
            )

        svc = SchedulerService(self.db, rebuilder=fake_rebuilder)

        # 23:59 before birthday -> neither publishes
        svc.tick_publish_due(datetime(2026, 4, 6, 23, 59, tzinfo=SHANGHAI))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-auto-ready'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-auto-partial'").fetchone()[0], 0)

        # 00:00 birthday -> run-auto-ready publishes with panel 3 hidden; partial stays draft!
        svc.tick_publish_due(datetime(2026, 4, 7, 0, 0, tzinfo=SHANGHAI))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-auto-ready'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-auto-partial'").fetchone()[0], 0)
            vis_map = dict(
                conn.execute("SELECT panel_index, visibility FROM panels WHERE run_id='run-auto-ready' AND panel_index>=1")
            )
        self.assertEqual(vis_map[3], "hidden")
        self.assertEqual(sum(1 for v in vis_map.values() if v == "public"), 8)
        self.assertIn("run-auto-ready", rebuilt)

        # Partial run finishes remaining 2 panels -> now eligible and publishes immediately since past 00:00
        with self.db.connection() as conn:
            conn.execute("UPDATE panels SET status='generated' WHERE run_id='run-auto-partial'")
            conn.execute("UPDATE runs SET status='completed' WHERE id='run-auto-partial'")
        svc.tick_publish_due(datetime(2026, 4, 7, 0, 15, tzinfo=SHANGHAI))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-auto-partial'").fetchone()[0], 1)

    def test_manual_run_publication_approval_before_and_after_midnight_and_publish_now_conflict(self) -> None:
        from anime_bday.scheduler import SchedulerService

        fake_rebuilder = MagicMock()
        svc = SchedulerService(self.db, rebuilder=fake_rebuilder)

        # Manual completed run without approval: stays draft even after 00:00, and publish_now must reject!
        self._seed_run_with_panels(
            "run-man-unapproved",
            mode="manual",
            status="completed",
            publish_at="2026-04-07T00:00:00+08:00",
            publish_approved_at=None,
        )
        svc.tick_publish_due(datetime(2026, 4, 7, 0, 10, tzinfo=SHANGHAI))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-man-unapproved'").fetchone()[0], 0)
        with self.assertRaises((ValueError, RuntimeError)):
            svc.try_publish_run("run-man-unapproved", now=datetime(2026, 4, 7, 0, 10, tzinfo=SHANGHAI), skip_schedule=True)

        # Manual run approved BEFORE 00:00 -> waits until 00:00, then publishes
        self._seed_run_with_panels(
            "run-man-early",
            mode="manual",
            status="completed",
            publish_at="2026-04-07T00:00:00+08:00",
            publish_approved_at="2026-04-06T20:00:00+08:00",
        )
        svc.try_publish_run("run-man-early", now=datetime(2026, 4, 6, 20, 0, tzinfo=SHANGHAI))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-man-early'").fetchone()[0], 0)
        svc.tick_publish_due(datetime(2026, 4, 7, 0, 0, tzinfo=SHANGHAI))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-man-early'").fetchone()[0], 1)

        # Manual run approved AFTER 00:00 -> publishes immediately
        self._seed_run_with_panels(
            "run-man-late",
            mode="manual",
            status="completed",
            publish_at="2026-04-07T00:00:00+08:00",
            publish_approved_at="2026-04-07T09:00:00+08:00",
        )
        svc.try_publish_run("run-man-late", now=datetime(2026, 4, 7, 9, 0, tzinfo=SHANGHAI))
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT published FROM runs WHERE id='run-man-late'").fetchone()[0], 1)

        # Repeated publish_now on already-published run is idempotent (no error)
        res_repeat = svc.try_publish_run("run-man-late", now=datetime(2026, 4, 7, 9, 5, tzinfo=SHANGHAI), skip_schedule=True)
        self.assertTrue(res_repeat["published"])

    def test_daily_notification_tick_fires_once_at_notify_time(self) -> None:
        from anime_bday.scheduler import SchedulerService

        sent_dates: list[str] = []
        svc = SchedulerService(
            self.db,
            notifier_fn=lambda db, target_date, **kwargs: (sent_dates.append(target_date), {"emails_sent": 1})[1],
        )
        self._seed_run_with_panels("run-pub-today", date_str="2026-04-07", published=1, publish_at=None)
        with self.db.connection() as conn:
            conn.execute("UPDATE panels SET visibility='public' WHERE run_id='run-pub-today'")

        # Before 08:00 -> no-op
        svc.tick_notifications(datetime(2026, 4, 7, 7, 59, tzinfo=SHANGHAI))
        self.assertEqual(sent_dates, [])

        # At 08:00 -> fires once
        svc.tick_notifications(datetime(2026, 4, 7, 8, 0, tzinfo=SHANGHAI))
        self.assertEqual(sent_dates, ["2026-04-07"])

        # Subsequent tick same day -> deduplicated
        svc.tick_notifications(datetime(2026, 4, 7, 8, 5, tzinfo=SHANGHAI))
        self.assertEqual(sent_dates, ["2026-04-07"])

    def test_daily_notification_still_fires_when_auto_advance_generation_is_paused(self) -> None:
        from anime_bday.scheduler import SchedulerService

        sent_dates: list[str] = []
        svc = SchedulerService(
            self.db,
            notifier_fn=lambda db, target_date, **kwargs: (sent_dates.append(target_date), {"emails_sent": 1})[1],
        )
        self._seed_run_with_panels("run-pub-paused", date_str="2026-04-07", published=1, publish_at=None)
        with self.db.connection() as conn:
            conn.execute("UPDATE panels SET visibility='public' WHERE run_id='run-pub-paused'")
            conn.execute("UPDATE scheduler_settings SET enabled=0 WHERE id=1")

        # Advance generation is paused (enabled=0), so tick_advance_generation is a no-op
        adv = svc.tick_advance_generation(datetime(2026, 4, 6, 3, 5, tzinfo=SHANGHAI))
        self.assertEqual(adv["enqueued"], 0)

        # Today's published public run STILL gets notified on schedule
        svc.tick_notifications(datetime(2026, 4, 7, 8, 0, tzinfo=SHANGHAI))
        self.assertEqual(sent_dates, ["2026-04-07"])

    def test_linked_generation_request_reverts_to_approved_on_job_failure_and_restart(self) -> None:
        from anime_bday.scheduler import SchedulerService

        stamp = self.now.isoformat()
        self._seed_run_with_panels("run-req-fail", status="completed", published=1, publish_at=None)
        with self.db.connection() as conn:
            member_id = create_user(conn, "member1", "pw123", "member", stamp)
            req_fail_id = conn.execute(
                """INSERT INTO generation_requests(request_type,character_id,run_id,panel_index,
                                                   requested_by,comment,status,created_at,updated_at)
                   VALUES('redraw_panel',1,'run-req-fail',3,?,'fix hand','approved',?,?)""",
                (member_id, stamp, stamp),
            ).lastrowid
            req_crash_id = conn.execute(
                """INSERT INTO generation_requests(request_type,character_id,run_id,panel_index,
                                                   requested_by,comment,status,created_at,updated_at)
                   VALUES('redraw_panel',1,'run-req-fail',4,?,'fix eyes','running',?,?)""",
                (member_id, stamp, stamp),
            ).lastrowid
            conn.execute(
                """INSERT INTO jobs(id,job_type,run_id,character_id,request_id,status,payload_json,created_at,started_at)
                   VALUES('job-crashed','redraw_panel','run-req-fail',1,?,'running','{"panel_index":4}',?,?)""",
                (req_crash_id, stamp, stamp),
            )

        # 1) Crash recovery reverts running request back to approved & marks job interrupted
        svc = SchedulerService(
            self.db,
            redraw_fn=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("Simulated redraw failure")),
        )
        svc.startup_reconcile()
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT status FROM jobs WHERE id='job-crashed'").fetchone()[0], "interrupted")
            self.assertEqual(
                conn.execute("SELECT status FROM generation_requests WHERE id=?", (req_crash_id,)).fetchone()[0],
                "approved",
            )

        # 2) Failed job execution records failed job & reverts linked request to approved for retry
        jid = svc.enqueue_job(
            "redraw_panel",
            run_id="run-req-fail",
            character_id=1,
            request_id=req_fail_id,
            payload={"panel_index": 3, "prompt": "fix hand"},
        )
        self.assertTrue(svc.run_next_job())
        with self.db.connection() as conn:
            job_row = conn.execute("SELECT status, error FROM jobs WHERE id=?", (jid,)).fetchone()
            req_status = conn.execute("SELECT status FROM generation_requests WHERE id=?", (req_fail_id,)).fetchone()[0]
        self.assertEqual(job_row["status"], "failed")
        self.assertIn("Simulated redraw failure", job_row["error"])
        self.assertEqual(req_status, "approved")


class M2NotifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        env = patch.dict(os.environ, {"ADMIN_USER": "", "ADMIN_PASS": ""})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = AppConfig(root_dir=self.root)
        self.db = Database(self.cfg)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.stamp = datetime(2026, 4, 7, 8, 0, tzinfo=SHANGHAI).isoformat()

        sync_index(
            self.db,
            [
                CharacterInfo("anilist", "701", "Frieren", name_zh="芙莉莲", series_zh="葬送的芙莉莲", birthday_month=4, birthday_day=7, gender="Female", favourites=25000),
                CharacterInfo("anilist", "702", "Draft Girl", name_zh="草稿角色", series_zh="草稿作品", birthday_month=4, birthday_day=7, gender="Female", favourites=100),
            ],
        )
        run_dir = self.cfg.data_path / "runs" / "2026-04-07_frieren_n1"
        _write_webp(run_dir / "thumbs/cover.webp")
        with self.db.connection() as conn:
            # Published public run (should be notified)
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,status,published,
                                    social_copy_zh,created_at,updated_at)
                   VALUES('2026-04-07_frieren_n1',1,'2026-04-07','04-07','auto','completed',1,
                          '芙莉莲生日快乐！ #葬送的芙莉莲',?,?)""",
                (self.stamp, self.stamp),
            )
            conn.execute(
                """INSERT INTO panels(run_id,panel_index,thumb_path,visibility,scheduled_visibility,status,updated_at)
                   VALUES('2026-04-07_frieren_n1',0,'thumbs/cover.webp','public','public','generated',?)""",
                (self.stamp,),
            )
            # Unpublished draft (MUST NOT be leaked into notifications!)
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,mode,status,published,
                                    social_copy_zh,created_at,updated_at)
                   VALUES('2026-04-07_draft_n2',2,'2026-04-07','04-07','manual','completed',0,
                          '未发布机密文案',?,?)""",
                (self.stamp, self.stamp),
            )
            conn.execute(
                """INSERT INTO email_subscribers(email,nickname,is_active,unsubscribe_token,created_at,updated_at)
                   VALUES('active@example.org','朋友A',1,'tok-active-1',?,?),
                         ('inactive@example.org','已退订',0,'tok-inactive-2',?,?)""",
                (self.stamp, self.stamp, self.stamp, self.stamp),
            )

    def test_send_daily_notifications_silently_skips_when_unconfigured(self) -> None:
        from anime_bday.notifier import send_daily_notifications

        clean_env = {
            "SMTP_HOST": "",
            "WEBHOOK_FEISHU_URL": "",
            "WEBHOOK_WECHAT_URL": "",
            "WEBHOOK_DINGTALK_URL": "",
            "WEBHOOK_TELEGRAM_BOT_TOKEN": "",
            "WEBHOOK_TELEGRAM_CHAT_ID": "",
        }
        with patch.dict(os.environ, clean_env):
            res = send_daily_notifications(self.db, target_date="2026-04-07")
        self.assertEqual(res["emails_sent"], 0)
        self.assertEqual(res["webhooks_sent"], 0)

    def test_send_daily_notifications_sends_html_email_with_unsubscribe_and_webhooks_without_leaking_drafts(self) -> None:
        from anime_bday.notifier import send_daily_notifications

        sent_messages: list[tuple[str, str, str]] = []
        webhook_calls: list[tuple[str, dict]] = []

        class FakeSMTP:
            def __init__(self, host, port, timeout=15):
                self.host = host
                self.port = port

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def login(self, user, pwd):
                pass

            def send_message(self, msg, from_addr=None, to_addrs=None):
                sent_messages.append((msg["To"], msg["Subject"], msg.as_string()))

        def fake_http_post(url: str, payload: dict) -> None:
            webhook_calls.append((url, payload))

        env = {
            "SMTP_HOST": "smtp.example.org",
            "SMTP_PORT": "465",
            "SMTP_USER": "bot@example.org",
            "SMTP_PASS": "secret",
            "SMTP_FROM": "bot@example.org",
            "WEBHOOK_FEISHU_URL": "https://open.feishu.cn/hook/test",
            "WEBHOOK_WECHAT_URL": "",
            "WEBHOOK_DINGTALK_URL": "",
            "WEBHOOK_TELEGRAM_BOT_TOKEN": "",
            "WEBHOOK_TELEGRAM_CHAT_ID": "",
        }
        with patch.dict(os.environ, env):
            res = send_daily_notifications(
                self.db,
                target_date="2026-04-07",
                site_url="https://bday.example.org",
                smtp_factory=FakeSMTP,
                http_post=fake_http_post,
            )

        self.assertEqual(res["emails_sent"], 1)
        self.assertEqual(res["webhooks_sent"], 1)
        # Only active@example.org received mail (not inactive@example.org)
        self.assertEqual(len(sent_messages), 1)
        to_addr, _subj, raw_mime = sent_messages[0]
        self.assertEqual(to_addr, "active@example.org")
        self.assertIn("tok-active-1", raw_mime)
        self.assertIn("/api/unsubscribe", raw_mime)
        self.assertIn("bday.example.org", raw_mime)
        self.assertNotIn("未发布机密文案", raw_mime)
        self.assertNotIn("草稿角色", raw_mime)

        # Webhook payload also excludes unpublished drafts
        self.assertEqual(webhook_calls[0][0], "https://open.feishu.cn/hook/test")
        wh_text = json.dumps(webhook_calls[0][1], ensure_ascii=False)
        self.assertIn("芙莉莲", wh_text)
        self.assertNotIn("草稿角色", wh_text)

    def test_notifier_guards_missing_smtp_from_and_missing_site_url(self) -> None:
        from anime_bday.notifier import send_daily_notifications

        # Missing both SMTP_FROM and SMTP_USER -> clean error, no TypeError crash
        env_no_sender = {
            "SMTP_HOST": "smtp.example.org",
            "SMTP_PORT": "465",
            "SMTP_USER": "",
            "SMTP_PASS": "",
            "SMTP_FROM": "",
            "WEBHOOK_FEISHU_URL": "",
            "WEBHOOK_WECHAT_URL": "",
            "WEBHOOK_DINGTALK_URL": "",
            "WEBHOOK_TELEGRAM_BOT_TOKEN": "",
            "WEBHOOK_TELEGRAM_CHAT_ID": "",
        }
        with patch.dict(os.environ, env_no_sender):
            res1 = send_daily_notifications(self.db, target_date="2026-04-07", site_url="https://bday.example.org")
        self.assertEqual(res1["emails_sent"], 0)
        self.assertIn("smtp_from_missing", res1["errors"])

        # Missing site_url with unsubscribe tokens -> clean error, avoids broken relative unsubscribe links
        env_no_site = {**env_no_sender, "SMTP_FROM": "bot@example.org"}
        with patch.dict(os.environ, env_no_site):
            res2 = send_daily_notifications(self.db, target_date="2026-04-07", site_url="")
        self.assertEqual(res2["emails_sent"], 0)
        self.assertIn("site_url_missing", res2["errors"])


if __name__ == "__main__":
    unittest.main()
