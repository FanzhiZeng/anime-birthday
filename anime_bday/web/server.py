from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import secrets
import threading
import traceback
import urllib.parse
import uuid
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from anime_bday.codex_runner import check_codex_auth
from anime_bday.config import AppConfig, load_config
from anime_bday.pipeline import run_pipeline

STATIC_DIR = Path(__file__).resolve().parent / "legacy"


class JobRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, Dict[str, Any]] = {}

    def start_job(self, cfg: AppConfig, params: Dict[str, Any]) -> Dict[str, Any]:
        job_id = uuid.uuid4().hex[:10]
        record: Dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "finished_at": None,
            "params": params,
            "run_id": None,
            "error": None,
            "progress": {
                "stage": "queued",
                "percent": 2,
                "message": "任务已启动，正在初始化...",
                "character_name": "",
                "completed_panels": 0,
                "failed_panels": 0,
                "total_panels": 9,
                "panel_states": {str(i): "pending" for i in range(1, 10)},
            },
        }
        with self._lock:
            self._jobs[job_id] = record

        def _on_progress(event: Dict[str, Any]) -> None:
            with self._lock:
                prog = record["progress"]
                for k in (
                    "stage",
                    "percent",
                    "message",
                    "character_name",
                    "completed_panels",
                    "failed_panels",
                    "total_panels",
                    "panel_states",
                ):
                    if k in event and event[k] is not None:
                        prog[k] = event[k]

        def _worker() -> None:
            try:
                conc = params.get("concurrency")
                manifest = run_pipeline(
                    cfg=cfg,
                    target_date_str=params.get("date") or "today",
                    character_query=(params.get("character") or "").strip() or None,
                    pick_index=int(params.get("pick") or 1),
                    preferred_gender=params.get("gender") or None,
                    engine_override=params.get("engine") or None,
                    mock=bool(params.get("mock", False)),
                    fallback_to_direct=True,
                    concurrency_override=int(conc) if conc else None,
                    progress_cb=_on_progress,
                )
                with self._lock:
                    record["status"] = "completed"
                    record["run_id"] = manifest.run_id
                    record["finished_at"] = datetime.now().isoformat(timespec="seconds")
                    record["progress"]["stage"] = "completed"
                    record["progress"]["percent"] = 100
            except Exception as exc:
                with self._lock:
                    record["status"] = "failed"
                    record["error"] = f"{exc}\n{traceback.format_exc(limit=3)}"
                    record["finished_at"] = datetime.now().isoformat(timespec="seconds")
                    record["progress"]["stage"] = "failed"
                    record["progress"]["message"] = f"生成失败：{exc}"

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        return record

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j["created_at"], reverse=True)[:15]


def _relative_file_url(run_id: str, run_dir: Path, path_str: str) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    try:
        rel = p.resolve().relative_to(run_dir.resolve()).as_posix()
        return f"/api/files/{urllib.parse.quote(run_id)}/{urllib.parse.quote(rel)}"
    except Exception:
        return ""


def load_run_manifest(runs_dir: Path, run_id: str) -> Optional[Dict[str, Any]]:
    run_dir = (runs_dir / run_id).resolve()
    if run_dir.parent != runs_dir.resolve():
        return None
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        return None
    data = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Attach browser-accessible URLs
    data["urls"] = {
        "grid_clean": _relative_file_url(run_id, run_dir, data.get("grid_clean_path", "")),
        "grid_poster": _relative_file_url(run_id, run_dir, data.get("grid_poster_path", "")),
        "bundle_zip": _relative_file_url(run_id, run_dir, data.get("bundle_zip_path", "")),
    }
    for panel in data.get("panels", []):
        panel["image_url"] = _relative_file_url(run_id, run_dir, panel.get("image_path", ""))
    for ref in data.get("references", []):
        ref["image_url"] = _relative_file_url(run_id, run_dir, ref.get("local_path", ""))
    return data


def list_all_runs(runs_dir: Path) -> List[Dict[str, Any]]:
    if not runs_dir.exists():
        return []
    summaries: List[Dict[str, Any]] = []
    for manifest_path in runs_dir.glob("*/manifest.json"):
        run_id = manifest_path.parent.name
        try:
            full = load_run_manifest(runs_dir, run_id)
            if not full:
                continue
            char = full.get("character") or {}
            panels = full.get("panels") or []
            ok_panels = sum(1 for p in panels if p.get("status") in ("generated", "mock"))
            summaries.append(
                {
                    "run_id": run_id,
                    "date_str": full.get("date_str", ""),
                    "birthday_mmdd": full.get("birthday_mmdd", ""),
                    "created_at": full.get("created_at", ""),
                    "engine": full.get("engine", ""),
                    "status": full.get("status", ""),
                    "display_name": char.get("display_name") or char.get("name_zh") or char.get("name_full") or run_id,
                    "name_full": char.get("name_full", ""),
                    "series_title": char.get("series_zh") or char.get("series_title", ""),
                    "panel_ok": ok_panels,
                    "panel_total": len(panels),
                    "thumb_url": (full.get("urls") or {}).get("grid_clean", ""),
                    "bundle_zip_url": (full.get("urls") or {}).get("bundle_zip", ""),
                }
            )
        except Exception:
            continue
    summaries.sort(key=lambda r: (r["date_str"], r["created_at"]), reverse=True)
    return summaries


