"""Management of runs, publication and generation requests."""
import json
import logging
import os
import shutil
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, File, Form, Request, UploadFile
from PIL import Image, UnidentifiedImageError
from pydantic import Field

from anime_bday.db import compute_publication_revision, dump_checkpoints, load_checkpoints
from anime_bday.grid_composer import VisibilityRebuildError, cleanup_previous_versions, set_panel_visibility
from anime_bday.run_store import child, create_run, run_directory, run_lock, snapshot
from anime_bday.web.admin_settings import router as settings_router
from anime_bday.web.deps import ApiError, Input, admin, bad, character, conflict, get_run, media_root, missing, mmdd, now, preset
from anime_bday.web.media import reference_names

router = APIRouter(prefix="/api/admin", dependencies=[Depends(admin)])
router.include_router(settings_router)


class NewRun(Input):
    character_id: int
    date_str: date
    mode: Literal["auto", "manual"] = "manual"
    style_preset: str = "classic_cel"
    include_cover_in_grid: bool = False
    mock: bool = False


class EditRun(Input):
    theme_summary_zh: str | None = Field(None, max_length=8000)
    social_copy_zh: str | None = Field(None, max_length=16000)
    include_cover_in_grid: bool | None = None


class ApprovePublication(Input):
    revision: str


class Visibility(Input):
    visibility: Literal["public", "members", "hidden"] | None = None
    scheduled_visibility: Literal["public", "members", "hidden"] | None = None


class ApproveRequest(Input):
    mode: Literal["manual", "auto"] = "manual"
    date_str: date | None = None
    prompt: str | None = Field(None, max_length=12000)
    review_note: str = Field("", max_length=4000)


class RejectRequest(Input):
    review_note: str = Field("", max_length=4000)


def busy():
    return ApiError(409, "RUN_BUSY", "套图已有活动任务或正在切换文件。")


def active_job(conn, rid):
    return conn.execute("""SELECT id,job_type FROM jobs WHERE run_id=? AND status IN ('queued','running')
                        ORDER BY created_at LIMIT 1""", (rid,)).fetchone()


def generation_request(conn, request_id):
    row = conn.execute("SELECT * FROM generation_requests WHERE id=?", (request_id,)).fetchone()
    if row is None:
        raise missing()
    return row


def linked_request(conn, rid):
    row = conn.execute("""SELECT id FROM generation_requests WHERE run_id=? AND request_type='generate_character'
                       AND status IN ('approved','running') ORDER BY id DESC LIMIT 1""", (rid,)).fetchone()
    return row["id"] if row else None


def enqueue_new(conn, state, c, target, clock, mode, style, include_cover, owner, req_id=None):
    scheduler = state.scheduler
    rid = create_run(conn, c, target, mode=mode, style=preset(style), now=clock, mock=scheduler.mock,
                     include_cover=include_cover)
    conn.execute("UPDATE runs SET created_by=? WHERE id=?", (owner, rid))
    jid, _ = scheduler.queue_in_transaction(conn, "generate_full", run_id=rid, character_id=c["id"],
                                            created_by=owner, request_id=req_id)
    return {"run_id": rid, "job_id": jid}


@router.post("/runs", status_code=202)
def new_run(body: NewRun, request: Request, user=Depends(admin)):
    state, clock = request.app.state, now(request)
    if body.mock and not state.scheduler.mock:
        raise bad("请在隔离的 Mock 服务中预览。")
    with state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        c = character(conn, body.character_id, state.db.cfg.pipeline.preferred_gender)
        result = enqueue_new(conn, state, c, body.date_str, clock, body.mode, body.style_preset,
                             body.include_cover_in_grid, user["id"])
    state.scheduler.after_enqueue(result["run_id"], False)
    return result


@router.post("/runs/{run_id}/confirm-cover", status_code=202)
def confirm(run_id: str, request: Request, user=Depends(admin)):
    state = request.app.state
    with state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = get_run(conn, run_id)
        if active_job(conn, run_id):
            raise busy()
        cp = load_checkpoints(run["checkpoints_json"])
        cover = conn.execute("SELECT version,status FROM panels WHERE run_id=? AND panel_index=0", (run_id,)).fetchone()
        if (run["status"] != "awaiting_cover_confirm" or not cover or not cp["cover"]["verified"] or
                cover["status"] not in ("generated", "mock") or cp["cover"]["version"] != cover["version"]):
            raise conflict("当前没有可确认的封面。")
        cp["cover"]["confirmed_version"] = cover["version"]
        conn.execute("UPDATE runs SET cover_confirmed=1,checkpoints_json=?,status='queued' WHERE id=?",
                     (dump_checkpoints(cp), run_id))
        jid, _ = state.scheduler.queue_in_transaction(conn, "generate_stage_b", run_id=run_id,
                    character_id=run["character_id"], request_id=linked_request(conn, run_id), created_by=user["id"])
    state.scheduler.after_enqueue(run_id, False)
    return {"run_id": run_id, "job_id": jid}


