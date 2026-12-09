from __future__ import annotations

import zipfile
import json
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import List, Tuple

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

from anime_bday.config import GridSettings
from anime_bday.models import CharacterInfo, PanelSpec
from anime_bday.db import dump_checkpoints, load_checkpoints
from anime_bday.run_store import character_info, child, digest, run_directory, run_lock, signature, snapshot, thumbnail, timestamp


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


_LAYOUTS = ((), (1,), (2,), (3,), (2, 2), (2, 3), (3, 3), (2, 3, 2), (3, 2, 3), (3, 3, 3), (1, 3, 3, 3))


def compose_adaptive_grid(images, *, output_clean, output_poster, output_clean_thumb, output_poster_thumb,
                          character, grid_cfg, date_str, include_cover=False):
    """Compose one canvas at a time and center short rows within the widest row."""
    if not 1 <= len(images) <= 10:
        raise ValueError("Grid requires 1..10 images")
    layout = _LAYOUTS[len(images)]
    tile = grid_cfg.tile_size
    font = _load_font(max(14, tile // 16), custom_font_path=grid_cfg.font_path)
    for poster, target, thumb in ((False, output_clean, output_clean_thumb), (True, output_poster, output_poster_thumb)):
        gap = grid_cfg.poster_gap if poster else grid_cfg.clean_gap
        header = max(54, tile // 4) if poster else 0
        caption = max(30, tile // 8) if poster else 0
        width = max(layout) * (tile + gap) + gap
        height = header + len(layout) * (tile + caption + gap) + gap
        background = grid_cfg.poster_bg_color if poster else grid_cfg.clean_bg_color
        with Image.new("RGB", (width, height), background) as canvas:
            draw = ImageDraw.Draw(canvas)
            if poster:
                draw.text((gap, gap), f"{character.display_name} · {date_str}", font=font, fill="white")
            it = iter(images)
            for line, count in enumerate(layout):
                y = header + gap + line * (tile + caption + gap)
                x = (width - count * tile - (count - 1) * gap) // 2
                for _ in range(count):
                    entry = next(it)
                    with Image.open(entry["image_path"]) as src:
                        transparent = "A" in src.getbands() or "transparency" in src.info
                        with src.convert("RGBA" if transparent else "RGB") as normalized:
                            with ImageOps.fit(normalized, (tile, tile), method=Image.Resampling.LANCZOS) as fitted:
                                canvas.paste(fitted, (x, y), fitted if transparent else None)
                    if poster:
                        draw.text((x, y + tile), f"{entry['time_label']}  {entry['title_zh']}", font=font, fill="white")
                    x += tile + gap
            target = Path(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            canvas.save(target)
            canvas.thumbnail((480, 480), Image.Resampling.LANCZOS)
            Path(thumb).parent.mkdir(parents=True, exist_ok=True)
            canvas.save(thumb, "WEBP", quality=85)


def invalidate_scopes(conn, run_id, scopes):
    columns = []
    for scope in scopes:
        if scope not in ("public", "members"):
            raise ValueError("Unknown artifact scope")
        columns.extend(f"grid_{scope}_{variant}_path=''" for variant in ("clean", "clean_thumb", "poster", "poster_thumb"))
        if scope == "members":
            columns.append("bundle_members_zip_path=''")
    conn.execute("UPDATE runs SET " + ", ".join(["artifacts_dirty=1", *columns]) + " WHERE id=?", (run_id,))


class VisibilityRebuildError(RuntimeError):
    """The visibility change committed; its replacement artifacts are pending."""


def set_panel_visibility(db, run_id, panel_index, visibility, *, rebuilder=None):
    """Apply the access decision immediately, then rebuild outside the transaction."""
    audiences = {"public": {"public", "members"}, "members": {"members"}, "hidden": set()}
    if visibility not in audiences:
        raise ValueError("Invalid panel visibility")
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run, panels = snapshot(conn, run_id)
        row = next((p for p in panels if p["panel_index"] == panel_index), None)
        if row is None:
            raise ValueError("Unknown panel")
        invalidate_scopes(conn, run_id, audiences[row["visibility"]] - audiences[visibility] if run["published"] else ())
        conn.execute("UPDATE panels SET visibility=?,scheduled_visibility=?,updated_at=? WHERE id=?",
                     (visibility if run["published"] else "hidden", visibility, timestamp(db), row["id"]))
        if not run["published"] and row["scheduled_visibility"] != visibility:
            conn.execute("UPDATE runs SET publish_approved_at=NULL,publish_approved_by=NULL WHERE id=?", (run_id,))
    if rebuilder is None:
        rebuilder = ArtifactRebuilder(db)
    try:
        result = rebuilder.rebuild_run(run_id)
    except Exception as exc:
        raise VisibilityRebuildError("Artifact rebuild failed after visibility commit") from exc
    if result.get("artifacts_dirty"):
        raise VisibilityRebuildError("Artifact inputs changed during visibility rebuild")
    return result


def _artifact_inputs(db, conn, run_id):
    run, panels = snapshot(conn, run_id)
    char = character_info(conn.execute("SELECT * FROM characters WHERE id=?", (run["character_id"],)).fetchone())
    cp = load_checkpoints(run["checkpoints_json"])
    visible = "visibility" if run["published"] else "scheduled_visibility"
    items = []
    for p in panels:
        if p["status"] not in ("mock", "generated") or not p["image_path"]:
            continue
        i = p["panel_index"]
        record = cp["cover"] if i == 0 else cp["panels"].get(str(i), {})
        items.append(dict(index=i, image_path=p["image_path"], thumb_path=p["thumb_path"],
                          thumb_digest=record.get("thumb_sha256", ""),
                          version=p["version"], digest=record.get("image_sha256", ""), visibility=p[visible],
                          time_label=p["time_label"], title_zh=p["title_zh"]))
    sig = signature([items, char.display_name, run["date_str"], run["include_cover_in_grid"], asdict(db.cfg.grid)])
    return run, char, items, sig


class ArtifactRebuilder:
    def __init__(self, db):
        self.db = db

    def rebuild_run(self, run_id):
        result = self._rebuild_once(run_id)
        if result.get("stale"):
            return self._rebuild_once(run_id)
        return result

    def _rebuild_once(self, run_id):
        db = self.db
        root = run_directory(db, run_id)
        root.mkdir(parents=True, exist_ok=True)
        with run_lock(db, run_id, "artifacts"), tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp)
            with db.connection() as conn:
                run, char, items, sig = _artifact_inputs(db, conn, run_id)
            if run["status"] == "completed" and len(items) != 10:
                raise ValueError("Completed run is missing a source image")
            previous = load_checkpoints(run["checkpoints_json"])["artifacts"]
            same_inputs = sig == previous["input_signature"]
            grids = {}
            staged = {}
            pointers = {}
            for item in items:
                src = child(root, item["image_path"])
                if item["digest"] and digest(src) != item["digest"]:
                    raise ValueError(f"Source image changed: {src.name}")
                if item["thumb_path"]:
                    rel = item["thumb_path"]
                    current = child(root, rel)
                    if not current.is_file() or (item["thumb_digest"] and digest(current) != item["thumb_digest"]):
                        thumbnail(src, child(stage, rel))
                        staged[rel] = child(stage, rel)
            for scope in ("public", "members"):
                allowed = {"public"} if scope == "public" else {"public", "members"}
                selected = [i for i in items if i["visibility"] in allowed and (i["index"] or run["include_cover_in_grid"])]
                key = tuple(i["index"] for i in selected)
                if key not in grids:
                    paths = {}
                    for variant in ("clean", "poster"):
                        name = f"grid_{scope}_{variant}_v{sig}"
                        paths[variant] = f"grids/{name}.png" if key else ""
                        paths[variant + "_thumb"] = f"thumbs/{name}.webp" if key else ""
                    valid = key and all(child(root, rel).is_file() for rel in paths.values())
                    if valid and same_inputs:
                        valid = signature([digest(child(root, rel)) for rel in paths.values()]) == previous[scope + "_grid_hash"]
                    if key and not valid:
                        outputs = {"output_" + k: child(stage, rel) for k, rel in paths.items()}
                        compose_adaptive_grid([dict(i, image_path=child(root, i["image_path"])) for i in selected],
                                              character=char, grid_cfg=db.cfg.grid, date_str=run["date_str"],
                                              include_cover=bool(run["include_cover_in_grid"]), **outputs)
                        staged.update({rel: child(stage, rel) for rel in paths.values()})
                    grids[key] = paths
                for variant, rel in grids[key].items():
                    pointers[f"grid_{scope}_{variant}_path"] = rel

            for scope in ("members", "admin"):
                selected = [i for i in items if scope == "admin" or i["visibility"] in ("members", "public")]
                rel = f"bundles/bundle_{scope}_v{sig}.zip" if selected else ""
                pointers[f"bundle_{scope}_zip_path"] = rel
                if not rel:
                    continue
                if child(root, rel).is_file() and same_inputs and digest(child(root, rel)) == previous[scope + "_zip_hash"]:
                    continue
                dest = child(stage, rel)
                dest.parent.mkdir(exist_ok=True)
                with zipfile.ZipFile(dest, "w") as bundle:
                    for i in selected:
                        bundle.write(child(root, i["image_path"]), i["image_path"])
                    for variant in ("clean", "poster"):
                        grid = pointers[f"grid_members_{variant}_path"]
                        if grid:
                            bundle.write(staged.get(grid, child(root, grid)), Path(grid).name)
                    if scope == "admin":
                        for ref in sorted((root / "references").glob("*")):
                            if ref.is_file() and ref.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                                bundle.write(child(root, ref.relative_to(root)), ref.relative_to(root).as_posix())
                staged[rel] = dest

            def file_digest(rel):
                return digest(staged.get(rel, child(root, rel)))

            hashes = {}
            for scope in ("members", "public"):
                paths = [pointers[f"grid_{scope}_{v}_path"] for v in ("clean", "clean_thumb", "poster", "poster_thumb")]
                hashes[scope + "_grid_hash"] = signature([file_digest(p) for p in paths]) if paths[0] else ""
            for scope in ("members", "admin"):
                path = pointers[f"bundle_{scope}_zip_path"]
                hashes[scope + "_zip_hash"] = file_digest(path) if path else ""
            with db.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                current, _, _, latest = _artifact_inputs(db, conn, run_id)
                if sig != latest:
                    conn.execute("UPDATE runs SET artifacts_dirty=1 WHERE id=?", (run_id,))
                    return {"stale": True, "artifacts_dirty": 1}
                for rel, path in staged.items():
                    dest = child(root, rel)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    path.replace(dest)
                cp = load_checkpoints(current["checkpoints_json"])
                record = cp["artifacts"]
                record.update(input_signature=sig, verified_at=timestamp(db), **hashes)
                for scope in ("public", "members"):
                    record[scope + "_count"] = sum((bool(i["index"]) or bool(run["include_cover_in_grid"])) and
                                                    (i["visibility"] == "public" or i["visibility"] == scope)
                                                    for i in items)
                assignments = ", ".join(f"{k}=?" for k in pointers)
                conn.execute(f"UPDATE runs SET {assignments}, checkpoints_json=?, artifacts_dirty=0, updated_at=? WHERE id=?",
                             (*pointers.values(), dump_checkpoints(cp), record["verified_at"], run_id))
            live = set(pointers.values())
            for pattern in ("grids/grid_*", "thumbs/grid_*", "bundles/bundle_*"):
                for path in root.glob(pattern):
                    if path.relative_to(root).as_posix() not in live:
                        child(root, path.relative_to(root)).unlink(missing_ok=True)
            return dict(pointers, input_signature=sig, artifacts_dirty=0)


def cleanup_previous_versions(db, run_id=None):
    with db.connection() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM runs WHERE ? IS NULL OR id=?", (run_id, run_id))]
    deleted = 0
    for rid in ids:
        root = run_directory(db, rid)
        with run_lock(db, rid, "images"), db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run, panels = snapshot(conn, rid)
            swap = load_checkpoints(run["checkpoints_json"])["pending_swap"] or {}
            for p in panels:
                if p["panel_index"] == swap.get("panel_index"):
                    continue
                for old in json.loads(p["history_json"]):
                    for field in ("image_path", "thumb_path"):
                        if old.get(field):
                            path = child(root, old[field])
                            if path.parent != child(root, "previous"):
                                raise ValueError("Invalid archive path")
                            if path.exists():
                                path.unlink()
                                deleted += 1
                conn.execute("UPDATE panels SET history_json='[]' WHERE id=?", (p["id"],))
    return {"deleted_files": deleted}
