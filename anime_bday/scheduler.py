"""Single generation worker and independent publication/notification heartbeat."""
import json
import logging
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from anime_bday.codex_runner import (generate_panels_from_cover, hide_for_redraw, plan_and_generate_cover,
                                     reconcile_image_swaps, redraw_single_panel)
from anime_bday.config import now_tz
from anime_bday.db import compute_publication_revision
from anime_bday.grid_composer import ArtifactRebuilder
from anime_bday.notifier import send_daily_notifications
from anime_bday.run_store import create_run, snapshot, timestamp
from anime_bday.sync_characters import enrich_upcoming_characters, popular_characters, sync_index

log = logging.getLogger(__name__)


@contextmanager
def _worker_lease(db):
    """The OS releases the single worker lease even if the CLI or web process dies."""
    db.path.parent.mkdir(parents=True, exist_ok=True)
    with (db.path.parent / ".generation.lock").open("a+b") as file:
        if os.name == "nt":
            import msvcrt
            if file.tell() == 0:
                file.write(b"0")
                file.flush()
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
        else:
            import fcntl
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        yield True


def _sync(db, *, limit=4000, enrich_days=30, mock=False):
    if mock:
        from anime_bday.sources.mock_data import get_mock_birthday_characters
        now = now_tz(db.cfg.scheduler.timezone)
        candidates = get_mock_birthday_characters(now.month, now.day)[:limit]
        for character in candidates:
            character.character_id = character.character_id.removeprefix("mock-")
    else:
        candidates = popular_characters(limit)
    result = sync_index(db, candidates)
    result.update(enrich_upcoming_characters(db, days=enrich_days, mock=mock))
    return result


def _insert_job(conn, kind, run_id, character_id, request_id, payload, created_by, stamp):
    job_id = uuid4().hex
    conn.execute("""INSERT INTO jobs(id,job_type,run_id,character_id,request_id,status,payload_json,created_by,created_at)
                    VALUES(?,?,?,?,?,'queued',?,?,?)""",
                 (job_id, kind, run_id, character_id, request_id, json.dumps(payload), created_by, stamp))
    return job_id


