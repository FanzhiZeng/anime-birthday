from __future__ import annotations

import argparse
import base64
import io
import json
import math
import mimetypes
import os
import random
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from anime_bday.config import load_config


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _parse_size(size_str: str) -> Tuple[int, int]:
    try:
        w, h = size_str.lower().split("x", 1)
        return max(256, int(w)), max(256, int(h))
    except Exception:
        return 1024, 1024


def render_mock_panel(
    output_path: Path,
    prompt: str,
    size: str = "1024x1024",
    panel_index: int = 1,
    time_label: str = "12:00",
    title: str = "Birthday Moment",
    character_name: str = "Anime Character",
) -> Dict[str, Any]:
    """Generate a high-craft synthetic anime-storyboard preview card for dry runs."""
    w, h = _parse_size(size)
    # 9 distinct time-of-day palettes from dawn to starry night
    palettes = [
        ((255, 224, 210), (255, 179, 198), (110, 74, 118)),   # 1: Morning dawn
        ((215, 238, 255), (255, 206, 226), (72, 92, 138)),    # 2: Morning dress-up
        ((255, 244, 214), (255, 160, 186), (112, 70, 94)),    # 3: Late morning flowers
        ((255, 235, 198), (255, 168, 125), (105, 65, 60)),    # 4: Lunch warm
        ((246, 224, 245), (255, 148, 188), (94, 62, 104)),    # 5: Afternoon tea
        ((255, 176, 142), (168, 110, 178), (64, 42, 84)),     # 6: Golden hour sunset
        ((86, 48, 96), (255, 162, 120), (255, 230, 178)),     # 7: Candlelight cake
        ((30, 34, 72), (124, 166, 255), (255, 198, 224)),     # 8: Night fireworks
        ((24, 26, 52), (146, 128, 220), (255, 222, 185)),     # 9: Bedside goodnight
    ]
    top_c, bot_c, accent_c = palettes[(panel_index - 1) % len(palettes)]
    is_night = panel_index >= 7

    img = Image.new("RGB", (w, h), top_c)
    draw = ImageDraw.Draw(img, "RGBA")

    # Vertical sky/ambient gradient
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(top_c[0] * (1 - t) + bot_c[0] * t)
        g = int(top_c[1] * (1 - t) + bot_c[1] * t)
        b = int(top_c[2] * (1 - t) + bot_c[2] * t)
        draw.line([(0, y), (w, y)], fill=(r, g, b, 255))

    rng = random.Random(panel_index * 7919 + len(character_name))

    # Ambient bokeh / stars / sparkles
    for _ in range(28):
        cx = rng.randint(int(w * 0.04), max(int(w * 0.05), int(w * 0.96)))
        cy = rng.randint(int(h * 0.04), max(int(h * 0.05), int(h * 0.72)))
        rad = rng.randint(max(3, w // 128), max(8, w // (18 if not is_night else 28)))
        alpha = rng.randint(24, 80)
        fill = (255, 252, 240, alpha) if is_night else (255, 255, 255, alpha)
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=fill)

    # Stylized sunburst / moon / candlelight halo behind character area
    halo_cx, halo_cy = w // 2, int(h * 0.42)
    for step, frac in enumerate([0.26, 0.20, 0.14]):
        radius = int(min(w, h) * frac)
        alpha = 32 + step * 18
        draw.ellipse(
            (halo_cx - radius, halo_cy - radius, halo_cx + radius, halo_cy + radius),
            fill=(255, 246, 232, alpha),
        )

    # Decorative ribbon arcs (proportionally scaled for any resolution)
    for i in range(3):
        dx = int(w * (0.08 + i * 0.02))
        top_y = int(h * (0.10 + i * 0.02))
        bot_y = int(h * (0.76 - i * 0.02))
        if w - dx > dx + 10 and bot_y > top_y + 10:
            draw.arc(
                (dx, top_y, w - dx, bot_y),
                start=200,
                end=340,
                fill=(*accent_c, 95),
                width=max(2, w // 256),
            )

    # Stylized cute emblem in center representing birthday moment
    emblem_y = int(h * 0.43)
    ew, eh = int(w * 0.14), int(h * 0.11)
    draw.rounded_rectangle(
        (w // 2 - ew, emblem_y - eh, w // 2 + ew, emblem_y + eh),
        radius=max(10, w // 28),
        fill=(255, 255, 255, 58 if is_night else 115),
        outline=(255, 255, 255, 175),
        width=max(2, w // 256),
    )
    # Four-point anime star sparkle inside emblem
    sx, sy = w // 2, emblem_y
    star_pts = []
    outer_r = int(min(w, h) * 0.055)
    inner_r = int(min(w, h) * 0.020)
    for k in range(8):
        ang = k * math.pi / 4.0
        dist = outer_r if k % 2 == 0 else inner_r
        star_pts.append((sx + math.cos(ang) * dist, sy + math.sin(ang) * dist))
    draw.polygon(star_pts, fill=(*accent_c, 220))

    # Top-left time badge
    pad = max(12, int(w * 0.035))
    badge_font = _load_font(max(13, w // 32))
    badge_text = f"#{panel_index:02d}  {time_label}"
    draw.rounded_rectangle(
        (pad, pad, pad + int(w * 0.28), pad + int(h * 0.065)),
        radius=max(8, w // 42),
        fill=(22, 22, 34, 180),
    )
    draw.text((pad + int(w * 0.022), pad + int(h * 0.014)), badge_text, fill=(255, 245, 248, 255), font=badge_font)

    # Top-right MOCK preview chip
    chip_font = _load_font(max(11, w // 44))
    chip_w = int(w * 0.21)
    draw.rounded_rectangle(
        (w - pad - chip_w, pad, w - pad, pad + int(h * 0.055)),
        radius=max(8, w // 50),
        fill=(255, 123, 169, 200),
    )
    draw.text((w - pad - chip_w + int(w * 0.02), pad + int(h * 0.013)), "MOCK PREVIEW", fill=(255, 255, 255, 255), font=chip_font)

    # Bottom glass card with title & snippet
    card_top = int(h * 0.69)
    draw.rounded_rectangle(
        (pad, card_top, w - pad, h - pad),
        radius=max(10, w // 36),
        fill=(20, 20, 32, 198),
        outline=(255, 255, 255, 85),
        width=max(1, w // 512),
    )
    title_font = _load_font(max(16, w // 24))
    sub_font = _load_font(max(12, w // 40))
    body_font = _load_font(max(10, w // 50))

    tx = pad + int(w * 0.03)
    draw.text((tx, card_top + int(h * 0.026)), f"{title}", fill=(255, 250, 252, 255), font=title_font)
    draw.text((tx, card_top + int(h * 0.085)), f"{character_name} · Birthday 9-Grid", fill=(255, 178, 208, 255), font=sub_font)

    snippet = (prompt or "").strip().replace("\n", " ")
    if len(snippet) > 96:
        snippet = snippet[:93] + "..."
    line1 = snippet[:48]
    line2 = snippet[48:96]
    draw.text((tx, card_top + int(h * 0.132)), line1, fill=(220, 224, 236, 230), font=body_font)
    if line2:
        draw.text((tx, card_top + int(h * 0.165)), line2, fill=(220, 224, 236, 230), font=body_font)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(output_path, format="PNG")
    return {
        "ok": True,
        "mode": "mock",
        "output": str(output_path),
        "size": f"{w}x{h}",
    }


def _build_multipart_body(
    fields: List[Tuple[str, str]],
    files: List[Tuple[str, str, str, bytes]],
) -> Tuple[bytes, str]:
    boundary = f"----AnimeBdayBoundary{uuid.uuid4().hex}"
    chunks: List[bytes] = []

    for name, value in fields:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(value.encode("utf-8"))
        chunks.append(b"\r\n")

    for field_name, filename, content_type, data in files:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        chunks.append(data)
        chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _extract_image_bytes(resp_json: Dict[str, Any], timeout: int = 60) -> bytes:
    data = resp_json.get("data") or []
    if not data:
        raise RuntimeError(f"Empty image response from API: {resp_json}")
    first = data[0]
    if first.get("b64_json"):
        return base64.b64decode(first["b64_json"])
    if first.get("url"):
        req = urllib.request.Request(first["url"], headers={"User-Agent": "anime-birthday-pipeline/0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    raise RuntimeError(f"API response missing b64_json/url: {first}")


def generate_gpt_image(
    prompt: str,
    output_path: Path,
    ref_paths: Optional[List[Path]] = None,
    model: Optional[str] = None,
    size: Optional[str] = None,
    quality: Optional[str] = None,
    mock: bool = False,
    panel_index: int = 1,
    time_label: str = "12:00",
    title: str = "Birthday Moment",
    character_name: str = "Anime Character",
) -> Dict[str, Any]:
    """
    Generate one birthday illustration via OpenAI GPT Image API.
    - If valid reference images are provided: calls POST /images/edits (multi-reference image guidance).
    - Otherwise: calls POST /images/generations.
    - Supports OPENAI_BASE_URL for official OpenAI API or compatible relay proxies.
    """
    cfg = load_config()
    eff_model = model or cfg.gpt_image.model
    eff_size = size or cfg.gpt_image.size
    eff_quality = quality or cfg.gpt_image.quality

    if mock:
        return render_mock_panel(
            output_path=output_path,
            prompt=prompt,
            size=eff_size,
            panel_index=panel_index,
            time_label=time_label,
            title=title,
            character_name=character_name,
        )

    api_key = cfg.openai_api_key
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is not set. Please set OPENAI_API_KEY in .env or environment, "
            "or run with --mock for an offline preview."
        )

    base_url = cfg.openai_base_url
    valid_refs = [p for p in (ref_paths or []) if p.exists() and p.is_file()][: cfg.gpt_image.max_refs_per_call]

    last_error: Optional[Exception] = None
    attempts = max(1, cfg.gpt_image.max_retries + 1)

    for attempt in range(1, attempts + 1):
        try:
            if valid_refs:
                endpoint = f"{base_url}/images/edits"
                fields = [
                    ("model", eff_model),
                    ("prompt", prompt),
                    ("size", eff_size),
                    ("quality", eff_quality),
                ]
                files: List[Tuple[str, str, str, bytes]] = []
                field_name = "image[]" if len(valid_refs) > 1 else "image"
                for ref in valid_refs:
                    ctype = mimetypes.guess_type(str(ref))[0] or "image/png"
                    files.append((field_name, ref.name, ctype, ref.read_bytes()))
                body, content_type = _build_multipart_body(fields, files)
                mode = "images/edits"
            else:
                endpoint = f"{base_url}/images/generations"
                payload = {
                    "model": eff_model,
                    "prompt": prompt,
                    "size": eff_size,
                    "quality": eff_quality,
                }
                body = json.dumps(payload).encode("utf-8")
                content_type = "application/json"
                mode = "images/generations"

            req = urllib.request.Request(
                endpoint,
                data=body,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": content_type,
                    "Accept": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=cfg.gpt_image.timeout_seconds) as resp:
                resp_json = json.loads(resp.read().decode("utf-8"))

            img_bytes = _extract_image_bytes(resp_json, timeout=cfg.gpt_image.timeout_seconds)
            # Validate and save as clean PNG
            with Image.open(io.BytesIO(img_bytes)) as img:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                img.convert("RGB").save(output_path, format="PNG")
                final_w, final_h = img.size

            return {
                "ok": True,
                "mode": mode,
                "model": eff_model,
                "refs_used": [str(r) for r in valid_refs],
                "output": str(output_path),
                "size": f"{final_w}x{final_h}",
                "attempt": attempt,
            }
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            last_error = RuntimeError(f"HTTP {exc.code} calling {endpoint}: {err_body}")
        except Exception as exc:
            last_error = exc

        if attempt < attempts:
            time.sleep(2.0 * attempt)

    raise RuntimeError(f"GPT Image generation failed after {attempts} attempts: {last_error}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="GPT Image CLI tool callable by Codex to generate birthday illustrations."
    )
    parser.add_argument("--prompt", required=True, help="Detailed image generation prompt")
    parser.add_argument("--output", required=True, help="Destination PNG path")
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        help="Path to a character reference image (repeatable, up to 3 recommended)",
    )
    parser.add_argument("--model", default=None, help="GPT Image model (default from config.yaml)")
    parser.add_argument("--size", default=None, help="Image size, e.g. 1024x1024")
    parser.add_argument("--quality", default=None, help="Quality: low|medium|high|auto")
    parser.add_argument("--mock", action="store_true", help="Render synthetic preview image offline")
    parser.add_argument("--panel-index", type=int, default=1, help="Panel index 1..9 (used in mock mode)")
    parser.add_argument("--time", default="12:00", help="Time label (used in mock mode)")
    parser.add_argument("--title", default="Birthday Moment", help="Panel title (used in mock mode)")
    parser.add_argument("--character", default="Anime Character", help="Character name (used in mock mode)")

    args = parser.parse_args(argv)
    try:
        result = generate_gpt_image(
            prompt=args.prompt,
            output_path=Path(args.output),
            ref_paths=[Path(r) for r in args.ref],
            model=args.model,
            size=args.size,
            quality=args.quality,
            mock=args.mock,
            panel_index=args.panel_index,
            time_label=args.time,
            title=args.title,
            character_name=args.character,
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
