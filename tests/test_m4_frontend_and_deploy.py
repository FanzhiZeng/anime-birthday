"""Independent TDD tests for Milestone 4 (ES Modules SPA, Modern Web Guidance & 1c2g Deploy).

Tests are deliberately authored BEFORE M4 production code on `gemini/v4-test` to maintain
strict dev/test separation. Every assertion enforces a documented contract from
`docs/03_api_and_frontend_contract.md` §4 and `docs/04_roadmap_and_collaboration.md` §M4/§5
without locking arbitrary internal JS symbol names or visual theme styling.
"""
from __future__ import annotations

import ast
import hashlib
import io
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
import zipfile
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from unittest.mock import patch

from starlette.routing import Match

from anime_bday.auth import create_user
from anime_bday.config import AppConfig
from anime_bday.db import Database, default_checkpoints, dump_checkpoints
from anime_bday.grid_composer import ArtifactRebuilder
from anime_bday.models import CharacterInfo
from anime_bday.sync_characters import sync_index
from tests.test_web_api_e2e import ASGITestClient, _write_png, _write_webp

ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "anime_bday" / "web" / "static"
DEPLOY_DIR = ROOT / "deploy"
SHANGHAI = timezone(timedelta(hours=8))

CONTRACTED_STATIC_FILES = (
    "index.html",
    "css/tokens.css",
    "css/base.css",
    "css/components.css",
    "css/pages.css",
    "js/main.js",
    "js/api.js",
    "js/store.js",
    "js/router.js",
    "js/components/carousel.js",
    "js/components/dialog.js",
    "js/components/lightbox.js",
    "js/components/redraw_modal.js",
    "js/components/job_banner.js",
    "js/pages/home.js",
    "js/pages/today.js",
    "js/pages/character.js",
    "js/pages/admin.js",
)