@router.post("/runs/{run_id}/resume", status_code=202)
def resume(run_id: str, request: Request, user=Depends(admin)):
    state = request.app.state
    with state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = get_run(conn, run_id)
        job = active_job(conn, run_id)
        if job:
            if job["job_type"] == "redraw_panel":
                raise busy()
            return {"run_id": run_id, "job_id": job["id"]}
        if run["status"] not in ("partial", "failed", "interrupted"):
            raise conflict("当前阶段无需恢复。")
        jid, _ = state.scheduler.queue_in_transaction(conn, "generate_full", run_id=run_id,
                character_id=run["character_id"], created_by=user["id"], request_id=linked_request(conn, run_id))
    state.scheduler.after_enqueue(run_id, False)
    return {"run_id": run_id, "job_id": jid}


@router.patch("/runs/{run_id}")
def edit_run(run_id: str, body: EditRun, request: Request):
    state, stamp = request.app.state, now(request).isoformat()
    with state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = get_run(conn, run_id)
        changes = {k: v for k, v in body.model_dump(exclude_none=True).items() if run[k] != v}
        rebuild = "include_cover_in_grid" in changes
        if changes:
            if not run["published"]:
                changes.update(publish_approved_at=None, publish_approved_by=None)
            if rebuild:
                changes["artifacts_dirty"] = 1
            changes["updated_at"] = stamp
            assignments = ",".join(f"{key}=?" for key in changes)
            conn.execute(f"UPDATE runs SET {assignments} WHERE id=?", (*changes.values(), run_id))
    return state.rebuilder.rebuild_run(run_id) if rebuild else {"run_id": run_id, "ok": True}


@router.post("/runs/{run_id}/rebuild-artifacts")
def rebuild(run_id: str, request: Request):
    state = request.app.state
    with state.db.connection() as conn:
        get_run(conn, run_id)
    return state.rebuilder.rebuild_run(run_id)


@router.post("/runs/{run_id}/approve-publication")
def approve_publication(run_id: str, body: ApprovePublication, request: Request, user=Depends(admin)):
    state, clock = request.app.state, now(request)
    with state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = get_run(conn, run_id)
        _, panels = snapshot(conn, run_id)
        if active_job(conn, run_id):
            raise busy()
        if (run["mode"] != "manual" or run["published"] or
                not state.scheduler.is_publish_eligible(dict(run, publish_approved_at=clock.isoformat()), panels) or
                compute_publication_revision(run, panels) != body.revision):
            raise conflict("成品状态或版本已变化，请刷新预览。")
        conn.execute("UPDATE runs SET publish_approved_at=?,publish_approved_by=?,updated_at=? WHERE id=?",
                     (clock.isoformat(), user["id"], clock.isoformat(), run_id))
    result = state.scheduler.try_publish_run(run_id, now=clock)
    return dict(result, publish_approved_at=clock.isoformat(), publish_at=run["publish_at"])


@router.post("/runs/{run_id}/publish-now")
def publish_now(run_id: str, request: Request):
    state = request.app.state
    with state.db.connection() as conn:
        get_run(conn, run_id)
    try:
        result = state.scheduler.try_publish_run(run_id, now=now(request), skip_schedule=True)
    except ValueError as exc:
        raise conflict(str(exc)) from exc
    if not result["published"]:
        raise conflict("产物未就绪或成品状态已变化，请刷新后重试。")
    return result


@router.patch("/runs/{run_id}/panels/{panel_index}/visibility")
def visibility(run_id: str, panel_index: int, body: Visibility, request: Request):
    db = request.app.state.db
    with db.connection() as conn:
        run = get_run(conn, run_id)
        if not conn.execute("SELECT 1 FROM panels WHERE run_id=? AND panel_index=?", (run_id, panel_index)).fetchone():
            raise missing()
    value = body.visibility if run["published"] else (body.scheduled_visibility or body.visibility)
    if not value:
        raise bad("请指定目标可见范围。")
    try:
        return set_panel_visibility(db, run_id, panel_index, value, rebuilder=request.app.state.rebuilder)
    except VisibilityRebuildError as exc:
        logging.getLogger(__name__).exception("Visibility saved; rebuild pending for %s", run_id)
        raise ApiError(503, "ARTIFACT_REBUILD_FAILED", "可见性已保存，合集和下载包待重建。",
                       {"visibility_saved": True, "artifacts_dirty": 1,
                        "retry_url": f"/api/admin/runs/{quote(run_id, safe='')}/rebuild-artifacts"}) from exc


