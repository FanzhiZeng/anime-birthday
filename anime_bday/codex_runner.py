from __future__ import annotations

import json
import logging
import copy
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from PIL import Image

from anime_bday.config import AppConfig
from anime_bday.db import load_checkpoints, dump_checkpoints
from anime_bday.grid_composer import ArtifactRebuilder, invalidate_scopes
from anime_bday.presets import get_preset
from anime_bday.run_store import character_info, child, digest, run_directory, run_lock, signature, snapshot, thumbnail, timestamp
from anime_bday.sources.references import collect_reference_images
from anime_bday.models import CharacterInfo, PanelSpec, ReferenceImage
from anime_bday.sources.zh_name import is_clean_zh_cn, normalize_zh_cn
from anime_bday.tools.gpt_image_tool import generate_gpt_image, render_mock_panel

ProgressCallback = Optional[Callable[[Dict[str, Any]], None]]

DEFAULT_NINE_SLOTS: List[Dict[str, str]] = [
    {
        "time_label": "07:30",
        "title_zh": "清晨醒来",
        "title_en": "Morning Wake-up",
        "caption_zh": "迎着温柔晨光醒来，开启属于她的特别生日。",
        "mood": "soft pastel morning sunlight, airy curtains, warm peaceful smile",
        "outfit": "cozy loungewear or light morning pajamas fitting her character style",
        "scene": "stretching gently by a sunlit bedroom window with a small calendar highlighting her birthday and fresh morning breeze",
    },
    {
        "time_label": "09:30",
        "title_zh": "换上生日新装",
        "title_en": "Birthday Outfit",
        "caption_zh": "在镜子前整理头发与配饰，满怀期待准备出门。",
        "mood": "bright crisp morning light, sparkling cheerful atmosphere",
        "outfit": "stylish festive birthday outfit inspired by her signature colors and iconic accessories",
        "scene": "adjusting a ribbon or hairpin in front of a warm vanity mirror with birthday balloons softly visible in the background",
    },
    {
        "time_label": "11:30",
        "title_zh": "鲜花与祝福",
        "title_en": "Flowers & Wishes",
        "caption_zh": "收到一大束盛开的生日花束与满满的祝福卡片。",
        "mood": "vibrant daylight, blooming petals, joyful surprised expression",
        "outfit": "her festive birthday outfit with signature hairpin or emblem",
        "scene": "hugging a lush bouquet of seasonal flowers and holding a handwritten birthday card on a charming sunlit street",
    },
    {
        "time_label": "13:00",
        "title_zh": "生日午餐时光",
        "title_en": "Special Birthday Lunch",
        "caption_zh": "品尝最爱的精致料理，脸上洋溢着满足的笑容。",
        "mood": "warm sunlit restaurant interior, appetizing colors, happy relaxed vibe",
        "outfit": "her festive birthday outfit",
        "scene": "sitting at a cozy sunlit cafe table with a celebratory lunch dish and sparkling drink, smiling warmly at the viewer",
    },
    {
        "time_label": "15:30",
        "title_zh": "甜蜜下午茶",
        "title_en": "Afternoon Sweets",
        "caption_zh": "草莓帕菲与红茶相伴，悠闲享受午后甜点时刻。",
        "mood": "dreamy afternoon window light, pastel dessert tones, playful charm",
        "outfit": "her festive birthday outfit",
        "scene": "enjoying an ornate birthday parfait, macarons, and tea at a bright patisserie counter with a small birthday topper",
    },
    {
        "time_label": "17:30",
        "title_zh": "黄昏漫步留念",
        "title_en": "Golden Hour Stroll",
        "caption_zh": "在橘色晚霞下漫步街头，定格生日最温柔的一瞬。",
        "mood": "cinematic golden hour sunset glow, rim lighting, nostalgic elegance",
        "outfit": "her festive birthday outfit with light evening cardigan or scarf",
        "scene": "walking along a scenic riverside promenade or overlook during golden sunset, hair catching the breeze, glancing back with a radiant smile",
    },
    {
        "time_label": "19:30",
        "title_zh": "生日派对与许愿",
        "title_en": "Cake & Birthday Wish",
        "caption_zh": "烛光映亮眼眸，双手合十许下新的一岁的愿望。",
        "mood": "warm glowing candlelight, festive party garlands, heartfelt emotion",
        "outfit": "her festive birthday outfit with a cute mini birthday crown or celebratory ribbon",
        "scene": "clasping her hands to make a wish in front of a beautifully decorated birthday cake glowing with lit candles and confetti",
    },
    {
        "time_label": "21:30",
        "title_zh": "礼物与夜空烟火",
        "title_en": "Presents & Fireworks",
        "caption_zh": "怀抱精美礼盒仰望绚烂夜空，惊喜仍在继续。",
        "mood": "luminous night sky, dazzling bokeh fairy lights and distant fireworks",
        "outfit": "her festive birthday outfit with cozy evening wrap",
        "scene": "holding ribbon-wrapped birthday gift boxes on a balcony decorated with fairy lights while colorful fireworks bloom across the night sky",
    },
    {
        "time_label": "23:00",
        "title_zh": "晚安与生日日记",
        "title_en": "Goodnight Memories",
        "caption_zh": "在暖黄台灯下写完生日日记，带着微笑进入梦乡。",
        "mood": "intimate warm bedside lamp glow, peaceful serene night atmosphere",
        "outfit": "soft comfortable sleepwear matching her aesthetic",
        "scene": "sitting comfortably on her bed surrounded by birthday cards, bouquet, and gifts, holding a pen and open diary with a gentle contented smile",
    },
]

STORYBOARD_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "character_name_zh_cn": {
            "type": "string",
            "description": "中国大陆官方/通用简体中文角色名（严禁繁体或港台译名）",
        },
        "series_title_zh_cn": {
            "type": "string",
            "description": "中国大陆官方/通用简体中文作品名",
        },
        "theme_summary_zh": {"type": "string"},
        "panels": {
            "type": "array",
            "minItems": 9,
            "maxItems": 9,
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "time_label": {"type": "string"},
                    "title_zh": {"type": "string"},
                    "title_en": {"type": "string"},
                    "caption_zh": {"type": "string"},
                    "mood": {"type": "string"},
                    "outfit": {"type": "string"},
                    "prompt": {"type": "string"},
                },
                "required": [
                    "index",
                    "time_label",
                    "title_zh",
                    "title_en",
                    "caption_zh",
                    "mood",
                    "outfit",
                    "prompt",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["character_name_zh_cn", "series_title_zh_cn", "theme_summary_zh", "panels"],
    "additionalProperties": False,
}

CODEX_SUMMARY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "character_name_zh_cn": {"type": "string"},
        "series_title_zh_cn": {"type": "string"},
        "theme_summary_zh": {"type": "string"},
        "generated_count": {"type": "integer"},
        "failed_panels": {"type": "array", "items": {"type": "integer"}},
        "notes": {"type": "string"},
    },
    "required": [
        "character_name_zh_cn",
        "series_title_zh_cn",
        "theme_summary_zh",
        "generated_count",
        "failed_panels",
        "notes",
    ],
    "additionalProperties": False,
}

_IMG_PATH_RE = re.compile(
    r"(?:/[^\s\"'`<>|]+?\.(?:png|webp|jpg|jpeg)|[A-Za-z]:[\\/][^\s\"'`<>|]+?\.(?:png|webp|jpg|jpeg))",
    re.IGNORECASE,
)


def _emit(cb: ProgressCallback, **payload: Any) -> None:
    if cb:
        try:
            cb(payload)
        except Exception:
            pass


