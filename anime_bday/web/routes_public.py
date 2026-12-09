from collections import OrderedDict, deque
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import Field

from anime_bday.auth import login, logout, session_cookie, session_user
from anime_bday.db import compute_publication_revision, load_checkpoints
from anime_bday.presets import list_presets
from anime_bday.sync_characters import ensure_character_zh_enriched
from anime_bday.web.deps import (ApiError, Input, actor, character, forbidden, missing,
                                 mmdd, now, select_runs, visible_panels)
from anime_bday.web.media import reference_names, router as media_router

router = APIRouter(prefix="/api")
router.include_router(media_router)


class Credentials(Input):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class LoginLimit:
    def __init__(self):
        self.slot = BoundedSemaphore(1)
        self.failures = OrderedDict()

    def authenticate(self, peer, conn, username, password, clock, days):
        if not self.slot.acquire(blocking=False):
            raise ApiError(429, "LOGIN_RATE_LIMIT", "请稍后再尝试登录。")
        try:
            stamp = monotonic()
            attempts = self.failures.get(peer)
            while attempts and attempts[0] <= stamp - 60:
                attempts.popleft()
            if attempts and len(attempts) >= 8:
                raise ApiError(429, "LOGIN_RATE_LIMIT", "请稍后再尝试登录。")
            token = login(conn, username, password, clock, days)
            if token is None:
                self.failures.setdefault(peer, deque()).append(monotonic())
                self.failures.move_to_end(peer)
                if len(self.failures) > 1024:
                    self.failures.popitem(last=False)
                raise ApiError(401, "INVALID_CREDENTIALS", "账号或密码错误。")
            return token
        finally:
            self.slot.release()


@router.get("/health")
def health(request: Request):
    local = now(request)
    return {"ok": True, "timezone": local.tzinfo.key, "today": local.date().isoformat()}


@router.post("/auth/login")
def sign_in(data: Credentials, request: Request, response: Response):
    state = request.app.state
    peer = request.client.host if request.client else "local"
    with state.db.connection() as conn:
        clock = state.scheduler.clock()
        token = state.login_limit.authenticate(peer, conn, data.username, data.password, clock, state.db.cfg.web.session_days)
        user = dict(session_user(conn, token, clock, touch=False))
        previous = request.cookies.get(state.db.cfg.web.cookie_name)
        if previous:
            logout(conn, previous)
    response.headers.append("Set-Cookie", session_cookie(state.db.cfg.web, token))
    return {"user": user}


@router.post("/auth/logout")
def sign_out(request: Request, response: Response):
    db = request.app.state.db
    with db.connection() as conn:
        logout(conn, request.cookies.get(db.cfg.web.cookie_name, ""))
    response.headers.append("Set-Cookie", session_cookie(db.cfg.web))
    response.headers["Clear-Site-Data"] = '"cookies", "storage", "cache"'
    return {"ok": True}


@router.get("/auth/me")
def me(request: Request, user=Depends(actor)):
    authenticated = user["role"] != "guest"
    return {"authenticated": authenticated, "role": user["role"], "today": now(request).date().isoformat(),
            "user": user if authenticated else None}


@router.get("/presets")
def presets():
    return {"presets": list_presets()}


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe(request: Request, token: str = Query(min_length=1, max_length=256)):
    with request.app.state.db.connection() as conn:
        if not conn.execute("UPDATE email_subscribers SET is_active=0,updated_at=? WHERE unsubscribe_token=?",
                            (request.app.state.scheduler.clock().isoformat(), token)).rowcount:
            raise missing()
    return "<html lang='zh-CN'><meta charset='utf-8'><title>邮件退订</title><p>已关闭每日生贺邮件。</p></html>"


def _character_card(c):
    result = {k: c[k] for k in ("id", "anilist_id", "name_full", "name_native", "name_zh", "series_title",
                                 "series_zh", "description", "description_zh", "birthday_mmdd", "gender", "favourites")}
    if c["avatar_path"]:
        result["avatar_url"] = f"/api/media/avatars/{c['anilist_id']}.webp?v={quote(c['updated_at'])}"
    return result


def _summary(run):
    return {k: run[k] for k in ("id", "character_id", "date_str", "style_preset", "status", "created_at", "published")}


