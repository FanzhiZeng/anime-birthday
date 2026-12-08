from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image

from anime_bday.codex_runner import _build_codex_env, _harvest_new_image, _snapshot_candidate_images
from anime_bday.config import load_config
from anime_bday.pipeline import run_pipeline
from anime_bday.web.server import create_server


class TestAnimeBirthdayPipeline(unittest.TestCase):
    def test_subscription_env_strips_openai_api_key(self) -> None:
        cfg = load_config()
        cfg.codex.image_mode = "subscription"
        cfg.codex.unset_openai_api_key = True
        old_key = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "sk-should-not-leak"
        try:
            env = _build_codex_env(cfg)
            self.assertNotIn("OPENAI_API_KEY", env)
        finally:
            if old_key is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old_key

    def test_harvest_new_image_recovers_file_in_run_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            before = _snapshot_candidate_images(run_dir)
            # Simulate Codex saving a generated image under a stray filename
            stray = run_dir / "generated_tmp.png"
            Image.new("RGB", (256, 256), (255, 120, 170)).save(stray, format="PNG")
            dest = run_dir / "panels" / "panel_01.png"
            ok = _harvest_new_image(run_dir, before, dest)
            self.assertTrue(ok)
            self.assertTrue(dest.exists())

    def test_end_to_end_mock_pipeline_and_web_server_with_auth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = load_config()
            cfg.pipeline.data_dir = str(tmp_path / "data")
            cfg.pipeline.log_dir = str(tmp_path / "logs")
            cfg.grid.tile_size = 320
            cfg.gpt_image.size = "320x320"

            # 1) Run complete pipeline in mock mode
            manifest = run_pipeline(
                cfg=cfg,
                target_date_str="2026-12-08",
                pick_index=1,
                engine_override="codex",
                mock=True,
                fallback_to_direct=True,
                resume=True,
            )

            self.assertEqual(manifest.status, "completed")
            self.assertEqual(len(manifest.panels), 9)
            self.assertTrue(Path(manifest.grid_clean_path).exists())
            self.assertTrue(Path(manifest.grid_poster_path).exists())
            self.assertTrue(Path(manifest.bundle_zip_path).exists())

            with Image.open(manifest.grid_clean_path) as clean_img:
                expected_side = 320 * 3 + cfg.grid.clean_gap * 4
                self.assertEqual(clean_img.size, (expected_side, expected_side))

            with zipfile.ZipFile(manifest.bundle_zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("grid_3x3_clean.png", names)
                self.assertIn("grid_3x3_poster.png", names)
                self.assertIn("manifest.json", names)
                for i in range(1, 10):
                    self.assertIn(f"panels/panel_{i:02d}.png", names)

            # 2) Verify resume skips already-generated panels without regenerating
            panel1 = Path(manifest.panels[0]["image_path"])
            mtime_before = panel1.stat().st_mtime
            time.sleep(0.05)
            run_pipeline(
                cfg=cfg,
                target_date_str="2026-12-08",
                pick_index=1,
                engine_override="codex",
                mock=True,
                resume=True,
            )
            self.assertEqual(panel1.stat().st_mtime, mtime_before)

            # 3) Verify gpt_image_tool CLI directly
            tool_out = tmp_path / "cli_panel.png"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "anime_bday.tools.gpt_image_tool",
                    "--prompt",
                    "Anime birthday cake celebration",
                    "--output",
                    str(tool_out),
                    "--size",
                    "320x320",
                    "--mock",
                    "--panel-index",
                    "7",
                    "--time",
                    "19:30",
                    "--title",
                    "生日派对",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            tool_res = json.loads(proc.stdout.strip())
            self.assertTrue(tool_res["ok"])
            self.assertTrue(tool_out.exists())

            # 4) Test Web server with HTTP Basic Auth enabled
            os.environ["WEB_AUTH_USER"] = "tester"
            os.environ["WEB_AUTH_PASS"] = "secret123"
            server = create_server(cfg=cfg, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            auth_hdr = {
                "Authorization": "Basic " + base64.b64encode(b"tester:secret123").decode("ascii")
            }
            try:
                base = f"http://127.0.0.1:{port}"

                # /api/health works without auth for Docker/cloud probes
                with urllib.request.urlopen(f"{base}/api/health") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                # /api/runs rejects unauthenticated request
                with self.assertRaises(urllib.error.HTTPError) as unauth_ctx:
                    urllib.request.urlopen(f"{base}/api/runs")
                self.assertEqual(unauth_ctx.exception.code, 401)

                # Authenticated /api/codex-status works
                req_st = urllib.request.Request(f"{base}/api/codex-status", headers=auth_hdr)
                with urllib.request.urlopen(req_st) as resp:
                    st = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(st["image_mode"], "subscription")

                # Authenticated /api/runs works
                req_runs = urllib.request.Request(f"{base}/api/runs", headers=auth_hdr)
                with urllib.request.urlopen(req_runs) as resp:
                    runs_data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(runs_data["runs"]), 1)
                    run_id = runs_data["runs"][0]["run_id"]

                # Authenticated run detail & ZIP download
                req_detail = urllib.request.Request(f"{base}/api/runs/{run_id}", headers=auth_hdr)
                with urllib.request.urlopen(req_detail) as resp:
                    detail = json.loads(resp.read().decode("utf-8"))
                    zip_url = detail["urls"]["bundle_zip"]

                req_zip = urllib.request.Request(f"{base}{zip_url}?download=1", headers=auth_hdr)
                with urllib.request.urlopen(req_zip) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
                    self.assertGreater(len(resp.read()), 1000)

                # Path traversal must be rejected
                req_bad = urllib.request.Request(f"{base}/api/files/{run_id}/../../config.yaml", headers=auth_hdr)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad)
                self.assertIn(ctx.exception.code, (400, 403, 404))

                # Authenticated POST /api/trigger
                req_trig = urllib.request.Request(
                    f"{base}/api/trigger",
                    data=json.dumps({"date": "2026-12-09", "pick": 2, "engine": "direct", "mock": True}).encode("utf-8"),
                    headers={**auth_hdr, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_trig) as resp:
                    self.assertEqual(resp.status, 202)
                    job = json.loads(resp.read().decode("utf-8"))["job"]

                deadline = time.time() + 20
                final_status = "running"
                while time.time() < deadline:
                    req_jobs = urllib.request.Request(f"{base}/api/jobs", headers=auth_hdr)
                    with urllib.request.urlopen(req_jobs) as resp:
                        jobs = json.loads(resp.read().decode("utf-8"))["jobs"]
                    matched = [j for j in jobs if j["job_id"] == job["job_id"]]
                    if matched and matched[0]["status"] != "running":
                        final_status = matched[0]["status"]
                        break
                    time.sleep(0.25)
                self.assertEqual(final_status, "completed")
            finally:
                server.shutdown()
                server.server_close()
                os.environ.pop("WEB_AUTH_USER", None)
                os.environ.pop("WEB_AUTH_PASS", None)


if __name__ == "__main__":
    unittest.main()
