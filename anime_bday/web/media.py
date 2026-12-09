"""Authorize a semantic media resource, then stream the opened file in bounded chunks."""
import json
import mimetypes
import os
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool
from anime_bday.db import load_checkpoints

from anime_bday.run_store import child
from anime_bday.web.deps import ApiError, actor, character, forbidden, get_run, media_root, missing, now, visible_panels

router = APIRouter(prefix="/media")


class OpenFileResponse(Response):
    def __init__(self, file, path, download=False):
        self.file = file
        headers = {"Content-Length": str(os.fstat(file.fileno()).st_size)}
        if download:
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(path.name)}"
        super().__init__(media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream", headers=headers)

    async def __call__(self, scope, receive, send):
        try:
            await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            if scope["method"] == "HEAD":
                await send({"type": "http.response.body", "body": b""})
                return
            while chunk := await run_in_threadpool(self.file.read, 64 * 1024):
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})
        finally:
            self.file.close()


def checked_file(root, rel, directory, extensions):
    if not rel:
        raise missing()
    try:
        path = child(root, rel)
    except ValueError:
        raise missing() from None
    expected = root.resolve() / directory
    if path.parent != expected or path != root.resolve() / rel or path.suffix.lower() not in extensions:
        raise missing()
    return path


def reference_names(run, panels):
    refs = set(json.loads(run["references_json"]))
    for panel in panels:
        refs.update(json.loads(panel["ref_paths_json"]))
    return sorted(Path(p).name for p in refs if isinstance(p, str) and Path(p).parent == Path("references"))


@router.head("/avatars/{anilist_id}.webp")
@router.get("/avatars/{anilist_id}.webp")
def avatar(anilist_id: int, request: Request):
    db = request.app.state.db
    with db.connection() as conn:
        row = conn.execute("SELECT avatar_path FROM characters WHERE anilist_id=?", (anilist_id,)).fetchone()
    if not row:
        raise missing()
    path = checked_file(db.cfg.data_path, row[0], "avatars", {".webp"})
    try:
        return OpenFileResponse(path.open("rb"), path)
    except FileNotFoundError:
        raise missing() from None


def serve(request, user, rid, kind, selection="", download=False, scope=None):
    db, role = request.app.state.db, user["role"]
    if role == "guest" and kind not in ("thumb", "grid-thumb"):
        raise ApiError(403, "FORBIDDEN_GUEST_DOWNLOAD", "游客仅可预览当日公开缩略图。")
    if scope == "admin" and role != "admin":
        raise forbidden()
    root = media_root(db, rid)
    day = now(request).date().isoformat()

    def resolve(conn):
        run = get_run(conn, rid)
        c = character(conn, run["character_id"], db.cfg.pipeline.preferred_gender)
        if role == "guest" and c["birthday_mmdd"] != day[5:]:
            raise forbidden()
        panels = visible_panels(conn, run, role, day)
        if role != "admin" and not panels:
            raise forbidden()
        if kind in ("original", "thumb"):
            p = next((p for p in panels if p["panel_index"] == selection), None)
            if not p:
                if role == "admin":
                    raise missing()
                raise forbidden()
            pending = load_checkpoints(run["checkpoints_json"])["pending_swap"]
            if pending and pending["panel_index"] == selection:
                raise ApiError(409, "RUN_BUSY", "图片正在切换版本。")
            if kind == "thumb":
                return checked_file(root, p["thumb_path"], "thumbs", {".webp"}), p["version"]
            folder = "panels" if selection else "cover"
            return checked_file(root, p["image_path"], folder, {".png"}), p["version"]
        if kind == "ref":
            if ("/" in selection or "\\" in selection or selection not in reference_names(run, panels)):
                raise missing()
            return checked_file(root, "references/" + selection, "references", {".png", ".jpg", ".jpeg", ".webp"}), None
        if kind == "bundle":
            prefix = "admin" if scope == "admin" else "members"
            return checked_file(root, run[f"bundle_{prefix}_zip_path"], "bundles", {".zip"}), None
        if selection not in ("clean", "poster"):
            raise missing()
        prefix = "public" if role == "guest" or (role == "admin" and scope == "public") else "members"
        thumb = kind == "grid-thumb"
        key = f"grid_{prefix}_{selection}" + ("_thumb_path" if thumb else "_path")
        return checked_file(root, run[key], "thumbs" if thumb else "grids", {".webp" if thumb else ".png"}), None

    # Pin the file handle, then recheck permissions and version on a fresh SQLite snapshot.
    # A hidden panel replaced between the initial check and open must never expose the new bytes.
    with db.connection() as conn:
        conn.execute("BEGIN")
        resource = resolve(conn)
    path = resource[0]
    try:
        file = path.open("rb")
    except FileNotFoundError:
        raise missing() from None
    try:
        with db.connection() as conn:
            conn.execute("BEGIN")
            if resolve(conn) != resource:
                raise missing()
        return OpenFileResponse(file, path, download or kind == "bundle")
    except BaseException:
        file.close()
        raise


@router.head("/runs/{run_id}/thumb/{panel_index}")
@router.get("/runs/{run_id}/thumb/{panel_index}")
def thumb(run_id: str, panel_index: int, request: Request, user=Depends(actor)):
    return serve(request, user, run_id, "thumb", panel_index)


@router.head("/runs/{run_id}/original/{panel_index}")
@router.get("/runs/{run_id}/original/{panel_index}")
def original(run_id: str, panel_index: int, request: Request, download: bool = False, user=Depends(actor)):
    return serve(request, user, run_id, "original", panel_index, download)


@router.head("/runs/{run_id}/grid-thumb/{variant}")
@router.get("/runs/{run_id}/grid-thumb/{variant}")
def grid_thumb(run_id: str, variant: str, request: Request, scope: str | None = None, user=Depends(actor)):
    return serve(request, user, run_id, "grid-thumb", variant, scope=scope)


@router.head("/runs/{run_id}/grid/{variant}")
@router.get("/runs/{run_id}/grid/{variant}")
def grid(run_id: str, variant: str, request: Request, download: bool = False, scope: str | None = None, user=Depends(actor)):
    return serve(request, user, run_id, "grid", variant, download, scope)


@router.head("/runs/{run_id}/bundle")
@router.get("/runs/{run_id}/bundle")
def bundle(run_id: str, request: Request, scope: str | None = None, user=Depends(actor)):
    return serve(request, user, run_id, "bundle", scope=scope)


@router.head("/runs/{run_id}/ref/{filename}")
@router.get("/runs/{run_id}/ref/{filename}")
def reference(run_id: str, filename: str, request: Request, user=Depends(actor)):
    return serve(request, user, run_id, "ref", filename)