def _strip_js_comments(source: str) -> str:
    """Remove /* ... */ and // ... comments while keeping string literals intact."""
    pattern = re.compile(
        r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|(/\*[\s\S]*?\*/|//[^\n]*)"""
    )
    return pattern.sub(lambda m: m.group(1) if m.group(1) is not None else "", source)


def _strip_css_comments(source: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/", "", source)


def _strip_html_comments(source: str) -> str:
    return re.sub(r"<!--[\s\S]*?-->", "", source)


class _AppShellParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stylesheets: list[str] = []
        self.scripts: list[dict[str, Any]] = []
        self.dialogs: list[dict[str, str | None]] = []
        self.inline_event_attrs: list[tuple[str, str]] = []
        self.has_popover: bool = False
        self._in_script = False
        self._current_script: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): v for k, v in attrs}
        for k in attr_map:
            if k.startswith("on"):
                self.inline_event_attrs.append((tag, k))
        if "popover" in attr_map:
            self.has_popover = True
        if tag == "link" and (attr_map.get("rel") or "").lower() == "stylesheet" and attr_map.get("href"):
            self.stylesheets.append(str(attr_map["href"]))
        elif tag == "script":
            self._in_script = True
            self._current_script = {"attrs": attr_map, "text": ""}
            self.scripts.append(self._current_script)
        elif tag == "dialog":
            self.dialogs.append(attr_map)

    def handle_data(self, data: str) -> None:
        if self._in_script and self._current_script is not None:
            self._current_script["text"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False
            self._current_script = None


def _extract_es_import_specifiers(js_source: str) -> list[str]:
    clean = _strip_js_comments(js_source)
    pattern = re.compile(
        r"""(?:import|export)\s+(?:[\s\S]*?\s+from\s+)?["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)"""
    )
    specs: list[str] = []
    for match in pattern.finditer(clean):
        spec = match.group(1) or match.group(2)
        if spec:
            specs.append(spec)
    return specs


def _read_all_static(subdir: str, suffix: str) -> dict[str, str]:
    base = STATIC_DIR / subdir
    if not base.exists():
        return {}
    return {
        path.relative_to(STATIC_DIR).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(base.rglob(f"*{suffix}"))
    }


def _css_has_unconditional_smooth_scroll(css_text: str) -> bool:
    """Return True if `scroll-behavior: smooth` appears outside a reduced-motion no-preference media block."""
    clean = _strip_css_comments(css_text)
    if not re.search(r"scroll-behavior\s*:\s*smooth\b", clean, re.IGNORECASE):
        return False

    # Walk brace depth while tracking whether we are inside `@media (...prefers-reduced-motion: no-preference...)`
    i = 0
    n = len(clean)
    brace_stack: list[bool] = []  # True if this block is a reduced-motion no-preference @media block
    buf = ""
    while i < n:
        ch = clean[i]
        if ch == "{":
            prelude = buf.strip()
            is_rm_media = bool(
                re.search(
                    r"@media\b[^{]*prefers-reduced-motion\s*:\s*no-preference",
                    prelude,
                    re.IGNORECASE,
                )
            )
            brace_stack.append(is_rm_media)
            buf = ""
        elif ch == "}":
            if re.search(r"scroll-behavior\s*:\s*smooth\b", buf, re.IGNORECASE):
                if not any(brace_stack):
                    return True
            if brace_stack:
                brace_stack.pop()
            buf = ""
        elif ch == ";":
            if re.search(r"scroll-behavior\s*:\s*smooth\b", buf, re.IGNORECASE):
                if not any(brace_stack):
                    return True
            buf = ""
        else:
            buf += ch
        i += 1
    return False


class M4FrontendContractTests(unittest.TestCase):
    """Static architecture, Modern Web Guidance, CSP, and live ASGI asset serving tests."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.fixed_now = datetime(2026, 4, 7, 10, 0, tzinfo=SHANGHAI)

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

    def test_modular_es_directory_structure_and_size_discipline(self) -> None:
        missing = [rel for rel in CONTRACTED_STATIC_FILES if not (STATIC_DIR / rel).is_file()]
        self.assertEqual(missing, [], f"Missing contracted M4 static files: {missing}")

        # Anti-monolith rule from docs/03 §4.1: prevent dumping everything into a single huge file
        for rel in CONTRACTED_STATIC_FILES:
            lines = (STATIC_DIR / rel).read_text(encoding="utf-8").splitlines()
            self.assertGreater(len(lines), 0, f"{rel} should not be empty")
            self.assertLessEqual(len(lines), 1000, f"{rel} exceeds 1000-line modularity discipline ({len(lines)} lines)")

    def test_spa_root_and_es_module_asset_graph_served_with_csp(self) -> None:
        # 1) GET / must serve index.html directly (200 HTML, NOT redirect to /api/home)
        root_resp = self.client.get("/")
        self.assertEqual(root_resp.status_code, 200, "GET / must serve the SPA index.html directly")
        self.assertIn("text/html", root_resp.headers.get("content-type", "").lower())
        self.assertIn("default-src 'self'", root_resp.headers.get("content-security-policy", ""))
        self.assertEqual(root_resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(root_resp.headers.get("x-frame-options"), "DENY")

        # 2) Parse index.html and enforce CSP-safe module shell (zero inline scripts / on* handlers)
        parser = _AppShellParser()
        parser.feed(root_resp.text)
        self.assertEqual(
            parser.inline_event_attrs,
            [],
            f"Inline event handlers violate CSP script-src 'self': {parser.inline_event_attrs}",
        )
        self.assertGreaterEqual(len(parser.stylesheets), 1, "index.html must load modular stylesheets")
        for script in parser.scripts:
            self.assertEqual(
                script["text"].strip(),
                "",
                "Inline <script> body violates CSP script-src 'self'",
            )
            src = script["attrs"].get("src", "")
            self.assertTrue(src.startswith("/static/"), f"Script src must be self-hosted under /static/: {src}")
            self.assertEqual(script["attrs"].get("type"), "module", f"Script {src} must use type='module'")

        module_srcs = [urllib.parse.urlsplit(s["attrs"].get("src", "")).path for s in parser.scripts]
        self.assertIn("/static/js/main.js", module_srcs, "index.html must load /static/js/main.js as ES module")

        # 3) Every stylesheet in index.html must resolve cleanly via ASGI with text/css and no CDN URLs
        for href in parser.stylesheets:
            self.assertTrue(href.startswith("/static/"), f"Stylesheet must be self-hosted under /static/: {href}")
            css_resp = self.client.get(href)
            self.assertEqual(css_resp.status_code, 200, f"Stylesheet failed to load: {href}")
            self.assertIn("text/css", css_resp.headers.get("content-type", "").lower(), href)
            self.assertNotRegex(
                _strip_css_comments(css_resp.text),
                r"@import\s+(?:url\()?[\"']?https?://",
                f"External CDN @import forbidden in {href}",
            )

        # 4) Crawl the entire ES module import graph starting from /static/js/main.js via live ASGI GET
        visited: set[str] = set()
        queue = ["/static/js/main.js"]
        while queue:
            url_path = queue.pop(0)
            if url_path in visited:
                continue
            visited.add(url_path)
            resp = self.client.get(url_path)
            self.assertEqual(resp.status_code, 200, f"ES module failed to load: {url_path}")
            self.assertIn("javascript", resp.headers.get("content-type", "").lower(), url_path)
            for spec in _extract_es_import_specifiers(resp.text):
                self.assertFalse(
                    spec.startswith(("http://", "https://", "//")),
                    f"External CDN import forbidden in {url_path}: {spec}",
                )
                spec_path = urllib.parse.urlsplit(spec).path
                if spec_path.startswith("/"):
                    resolved = posixpath.normpath(spec_path)
                else:
                    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(url_path), spec_path))
                self.assertTrue(
                    resolved.startswith("/static/"),
                    f"Import {spec} in {url_path} resolved outside /static/: {resolved}",
                )
                if resolved not in visited:
                    queue.append(resolved)

        # All contracted JS files should be reachable from main.js
        for rel in CONTRACTED_STATIC_FILES:
            if rel.startswith("js/"):
                self.assertIn(f"/static/{rel}", visited, f"Module /static/{rel} is not imported in module graph")

        # 5) Verify valid JS module syntax with `node --check` when Node.js is available
        node_bin = shutil.which("node")
        if node_bin:
            for js_file in sorted((STATIC_DIR / "js").rglob("*.js")):
                proc = subprocess.run(
                    [node_bin, "--check", str(js_file)],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"JS syntax error in {js_file.relative_to(ROOT)}:\n{proc.stderr}",
                )

    def test_modern_web_guidance_dialog_carousel_images_and_dom_security(self) -> None:
        html_raw = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        html_clean = _strip_html_comments(html_raw)
        css_files = _read_all_static("css", ".css")
        js_files = _read_all_static("js", ".js")
        all_css = "\n".join(_strip_css_comments(v) for v in css_files.values())
        all_js_clean = "\n".join(_strip_js_comments(v) for v in js_files.values())

        # --- 1) Zero XSS / Zero innerHTML interpolation (docs/03 §4.2 #4) ---
        forbidden_dom_sinks = (
            (r"\.\s*innerHTML\b", "innerHTML"),
            (r"\.\s*outerHTML\b", "outerHTML"),
            (r"\.\s*insertAdjacentHTML\b", "insertAdjacentHTML"),
            (r"\bdocument\s*\.\s*write\b", "document.write"),
            (r"\beval\s*\(", "eval()"),
            (r"\bnew\s+Function\s*\(", "new Function()"),
        )
        for rel, content in js_files.items():
            clean = _strip_js_comments(content)
            for pattern, label in forbidden_dom_sinks:
                self.assertIsNone(
                    re.search(pattern, clean),
                    f"Forbidden XSS sink `{label}` found in {rel}; use createElement + textContent",
                )

        # --- 2) Native <dialog> + closedby + Safari fallback + no body scroll lock (docs/03 §4.2 #1) ---
        parser = _AppShellParser()
        parser.feed(html_clean)
        has_dialog = bool(parser.dialogs) or bool(re.search(r"createElement\(\s*['\"]dialog['\"]\s*\)", all_js_clean))
        self.assertTrue(has_dialog, "Modals/lightbox must use native <dialog> elements")
        self.assertRegex(all_js_clean, r"\.showModal\s*\(", "Modals must open with native dialog.showModal()")

        # Native <dialog> must NOT have redundant role="dialog" or aria-modal
        for dlg_attrs in parser.dialogs:
            self.assertNotIn("role", dlg_attrs, "Do not add manual role='dialog' on native <dialog>")
            self.assertNotIn("aria-modal", dlg_attrs, "Do not add manual aria-modal on native <dialog>")
        self.assertNotRegex(
            all_js_clean,
            r"setAttribute\s*\(\s*['\"](?:role|aria-modal)['\"]\s*,\s*['\"](?:dialog|true)['\"]",
            "Do not manually set role='dialog' or aria-modal on native <dialog>",
        )

        # Scroll locking via dialog:modal & dialog::backdrop overscroll-behavior: contain (no html/body overflow lock)
        self.assertRegex(all_css, r"dialog:modal[^{]*\{[^}]*overscroll-behavior\s*:\s*contain", "Missing dialog:modal overscroll-behavior: contain")
        self.assertRegex(all_css, r"dialog::backdrop[^{]*\{[^}]*overscroll-behavior\s*:\s*contain", "Missing dialog::backdrop overscroll-behavior: contain")
        self.assertNotRegex(
            all_css,
            r"(?:html|body)[^{]*dialog[^{]*\{[^}]*overflow\s*:\s*hidden",
            "Do not lock background scroll via html/body overflow: hidden",
        )
        self.assertNotRegex(
            all_js_clean,
            r"document\.(?:body|documentElement)\.style\.overflow\s*=\s*['\"]hidden['\"]",
            "Do not lock background scroll via body/documentElement.style.overflow = 'hidden'",
        )

        # closedby="any" (lightbox/info), closedby="none" (dirty forms), Safari closedBy fallback & returnValue reset
        combined_markup = html_clean + "\n" + all_js_clean
        self.assertRegex(combined_markup, r"closedby\s*=\s*['\"]any['\"]|closedBy\s*=\s*['\"]any['\"]|setAttribute\(\s*['\"]closedby['\"]\s*,\s*['\"]any['\"]", "Lightbox/info dialogs must use closedby='any'")
        self.assertRegex(combined_markup, r"closedby\s*=\s*['\"]none['\"]|closedBy\s*=\s*['\"]none['\"]|setAttribute\(\s*['\"]closedby['\"]\s*,\s*['\"]none['\"]", "Dirty form dialogs must use closedby='none'")
        dialog_js = _strip_js_comments(js_files.get("js/components/dialog.js", ""))
        self.assertRegex(dialog_js, r"closedBy", "dialog.js must feature-detect 'closedBy' in HTMLDialogElement.prototype for Safari")
        self.assertRegex(dialog_js, r"getBoundingClientRect", "dialog.js Safari fallback must use getBoundingClientRect() hit-testing")
        self.assertRegex(dialog_js, r"pointerdown", "dialog.js Safari fallback must track pointerdown to prevent drag-select dismissal")
        self.assertRegex(dialog_js, r"pointerup", "dialog.js Safari fallback must pair pointerdown/pointerup")
        self.assertRegex(dialog_js, r"returnValue\s*=\s*['\"]['\"]", "dialog.js must clear dialog.returnValue = '' after handling close")

        # Native popover attribute used for lightweight menus/toasts
        has_popover_js = bool(re.search(r"setAttribute\(\s*['\"]popover['\"]|\.popover\s*=", all_js_clean))
        self.assertTrue(parser.has_popover or has_popover_js, "Use native popover attribute for lightweight menus/toasts")

        # --- 3) Native CSS Scroll-Snap Carousel (docs/03 §4.2 #2) ---
        self.assertRegex(all_css, r"scroll-snap-type\s*:\s*x\s+mandatory", "Carousel track must use scroll-snap-type: x mandatory")
        self.assertRegex(all_css, r"overscroll-behavior-x\s*:\s*contain", "Carousel track must use single-axis overscroll-behavior-x: contain")
        self.assertFalse(
            _css_has_unconditional_smooth_scroll(all_css),
            "CSS scroll-behavior: smooth MUST be wrapped in @media (prefers-reduced-motion: no-preference)",
        )
        carousel_js = _strip_js_comments(js_files.get("js/components/carousel.js", ""))
        self.assertRegex(carousel_js, r"aria-roledescription", "carousel.js must set aria-roledescription for carousel/slide")
        self.assertRegex(carousel_js, r"aria-live|role['\"]\s*,\s*['\"]status['\"]", "carousel.js must announce active slide via live status region")
        self.assertRegex(carousel_js, r"scrollend", "carousel.js must prefer scrollend with scroll fallback")
        self.assertRegex(carousel_js, r"prefers-reduced-motion", "carousel.js must respect prefers-reduced-motion")

        # --- 4) Image Loading Performance: LCP fetchpriority, lazy loading & CLS aspect-ratio (docs/03 §4.2 #3) ---
        self.assertRegex(all_js_clean, r"fetchpriority|fetchPriority", "Hero/carousel images must declare fetchpriority")
        self.assertRegex(all_js_clean, r"['\"]high['\"]", "Hero LCP image must use fetchpriority='high'")
        self.assertRegex(all_js_clean, r"['\"]low['\"]", "Off-screen carousel slides must use fetchpriority='low'")
        self.assertRegex(all_js_clean, r"loading\s*=\s*['\"]lazy['\"]|setAttribute\(\s*['\"]loading['\"]\s*,\s*['\"]lazy['\"]", "Off-screen images must use loading='lazy'")
        self.assertRegex(all_css, r"aspect-ratio\s*:", "Images/cards must declare aspect-ratio (or explicit dimensions) to prevent CLS")

        # --- 5) Social Copy Copy-to-Clipboard with HTTP fallback (docs/03 §4.2 #4) ---
        self.assertRegex(all_js_clean, r"navigator\.clipboard", "Must support navigator.clipboard.writeText for copying social_copy_zh")
        self.assertRegex(all_js_clean, r"execCommand", "Must provide textarea + execCommand fallback for local HTTP (WSL)")
        for page in ("js/pages/home.js", "js/pages/character.js"):
            self.assertIn("social_copy_zh", _strip_js_comments(js_files.get(page, "")), f"{page} must wire social_copy_zh display & copy")

        # --- 6) Four Hash Routes & Five Admin Tabs (docs/03 §4.1 & docs/04 §M4) ---
        router_js = _strip_js_comments(js_files.get("js/router.js", ""))
        for route_token in ("today", "character", "admin"):
            self.assertIn(route_token, router_js, f"router.js must handle #/{route_token} route")

    def test_frontend_api_calls_match_live_fastapi_routes(self) -> None:
        js_files = _read_all_static("js", ".js")
        all_js = "\n".join(_strip_js_comments(v) for v in js_files.values())

        # Extract all literal/template `/api/...` paths from JS (supporting `${expr}` interpolations)
        api_js = _strip_js_comments(js_files.get("js/api.js", ""))
        self.assertIn("/api", api_js, "js/api.js must target the /api backend prefix")

        raw_paths = set(
            re.findall(
                r"""[`"'](/api/(?:[A-Za-z0-9_./:-]|\$\{[^}]+\})+)(?:\?[^`"']*)?[`"']""",
                all_js,
            )
        )

        # Validate every concrete /api/... template resolves to a registered FastAPI route (ignoring method)
        unmatched: list[str] = []
        for raw in sorted(raw_paths):
            concrete = re.sub(r"\$\{[^}]+\}", "1", raw).rstrip("/")
            if concrete in ("/api/media", "/api/media/runs", "/api/admin/runs", "/api/admin/requests"):
                continue  # prefix builders
            matched = False
            for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                scope = {"type": "http", "method": method, "path": concrete, "root_path": ""}
                for route in self.app.routes:
                    status, _ = route.matches(scope)
                    if status == Match.FULL:
                        matched = True
                        break
                if matched:
                    break
            if not matched:
                unmatched.append(raw)
        self.assertEqual(unmatched, [], f"Frontend references unregistered FastAPI routes: {unmatched}")

        # Verify key user/admin endpoints are referenced in frontend JS (either full /api/... or relative to api.js base)
        required_fragments = (
            "/auth/me",
            "/auth/login",
            "/auth/logout",
            "/home",
            "/birthdays",
            "/characters/",
            "/presets",
            "/me/subscription",
            "/requests/generate",
            "/requests/redraw",
            "/requests/mine",
            "/admin/runs",
            "/confirm-cover",
            "/approve-publication",
            "/publish-now",
            "/redraw",
            "/visibility",
            "/rebuild-artifacts",
            "/admin/requests",
            "/admin/scheduler",
            "/admin/users",
            "/admin/subscribers",
            "/admin/system",
            "/admin/sync-characters",
            "/admin/storage/cleanup",
        )
        missing_eps = [ep for ep in required_fragments if ep not in all_js]
        self.assertEqual(missing_eps, [], f"Frontend is missing wiring for contracted API endpoints: {missing_eps}")

    def test_m4_social_copy_update_propagates_to_home_and_character_without_changing_zips(self) -> None:
        """Verify docs/04 §M4 acceptance: editing social_copy_zh updates home/character copy
        while keeping BOTH member & admin ZIPs byte-identical and free of social_copy_zh.
        """
        db: Database = self.app.state.db
        stamp = self.fixed_now.isoformat()
        with db.connection() as conn:
            create_user(conn, "friend1", "friend-pass-123", "member", stamp)

        sync_index(
            db,
            [
                CharacterInfo("anilist", "9101", "Frieren", name_zh="芙莉莲", series_zh="葬送的芙莉莲", birthday_month=4, birthday_day=7, gender="Female", favourites=25000),
            ],
        )
        with db.connection() as conn:
            char_id = conn.execute("SELECT id FROM characters WHERE anilist_id=9101").fetchone()[0]

        run_id = "2026-04-07_frieren_copy_test"
        run_dir = self.cfg.data_path / "runs" / run_id
        _write_png(run_dir / "references/ref_01.png", (100, 120, 220))
        cp = default_checkpoints()
        cov_d = _write_png(run_dir / "cover/cover.png", (255, 200, 210))
        cov_td = _write_webp(run_dir / "thumbs/cover.webp", (255, 200, 210))
        cp["cover"].update(verified=True, version=1, image_sha256=cov_d, thumb_sha256=cov_td, confirmed_version=1)
        initial_copy = "芙莉莲生日快乐！\n第一版完整文案\n#葬送的芙莉莲 #芙莉莲"
        with db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,cover_confirmed,published,theme_summary_zh,social_copy_zh,
                                    references_json,checkpoints_json,created_at,updated_at)
                   VALUES(?,?,'2026-04-07','04-07','classic_cel','auto','codex-mock','completed',1,1,
                          '生日主题',?,'["references/ref_01.png"]',?,?,?)""",
                (run_id, char_id, initial_copy, dump_checkpoints(cp), stamp, stamp),
            )
            conn.execute(
                """INSERT INTO panels(run_id,panel_index,time_label,title_zh,image_path,thumb_path,
                                      visibility,scheduled_visibility,status,version,updated_at)
                   VALUES(?,0,'COVER','封面','cover/cover.png','thumbs/cover.webp','public','public','mock',1,?)""",
                (run_id, stamp),
            )
            for i in range(1, 10):
                d = _write_png(run_dir / f"panels/panel_{i:02d}.png", (20 * i, 140, 240 - 15 * i))
                td = _write_webp(run_dir / f"thumbs/panel_{i:02d}.webp", (20 * i, 140, 240 - 15 * i))
                cp["panels"][str(i)] = {"version": 1, "cover_version": 1, "image_sha256": d, "thumb_sha256": td}
                conn.execute(
                    """INSERT INTO panels(run_id,panel_index,time_label,title_zh,image_path,thumb_path,
                                          visibility,scheduled_visibility,status,version,updated_at)
                       VALUES(?,?,?,'分镜',?,?,'public','public','mock',1,?)""",
                    (run_id, i, f"{7+i:02d}:30", f"panels/panel_{i:02d}.png", f"thumbs/panel_{i:02d}.webp", stamp),
                )
            conn.execute("UPDATE runs SET checkpoints_json=? WHERE id=?", (dump_checkpoints(cp), run_id))
        ArtifactRebuilder(db).rebuild_run(run_id)

        # Login as admin and hash BOTH member & admin ZIPs before copy edit
        self.assertEqual(
            self.client.post(
                "/api/auth/login",
                json_body={"username": "admin", "password": "admin-pass-123"},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )
        m_zip_before = self.client.get(f"/api/media/runs/{run_id}/bundle")
        a_zip_before = self.client.get(f"/api/media/runs/{run_id}/bundle?scope=admin")
        self.assertEqual(m_zip_before.status_code, 200)
        self.assertEqual(a_zip_before.status_code, 200)
        m_sha_before = hashlib.sha256(m_zip_before.content).hexdigest()
        a_sha_before = hashlib.sha256(a_zip_before.content).hexdigest()

        # Patch ONLY social_copy_zh
        updated_copy = "芙莉莲生日快乐！\n第二版更新文案\n#葬送的芙莉莲 #二次元生贺"
        patch_resp = self.client.patch(
            f"/api/admin/runs/{run_id}",
            json_body={"social_copy_zh": updated_copy},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(patch_resp.status_code, 200)

        # Both /api/home and /api/characters/{id} immediately serve the updated full copy
        home_cards = self.client.get("/api/home").json()["featured"]
        self.assertEqual(home_cards[0]["social_copy_zh"], updated_copy)
        char_detail = self.client.get(f"/api/characters/{char_id}?run_id={run_id}").json()
        self.assertEqual(char_detail["active_run"]["social_copy_zh"], updated_copy)

        # Both member & admin ZIPs retain exact same SHA-256 and contain zero social_copy_zh text
        m_zip_after = self.client.get(f"/api/media/runs/{run_id}/bundle")
        a_zip_after = self.client.get(f"/api/media/runs/{run_id}/bundle?scope=admin")
        self.assertEqual(hashlib.sha256(m_zip_after.content).hexdigest(), m_sha_before)
        self.assertEqual(hashlib.sha256(a_zip_after.content).hexdigest(), a_sha_before)
        for zbytes in (m_zip_after.content, a_zip_after.content):
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                for member_name in zf.namelist():
                    if member_name.endswith((".json", ".txt", ".md")):
                        raw_text = zf.read(member_name).decode("utf-8", errors="ignore")
                        self.assertNotIn("social_copy_zh", raw_text)
                        self.assertNotIn("第一版完整文案", raw_text)
                        self.assertNotIn("第二版更新文案", raw_text)

    def test_head_root_and_m4_admin_pending_runs_and_job_character_id_contract(self) -> None:
        # 1) HEAD / mirrors GET / status, content-type, exact Content-Length, CSP, and empty body
        get_root = self.client.get("/")
        head_root = self.client.head("/")
        self.assertEqual(get_root.status_code, 200)
        self.assertEqual(head_root.status_code, 200)
        self.assertEqual(head_root.content, b"")
        self.assertIn("text/html", head_root.headers.get("content-type", "").lower())
        self.assertEqual(int(head_root.headers["content-length"]), len(get_root.content))
        self.assertIn("default-src 'self'", head_root.headers.get("content-security-policy", ""))

        # 2) Seed character, pending runs (awaiting_cover_confirm + manual completed unapproved), member request & job
        db: Database = self.app.state.db
        stamp = self.fixed_now.isoformat()
        with db.connection() as conn:
            member_id = create_user(conn, "friend1", "friend-pass-123", "member", stamp)
        sync_index(
            db,
            [
                CharacterInfo("anilist", "9201", "Frieren", name_zh="芙莉莲", series_zh="葬送的芙莉莲", birthday_month=4, birthday_day=7, gender="Female", favourites=25000),
            ],
        )
        with db.connection() as conn:
            char_id = conn.execute("SELECT id FROM characters WHERE anilist_id=9201").fetchone()[0]
            cp = dump_checkpoints(default_checkpoints())
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,cover_confirmed,published,checkpoints_json,created_at,updated_at)
                   VALUES('2026-04-07_frieren_cover',?,'2026-04-07','04-07','classic_cel','manual','codex-mock',
                          'awaiting_cover_confirm',0,0,?,?,?)""",
                (char_id, cp, stamp, stamp),
            )
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,cover_confirmed,published,checkpoints_json,created_at,updated_at)
                   VALUES('2026-04-07_frieren_done',?,'2026-04-07','04-07','classic_cel','manual','codex-mock',
                          'completed',1,0,?,?,?)""",
                (char_id, cp, stamp, stamp),
            )
            conn.execute(
                """INSERT INTO jobs(id,job_type,run_id,character_id,created_by,status,payload_json,progress_json,created_at)
                   VALUES('job_m4_check','generate_stage_a','2026-04-07_frieren_cover',?,?,'queued','{}','{}',?)""",
                (char_id, member_id, stamp),
            )

        # Member submits generate request and checks /api/jobs does NOT expose admin-only fields
        self.assertEqual(
            self.client.post(
                "/api/auth/login",
                json_body={"username": "friend1", "password": "friend-pass-123"},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/api/requests/generate",
                json_body={"character_id": char_id, "style_preset": "classic_cel", "comment": "想要樱花风"},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            201,
        )
        member_jobs = self.client.get("/api/jobs").json()["jobs"]
        self.assertEqual(len(member_jobs), 1)
        self.assertNotIn("character_id", member_jobs[0])

        # Admin sees character_name + pending_runs in /api/admin/requests and character_id in /api/jobs
        self.assertEqual(
            self.client.post(
                "/api/auth/login",
                json_body={"username": "admin", "password": "admin-pass-123"},
                headers={"Sec-Fetch-Site": "same-origin"},
            ).status_code,
            200,
        )
        req_resp = self.client.get("/api/admin/requests?status=pending").json()
        self.assertEqual(len(req_resp["requests"]), 1)
        self.assertEqual(req_resp["requests"][0]["character_name"], "芙莉莲")
        pending_ids = {r["id"]: r for r in req_resp["pending_runs"]}
        self.assertEqual(set(pending_ids.keys()), {"2026-04-07_frieren_cover", "2026-04-07_frieren_done"})
        self.assertEqual(pending_ids["2026-04-07_frieren_cover"]["character_id"], char_id)
        self.assertEqual(pending_ids["2026-04-07_frieren_cover"]["character_name"], "芙莉莲")

        admin_jobs = self.client.get("/api/jobs").json()["jobs"]
        self.assertEqual(admin_jobs[0]["character_id"], char_id)


class M4DeployAndOperationsTests(unittest.TestCase):
    """Verify 1c2g cloud VPS deployment scripts, Swap setup, systemd, Caddy, and online SQLite backup."""

    def test_setup_linux_script_enforces_1c2g_swap_and_v1_env_contract(self) -> None:
        setup_sh = DEPLOY_DIR / "setup_linux.sh"
        self.assertTrue(setup_sh.is_file(), "deploy/setup_linux.sh must exist")
        text = setup_sh.read_text(encoding="utf-8")

        self.assertIn("set -euo pipefail", text)
        self.assertRegex(text, r"swapon|swapfile", "setup_linux.sh must check/guide 2GB Swap for 1c2g VPS")
        self.assertRegex(text, r"ADMIN_USER|ADMIN_PASS", "setup_linux.sh must guide v1.0 ADMIN_USER/ADMIN_PASS (not legacy WEB_AUTH_*)")
        self.assertNotIn("WEB_AUTH_USER", text, "Remove obsolete WEB_AUTH_USER from setup_linux.sh")
        self.assertNotIn("WEB_AUTH_PASS", text, "Remove obsolete WEB_AUTH_PASS from setup_linux.sh")
        self.assertIn("uv sync", text)
        self.assertIn("backup_db.sh", text, "setup_linux.sh should ensure deploy/backup_db.sh is executable")

        if os.name != "nt" and shutil.which("bash"):
            proc = subprocess.run(["bash", "-n", str(setup_sh)], capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_systemd_web_service_and_caddy_reverse_proxy_contract(self) -> None:
        service = DEPLOY_DIR / "systemd" / "anime-bday-web.service"
        self.assertTrue(service.is_file(), "deploy/systemd/anime-bday-web.service must exist")
        svc_text = service.read_text(encoding="utf-8")

        self.assertIn("127.0.0.1", svc_text, "Web service must bind loopback 127.0.0.1 behind reverse proxy")
        self.assertRegex(svc_text, r"anime-bday-web|uvicorn.*--workers\s+1", "Web service must run single-worker Uvicorn / anime-bday-web")
        self.assertRegex(svc_text, r"Restart=(?:always|on-failure)")

        caddy = DEPLOY_DIR / "Caddyfile.example"
        self.assertTrue(caddy.is_file(), "deploy/Caddyfile.example must exist")
        caddy_text = caddy.read_text(encoding="utf-8")
        self.assertIn("reverse_proxy", caddy_text)
        self.assertIn("127.0.0.1:8787", caddy_text)

    def test_sqlite_online_backup_script_uses_safe_backup_api_not_raw_cp(self) -> None:
        backup_sh = DEPLOY_DIR / "backup_db.sh"
        self.assertTrue(backup_sh.is_file(), "deploy/backup_db.sh must exist (docs/04 §M4)")
        text = backup_sh.read_text(encoding="utf-8")

        self.assertIn("set -euo pipefail", text)
        # Must use SQLite online backup (`.backup` CLI or Python `sqlite3` `.backup()`), NEVER raw `cp` of WAL DB
        has_safe_backup = bool(re.search(r"\.backup\b", text))
        self.assertTrue(
            has_safe_backup,
            "deploy/backup_db.sh must use SQLite online backup (`sqlite3 ... '.backup ...'` or Python `conn.backup(...)`), not raw `cp`",
        )
        self.assertRegex(text, r"anime_bday\.db", "deploy/backup_db.sh must target anime_bday.db")
        self.assertIn("umask 077", text, "deploy/backup_db.sh should restrict backup snapshot permissions")
        self.assertIn("BACKUP_KEEP", text, "deploy/backup_db.sh must support retention pruning via BACKUP_KEEP")
        self.assertIn("PRAGMA quick_check", text, "deploy/backup_db.sh must verify snapshot integrity before pruning")
        self.assertIn("timeout=30.0", text, "deploy/backup_db.sh should set SQLite busy timeout for active WAL writes")
        self.assertIn("fcntl.flock", text, "deploy/backup_db.sh should serialize concurrent publication & pruning")

        embedded_py = re.search(r"<<'PY'\r?\n(.*?)\r?\nPY\r?$", text, re.S | re.M)
        self.assertIsNotNone(embedded_py, "Expected embedded Python block in deploy/backup_db.sh")
        ast.parse(embedded_py.group(1))

        if os.name != "nt" and shutil.which("bash"):
            proc = subprocess.run(["bash", "-n", str(backup_sh)], capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_readme_documents_1c2g_deployment_checklist(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for token in ("Swap", "WEB_COOKIE_SECURE", "backup_db.sh", "anime-bday-sync"):
            self.assertRegex(
                readme,
                re.escape(token),
                f"README.md should document 1c2g operational step `{token}` (docs/04 §5)",
            )


if __name__ == "__main__":
    unittest.main()
