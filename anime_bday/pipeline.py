from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional, Tuple

from anime_bday.codex_runner import check_codex_auth, run_codex_core, run_direct_generation
from anime_bday.config import AppConfig, load_config
from anime_bday.grid_composer import compose_nine_grids, create_download_bundle
from anime_bday.models import CharacterInfo, RunManifest
from anime_bday.sources.anilist import AniListClient
from anime_bday.sources.bangumi import enrich_with_bangumi
from anime_bday.sources.mock_data import get_mock_birthday_characters
from anime_bday.sources.references import collect_reference_images


def parse_target_date(raw: Optional[str]) -> Tuple[date, bool]:
    today = date.today()
    if not raw or raw.lower() == "today":
        return today, True
    raw = raw.strip()
    if len(raw) == 5 and "-" in raw:
        m, d = raw.split("-", 1)
        dt = date(today.year, int(m), int(d))
        return dt, (dt.month == today.month and dt.day == today.day)
    dt = date.fromisoformat(raw)
    return dt, (dt.month == today.month and dt.day == today.day)


def fetch_candidates(
    cfg: AppConfig,
    target_dt: date,
    is_today: bool,
    preferred_gender: Optional[str] = None,
    character_query: Optional[str] = None,
    mock: bool = False,
) -> List[CharacterInfo]:
    if mock:
        chars = get_mock_birthday_characters(target_dt.month, target_dt.day)
        if character_query:
            q = character_query.lower()
            matched = [c for c in chars if q in c.name_full.lower() or q in c.name_zh.lower() or q in c.name_native.lower()]
            if matched:
                return matched
        return chars

    client = AniListClient(
        cache_dir=cfg.data_path / "_cache",
        cache_ttl_days=cfg.sources.anilist_cache_ttl_days,
        index_pages=cfg.sources.anilist_index_pages,
    )
    if character_query:
        return client.search_character(character_query, limit=cfg.pipeline.top_candidates)

    return client.get_birthday_characters(
        month=target_dt.month,
        day=target_dt.day,
        preferred_gender=preferred_gender or cfg.pipeline.preferred_gender,
        top_n=cfg.pipeline.top_candidates,
        is_today=is_today,
    )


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
) -> RunManifest:
    cfg = cfg or load_config()
    target_dt, is_today = parse_target_date(target_date_str)
    date_str = target_dt.isoformat()
    mmdd = f"{target_dt.month:02d}-{target_dt.day:02d}"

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
    character = candidates[chosen_idx]
    if not mock and cfg.sources.enable_bangumi_enrichment:
        character = enrich_with_bangumi(character)

    print(f"      已选定寿星: {character.display_name} ({character.name_full}) · 《{character.series_title}》 [人气 {character.favourites}]")

    run_id = f"{date_str}_{character.slug}"
    run_dir = cfg.data_path / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    # Save candidate snapshot & character profile
    (run_dir / "candidates.json").write_text(
        json.dumps([c.to_dict() for c in candidates], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (run_dir / "character_profile.json").write_text(
        json.dumps(character.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"[2/5] 正在采集参考图（官图 + Pixiv/Safebooru 热门图）...")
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
    mode_tag = (
        f"codex/{cfg.codex.image_mode}"
        if engine == "codex"
        else engine
    )
    print(f"[3/5] 核心生成阶段（引擎: {mode_tag}{' [MOCK]' if mock else ''}）— 规划「生日的一天」9宫格并生图...")
    if engine == "codex":
        theme_summary, panels, log_file = run_codex_core(
            run_dir=run_dir,
            character=character,
            references=references,
            cfg=cfg,
            mock=mock,
            fallback_to_direct=fallback_to_direct,
            resume=resume,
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
        )

    ok_count = sum(1 for p in panels if p.status in ("generated", "mock"))
    print(f"      分镜生图完成: {ok_count}/{len(panels)} 张成功。")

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
        created_at=datetime.now().isoformat(timespec="seconds"),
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

    print(f"[5/5] 全部完成！输出目录: {run_dir}")
    print(f"      - 纯净九宫格: {clean_path}")
    print(f"      - 海报九宫格: {poster_path}")
    print(f"      - 一键下载包: {bundle_path}")
    return manifest


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Anime Birthday 9-Grid Pipeline (AniList/Bangumi + Codex + GPT Image)"
    )
    parser.add_argument("--date", default="today", help="目标日期: today / YYYY-MM-DD / MM-DD")
    parser.add_argument("--character", default=None, help="手动指定角色名（跳过今日生日自动筛选）")
    parser.add_argument("--pick", type=int, default=1, help="选择人气排第 N 的今日寿星（默认 1）")
    parser.add_argument("--gender", default=None, choices=["female", "male", "any"], help="角色性别筛选")
    parser.add_argument("--engine", default=None, choices=["codex", "direct"], help="执行引擎：codex 或 direct")
    parser.add_argument("--no-fallback", action="store_true", help="严格要求 Codex 执行，不自动回退到 direct")
    parser.add_argument("--no-resume", action="store_true", help="忽略已有分镜，强制全部重新生成（默认开启断点续跑以节省订阅额度）")
    parser.add_argument("--mock", action="store_true", help="离线干跑模式（生成模拟九宫格，不消耗订阅/API 额度）")
    parser.add_argument("--check-auth", action="store_true", help="检查云服务器上的 Codex CLI 安装与 ChatGPT 订阅登录状态")
    parser.add_argument("--list-today", action="store_true", help="仅列出今日（或指定日期）候选寿星，不生图")
    parser.add_argument("--sync-cache", action="store_true", help="同步 AniList 热门角色生日索引到本地缓存")
    parser.add_argument("--config", default=None, help="自定义 config.yaml 路径")

    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config) if args.config else None)

    if args.check_auth:
        status = check_codex_auth(cfg)
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0 if status["logged_in"] else 2

    if args.sync_cache:
        client = AniListClient(
            cache_dir=cfg.data_path / "_cache",
            cache_ttl_days=cfg.sources.anilist_cache_ttl_days,
            index_pages=cfg.sources.anilist_index_pages,
        )
        rows = client.sync_popular_cache()
        print(f"已同步 {len(rows)} 位热门角色生日缓存 -> {client.cache_path}")
        return 0

    if args.list_today:
        target_dt, is_today = parse_target_date(args.date)
        chars = fetch_candidates(
            cfg=cfg,
            target_dt=target_dt,
            is_today=is_today,
            preferred_gender=args.gender,
            character_query=args.character,
            mock=args.mock,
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
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