def create_handler(cfg: AppConfig, jobs: JobRegistry):
    runs_dir = cfg.data_path / "runs"

    class GalleryHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep console clean

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_file(self, file_path: Path, force_download: bool = False) -> None:
            if not file_path.exists() or not file_path.is_file():
                self._send_json({"error": "File not found"}, status=404)
                return
            data = file_path.read_bytes()
            ctype = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
            if file_path.suffix in (".html", ".css", ".js", ".json"):
                ctype = f"{ctype}; charset=utf-8"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            if force_download:
                encoded_name = urllib.parse.quote(file_path.name)
                self.send_header(
                    "Content-Disposition",
                    f"attachment; filename=\"{file_path.name}\"; filename*=UTF-8''{encoded_name}",
                )
            self.end_headers()
            self.wfile.write(data)

        def _check_basic_auth(self) -> bool:
            expected_user = cfg.web_auth_user
            expected_pass = cfg.web_auth_pass
            if not expected_user or not expected_pass:
                return True
            header = self.headers.get("Authorization", "")
            if header.startswith("Basic "):
                try:
                    decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
                    if ":" in decoded:
                        u, p = decoded.split(":", 1)
                        if secrets.compare_digest(u, expected_user) and secrets.compare_digest(p, expected_pass):
                            return True
                except Exception:
                    pass
            body = b"Authentication required"
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("WWW-Authenticate", 'Basic realm="Anime Birthday Gallery"')
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/api/health":
                self._send_json({"ok": True})
                return

            if not self._check_basic_auth():
                return

            if path == "/" or path == "/index.html":
                self._send_file(STATIC_DIR / "index.html")
                return
            if path in ("/style.css", "/app.js"):
                self._send_file(STATIC_DIR / path.lstrip("/"))
                return

            if path == "/api/codex-status":
                self._send_json(check_codex_auth(cfg))
                return

            if path == "/api/runs":
                self._send_json({"runs": list_all_runs(runs_dir)})
                return

            if path == "/api/jobs":
                self._send_json({"jobs": jobs.list_jobs()})
                return

            if path.startswith("/api/runs/"):
                run_id = urllib.parse.unquote(path[len("/api/runs/") :]).strip("/")
                if "/" in run_id or ".." in run_id:
                    self._send_json({"error": "Invalid run_id"}, status=400)
                    return
                manifest = load_run_manifest(runs_dir, run_id)
                if not manifest:
                    self._send_json({"error": "Run not found"}, status=404)
                    return
                self._send_json(manifest)
                return

            if path.startswith("/api/files/"):
                rest = path[len("/api/files/") :]
                parts = rest.split("/", 1)
                if len(parts) != 2:
                    self._send_json({"error": "Invalid file path"}, status=400)
                    return
                run_id = urllib.parse.unquote(parts[0])
                subpath = urllib.parse.unquote(parts[1])
                base_dir = (runs_dir / run_id).resolve()
                # The legacy gallery may serve only legacy manifest-backed runs.
                if base_dir.parent != runs_dir.resolve() or not (base_dir / "manifest.json").is_file():
                    self._send_json({"error": "Run not found"}, status=404)
                    return
                target = (base_dir / subpath).resolve()
                try:
                    target.relative_to(base_dir)
                except ValueError:
                    self._send_json({"error": "Forbidden path"}, status=403)
                    return
                force_dl = qs.get("download", ["0"])[0] in ("1", "true", "yes")
                self._send_file(target, force_download=force_dl)
                return

            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:
            if not self._check_basic_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/api/trigger":
                self._send_json({"error": "Not found"}, status=404)
                return

            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                params = json.loads(body.decode("utf-8"))
            except Exception:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return

            job = jobs.start_job(cfg, params)
            self._send_json({"job": job}, status=202)

    return GalleryHandler


def create_server(cfg: Optional[AppConfig] = None, host: Optional[str] = None, port: Optional[int] = None) -> ThreadingHTTPServer:
    cfg = cfg or load_config()
    bind_host = host or cfg.web.host
    bind_port = port if port is not None else cfg.web.port
    jobs = JobRegistry()
    handler = create_handler(cfg, jobs)
    return ThreadingHTTPServer((bind_host, bind_port), handler)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Anime Birthday 9-Grid Web Gallery Server")
    parser.add_argument("--host", default=None, help="Bind host (default from config.yaml)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default from config.yaml)")
    parser.add_argument("--config", default=None, help="Path to config.yaml")
    parser.add_argument("--mock", action="store_true", help="Use isolated mock data and generation")
    args = parser.parse_args(argv)

    cfg = load_config(Path(args.config) if args.config else None)
    import uvicorn
    from anime_bday.web.app import create_app
    if args.mock:
        cfg.pipeline.data_dir = str(cfg.data_path / "_mock")
    uvicorn.run(create_app(cfg, start_background=True, mock=args.mock), host=args.host or cfg.web.host,
                port=cfg.web.port if args.port is None else args.port, workers=1,
                proxy_headers=True, forwarded_allow_ips="127.0.0.1,::1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
