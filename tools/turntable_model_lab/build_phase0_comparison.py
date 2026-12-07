#!/usr/bin/env python3
"""Build side-by-side 440px comparison sheet for Task #065 Phase 0 (Wan2.1-I2V-14B + Remade-AI/Rotate)."""

import argparse
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def load_font(size: int):
    for p in [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def extract_cell(atlas: Image.Image, idx: int, cell: int = 440, cols: int = 6) -> Image.Image:
    idx = idx % 36
    r, c = divmod(idx, cols)
    crop = atlas.crop((c * cell, r * cell, (c + 1) * cell, (r + 1) * cell))
    bg = Image.new("RGB", (cell, cell), (255, 255, 255))
    if crop.mode == "RGBA":
        bg.paste(crop, (0, 0), crop)
    else:
        bg.paste(crop, (0, 0))
    return bg


def fit_square(img: Image.Image, size: int = 440) -> Image.Image:
    bg = Image.new("RGB", (size, size), (255, 255, 255))
    im = img.copy()
    im.thumbnail((size - 24, size - 24), Image.Resampling.LANCZOS)
    x = (size - im.width) // 2
    y = (size - im.height) // 2
    if im.mode == "RGBA":
        bg.paste(im, (x, y), im)
    else:
        bg.paste(im, (x, y))
    return bg


def fmt_metrics(meta_path: Path) -> str:
    if not meta_path.exists():
        return "no metadata"
    m = json.loads(meta_path.read_text())
    mp = m.get("selected_motion_profile") or {}
    pt = m.get("pivot_tracking") or {}
    parts = []
    if "net_dx" in mp:
        parts.append(f"net_dx={mp.get('net_dx')}")
        parts.append(f"rev={mp.get('reversal_windows')}")
        parts.append(f"stall={mp.get('stall_windows')}")
        parts.append(f"cv={mp.get('speed_cv')}")
    if "cut_spike_ratio" in m:
        parts.append(f"cut={m.get('cut_spike_ratio')}")
    if "loop_seam_diff" in m:
        parts.append(f"seam={m.get('loop_seam_diff')}")
    if "rx_amp_px" in pt:
        parts.append(f"rx_amp={pt.get('rx_amp_px')}px")
    return " | ".join(parts) if parts else "glb_exact"


def build_sheet(out_path: Path, plant_ids: list[str]):
    cell = 360
    pad = 14
    header_h = 46
    row_label_h = 34
    cols = 5  # ORIG + 4 angles (0, 90, 180, 270)
    angles = [(0, "F00 (0 deg)"), (9, "F09 (90 deg)"), (18, "F18 (180 deg)"), (27, "F27 (270 deg)")]

    rows = []
    for pid in plant_ids:
        orig_p = Path(f"tools/candidates/glb_lab/bakeoff_inputs/{pid}.png")
        ref_dir = Path(f"src/assets/turntable_lab/{pid}_video36")
        wan_dir = Path(f"tools/turntable_model_lab/phase0_renders/{pid}")
        if not wan_dir.joinpath("atlas_36.webp").exists():
            continue

        orig_img = fit_square(Image.open(orig_p), cell)

        if ref_dir.joinpath("atlas_36.webp").exists():
            ref_meta = json.loads(ref_dir.joinpath("metadata.json").read_text())
            ref_atlas = Image.open(ref_dir.joinpath("atlas_36.webp"))
            ref_cell = int(ref_meta.get("cell_w", 440))
            ref_off = int(ref_meta.get("front_0deg_frame", 0))
            ref_label = f"{pid} REF ({ref_meta.get('stitch_mode') or ref_meta.get('render_mode', 'ref')} 440px) — {fmt_metrics(ref_dir / 'metadata.json')}"
            ref_imgs = [orig_img] + [
                extract_cell(ref_atlas, ref_off + a, ref_cell).resize((cell, cell), Image.Resampling.LANCZOS)
                for a, _ in angles
            ]
            rows.append((ref_label, ref_imgs, (235, 244, 255)))

        wan_meta = json.loads(wan_dir.joinpath("metadata.json").read_text())
        wan_atlas = Image.open(wan_dir.joinpath("atlas_36.webp"))
        wan_cell = int(wan_meta.get("cell_w", 440))
        wan_off = int(wan_meta.get("front_0deg_frame", 0))
        wan_label = f"{pid} Wan2.1-I2V-14B + Remade-AI/Rotate (Zero-Train 440px) — {fmt_metrics(wan_dir / 'metadata.json')}"
        wan_imgs = [orig_img] + [
            extract_cell(wan_atlas, wan_off + a, wan_cell).resize((cell, cell), Image.Resampling.LANCZOS)
            for a, _ in angles
        ]
        rows.append((wan_label, wan_imgs, (255, 245, 235)))

    if not rows:
        raise RuntimeError("No Phase 0 rendered atlases found!")

    w = pad + cols * (cell + pad)
    h = header_h + len(rows) * (row_label_h + cell + pad) + pad
    canvas = Image.new("RGB", (w, h), (246, 247, 249))
    draw = ImageDraw.Draw(canvas)
    font_title = load_font(20)
    font_row = load_font(15)
    font_col = load_font(14)

    draw.text(
        (pad, 10),
        "Task #065 Phase 0 Baseline: Wan2.1-I2V-14B + Remade-AI/Rotate (Zero-Training) vs 440px Ref",
        fill=(25, 30, 40),
        font=font_title,
    )

    col_titles = ["ORIG Input"] + [lbl for _, lbl in angles]
    y = header_h
    for row_title, imgs, bar_color in rows:
        draw.rectangle([pad, y, w - pad, y + row_label_h - 4], fill=bar_color, outline=(205, 212, 222))
        draw.text((pad + 10, y + 6), row_title, fill=(25, 35, 50), font=font_row)
        y += row_label_h
        for i, im in enumerate(imgs):
            x = pad + i * (cell + pad)
            canvas.paste(im, (x, y))
            draw.rectangle([x, y, x + cell - 1, y + cell - 1], outline=(210, 214, 220), width=1)
            draw.rectangle([x + 6, y + 6, x + 118, y + 28], fill=(255, 255, 255), outline=(215, 220, 228))
            draw.text((x + 12, y + 9), col_titles[i], fill=(40, 48, 60), font=font_col)
        y += cell + pad

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, quality=92)
    print(f"Saved {out_path} ({w}x{h})", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--plants", nargs="+", default=["plant_0134", "plant_0050"])
    args = ap.parse_args()
    build_sheet(Path(args.out), args.plants)
