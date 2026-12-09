"""Shared API errors, session dependencies and role-filtered catalog queries."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict

from anime_bday.auth import session_user
from anime_bday.presets import PRESETS
from anime_bday.run_store import run_directory


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ApiError(Exception):
    def __init__(self, status, code, message, detail=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail


def missing():
    return ApiError(404, "NOT_FOUND", "资源不存在。")


def forbidden():
    return ApiError(403, "FORBIDDEN", "没有访问此资源的权限。")


def conflict(message):
    return ApiError(409, "STATE_CONFLICT", message)


def bad(message):
    return ApiError(400, "INVALID_ARGUMENT", message)


def now(request):
    state = request.app.state
    with state.db.connection() as conn:
        zone = conn.execute("SELECT timezone FROM scheduler_settings WHERE id=1").fetchone()[0]
    return state.scheduler.clock().astimezone(ZoneInfo(zone))


def actor(request: Request):
    state = request.app.state
    token = request.cookies.get(state.db.cfg.web.cookie_name)
    if token:
        with state.db.connection() as conn:
            user = session_user(conn, token, state.scheduler.clock(), touch=not request.url.path.startswith("/api/media/"))
        if user:
            return dict(user)
    return {"id": None, "role": "guest"}


def member(user=Depends(actor)):
    if user["role"] == "guest":
        raise ApiError(401, "LOGIN_REQUIRED", "请先登录。")
    return user


def admin(user=Depends(actor)):
    if user["role"] != "admin":
        raise forbidden()
    return user


def mmdd(value):
    if not re.fullmatch(r"[0-9]{2}-[0-9]{2}", value):
        raise bad("日期格式为 MM-DD。")
    try:
        datetime.strptime("2000-" + value, "%Y-%m-%d")
    except ValueError:
        raise bad("生日日期无效。") from None
    return value


def preset(value):
    if value not in PRESETS:
        raise bad("未知风格。")
    return value


def email_address(value):
    value = value.strip()
    if len(value) > 254 or not re.fullmatch(r"[^\s@<>\x00-\x1f]+@[^\s@<>\x00-\x1f]+\.[^\s@<>\x00-\x1f]+", value):
        raise bad("邮箱格式无效。")
    return value


def character(conn, char_id, gender):
    row = conn.execute("SELECT * FROM characters WHERE id=? AND (?='any' OR lower(gender)=?)",
                       (char_id, gender.lower(), gender.lower())).fetchone()
    if row is None:
        raise missing()
    return dict(row)


def get_run(conn, rid):
    row = conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise missing()
    return dict(row)


def media_root(db, rid):
    try:
        return run_directory(db, rid)
    except ValueError:
        raise missing() from None


def visible_panels(conn, run, role, today):
    if role != "admin":
        if not run["published"] or (role == "guest" and
                (run["date_str"] != today or run["birthday_mmdd"] != today[5:])):
            raise forbidden()
    rows = conn.execute("SELECT * FROM panels WHERE run_id=? ORDER BY panel_index", (run["id"],))
    return [dict(p) for p in rows if role == "admin" or
            (p["status"] in ("generated", "mock") and
             (p["visibility"] == "public" or (role == "member" and p["visibility"] == "members")))]


def select_runs(conn, role, today, gender, *, char_id=None, limit=24, offset=0, target_date=None):
    return conn.execute("""SELECT r.*, c.name_zh, c.name_full, c.series_zh, c.series_title
        FROM runs r JOIN characters c ON c.id=r.character_id
        WHERE (:character IS NULL OR c.id=:character) AND (:gender='any' OR lower(c.gender)=:gender)
        AND (:target_date IS NULL OR r.date_str=:target_date)
        AND (:role='admin' OR (r.published=1 AND
            (:role='member' OR (r.date_str=:today AND c.birthday_mmdd=substr(:today,6)))
            AND EXISTS (SELECT 1 FROM panels p WHERE p.run_id=r.id AND p.status IN ('mock','generated')
                AND (p.visibility='public' OR (:role='member' AND p.visibility='members')))))
        ORDER BY r.created_at DESC,r.id DESC LIMIT :limit OFFSET :offset""",
        {"role": role, "today": today, "gender": gender.lower(), "character": char_id,
         "limit": limit, "offset": offset, "target_date": target_date}).fetchall()
