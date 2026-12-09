"""Independent TDD unit tests for Milestone 2-A:
- anime_bday.sync_characters (upcoming enrichment + lazy single-character zh-CN & WebP avatar)
- anime_bday.codex_runner (Stage A cover anchor, Stage B batch_session/per_panel, redraw + previous/ archive)
- anime_bday.grid_composer (adaptive 1..10 grids, dual-set dedup, ArtifactRebuilder, ZIP excluding social_copy_zh)

Expected M2-A public callables (see docs/04_roadmap_and_collaboration.md §M2 接口契约):
- sync_characters.ensure_character_zh_enriched(db, character_id, *, allow_network=True, mock=False, avatar_downloader=None)
- sync_characters.enrich_upcoming_characters(db, *, days=30, today=None, allow_network=True, mock=False)
- codex_runner.plan_and_generate_cover(db, run_id, *, mock=False, progress_cb=None)
- codex_runner.generate_panels_from_cover(db, run_id, *, mock=False, progress_cb=None, batch_gen_fn=None, single_gen_fn=None)
- codex_runner.redraw_single_panel(db, run_id, panel_index, *, prompt=None, ref_paths=None, style_preset=None, mock=False, progress_cb=None, single_gen_fn=None)
- grid_composer.compose_adaptive_grid(images, *, output_clean, output_poster, output_clean_thumb, output_poster_thumb, character, grid_cfg, date_str, include_cover=False)
- grid_composer.ArtifactRebuilder(db) -> .rebuild_run(run_id)
- grid_composer.cleanup_previous_versions(db, run_id=None)
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from anime_bday.config import AppConfig
from anime_bday.db import (
    Database,
    compute_publication_revision,
    default_checkpoints,
    dump_checkpoints,
    load_checkpoints,
)
from anime_bday.models import CharacterInfo
from anime_bday.sync_characters import sync_index


def _make_png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (256, 256)) -> bytes:
    import io

    buf = io.BytesIO()
    img = Image.new("RGB", size, color)
    img.save(buf, format="PNG")
    img.close()
    return buf.getvalue()


def _write_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (256, 256)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = _make_png_bytes(color, size=size)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()[:16]


class M2SyncAndEnrichmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        env = patch.dict(os.environ, {"ADMIN_USER": "", "ADMIN_PASS": ""})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = AppConfig(root_dir=self.root)
        self.db = Database(self.cfg)
        self.addCleanup(self.db.close)
        self.db.initialize()

    def test_ensure_character_zh_enriched_is_lazy_and_idempotent_with_webp_avatar(self) -> None:
        from anime_bday.sync_characters import ensure_character_zh_enriched

        sync_index(
            self.db,
            [
                CharacterInfo(
                    source="anilist",
                    character_id="1001",
                    name_full="Makise Kurisu",
                    name_native="牧瀨紅莉栖",
                    series_title="Steins;Gate",
                    birthday_month=7,
                    birthday_day=25,
                    gender="Female",
                    favourites=9000,
                    image_url="https://example.invalid/kurisu.png",
                )
            ],
        )
        with self.db.connection() as conn:
            char_id = conn.execute("SELECT id FROM characters WHERE anilist_id=1001").fetchone()[0]

        avatar_png = _make_png_bytes((220, 90, 110), size=(600, 600))
        dl_calls = 0

        def fake_download(url: str) -> bytes:
            nonlocal dl_calls
            dl_calls += 1
            return avatar_png

        row = ensure_character_zh_enriched(
            self.db, char_id, allow_network=False, mock=True, avatar_downloader=fake_download
        )
        self.assertEqual(row["zh_enriched"], 1)
        self.assertTrue(row["zh_enriched_at"])
        self.assertEqual(row["name_zh"], "牧濑红莉栖")
        self.assertTrue(row["avatar_path"].startswith("avatars/"))
        self.assertTrue(row["avatar_path"].endswith(".webp"))
        avatar_file = self.cfg.data_path / row["avatar_path"]
        self.assertTrue(avatar_file.exists())
        with Image.open(avatar_file) as av:
            self.assertEqual(av.format, "WEBP")
            self.assertLessEqual(max(av.size), 256)

        # Second call is idempotent and performs no additional enrichment/download
        calls_before = dl_calls
        row2 = ensure_character_zh_enriched(
            self.db, char_id, allow_network=False, mock=True, avatar_downloader=fake_download
        )
        self.assertEqual(row2["zh_enriched"], 1)
        self.assertEqual(dl_calls, calls_before)

    def test_enrich_upcoming_characters_wraps_year_boundary_and_respects_gender(self) -> None:
        from anime_bday.sync_characters import enrich_upcoming_characters

        sync_index(
            self.db,
            [
                CharacterInfo("anilist", "2001", "Dec Heroine", name_native="雪乃", birthday_month=12, birthday_day=28, gender="Female", favourites=500),
                CharacterInfo("anilist", "2002", "Jan Heroine", name_native="櫻", birthday_month=1, birthday_day=10, gender="Female", favourites=400),
                CharacterInfo("anilist", "2003", "Far Heroine", name_native="藍", birthday_month=6, birthday_day=15, gender="Female", favourites=800),
                CharacterInfo("anilist", "2004", "Male Char", name_native="太郎", birthday_month=12, birthday_day=29, gender="Male", favourites=999),
            ],
        )

        stats = enrich_upcoming_characters(self.db, days=30, today=date(2026, 12, 20), allow_network=False, mock=True)
        self.assertEqual(stats["enriched"], 2)

        with self.db.connection() as conn:
            enriched_ids = {
                r["anilist_id"]
                for r in conn.execute("SELECT anilist_id FROM characters WHERE zh_enriched=1").fetchall()
            }
        self.assertEqual(enriched_ids, {2001, 2002})

    def test_sync_cli_accepts_enrich_days_flag_in_mock_mode(self) -> None:
        from anime_bday.sync_characters import main as sync_cli_main

        cfg_file = self.root / "sync.yaml"
        cfg_file.write_text(f"pipeline:\n  data_dir: '{(self.root / 'data').as_posix()}'\n", encoding="utf-8")
        with patch("builtins.print") as mock_print:
            rc = sync_cli_main(["--config", str(cfg_file), "--mock", "--limit", "2", "--enrich-days", "30"])
        self.assertEqual(rc, 0)
        payload = json.loads(mock_print.call_args[0][0])
        self.assertIn("enriched", payload)


class M2TwoStageEngineAndRedrawTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        env = patch.dict(os.environ, {"ADMIN_USER": "", "ADMIN_PASS": ""})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = AppConfig(root_dir=self.root)
        self.cfg.grid.tile_size = 256
        self.cfg.gpt_image.size = "256x256"
        self.db = Database(self.cfg)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.now = datetime(2026, 4, 7, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        sync_index(
            self.db,
            [
                CharacterInfo(
                    source="anilist",
                    character_id="4001",
                    name_full="Frieren",
                    name_native="フリーレン",
                    name_zh="芙莉莲",
                    series_title="Sousou no Frieren",
                    series_zh="葬送的芙莉莲",
                    birthday_month=4,
                    birthday_day=7,
                    gender="Female",
                    favourites=25000,
                )
            ],
        )

    def _insert_run(
        self,
        run_id: str,
        *,
        mode: str = "manual",
        style_preset: str = "classic_cel",
        date_str: str = "2026-04-07",
        published: int = 0,
        status: str = "queued",
    ) -> str:
        stamp = self.now.isoformat()
        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,published,checkpoints_json,created_at,updated_at)
                   VALUES(?,1,?,'04-07',?,?,'codex-mock',?,?,?, ?,?)""",
                (run_id, date_str, style_preset, mode, status, published, dump_checkpoints(default_checkpoints()), stamp, stamp),
            )
        return run_id

    def test_manual_two_stage_cover_gate_and_full_nine_panel_generation_mock(self) -> None:
        from anime_bday.codex_runner import generate_panels_from_cover, plan_and_generate_cover

        run_id = self._insert_run("2026-04-07_frieren_classic_cel_m1", mode="manual", style_preset="watercolor_soft")
        plan_and_generate_cover(self.db, run_id, mock=True)

        run_dir = self.cfg.data_path / "runs" / run_id
        with self.db.connection() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            panels = conn.execute("SELECT * FROM panels WHERE run_id=? ORDER BY panel_index", (run_id,)).fetchall()

        self.assertEqual(run["status"], "awaiting_cover_confirm")
        self.assertEqual(run["cover_confirmed"], 0)
        self.assertEqual(run["published"], 0)
        self.assertTrue(run["social_copy_zh"].strip())
        self.assertEqual([p["panel_index"] for p in panels], list(range(10)))
        self.assertEqual(panels[0]["image_path"], "cover/cover.png")
        self.assertEqual(panels[0]["thumb_path"], "thumbs/cover.webp")
        self.assertTrue((run_dir / "cover/cover.png").exists())
        self.assertTrue((run_dir / "thumbs/cover.webp").exists())
        # All panels start hidden while unpublished
        self.assertTrue(all(p["visibility"] == "hidden" for p in panels))

        # Stage B must reject before cover_confirmed=1
        with self.assertRaises((ValueError, RuntimeError)):
            generate_panels_from_cover(self.db, run_id, mock=True)

        # Confirm cover and run Stage B
        cp = load_checkpoints(run["checkpoints_json"])
        cp["cover"]["confirmed_version"] = panels[0]["version"]
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE runs SET cover_confirmed=1, checkpoints_json=? WHERE id=?",
                (dump_checkpoints(cp), run_id),
            )

        generate_panels_from_cover(self.db, run_id, mock=True)

        with self.db.connection() as conn:
            run2 = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            panels2 = conn.execute("SELECT * FROM panels WHERE run_id=? ORDER BY panel_index", (run_id,)).fetchall()

        self.assertEqual(run2["status"], "completed")
        # Manual run remains unpublished draft until explicit publication approval
        self.assertEqual(run2["published"], 0)
        for i in range(1, 10):
            self.assertEqual(panels2[i]["image_path"], f"panels/panel_{i:02d}.png")
            self.assertEqual(panels2[i]["thumb_path"], f"thumbs/panel_{i:02d}.webp")
            self.assertIn(panels2[i]["status"], ("generated", "mock"))
            self.assertTrue((run_dir / f"panels/panel_{i:02d}.png").exists())
            self.assertTrue((run_dir / f"thumbs/panel_{i:02d}.webp").exists())

    def test_stage_b_batch_session_uses_cover_as_first_ref_and_falls_back_on_missing_panel(self) -> None:
        from anime_bday.codex_runner import generate_panels_from_cover, plan_and_generate_cover

        self.cfg.codex.strategy = "batch_session"
        self.cfg.codex.batch_size = 3
        run_id = self._insert_run("2026-04-07_frieren_batch_b1", mode="auto")

        plan_and_generate_cover(self.db, run_id, mock=True)
        with self.db.connection() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            self.assertEqual(run["cover_confirmed"], 1)

        seen_batch_refs: list[list[Path]] = []
        fallback_indices: list[int] = []

        def fake_batch(batch_panels, ref_paths, staging_dir, **kwargs):
            seen_batch_refs.append(list(ref_paths))
            produced = {}
            for p in batch_panels:
                # Simulate panel 2 missed by batch session -> must fall back to per_panel for panel 2 only
                if p.index == 2:
                    continue
                out = Path(staging_dir) / f"panel_{p.index:02d}.png"
                _write_png(out, (100 + p.index * 10, 140, 200))
                produced[p.index] = out
            return produced

        def fake_single(panel, ref_paths, staging_dir, **kwargs):
            fallback_indices.append(panel.index)
            seen_batch_refs.append(list(ref_paths))
            out = Path(staging_dir) / f"panel_{panel.index:02d}.png"
            _write_png(out, (250, 180, 90))
            return out

        generate_panels_from_cover(
            self.db,
            run_id,
            mock=False,
            batch_gen_fn=fake_batch,
            single_gen_fn=fake_single,
        )

        # Cover MUST be the very first -i reference on every batch & fallback call
        self.assertGreaterEqual(len(seen_batch_refs), 4)
        for refs in seen_batch_refs:
            self.assertTrue(refs, "Reference list must include cover anchor")
            self.assertEqual(refs[0].name, "cover.png")
        # Only panel 2 triggered per_panel fallback
        self.assertEqual(fallback_indices, [2])

        with self.db.connection() as conn:
            run_done = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
            self.assertEqual(run_done["status"], "completed")

    def test_independent_cover_redraw_preserves_nine_panels_with_zero_regeneration_on_resume(self) -> None:
        """Contract docs/04 M2-A: redrawing cover after 9 panels exist must NOT invalidate panels 1..9."""
        from anime_bday.codex_runner import (
            generate_panels_from_cover,
            plan_and_generate_cover,
            redraw_single_panel,
        )

        run_id = self._insert_run("2026-04-07_frieren_covredraw_c1", mode="auto")
        plan_and_generate_cover(self.db, run_id, mock=True)
        generate_panels_from_cover(self.db, run_id, mock=True)

        run_dir = self.cfg.data_path / "runs" / run_id
        with self.db.connection() as conn:
            before_cp = load_checkpoints(conn.execute("SELECT checkpoints_json FROM runs WHERE id=?", (run_id,)).fetchone()[0])
            before_panel_digests = {
                str(i): (before_cp["panels"][str(i)]["image_sha256"], before_cp["panels"][str(i)]["cover_version"])
                for i in range(1, 10)
            }
            cover_v1_bytes = (run_dir / "cover/cover.png").read_bytes()

        # Redraw cover (panel_index=0) -> cover becomes v2, old cover archived to previous/cover_1.png
        redraw_single_panel(self.db, run_id, 0, prompt="Updated birthday cover portrait", mock=True)

        self.assertTrue((run_dir / "previous/cover_1.png").exists())
        self.assertTrue((run_dir / "previous/cover_1.webp").exists())
        self.assertEqual((run_dir / "previous/cover_1.png").read_bytes(), cover_v1_bytes)

        # Simulate restart + resume Stage B: ZERO panel generation calls must occur for panels 1..9!
        self.db.recover_interrupted()

        def fail_if_called(*args, **kwargs):
            raise AssertionError("Must not regenerate verified panels after cover-only redraw")

        generate_panels_from_cover(
            self.db,
            run_id,
            mock=False,
            batch_gen_fn=fail_if_called,
            single_gen_fn=fail_if_called,
        )

        with self.db.connection() as conn:
            after_cp = load_checkpoints(conn.execute("SELECT checkpoints_json FROM runs WHERE id=?", (run_id,)).fetchone()[0])
        for i in range(1, 10):
            self.assertEqual(
                (after_cp["panels"][str(i)]["image_sha256"], after_cp["panels"][str(i)]["cover_version"]),
                before_panel_digests[str(i)],
            )

        # Now explicitly redraw ONLY panel 3 -> other 8 panels remain completely untouched
        panel4_bytes_before = (run_dir / "panels/panel_04.png").read_bytes()
        redraw_single_panel(self.db, run_id, 3, prompt="Hold strawberry cake with both hands", mock=True)
        self.assertEqual((run_dir / "panels/panel_04.png").read_bytes(), panel4_bytes_before)
        self.assertTrue((run_dir / "previous/panel_03_1.png").exists())
        self.assertTrue((run_dir / "previous/panel_03_1.webp").exists())

    def test_consecutive_panel_redraws_archive_versions_and_failed_redraw_keeps_current(self) -> None:
        """Contract docs/04 M2-A: consecutive redraws archive _1 and _2; failed redraw preserves current file."""
        from anime_bday.codex_runner import (
            generate_panels_from_cover,
            plan_and_generate_cover,
            redraw_single_panel,
        )

        run_id = self._insert_run("2026-04-07_frieren_archive_a1", mode="auto")
        plan_and_generate_cover(self.db, run_id, mock=True)
        generate_panels_from_cover(self.db, run_id, mock=True)

        # Publish run first so we also verify published single-panel redraw stays published & panel stays hidden
        stamp = self.now.isoformat()
        with self.db.connection() as conn:
            conn.execute("UPDATE panels SET visibility='public' WHERE run_id=?", (run_id,))
            conn.execute("UPDATE runs SET published=1, updated_at=? WHERE id=?", (stamp, run_id))

        run_dir = self.cfg.data_path / "runs" / run_id
        v1_bytes = (run_dir / "panels/panel_03.png").read_bytes()

        # First redraw -> archives v1 as previous/panel_03_1.png, current becomes v2, visibility stays hidden
        redraw_single_panel(self.db, run_id, 3, prompt="Redraw attempt 2", mock=True)
        v2_bytes = (run_dir / "panels/panel_03.png").read_bytes()
        self.assertEqual((run_dir / "previous/panel_03_1.png").read_bytes(), v1_bytes)
        self.assertNotEqual(v2_bytes, v1_bytes)

        with self.db.connection() as conn:
            run_row = conn.execute("SELECT status, published FROM runs WHERE id=?", (run_id,)).fetchone()
            p3 = conn.execute("SELECT version, visibility, history_json FROM panels WHERE run_id=? AND panel_index=3", (run_id,)).fetchone()
        self.assertEqual(run_row["published"], 1)
        self.assertEqual(run_row["status"], "completed")
        self.assertEqual(p3["version"], 2)
        self.assertEqual(p3["visibility"], "hidden")
        self.assertEqual(len(json.loads(p3["history_json"])), 1)

        # Second redraw -> archives v2 as previous/panel_03_2.png, current becomes v3
        redraw_single_panel(self.db, run_id, 3, prompt="Redraw attempt 3", mock=True)
        v3_bytes = (run_dir / "panels/panel_03.png").read_bytes()
        self.assertEqual((run_dir / "previous/panel_03_1.png").read_bytes(), v1_bytes)
        self.assertEqual((run_dir / "previous/panel_03_2.png").read_bytes(), v2_bytes)
        self.assertNotEqual(v3_bytes, v2_bytes)

        # Failed redraw MUST preserve current v3 file, version=3, and archives untouched
        def fail_gen(*args, **kwargs):
            raise RuntimeError("Codex timeout")

        with self.assertRaises(RuntimeError):
            redraw_single_panel(self.db, run_id, 3, prompt="Should fail", mock=False, single_gen_fn=fail_gen)

        self.assertEqual((run_dir / "panels/panel_03.png").read_bytes(), v3_bytes)
        with self.db.connection() as conn:
            p3_after = conn.execute("SELECT version, visibility FROM panels WHERE run_id=? AND panel_index=3", (run_id,)).fetchone()
        self.assertEqual(p3_after["version"], 3)
        self.assertEqual(p3_after["visibility"], "hidden")


class M2AdaptiveGridAndRebuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        env = patch.dict(os.environ, {"ADMIN_USER": "", "ADMIN_PASS": ""})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = AppConfig(root_dir=self.root)
        self.cfg.grid.tile_size = 256
        self.db = Database(self.cfg)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.now = datetime(2026, 4, 7, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        sync_index(
            self.db,
            [
                CharacterInfo(
                    source="anilist",
                    character_id="5001",
                    name_full="Frieren",
                    name_zh="芙莉莲",
                    series_title="Sousou no Frieren",
                    series_zh="葬送的芙莉莲",
                    birthday_month=4,
                    birthday_day=7,
                    gender="Female",
                    favourites=25000,
                )
            ],
        )

    def _seed_completed_run(self, run_id: str, *, published: int = 1, include_cover: int = 0) -> Path:
        run_dir = self.cfg.data_path / "runs" / run_id
        cp = default_checkpoints()
        stamp = self.now.isoformat()

        cover_digest = _write_png(run_dir / "cover/cover.png", (255, 190, 210))
        cp["cover"].update(verified=True, version=1, image_sha256=cover_digest, confirmed_version=1)

        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO runs(id,character_id,date_str,birthday_mmdd,style_preset,mode,engine,
                                    status,cover_confirmed,include_cover_in_grid,published,
                                    theme_summary_zh,social_copy_zh,checkpoints_json,created_at,updated_at)
                   VALUES(?,1,'2026-04-07','04-07','classic_cel','auto','codex-mock',
                          'completed',1,?,?, '生日主题', '独一无二的社媒测试文案 #芙莉莲', ?, ?, ?)""",
                (run_id, include_cover, published, dump_checkpoints(cp), stamp, stamp),
            )
            conn.execute(
                """INSERT INTO panels(run_id,panel_index,time_label,title_zh,image_path,thumb_path,
                                      visibility,scheduled_visibility,status,version,updated_at)
                   VALUES(?,0,'COVER','封面','cover/cover.png','thumbs/cover.webp','public','public','mock',1,?)""",
                (run_id, stamp),
            )
            for i in range(1, 10):
                d = _write_png(run_dir / f"panels/panel_{i:02d}.png", (20 * i, 120, 255 - 20 * i))
                cp["panels"][str(i)] = {"version": 1, "cover_version": 1, "image_sha256": d}
                conn.execute(
                    """INSERT INTO panels(run_id,panel_index,time_label,title_zh,image_path,thumb_path,
                                          visibility,scheduled_visibility,status,version,updated_at)
                       VALUES(?,?,?,'分镜',?,?, 'public','public','mock',1,?)""",
                    (run_id, i, f"{7+i:02d}:30", f"panels/panel_{i:02d}.png", f"thumbs/panel_{i:02d}.webp", stamp),
                )
            conn.execute("UPDATE runs SET checkpoints_json=? WHERE id=?", (dump_checkpoints(cp), run_id))
        return run_dir

    def test_adaptive_grid_supports_all_counts_1_through_10(self) -> None:
        from anime_bday.grid_composer import compose_adaptive_grid

        char = CharacterInfo("anilist", "5001", "Frieren", name_zh="芙莉莲", series_zh="葬送的芙莉莲", birthday_month=4, birthday_day=7)
        src_dir = self.root / "tiles"
        all_imgs = []
        for i in range(10):
            p = src_dir / f"img_{i:02d}.png"
            _write_png(p, (25 * i, 110, 220 - 15 * i))
            all_imgs.append({"index": i, "time_label": "COVER" if i == 0 else f"{8+i:02d}:00", "title_zh": f"图{i}", "image_path": p})

        for count in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10):
            out_dir = self.root / f"out_{count}"
            out_dir.mkdir(parents=True, exist_ok=True)
            clean_p = out_dir / "clean.png"
            poster_p = out_dir / "poster.png"
            clean_t = out_dir / "clean.webp"
            poster_t = out_dir / "poster.webp"
            with self.subTest(count=count):
                compose_adaptive_grid(
                    all_imgs[:count],
                    output_clean=clean_p,
                    output_poster=poster_p,
                    output_clean_thumb=clean_t,
                    output_poster_thumb=poster_t,
                    character=char,
                    grid_cfg=self.cfg.grid,
                    date_str="2026-04-07",
                    include_cover=(count == 10),
                )
                for path in (clean_p, poster_p, clean_t, poster_t):
                    self.assertTrue(path.exists(), f"Missing output {path.name} for N={count}")
                with Image.open(clean_t) as th:
                    self.assertEqual(th.format, "WEBP")
                    self.assertLessEqual(max(th.size), 480)

    def test_rebuilder_dedups_identical_sets_isolates_visibility_and_excludes_social_copy_from_zips(self) -> None:
        from anime_bday.grid_composer import ArtifactRebuilder

        run_id = "2026-04-07_frieren_grid_g1"
        run_dir = self._seed_completed_run(run_id, published=1, include_cover=0)
        rebuilder = ArtifactRebuilder(self.db)

        # 1) All 9 panels public -> public & members sets identical -> deduplicated to same grid files!
        rebuilder.rebuild_run(run_id)
        with self.db.connection() as conn:
            r1 = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        self.assertEqual(r1["artifacts_dirty"], 0)
        self.assertTrue(r1["grid_public_clean_path"])
        self.assertEqual(r1["grid_members_clean_path"], r1["grid_public_clean_path"])
        self.assertEqual(r1["grid_members_poster_path"], r1["grid_public_poster_path"])

        # ZIPs MUST exclude social_copy_zh (including inside any metadata JSON)
        for zip_col in ("bundle_members_zip_path", "bundle_admin_zip_path"):
            zpath = run_dir / r1[zip_col]
            self.assertTrue(zpath.exists())
            with zipfile.ZipFile(zpath, "r") as zf:
                names = set(zf.namelist())
                self.assertNotIn("social_copy.txt", names)
                for name in names:
                    if name.endswith((".json", ".txt")):
                        text = zf.read(name).decode("utf-8", errors="ignore")
                        self.assertNotIn("独一无二的社媒测试文案", text)
                        self.assertNotIn("social_copy_zh", text)

        # Editing ONLY social_copy_zh must NOT change artifact input_signature or ZIP hashes
        zip_hash_before = hashlib.sha256((run_dir / r1["bundle_members_zip_path"]).read_bytes()).hexdigest()
        with self.db.connection() as conn:
            conn.execute("UPDATE runs SET social_copy_zh='修改后的全新社媒文案' WHERE id=?", (run_id,))
        rebuilder.rebuild_run(run_id)
        with self.db.connection() as conn:
            r1_after_copy = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        self.assertEqual(r1_after_copy["bundle_members_zip_path"], r1["bundle_members_zip_path"])
        self.assertEqual(
            hashlib.sha256((run_dir / r1_after_copy["bundle_members_zip_path"]).read_bytes()).hexdigest(),
            zip_hash_before,
        )

        # 2) Hide panel 9, set panel 8 to members-only -> public=7, members=8 (separate grid files!)
        with self.db.connection() as conn:
            conn.execute("UPDATE panels SET visibility='hidden', scheduled_visibility='hidden' WHERE run_id=? AND panel_index=9", (run_id,))
            conn.execute("UPDATE panels SET visibility='members', scheduled_visibility='members' WHERE run_id=? AND panel_index=8", (run_id,))
        rebuilder.rebuild_run(run_id)
        with self.db.connection() as conn:
            r2 = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()

        self.assertNotEqual(r2["grid_public_clean_path"], r2["grid_members_clean_path"])
        with zipfile.ZipFile(run_dir / r2["bundle_members_zip_path"], "r") as zf:
            names = set(zf.namelist())
            self.assertIn("panels/panel_08.png", names)
            self.assertNotIn("panels/panel_09.png", names)

        # Old unreferenced grid files should have been cleaned up
        self.assertFalse((run_dir / r1["grid_public_clean_path"]).exists())

        # 3) Hide ALL panels -> empty public/members sets clear pointers cleanly
        with self.db.connection() as conn:
            conn.execute("UPDATE panels SET visibility='hidden', scheduled_visibility='hidden' WHERE run_id=?", (run_id,))
        rebuilder.rebuild_run(run_id)
        with self.db.connection() as conn:
            r3 = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        self.assertEqual(r3["grid_public_clean_path"], "")
        self.assertEqual(r3["grid_members_clean_path"], "")
        self.assertEqual(r3["artifacts_dirty"], 0)

    def test_cleanup_previous_versions_skips_pending_swap_and_updates_history(self) -> None:
        from anime_bday.grid_composer import cleanup_previous_versions

        run_id = "2026-04-07_frieren_clean_p1"
        run_dir = self._seed_completed_run(run_id, published=1)
        _write_png(run_dir / "previous/panel_01_1.png", (10, 20, 30))
        _write_png(run_dir / "previous/panel_02_1.png", (40, 50, 60))

        with self.db.connection() as conn:
            cp = load_checkpoints(
                conn.execute("SELECT checkpoints_json FROM runs WHERE id=?", (run_id,)).fetchone()[0]
            )
        cp["pending_swap"] = {"panel_index": 2, "old_version": 1, "new_version": 2}
        h1 = json.dumps([{"version": 1, "image_path": "previous/panel_01_1.png", "thumb_path": "", "replaced_at": self.now.isoformat()}])
        h2 = json.dumps([{"version": 1, "image_path": "previous/panel_02_1.png", "thumb_path": "", "replaced_at": self.now.isoformat()}])
        with self.db.connection() as conn:
            conn.execute("UPDATE runs SET checkpoints_json=? WHERE id=?", (dump_checkpoints(cp), run_id))
            conn.execute("UPDATE panels SET history_json=? WHERE run_id=? AND panel_index=1", (h1, run_id))
            conn.execute("UPDATE panels SET history_json=? WHERE run_id=? AND panel_index=2", (h2, run_id))

        stats = cleanup_previous_versions(self.db, run_id=run_id)
        self.assertGreaterEqual(stats["deleted_files"], 1)
        self.assertFalse((run_dir / "previous/panel_01_1.png").exists())
        # Panel 2 is in pending_swap -> MUST NOT be deleted!
        self.assertTrue((run_dir / "previous/panel_02_1.png").exists())

        with self.db.connection() as conn:
            p1_hist = json.loads(conn.execute("SELECT history_json FROM panels WHERE run_id=? AND panel_index=1", (run_id,)).fetchone()[0])
            p2_hist = json.loads(conn.execute("SELECT history_json FROM panels WHERE run_id=? AND panel_index=2", (run_id,)).fetchone()[0])
        self.assertEqual(p1_hist, [])
        self.assertEqual(len(p2_hist), 1)


if __name__ == "__main__":
    unittest.main()
