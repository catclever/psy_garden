#!/usr/bin/env python3
"""
Phase 2 Local Post-Training Showdown Sheet Builder (Task #065).

Builds a crisp 4-row-per-plant comparison sheet across:
  ORIG | F00 (0 deg) | F09 (90 deg) | F18 (180 deg) | F27 (270 deg)
comparing:
  Row 1: REF 440px (`src/assets/turntable_lab/<pid>_video36/atlas_36.webp`)
  Row 2: Phase 0 Zero-Train Wan2.1 + Remade-AI/Rotate (`tools/turntable_model_lab/phase0_renders/<pid>/atlas_36.webp`)
  Row 3: Phase 2 Custom PsyGarden LoRA ep10 (440px) (`tools/turntable_model_lab/phase2_renders/ep10_<pid>/atlas_36.webp`, if present)
  Row 4: Phase 2 Custom PsyGarden LoRA ep20 (440px) (`tools/turntable_model_lab/phase2_renders/ep20_<pid>/atlas_36.webp`, if present)

Directly measures `w90/w0` crown-width ratio on each atlas's F00 vs F09 alpha mask alongside
`net_dx`, `rev`, `stall`, `cv`, `cut`, `seam`, and `rx_amp` to quantify 3D volume retention
and verify cure of the Phase 0 90-deg flat-cardboard collapse.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

DEFAULT_OUT_PATH = Path(
    "/Users/kael/.gemini/antigravity/brain/17a5742c-a0d8-4257-87f1-28db90899b2f/phase2_custom_lora_showdown.jpg"
)
DEFAULT_REF_ROOT = Path("src/assets/turntable_lab")
DEFAULT_PHASE0_ROOT = Path("tools/turntable_model_lab/phase0_renders")
DEFAULT_PHASE2_ROOT = Path("tools/turntable_model_lab/phase2_renders")
DEFAULT_BF16_ROOT = Path("tools/turntable_model_lab/phase2_bf16_renders")
DEFAULT_INPUTS_ROOT = Path("tools/candidates/glb_lab/bakeoff_inputs")


def load_font(size: int):
    for p in (
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ):
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def crop_atlas_cell_rgba(atlas: Image.Image, idx: int, cell: int = 440, cols: int = 6) -> Image.Image:
    idx = idx % 36
    r, c = divmod(idx, cols)
    return atlas.crop((c * cell, r * cell, (c + 1) * cell, (r + 1) * cell))


def extract_cell_rgb(atlas: Image.Image, idx: int, cell: int = 440, cols: int = 6) -> Image.Image:
    crop = crop_atlas_cell_rgba(atlas, idx, cell=cell, cols=cols)
    bg = Image.new("RGB", (cell, cell), (255, 255, 255))
    if crop.mode == "RGBA":
        bg.paste(crop, (0, 0), crop)
    else:
        bg.paste(crop, (0, 0))
    return bg


def measure_cell_width_px(cell_img: Image.Image, alpha_thresh: int = 24) -> int:
    """Measure horizontal silhouette span (px) from RGBA alpha mask (or non-white fallback)."""
    arr = np.asarray(cell_img)
    if arr.ndim == 3 and arr.shape[2] == 4:
        mask = arr[..., 3] > alpha_thresh
    elif arr.ndim == 3:
        mask = arr[..., :3].min(axis=2) < 245
    else:
        mask = arr < 245
    xs = np.nonzero(mask)[1]
    if len(xs) == 0:
        return 0
    return int(xs.max() - xs.min() + 1)


def measure_atlas_w90_over_w0(
    atlas: Image.Image,
    front_off: int,
    cell: int = 440,
    cols: int = 6,
) -> Dict[str, Any]:
    w0 = measure_cell_width_px(crop_atlas_cell_rgba(atlas, front_off + 0, cell=cell, cols=cols))
    w90 = measure_cell_width_px(crop_atlas_cell_rgba(atlas, front_off + 9, cell=cell, cols=cols))
    w180 = measure_cell_width_px(crop_atlas_cell_rgba(atlas, front_off + 18, cell=cell, cols=cols))
    w270 = measure_cell_width_px(crop_atlas_cell_rgba(atlas, front_off + 27, cell=cell, cols=cols))
    ratio = round(w90 / max(w0, 1), 3)
    return {
        "w0_px": w0,
        "w90_px": w90,
        "w180_px": w180,
        "w270_px": w270,
        "w90_over_w0": ratio,
    }


def fit_square(img: Image.Image, size: int = 360) -> Image.Image:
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


def find_orig_input(pid: str, inputs_root: Path) -> Optional[Path]:
    for cand in (
        inputs_root / f"{pid}.png",
        Path(f"src/assets/plants/{pid}.png"),
        Path(f"tools/turntable_model_lab/phase2_test/{pid}.png"),
        Path(f"tools/turntable_model_lab/phase2_v2_test/{pid}.png"),
    ):
        if cand.exists():
            return cand
    return None


def parse_atlas_metrics(meta_path: Path, w_stats: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    rec: Dict[str, Any] = dict(w_stats)
    parts: List[str] = [f"w90/w0={w_stats['w90_over_w0']:.3f} ({w_stats['w0_px']}->{w_stats['w90_px']}px)"]
    if not meta_path.exists():
        return " | ".join(parts) + " | no metadata", rec

    m = json.loads(meta_path.read_text())
    mp = m.get("selected_motion_profile") or {}
    pt = m.get("pivot_tracking") or {}

    if "net_dx" in mp:
        rec["net_dx"] = mp.get("net_dx")
        rec["rev"] = mp.get("reversal_windows")
        rec["stall"] = mp.get("stall_windows")
        rec["cv"] = mp.get("speed_cv")
        parts.append(f"net_dx={mp.get('net_dx')}")
        parts.append(f"rev={mp.get('reversal_windows')}")
        parts.append(f"stall={mp.get('stall_windows')}")
        parts.append(f"cv={mp.get('speed_cv')}")
    if "cut_spike_ratio" in m:
        rec["cut"] = m.get("cut_spike_ratio")
        parts.append(f"cut={m.get('cut_spike_ratio')}")
    if "loop_seam_diff" in m:
        rec["seam"] = m.get("loop_seam_diff")
        parts.append(f"seam={m.get('loop_seam_diff')}")
    if "rx_amp_px" in pt:
        rec["rx_amp"] = pt.get("rx_amp_px")
        parts.append(f"rx_amp={pt.get('rx_amp_px')}px")

    return " | ".join(parts), rec


def load_atlas_row(
    row_prefix: str,
    atlas_dir: Path,
    orig_img: Image.Image,
    angles: Sequence[Tuple[int, str]],
    cell_out: int,
    bar_rgb: Tuple[int, int, int],
) -> Optional[Tuple[str, List[Image.Image], Tuple[int, int, int], Dict[str, Any]]]:
    atlas_p = atlas_dir / "atlas_36.webp"
    meta_p = atlas_dir / "metadata.json"
    if not atlas_p.exists():
        return None

    meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
    atlas = Image.open(atlas_p)
    src_cell = int(meta.get("cell_w", atlas.width // 6))
    src_cols = int(meta.get("hframes", 6))
    front_off = int(meta.get("front_0deg_frame", 0))

    w_stats = measure_atlas_w90_over_w0(atlas, front_off=front_off, cell=src_cell, cols=src_cols)
    metrics_str, metrics_rec = parse_atlas_metrics(meta_p, w_stats)

    imgs = [orig_img] + [
        extract_cell_rgb(atlas, front_off + a, cell=src_cell, cols=src_cols).resize(
            (cell_out, cell_out), Image.Resampling.LANCZOS
        )
        for a, _ in angles
    ]
    label = f"{row_prefix}  —  {metrics_str}"
    return label, imgs, bar_rgb, metrics_rec


def build_showdown_sheet(
    out_path: Path,
    plant_ids: Sequence[str],
    ref_root: Path = DEFAULT_REF_ROOT,
    phase0_root: Path = DEFAULT_PHASE0_ROOT,
    phase2_root: Path = DEFAULT_PHASE2_ROOT,
    inputs_root: Path = DEFAULT_INPUTS_ROOT,
    summary_json: Optional[Path] = None,
    bf16_root: Optional[Path] = None,
    v2_root: Optional[Path] = None,
    title_override: Optional[str] = None,
) -> Dict[str, Any]:
    cell = 340
    pad = 14
    header_h = 54
    plant_gap = 12
    row_label_h = 34
    cols = 5  # ORIG + 4 canonical angles
    angles = [
        (0, "F00 (0 deg)"),
        (9, "F09 (90 deg)"),
        (18, "F18 (180 deg)"),
        (27, "F27 (270 deg)"),
    ]

    plant_blocks: List[Tuple[str, List[Tuple[str, List[Image.Image], Tuple[int, int, int], Dict[str, Any]]]]] = []
    summary: Dict[str, Any] = {"plants": {}}

    for pid in plant_ids:
        orig_p = find_orig_input(pid, inputs_root)
        if orig_p is not None:
            orig_img = fit_square(Image.open(orig_p), size=cell)
        else:
            orig_img = Image.new("RGB", (cell, cell), (245, 245, 245))
            d_tmp = ImageDraw.Draw(orig_img)
            d_tmp.text((cell // 2 - 48, cell // 2 - 8), f"{pid} missing", fill=(130, 130, 130), font=load_font(14))

        ref_dir = ref_root / f"{pid}_video36"
        p0_dir = phase0_root / pid
        p2_ep10_dir = phase2_root / f"ep10_{pid}"
        p2_ep20_dir = phase2_root / f"ep20_{pid}"

        if v2_root is not None:
            specs = [
                ("ref", f"{pid} | REF 440px", ref_dir, (234, 243, 255)),
                ("phase0", f"{pid} | Phase 0 (BF16 Rotate)", p0_dir, (255, 244, 232)),
            ]
            if bf16_root is not None:
                specs.append(("v1_bf16_ep20", f"{pid} | V1 BF16 ep20", bf16_root / f"bf16_ep20_{pid}", (252, 234, 234)))
            specs.extend([
                ("v2_ep10", f"{pid} | V2 BF16 ep10", v2_root / f"ep10_{pid}", (240, 248, 236)),
                ("v2_ep15", f"{pid} | V2 BF16 ep15", v2_root / f"ep15_{pid}", (230, 247, 252)),
                ("v2_ep20", f"{pid} | V2 BF16 ep20", v2_root / f"ep20_{pid}", (242, 238, 255)),
                ("v2_ep25", f"{pid} | V2 BF16 ep25", v2_root / f"ep25_{pid}", (232, 244, 238)),
            ])
        elif bf16_root is not None:
            specs = [
                ("ref", f"{pid} | REF 440px", ref_dir, (234, 243, 255)),
                ("phase0", f"{pid} | Phase 0 (BF16 Rotate)", p0_dir, (255, 244, 232)),
                ("phase2_fp8_ep20", f"{pid} | Phase 2 FP8 ep20 (no --fp8_scaled)", p2_ep20_dir, (252, 234, 234)),
                ("phase2_bf16_ep10", f"{pid} | Phase 2 BF16 ep10 (m=1.0)", bf16_root / f"bf16_ep10_{pid}", (235, 248, 238)),
                ("phase2_bf16_ep20", f"{pid} | Phase 2 BF16 ep20 (m=1.0)", bf16_root / f"bf16_ep20_{pid}", (226, 245, 252)),
                ("phase2_bf16_ep20_m075", f"{pid} | Phase 2 BF16 ep20 (m=0.75)", bf16_root / f"bf16_ep20_m075_{pid}", (242, 238, 255)),
            ]
        else:
            specs = [
                ("ref", f"{pid} | REF 440px", ref_dir, (234, 243, 255)),
                ("phase0", f"{pid} | Phase 0 Zero-Train Wan2.1 + Remade-AI/Rotate", p0_dir, (255, 244, 232)),
                ("phase2_ep10", f"{pid} | Phase 2 Custom PsyGarden LoRA ep10 (440px)", p2_ep10_dir, (242, 238, 255)),
                ("phase2_ep20", f"{pid} | Phase 2 Custom PsyGarden LoRA ep20 (440px)", p2_ep20_dir, (230, 248, 236)),
            ]

        rows_for_plant = []
        summary["plants"][pid] = {}
        for key, prefix, dpath, bar_rgb in specs:
            row = load_atlas_row(prefix, dpath, orig_img, angles, cell_out=cell, bar_rgb=bar_rgb)
            if row is not None:
                rows_for_plant.append(row)
                summary["plants"][pid][key] = row[3]

        if rows_for_plant:
            plant_blocks.append((pid, rows_for_plant))

    if not plant_blocks:
        raise RuntimeError("No rendered atlases found for any requested plant_id!")

    total_rows = sum(len(rows) for _, rows in plant_blocks)
    W = pad + cols * (cell + pad)
    H = header_h + total_rows * (row_label_h + cell + pad) + max(0, len(plant_blocks) - 1) * plant_gap + pad
    canvas = Image.new("RGB", (W, H), (245, 246, 249))
    draw = ImageDraw.Draw(canvas)

    f_title = load_font(20)
    f_sub = load_font(13)
    f_row = load_font(13)
    f_col = load_font(13)
    f_badge = load_font(12)

    draw.text(
        (pad, 8),
        title_override or (
            "Task #065 Phase 2 BF16 vs FP8 Diagnostic Showdown — Color Recovery & Motion Isolation"
            if bf16_root is not None
            else "Task #065 Phase 2 Showdown — Custom PsyGarden Wan2.1-I2V-14B LoRA vs Phase 0 Zero-Train vs 440px Ref"
        ),
        fill=(24, 28, 36),
        font=f_title,
    )
    draw.text(
        (pad, 33),
        "Blind zero-shot test on held-out real Psy Garden V3 PNGs  |  w90/w0 measures 90-deg volume retention (>0.75 = true 3D, <0.55 = flat cardboard collapse)",
        fill=(80, 86, 98),
        font=f_sub,
    )

    col_titles = ["ORIG Input"] + [lbl for _, lbl in angles]
    y = header_h
    for b_idx, (_pid, rows) in enumerate(plant_blocks):
        if b_idx > 0:
            draw.line([pad, y + 2, W - pad, y + 2], fill=(186, 194, 206), width=2)
            y += plant_gap
        for row_title, imgs, bar_rgb, mrec in rows:
            draw.rectangle([pad, y, W - pad, y + row_label_h - 4], fill=bar_rgb, outline=(202, 210, 220))
            draw.text((pad + 10, y + 7), row_title, fill=(24, 30, 42), font=f_row)
            y += row_label_h

            ratio = float(mrec.get("w90_over_w0", 0.0))
            ratio_col = (20, 122, 54) if ratio >= 0.72 else ((184, 108, 18) if ratio >= 0.55 else (196, 36, 36))

            for c_idx, im in enumerate(imgs):
                x = pad + c_idx * (cell + pad)
                canvas.paste(im, (x, y))
                draw.rectangle([x, y, x + cell - 1, y + cell - 1], outline=(208, 213, 221), width=1)
                draw.rectangle([x + 6, y + 6, x + 114, y + 26], fill=(255, 255, 255), outline=(214, 219, 227))
                draw.text((x + 11, y + 8), col_titles[c_idx], fill=(38, 44, 56), font=f_col)

                # Highlight 90-deg width retention directly on F09 cell
                if c_idx == 2:
                    btxt = f"w90/w0={ratio:.2f}"
                    draw.rectangle([x + cell - 98, y + 6, x + cell - 6, y + 26], fill=(255, 255, 255), outline=ratio_col)
                    draw.text((x + cell - 93, y + 8), btxt, fill=ratio_col, font=f_badge)

            y += cell + pad

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, quality=92)
    print(f"Saved showdown sheet -> {out_path} ({W}x{H}, {total_rows} rows)", flush=True)
    print(json.dumps(summary, indent=2), flush=True)

    if summary_json is not None:
        summary_json.parent.mkdir(parents=True, exist_ok=True)
        summary_json.write_text(json.dumps(summary, indent=2))
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Build Phase 2 Custom Wan2.1 LoRA 4-row showdown comparison sheet")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH)
    ap.add_argument("--plants", nargs="+", default=["plant_0134", "plant_0050"])
    ap.add_argument("--ref-root", type=Path, default=DEFAULT_REF_ROOT)
    ap.add_argument("--phase0-root", type=Path, default=DEFAULT_PHASE0_ROOT)
    ap.add_argument("--phase2-root", type=Path, default=DEFAULT_PHASE2_ROOT)
    ap.add_argument("--bf16-root", type=Path, default=None)
    ap.add_argument("--v2-root", type=Path, default=None)
    ap.add_argument("--inputs-root", type=Path, default=DEFAULT_INPUTS_ROOT)
    ap.add_argument("--summary-json", type=Path, default=None)
    ap.add_argument("--title", type=str, default=None)
    args = ap.parse_args()

    build_showdown_sheet(
        out_path=args.out,
        plant_ids=args.plants,
        ref_root=args.ref_root,
        phase0_root=args.phase0_root,
        phase2_root=args.phase2_root,
        inputs_root=args.inputs_root,
        summary_json=args.summary_json,
        bf16_root=args.bf16_root,
        v2_root=args.v2_root,
        title_override=args.title,
    )


if __name__ == "__main__":
    main()
