"""Administration of the calendar, scheduler, users and subscriptions."""
import os
import secrets
import shutil
from pathlib import Path
from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Body, Depends, Request
from pydantic import Field

from anime_bday.auth import create_user, hash_password
from anime_bday.codex_runner import check_codex_auth
from anime_bday.config import _validate_config
from anime_bday.grid_composer import cleanup_previous_versions
from anime_bday.notifier import send_test_notification
from anime_bday.web.deps import Input, admin, bad, conflict, email_address, missing, mmdd as parse_mmdd, now
from anime_bday.web.routes_member import Subscription

router = APIRouter()


class Order(Input):
    character_ids: list[int] | None = None
    reset: bool = False


@router.get("/birthdays/{mmdd}/order")
def order(mmdd: str, request: Request):
    rows = request.app.state.db.birthdays(parse_mmdd(mmdd))
    return {"characters": [{k: r[k] for k in ("id", "name_zh", "name_full", "favourites", "manual_rank")} for r in rows]}


@router.put("/birthdays/{mmdd}/order")
def update_order(mmdd: str, body: Order, request: Request):
    db = request.app.state.db
    gender = db.cfg.pipeline.preferred_gender.lower()
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ids = {r[0] for r in conn.execute("SELECT id FROM characters WHERE birthday_mmdd=? AND (?='any' OR lower(gender)=?)",
                                         (parse_mmdd(mmdd), gender, gender))}
        if body.reset and body.character_ids is None:
            conn.executemany("UPDATE characters SET manual_rank=NULL WHERE id=?", [(i,) for i in ids])
        elif not body.reset and body.character_ids is not None and (
                len(body.character_ids) == len(ids) and set(body.character_ids) == ids):
            conn.executemany("UPDATE characters SET manual_rank=? WHERE id=?", enumerate(body.character_ids, 1))
        else:
            raise bad("排序须包含该日每个角色一次，或单独提交 reset。")
    return order(mmdd, request)


class ScheduleUpdate(Input):
    enabled: bool | None = None
    lead_days: int | None = Field(None, ge=0, le=14)
    run_time: str | None = None
    top_z: int | None = Field(None, ge=1, le=10)
    default_style_preset: str | None = None
    auto_confirm_cover: bool | None = None
    notify_time: str | None = None
    timezone: str | None = None


class RunNow(Input):
    dry_run: bool = False


@router.get("/scheduler")
def settings(request: Request):
    state = request.app.state
    local = now(request)
    with state.db.connection() as conn:
        row = dict(conn.execute("SELECT * FROM scheduler_settings WHERE id=1").fetchone())
    next_run = datetime.combine(local.date(), time.fromisoformat(row["run_time"]), local.tzinfo)
    target = (local.date() + timedelta(days=row["lead_days"])).isoformat()
    if row["last_triggered_target_date"] == target:
        next_run += timedelta(days=1)
    return dict(row, next_trigger_at=max(next_run, local).isoformat() if row["enabled"] else None,
                heartbeat_running=state.scheduler.heartbeat_running)


@router.put("/scheduler")
def change_settings(body: ScheduleUpdate, request: Request):
    db = request.app.state.db
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise bad("请提供要修改的设置。")
    try:
        _validate_config(replace(db.cfg, scheduler=replace(db.cfg.scheduler, **updates)))
    except ValueError as exc:
        raise bad(str(exc)) from exc
    with db.connection() as conn:
        keys = ",".join(f"{key}=?" for key in updates)
        conn.execute(f"UPDATE scheduler_settings SET {keys},updated_at=? WHERE id=1",
                     (*updates.values(), request.app.state.scheduler.clock().isoformat()))
    return settings(request)


@router.post("/scheduler/run-now")
def run_now(request: Request, body: RunNow = Body(default_factory=RunNow)):
    service = request.app.state.scheduler
    return service.tick_advance_generation(now(request), dry_run=body.dry_run, force=True)


class TestNotify(Input):
    channel: Literal["email", "webhook", "all"] = "all"
    to_email: str = ""


@router.post("/test-notify")
def test_notify(body: TestNotify, request: Request):
    to = email_address(body.to_email) if body.to_email else ""
    if request.app.state.scheduler.mock:
        return {"mock": True, "emails_sent": 0, "webhooks_sent": 0, "errors": []}
    return send_test_notification(request.app.state.db, channel=body.channel, to_email=to)


class NewUser(Input):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)
    role: Literal["member", "admin"] = "member"


class UpdateUser(Input):
    is_active: bool | None = None
    password: str | None = Field(None, min_length=1, max_length=1024)


_USER_FIELDS = "id,username,role,is_active,created_at,updated_at"
_SUB_FIELDS = "id,user_id,email,nickname,is_active,created_at,updated_at"


