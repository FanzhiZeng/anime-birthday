from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from PIL import Image

from anime_bday.config import AppConfig
from anime_bday.models import CharacterInfo, PanelSpec, ReferenceImage
from anime_bday.tools.gpt_image_tool import generate_gpt_image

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
    "required": ["theme_summary_zh", "panels"],
    "additionalProperties": False,
}

CODEX_SUMMARY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "theme_summary_zh": {"type": "string"},
        "generated_count": {"type": "integer"},
        "failed_panels": {"type": "array", "items": {"type": "integer"}},
        "notes": {"type": "string"},
    },
    "required": ["theme_summary_zh", "generated_count", "failed_panels", "notes"],
    "additionalProperties": False,
}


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
            # Prefer highest node version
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
    if cfg.codex.image_mode == "subscription" and cfg.codex.unset_openai_api_key:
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
    if not path.exists() or path.stat().st_size < 200:
        return False
    try:
        with Image.open(path) as img:
            w, h = img.size
            return w >= 128 and h >= 128
    except Exception:
        return False


def _snapshot_candidate_images(run_dir: Path) -> Set[Path]:
    """Snapshot existing generated images in ~/.codex/generated_images and run_dir before a Codex turn."""
    found: Set[Path] = set()
    search_roots = [
        Path.home() / ".codex" / "generated_images",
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


def _harvest_new_image(run_dir: Path, before: Set[Path], dest_path: Path) -> bool:
    """
    If Codex's $imagegen saved the image into ~/.codex/generated_images/ or another file in run_dir
    instead of directly at dest_path, locate the newest newly-created valid image and convert it to dest_path.
    """
    if _is_valid_image(dest_path):
        return True
    after = _snapshot_candidate_images(run_dir)
    created = [p for p in (after - before) if p.exists() and _is_valid_image(p)]
    if not created:
        return False
    newest = max(created, key=lambda p: p.stat().st_mtime)
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(newest) as img:
            img.convert("RGB").save(dest_path, format="PNG")
        return _is_valid_image(dest_path)
    except Exception:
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
    cmd.append("-")  # Feed prompt safely over stdin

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


def _plan_storyboard_with_codex(
    resolved_bin: str,
    run_dir: Path,
    character: CharacterInfo,
    ref_paths: List[Path],
    cfg: AppConfig,
    log_handle: Any,
) -> Tuple[str, List[PanelSpec]]:
    """Ask Codex (subscription quota) to plan a lore-accurate 9-panel storyboard JSON."""
    storyboard_path = run_dir / "storyboard.json"
    schema_path = run_dir / "storyboard_schema.json"
    schema_path.write_text(json.dumps(STORYBOARD_SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")

    prompt = f"""Read `{(run_dir / "character_profile.json").as_posix()}` and inspect the attached reference image(s).
Do NOT generate images yet. Your task is ONLY to plan a lore-accurate, visually cohesive 9-panel storyboard titled
"角色生日的一天" (A Day in Her Birthday) for {character.display_name} ({character.name_full} / {character.name_native})
from {character.series_title or 'her anime series'} (Birthday: {character.birthday_month:02d}-{character.birthday_day:02d}).

Requirements:
1. Create exactly 9 chronological panels (`index`: 1..9) spanning morning (`07:30`) to late night (`23:00`).
2. Customize every scene, food, prop, location, and outfit to authentically match this character's world, personality, and iconic visual traits from the attached reference images.
3. Each panel's `prompt` must be a rich, detailed English anime illustration prompt (1:1 square, unified high-craft Japanese anime cel-shaded style, exact facial/hair/eye consistency with the reference images, SFW, no watermarks, no speech bubbles, no border frames).
4. Return ONLY valid JSON matching the provided output schema.
"""
    proc = _run_codex_exec(
        resolved_bin=resolved_bin,
        cfg=cfg,
        prompt=prompt,
        image_refs=ref_paths,
        schema_path=schema_path,
        output_last_msg=storyboard_path,
    )
    log_handle.write(f"=== [storyboard_plan] exit={proc.returncode} ===\n{proc.stdout}\n")
    if proc.stderr:
        log_handle.write(f"[stderr]\n{proc.stderr}\n")

    if storyboard_path.exists():
        try:
            raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
            panels = [PanelSpec.from_dict(p) for p in raw.get("panels", [])]
            if len(panels) == 9:
                return raw.get("theme_summary_zh", ""), sorted(panels, key=lambda p: p.index)
        except Exception:
            pass

    theme_summary, panels = build_default_storyboard(character)
    storyboard_path.write_text(
        json.dumps(
            {"theme_summary_zh": theme_summary, "panels": [p.to_dict() for p in panels]},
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
    log_handle: Any,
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
            log_handle.write(f"=== [panel_{panel.index:02d} attempt={attempt}] exit={proc.returncode} ===\n")
            log_handle.write((proc.stdout or "") + "\n")
            if proc.stderr:
                log_handle.write(f"[stderr]\n{proc.stderr}\n")

            if _harvest_new_image(run_dir, before, out_path):
                return True, ""
            last_err = f"Codex exited with code {proc.returncode} but did not produce {out_path.name}"
        except Exception as exc:
            last_err = str(exc)
            log_handle.write(f"=== [panel_{panel.index:02d} attempt={attempt}] exception: {exc} ===\n")

        if attempt < attempts:
            time.sleep(max(3, cfg.codex.panel_cooldown_seconds))

    return False, last_err


def _run_codex_single_session_subscription(
    resolved_bin: str,
    run_dir: Path,
    character: CharacterInfo,
    ref_paths: List[Path],
    cfg: AppConfig,
    log_handle: Any,
) -> Tuple[str, List[PanelSpec]]:
    """Run one cohesive Codex session to plan storyboard + call `$imagegen` for all 9 panels."""
    schema_path = run_dir / "codex_output_schema.json"
    report_path = run_dir / "codex_final_report.json"
    schema_path.write_text(json.dumps(CODEX_SUMMARY_SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")

    prompt = f"""$imagegen
You are the core creative agent of the Anime Birthday 9-Grid Pipeline running on the user's ChatGPT subscription.

## Workspace
- Character profile: `{(run_dir / "character_profile.json").as_posix()}`
- Storyboard output: `{(run_dir / "storyboard.json").as_posix()}`
- Panels output directory: `{(run_dir / "panels").as_posix()}` (`panel_01.png` .. `panel_09.png`)

## Mission
1. Read `{(run_dir / "character_profile.json").as_posix()}` and study the attached reference image(s).
2. Design a cohesive 9-panel storyboard titled "角色生日的一天" (A Day in Her Birthday) for {character.display_name} ({character.name_full}) spanning `07:30` to `23:00`, and save it to `{(run_dir / "storyboard.json").as_posix()}`.
3. For ALL 9 panels (1 through 9), use your **built-in `$imagegen` / `image_gen` tool** (ChatGPT subscription quota — NEVER call external APIs and NEVER draw placeholder images with code) to generate 1:1 square high-craft Japanese anime illustrations preserving the character's exact look from the reference images.
4. Save/copy each generated image to `{(run_dir / "panels").as_posix()}/panel_01.png` through `panel_09.png`.
5. Verify all 9 PNG files exist and return the summary JSON matching the output schema.
"""
    proc = _run_codex_exec(
        resolved_bin=resolved_bin,
        cfg=cfg,
        prompt=prompt,
        image_refs=ref_paths,
        schema_path=schema_path,
        output_last_msg=report_path,
    )
    log_handle.write(f"=== [single_session_subscription] exit={proc.returncode} ===\n{proc.stdout}\n")
    if proc.stderr:
        log_handle.write(f"[stderr]\n{proc.stderr}\n")

    storyboard_path = run_dir / "storyboard.json"
    if storyboard_path.exists():
        try:
            raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
            theme_summary = raw.get("theme_summary_zh", "")
            panels = [PanelSpec.from_dict(p) for p in raw.get("panels", [])]
            if len(panels) == 9:
                return theme_summary, sorted(panels, key=lambda p: p.index)
        except Exception:
            pass
    return build_default_storyboard(character)


def _run_codex_api_tool_mode(
    resolved_bin: str,
    run_dir: Path,
    character: CharacterInfo,
    references: List[ReferenceImage],
    cfg: AppConfig,
    mock: bool,
    log_handle: Any,
) -> Tuple[str, List[PanelSpec]]:
    """Optional legacy mode where Codex invokes local gpt_image_tool.py using OPENAI_API_KEY."""
    python_exe = sys.executable
    ref_args_example = " ".join(
        f'--ref "{Path(r.local_path).as_posix()}"'
        for r in references[: cfg.gpt_image.max_refs_per_call]
    )
    mock_note = (
        'MOCK_MODE: pass `--mock --panel-index <1..9> --time "<HH:MM>" --title "<title_zh>" --character "<display_name>"`.'
        if mock
        else "API_TOOL_MODE: Do NOT pass `--mock`. Call gpt_image_tool for all 9 panels."
    )
    schema_path = run_dir / "codex_output_schema.json"
    report_path = run_dir / "codex_final_report.json"
    schema_path.write_text(json.dumps(CODEX_SUMMARY_SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")

    prompt = f"""API_TOOL_MODE
Read `{(run_dir / "character_profile.json").as_posix()}`, design a 9-panel "角色生日的一天" storyboard and write `{(run_dir / "storyboard.json").as_posix()}`.
{mock_note}
For each panel 1..9, run:
"{python_exe}" -m anime_bday.tools.gpt_image_tool --prompt "<prompt>" --output "{(run_dir / "panels").as_posix()}/panel_01.png" {ref_args_example} --model "{cfg.gpt_image.model}" --size "{cfg.gpt_image.size}" --quality "{cfg.gpt_image.quality}"
Return JSON matching the output schema.
"""
    proc = _run_codex_exec(
        resolved_bin=resolved_bin,
        cfg=cfg,
        prompt=prompt,
        image_refs=[Path(r.local_path) for r in references[: cfg.gpt_image.max_refs_per_call]],
        schema_path=schema_path,
        output_last_msg=report_path,
    )
    log_handle.write(f"=== [api_tool_mode] exit={proc.returncode} ===\n{proc.stdout}\n")
    if proc.stderr:
        log_handle.write(f"[stderr]\n{proc.stderr}\n")

    storyboard_path = run_dir / "storyboard.json"
    if storyboard_path.exists():
        try:
            raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
            return raw.get("theme_summary_zh", ""), sorted(
                [PanelSpec.from_dict(p) for p in raw.get("panels", [])],
                key=lambda p: p.index,
            )
        except Exception:
            pass
    return build_default_storyboard(character)


def run_direct_generation(
    run_dir: Path,
    character: CharacterInfo,
    references: List[ReferenceImage],
    cfg: AppConfig,
    mock: bool = False,
    resume: bool = True,
) -> Tuple[str, List[PanelSpec]]:
    """Direct Python execution engine (used for --mock or explicit --engine direct)."""
    storyboard_path = run_dir / "storyboard.json"
    panels_dir = run_dir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)

    if storyboard_path.exists():
        raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
        theme_summary = raw.get("theme_summary_zh", "")
        panels = [PanelSpec.from_dict(p) for p in raw.get("panels", [])]
    else:
        theme_summary, panels = build_default_storyboard(character)
        storyboard_path.write_text(
            json.dumps(
                {"theme_summary_zh": theme_summary, "panels": [p.to_dict() for p in panels]},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    ref_paths = [Path(r.local_path) for r in references[: cfg.gpt_image.max_refs_per_call]]
    for panel in panels:
        out_path = panels_dir / f"panel_{panel.index:02d}.png"
        if resume and _is_valid_image(out_path):
            panel.image_path = str(out_path)
            panel.status = "mock" if mock else "generated"
            panel.error = ""
            continue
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
            panel.image_path = str(out_path)
            panel.status = "mock" if mock else "generated"
            panel.error = ""
        except Exception as exc:
            panel.status = "failed"
            panel.error = str(exc)

    storyboard_path.write_text(
        json.dumps(
            {"theme_summary_zh": theme_summary, "panels": [p.to_dict() for p in panels]},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return theme_summary, panels


def run_codex_core(
    run_dir: Path,
    character: CharacterInfo,
    references: List[ReferenceImage],
    cfg: AppConfig,
    mock: bool = False,
    fallback_to_direct: bool = True,
    resume: bool = True,
) -> Tuple[str, List[PanelSpec], Path]:
    """
    Core Codex orchestrator supporting:
      1) `codex.image_mode == "subscription"` (DEFAULT):
         Uses ChatGPT Plus/Pro subscription quota via Codex's native `$imagegen` tool + `-i` reference images.
         Zero OPENAI_API_KEY required. Supports checkpoint `--resume` so partial runs never waste quota.
      2) `codex.image_mode == "api_tool"`:
         Codex invokes local `gpt_image_tool.py` using OPENAI_API_KEY.
    """
    log_path = run_dir / "codex_events.log"
    panels_dir = run_dir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    storyboard_path = run_dir / "storyboard.json"
    ref_paths = [Path(r.local_path) for r in references[: cfg.gpt_image.max_refs_per_call]]

    # In --mock mode, never hit real ChatGPT subscription quota — use local synthetic cards directly
    if mock:
        log_path.write_text("MOCK mode active: bypassing Codex CLI to avoid consuming ChatGPT subscription quota.\n", encoding="utf-8")
        theme_summary, panels = run_direct_generation(run_dir, character, references, cfg, mock=True, resume=resume)
        return theme_summary, panels, log_path

    codex_bin = cfg.codex_binary
    resolved_bin = _resolve_codex_binary(codex_bin)
    if not resolved_bin:
        msg = (
            f"未找到 Codex CLI ({codex_bin})。请在云服务器上运行 `npm install -g @openai/codex`，"
            "随后运行 `codex login --device-auth` 登录你的 ChatGPT 订阅账号。"
        )
        log_path.write_text(msg + "\n", encoding="utf-8")
        # In subscription mode, NEVER silently fall back to paid OpenAI API!
        if cfg.codex.image_mode == "api_tool" and fallback_to_direct:
            theme_summary, panels = run_direct_generation(run_dir, character, references, cfg, mock=False, resume=resume)
            return theme_summary, panels, log_path
        raise RuntimeError(msg)

    with log_path.open("a", encoding="utf-8") as log_f:
        if cfg.codex.image_mode == "subscription":
            # Verify subscription login before burning time
            auth = check_codex_auth(cfg)
            if not auth["logged_in"]:
                err = f"Codex 尚未登录 ChatGPT 订阅账号：{auth['detail']}。{auth['hint']}"
                log_f.write(err + "\n")
                raise RuntimeError(err)

            if cfg.codex.strategy == "single_session" and not (resume and storyboard_path.exists()):
                print("      [Codex 订阅模式 / single_session] 正在规划分镜并调用内置 $imagegen 生成 9 张生贺图...")
                theme_summary, panels = _run_codex_single_session_subscription(
                    resolved_bin, run_dir, character, ref_paths, cfg, log_f
                )
            else:
                if resume and storyboard_path.exists():
                    raw = json.loads(storyboard_path.read_text(encoding="utf-8"))
                    theme_summary = raw.get("theme_summary_zh", "")
                    panels = sorted([PanelSpec.from_dict(p) for p in raw.get("panels", [])], key=lambda p: p.index)
                    print("      [Codex 订阅模式 / 断点续跑] 复用已有 storyboard.json，仅补齐缺失分镜...")
                else:
                    print("      [Codex 订阅模式 / Step A] 正在根据角色档案与参考图规划 9 宫格分镜...")
                    theme_summary, panels = _plan_storyboard_with_codex(
                        resolved_bin, run_dir, character, ref_paths, cfg, log_f
                    )

            # Ensure all 9 panels exist via Codex built-in $imagegen (also heals any missing panels from single_session)
            for idx, panel in enumerate(panels):
                out_path = panels_dir / f"panel_{panel.index:02d}.png"
                if resume and _is_valid_image(out_path):
                    panel.image_path = str(out_path)
                    panel.status = "generated"
                    panel.error = ""
                    print(f"      - Panel {panel.index:02d}/09 ({panel.time_label} {panel.title_zh}): 已存在，跳过")
                    continue

                print(f"      - Panel {panel.index:02d}/09 ({panel.time_label} {panel.title_zh}): 正在调用 Codex $imagegen...")
                ok, err_msg = _generate_one_panel_subscription(
                    resolved_bin, run_dir, character, panel, ref_paths, cfg, log_f
                )
                if ok:
                    panel.image_path = str(out_path)
                    panel.status = "generated"
                    panel.error = ""
                else:
                    panel.status = "failed"
                    panel.error = err_msg

                # Save incremental checkpoint after every panel
                storyboard_path.write_text(
                    json.dumps(
                        {"theme_summary_zh": theme_summary, "panels": [p.to_dict() for p in panels]},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                if idx < len(panels) - 1 and cfg.codex.panel_cooldown_seconds > 0:
                    time.sleep(cfg.codex.panel_cooldown_seconds)
        else:
            # Explicit api_tool mode
            theme_summary, panels = _run_codex_api_tool_mode(
                resolved_bin, run_dir, character, references, cfg, mock=False, log_handle=log_f
            )
            for panel in panels:
                out_path = panels_dir / f"panel_{panel.index:02d}.png"
                if _is_valid_image(out_path):
                    panel.image_path = str(out_path)
                    panel.status = "generated"
                    panel.error = ""
                elif fallback_to_direct:
                    try:
                        generate_gpt_image(
                            prompt=panel.prompt,
                            output_path=out_path,
                            ref_paths=ref_paths,
                            model=cfg.gpt_image.model,
                            size=cfg.gpt_image.size,
                            quality=cfg.gpt_image.quality,
                            mock=False,
                        )
                        panel.image_path = str(out_path)
                        panel.status = "generated"
                        panel.error = ""
                    except Exception as exc:
                        panel.status = "failed"
                        panel.error = str(exc)
                else:
                    panel.status = "failed"
                    panel.error = "Panel missing after Codex api_tool execution"

    storyboard_path.write_text(
        json.dumps(
            {"theme_summary_zh": theme_summary, "panels": [p.to_dict() for p in panels]},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return theme_summary, panels, log_path