def _resolve_codex_binary(codex_bin: str) -> Optional[str]:
    """Resolve codex binary from PATH or common Linux nvm / npm-global install locations."""
    found = shutil.which(codex_bin)
    if found:
        return found
    p = Path(codex_bin)
    if p.is_file():
        return str(p)
    if codex_bin == "codex":
        candidates: List[Path] = [
            Path.home() / ".npm-global" / "bin" / "codex",
            Path.home() / ".local" / "bin" / "codex",
            Path("/usr/local/bin/codex"),
        ]
        nvm_root = Path.home() / ".nvm" / "versions" / "node"
        if nvm_root.exists():
            for node_dir in sorted(nvm_root.iterdir(), reverse=True):
                cand = node_dir / "bin" / "codex"
                if cand.is_file():
                    candidates.insert(0, cand)
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return None


def _build_codex_env(cfg: AppConfig, resolved_bin: Optional[str] = None) -> Dict[str, str]:
    """Build subprocess env for Codex; strip OPENAI_API_KEY in subscription mode and ensure node bin is on PATH."""
    env = os.environ.copy()
    if resolved_bin:
        bin_dir = str(Path(resolved_bin).resolve().parent)
        cur_path = env.get("PATH", "")
        parts = cur_path.split(os.pathsep) if cur_path else []
        if bin_dir not in parts:
            env["PATH"] = f"{bin_dir}{os.pathsep}{cur_path}" if cur_path else bin_dir
    if cfg.codex.image_mode == "subscription":
        env.pop("OPENAI_API_KEY", None)
        env.pop("OPENAI_BASE_URL", None)
    return env