@router.get("/users")
def users(request: Request):
    with request.app.state.db.connection() as conn:
        return {"users": [dict(r) for r in conn.execute(f"SELECT {_USER_FIELDS} FROM users ORDER BY id")]}


@router.post("/users", status_code=201)
def add_user(body: NewUser, request: Request):
    if not body.username.strip():
        raise bad("用户名不能为空。")
    with request.app.state.db.connection() as conn:
        uid = create_user(conn, body.username, body.password, body.role, request.app.state.scheduler.clock().isoformat())
        return {"user": dict(conn.execute(f"SELECT {_USER_FIELDS} FROM users WHERE id=?", (uid,)).fetchone())}


@router.patch("/users/{uid}")
def edit_user(uid: int, body: UpdateUser, request: Request):
    if body.is_active is None and body.password is None:
        raise bad("请提供要修改的用户设置。")
    password_hash = hash_password(body.password) if body.password else None
    with request.app.state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT role,is_active FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            raise missing()
        if (body.is_active is False and row["role"] == "admin" and row["is_active"] and
                not conn.execute("SELECT 1 FROM users WHERE role='admin' AND is_active=1 AND id!=?", (uid,)).fetchone()):
            raise conflict("至少需要一位启用的管理员。")
        conn.execute("""UPDATE users SET password_hash=coalesce(?,password_hash),is_active=coalesce(?,is_active),
                     updated_at=? WHERE id=?""", (password_hash, body.is_active, request.app.state.scheduler.clock().isoformat(), uid))
        if password_hash or body.is_active is False:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        return {"user": dict(conn.execute(f"SELECT {_USER_FIELDS} FROM users WHERE id=?", (uid,)).fetchone())}


@router.get("/subscribers")
def subscribers(request: Request):
    with request.app.state.db.connection() as conn:
        return {"subscribers": [dict(r) for r in conn.execute(f"SELECT {_SUB_FIELDS} FROM email_subscribers ORDER BY id")]}


@router.post("/subscribers", status_code=201)
def add_subscriber(body: Subscription, request: Request):
    stamp = request.app.state.scheduler.clock().isoformat()
    with request.app.state.db.connection() as conn:
        row = conn.execute(f"""INSERT INTO email_subscribers(email,nickname,is_active,unsubscribe_token,created_at,updated_at)
                           VALUES(?,?,?,?,?,?) RETURNING {_SUB_FIELDS}""",
                           (email_address(body.email), body.nickname, body.is_active, secrets.token_urlsafe(32), stamp, stamp)).fetchone()
    return {"subscriber": dict(row)}


@router.delete("/subscribers/{sub_id}")
def delete_subscriber(sub_id: int, request: Request):
    with request.app.state.db.connection() as conn:
        if not conn.execute("DELETE FROM email_subscribers WHERE id=?", (sub_id,)).rowcount:
            raise missing()
    return {"deleted": sub_id}


class Sync(Input):
    limit: int = Field(4000, ge=1, le=4000)
    enrich_days: int = Field(30, ge=0, le=366)
    mock: bool = False


@router.post("/sync-characters", status_code=202)
def sync(body: Sync, request: Request, user=Depends(admin)):
    service = request.app.state.scheduler
    if body.mock and not service.mock:
        raise bad("请在隔离的 Mock 服务中同步测试数据。")
    jid = service.enqueue_job("sync_characters", payload=body.model_dump(), created_by=user["id"])
    return {"job_id": jid}


@router.get("/system")
def system(request: Request):
    db = request.app.state.db
    with db.connection() as conn:
        gender = db.cfg.pipeline.preferred_gender.lower()
        counts = conn.execute("SELECT count(*),count(DISTINCT birthday_mmdd) FROM characters "
                              "WHERE ?='any' OR lower(gender)=?", (gender, gender)).fetchone()
    data_size = previous_size = 0
    for directory, _, names in os.walk(db.cfg.data_path):
        for name in names:
            path = Path(directory) / name
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                size = path.stat().st_size
            except FileNotFoundError:
                continue
            data_size += size
            if path.parent.name == "previous":
                previous_size += size
    auth = check_codex_auth(db.cfg)
    return {"codex": {"installed": auth["installed"], "logged_in": auth["logged_in"]},
            "characters": counts[0], "covered_days": counts[1], "total_days": 366,
            "disk_used_bytes": data_size, "disk_free_bytes": shutil.disk_usage(db.cfg.data_path).free,
            "previous_bytes": previous_size}


class Cleanup(Input):
    run_id: str | None = None


@router.post("/storage/cleanup")
def cleanup(request: Request, body: Cleanup = Body(default_factory=Cleanup)):
    return cleanup_previous_versions(request.app.state.db, run_id=body.run_id)
