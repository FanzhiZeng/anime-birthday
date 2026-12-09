import json
import secrets

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from anime_bday.web.deps import (ApiError, Input, character, conflict, email_address, forbidden, get_run,
                                 member, now, preset, visible_panels)

router = APIRouter(prefix="/api", dependencies=[Depends(member)])


class Subscription(Input):
    email: str
    nickname: str = Field("", max_length=120)
    is_active: bool = True


class GenerateRequest(Input):
    character_id: int
    style_preset: str = "classic_cel"
    comment: str = Field("", max_length=4000)


class RedrawRequest(Input):
    run_id: str
    panel_index: int = Field(ge=0, le=9)
    comment: str = Field(min_length=1, max_length=4000)


@router.get("/me/subscription")
def subscription(request: Request, user=Depends(member)):
    with request.app.state.db.connection() as conn:
        row = conn.execute("SELECT email,nickname,is_active FROM email_subscribers WHERE user_id=?", (user["id"],)).fetchone()
    return dict(row, is_active=bool(row["is_active"])) if row else {"email": "", "nickname": "", "is_active": False}


@router.put("/me/subscription")
def update_subscription(body: Subscription, request: Request, user=Depends(member)):
    email = email_address(body.email)
    stamp = now(request).isoformat()
    with request.app.state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM email_subscribers WHERE email=? AND user_id IS NOT ?",
                        (email, user["id"])).fetchone():
            raise ApiError(409, "EMAIL_IN_USE", "该邮箱已被订阅，请更换邮箱或联系管理员。")
        conn.execute("""INSERT INTO email_subscribers(email,user_id,nickname,is_active,unsubscribe_token,created_at,updated_at)
                     VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                     email=excluded.email,nickname=excluded.nickname,is_active=excluded.is_active,
                     unsubscribe_token=CASE WHEN email=excluded.email AND is_active=excluded.is_active
                       THEN unsubscribe_token ELSE excluded.unsubscribe_token END,updated_at=excluded.updated_at""",
                     (email, user["id"], body.nickname, body.is_active, secrets.token_urlsafe(32), stamp, stamp))
    return {"email": email, "nickname": body.nickname, "is_active": body.is_active}


@router.post("/requests/generate", status_code=201)
def request_generation(body: GenerateRequest, request: Request, user=Depends(member)):
    db = request.app.state.db
    stamp = now(request).isoformat()
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        character(conn, body.character_id, db.cfg.pipeline.preferred_gender)
        if conn.execute("""SELECT 1 FROM generation_requests WHERE request_type='generate_character'
                        AND status='pending' AND character_id=?""", (body.character_id,)).fetchone():
            raise conflict("该角色已有待审批申请。")
        row = conn.execute("""INSERT INTO generation_requests(request_type,character_id,requested_by,style_preset,
                           comment,created_at,updated_at) VALUES('generate_character',?,?,?,?,?,?) RETURNING *""",
                           (body.character_id, user["id"], preset(body.style_preset), body.comment, stamp, stamp)).fetchone()
    return {"request": dict(row)}


@router.post("/requests/redraw", status_code=201)
def request_redraw(body: RedrawRequest, request: Request, user=Depends(member)):
    db = request.app.state.db
    clock = now(request)
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = get_run(conn, body.run_id)
        character(conn, run["character_id"], db.cfg.pipeline.preferred_gender)
        panels = visible_panels(conn, run, user["role"], clock.date().isoformat())
        if not any(p["panel_index"] == body.panel_index for p in panels):
            raise forbidden()
        row = conn.execute("""INSERT INTO generation_requests(request_type,character_id,run_id,panel_index,requested_by,
                           comment,created_at,updated_at) VALUES('redraw_panel',?,?,?,?,?,?,?) RETURNING *""",
                           (run["character_id"], body.run_id, body.panel_index, user["id"],
                            body.comment, clock.isoformat(), clock.isoformat())).fetchone()
    return {"request": dict(row)}


@router.get("/requests/mine")
def mine(request: Request, user=Depends(member)):
    with request.app.state.db.connection() as conn:
        rows = conn.execute("SELECT * FROM generation_requests WHERE requested_by=? ORDER BY id DESC", (user["id"],))
        return {"requests": [dict(row) for row in rows]}


@router.get("/jobs")
def jobs(request: Request, limit: int = Query(20, ge=1, le=100), user=Depends(member)):
    with request.app.state.db.connection() as conn:
        rows = conn.execute("""SELECT j.* FROM jobs j LEFT JOIN generation_requests g ON g.id=j.request_id
                            WHERE ?='admin' OR j.created_by=? OR g.requested_by=?
                            ORDER BY j.created_at DESC,j.rowid DESC LIMIT ?""",
                            (user["role"], user["id"], user["id"], limit))
        result = []
        for row in rows:
            entry = {k: row[k] for k in ("id", "job_type", "run_id", "status", "created_at", "started_at", "finished_at")}
            progress = json.loads(row["progress_json"])
            entry["progress"] = {k: progress[k] for k in ("stage", "percent", "completed_panels", "total_panels",
                                                          "panel_states") if k in progress}
            if user["role"] == "admin":
                entry["character_id"] = row["character_id"]
                entry["error"] = row["error"]
            result.append(entry)
    return {"jobs": result}
