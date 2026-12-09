"""Independent TDD End-to-End tests for Milestone 3 (FastAPI Web API, RBAC & Security).

Zero third-party test-client dependency: drives any ASGI FastAPI app directly via Python's
standard-library `asyncio` (no `httpx` required), including full lifespan startup/shutdown,
cookie jar handling, `Clear-Site-Data`, Fetch Metadata headers, and multipart file uploads.

Expected M3 public entry point (see docs/04_roadmap_and_collaboration.md §M3 接口契约):
- anime_bday.web.app.create_app(cfg: AppConfig | None = None, *, start_background: bool = False,
                                clock_fn=None, notifier_fn=None, mock: bool = False) -> FastAPI
- anime_bday.web.app.app (module-level default ASGI app for `uvicorn anime_bday.web.app:app --workers 1`)
- app.state exposes `db`, `scheduler`, `rebuilder` after lifespan startup.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import tempfile
import unittest
import urllib.parse
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PIL import Image

from anime_bday.auth import create_user
from anime_bday.config import AppConfig
from anime_bday.db import Database, default_checkpoints, dump_checkpoints
from anime_bday.grid_composer import ArtifactRebuilder
from anime_bday.models import CharacterInfo
from anime_bday.sync_characters import sync_index

SHANGHAI = timezone(timedelta(hours=8))


def _make_png_bytes(color: tuple[int, int, int] = (255, 140, 180), size: tuple[int, int] = (256, 256)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color)
    img.save(buf, format="PNG")
    img.close()
    return buf.getvalue()


def _write_png(path: Path, color: tuple[int, int, int] = (255, 140, 180)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = _make_png_bytes(color)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def _write_webp(path: Path, color: tuple[int, int, int] = (255, 140, 180)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    img = Image.new("RGB", (128, 128), color)
    img.save(buf, format="WEBP")
    img.close()
    raw = buf.getvalue()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def _encode_multipart(fields: dict[str, Any], files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = "----AnimeBdayBoundary7e3f9a"
    chunks: list[bytes] = []
    for name, value in fields.items():
        if value is None:
            continue
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(f"{value}\r\n".encode("utf-8"))
    for name, (filename, content, content_type) in files.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


@dataclass
class ASGIResponse:
    status_code: int
    headers: dict[str, str]
    raw_headers: list[tuple[str, str]]
    content: bytes

    def json(self) -> Any:
        return json.loads(self.content.decode("utf-8"))

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def header_values(self, name: str) -> list[str]:
        target = name.lower()
        return [v for k, v in self.raw_headers if k == target]


class ASGITestClient:
    """Minimal zero-dependency ASGI client with lifespan + cookie jar support."""

    def __init__(self, app: Any, *, scheme: str = "http", host: str = "127.0.0.1:8787") -> None:
        self.app = app
        self.scheme = scheme
        self.host = host
        self.cookies: dict[str, str] = {}
        self._loop = asyncio.new_event_loop()
        self._lifespan_in: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._lifespan_out: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._lifespan_task: asyncio.Task[Any] | None = None

    def startup(self) -> None:
        async def _start() -> None:
            scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}, "state": {}}
            self._lifespan_task = asyncio.create_task(
                self.app(scope, self._lifespan_in.get, self._lifespan_out.put)
            )
            await self._lifespan_in.put({"type": "lifespan.startup"})
            msg = await asyncio.wait_for(self._lifespan_out.get(), timeout=10.0)
            if msg["type"] == "lifespan.startup.failed":
                raise RuntimeError(f"Lifespan startup failed: {msg.get('message')}")
            assert msg["type"] == "lifespan.startup.complete"

        self._loop.run_until_complete(_start())

    def close(self) -> None:
        async def _stop() -> None:
            if self._lifespan_task is None:
                return
            await self._lifespan_in.put({"type": "lifespan.shutdown"})
            try:
                await asyncio.wait_for(self._lifespan_out.get(), timeout=10.0)
            finally:
                await asyncio.wait_for(self._lifespan_task, timeout=10.0)
                self._lifespan_task = None

        try:
            self._loop.run_until_complete(_stop())
        finally:
            self._loop.close()

    def clear_cookies(self) -> None:
        self.cookies.clear()

    def request(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        data: dict[str, Any] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        raw_body: bytes | None = None,
        headers: dict[str, str] | None = None,
        include_cookies: bool = True,
        client_ip: str = "127.0.0.1",
        omit_content_length: bool = False,
        chunk_size: int | None = None,
    ) -> ASGIResponse:
        parsed = urllib.parse.urlsplit(url)
        req_headers: dict[str, str] = {"host": self.host}
        body = b""
        if raw_body is not None:
            body = raw_body
        elif json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            req_headers["content-type"] = "application/json"
        elif files is not None:
            body, ctype = _encode_multipart(data or {}, files)
            req_headers["content-type"] = ctype
        elif data is not None:
            body = urllib.parse.urlencode(data).encode("utf-8")
            req_headers["content-type"] = "application/x-www-form-urlencoded"

        if include_cookies and self.cookies:
            req_headers["cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        for k, v in (headers or {}).items():
            req_headers[k.lower()] = v
        if body and not omit_content_length and "content-length" not in req_headers:
            req_headers["content-length"] = str(len(body))

        asgi_headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in req_headers.items()]
        host_only, _, port_str = self.host.partition(":")
        server_port = int(port_str) if port_str else (443 if self.scheme == "https" else 80)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": self.scheme,
            "path": urllib.parse.unquote(parsed.path),
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "root_path": "",
            "headers": asgi_headers,
            "client": (client_ip, 50000),
            "server": (host_only, server_port),
        }

        async def _call() -> ASGIResponse:
            offset = 0
            sent_empty = False
            status_code = 500
            raw_headers: list[tuple[str, str]] = []
            chunks: list[bytes] = []

            async def receive() -> dict[str, Any]:
                nonlocal offset, sent_empty
                if not body:
                    if not sent_empty:
                        sent_empty = True
                        return {"type": "http.request", "body": b"", "more_body": False}
                    return {"type": "http.disconnect"}
                if offset < len(body):
                    step = chunk_size if chunk_size and chunk_size > 0 else len(body)
                    part = body[offset : offset + step]
                    offset += len(part)
                    return {"type": "http.request", "body": part, "more_body": offset < len(body)}
                return {"type": "http.disconnect"}

            async def send(message: dict[str, Any]) -> None:
                nonlocal status_code, raw_headers
                if message["type"] == "http.response.start":
                    status_code = int(message["status"])
                    raw_headers = [
                        (k.decode("latin-1").lower(), v.decode("latin-1"))
                        for k, v in message.get("headers", [])
                    ]
                elif message["type"] == "http.response.body":
                    chunks.append(message.get("body", b""))

            await self.app(scope, receive, send)
            hdr_dict = {k: v for k, v in raw_headers}
            return ASGIResponse(status_code=status_code, headers=hdr_dict, raw_headers=raw_headers, content=b"".join(chunks))

        resp = self._loop.run_until_complete(_call())
        if include_cookies:
            if "cookies" in resp.headers.get("clear-site-data", "").lower():
                self.cookies.clear()
            for set_cookie in resp.header_values("set-cookie"):
                jar = SimpleCookie()
                jar.load(set_cookie)
                for name, morsel in jar.items():
                    max_age = morsel["max-age"]
                    if not morsel.value or (max_age and str(max_age) == "0"):
                        self.cookies.pop(name, None)
                    else:
                        self.cookies[name] = morsel.value
        return resp

    def get(self, url: str, **kwargs: Any) -> ASGIResponse:
        return self.request("GET", url, **kwargs)

    def head(self, url: str, **kwargs: Any) -> ASGIResponse:
        return self.request("HEAD", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> ASGIResponse:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> ASGIResponse:
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> ASGIResponse:
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> ASGIResponse:
        return self.request("DELETE", url, **kwargs)


class M3WebApiEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.fixed_now = datetime(2026, 4, 7, 10, 0, tzinfo=SHANGHAI)
        self.today_str = "2026-04-07"
        self.yesterday_str = "2026-04-06"

        env = patch.dict(
            os.environ,
            {
                "ADMIN_USER": "admin",
                "ADMIN_PASS": "admin-pass-123",
                "WEB_COOKIE_SECURE": "false",
                "SMTP_HOST": "",
                "WEBHOOK_FEISHU_URL": "",
            },
        )
        env.start()
        self.addCleanup(env.stop)

        self.cfg = AppConfig(root_dir=self.root)
        self.cfg.grid.tile_size = 256
        self.cfg.gpt_image.size = "256x256"

        from anime_bday.web.app import create_app

        self.app = create_app(self.cfg, start_background=False, clock_fn=lambda: self.fixed_now, mock=True)
        self.client = ASGITestClient(self.app)
        self.client.startup()
        self.addCleanup(self.client.close)

        self.db: Database = self.app.state.db
        self._seed_fixture_data()

    def _seed_fixture_data(self) -> None:
        stamp = self.fixed_now.isoformat()
        with self.db.connection() as conn:
            self.member_id = create_user(conn, "friend1", "friend-pass-123", "member", stamp)

        sync_index(
            self.db,
            [
                CharacterInfo("anilist", "9001", "Frieren", name_zh="芙莉莲", series_zh="葬送的芙莉莲", birthday_month=4, birthday_day=7, gender="Female", favourites=25000),
                CharacterInfo("anilist", "9002", "Fern", name_zh="菲伦", series_zh="葬送的芙莉莲", birthday_month=4, birthday_day=7, gender="Female", favourites=12000),
                CharacterInfo("anilist", "9003", "Yesterday Girl", name_zh="昨日寿星", series_zh="昨日作品", birthday_month=4, birthday_day=6, gender="Female", favourites=18000),
            ],
        )
        # Write a local avatar for 9001
        _write_webp(self.cfg.data_path / "avatars/anilist_9001.webp")
        with self.db.connection() as conn:
            conn.execute("UPDATE characters SET avatar_path='avatars/anilist_9001.webp', zh_enriched=1 WHERE anilist_id=9001")
            self.today_char_id = conn.execute("SELECT id FROM characters WHERE anilist_id=9001").fetchone()[0]
            self.today_char2_id = conn.execute("SELECT id FROM characters WHERE anilist_id=9002").fetchone()[0]
            self.yesterday_char_id = conn.execute("SELECT id FROM characters WHERE anilist_id=9003").fetchone()[0]

        # Seed 3 runs:
        # 1) Today's published run (panels 0..7 public, 8 members, 9 hidden)
        self.pub_run_id = self._seed_full_run(
            "2026-04-07_frieren_pub",
            character_id=self.today_char_id,
            date_str=self.today_str,
            mmdd="04-07",
            published=1,
            panel_vis={8: "members", 9: "hidden"},
        )
        # 2) Today's unpublished draft run for SAME character (must stay hidden from guest & member!)
        self.draft_run_id = self._seed_full_run(
            "2026-04-07_frieren_draft",
            character_id=self.today_char_id,
            date_str=self.today_str,
            mmdd="04-07",
            published=0,
            mode="manual",
        )
        # 3) Yesterday's published run (visible to member/admin, forbidden to guest!)
        self.old_run_id = self._seed_full_run(
            "2026-04-06_yesterday_pub",
            character_id=self.yesterday_char_id,
            date_str=self.yesterday_str,
            mmdd="04-06",
            published=1,
        )

    def _seed_full_run(
        self,
        run_id: str,
        *,
        character_id: int,
        date_str: str,
        mmdd: str,
        published: int,
        mode: str = "auto",
        panel_vis: dict[int, str] | None = None,
    ) -> str:
        run_dir = self.cfg.data_path / "runs" / run_id
        _write_png(run_dir / "references/ref_01.png", (90, 90, 200))
        cp = default_checkpoints()
        stamp = self.fixed_now.isoformat()
        cov_d = _write_png(run_dir / "cover/cover.png", (255, 190, 210))
        cov_td = _write_webp(run_dir / "thumbs/cover.webp", (255, 190, 210))
        cp["cover"].update(verified=True, version=1, image_sha256=cov_d, thumb_sha256=cov_td, confirmed_version=1)

        panel_vis = panel_vis or {}
        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,cover_confirmed,published,theme_summary_zh,social_copy_zh,
                                    references_json,checkpoints_json,created_at,updated_at)
                   VALUES(?,?,?,?,'classic_cel',?,'codex-mock','completed',1,?,
                          '生日主题','生日快乐文案 #二次元', '["references/ref_01.png"]', ?, ?, ?)""",
                (run_id, character_id, date_str, mmdd, mode, published, dump_checkpoints(cp), stamp, stamp),
            )
            cov_vis = panel_vis.get(0, "public") if published else "hidden"
            conn.execute(
                """INSERT INTO panels(run_id,panel_index,time_label,title_zh,image_path,thumb_path,
                                      visibility,scheduled_visibility,status,version,updated_at)
                   VALUES(?,0,'COVER','封面','cover/cover.png','thumbs/cover.webp',?,?,'mock',1,?)""",
                (run_id, cov_vis, panel_vis.get(0, "public"), stamp),
            )
            for i in range(1, 10):
                d = _write_png(run_dir / f"panels/panel_{i:02d}.png", (20 * i, 120, 255 - 20 * i))
                td = _write_webp(run_dir / f"thumbs/panel_{i:02d}.webp", (20 * i, 120, 255 - 20 * i))
                cp["panels"][str(i)] = {"version": 1, "cover_version": 1, "image_sha256": d, "thumb_sha256": td}
                target_vis = panel_vis.get(i, "public")
                actual_vis = target_vis if published else "hidden"
                conn.execute(
                    """INSERT INTO panels(run_id,panel_index,time_label,title_zh,image_path,thumb_path,
                                          visibility,scheduled_visibility,status,version,updated_at)
                       VALUES(?,?,?,'分镜',?,?,?,?,'mock',1,?)""",
                    (run_id, i, f"{7+i:02d}:30", f"panels/panel_{i:02d}.png", f"thumbs/panel_{i:02d}.webp", actual_vis, target_vis, stamp),
                )
            conn.execute("UPDATE runs SET checkpoints_json=? WHERE id=?", (dump_checkpoints(cp), run_id))

        ArtifactRebuilder(self.db).rebuild_run(run_id)
        return run_id

    def _login(self, username: str, password: str) -> ASGIResponse:
        resp = self.client.post(
            "/api/auth/login",
            json_body={"username": username, "password": password},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp

    # ------------------------------------------------------------------
    # 1. Security Headers, Fetch Metadata CSRF, Cookies & Auth Lifecycle
    # ------------------------------------------------------------------
    def test_security_headers_fetch_metadata_csrf_and_auth_lifecycle(self) -> None:
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["today"], self.today_str)
        self.assertEqual(health.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(health.headers.get("referrer-policy"), "strict-origin-when-cross-origin")
        self.assertEqual(health.headers.get("x-frame-options"), "DENY")
        self.assertEqual(health.headers.get("cross-origin-opener-policy"), "same-origin-allow-popups")
        self.assertEqual(health.headers.get("cross-origin-resource-policy"), "same-origin")
        self.assertIn("camera=()", health.headers.get("permissions-policy", ""))
        csp = health.headers.get("content-security-policy", "")
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertIn("base-uri 'none'", csp)
        vary = health.headers.get("vary", "")
        self.assertIn("Sec-Fetch-Site", vary)

        # Public presets contract
        presets_resp = self.client.get("/api/presets")
        self.assertEqual(presets_resp.status_code, 200)
        self.assertEqual(len(presets_resp.json()["presets"]), 6)

        # Cross-site POST MUST be blocked with 403 by Fetch Metadata BEFORE auth!
        csrf_block = self.client.post(
            "/api/requests/generate",
            json_body={"character_id": self.today_char2_id},
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"},
        )
        self.assertEqual(csrf_block.status_code, 403)
        self.assertIn("error", csrf_block.json())

        # Guest /api/auth/me
        me_guest = self.client.get("/api/auth/me")
        self.assertEqual(me_guest.status_code, 200)
        self.assertEqual(me_guest.json()["role"], "guest")
        self.assertFalse(me_guest.json()["authenticated"])

        # Login -> sets bday_session cookie -> /api/auth/me returns member
        self._login("friend1", "friend-pass-123")
        self.assertIn("bday_session", self.client.cookies)
        me_member = self.client.get("/api/auth/me")
        self.assertEqual(me_member.json()["role"], "member")
        self.assertTrue(me_member.json()["authenticated"])

        # Missing Sec-Fetch-Site with session cookie + evil Origin -> 403
        evil_origin = self.client.post(
            "/api/requests/generate",
            json_body={"character_id": self.today_char2_id},
            headers={"Origin": "https://attacker.invalid"},
        )
        self.assertEqual(evil_origin.status_code, 403)

        # Logout -> clears cookie + Clear-Site-Data header
        out = self.client.post("/api/auth/logout", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(out.status_code, 200)
        csd = out.headers.get("clear-site-data", "")
        for directive in ('"cookies"', '"storage"', '"cache"'):
            self.assertIn(directive, csd)
        self.assertEqual(self.client.get("/api/auth/me").json()["role"], "guest")

    def test_https_cookie_uses_host_prefix_and_login_rate_limits_abuse(self) -> None:
        from anime_bday.web.app import create_app

        with patch.dict(os.environ, {"WEB_COOKIE_SECURE": "true"}):
            secure_cfg = AppConfig(root_dir=self.root)
            secure_cfg.web.cookie_secure = True
            secure_app = create_app(secure_cfg, start_background=False, clock_fn=lambda: self.fixed_now, mock=True)
            cli = ASGITestClient(secure_app, scheme="https", host="bday.example.org")
            cli.startup()
            self.addCleanup(cli.close)

            ok = cli.post(
                "/api/auth/login",
                json_body={"username": "admin", "password": "admin-pass-123"},
                headers={"Sec-Fetch-Site": "same-origin"},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertIn("__Host-session", cli.cookies)
            set_cookie = " ".join(ok.header_values("set-cookie"))
            self.assertIn("Secure", set_cookie)
            self.assertIn("HttpOnly", set_cookie)

            # Repeated rapid failed login attempts must eventually hit 429 to protect 1c2g scrypt RAM
            statuses = []
            for _ in range(20):
                r = cli.post(
                    "/api/auth/login",
                    json_body={"username": "admin", "password": "wrong-password"},
                    headers={"Sec-Fetch-Site": "same-origin"},
                    include_cookies=False,
                )
                statuses.append(r.status_code)
                if r.status_code == 429:
                    break
            self.assertIn(429, statuses, f"Expected login rate limit 429 under burst abuse, got {statuses}")

    # ------------------------------------------------------------------
    # 2. Strict Guest Isolation & Zero Original / ZIP Leakage
    # ------------------------------------------------------------------
    def test_guest_strict_today_only_public_thumbnails_and_403_on_all_originals(self) -> None:
        # Home: only today's published run, never yesterday or unpublished draft
        home = self.client.get("/api/home")
        self.assertEqual(home.status_code, 200)
        home_data = home.json()
        run_ids = {item["run_id"] for item in home_data.get("featured", []) + home_data.get("gallery", [])}
        self.assertEqual(run_ids, {self.pub_run_id})
        for card in home_data.get("featured", []) + home_data.get("gallery", []):
            self.assertFalse(card.get("download_urls"))

        # Birthdays: today allowed, non-today 403
        self.assertEqual(self.client.get("/api/birthdays").status_code, 200)
        self.assertEqual(self.client.get("/api/birthdays?date=04-07").status_code, 200)
        non_today = self.client.get("/api/birthdays?date=04-06")
        self.assertEqual(non_today.status_code, 403)
        self.assertEqual(non_today.json()["error"]["code"], "FORBIDDEN_GUEST_DATE")

        # Character detail: yesterday's character 403; today's shows only public panels (0..7), no draft, no refs
        self.assertEqual(self.client.get(f"/api/characters/{self.yesterday_char_id}").status_code, 403)
        detail = self.client.get(f"/api/characters/{self.today_char_id}")
        self.assertEqual(detail.status_code, 200)
        body = detail.json()
        self.assertEqual([r["id"] for r in body["runs"]], [self.pub_run_id])
        active = body["active_run"]
        self.assertEqual(active["id"], self.pub_run_id)
        panel_indices = [p["panel_index"] for p in active["panels"]]
        self.assertEqual(panel_indices, list(range(8)))
        self.assertNotIn(8, panel_indices)
        self.assertNotIn(9, panel_indices)
        # Media URLs include ?v= cache-busting param
        self.assertIn("?v=", active["panels"][1]["thumb_url"])

        # Explicit draft run_id cannot be viewed by guest
        draft_try = self.client.get(f"/api/characters/{self.today_char_id}?run_id={self.draft_run_id}")
        self.assertIn(draft_try.status_code, (403, 404))

        # Media endpoints: public avatar & today's public thumbs -> 200 + private, no-store
        self.assertEqual(self.client.get("/api/media/avatars/9001.webp").status_code, 200)
        pub_thumb = self.client.get(f"/api/media/runs/{self.pub_run_id}/thumb/1")
        self.assertEqual(pub_thumb.status_code, 200)
        self.assertIn("no-store", pub_thumb.headers.get("cache-control", ""))
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/grid-thumb/clean").status_code, 200)

        # Forbidden thumbnails for guest: members panel, hidden panel, draft run, yesterday's run
        for path in (
            f"/api/media/runs/{self.pub_run_id}/thumb/8",
            f"/api/media/runs/{self.pub_run_id}/thumb/9",
            f"/api/media/runs/{self.draft_run_id}/thumb/1",
            f"/api/media/runs/{self.old_run_id}/thumb/1",
            f"/api/media/runs/{self.old_run_id}/grid-thumb/clean",
        ):
            with self.subTest(forbidden_thumb=path):
                self.assertEqual(self.client.get(path).status_code, 403)

        # ALL original PNGs, HD grids, ZIP bundles, and refs MUST be 403 for guest (with or without ?download=1)
        for path in (
            f"/api/media/runs/{self.pub_run_id}/original/1",
            f"/api/media/runs/{self.pub_run_id}/original/1?download=1",
            f"/api/media/runs/{self.pub_run_id}/grid/clean",
            f"/api/media/runs/{self.pub_run_id}/grid/poster?download=1",
            f"/api/media/runs/{self.pub_run_id}/bundle",
            f"/api/media/runs/{self.pub_run_id}/bundle?scope=admin",
            f"/api/media/runs/{self.pub_run_id}/ref/ref_01.png",
        ):
            with self.subTest(forbidden_original=path):
                self.assertEqual(self.client.get(path).status_code, 403)

    # ------------------------------------------------------------------
    # 3. Member Access, Subscriptions, Unsubscribe & Request Queue
    # ------------------------------------------------------------------
    def test_member_downloads_subscriptions_and_requests(self) -> None:
        self._login("friend1", "friend-pass-123")

        # Member can browse non-today birthdays and yesterday's runs, but NOT unpublished drafts
        self.assertEqual(self.client.get("/api/birthdays?date=04-06").status_code, 200)
        home_ids = {item["run_id"] for item in self.client.get("/api/home").json()["gallery"]}
        self.assertEqual(home_ids, {self.pub_run_id, self.old_run_id})

        # Member sees public + members panels (0..8), NOT hidden panel 9
        detail = self.client.get(f"/api/characters/{self.today_char_id}").json()
        self.assertEqual([r["id"] for r in detail["runs"]], [self.pub_run_id])
        self.assertEqual([p["panel_index"] for p in detail["active_run"]["panels"]], list(range(9)))

        # Original PNG & ZIP allowed for visible panels; hidden panel & admin bundle & draft forbidden
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/original/8").status_code, 200)
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/original/9").status_code, 403)
        self.assertEqual(self.client.get(f"/api/media/runs/{self.draft_run_id}/thumb/1").status_code, 403)
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/bundle?scope=admin").status_code, 403)

        bundle = self.client.get(f"/api/media/runs/{self.pub_run_id}/bundle")
        self.assertEqual(bundle.status_code, 200)
        self.assertIn("attachment", bundle.headers.get("content-disposition", ""))
        with zipfile.ZipFile(io.BytesIO(bundle.content), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("panels/panel_08.png", names)
            self.assertNotIn("panels/panel_09.png", names)

        # Admin endpoints forbidden for member
        self.assertEqual(self.client.get("/api/admin/users").status_code, 403)

        # Email subscription bind + cross-site navigate unsubscribe
        sub_put = self.client.put(
            "/api/me/subscription",
            json_body={"email": "friend1@example.org", "nickname": "朋友一", "is_active": True},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(sub_put.status_code, 200)
        self.assertTrue(self.client.get("/api/me/subscription").json()["is_active"])
        with self.db.connection() as conn:
            token = conn.execute("SELECT unsubscribe_token FROM email_subscribers WHERE email='friend1@example.org'").fetchone()[0]

        # Cross-site top-level navigation to /api/unsubscribe MUST succeed (email link click!)
        unsub = self.client.get(
            f"/api/unsubscribe?token={urllib.parse.quote(token)}",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
            include_cookies=False,
        )
        self.assertEqual(unsub.status_code, 200)
        self.assertFalse(self.client.get("/api/me/subscription").json()["is_active"])

        # Member requests: generate + duplicate 409 + redraw visible 201 + redraw hidden 403
        g1 = self.client.post(
            "/api/requests/generate",
            json_body={"character_id": self.today_char2_id, "style_preset": "watercolor_soft", "comment": "想要水彩"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(g1.status_code, 201)
        g_dup = self.client.post(
            "/api/requests/generate",
            json_body={"character_id": self.today_char2_id, "style_preset": "classic_cel", "comment": "重复"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(g_dup.status_code, 409)

        r_ok = self.client.post(
            "/api/requests/redraw",
            json_body={"run_id": self.pub_run_id, "panel_index": 3, "comment": "重画蛋糕"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(r_ok.status_code, 201)
        r_hidden = self.client.post(
            "/api/requests/redraw",
            json_body={"run_id": self.pub_run_id, "panel_index": 9, "comment": "不应看到隐藏图"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(r_hidden.status_code, 403)
        self.assertGreaterEqual(len(self.client.get("/api/requests/mine").json()["requests"]), 2)
        self.assertEqual(self.client.get("/api/jobs").status_code, 200)

    # ------------------------------------------------------------------
    # 4. Admin Manual Two-Gate Approval, Redraw Auto-Hide & Zero-Leak Visibility
    # ------------------------------------------------------------------
    def test_admin_manual_two_gate_approval_with_revision_and_draft_hiding(self) -> None:
        self._login("admin", "admin-pass-123")
        scheduler = self.app.state.scheduler

        # 1) Create manual run -> Stage A pauses at awaiting_cover_confirm
        create_resp = self.client.post(
            "/api/admin/runs",
            json_body={
                "character_id": self.today_char2_id,
                "date_str": self.today_str,
                "style_preset": "classic_cel",
                "mode": "manual",
                "include_cover_in_grid": False,
                "mock": True,
            },
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(create_resp.status_code, 202)
        rid = create_resp.json()["run_id"]
        self.assertTrue(scheduler.run_next_job())

        detail_a = self.client.get(f"/api/characters/{self.today_char2_id}?run_id={rid}").json()["active_run"]
        self.assertEqual(detail_a["status"], "awaiting_cover_confirm")

        # 2) Confirm cover -> Stage B completes 9/9 panels, remains draft (published=0)
        confirm_resp = self.client.post(
            f"/api/admin/runs/{rid}/confirm-cover",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(confirm_resp.status_code, 202)
        self.assertTrue(scheduler.run_next_job())

        # Unapproved manual run MUST NOT publish-now (409)
        early_pub = self.client.post(f"/api/admin/runs/{rid}/publish-now", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(early_pub.status_code, 409)

        # Fetch draft revision, then hide panel 9 in draft (invalidating old revision!)
        draft_before = self.client.get(f"/api/characters/{self.today_char2_id}?run_id={rid}").json()["active_run"]
        old_rev = draft_before["revision"]
        self.assertEqual(draft_before["status"], "completed")
        self.assertFalse(draft_before["published"])

        hide_p9 = self.client.patch(
            f"/api/admin/runs/{rid}/panels/9/visibility",
            json_body={"scheduled_visibility": "hidden"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(hide_p9.status_code, 200)

        # Approving with stale revision MUST fail with 409
        stale_approve = self.client.post(
            f"/api/admin/runs/{rid}/approve-publication",
            json_body={"revision": old_rev},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(stale_approve.status_code, 409)

        # Fetch fresh revision & approve -> publishes immediately for today with 8 panels visible!
        new_rev = self.client.get(f"/api/characters/{self.today_char2_id}?run_id={rid}").json()["active_run"]["revision"]
        self.assertNotEqual(new_rev, old_rev)
        approved = self.client.post(
            f"/api/admin/runs/{rid}/approve-publication",
            json_body={"revision": new_rev},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(approved.status_code, 200)
        self.assertTrue(approved.json()["published"])
        self.assertTrue(approved.json()["publish_approved_at"])

        # Idempotent publish-now on already-published run returns 200
        self.assertEqual(
            self.client.post(f"/api/admin/runs/{rid}/publish-now", headers={"Sec-Fetch-Site": "same-origin"}).status_code,
            200,
        )

        # Guest now sees panels 0..8 and gets 403 on hidden panel 9
        self.client.clear_cookies()
        self.assertEqual(self.client.get(f"/api/media/runs/{rid}/thumb/8").status_code, 200)
        self.assertEqual(self.client.get(f"/api/media/runs/{rid}/thumb/9").status_code, 403)

    def test_published_redraw_auto_hides_panel_uploads_ref_completes_request_and_stays_online(self) -> None:
        scheduler = self.app.state.scheduler
        # Member submits redraw request on panel 3
        self._login("friend1", "friend-pass-123")
        req_id = self.client.post(
            "/api/requests/redraw",
            json_body={"run_id": self.pub_run_id, "panel_index": 3, "comment": "双手捧草莓蛋糕"},
            headers={"Sec-Fetch-Site": "same-origin"},
        ).json()["request"]["id"]

        # Admin adopts & triggers redraw with uploaded reference PNG
        self._login("admin", "admin-pass-123")
        redraw_resp = self.client.post(
            f"/api/admin/runs/{self.pub_run_id}/redraw",
            data={"panel_index": "3", "prompt": "Holding strawberry cake with both hands", "request_id": str(req_id)},
            files={"upload_ref": ("extra_ref.png", _make_png_bytes((20, 220, 120)), "image/png")},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(redraw_resp.status_code, 202)

        # Second concurrent redraw on same panel 3 -> 409 RUN_BUSY
        dup_redraw = self.client.post(
            f"/api/admin/runs/{self.pub_run_id}/redraw",
            data={"panel_index": "3", "prompt": "Another redraw"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(dup_redraw.status_code, 409)

        # Deleting run while job is queued -> 409 RUN_BUSY
        self.assertEqual(
            self.client.delete(f"/api/admin/runs/{self.pub_run_id}", headers={"Sec-Fetch-Site": "same-origin"}).status_code,
            409,
        )

        # Immediately after enqueue: panel 3 is hidden (403 for guest), while rest of run stays published!
        self.client.clear_cookies()
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/thumb/3").status_code, 403)
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/thumb/1").status_code, 200)

        # Execute redraw job -> panel 3 archived to previous/, new image stays HIDDEN until admin unhides, request -> completed!
        self.assertTrue(scheduler.run_next_job())
        run_dir = self.cfg.data_path / "runs" / self.pub_run_id
        self.assertTrue((run_dir / "previous/panel_03_1.png").exists())
        self.assertTrue(any(p.name.startswith("upload_") for p in (run_dir / "references").glob("*.png")))
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/thumb/3").status_code, 403)
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT status FROM generation_requests WHERE id=?", (req_id,)).fetchone()[0], "completed")

        # Admin reviews & unhides panel 3 -> guest can view panel 3 again!
        self._login("admin", "admin-pass-123")
        unhide = self.client.patch(
            f"/api/admin/runs/{self.pub_run_id}/panels/3/visibility",
            json_body={"visibility": "public"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(unhide.status_code, 200)
        self.client.clear_cookies()
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/thumb/3").status_code, 200)

        # Admin cleans up previous/ archive
        self._login("admin", "admin-pass-123")
        cleanup = self.client.post("/api/admin/storage/cleanup", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(cleanup.status_code, 200)
        self.assertGreaterEqual(cleanup.json()["deleted_files"], 1)
        self.assertFalse((run_dir / "previous/panel_03_1.png").exists())

    def test_visibility_tightening_revokes_stale_artifacts_on_rebuild_failure_and_recovers(self) -> None:
        self._login("admin", "admin-pass-123")

        # Simulate rebuild failure while tightening panel 2 from public -> hidden
        with patch.object(ArtifactRebuilder, "rebuild_run", side_effect=RuntimeError("Disk full")):
            resp = self.client.patch(
                f"/api/admin/runs/{self.pub_run_id}/panels/2/visibility",
                json_body={"visibility": "hidden"},
                headers={"Sec-Fetch-Site": "same-origin"},
            )
            # Even if rebuild failed, visibility update & pointer invalidation MUST already be committed!
            self.assertIn(resp.status_code, (200, 500, 503))

        # Guest & member get 403 on hidden panel 2 and 404 on invalidated grid/bundle (NEVER stale file!)
        self.client.clear_cookies()
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/thumb/2").status_code, 403)
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/grid-thumb/clean").status_code, 404)

        self._login("friend1", "friend-pass-123")
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/original/2").status_code, 403)
        self.assertEqual(self.client.get(f"/api/media/runs/{self.pub_run_id}/bundle").status_code, 404)

        # Admin triggers decoupled manual rebuild -> recovers cleanly and ZIP excludes panel_02.png
        self._login("admin", "admin-pass-123")
        rebuilt = self.client.post(
            f"/api/admin/runs/{self.pub_run_id}/rebuild-artifacts",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(rebuilt.status_code, 200)
        self.assertEqual(rebuilt.json()["artifacts_dirty"], 0)

        self._login("friend1", "friend-pass-123")
        bundle = self.client.get(f"/api/media/runs/{self.pub_run_id}/bundle")
        self.assertEqual(bundle.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(bundle.content), "r") as zf:
            self.assertNotIn("panels/panel_02.png", set(zf.namelist()))

    def test_admin_social_copy_patch_ordering_scheduler_users_and_system_endpoints(self) -> None:
        self._login("admin", "admin-pass-123")

        # 1) Editing ONLY social_copy_zh keeps ZIP path & SHA-256 unchanged
        run_dir = self.cfg.data_path / "runs" / self.pub_run_id
        with self.db.connection() as conn:
            zip_before = conn.execute("SELECT bundle_members_zip_path FROM runs WHERE id=?", (self.pub_run_id,)).fetchone()[0]
        sha_before = hashlib.sha256((run_dir / zip_before).read_bytes()).hexdigest()

        patch_copy = self.client.patch(
            f"/api/admin/runs/{self.pub_run_id}",
            json_body={"social_copy_zh": "更新后的完整社媒文案\n#葬送的芙莉莲 #生日快乐"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(patch_copy.status_code, 200)
        with self.db.connection() as conn:
            row = conn.execute("SELECT social_copy_zh, bundle_members_zip_path FROM runs WHERE id=?", (self.pub_run_id,)).fetchone()
        self.assertEqual(row["bundle_members_zip_path"], zip_before)
        self.assertEqual(hashlib.sha256((run_dir / row["bundle_members_zip_path"]).read_bytes()).hexdigest(), sha_before)

        # 2) Birthday manual ordering & reset
        put_ord = self.client.put(
            "/api/admin/birthdays/04-07/order",
            json_body={"character_ids": [self.today_char2_id, self.today_char_id]},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(put_ord.status_code, 200)
        order_ids = [c["id"] for c in self.client.get("/api/admin/birthdays/04-07/order").json()["characters"]]
        self.assertEqual(order_ids, [self.today_char2_id, self.today_char_id])

        self.assertEqual(
            self.client.put(
                "/api/admin/birthdays/04-07/order",
                json_body={"reset": True},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )
        reset_ids = [c["id"] for c in self.client.get("/api/admin/birthdays/04-07/order").json()["characters"]]
        self.assertEqual(reset_ids, [self.today_char_id, self.today_char2_id])

        # 3) Scheduler settings & dry-run
        self.assertEqual(self.client.get("/api/admin/scheduler").status_code, 200)
        self.assertEqual(
            self.client.put(
                "/api/admin/scheduler",
                json_body={"lead_days": 0, "top_z": 2, "run_time": "02:30", "notify_time": "08:30"},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )
        dry = self.client.post(
            "/api/admin/scheduler/run-now",
            json_body={"dry_run": True},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(dry.status_code, 200)

        # 4) Users & Subscribers CRUD + System status + Delete idle draft run
        created_u = self.client.post(
            "/api/admin/users",
            json_body={"username": "friend2", "password": "pw-friend2", "role": "member"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertIn(created_u.status_code, (200, 201))
        u2_id = created_u.json()["user"]["id"]
        self.assertEqual(
            self.client.patch(
                f"/api/admin/users/{u2_id}",
                json_body={"is_active": False},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )
        self.assertGreaterEqual(len(self.client.get("/api/admin/users").json()["users"]), 3)

        sub_add = self.client.post(
            "/api/admin/subscribers",
            json_body={"email": "manual@example.org", "nickname": "手动添加"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertIn(sub_add.status_code, (200, 201))
        sub_id = sub_add.json()["subscriber"]["id"]
        self.assertEqual(
            self.client.delete(f"/api/admin/subscribers/{sub_id}", headers={"Sec-Fetch-Site": "same-origin"}).status_code,
            200,
        )

        self.assertEqual(self.client.get("/api/admin/system").status_code, 200)
        self.assertEqual(
            self.client.post(
                "/api/admin/test-notify",
                json_body={"channel": "webhook"},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )

        # Delete idle draft run removes DB row & directory
        draft_dir = self.cfg.data_path / "runs" / self.draft_run_id
        self.assertTrue(draft_dir.exists())
        self.assertEqual(
            self.client.delete(f"/api/admin/runs/{self.draft_run_id}", headers={"Sec-Fetch-Site": "same-origin"}).status_code,
            200,
        )
        self.assertFalse(draft_dir.exists())

    # ------------------------------------------------------------------
    # 9. Hardening Regressions (Proxy Origin, LoginLimit, 413, 503, HEAD, 409)
    # ------------------------------------------------------------------
    def test_reverse_proxy_https_same_origin_and_per_ip_login_rate_limiting(self) -> None:
        from anime_bday.web.app import create_app

        # Build an app with WEB_COOKIE_SECURE=true behind local HTTP reverse proxy
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(root_dir=Path(tmp))
            cfg.web.cookie_secure = True
            secure_app = create_app(cfg, start_background=False, clock_fn=lambda: self.fixed_now, mock=True)
            proxy_client = ASGITestClient(secure_app, scheme="http", host="Bday.Example.Org")
            proxy_client.startup()
            try:
                # Login sets __Host-session cookie
                login_resp = proxy_client.post(
                    "/api/auth/login",
                    json_body={"username": "admin", "password": "admin-pass-123"},
                    headers={"Origin": "https://bday.example.org"},
                    client_ip="198.51.100.10",
                )
                self.assertEqual(login_resp.status_code, 200, login_resp.text)
                self.assertIn("__Host-session", proxy_client.cookies)

                # Cookie-authenticated write WITHOUT Sec-Fetch-Site over HTTP proxy with HTTPS Origin -> allowed
                ok1 = proxy_client.post(
                    "/api/admin/scheduler/run-now",
                    json_body={"dry_run": True},
                    headers={"Origin": "https://bday.example.org"},
                    client_ip="198.51.100.10",
                )
                self.assertEqual(ok1.status_code, 200, ok1.text)

                # Explicit default :443 port matches implicit HTTPS Host
                ok2 = proxy_client.post(
                    "/api/admin/scheduler/run-now",
                    json_body={"dry_run": True},
                    headers={"Origin": "https://bday.example.org:443"},
                    client_ip="198.51.100.10",
                )
                self.assertEqual(ok2.status_code, 200, ok2.text)

                # Wrong scheme (http) or non-matching port (:8443) -> 403 FORBIDDEN_ORIGIN
                bad_scheme = proxy_client.post(
                    "/api/admin/scheduler/run-now",
                    json_body={"dry_run": True},
                    headers={"Origin": "http://bday.example.org"},
                    client_ip="198.51.100.10",
                )
                self.assertEqual(bad_scheme.status_code, 403)
                self.assertEqual(bad_scheme.json()["error"]["code"], "FORBIDDEN_ORIGIN")

                bad_port = proxy_client.post(
                    "/api/admin/scheduler/run-now",
                    json_body={"dry_run": True},
                    headers={"Origin": "https://bday.example.org:8443"},
                    client_ip="198.51.100.10",
                )
                self.assertEqual(bad_port.status_code, 403)
                self.assertEqual(bad_port.json()["error"]["code"], "FORBIDDEN_ORIGIN")
            finally:
                proxy_client.close()

        # LoginLimit: 10 consecutive successful logins from same IP do NOT rate-limit
        for _ in range(10):
            resp = self.client.post(
                "/api/auth/login",
                json_body={"username": "admin", "password": "admin-pass-123"},
                headers={"Sec-Fetch-Site": "same-origin"},
                client_ip="198.51.100.20",
            )
            self.assertEqual(resp.status_code, 200)

        # Busy scrypt slot returns 429 LOGIN_RATE_LIMIT without consuming failure quota
        self.assertTrue(self.app.state.login_limit.slot.acquire(blocking=False))
        try:
            busy = self.client.post(
                "/api/auth/login",
                json_body={"username": "admin", "password": "wrong"},
                headers={"Sec-Fetch-Site": "same-origin"},
                client_ip="203.0.113.5",
            )
            self.assertEqual(busy.status_code, 429)
            self.assertEqual(busy.json()["error"]["code"], "LOGIN_RATE_LIMIT")
        finally:
            self.app.state.login_limit.slot.release()

        # 8 bad attempts from attacker IP return 401; 9th returns 429 LOGIN_RATE_LIMIT
        for i in range(8):
            bad = self.client.post(
                "/api/auth/login",
                json_body={"username": "admin", "password": f"wrong-{i}"},
                headers={"Sec-Fetch-Site": "same-origin"},
                client_ip="203.0.113.5",
            )
            self.assertEqual(bad.status_code, 401)
            self.assertEqual(bad.json()["error"]["code"], "INVALID_CREDENTIALS")

        blocked = self.client.post(
            "/api/auth/login",
            json_body={"username": "admin", "password": "admin-pass-123"},
            headers={"Sec-Fetch-Site": "same-origin"},
            client_ip="203.0.113.5",
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["error"]["code"], "LOGIN_RATE_LIMIT")

        # Another real client IP is completely unaffected
        other_ip = self.client.post(
            "/api/auth/login",
            json_body={"username": "admin", "password": "admin-pass-123"},
            headers={"Sec-Fetch-Site": "same-origin"},
            client_ip="198.51.100.99",
        )
        self.assertEqual(other_ip.status_code, 200)

    def test_request_body_size_limits_content_length_and_chunked_streaming(self) -> None:
        self._login("admin", "admin-pass-123")
        oversize_json = json.dumps({"theme_summary_zh": "x" * (140 * 1024)}).encode("utf-8")

        # 1) Content-Length > 128 KiB on normal JSON route -> 413 TOO_LARGE
        cl_resp = self.client.patch(
            f"/api/admin/runs/{self.pub_run_id}",
            raw_body=oversize_json,
            headers={"Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"},
        )
        self.assertEqual(cl_resp.status_code, 413)
        self.assertEqual(cl_resp.json()["error"]["code"], "TOO_LARGE")

        # 2) Chunked streaming > 128 KiB without Content-Length -> identical 413 TOO_LARGE (never 500)
        chunked_resp = self.client.patch(
            f"/api/admin/runs/{self.pub_run_id}",
            raw_body=oversize_json,
            headers={"Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"},
            omit_content_length=True,
            chunk_size=16 * 1024,
        )
        self.assertEqual(chunked_resp.status_code, 413)
        self.assertEqual(chunked_resp.json()["error"]["code"], "TOO_LARGE")

        # 3) Non-redraw route cannot abuse multipart/form-data to bypass the 128 KiB cap
        non_upload_mp = self.client.post(
            "/api/admin/scheduler/run-now",
            raw_body=b"a" * (200 * 1024),
            headers={"Sec-Fetch-Site": "same-origin", "Content-Type": "multipart/form-data; boundary=abc"},
        )
        self.assertEqual(non_upload_mp.status_code, 413)
        self.assertEqual(non_upload_mp.json()["error"]["code"], "TOO_LARGE")

        # 4) Redraw route allows uppercase MULTIPART/FORM-DATA > 128 KiB (within 10 MiB + 128 KiB)
        # Generate a PNG slightly larger than 128 KiB (random bytes compressed won't shrink below 128 KiB)
        rng_img = Image.frombytes("RGB", (320, 320), os.urandom(320 * 320 * 3))
        buf = io.BytesIO()
        rng_img.save(buf, format="PNG")
        rng_img.close()
        big_png = buf.getvalue()
        self.assertGreater(len(big_png), 128 * 1024)

        body, ctype = _encode_multipart(
            {"panel_index": "4", "prompt": "re-draw with big ref", "ref_paths_json": '["references/ref_01.png"]'},
            {"upload_ref": ("big_ref.png", big_png, "image/png")},
        )
        upper_ctype = ctype.replace("multipart/form-data", "MULTIPART/FORM-DATA")
        redraw_ok = self.client.post(
            f"/api/admin/runs/{self.pub_run_id}/redraw",
            raw_body=body,
            headers={"Sec-Fetch-Site": "same-origin", "Content-Type": upper_ctype},
        )
        self.assertEqual(redraw_ok.status_code, 202, redraw_ok.text)

        # 5) Redraw route exceeding 10 MiB + 128 KiB -> 413 TOO_LARGE
        too_big = self.client.post(
            f"/api/admin/runs/{self.pub_run_id}/redraw",
            raw_body=b"",
            headers={
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "multipart/form-data; boundary=x",
                "Content-Length": str(11 * 1024 * 1024),
            },
        )
        self.assertEqual(too_big.status_code, 413)
        self.assertEqual(too_big.json()["error"]["code"], "TOO_LARGE")

    def test_visibility_503_contract_uses_app_rebuilder_and_publish_now_conflict(self) -> None:
        self._login("admin", "admin-pass-123")
        real_rebuilder = self.app.state.rebuilder

        class _FailingRebuilder:
            def rebuild_run(self, run_id: str) -> dict[str, Any]:
                raise RuntimeError("Simulated I/O error")

        class _DirtyRebuilder:
            def rebuild_run(self, run_id: str) -> dict[str, Any]:
                return {"run_id": run_id, "artifacts_dirty": 1}

        # 1) Failing app.state.rebuilder -> 503 ARTIFACT_REBUILD_FAILED with retry_url
        self.app.state.rebuilder = _FailingRebuilder()
        try:
            fail_resp = self.client.patch(
                f"/api/admin/runs/{self.pub_run_id}/panels/1/visibility",
                json_body={"visibility": "hidden"},
                headers={"Sec-Fetch-Site": "same-origin"},
            )
        finally:
            self.app.state.rebuilder = real_rebuilder

        self.assertEqual(fail_resp.status_code, 503)
        err = fail_resp.json()["error"]
        self.assertEqual(err["code"], "ARTIFACT_REBUILD_FAILED")
        self.assertEqual(err["detail"]["visibility_saved"], True)
        self.assertEqual(err["detail"]["artifacts_dirty"], 1)
        retry_url = err["detail"]["retry_url"]
        self.assertEqual(retry_url, f"/api/admin/runs/{self.pub_run_id}/rebuild-artifacts")

        # 2) Post-retry still dirty -> also 503 ARTIFACT_REBUILD_FAILED
        self.app.state.rebuilder = _DirtyRebuilder()
        try:
            dirty_resp = self.client.patch(
                f"/api/admin/runs/{self.pub_run_id}/panels/1/visibility",
                json_body={"visibility": "members"},
                headers={"Sec-Fetch-Site": "same-origin"},
            )
        finally:
            self.app.state.rebuilder = real_rebuilder
        self.assertEqual(dirty_resp.status_code, 503)
        self.assertEqual(dirty_resp.json()["error"]["code"], "ARTIFACT_REBUILD_FAILED")

        # 3) Retry via retry_url recovers cleanly
        retry_resp = self.client.post(retry_url, headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(retry_resp.status_code, 200)
        self.assertEqual(retry_resp.json()["artifacts_dirty"], 0)

        # 4) publish-now: unapproved manual draft -> 409 STATE_CONFLICT
        unapproved = self.client.post(
            f"/api/admin/runs/{self.draft_run_id}/publish-now",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(unapproved.status_code, 409)
        self.assertEqual(unapproved.json()["error"]["code"], "STATE_CONFLICT")

        # 5) publish-now: concurrent stale/dirty publish returning published=False -> 409 STATE_CONFLICT
        with patch.object(self.app.state.scheduler, "try_publish_run", return_value={"published": False}):
            stale_pub = self.client.post(
                f"/api/admin/runs/{self.draft_run_id}/publish-now",
                headers={"Sec-Fetch-Site": "same-origin"},
            )
        self.assertEqual(stale_pub.status_code, 409)
        self.assertEqual(stale_pub.json()["error"]["code"], "STATE_CONFLICT")

        # 6) Approve draft then publish-now -> 200 published=True, and idempotent replay -> 200 published=True
        detail = self.client.get(f"/api/characters/{self.today_char_id}?run_id={self.draft_run_id}").json()
        rev = detail["active_run"]["revision"]
        self.assertEqual(
            self.client.post(
                f"/api/admin/runs/{self.draft_run_id}/approve-publication",
                json_body={"revision": rev},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )
        pub1 = self.client.post(
            f"/api/admin/runs/{self.draft_run_id}/publish-now",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(pub1.status_code, 200)
        self.assertTrue(pub1.json()["published"])

        pub2 = self.client.post(
            f"/api/admin/runs/{self.draft_run_id}/publish-now",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(pub2.status_code, 200)
        self.assertTrue(pub2.json()["published"])

    def test_media_head_routes_email_in_use_admin_birthdays_and_gender_filtered_system(self) -> None:
        # 1) HEAD on all 7 media routes: Guest vs Member auth + exact Content-Length + empty body
        guest_allowed = [
            "/api/media/avatars/9001.webp",
            f"/api/media/runs/{self.pub_run_id}/thumb/1",
            f"/api/media/runs/{self.pub_run_id}/grid-thumb/clean",
        ]
        guest_denied = [
            f"/api/media/runs/{self.pub_run_id}/original/1",
            f"/api/media/runs/{self.pub_run_id}/grid/clean",
            f"/api/media/runs/{self.pub_run_id}/bundle",
            f"/api/media/runs/{self.pub_run_id}/ref/ref_01.png",
        ]

        self.client.clear_cookies()
        for path in guest_allowed:
            g = self.client.get(path)
            h = self.client.head(path)
            self.assertEqual(g.status_code, 200, path)
            self.assertEqual(h.status_code, 200, path)
            self.assertEqual(h.content, b"", path)
            self.assertEqual(int(h.headers["content-length"]), len(g.content), path)

        for path in guest_denied:
            h = self.client.head(path)
            self.assertEqual(h.status_code, 403, path)
            self.assertEqual(h.content, b"", path)

        self._login("friend1", "friend-pass-123")
        for path in guest_allowed + guest_denied:
            g = self.client.get(path)
            h = self.client.head(path)
            self.assertEqual(g.status_code, 200, path)
            self.assertEqual(h.status_code, 200, path)
            self.assertEqual(h.content, b"", path)
            self.assertEqual(int(h.headers["content-length"]), len(g.content), path)
        hidden_h = self.client.head(f"/api/media/runs/{self.pub_run_id}/thumb/9")
        self.assertEqual(hidden_h.status_code, 403)
        self.assertEqual(hidden_h.content, b"")

        # 2) PUT /api/me/subscription returns 409 EMAIL_IN_USE for admin-added unbound email
        self._login("admin", "admin-pass-123")
        add_sub = self.client.post(
            "/api/admin/subscribers",
            json_body={"email": "taken@example.org", "nickname": "管理员手动添加"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertIn(add_sub.status_code, (200, 201))

        self._login("friend1", "friend-pass-123")
        dup_email = self.client.put(
            "/api/me/subscription",
            json_body={"email": "taken@example.org", "nickname": "好友1", "is_active": True},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(dup_email.status_code, 409)
        self.assertEqual(dup_email.json()["error"]["code"], "EMAIL_IN_USE")

        # 3) GET /api/admin/system filters characters & covered_days by preferred_gender ("female")
        self._login("admin", "admin-pass-123")
        sys_before = self.client.get("/api/admin/system").json()
        sync_index(
            self.db,
            [
                CharacterInfo("anilist", "9099", "Male Hero", name_zh="男主", series_zh="测试番", birthday_month=5, birthday_day=5, gender="Male", favourites=99999),
            ],
        )
        sys_after = self.client.get("/api/admin/system").json()
        self.assertEqual(sys_after["characters"], sys_before["characters"])
        self.assertEqual(sys_after["covered_days"], sys_before["covered_days"])

        # 4) GET /api/birthdays preserves failed/interrupted status for Admin while Guest sees none
        stamp = self.fixed_now.isoformat()
        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,cover_confirmed,published,checkpoints_json,created_at,updated_at)
                   VALUES('2026-04-07_fern_failed',?,'2026-04-07','04-07','classic_cel','auto','codex-mock',
                          'failed',0,0,?,?,?)""",
                (self.today_char2_id, dump_checkpoints(default_checkpoints()), stamp, stamp),
            )
        admin_bdays = {c["id"]: c["latest_run_status"] for c in self.client.get("/api/birthdays?date=04-07").json()["characters"]}
        self.assertEqual(admin_bdays[self.today_char2_id], "failed")

        self.client.clear_cookies()
        guest_bdays = {c["id"]: c["latest_run_status"] for c in self.client.get("/api/birthdays?date=04-07").json()["characters"]}
        self.assertEqual(guest_bdays[self.today_char2_id], "none")


if __name__ == "__main__":
    unittest.main()