def check_codex_auth(cfg: AppConfig) -> Dict[str, Any]:
    """Inspect Codex CLI installation and ChatGPT subscription login status."""
    codex_bin = cfg.codex_binary
    resolved = _resolve_codex_binary(codex_bin)
    auth_file = Path.home() / ".codex" / "auth.json"
    info: Dict[str, Any] = {
        "binary": codex_bin,
        "installed": bool(resolved),
        "resolved_path": resolved or "",
        "image_mode": cfg.codex.image_mode,
        "strategy": cfg.codex.strategy,
        "max_concurrency": cfg.codex.max_concurrency,
        "unset_openai_api_key": cfg.codex.unset_openai_api_key,
        "auth_file_exists": auth_file.exists(),
        "logged_in": False,
        "detail": "",
        "hint": "",
    }
    if not resolved:
        info["detail"] = f"未找到 Codex CLI ({codex_bin})"
        info["hint"] = "请先在云服务器上安装：npm install -g @openai/codex，然后执行 codex login --device-auth"
        return info

    try:
        proc = subprocess.run(
            [resolved, "login", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            env=_build_codex_env(cfg, resolved),
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        info["detail"] = out or f"exit_code={proc.returncode}"
        lower = out.lower()
        info["logged_in"] = proc.returncode == 0 and ("not logged" not in lower) and ("logged out" not in lower)
        if not info["logged_in"]:
            info["hint"] = (
                "请在云服务器上运行 `codex login --device-auth` 完成 ChatGPT 订阅登录，"
                "或将本机已登录的 `~/.codex/auth.json` 上传到云服务器。"
            )
    except Exception as exc:
        info["detail"] = f"检查登录状态失败: {exc}"
        info["hint"] = "请确认 Codex CLI 版本 >= 0.166 并完成 `codex login --device-auth`。"
    return info


def build_default_storyboard(character: CharacterInfo) -> Tuple[str, List[PanelSpec]]:
    """Build a character-aware 9-panel 'A Day in Her Birthday' storyboard."""
    series = character.series_title or "her anime world"
    bio_hint = character.description[:280] if character.description else ""
    theme_summary = (
        f"以「{character.display_name}生日的一天」为主线，串联清晨醒来、换装出门、鲜花祝福、"
        f"午餐与下午茶、黄昏漫步、烛光切蛋糕、夜空烟火与睡前日记共 9 个高光时刻。"
    )

    panels: List[PanelSpec] = []
    for idx, slot in enumerate(DEFAULT_NINE_SLOTS, start=1):
        prompt = (
            f"High-craft Japanese anime illustration, 1:1 square composition, panel {idx} of 9 in a cohesive "
            f"'A Day in Her Birthday' series featuring {character.name_full}"
            f"{f' ({character.name_native})' if character.name_native else ''} from {series}. "
            f"Faithfully preserve her exact face, hair color, hairstyle, eye color, and signature visual traits "
            f"from the provided reference images. "
            f"{f'Character traits: {bio_hint}. ' if bio_hint else ''}"
            f"Time of day: {slot['time_label']} ({slot['title_en']}). "
            f"Scene: {slot['scene']}. "
            f"Outfit: {slot['outfit']}. "
            f"Lighting & mood: {slot['mood']}. "
            f"Clean luminous cel-shading, expressive anime eyes, rich background storytelling, "
            f"wholesome SFW celebratory tone, no watermarks, no speech bubbles, no border frames."
        )
        panels.append(
            PanelSpec(
                index=idx,
                time_label=slot["time_label"],
                title_zh=slot["title_zh"],
                title_en=slot["title_en"],
                caption_zh=slot["caption_zh"],
                prompt=prompt,
                mood=slot["mood"],
                outfit=slot["outfit"],
            )
        )
    return theme_summary, panels


def _is_valid_image(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size < 200:
            return False
        with Image.open(path) as img:
            w, h = img.size
            return w >= 128 and h >= 128
    except Exception:
        return False


def _generated_images_dir() -> Path:
    return (Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "generated_images").resolve()


def _snapshot_candidate_images(run_dir: Path) -> Set[Path]:
    """Snapshot existing generated images in ~/.codex/generated_images and run_dir."""
    found: Set[Path] = set()
    search_roots = [
        _generated_images_dir(),
        run_dir,
    ]
    for root in search_roots:
        if not root.exists():
            continue
        for ext in ("*.png", "*.jpg", "*.jpeg", "*.webp"):
            for p in root.rglob(ext):
                if "references" not in p.parts:
                    found.add(p.resolve())
    return found


def _extract_image_paths_from_output(stdout_text: str, ref_set: Set[Path]) -> List[Path]:
    """
    Race-free extraction: inspect this worker's own Codex JSONL stdout for generated image paths
    (e.g. ~/.codex/generated_images/<thread>/<file>.png) while excluding input reference images.
    """
    candidates: List[Path] = []
    seen: Set[Path] = set()
    matches = _IMG_PATH_RE.findall(stdout_text or "")
    for line in (stdout_text or "").splitlines():
        try:
            values = [json.loads(line)]
        except ValueError:
            continue
        while values:
            value = values.pop()
            if isinstance(value, dict):
                values.extend(value.values())
            elif isinstance(value, list):
                values.extend(value)
            elif isinstance(value, str) and value.lower().endswith((".png", ".webp", ".jpg", ".jpeg")):
                if Path(value).is_absolute():
                    matches.append(value)
    for match in matches:
        cleaned = match.rstrip(".,;:)]}")
        p = Path(cleaned)
        try:
            rp = p.resolve()
        except Exception:
            continue
        if rp in seen or rp in ref_set or "references" in rp.parts:
            continue
        seen.add(rp)
        if _is_valid_image(rp):
            candidates.append(rp)
    return candidates


def _harvest_new_image(
    run_dir: Path,
    before: Set[Path],
    dest_path: Path,
    stdout_text: str = "",
    ref_paths: Optional[List[Path]] = None,
    claimed_paths: Optional[Set[Path]] = None,
    claim_lock: Optional[threading.Lock] = None,
    own_attempt_only: bool = False,
) -> bool:
    """
    Recover generated image for `dest_path` safely even under parallel execution:
      1) Direct file at `dest_path`
      2) Image path explicitly emitted in THIS subprocess's Codex JSONL stdout (100% race-free!)
      3) Fallback directory diff guarded by `claim_lock` + `claimed_paths`
    """
    if _is_valid_image(dest_path):
        return True

    ref_set = {p.resolve() for p in (ref_paths or []) if p.exists()}

    def _try_claim_and_save(cands: List[Path]) -> bool:
        for cand in cands:
            rc = cand.resolve()
            if claimed_paths is not None and claim_lock is not None:
                with claim_lock:
                    if rc in claimed_paths:
                        continue
                    claimed_paths.add(rc)
            try:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                with Image.open(rc) as img:
                    img.convert("RGB").save(dest_path, format="PNG")
                if _is_valid_image(dest_path):
                    return True
            except Exception:
                continue
        return False

    # Priority 1: Race-free paths emitted in this subprocess's own stdout (prefer generated_images)
    from_stdout = _extract_image_paths_from_output(stdout_text, ref_set)
    thread_dir = None
    if own_attempt_only:
        cache = _generated_images_dir()
        for line in stdout_text.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("type") != "thread.started":
                continue
            thread_id = event.get("thread_id")
            if isinstance(thread_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", thread_id):
                thread_dir = cache / thread_id
                break
        from_stdout = [p for p in from_stdout if p not in before and
                       (p.is_relative_to(run_dir.resolve()) or p.is_relative_to(thread_dir or cache))]
    if from_stdout:
        from_stdout.sort(
            key=lambda p: ("generated_images" in p.parts, p.stat().st_mtime),
            reverse=True,
        )
        if _try_claim_and_save(from_stdout):
            return True

    # Priority 2: Newly created file on disk not yet claimed by another worker
    after = _snapshot_candidate_images(run_dir)
    created = [p for p in (after - before) if p.exists() and p not in ref_set and _is_valid_image(p)]
    if own_attempt_only:
        created = [p for p in created if p.is_relative_to(run_dir.resolve()) or
                   (thread_dir is not None and p.is_relative_to(thread_dir))]
        if len(created) != 1:
            return False
    if created:
        created.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        if _try_claim_and_save(created):
            return True

    return False


def _run_codex_exec(
    resolved_bin: str,
    cfg: AppConfig,
    prompt: str,
    image_refs: List[Path],
    schema_path: Optional[Path] = None,
    output_last_msg: Optional[Path] = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        resolved_bin,
        "exec",
        "--skip-git-repo-check",
        "--sandbox",
        cfg.codex.sandbox,
        "--json",
        "-C",
        str(cfg.root_dir),
    ]
    if cfg.codex.model:
        cmd.extend(["-m", cfg.codex.model])
    for ref in image_refs:
        if ref.exists():
            cmd.extend(["-i", str(ref)])
    if schema_path is not None:
        cmd.extend(["--output-schema", str(schema_path)])
    if output_last_msg is not None:
        cmd.extend(["-o", str(output_last_msg)])
    cmd.append("-")

    return subprocess.run(
        cmd,
        input=prompt,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=cfg.codex.timeout_seconds,
        cwd=str(cfg.root_dir),
        env=_build_codex_env(cfg, resolved_bin),
    )


def _apply_codex_zh_cn_names(character: CharacterInfo, run_dir: Path, raw_json: Dict[str, Any]) -> None:
    """Apply Codex's Mainland China Simplified Chinese localization back to character_profile.json."""
    zh_char = normalize_zh_cn(str(raw_json.get("character_name_zh_cn") or ""))
    zh_series = normalize_zh_cn(str(raw_json.get("series_title_zh_cn") or ""))
    changed = False
    if is_clean_zh_cn(zh_char) and (not is_clean_zh_cn(character.name_zh) or character.name_zh != zh_char):
        character.name_zh = zh_char
        changed = True
    if is_clean_zh_cn(zh_series) and not character.series_zh:
        character.series_zh = zh_series
        changed = True
    if changed:
        (run_dir / "character_profile.json").write_text(
            json.dumps(character.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _plan_storyboard_with_codex(
    resolved_bin: str,
    run_dir: Path,
    character: CharacterInfo,
    ref_paths: List[Path],
    cfg: AppConfig,
    log_path: Path,
    log_lock: threading.Lock,
) -> Tuple[str, List[PanelSpec]]:
    """Ask Codex (subscription quota) to plan a lore-accurate 9-panel storyboard + Mainland China zh-CN name."""
    storyboard_path = run_dir / "storyboard.json"
    schema_path = run_dir / "storyboard_schema.json"
    schema_path.write_text(json.dumps(STORYBOARD_SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")

    prompt = f"""Read `{(run_dir / "character_profile.json").as_posix()}` and inspect the attached reference image(s).
Do NOT generate images yet. Your task is ONLY to plan a lore-accurate, visually cohesive 9-panel storyboard titled
"角色生日的一天" (A Day in Her Birthday) for {character.name_full} ({character.name_native})
from {character.series_title or 'her anime series'} (Birthday: {character.birthday_month:02d}-{character.birthday_day:02d}).

Requirements:
1. `character_name_zh_cn`: MUST be the official/widely-accepted **Mainland China Simplified Chinese (中国大陆简体)** name for this character (e.g., 芙莉莲 not 芙莉蓮, 蕾姆 not 雷姆, 牧濑红莉栖 not 牧瀨紅莉栖). Never leave empty and never use Romaji/Kana.
2. `series_title_zh_cn`: MUST be the official/widely-accepted **Mainland China Simplified Chinese** title of her anime/game series.
3. Create exactly 9 chronological panels (`index`: 1..9) spanning morning (`07:30`) to late night (`23:00`).
4. Customize every scene, food, prop, location, and outfit to authentically match this character's world, personality, and iconic visual traits from the attached reference images.
5. Each panel's `prompt` must be a rich, detailed English anime illustration prompt (1:1 square, unified high-craft Japanese anime cel-shaded style, exact facial/hair/eye consistency with the reference images, SFW, no watermarks, no speech bubbles, no border frames).
6. Return ONLY valid JSON matching the provided output schema.
"""
    proc = _run_codex_exec(
        resolved_bin=resolved_bin,
        cfg=cfg,
        prompt=prompt,
        image_refs=ref_paths,
        schema_path=schema_path,
        output_last_msg=storyboard_path,
    )
    with log_lock:
        with log_path.open("a", encoding="utf-8") as lf:
            lf.write(f"=== [storyboard_plan] exit={proc.returncode} ===\n{proc.stdout}\n")
            if proc.stderr:
                lf.write(f"[stderr]\n{proc.stderr}\n")

    if storyboard_path.exists():
        try:
            raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
            _apply_codex_zh_cn_names(character, run_dir, raw)
            panels = [PanelSpec.from_dict(p) for p in raw.get("panels", [])]
            if len(panels) == 9:
                return raw.get("theme_summary_zh", ""), sorted(panels, key=lambda p: p.index)
        except Exception:
            pass

    theme_summary, panels = build_default_storyboard(character)
    storyboard_path.write_text(
        json.dumps(
            {
                "character_name_zh_cn": character.display_name,
                "series_title_zh_cn": character.series_zh or character.series_title,
                "theme_summary_zh": theme_summary,
                "panels": [p.to_dict() for p in panels],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return theme_summary, panels


def _generate_one_panel_subscription(
    resolved_bin: str,
    run_dir: Path,
    character: CharacterInfo,
    panel: PanelSpec,
    ref_paths: List[Path],
    cfg: AppConfig,
    log_path: Path,
    log_lock: threading.Lock,
    claimed_paths: Set[Path],
    claim_lock: threading.Lock,
) -> Tuple[bool, str]:
    """Generate a single panel via Codex built-in `$imagegen` (ChatGPT subscription quota)."""
    out_path = run_dir / "panels" / f"panel_{panel.index:02d}.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    prompt = f"""$imagegen
Generate Panel {panel.index} of 9 ("{panel.time_label} {panel.title_en}" / {panel.title_zh}) for {character.display_name} ({character.name_full})'s birthday 9-grid.

CRITICAL RULES:
- Use your built-in image generation tool (`$imagegen` / `image_gen`) powered by the ChatGPT subscription.
- Do NOT write Python/SVG/HTML code to draw a fake image, and do NOT call external paid APIs.
- Use the attached reference image(s) to faithfully preserve {character.name_full}'s exact hair color, hairstyle, eye color, face, and iconic character design.
- Aspect ratio: 1:1 square (1024x1024), full-bleed Japanese anime illustration, no frames, no watermarks, no speech bubbles, SFW.
- Save or copy the generated PNG image to this exact path: `{out_path.as_posix()}`

Illustration Prompt:
{panel.prompt}

After saving `{out_path.as_posix()}`, confirm the file exists and reply briefly with "DONE".
"""
    last_err = ""
    attempts = max(1, cfg.codex.panel_retries + 1)
    for attempt in range(1, attempts + 1):
        before = _snapshot_candidate_images(run_dir)
        try:
            proc = _run_codex_exec(
                resolved_bin=resolved_bin,
                cfg=cfg,
                prompt=prompt,
                image_refs=ref_paths,
            )
            with log_lock:
                with log_path.open("a", encoding="utf-8") as lf:
                    lf.write(f"=== [panel_{panel.index:02d} attempt={attempt}] exit={proc.returncode} ===\n")
                    lf.write((proc.stdout or "") + "\n")
                    if proc.stderr:
                        lf.write(f"[stderr]\n{proc.stderr}\n")

            if _harvest_new_image(
                run_dir=run_dir,
                before=before,
                dest_path=out_path,
                stdout_text=proc.stdout or "",
                ref_paths=ref_paths,
                claimed_paths=claimed_paths,
                claim_lock=claim_lock,
            ):
                return True, ""
            last_err = f"Codex exited with code {proc.returncode} but did not produce {out_path.name}"
        except Exception as exc:
            last_err = str(exc)
            with log_lock:
                with log_path.open("a", encoding="utf-8") as lf:
                    lf.write(f"=== [panel_{panel.index:02d} attempt={attempt}] exception: {exc} ===\n")

        if attempt < attempts:
            time.sleep(max(2, cfg.codex.panel_cooldown_seconds))

    return False, last_err


def _save_storyboard_locked(
    storyboard_path: Path,
    character: CharacterInfo,
    theme_summary: str,
    panels: List[PanelSpec],
    lock: threading.Lock,
) -> None:
    with lock:
        storyboard_path.write_text(
            json.dumps(
                {
                    "character_name_zh_cn": character.display_name,
                    "series_title_zh_cn": character.series_zh or character.series_title,
                    "theme_summary_zh": theme_summary,
                    "panels": [p.to_dict() for p in sorted(panels, key=lambda x: x.index)],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


def _run_parallel_panels(
    panels: List[PanelSpec],
    worker_fn: Callable[[PanelSpec], Tuple[bool, str, str]],
    max_workers: int,
    stagger_seconds: float,
    on_panel_update: Callable[[int, str, str], None],
) -> None:
    """Execute panel generation concurrently with clean staggered starts and progress updates."""
    workers = max(1, min(len(panels), max_workers))
    if workers == 1:
        for panel in panels:
            on_panel_update(panel.index, "running", "")
            ok, img_path, err = worker_fn(panel)
            on_panel_update(panel.index, "done" if ok else "failed", err if not ok else img_path)
        return

    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {}
        for idx, panel in enumerate(panels):
            if idx > 0 and stagger_seconds > 0:
                time.sleep(stagger_seconds)
            on_panel_update(panel.index, "running", "")
            fut = pool.submit(worker_fn, panel)
            future_map[fut] = panel

        for fut in as_completed(future_map):
            panel = future_map[fut]
            try:
                ok, img_path, err = fut.result()
                on_panel_update(panel.index, "done" if ok else "failed", err if not ok else img_path)
            except Exception as exc:
                on_panel_update(panel.index, "failed", str(exc))


def run_direct_generation(
    run_dir: Path,
    character: CharacterInfo,
    references: List[ReferenceImage],
    cfg: AppConfig,
    mock: bool = False,
    resume: bool = True,
    progress_cb: ProgressCallback = None,
    concurrency_override: Optional[int] = None,
) -> Tuple[str, List[PanelSpec]]:
    """Parallel direct Python execution engine (used for --mock or explicit --engine direct)."""
    storyboard_path = run_dir / "storyboard.json"
    panels_dir = run_dir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    save_lock = threading.Lock()

    if storyboard_path.exists():
        raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
        _apply_codex_zh_cn_names(character, run_dir, raw)
        theme_summary = raw.get("theme_summary_zh", "")
        panels = sorted([PanelSpec.from_dict(p) for p in raw.get("panels", [])], key=lambda p: p.index)
    else:
        theme_summary, panels = build_default_storyboard(character)
        _save_storyboard_locked(storyboard_path, character, theme_summary, panels, save_lock)

    ref_paths = [Path(r.local_path) for r in references[: cfg.gpt_image.max_refs_per_call]]
    panel_states: Dict[int, str] = {}
    todo_panels: List[PanelSpec] = []

    for panel in panels:
        out_path = panels_dir / f"panel_{panel.index:02d}.png"
        if resume and _is_valid_image(out_path):
            panel.image_path = str(out_path)
            panel.status = "mock" if mock else "generated"
            panel.error = ""
            panel_states[panel.index] = "done"
        else:
            panel_states[panel.index] = "pending"
            todo_panels.append(panel)

    state_lock = threading.Lock()
    panel_by_idx = {p.index: p for p in panels}

    def emit_progress(msg: str) -> None:
        done_cnt = sum(1 for s in panel_states.values() if s == "done")
        fail_cnt = sum(1 for s in panel_states.values() if s == "failed")
        finished = done_cnt + fail_cnt
        pct = 25 + int((finished / max(1, len(panels))) * 65)
        _emit(
            progress_cb,
            stage="generating",
            percent=min(90, pct),
            message=msg,
            completed_panels=done_cnt,
            failed_panels=fail_cnt,
            total_panels=len(panels),
            panel_states={str(k): v for k, v in sorted(panel_states.items())},
        )

    emit_progress(f"准备并行生成 {len(todo_panels)} 张分镜（并发数 {concurrency_override or cfg.codex.max_concurrency}）...")

    def _worker(panel: PanelSpec) -> Tuple[bool, str, str]:
        out_path = panels_dir / f"panel_{panel.index:02d}.png"
        try:
            generate_gpt_image(
                prompt=panel.prompt,
                output_path=out_path,
                ref_paths=ref_paths,
                model=cfg.gpt_image.model,
                size=cfg.gpt_image.size,
                quality=cfg.gpt_image.quality,
                mock=mock,
                panel_index=panel.index,
                time_label=panel.time_label,
                title=panel.title_zh,
                character_name=character.display_name,
            )
            return True, str(out_path), ""
        except Exception as exc:
            return False, "", str(exc)

    def _on_update(idx: int, st: str, detail: str) -> None:
        p = panel_by_idx[idx]
        with state_lock:
            panel_states[idx] = st
            if st == "done":
                p.image_path = detail
                p.status = "mock" if mock else "generated"
                p.error = ""
                done_cnt = sum(1 for s in panel_states.values() if s == "done")
                print(f"      ✓ Panel {idx:02d}/09 ({p.time_label} {p.title_zh}) 完成 [{done_cnt}/9]")
                emit_progress(f"已完成 {done_cnt}/9 张：{p.time_label} {p.title_zh}")
            elif st == "failed":
                p.status = "failed"
                p.error = detail
                print(f"      ✗ Panel {idx:02d}/09 ({p.time_label} {p.title_zh}) 失败: {detail}")
                emit_progress(f"Panel {idx:02d} 失败，继续其余分镜...")
            else:
                emit_progress(f"正在并行绘制 Panel {idx:02d} ({p.title_zh})...")
        if st in ("done", "failed"):
            _save_storyboard_locked(storyboard_path, character, theme_summary, panels, save_lock)

    max_w = concurrency_override or cfg.codex.max_concurrency
    _run_parallel_panels(
        panels=todo_panels,
        worker_fn=_worker,
        max_workers=max_w,
        stagger_seconds=0.05 if mock else cfg.codex.stagger_seconds,
        on_panel_update=_on_update,
    )
    _save_storyboard_locked(storyboard_path, character, theme_summary, panels, save_lock)
    return theme_summary, panels


def run_codex_core(
    run_dir: Path,
    character: CharacterInfo,
    references: List[ReferenceImage],
    cfg: AppConfig,
    mock: bool = False,
    fallback_to_direct: bool = True,
    resume: bool = True,
    progress_cb: ProgressCallback = None,
    concurrency_override: Optional[int] = None,
) -> Tuple[str, List[PanelSpec], Path]:
    """
    Core Codex orchestrator with parallel panel generation & real-time progress hooks.
    Default mode (`codex.image_mode == "subscription"`) uses ChatGPT Plus/Pro subscription quota
    via Codex's built-in `$imagegen` + `-i` reference images (zero OPENAI_API_KEY needed).
    """
    log_path = run_dir / "codex_events.log"
    panels_dir = run_dir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    storyboard_path = run_dir / "storyboard.json"
    ref_paths = [Path(r.local_path) for r in references[: cfg.gpt_image.max_refs_per_call]]
    max_workers = max(1, int(concurrency_override or cfg.codex.max_concurrency))

    if mock:
        log_path.write_text(
            "MOCK mode active: bypassing Codex CLI to avoid consuming ChatGPT subscription quota.\n",
            encoding="utf-8",
        )
        theme_summary, panels = run_direct_generation(
            run_dir=run_dir,
            character=character,
            references=references,
            cfg=cfg,
            mock=True,
            resume=resume,
            progress_cb=progress_cb,
            concurrency_override=max_workers,
        )
        return theme_summary, panels, log_path

    codex_bin = cfg.codex_binary
    resolved_bin = _resolve_codex_binary(codex_bin)
    if not resolved_bin:
        msg = (
            f"未找到 Codex CLI ({codex_bin})。请在云服务器上运行 `npm install -g @openai/codex`，"
            "随后运行 `codex login --device-auth` 登录你的 ChatGPT 订阅账号。"
        )
        log_path.write_text(msg + "\n", encoding="utf-8")
        if cfg.codex.image_mode == "api_tool" and fallback_to_direct:
            theme_summary, panels = run_direct_generation(
                run_dir, character, references, cfg, mock=False, resume=resume,
                progress_cb=progress_cb, concurrency_override=max_workers,
            )
            return theme_summary, panels, log_path
        raise RuntimeError(msg)

    log_lock = threading.Lock()
    save_lock = threading.Lock()
    claim_lock = threading.Lock()
    claimed_paths: Set[Path] = set()

    if cfg.codex.image_mode == "subscription":
        auth = check_codex_auth(cfg)
        if not auth["logged_in"]:
            err = f"Codex 尚未登录 ChatGPT 订阅账号：{auth['detail']}。{auth['hint']}"
            log_path.write_text(err + "\n", encoding="utf-8")
            raise RuntimeError(err)

        # Step A: Plan storyboard + guarantee Mainland China zh-CN name
        if resume and storyboard_path.exists():
            raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
            _apply_codex_zh_cn_names(character, run_dir, raw)
            theme_summary = raw.get("theme_summary_zh", "")
            panels = sorted([PanelSpec.from_dict(p) for p in raw.get("panels", [])], key=lambda p: p.index)
            print("      [Codex 订阅模式 / 断点续跑] 复用已有 storyboard.json，并行补齐缺失分镜...")
        else:
            _emit(
                progress_cb,
                stage="storyboard",
                percent=20,
                message=f"Codex 正在为「{character.display_name}」规划 9 宫格分镜与大陆中文译名...",
                character_name=character.display_name,
            )
            print("      [Codex 订阅模式 / Step A] 正在规划 9 宫格分镜并核对大陆版中文名...")
            theme_summary, panels = _plan_storyboard_with_codex(
                resolved_bin, run_dir, character, ref_paths, cfg, log_path, log_lock
            )
            print(f"      角色中文名确认: {character.display_name}" + (f" · 《{character.series_zh}》" if character.series_zh else ""))

        # Step B: Parallel `$imagegen` generation across missing panels
        panel_states: Dict[int, str] = {}
        todo_panels: List[PanelSpec] = []
        for panel in panels:
            out_path = panels_dir / f"panel_{panel.index:02d}.png"
            if resume and _is_valid_image(out_path):
                panel.image_path = str(out_path)
                panel.status = "generated"
                panel.error = ""
                panel_states[panel.index] = "done"
                print(f"      - Panel {panel.index:02d}/09 ({panel.time_label} {panel.title_zh}): 已存在，跳过")
            else:
                panel_states[panel.index] = "pending"
                todo_panels.append(panel)

        panel_by_idx = {p.index: p for p in panels}
        state_lock = threading.Lock()

        def emit_progress(msg: str) -> None:
            done_cnt = sum(1 for s in panel_states.values() if s == "done")
            fail_cnt = sum(1 for s in panel_states.values() if s == "failed")
            finished = done_cnt + fail_cnt
            pct = 25 + int((finished / max(1, len(panels))) * 65)
            _emit(
                progress_cb,
                stage="generating",
                percent=min(90, pct),
                message=msg,
                character_name=character.display_name,
                completed_panels=done_cnt,
                failed_panels=fail_cnt,
                total_panels=len(panels),
                panel_states={str(k): v for k, v in sorted(panel_states.items())},
            )

        print(f"      [Codex 订阅模式 / Step B] 启动并行生图：待生成 {len(todo_panels)} 张，并发度={max_workers}...")
        emit_progress(f"并行调用 Codex $imagegen 中（并发 {max_workers}，共 {len(todo_panels)} 张待生成）...")

        def _worker(panel: PanelSpec) -> Tuple[bool, str, str]:
            out_path = panels_dir / f"panel_{panel.index:02d}.png"
            ok, err_msg = _generate_one_panel_subscription(
                resolved_bin=resolved_bin,
                run_dir=run_dir,
                character=character,
                panel=panel,
                ref_paths=ref_paths,
                cfg=cfg,
                log_path=log_path,
                log_lock=log_lock,
                claimed_paths=claimed_paths,
                claim_lock=claim_lock,
            )
            return ok, str(out_path), err_msg

        def _on_update(idx: int, st: str, detail: str) -> None:
            p = panel_by_idx[idx]
            with state_lock:
                panel_states[idx] = st
                if st == "done":
                    p.image_path = detail
                    p.status = "generated"
                    p.error = ""
                    done_cnt = sum(1 for s in panel_states.values() if s == "done")
                    print(f"      ✓ Panel {idx:02d}/09 ({p.time_label} {p.title_zh}) 完成 [{done_cnt}/9]")
                    emit_progress(f"已完成 {done_cnt}/9 张：{p.time_label} {p.title_zh}")
                elif st == "failed":
                    p.status = "failed"
                    p.error = detail
                    print(f"      ✗ Panel {idx:02d}/09 ({p.time_label} {p.title_zh}) 失败: {detail}")
                    emit_progress(f"Panel {idx:02d} 失败，其余并行任务继续...")
                else:
                    print(f"      → Panel {idx:02d}/09 ({p.time_label} {p.title_zh}) 开始生成...")
                    emit_progress(f"正在并行绘制 Panel {idx:02d} ({p.title_zh})...")
            if st in ("done", "failed"):
                _save_storyboard_locked(storyboard_path, character, theme_summary, panels, save_lock)

        _run_parallel_panels(
            panels=todo_panels,
            worker_fn=_worker,
            max_workers=max_workers,
            stagger_seconds=cfg.codex.stagger_seconds,
            on_panel_update=_on_update,
        )
        _save_storyboard_locked(storyboard_path, character, theme_summary, panels, save_lock)
        return theme_summary, panels, log_path

    # Explicit api_tool mode: plan with Codex, then run parallel gpt_image_tool
    theme_summary, panels = _plan_storyboard_with_codex(
        resolved_bin, run_dir, character, ref_paths, cfg, log_path, log_lock
    )
    _save_storyboard_locked(storyboard_path, character, theme_summary, panels, save_lock)
    theme_summary, panels = run_direct_generation(
        run_dir=run_dir,
        character=character,
        references=references,
        cfg=cfg,
        mock=False,
        resume=resume,
        progress_cb=progress_cb,
        concurrency_override=max_workers,
    )
    return theme_summary, panels, log_path


def _subscription_exec(db, root, prompt, refs, **options):
    cfg = replace(db.cfg, root_dir=root)
    if cfg.codex.image_mode != "subscription":
        raise ValueError("The two-stage engine requires subscription image mode")
    auth = check_codex_auth(cfg)
    if not auth["logged_in"] or re.search(r"api[\s_-]*key", auth["detail"], re.I):
        raise RuntimeError("Codex needs an active ChatGPT subscription login for image generation")
    if not re.search(r"chatgpt|oauth", auth["detail"], re.I):
        # Some CLI builds only print "Logged in". Check the stored mode when available.
        auth_file = _generated_images_dir().parent / "auth.json"
        if auth_file.is_file():
            account = json.loads(auth_file.read_text(encoding="utf-8"))
            mode = str(account.get("auth_mode", "")).lower()
            if re.fullmatch(r"api[\s_-]*key", mode) or (not mode and account.get("OPENAI_API_KEY") and not account.get("tokens")):
                raise RuntimeError("API-key login cannot generate subscription images")
    proc = _run_codex_exec(auth["resolved_path"], cfg, prompt, refs, **options)
    with (root / "codex_events.log").open("a", encoding="utf-8") as log:
        log.write(proc.stdout + "\n" + proc.stderr + "\n")
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, "codex exec", output=proc.stdout)
    return proc.stdout


def _make_plan(db, root, char, refs, style, mock):
    if mock:
        theme, specs = build_default_storyboard(char)
        return dict(theme_summary_zh=theme, social_copy_zh=f"{char.display_name}，生日快乐！ #{char.series_zh or char.series_title}",
                    cover_prompt=f"Birthday portrait of {char.display_name}, wearing her signature outfit.",
                    panels=[p.to_dict() for p in specs])
    schema = copy.deepcopy(STORYBOARD_SCHEMA)
    for name in ("cover_prompt", "social_copy_zh"):
        schema["properties"][name] = {"type": "string"}
        schema["required"].append(name)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        schema_path = Path(tmp) / "schema.json"
        output = Path(tmp) / "plan.json"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        times = [slot["time_label"] for slot in DEFAULT_NINE_SLOTS]
        prompt = style.apply(f"Plan nine distinct wholesome birthday moments for {char.to_dict()}. "
                             f"Use indices 1..9 in order, times {times}. Write English illustration prompts, "
                             "a consistent cover portrait prompt, Mainland Chinese names, captions and social copy "
                             "with hashtags. Use the attached references. Return the requested JSON only.")
        _subscription_exec(db, root, prompt, refs, schema_path=schema_path, output_last_msg=output)
        plan = json.loads(output.read_text(encoding="utf-8"))
        if [(p["index"], p["time_label"]) for p in plan["panels"]] != list(enumerate(times, 1)):
            raise ValueError("Storyboard indices or chronology are invalid")
        if not all(plan[k].strip() for k in ("cover_prompt", "theme_summary_zh", "social_copy_zh")):
            raise ValueError("Incomplete storyboard")
        _apply_codex_zh_cn_names(char, root, plan)
        return plan


def _panel_spec(row):
    return PanelSpec.from_dict(dict(row, index=row["panel_index"]))


def _render_batch(panels, refs, stage, *, db, root, char, mock):
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    out = {p.index: stage / f"panel_{p.index:02d}.png" for p in panels}
    if mock:
        for p in panels:
            render_mock_panel(out[p.index], p.prompt, db.cfg.gpt_image.size, p.index,
                              p.time_label, p.title_zh, char.display_name)
    else:
        tasks = [{"index": p.index, "prompt": p.prompt, "save_png": str(out[p.index])} for p in panels]
        prompt = ("$imagegen\nGenerate one separate full-bleed square SFW anime illustration for each item. "
                  "Use only built-in subscription image generation. Preserve the character in the references. "
                  "No external API, placeholder art, watermarks or text bubbles. Save each PNG at its exact path.\n"
                  + json.dumps(tasks, ensure_ascii=False))
        single = len(panels) == 1
        before = _snapshot_candidate_images(stage) if single else set()
        try:
            stdout = _subscription_exec(db, root, prompt, refs)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            stdout = exc.stdout or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", errors="replace")
        if single:
            target = out[panels[0].index]
            if not target.is_file():
                _harvest_new_image(stage, before, target, stdout_text=stdout, ref_paths=refs, own_attempt_only=True)
    return out


def _render_single(panel, refs, stage, **kwargs):
    return _render_batch([panel], refs, stage, **kwargs)[panel.index]


def _checked_output(path, stage):
    path = Path(path).resolve()
    if not path.is_relative_to(Path(stage).resolve()) or not path.is_file():
        raise ValueError("Expected a PNG in the current attempt directory")
    with Image.open(path, formats=["PNG"]) as image:
        if image.width != image.height:
            raise ValueError("Panel must be square")
        image.verify()
    return path


class _IncompleteSwap(RuntimeError):
    """At least one new file is absent from both staging and its final location."""


def _swap_stage(root, swap):
    stage = child(root, swap["staging_dir"])
    if stage.parent != child(root, ".staging"):
        raise ValueError("Invalid swap staging directory")
    return stage


def _finish_swap(db, root, rid):
    """Replay the journal whether neither, one or both current files were replaced."""
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run, panels = snapshot(conn, rid)
        cp = load_checkpoints(run["checkpoints_json"])
        swap = cp["pending_swap"]
        if not swap:
            return
        i = swap["panel_index"]
        p = next(p for p in panels if p["panel_index"] == i)
        stage = _swap_stage(root, swap)
        replacements = []
        for field, filename, checksum in (("image_path", "new.png", "image_sha256"),
                                           ("thumb_path", "new.webp", "thumb_sha256")):
            target = child(root, swap[field])
            candidate = stage / filename
            if candidate.exists() and digest(candidate) == swap["record"][checksum]:
                replacements.append((candidate, target))
            elif not target.exists() or digest(target) != swap["record"][checksum]:
                raise _IncompleteSwap("Image swap cannot be verified")
        for candidate, target in replacements:
            target.parent.mkdir(parents=True, exist_ok=True)
            candidate.replace(target)
        history = json.loads(p["history_json"])
        if swap["history"]:
            history.append(swap["history"])
        if i:
            cp["panels"][str(i)] = swap["record"]
        else:
            cp["cover"] = swap["record"]
        cp["pending_swap"] = None
        conn.execute("""UPDATE panels SET prompt=?,ref_paths_json=?,version=?,image_path=?,thumb_path=?,
                        history_json=?,status=?,error='',updated_at=? WHERE id=?""",
                     (swap["prompt"], json.dumps(swap["refs"]), swap["new_version"], swap["image_path"],
                      swap["thumb_path"], json.dumps(history), swap["status"], timestamp(db), p["id"]))
        conn.execute("""UPDATE runs SET checkpoints_json=?,artifacts_dirty=1,style_preset=?,
                        cover_confirmed=?,publish_approved_at=CASE WHEN published=1 THEN publish_approved_at END,
                        publish_approved_by=CASE WHEN published=1 THEN publish_approved_by END WHERE id=?""",
                     (dump_checkpoints(cp), swap["style"], int(bool(cp["cover"]["confirmed_version"])), rid))
        if i == 0 and not cp["cover"]["confirmed_version"]:
            conn.execute("UPDATE runs SET status='awaiting_cover_confirm' WHERE id=? AND published=0", (rid,))
    shutil.rmtree(stage, ignore_errors=True)


def _rollback_swap(db, root, rid):
    """Restore the database's committed version, keeping its archive until the commit succeeds."""
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run, panels = snapshot(conn, rid)
        cp = load_checkpoints(run["checkpoints_json"])
        swap = cp["pending_swap"]
        stage = _swap_stage(root, swap)
        index = swap["panel_index"]
        panel = next(p for p in panels if p["panel_index"] == index)
        record = cp["cover"] if index == 0 else cp["panels"].get(str(index), {})
        status = "failed"
        if panel["image_path"]:
            if record.get("version") != panel["version"] or panel["version"] != swap["old_version"]:
                raise ValueError("Cannot verify the previous panel version")
            stem = f"panel_{index:02d}" if index else "cover"
            restore = []
            for field, checksum, ext in (("image_path", "image_sha256", "png"),
                                         ("thumb_path", "thumb_sha256", "webp")):
                target = child(root, panel[field])
                expected = record[checksum]
                if target.is_file() and digest(target) == expected:
                    continue
                archive = child(root, f"previous/{stem}_{panel['version']}.{ext}")
                if not archive.is_file() or digest(archive) != expected:
                    raise ValueError("Neither current file nor archive matches the committed checksum")
                restore.append((archive, target))
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                for archive, target in restore:
                    staged = Path(tmp) / archive.name
                    shutil.copyfile(archive, staged)
                    target.parent.mkdir(exist_ok=True, parents=True)
                    staged.replace(target)
            status = panel["status"]
            if status not in ("mock", "generated"):
                status = "mock" if run["engine"].endswith("mock") else "generated"
        cp["pending_swap"] = None
        stamp = timestamp(db)
        conn.execute("UPDATE panels SET status=?,error=?,updated_at=? WHERE id=?",
                     (status, "Interrupted image replacement rolled back", stamp, panel["id"]))
        conn.execute("UPDATE runs SET checkpoints_json=?,artifacts_dirty=1,updated_at=? WHERE id=?",
                     (dump_checkpoints(cp), stamp, rid))
    shutil.rmtree(stage, ignore_errors=True)


def reconcile_image_swaps(db):
    with db.connection() as conn:
        runs = conn.execute("SELECT id,checkpoints_json FROM runs").fetchall()
    failed = []
    for run in runs:
        rid = run["id"]
        try:
            if not load_checkpoints(run["checkpoints_json"])["pending_swap"]:
                continue
            root = run_directory(db, rid)
            with run_lock(db, rid, "images"):
                try:
                    _finish_swap(db, root, rid)
                except _IncompleteSwap:
                    _rollback_swap(db, root, rid)
        except Exception:
            logging.getLogger(__name__).exception("Image recovery needs attention for run %s", rid)
            failed.append(rid)
    return failed


def _install_image(db, rid, row, source, refs, prompt, *, mock, style, confirm=False):
    root = run_directory(db, rid)
    i = row["panel_index"]
    stem = f"panel_{i:02d}" if i else "cover"
    image = f"panels/{stem}.png" if i else "cover/cover.png"
    thumb = f"thumbs/{stem}.webp"
    replaced = bool(row["image_path"])
    version = row["version"] + int(replaced)
    stage = child(root, f".staging/{uuid.uuid4().hex}")
    stage.mkdir(parents=True)
    # The durable staging directory survives interruption between the two replaces.
    try:
        shutil.copyfile(source, stage / "new.png")
        thumbnail(stage / "new.png", stage / "new.webp")
        history = None
        if replaced:
            history = {"version": row["version"], "replaced_at": timestamp(db)}
            for key, ext in (("image_path", "png"), ("thumb_path", "webp")):
                old = child(root, row[key])
                if old.exists():
                    archive = f"previous/{stem}_{row['version']}.{ext}"
                    dest = child(root, archive)
                    dest.parent.mkdir(exist_ok=True)
                    if dest.exists() and digest(dest) != digest(old):
                        raise RuntimeError("Archive already contains a different version")
                    if not dest.exists():
                        shutil.copyfile(old, stage / f"archive.{ext}")
                        (stage / f"archive.{ext}").replace(dest)
                    history[key] = archive
                else:
                    history[key] = ""
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run, _ = snapshot(conn, rid)
            cp = load_checkpoints(run["checkpoints_json"])
            record = dict(version=version, image_sha256=digest(stage / "new.png"), thumb_sha256=digest(stage / "new.webp"))
            if i:
                record.update(cover_version=cp["cover"]["confirmed_version"], input_fingerprint=signature([prompt, refs]))
            else:
                record.update(verified=True, confirmed_version=version if confirm else 0)
            cp["pending_swap"] = dict(panel_index=i, old_version=row["version"], new_version=version,
                                      new_sha256=record["image_sha256"], staging_dir=stage.relative_to(root).as_posix(),
                                      image_path=image, thumb_path=thumb, status="mock" if mock else "generated",
                                      history=history, record=record, prompt=prompt, refs=refs, style=style)
            conn.execute("UPDATE runs SET checkpoints_json=? WHERE id=?", (dump_checkpoints(cp), rid))
    except BaseException:
        shutil.rmtree(stage)
        raise
    _finish_swap(db, root, rid)


def _run_data(db, rid):
    with db.connection() as conn:
        run, panels = snapshot(conn, rid)
        char = character_info(conn.execute("SELECT * FROM characters WHERE id=?", (run["character_id"],)).fetchone())
    return run, panels, char


def plan_and_generate_cover(db, run_id, *, mock=False, progress_cb=None):
    root = run_directory(db, run_id)
    root.mkdir(parents=True, exist_ok=True)
    with run_lock(db, run_id, "images"):
        _finish_swap(db, root, run_id)
        run, panels, char = _run_data(db, run_id)
        cp = load_checkpoints(run["checkpoints_json"])
        if run["published"]:
            return run
        style = get_preset(run["style_preset"])
        paths = json.loads(run["references_json"])
        if not cp["profile_refs"]["verified"] or not all(child(root, p).is_file() for p in paths):
            refs = collect_reference_images(char, root / "references", db.cfg, mock=mock)
            paths = [Path(r.local_path).resolve().relative_to(root).as_posix() for r in refs]
            cp["profile_refs"].update(verified=True, refs_sha256=signature([digest(child(root, p)) for p in paths]),
                                      updated_at=timestamp(db))
            with db.connection() as conn:
                conn.execute("UPDATE runs SET references_json=?,checkpoints_json=?,status='planning' WHERE id=?",
                             (json.dumps(paths), dump_checkpoints(cp), run_id))
        refs = [child(root, p) for p in paths]
        (root / "character_profile.json").write_text(json.dumps(char.to_dict(), ensure_ascii=False), encoding="utf-8")
        if not cp["storyboard"]["verified"] or len(panels) != 10:
            plan = _make_plan(db, root, char, refs, style, mock)
            cover = PanelSpec(0, "COVER", "生日封面", "Cover", "", plan["cover_prompt"]).to_dict()
            with db.connection() as conn:
                for p in [cover, *plan["panels"]]:
                    conn.execute("""INSERT INTO panels(run_id,panel_index,time_label,title_zh,title_en,caption_zh,
                                 mood,outfit,prompt,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                 (run_id, p["index"], p["time_label"], p["title_zh"], p["title_en"], p["caption_zh"],
                                  p["mood"], p["outfit"], style.apply(p["prompt"]), timestamp(db)))
                cp["storyboard"].update(verified=True, input_fingerprint=signature([char.to_dict(), paths, style.id]),
                                        updated_at=timestamp(db))
                conn.execute("UPDATE characters SET name_zh=?,series_zh=? WHERE id=?",
                             (char.name_zh, char.series_zh, run["character_id"]))
                conn.execute("""UPDATE runs SET theme_summary_zh=?,social_copy_zh=?,checkpoints_json=?,
                              status='planning',codex_log_path='codex_events.log' WHERE id=?""",
                             (plan["theme_summary_zh"], plan["social_copy_zh"], dump_checkpoints(cp), run_id))
            run, panels, char = _run_data(db, run_id)
        (root / "storyboard.json").write_text(json.dumps(dict(theme_summary_zh=run["theme_summary_zh"],
            social_copy_zh=run["social_copy_zh"], cover_prompt=panels[0]["prompt"], panels=panels[1:]),
            ensure_ascii=False, indent=2), encoding="utf-8")
        with db.connection() as conn:
            auto = run["mode"] == "auto" and conn.execute("SELECT auto_confirm_cover FROM scheduler_settings").fetchone()[0]
        cover = panels[0]
        if not _verified(root, cover, cp["cover"]):
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                path = _render_single(_panel_spec(cover), refs, Path(tmp), db=db, root=root, char=char, mock=mock)
                _install_image(db, run_id, cover, _checked_output(path, tmp), paths, cover["prompt"],
                               mock=mock, style=style.id, confirm=auto)
        with db.connection() as conn:
            conn.execute("""UPDATE runs SET status=CASE WHEN cover_confirmed=0 THEN 'awaiting_cover_confirm'
                            WHEN status='completed' THEN status ELSE 'generating' END, updated_at=? WHERE id=?""",
                         (timestamp(db), run_id))
        _emit(progress_cb, stage="cover", percent=20)
        return _run_data(db, run_id)[0]


def _verified(root, row, record):
    if row["status"] not in ("generated", "mock") or not row["image_path"]:
        return False
    path = child(root, row["image_path"])
    if row["panel_index"] and record.get("input_fingerprint"):
        if record["input_fingerprint"] != signature([row["prompt"], json.loads(row["ref_paths_json"])]):
            return False
    return path.is_file() and row["version"] == record.get("version") and digest(path) == record.get("image_sha256")


def generate_panels_from_cover(db, run_id, *, mock=False, progress_cb=None, batch_gen_fn=None, single_gen_fn=None):
    root = run_directory(db, run_id)
    with run_lock(db, run_id, "images"):
        _finish_swap(db, root, run_id)
        run, panels, char = _run_data(db, run_id)
        cp = load_checkpoints(run["checkpoints_json"])
        if not panels or not run["cover_confirmed"] or not _verified(root, panels[0], cp["cover"]):
            raise ValueError("A confirmed, valid cover is required")
        if cp["cover"]["confirmed_version"] != panels[0]["version"]:
            raise ValueError("Cover confirmation is stale")
        if run["published"]:
            return run
        ref_names = [panels[0]["image_path"], *json.loads(run["references_json"])[:2]]
        refs = [child(root, p) for p in ref_names]
        todo = [p for p in panels[1:] if not _verified(root, p, cp["panels"].get(str(p["panel_index"]), {}))]
        cfg = db.cfg.codex
        batch = cfg.strategy == "batch_session"
        size = cfg.batch_size if batch else cfg.max_concurrency
        errors = []
        completed = 9 - len(todo)
        with db.connection() as conn:
            conn.execute("UPDATE runs SET status='generating' WHERE id=?", (run_id,))
        for start in range(0, len(todo), size):
            rows = todo[start:start + size]
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                stage = Path(tmp)
                opts = dict(db=db, root=root, char=char, mock=mock)
                produced = {}
                if batch:
                    try:
                        produced = (batch_gen_fn or _render_batch)([_panel_spec(p) for p in rows], refs, stage, **opts)
                    except (RuntimeError, OSError, subprocess.TimeoutExpired):
                        pass

                def generate(p):
                    i = p["panel_index"]
                    if i in produced:
                        try:
                            return _checked_output(produced[i], stage)
                        except (ValueError, OSError, SyntaxError):
                            pass
                    for attempt in range(cfg.panel_retries + 1):
                        folder = stage / f"single_{i}_{attempt}"
                        folder.mkdir()
                        try:
                            return _checked_output((single_gen_fn or _render_single)(_panel_spec(p), refs, folder, **opts), folder)
                        except Exception:
                            if attempt >= cfg.panel_retries:
                                raise
                            time.sleep(cfg.panel_cooldown_seconds)

                with ThreadPoolExecutor(max_workers=1 if batch else cfg.max_concurrency) as pool:
                    tasks = {}
                    for p in rows:
                        if tasks and not batch and not mock:
                            time.sleep(cfg.stagger_seconds)
                        tasks[pool.submit(generate, p)] = p
                    for future in as_completed(tasks):
                        p = tasks[future]
                        try:
                            source = future.result()
                            _install_image(db, run_id, p, source, ref_names, p["prompt"], mock=mock,
                                           style=run["style_preset"])
                            completed += 1
                        except Exception as exc:
                            errors.append(str(exc))
                            with db.connection() as conn:
                                active = conn.execute("SELECT checkpoints_json FROM runs WHERE id=?", (run_id,)).fetchone()
                                if load_checkpoints(active[0])["pending_swap"]:
                                    # Preserve the unfinished commit for replay before any later panel writes.
                                    raise
                                conn.execute("UPDATE panels SET status='failed',error=? WHERE id=?", (str(exc), p["id"]))
                        _emit(progress_cb, stage="generating", completed_panels=completed, total_panels=9,
                              percent=20 + completed * 8)
        state = "partial" if errors and completed else "failed" if errors else "completed"
        with db.connection() as conn:
            conn.execute("UPDATE runs SET status='composing',artifacts_dirty=1 WHERE id=?", (run_id,))
        artifacts = ArtifactRebuilder(db).rebuild_run(run_id)
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            dirty = conn.execute("SELECT artifacts_dirty FROM runs WHERE id=?", (run_id,)).fetchone()[0]
            if state == "completed" and (artifacts.get("stale") or dirty):
                state = "partial"
                errors.append("Images are ready; artifact inputs changed during composition")
            conn.execute("UPDATE runs SET status=?, error=?, updated_at=? WHERE id=?",
                         (state, "\n".join(errors), timestamp(db), run_id))
        return _run_data(db, run_id)[0]


def hide_for_redraw(conn, run, panel):
    if run["published"] and panel["visibility"] != "hidden":
        scopes = {"public": ("public", "members"), "members": ("members",), "hidden": ()}[panel["visibility"]]
        invalidate_scopes(conn, run["id"], scopes)
        conn.execute("UPDATE panels SET visibility='hidden',scheduled_visibility='hidden' WHERE id=?", (panel["id"],))
        return True
    return False


def redraw_single_panel(db, run_id, panel_index, *, prompt=None, ref_paths=None, style_preset=None,
                        mock=False, progress_cb=None, single_gen_fn=None):
    root = run_directory(db, run_id)
    with run_lock(db, run_id, "images"):
        _finish_swap(db, root, run_id)
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run, panels = snapshot(conn, run_id)
            panel = next((p for p in panels if p["panel_index"] == panel_index), None)
            if panel is None or (style_preset and panel_index):
                raise ValueError("Invalid redraw target or style")
            style = get_preset(style_preset or run["style_preset"])
            names = list(json.loads(run["references_json"]) if ref_paths is None else ref_paths)
            if panel_index:
                if not run["cover_confirmed"]:
                    raise ValueError("Confirm the cover before redrawing a storyboard panel")
                names = [panels[0]["image_path"], *[p for p in names if p != panels[0]["image_path"]]]
            refs = [child(root, p) for p in names]
            if not all(p.is_file() for p in refs):
                raise ValueError("Reference missing")
            was_visible = hide_for_redraw(conn, run, panel)
        if was_visible:
            ArtifactRebuilder(db).rebuild_run(run_id)
        char = _run_data(db, run_id)[2]
        spec = _panel_spec(panel)
        if prompt:
            spec.prompt = style.apply(prompt)
        elif style_preset:
            spec.prompt = style.apply(spec.prompt.split("\nArt direction:")[0])
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path = (single_gen_fn or _render_single)(spec, refs, Path(tmp), db=db, root=root, char=char, mock=mock)
            confirmed = bool(run["cover_confirmed"]) and (run["mode"] == "auto" or run["published"])
            _install_image(db, run_id, panel, _checked_output(path, tmp), names, spec.prompt, mock=mock,
                           style=style.id, confirm=confirmed)
        ArtifactRebuilder(db).rebuild_run(run_id)
        _emit(progress_cb, stage="redraw", percent=100)
        return _run_data(db, run_id)[0]
