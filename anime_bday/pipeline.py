from __future__ import annotations

import argparse
import copy
import json
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from anime_bday.codex_runner import ProgressCallback, check_codex_auth, run_codex_core, run_direct_generation
from anime_bday.config import AppConfig, load_config, now_tz, today_tz
from anime_bday.db import Database, dump_checkpoints, load_checkpoints
from anime_bday.presets import PRESETS
from anime_bday.run_store import create_run, run_directory, snapshot
from anime_bday.scheduler import SchedulerService
from anime_bday.sync_characters import ensure_character_zh_enriched, sync_index
from anime_bday.grid_composer import ArtifactRebuilder, compose_nine_grids, create_download_bundle
from anime_bday.models import CharacterInfo, RunManifest
from anime_bday.sources.anilist import AniListClient
from anime_bday.sources.bangumi import enrich_with_bangumi
from anime_bday.sources.mock_data import get_mock_birthday_characters
from anime_bday.sources.references import collect_reference_images
from anime_bday.sources.zh_name import resolve_mainland_zh_name


def _emit(cb: ProgressCallback, **payload: Any) -> None:
    if cb:
        try:
            cb(payload)
        except Exception:
            pass


def parse_target_date(raw: Optional[str], timezone: str = "Asia/Shanghai") -> Tuple[date, bool]:
    today = today_tz(timezone)
    if not raw or raw.lower() == "today":
        return today, True
    raw = raw.strip()
    if len(raw) == 5 and "-" in raw:
        m, d = raw.split("-", 1)
        dt = date(today.year, int(m), int(d))
        return dt, (dt.month == today.month and dt.day == today.day)
    dt = date.fromisoformat(raw)
    return dt, (dt.month == today.month and dt.day == today.day)


def localize_character_zh(character: CharacterInfo, cfg: AppConfig, mock: bool = False) -> CharacterInfo:
    """Ensure Mainland China Simplified Chinese name via Bangumi + Wikidata + zh.wikipedia."""
    if not mock and cfg.sources.enable_bangumi_enrichment:
        character = enrich_with_bangumi(character)
    character = resolve_mainland_zh_name(character, allow_network=not mock)
    return character


def fetch_candidates(
    cfg: AppConfig,
    target_dt: date,
    is_today: bool,
    preferred_gender: Optional[str] = None,
    character_query: Optional[str] = None,
    mock: bool = False,
    enrich_all_zh: bool = False,
) -> List[CharacterInfo]:
    if mock:
        chars = get_mock_birthday_characters(target_dt.month, target_dt.day)
        if character_query:
            q = character_query.lower()
            matched = [
                c for c in chars
                if q in c.name_full.lower() or q in c.name_zh.lower() or q in c.name_native.lower()
            ]
            if matched:
                return matched
        return chars

    client = AniListClient(
        cache_dir=cfg.data_path / "_cache",
        cache_ttl_days=cfg.sources.anilist_cache_ttl_days,
        index_pages=cfg.sources.anilist_index_pages,
    )
    if character_query:
        chars = client.search_character(character_query, limit=cfg.pipeline.top_candidates)
    else:
        chars = client.get_birthday_characters(
            month=target_dt.month,
            day=target_dt.day,
            preferred_gender=preferred_gender or cfg.pipeline.preferred_gender,
            top_n=cfg.pipeline.top_candidates,
            is_today=is_today,
        )

    if enrich_all_zh:
        chars = [localize_character_zh(c, cfg, mock=False) for c in chars]
    return chars


