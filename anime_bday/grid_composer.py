from __future__ import annotations

import zipfile
from pathlib import Path
from typing import List, Tuple

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

from anime_bday.config import GridSettings
from anime_bday.models import CharacterInfo, PanelSpec


def _load_font(
    size: int,
    bold: bool = False,
    custom_font_path: str = "",
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates: List[str] = []
    if custom_font_path:
        candidates.append(custom_font_path)

    # Linux CJK fonts (Ubuntu/Debian/CentOS/Alpine) + Windows fonts + macOS fonts
    if bold:
        candidates.extend([
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/msyhbd.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "/System/Library/Fonts/PingFang.ttc",
        ])
    else:
        candidates.extend([
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/System/Library/Fonts/PingFang.ttc",
        ])

    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _open_tile(panel: PanelSpec, tile_size: int) -> Image.Image:
    p = Path(panel.image_path) if panel.image_path else None
    if p and p.exists():
        try:
            with Image.open(p) as img:
                return ImageOps.fit(img.convert("RGB"), (tile_size, tile_size), method=Image.Resampling.LANCZOS)
        except Exception:
            pass

    # Fallback placeholder if a panel failed
    tile = Image.new("RGB", (tile_size, tile_size), (38, 38, 52))
    draw = ImageDraw.Draw(tile)
    font = _load_font(max(24, tile_size // 20), bold=True)
    draw.text((40, tile_size // 2 - 20), f"Panel #{panel.index:02d} Missing", fill=(230, 140, 160), font=font)
    return tile


def compose_nine_grids(
    run_dir: Path,
    character: CharacterInfo,
    panels: List[PanelSpec],
    grid_cfg: GridSettings,
    date_str: str,
) -> Tuple[Path, Path]:
    """Compose both clean 3x3 nine-grid and editorial poster 3x3 nine-grid."""
    sorted_panels = sorted(panels, key=lambda p: p.index)[:9]
    while len(sorted_panels) < 9:
        idx = len(sorted_panels) + 1
        sorted_panels.append(
            PanelSpec(
                index=idx,
                time_label="--:--",
                title_zh=f"场景 {idx}",
                title_en=f"Panel {idx}",
                caption_zh="",
                prompt="",
            )
        )

    tile = max(256, int(grid_cfg.tile_size))
    tiles = [_open_tile(p, tile) for p in sorted_panels]

    # 1) Clean 3x3 grid (social media ready)
    c_gap = max(0, int(grid_cfg.clean_gap))
    clean_w = tile * 3 + c_gap * 4
    clean_h = tile * 3 + c_gap * 4
    clean_bg = ImageColor.getrgb(grid_cfg.clean_bg_color)
    clean_img = Image.new("RGB", (clean_w, clean_h), clean_bg)

    for idx, tile_img in enumerate(tiles):
        row, col = divmod(idx, 3)
        x = c_gap + col * (tile + c_gap)
        y = c_gap + row * (tile + c_gap)
        clean_img.paste(tile_img, (x, y))

    clean_path = run_dir / "grid_3x3_clean.png"
    clean_img.save(clean_path, format="PNG")

    # 2) Framed editorial birthday poster 3x3
    p_gap = max(12, int(grid_cfg.poster_gap))
    outer_pad = p_gap * 2
    header_h = int(tile * 0.24)
    caption_h = int(tile * 0.10)
    footer_h = int(tile * 0.09)

    poster_w = outer_pad * 2 + tile * 3 + p_gap * 2
    poster_h = outer_pad + header_h + (tile + caption_h) * 3 + p_gap * 2 + footer_h + outer_pad
    poster_bg = ImageColor.getrgb(grid_cfg.poster_bg_color)
    accent = ImageColor.getrgb(grid_cfg.accent_color)

    poster = Image.new("RGB", (poster_w, poster_h), poster_bg)
    draw = ImageDraw.Draw(poster)

    # Top accent bar
    draw.rectangle((outer_pad, outer_pad, poster_w - outer_pad, outer_pad + 8), fill=accent)

    # Header typography
    fp = grid_cfg.font_path
    title_font = _load_font(max(44, tile // 14), bold=True, custom_font_path=fp)
    sub_font = _load_font(max(26, tile // 28), bold=False, custom_font_path=fp)
    cap_font = _load_font(max(24, tile // 30), bold=True, custom_font_path=fp)
    time_font = _load_font(max(20, tile // 36), bold=False, custom_font_path=fp)
    foot_font = _load_font(max(20, tile // 38), bold=False, custom_font_path=fp)

    mmdd = f"{character.birthday_month:02d}.{character.birthday_day:02d}"
    header_title = f"HAPPY BIRTHDAY · {character.display_name}"
    series_display = character.series_zh or character.series_title
    series_part = f"《{series_display}》" if series_display else ""
    header_sub = f"{mmdd} 生日的一天 · 九宫格生贺特别企划  {series_part}  ({date_str})"

    draw.text((outer_pad, outer_pad + 32), header_title, fill=(255, 250, 252), font=title_font)
    draw.text((outer_pad, outer_pad + 32 + int(tile * 0.11)), header_sub, fill=(208, 198, 220), font=sub_font)

    grid_top = outer_pad + header_h
    for idx, (panel, tile_img) in enumerate(zip(sorted_panels, tiles)):
        row, col = divmod(idx, 3)
        x = outer_pad + col * (tile + p_gap)
        y = grid_top + row * (tile + caption_h + p_gap)

        # Subtle tile border card
        draw.rectangle(
            (x - 2, y - 2, x + tile + 2, y + tile + caption_h + 2),
            fill=(28, 28, 40),
            outline=(56, 56, 76),
            width=2,
        )
        poster.paste(tile_img, (x, y))

        # Caption strip underneath tile
        strip_y = y + tile + int(caption_h * 0.22)
        time_label = f"{panel.index:02d} | {panel.time_label}"
        draw.text((x + 18, strip_y + 4), time_label, fill=accent, font=time_font)
        draw.text((x + 18 + int(tile * 0.24), strip_y), panel.title_zh or panel.title_en, fill=(246, 244, 252), font=cap_font)

    # Footer
    footer_y = poster_h - outer_pad - int(footer_h * 0.65)
    footer_text = f"Generated by Anime Birthday 9-Grid Pipeline (Codex + GPT Image) · {character.name_full}"
    draw.text((outer_pad, footer_y), footer_text, fill=(142, 140, 165), font=foot_font)

    poster_path = run_dir / "grid_3x3_poster.png"
    poster.save(poster_path, format="PNG")
    return clean_path, poster_path


def create_download_bundle(run_dir: Path, date_str: str, slug: str) -> Path:
    """Package all 9 panels, both 3x3 grids, references, and metadata into bundle.zip."""
    zip_path = run_dir / f"{date_str}_{slug}_birthday_9grid.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in [
            "grid_3x3_clean.png",
            "grid_3x3_poster.png",
            "storyboard.json",
            "manifest.json",
            "character_profile.json",
        ]:
            fp = run_dir / rel
            if fp.exists():
                zf.write(fp, arcname=rel)

        panels_dir = run_dir / "panels"
        if panels_dir.exists():
            for p in sorted(panels_dir.glob("*.png")):
                zf.write(p, arcname=f"panels/{p.name}")

        ref_dir = run_dir / "references"
        if ref_dir.exists():
            for r in sorted(ref_dir.glob("*.png")):
                zf.write(r, arcname=f"references/{r.name}")

    return zip_path