def _run_card(run, panels, role):
    data = _summary(run)
    base = f"/api/media/runs/{quote(run['id'], safe='')}"
    scope = "public" if role == "guest" else "members"
    artifacts = load_checkpoints(run["checkpoints_json"])["artifacts"]
    data.update(run_id=run["id"], theme_summary_zh=run["theme_summary_zh"], social_copy_zh=run["social_copy_zh"],
                grid_thumb_urls={})
    downloads = {}
    for variant in ("clean", "poster"):
        if run[f"grid_{scope}_{variant}_thumb_path"]:
            version = artifacts[scope + "_grid_hash"] or run["updated_at"]
            data["grid_thumb_urls"][variant] = f"{base}/grid-thumb/{variant}?v={quote(version)}"
            if role != "guest":
                downloads[variant] = f"{base}/grid/{variant}?v={quote(version)}&download=1"
    first = next((p for p in panels if p["thumb_path"]), None)
    data["thumb_url"] = (f"{base}/thumb/{first['panel_index']}?v={first['version']}" if first else None)
    if role != "guest":
        bundle_scope = "admin" if role == "admin" else "members"
        if run[f"bundle_{bundle_scope}_zip_path"]:
            version = artifacts[bundle_scope + "_zip_hash"] or run["updated_at"]
            downloads["bundle"] = f"{base}/bundle?v={quote(version)}&scope={bundle_scope}"
        data["download_urls"] = downloads
    return data


@router.get("/home")
def home(request: Request, limit: int = Query(24, ge=1, le=100), offset: int = Query(0, ge=0), user=Depends(actor)):
    db, role = request.app.state.db, user["role"]
    today = now(request).date().isoformat()
    with db.connection() as conn:
        conn.execute("BEGIN")
        def cards(rows):
            return [dict(_run_card(r, visible_panels(conn, r, role, today), role),
                         name_zh=r["name_zh"] or r["name_full"], series_zh=r["series_zh"] or r["series_title"]) for r in rows]
        args = (conn, role, today, db.cfg.pipeline.preferred_gender)
        gallery = cards(select_runs(*args, limit=limit, offset=offset))
        featured = cards(select_runs(*args, limit=limit, target_date=today))
    return {"today": today, "featured": featured, "gallery": gallery}


@router.get("/birthdays")
def birthdays(request: Request, date: str | None = None, user=Depends(actor)):
    db = request.app.state.db
    today = now(request).date().isoformat()
    day = mmdd(date or today[5:])
    if user["role"] == "guest" and day != today[5:]:
        raise ApiError(403, "FORBIDDEN_GUEST_DATE", "游客只能浏览今日生日。")
    result = []
    with db.connection() as conn:
        for row in db.birthdays(day):
            runs = select_runs(conn, user["role"], today, db.cfg.pipeline.preferred_gender, char_id=row["id"], limit=1)
            status = runs[0]["status"] if runs else "none"
            badge = {"planning": "queued", "composing": "generating"}
            result.append(dict(_character_card(row), latest_run_status=badge.get(status, status)))
    return {"date": day, "characters": result}


@router.get("/characters/{character_id}")
def detail(character_id: int, request: Request, background: BackgroundTasks, run_id: str | None = None, user=Depends(actor)):
    db, role = request.app.state.db, user["role"]
    today = now(request).date().isoformat()
    with db.connection() as conn:
        conn.execute("BEGIN")
        c = character(conn, character_id, db.cfg.pipeline.preferred_gender)
        if role == "guest" and c["birthday_mmdd"] != today[5:]:
            raise forbidden()
        runs = select_runs(conn, role, today, db.cfg.pipeline.preferred_gender, char_id=character_id, limit=-1)
        run = next((r for r in runs if r["id"] == run_id), None) if run_id else next(iter(runs), None)
        if run_id and run is None:
            raise missing()
        data = None
        if run:
            panels = visible_panels(conn, run, role, today)
            base = f"/api/media/runs/{quote(run['id'], safe='')}"
            data = _run_card(run, panels, role)
            data["panels"] = []
            for p in panels:
                item = {k: p[k] for k in ("panel_index", "time_label", "title_zh", "caption_zh", "version", "visibility", "status")}
                suffix = f"{p['panel_index']}?v={p['version']}"
                item["thumb_url"] = f"{base}/thumb/{suffix}" if p["thumb_path"] else None
                if role != "guest" and p["image_path"]:
                    item["original_url"] = f"{base}/original/{suffix}"
                if role == "admin":
                    item.update(prompt=p["prompt"], scheduled_visibility=p["scheduled_visibility"])
                data["panels"].append(item)
            if role != "guest":
                data["references"] = [{"name": n, "url": f"{base}/ref/{quote(n)}?v={quote(run['updated_at'])}"}
                                      for n in reference_names(run, panels)]
            if role == "admin":
                data.update(revision=compute_publication_revision(run, panels), mode=run["mode"],
                            cover_confirmed=bool(run["cover_confirmed"]), publish_at=run["publish_at"],
                            publish_approved_at=run["publish_approved_at"], publish_approved_by=run["publish_approved_by"],
                            include_cover_in_grid=bool(run["include_cover_in_grid"]))
    if not c["zh_enriched"]:
        background.add_task(ensure_character_zh_enriched, db, character_id, mock=request.app.state.scheduler.mock)
    return {"character": _character_card(c), "runs": [_summary(r) for r in runs], "active_run": data}