def run_pipeline(
    cfg: Optional[AppConfig] = None,
    target_date_str: Optional[str] = None,
    character_query: Optional[str] = None,
    pick_index: int = 1,
    preferred_gender: Optional[str] = None,
    engine_override: Optional[str] = None,
    mock: bool = False,
    fallback_to_direct: bool = True,
    resume: bool = True,
    concurrency_override: Optional[int] = None,
    progress_cb: ProgressCallback = None,
) -> RunManifest:
    cfg = cfg or load_config()
    if not mock and (engine_override or cfg.pipeline.engine) == "direct" and cfg.codex.image_mode != "api_tool":
        raise ValueError("Direct generation requires explicit api_tool configuration")
    target_dt, is_today = parse_target_date(target_date_str, cfg.scheduler.timezone)
    date_str = target_dt.isoformat()
    mmdd = f"{target_dt.month:02d}-{target_dt.day:02d}"

    _emit(progress_cb, stage="fetching", percent=5, message=f"正在获取 {mmdd} 的二次元寿星候选名单...")
    print(f"[1/5] 正在获取 {mmdd} 的二次元寿星候选名单...")
    candidates = fetch_candidates(
        cfg=cfg,
        target_dt=target_dt,
        is_today=is_today,
        preferred_gender=preferred_gender,
        character_query=character_query,
        mock=mock,
    )
    if not candidates:
        raise RuntimeError(f"未找到 {mmdd} 的角色数据，请检查网络或尝试 --sync-cache / --character 参数。")

    chosen_idx = max(0, min(len(candidates) - 1, pick_index - 1))
    character = localize_character_zh(candidates[chosen_idx], cfg, mock=mock)

    print(
        f"      已选定寿星: {character.display_name} ({character.name_full}) · "
        f"《{character.series_zh or character.series_title}》 [人气 {character.favourites}]"
    )
    _emit(
        progress_cb,
        stage="references",
        percent=12,
        character_name=character.display_name,
        message=f"已选定寿星「{character.display_name}」，正在采集参考图...",
    )

    run_id = f"{date_str}_{character.slug}"
    run_dir = cfg.data_path / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    (run_dir / "candidates.json").write_text(
        json.dumps([c.to_dict() for c in candidates], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (run_dir / "character_profile.json").write_text(
        json.dumps(character.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("[2/5] 正在采集参考图（官图 + Pixiv/Safebooru 热门图）...")
    references = collect_reference_images(
        character=character,
        ref_dir=run_dir / "references",
        cfg=cfg,
        mock=mock,
    )
    print(f"      已采集 {len(references)} 张参考图。")

    engine = (engine_override or cfg.pipeline.engine).lower()
    if mock and engine == "codex" and not cfg.codex_binary:
        engine = "direct"

    codex_log_path = ""
    mode_tag = f"codex/{cfg.codex.image_mode}" if engine == "codex" else engine
    eff_conc = concurrency_override or cfg.codex.max_concurrency
    print(
        f"[3/5] 核心生成阶段（引擎: {mode_tag}{' [MOCK]' if mock else ''}，并发={eff_conc}）"
        "— 规划「生日的一天」9宫格并并行生图..."
    )
    if engine == "codex":
        theme_summary, panels, log_file = run_codex_core(
            run_dir=run_dir,
            character=character,
            references=references,
            cfg=cfg,
            mock=mock,
            fallback_to_direct=fallback_to_direct,
            resume=resume,
            progress_cb=progress_cb,
            concurrency_override=eff_conc,
        )
        codex_log_path = str(log_file)
    else:
        theme_summary, panels = run_direct_generation(
            run_dir=run_dir,
            character=character,
            references=references,
            cfg=cfg,
            mock=mock,
            resume=resume,
            progress_cb=progress_cb,
            concurrency_override=eff_conc,
        )

    ok_count = sum(1 for p in panels if p.status in ("generated", "mock"))
    print(f"      分镜生图完成: {ok_count}/{len(panels)} 张成功。")

    _emit(
        progress_cb,
        stage="composing",
        percent=93,
        character_name=character.display_name,
        completed_panels=ok_count,
        total_panels=len(panels),
        message="正在合成 3×3 九宫格（纯净版 + 海报版）并打包 ZIP...",
    )
    print("[4/5] 正在拼接 3×3 九宫格（纯净版 + 海报版）并打包 ZIP...")
    clean_path, poster_path = compose_nine_grids(
        run_dir=run_dir,
        character=character,
        panels=panels,
        grid_cfg=cfg.grid,
        date_str=date_str,
    )

    status = "completed" if ok_count == 9 else ("partial" if ok_count > 0 else "failed")
    manifest = RunManifest(
        run_id=run_id,
        date_str=date_str,
        birthday_mmdd=mmdd,
        engine=f"{engine}-mock" if mock else engine,
        status=status,
        created_at=now_tz(cfg.scheduler.timezone).isoformat(timespec="seconds"),
        character=character.to_dict(),
        references=[r.to_dict() for r in references],
        panels=[p.to_dict() for p in panels],
        grid_clean_path=str(clean_path),
        grid_poster_path=str(poster_path),
        bundle_zip_path="",
        codex_log_path=codex_log_path,
        theme_summary_zh=theme_summary,
    )
    manifest_path = run_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    bundle_path = create_download_bundle(run_dir, date_str=date_str, slug=character.slug)
    manifest.bundle_zip_path = str(bundle_path)
    manifest_path.write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    _emit(
        progress_cb,
        stage="completed",
        percent=100,
        character_name=character.display_name,
        completed_panels=ok_count,
        total_panels=len(panels),
        message=f"全部完成！已生成「{character.display_name}」九宫格与下载包。",
    )
    print(f"[5/5] 全部完成！输出目录: {run_dir}")
    print(f"      - 纯净九宫格: {clean_path}")
    print(f"      - 海报九宫格: {poster_path}")
    print(f"      - 一键下载包: {bundle_path}")
    return manifest


def _calendar_command(cfg, args):
    cfg = copy.deepcopy(cfg)
    if args.mock:
        cfg.pipeline.data_dir = str(cfg.data_path / "_mock")
    if args.gender:
        cfg.pipeline.preferred_gender = args.gender
    if args.concurrency is not None:
        if args.concurrency < 1:
            raise ValueError("concurrency must be positive")
        cfg.codex.max_concurrency = args.concurrency
    db = Database(cfg)
    service = SchedulerService(db, mock=args.mock)
    try:
        db.initialize()
        if args.scheduler:
            service.start()
            try:
                while True:
                    time.sleep(30)
            except KeyboardInterrupt:
                return 0
            finally:
                service.stop()
        service.startup_reconcile()
        target, _ = parse_target_date(args.date, cfg.scheduler.timezone)
        rid = args.run_id
        if not rid:
            if args.mock:
                candidates = get_mock_birthday_characters(target.month, target.day)
                for c in candidates:
                    c.character_id = c.character_id.removeprefix("mock-")
                sync_index(db, candidates)
            rows = db.birthdays(target.strftime("%m-%d"))
            if args.character:
                query = args.character.casefold()
                with db.connection() as conn:
                    gender = cfg.pipeline.preferred_gender.lower()
                    candidates = conn.execute("SELECT * FROM characters WHERE ?='any' OR lower(gender)=? "
                                              "ORDER BY favourites DESC,id", (gender, gender))
                    rows = [r for r in candidates if any(query in r[k].casefold()
                            for k in ("name_full", "name_native", "name_zh"))]
            if args.list_today:
                print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
                return 0
            if not 1 <= args.pick <= len(rows):
                raise ValueError("No matching birthday candidate; synchronize the calendar with anime-bday-sync first")
            selected = ensure_character_zh_enriched(db, rows[args.pick-1]["id"], mock=args.mock)
            with db.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute("""SELECT id FROM runs WHERE character_id=? AND date_str=? AND mode=?
                                         AND style_preset=? ORDER BY created_at DESC LIMIT 1""",
                                       (selected["id"], target.isoformat(), args.mode, args.style)).fetchone()
                rid = existing[0] if existing and not args.no_resume else create_run(
                    conn, selected, target, mode=args.mode, style=args.style,
                    now=now_tz(cfg.scheduler.timezone), mock=args.mock)
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run, panels = snapshot(conn, rid)
            if args.confirm_cover:
                if run["status"] != "awaiting_cover_confirm":
                    raise ValueError("Run is not awaiting cover confirmation")
                cp = load_checkpoints(run["checkpoints_json"])
                cp["cover"]["confirmed_version"] = panels[0]["version"]
                conn.execute("UPDATE runs SET cover_confirmed=1,checkpoints_json=? WHERE id=?",
                             (dump_checkpoints(cp), rid))
            elif run["status"] == "awaiting_cover_confirm":
                print(f"{rid}: awaiting_cover_confirm")
                return 0
        if run["published"]:
            ArtifactRebuilder(db).rebuild_run(rid)
        else:
            job_id = service.enqueue_job("generate_full", run_id=rid)
            while True:
                service.run_next_job()
                with db.connection() as conn:
                    job = conn.execute("SELECT status,error FROM jobs WHERE id=?", (job_id,)).fetchone()
                if job["status"] == "completed":
                    break
                if job["status"] not in ("queued", "running"):
                    raise RuntimeError(job["error"] or job["status"])
                time.sleep(0.25)
        with db.connection() as conn:
            run, _ = snapshot(conn, rid)
        print(json.dumps({"run_id": rid, "status": run["status"], "published": bool(run["published"]),
                          "directory": str(run_directory(db, rid))}, ensure_ascii=False))
        return 0
    finally:
        db.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Anime Birthday 9-Grid Pipeline (AniList/Bangumi + Codex Subscription + Parallel ImageGen)"
    )
    parser.add_argument("--date", default="today", help="目标日期: today / YYYY-MM-DD / MM-DD")
    parser.add_argument("--character", default=None, help="手动指定角色名（跳过今日生日自动筛选）")
    parser.add_argument("--pick", type=int, default=1, help="选择人气排第 N 的今日寿星（默认 1）")
    parser.add_argument("--gender", default=None, choices=["female", "male", "any"], help="角色性别筛选")
    parser.add_argument("--engine", default=None, choices=["codex", "direct"], help="执行引擎：codex 或 direct")
    parser.add_argument("--concurrency", type=int, default=None, help="并行生图并发数（默认读取 config.yaml）")
    parser.add_argument("--no-fallback", action="store_true", help="严格要求 Codex 执行，不自动回退到 direct")
    parser.add_argument("--no-resume", action="store_true", help="忽略已有分镜，强制全部重新生成")
    parser.add_argument("--mock", action="store_true", help="离线干跑模式（生成模拟九宫格，不消耗订阅/API 额度）")
    parser.add_argument("--check-auth", action="store_true", help="检查云服务器上的 Codex CLI 安装与 ChatGPT 订阅登录状态")
    parser.add_argument("--list-today", action="store_true", help="仅列出今日（或指定日期）候选寿星（含大陆中文名），不生图")
    parser.add_argument("--sync-cache", action="store_true", help="同步 AniList 热门角色生日索引到本地缓存")
    parser.add_argument("--config", default=None, help="自定义 config.yaml 路径")

    parser.add_argument("--mode", choices=("auto","manual"), default="auto")
    parser.add_argument("--style", choices=tuple(PRESETS), default="classic_cel")
    parser.add_argument("--run-id", help="继续已有套图")
    parser.add_argument("--confirm-cover", action="store_true", help="确认 --run-id 的封面并继续")
    parser.add_argument("--scheduler", action="store_true", help="启动持久队列和定时心跳")
    args = parser.parse_args(argv)
    if args.confirm_cover and not args.run_id:
        parser.error("--confirm-cover requires --run-id")
    cfg = load_config(Path(args.config) if args.config else None)

    if args.check_auth:
        status = check_codex_auth(cfg)
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0 if status["logged_in"] else 2

    if args.sync_cache:
        if cfg.codex.image_mode == "subscription":
            from anime_bday.sync_characters import main as sync_main
            options = ["--config", str(args.config)] if args.config else []
            return sync_main(options + (["--mock"] if args.mock else []))
        client = AniListClient(
            cache_dir=cfg.data_path / "_cache",
            cache_ttl_days=cfg.sources.anilist_cache_ttl_days,
            index_pages=cfg.sources.anilist_index_pages,
        )
        rows = client.sync_popular_cache()
        print(f"已同步 {len(rows)} 位热门角色生日缓存 -> {client.cache_path}")
        return 0

    if (args.engine or cfg.pipeline.engine) == "codex" and cfg.codex.image_mode == "subscription":
        return _calendar_command(cfg, args)
    if not args.mock and cfg.codex.image_mode != "api_tool":
        parser.error("Direct generation requires explicit api_tool configuration")

    if args.list_today:
        target_dt, is_today = parse_target_date(args.date, cfg.scheduler.timezone)
        chars = fetch_candidates(
            cfg=cfg,
            target_dt=target_dt,
            is_today=is_today,
            preferred_gender=args.gender,
            character_query=args.character,
            mock=args.mock,
            enrich_all_zh=True,
        )
        print(json.dumps([c.to_dict() for c in chars], ensure_ascii=False, indent=2))
        return 0

    run_pipeline(
        cfg=cfg,
        target_date_str=args.date,
        character_query=args.character,
        pick_index=args.pick,
        preferred_gender=args.gender,
        engine_override=args.engine,
        mock=args.mock,
        fallback_to_direct=not args.no_fallback,
        resume=not args.no_resume,
        concurrency_override=args.concurrency,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