class SchedulerService:
    def __init__(self, db, *, stage_a_fn=None, stage_b_fn=None, redraw_fn=None, sync_fn=None,
                 rebuilder=None, notifier_fn=None, clock_fn=None, mock=False):
        self.db = db
        self.mock = mock
        self.stage_a = stage_a_fn or plan_and_generate_cover
        self.stage_b = stage_b_fn or generate_panels_from_cover
        self.redraw = redraw_fn or redraw_single_panel
        self.sync = sync_fn or _sync
        self.rebuilder = rebuilder or ArtifactRebuilder(db)
        self.notifier = notifier_fn or send_daily_notifications
        self.clock = clock_fn or (lambda: now_tz(db.cfg.scheduler.timezone))
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads = []
        self._notify_lock = threading.Lock()

    def startup_reconcile(self):
        with _worker_lease(self.db) as acquired:
            if not acquired:
                return {"busy": True, "rebuilt": 0, "failed": []}
            swap_failures = reconcile_image_swaps(self.db)
            self.db.recover_interrupted()
        with self.db.connection() as conn:
            dirty = [r[0] for r in conn.execute("SELECT id FROM runs WHERE artifacts_dirty=1")]
        failures = list(swap_failures)
        rebuilt = 0
        for rid in dirty:
            if rid in swap_failures:
                continue
            try:
                result = self.rebuilder.rebuild_run(rid)
                if isinstance(result, dict) and result.get("stale"):
                    failures.append(rid)
                else:
                    rebuilt += 1
            except Exception:
                log.exception("Artifact recovery failed for %s", rid)
                failures.append(rid)
        return {"rebuilt": rebuilt, "failed": failures}

    def queue_in_transaction(self, conn, job_type, *, run_id=None, character_id=None, request_id=None,
                             payload=None, created_by=None):
        """Caller holds BEGIN IMMEDIATE so a domain change and its job commit together."""
        payload = dict(payload or {})
        was_visible = False
        if job_type != "sync_characters":
            run, panels = snapshot(conn, run_id)
            if job_type == "redraw_panel":
                index = payload["panel_index"]
                panel = next((p for p in panels if p["panel_index"] == index), None)
                if not panel:
                    raise ValueError("Unknown panel")
                busy = conn.execute("""SELECT 1 FROM jobs WHERE run_id=? AND job_type='redraw_panel'
                                    AND status IN ('queued','running') AND json_extract(payload_json,'$.panel_index')=?""",
                                    (run_id, index)).fetchone()
                if busy:
                    raise ValueError("RUN_BUSY")
                was_visible = hide_for_redraw(conn, run, panel)
        job_id = _insert_job(conn, job_type, run_id, character_id, request_id, payload,
                             created_by, self.clock().isoformat())
        if request_id is not None:
            conn.execute("UPDATE generation_requests SET linked_job_id=?,updated_at=? WHERE id=?",
                         (job_id, self.clock().isoformat(), request_id))
        return job_id, was_visible

    def after_enqueue(self, run_id, was_visible):
        self._wake.set()
        if was_visible:
            try:
                self.rebuilder.rebuild_run(run_id)
            except Exception:
                # The job is already durable and old pointers are already revoked.
                log.exception("Post-enqueue rebuild needs retry for %s", run_id)

    def enqueue_job(self, job_type, *, run_id=None, character_id=None, request_id=None, payload=None, created_by=None):
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            job_id, was_visible = self.queue_in_transaction(
                conn, job_type, run_id=run_id, character_id=character_id, request_id=request_id,
                payload=payload, created_by=created_by)
        self.after_enqueue(run_id, was_visible)
        return job_id

    def run_next_job(self):
        with _worker_lease(self.db) as acquired:
            return self._run_claimed_job() if acquired else False

    def _run_claimed_job(self):
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            job = conn.execute("""SELECT * FROM jobs WHERE status='queued'
                               AND NOT EXISTS (SELECT 1 FROM jobs WHERE status='running')
                               ORDER BY created_at,rowid LIMIT 1""").fetchone()
            if not job:
                return False
            conn.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?", (timestamp(self.db), job["id"]))
            conn.execute("UPDATE generation_requests SET status='running',updated_at=? WHERE id=?",
                         (timestamp(self.db), job["request_id"]))

        def progress(event):
            with self.db.connection() as conn:
                conn.execute("UPDATE jobs SET progress_json=? WHERE id=?", (json.dumps(event), job["id"]))

        kind, rid = job["job_type"], job["run_id"]
        state, error = "completed", ""
        try:
            payload = json.loads(job["payload_json"])
            if kind == "sync_characters":
                if payload.get("mock") and not self.mock:
                    raise ValueError("Mock synchronization requires an isolated mock service")
                self.sync(self.db, **dict(payload, mock=self.mock))
            else:
                with self.db.connection() as conn:
                    run, _ = snapshot(conn, rid)
                opts = dict(mock=run["engine"].endswith("mock"), progress_cb=progress)
                if kind in ("generate_stage_a", "generate_full"):
                    self.stage_a(self.db, rid, **opts)
                if kind == "generate_full":
                    with self.db.connection() as conn:
                        run, _ = snapshot(conn, rid)
                if kind == "generate_stage_b" or (kind == "generate_full" and run["cover_confirmed"]):
                    self.stage_b(self.db, rid, **opts)
                    with self.db.connection() as conn:
                        run, _ = snapshot(conn, rid)
                    if run["status"] != "completed":
                        raise RuntimeError(run["error"] or "Generation incomplete")
                    self.try_publish_run(rid, now=self.clock())
                elif kind == "redraw_panel":
                    self.redraw(self.db, rid, **{**payload, **opts})
        except Exception as exc:
            state, error = "failed", str(exc)
            log.exception("Job %s failed", job["id"])
        with self.db.connection() as conn:
            stamp = timestamp(self.db)
            conn.execute("UPDATE jobs SET status=?,finished_at=?,error=? WHERE id=?", (state, stamp, error, job["id"]))
            if state == "completed":
                conn.execute("UPDATE jobs SET progress_json=json_set(progress_json,'$.percent',100) WHERE id=?",
                             (job["id"],))
            if state == "failed":
                conn.execute("UPDATE generation_requests SET status='approved',updated_at=? "
                             "WHERE id=? AND status='running'", (stamp, job["request_id"]))
                conn.execute("""UPDATE runs SET status='failed',error=?,updated_at=? WHERE id=? AND published=0
                             AND status IN ('queued','planning','generating','composing')""", (error, stamp, rid))
            if state == "completed" and (kind == "redraw_panel" or
                    (rid and conn.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()[0] == "completed")):
                conn.execute("UPDATE generation_requests SET status='completed',updated_at=? WHERE id=?",
                             (stamp, job["request_id"]))
        return True

    @property
    def heartbeat_running(self):
        return len(self._threads) == 2 and self._threads[1].is_alive()

    def start(self):
        if self._threads:
            return
        self.startup_reconcile()
        self._stop.clear()
        self._threads = [threading.Thread(target=target, daemon=True) for target in (self._worker, self._heartbeat)]
        for thread in self._threads:
            thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join()
        self._threads.clear()

    def _worker(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if self.run_next_job():
                    continue
            except Exception:
                log.exception("Queue iteration failed")
            self._wake.wait(1)

    def _heartbeat(self):
        while not self._stop.is_set():
            for tick in (self.tick_advance_generation, self.tick_publish_due, self.tick_notifications):
                try:
                    tick(self.clock())
                except Exception:
                    log.exception("Heartbeat failed at %s", tick.__name__)
            self._stop.wait(30)

    def tick_advance_generation(self, now, *, dry_run=False, force=False):
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            settings = conn.execute("SELECT * FROM scheduler_settings").fetchone()
            local = now.astimezone(ZoneInfo(settings["timezone"]))
            target = local.date() + timedelta(days=settings["lead_days"])
            result = {"target_date": target.isoformat(), "enqueued": 0, "character_ids": []}
            if not (dry_run or force) and (not settings["enabled"] or local.strftime("%H:%M") < settings["run_time"] or
                                settings["last_triggered_target_date"] == target.isoformat()):
                return result
            gender = self.db.cfg.pipeline.preferred_gender.lower()
            rows = conn.execute("""SELECT * FROM characters c WHERE birthday_mmdd=? AND (?='any' OR lower(gender)=?)
                       AND NOT EXISTS(SELECT 1 FROM runs r WHERE r.character_id=c.id AND date_str=?
                         AND status NOT IN ('failed','interrupted','partial'))
                       ORDER BY (manual_rank IS NULL),manual_rank,favourites DESC,c.id LIMIT ?""",
                       (target.strftime("%m-%d"), gender, gender, target.isoformat(), settings["top_z"])).fetchall()
            result["character_ids"] = [r["id"] for r in rows]
            if dry_run:
                return result
            for idx, row in enumerate(rows):
                created = local + timedelta(microseconds=idx)
                rid = create_run(conn, row, target, mode="auto", style=settings["default_style_preset"], now=created,
                                 mock=self.mock)
                _insert_job(conn, "generate_full", rid, row["id"], None, {}, None, created.isoformat())
            conn.execute("UPDATE scheduler_settings SET last_triggered_target_date=?,updated_at=? WHERE id=1",
                         (target.isoformat(), local.isoformat()))
        if rows:
            self._wake.set()
        result["enqueued"] = len(rows)
        return result

    @staticmethod
    def is_publish_eligible(run, panels):
        return (run["status"] == "completed" and run["cover_confirmed"] and
                (run["mode"] == "auto" or run["publish_approved_at"]) and len(panels) == 10 and
                all(p["status"] in ("generated", "mock") for p in panels))

    def try_publish_run(self, run_id, *, now, skip_schedule=False):
        with self.db.connection() as conn:
            run, panels = snapshot(conn, run_id)
        if run["published"]:
            return {"published": True}
        if not self.is_publish_eligible(run, panels):
            if skip_schedule:
                raise ValueError("Run incomplete or awaiting approval")
            return {"published": False}
        if not skip_schedule and run["publish_at"] and now < datetime.fromisoformat(run["publish_at"]):
            return {"published": False}
        revision = compute_publication_revision(run, panels)
        self.rebuilder.rebuild_run(run_id)
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run, panels = snapshot(conn, run_id)
            if (not self.is_publish_eligible(run, panels) or run["artifacts_dirty"] or
                    compute_publication_revision(run, panels) != revision):
                return {"published": False}
            conn.execute("UPDATE panels SET visibility=scheduled_visibility WHERE run_id=?", (run_id,))
            conn.execute("UPDATE runs SET published=1,updated_at=? WHERE id=?", (now.isoformat(), run_id))
        return {"published": True}

    def tick_publish_due(self, now):
        with self.db.connection() as conn:
            rows = conn.execute("""SELECT id FROM runs WHERE published=0 AND status='completed'
                                AND (mode='auto' OR publish_approved_at IS NOT NULL)
                                AND (publish_at IS NULL OR julianday(publish_at)<=julianday(?))""",
                                (now.isoformat(),)).fetchall()
        published = 0
        for r in rows:
            try:
                published += self.try_publish_run(r["id"], now=now)["published"]
            except Exception:
                log.exception("Publication failed for %s", r["id"])
        return {"published": published}

    def tick_notifications(self, now):
        if self.mock:
            return {"sent": False}
        with self._notify_lock:
            with self.db.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                settings = conn.execute("SELECT * FROM scheduler_settings").fetchone()
                local = now.astimezone(ZoneInfo(settings["timezone"]))
                today = local.date().isoformat()
                if (settings["last_notified_date"] == today or
                        local.strftime("%H:%M") < settings["notify_time"]):
                    return {"sent": False}
                visible = conn.execute("""SELECT 1 FROM runs r JOIN panels p ON p.run_id=r.id WHERE
                                       date_str=? AND published=1 AND visibility='public'
                                       AND p.status IN ('generated','mock') LIMIT 1""", (today,)).fetchone()
                if not visible:
                    return {"sent": False}
                # Reserve the date before sending externally; another heartbeat must not resend.
                conn.execute("UPDATE scheduler_settings SET last_notified_date=?,updated_at=? WHERE id=1",
                             (today, now.isoformat()))
            return self.notifier(self.db, target_date=today)