def uploaded_png(upload, root):
    if upload.content_type not in ("image/png", "image/jpeg", "image/webp"):
        raise bad("仅支持 PNG、JPEG 和 WebP 参考图。")
    upload.file.seek(0, os.SEEK_END)
    if upload.file.tell() > 10 * 1024**2:
        raise ApiError(413, "TOO_LARGE", "参考图超过 10 MB。")
    upload.file.seek(0)
    path = child(root, f"references/upload_{uuid4().hex}.png")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with Image.open(upload.file, formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > 16_000_000:
                raise bad("参考图像素尺寸过大。")
            image.thumbnail((2048, 2048))
            image.convert("RGB").save(path, "PNG")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
        path.unlink(missing_ok=True)
        raise bad("参考图无法解码。") from exc
    return path


def enqueue_redraw(state, rid, index, prompt, refs_json, style, upload, request_id, user, note=""):
    root = media_root(state.db, rid)
    upload_path = None
    try:
        with state.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = get_run(conn, rid)
            _, panels = snapshot(conn, rid)
            panel = next((p for p in panels if p["panel_index"] == index), None)
            if panel is None:
                raise missing()
            if style and index:
                raise bad("风格预设仅适用于封面。")
            payload = {"panel_index": index}
            if style:
                payload["style_preset"] = preset(style)
            if request_id is not None:
                req = generation_request(conn, request_id)
                if (req["request_type"] != "redraw_panel" or req["run_id"] != rid or req["panel_index"] != index
                        or req["status"] not in ("pending", "approved")):
                    raise conflict("申请与重绘目标或状态不匹配。")
                prompt = prompt or (panel["prompt"] + "\n" + req["comment"]).strip()
                conn.execute("""UPDATE generation_requests SET status='approved', reviewed_by=?,review_note=?,updated_at=?
                             WHERE id=?""", (user["id"], note, state.scheduler.clock().isoformat(), request_id))
            if prompt is not None:
                if len(prompt) > 12000:
                    raise bad("提示词过长。")
                payload["prompt"] = prompt
            names = {"references/" + n for n in reference_names(run, panels)}
            if refs_json is None:
                refs = json.loads(run["references_json"])
            else:
                try:
                    refs = json.loads(refs_json)
                except ValueError as exc:
                    raise bad("参考图列表格式无效。") from exc
                if not isinstance(refs, list) or any(not isinstance(p, str) or p not in names for p in refs):
                    raise bad("参考图必须来自当前套图。")
            if upload:
                upload_path = uploaded_png(upload, root)
                refs.append(upload_path.relative_to(root).as_posix())
            payload["ref_paths"] = refs
            try:
                jid, hidden = state.scheduler.queue_in_transaction(conn, "redraw_panel", run_id=rid, payload=payload,
                        character_id=run["character_id"], created_by=user["id"], request_id=request_id)
            except ValueError as exc:
                if str(exc) == "RUN_BUSY":
                    raise busy() from exc
                raise
    except BaseException:
        if upload_path:
            upload_path.unlink(missing_ok=True)
        raise
    state.scheduler.after_enqueue(rid, hidden)
    return {"run_id": rid, "job_id": jid}


@router.post("/runs/{run_id}/redraw", status_code=202)
def redraw(run_id: str, request: Request, panel_index: int = Form(ge=0, le=9), prompt: str | None = Form(None),
           ref_paths_json: str | None = Form(None), style_preset: str | None = Form(None),
           upload_ref: UploadFile | None = File(None), request_id: int | None = Form(None), user=Depends(admin)):
    return enqueue_redraw(request.app.state, run_id, panel_index, prompt, ref_paths_json,
                          style_preset, upload_ref, request_id, user)


@router.delete("/runs/{run_id}")
def delete_run(run_id: str, request: Request):
    db = request.app.state.db
    root = media_root(db, run_id)
    trash = child(db.cfg.data_path / ".deleting", run_id)
    with ExitStack() as stack:
        for purpose in ("images", "artifacts"):
            lock = run_lock(db, run_id, purpose)
            if not lock.acquire(blocking=False):
                raise busy()
            stack.callback(lock.release)
        moved = False
        try:
            with db.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                run = get_run(conn, run_id)
                if active_job(conn, run_id) or load_checkpoints(run["checkpoints_json"])["pending_swap"]:
                    raise busy()
                if root.exists():
                    trash.parent.mkdir(parents=True, exist_ok=True)
                    root.rename(trash)
                    moved = True
                conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
        except BaseException:
            if moved:
                trash.rename(root)
            raise
        if moved:
            shutil.rmtree(trash)
    return {"deleted": run_id}


def recover_deletions(db):
    """Reconcile crashes on either side of the SQL commit that deletes a run."""
    directory = db.cfg.data_path / ".deleting"
    if not directory.is_dir():
        return
    for trash in directory.iterdir():
        if trash.is_symlink() or not trash.is_dir():
            continue
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not trash.is_dir():
                continue
            root = run_directory(db, trash.name)
            if conn.execute("SELECT 1 FROM runs WHERE id=?", (trash.name,)).fetchone():
                if root.exists():
                    logging.getLogger(__name__).error("Conflicting directories while restoring %s", trash.name)
                    continue
                trash.rename(root)
            else:
                shutil.rmtree(trash)


@router.get("/requests")
def requests_list(request: Request, status: str | None = None):
    with request.app.state.db.connection() as conn:
        rows = conn.execute("""SELECT g.*,u.username AS requested_by_name,coalesce(nullif(c.name_zh,''),c.name_full) AS character_name,
            p.prompt,p.version,p.thumb_path FROM generation_requests g JOIN users u ON u.id=g.requested_by
            JOIN characters c ON c.id=g.character_id LEFT JOIN panels p
            ON p.run_id=g.run_id AND p.panel_index=g.panel_index WHERE (? IS NULL OR g.status=?)
            ORDER BY g.created_at DESC,g.id DESC""", (status, status))
        items = []
        for row in rows:
            item = dict(row)
            if item.pop("thumb_path"):
                item["thumb_url"] = f"/api/media/runs/{quote(row['run_id'], safe='')}/thumb/{row['panel_index']}?v={row['version']}"
            items.append(item)
        pending_runs = conn.execute("""SELECT r.id,r.character_id,r.status,r.date_str,
            coalesce(nullif(c.name_zh,''),c.name_full) AS character_name
            FROM runs r JOIN characters c ON c.id=r.character_id
            WHERE r.published=0 AND (r.status='awaiting_cover_confirm' OR
                  (r.mode='manual' AND r.status='completed' AND r.publish_approved_at IS NULL))
            ORDER BY r.created_at,r.id""").fetchall()
    return {"requests": items, "pending_runs": [dict(r) for r in pending_runs]}


@router.post("/requests/{request_id}/approve", status_code=202)
def approve_request(request_id: int, request: Request, body: ApproveRequest = Body(default_factory=ApproveRequest),
                    user=Depends(admin)):
    state, clock = request.app.state, now(request)
    with state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        req = generation_request(conn, request_id)
        if req["status"] not in ("pending", "approved"):
            raise conflict("申请已处理。")
        if req["linked_job_id"]:
            job = conn.execute("SELECT status FROM jobs WHERE id=?", (req["linked_job_id"],)).fetchone()
            if job and job["status"] not in ("failed", "interrupted", "cancelled"):
                raise conflict("申请已入队。")
        if req["request_type"] == "generate_character":
            c = character(conn, req["character_id"], state.db.cfg.pipeline.preferred_gender)
            target = body.date_str or next_birthday(c["birthday_mmdd"], clock.date())
            if req["run_id"]:
                rid = req["run_id"]
                if active_job(conn, rid):
                    raise busy()
                jid, _ = state.scheduler.queue_in_transaction(conn, "generate_full", run_id=rid,
                                   character_id=c["id"], request_id=request_id, created_by=user["id"])
                result = {"run_id": rid, "job_id": jid}
            else:
                result = enqueue_new(conn, state, c, target, clock, body.mode, req["style_preset"], False, user["id"], request_id)
            conn.execute("""UPDATE generation_requests SET status='approved',review_note=?,reviewed_by=?,
                         updated_at=?,run_id=? WHERE id=?""", (body.review_note, user["id"], clock.isoformat(),
                         result["run_id"], request_id))
    if req["request_type"] == "redraw_panel":
        return enqueue_redraw(state, req["run_id"], req["panel_index"], body.prompt, None, None, None,
                              request_id, user, body.review_note)
    state.scheduler.after_enqueue(result["run_id"], False)
    return result


def next_birthday(day, today):
    mmdd(day)
    year = today.year
    while True:
        try:
            target = date.fromisoformat(f"{year}-{day}")
        except ValueError:
            year += 1
            continue
        if target >= today:
            return target
        year += 1


@router.post("/requests/{request_id}/reject")
def reject_request(request_id: int, request: Request, body: RejectRequest = Body(default_factory=RejectRequest),
                   user=Depends(admin)):
    with request.app.state.db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        req = generation_request(conn, request_id)
        if req["status"] not in ("pending", "approved") or (req["run_id"] and active_job(conn, req["run_id"])):
            raise conflict("当前申请无法驳回。")
        conn.execute("UPDATE generation_requests SET status='rejected',reviewed_by=?,review_note=?,updated_at=? WHERE id=?",
                     (user["id"], body.review_note, request.app.state.scheduler.clock().isoformat(), request_id))
    return {"id": request_id, "status": "rejected"}
