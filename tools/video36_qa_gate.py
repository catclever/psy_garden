#!/usr/bin/env python3
"""
3-Stage Automated Quality Gate for Psy Garden 360-degree Video Turntable Assets (Kanban #074).

Stages:
  - Gate 1 (`evaluate_input_gate`): Validates square pure-white reference image, scale/margins,
    unentangled prompt safety (no `3d_npr_render`), and light-blossom risk prior to GPU inference.
  - Gate 2 (`evaluate_video_gate`): Validates generated 360-degree MP4 spec, pure-white corner
    fidelity & color cast, frame-to-frame cut spikes, 360-degree loop closure, height/width
    stability, static/frozen detection, 180-degree ping-pong reversal detection, and dual-band
    spin direction hint (`cw` / `ccw` / `ambiguous`).
  - Gate 3 (`choose_best_key_mode`, `evaluate_atlas_gate`, `audit_all_video36_assets`):
    Detects white-petal puncture between `pockets` vs `strict_pockets`, audits 440px atlas
    resolution & pivot tracking metrics, merges Gate 2 findings when source MP4 is present,
    and optionally persists canonical `qa_gate` metadata into `metadata.json`.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_video_turntable_atlas as bva  # noqa: E402

DEFAULT_LAB_ROOT = REPO_ROOT / "src" / "assets" / "turntable_lab"
DEFAULT_RUNS_ROOT = REPO_ROOT / "tools" / "candidates" / "video36_runs"


def _dedupe_preserve(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _status_from_lists(failures: Sequence[str], warnings: Sequence[str]) -> str:
    if failures:
        return "FAIL"
    if warnings:
        return "WARN"
    return "PASS"


def _load_rgb_over_white(img_path: Path) -> np.ndarray:
    with Image.open(img_path) as im:
        has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        if has_alpha:
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb = Image.alpha_composite(bg, rgba).convert("RGB")
        else:
            rgb = im.convert("RGB")
        return np.array(rgb, dtype=np.uint8)


def _load_video_frames(mp4_path: Path) -> np.ndarray:
    import imageio.v3 as iio

    try:
        frames = iio.imread(str(mp4_path), plugin="FFMPEG")
    except Exception:
        frames = iio.imread(str(mp4_path))
    arr = np.asarray(frames, dtype=np.uint8)
    if arr.ndim == 3:
        arr = arr[None, ...]
    return arr


def _corner_patches(rgb: np.ndarray, patch_size: int = 8) -> list[np.ndarray]:
    h, w = rgb.shape[:2]
    p = max(1, min(int(patch_size), h, w))
    return [
        rgb[:p, :p, :3],
        rgb[:p, w - p :, :3],
        rgb[h - p :, :p, :3],
        rgb[h - p :, w - p :, :3],
    ]


def evaluate_input_gate(img_path: Path, prompt: str = "", neg_prompt: str = "") -> dict[str, Any]:
    """Gate 1: Pre-inference input image & prompt safety audit."""
    path = Path(img_path)
    failures: list[str] = []
    warnings: list[str] = []

    if not path.is_file():
        failures.append("missing_input_image")
        return {
            "gate": "input",
            "status": "FAIL",
            "failures": failures,
            "warnings": warnings,
            "metrics": {"exists": False, "path": str(path)},
        }

    rgb = _load_rgb_over_white(path)
    h, w = rgb.shape[:2]

    corners = _corner_patches(rgb, patch_size=8)
    corners_min = float(min(int(c.min()) for c in corners))
    if corners_min < 245.0:
        failures.append("non_white_background")
    elif corners_min < 252.0:
        warnings.append("off_white_background")

    fg = (rgb < 245).any(axis=2)
    ys, xs = np.where(fg)
    if len(xs) == 0:
        failures.append("empty_foreground")
        fg_height_ratio = 0.0
        fg_width_ratio = 0.0
        border_margin_min = 0.0
        light_blossom_ratio = 0.0
        has_light_blossoms = False
    else:
        y0, y1 = int(ys.min()), int(ys.max())
        x0, x1 = int(xs.min()), int(xs.max())
        fg_height_ratio = float(y1 - y0 + 1) / float(max(h, 1))
        fg_width_ratio = float(x1 - x0 + 1) / float(max(w, 1))

        top_m = float(y0) / float(max(h, 1))
        bot_m = float(h - 1 - y1) / float(max(h, 1))
        left_m = float(x0) / float(max(w, 1))
        right_m = float(w - 1 - x1) / float(max(w, 1))
        border_margin_min = min(top_m, bot_m, left_m, right_m)

        if fg_height_ratio < 0.45 or fg_height_ratio > 0.94:
            failures.append("subject_scale_out_of_range")
        elif fg_height_ratio < 0.55 or fg_height_ratio > 0.88:
            warnings.append("subject_scale_tight")

        if border_margin_min < 0.02:
            failures.append("border_clipped")
        elif border_margin_min < 0.04:
            warnings.append("border_margin_tight")

        rgb_f = rgb.astype(np.float32)
        lum = rgb_f.mean(axis=2)
        chroma = rgb_f.max(axis=2) - rgb_f.min(axis=2)
        light_px = fg & (lum >= 210.0) & (chroma <= 35.0) & (lum < 252.0)
        light_blossom_ratio = float(light_px.sum()) / float(max(int(fg.sum()), 1))
        has_light_blossoms = bool(light_blossom_ratio >= 0.08)

    if "3d_npr_render" in (prompt or "").lower() or "3d_npr_render" in (neg_prompt or "").lower():
        failures.append("entangled_style_token")

    failures = _dedupe_preserve(failures)
    warnings = _dedupe_preserve(warnings)
    return {
        "gate": "input",
        "status": _status_from_lists(failures, warnings),
        "failures": failures,
        "warnings": warnings,
        "metrics": {
            "exists": True,
            "width": int(w),
            "height": int(h),
            "corners_min": round(corners_min, 2),
            "fg_height_ratio": round(fg_height_ratio, 4),
            "fg_width_ratio": round(fg_width_ratio, 4),
            "border_margin_min": round(border_margin_min, 4),
            "light_blossom_ratio": round(light_blossom_ratio, 4),
            "has_light_blossoms": has_light_blossoms,
        },
    }


def evaluate_video_frames(frames: np.ndarray, plant_type: str = "") -> dict[str, Any]:
    """Gate 2 core evaluator operating on an in-memory `(N, H, W, 3)` uint8 frame array."""
    del plant_type  # reserved for future species-specific tuning
    arr = np.asarray(frames, dtype=np.uint8)
    failures: list[str] = []
    warnings: list[str] = []

    if arr.ndim != 4 or arr.shape[0] < 2 or arr.shape[3] < 3:
        failures.append("invalid_video_spec")
        return {
            "gate": "video",
            "status": "FAIL",
            "failures": failures,
            "warnings": warnings,
            "direction_hint": "cw",
            "metrics": {
                "frame_count": int(arr.shape[0]) if arr.ndim >= 1 else 0,
                "height": int(arr.shape[1]) if arr.ndim >= 2 else 0,
                "width": int(arr.shape[2]) if arr.ndim >= 3 else 0,
            },
        }

    rgb_frames = arr[:, :, :, :3]
    n, h, w = rgb_frames.shape[:3]
    if n < 36 or h < 256 or w < 256:
        failures.append("invalid_video_spec")

    # Background fidelity across 5 anchor frames
    bg_indices = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1})
    bg_corner_min = 255.0
    bg_color_cast_max = 0.0
    for idx in bg_indices:
        for patch in _corner_patches(rgb_frames[idx], patch_size=8):
            p_f = patch.astype(np.float32)
            bg_corner_min = min(bg_corner_min, float(p_f.min()))
            spread = float((p_f.max(axis=2) - p_f.min(axis=2)).max())
            bg_color_cast_max = max(bg_color_cast_max, spread)

    if bg_corner_min < 225.0:
        failures.append("bg_dark_or_gray")
    elif bg_corner_min < 242.0:
        warnings.append("bg_off_white")

    if bg_color_cast_max > 18.0:
        failures.append("bg_color_cast")
    elif bg_color_cast_max > 12.0:
        warnings.append("bg_slight_color_cast")

    # Frame-to-frame continuity L1 diffs
    frames_f = rgb_frames.astype(np.float32)
    diffs = np.array([float(np.abs(frames_f[i + 1] - frames_f[i]).mean()) for i in range(n - 1)], dtype=np.float64)
    median_raw_diff = float(np.median(diffs))
    max_raw_diff = float(np.max(diffs))
    cut_spike_ratio = max_raw_diff / max(median_raw_diff, 1e-6) if max_raw_diff > 0.0 else 0.0

    if cut_spike_ratio > 2.2:
        failures.append("hard_cut_spike")
    elif cut_spike_ratio > 1.8:
        warnings.append("elevated_cut_spike")

    # 12-frame silhouette closure & geometric stability (adaptive per-frame bg threshold)
    sil_indices = np.linspace(0, n - 1, min(12, n), dtype=int).tolist()
    sil_masks = []
    for i in sil_indices:
        fr = rgb_frames[i]
        c_pixels = np.concatenate([p.reshape(-1, 3) for p in _corner_patches(fr, patch_size=8)], axis=0)
        bg_ref = float(np.median(c_pixels))
        sil_thresh = max(195.0, min(242.0, bg_ref - 14.0))
        sil_masks.append((fr < sil_thresh).any(axis=2))
    m_start, m_end = sil_masks[0], sil_masks[-1]
    union_loop = float((m_start | m_end).sum())
    loop_closure_iou = float((m_start & m_end).sum()) / union_loop if union_loop > 0.0 else 0.0

    if loop_closure_iou < 0.65:
        failures.append("open_loop_mismatch")
    elif loop_closure_iou < 0.78:
        warnings.append("loose_loop_closure")

    heights: list[float] = []
    widths: list[float] = []
    areas: list[float] = []
    for mask in sil_masks:
        ys, xs = np.where(mask)
        if len(xs) == 0:
            heights.append(0.0)
            widths.append(0.0)
            areas.append(0.0)
        else:
            heights.append(float(ys.max() - ys.min() + 1))
            widths.append(float(xs.max() - xs.min() + 1))
            areas.append(float(mask.sum()))

    mean_h = float(np.mean(heights))
    height_cv = float(np.std(heights) / max(mean_h, 1e-6))
    mean_area = float(np.mean(areas))
    area_cv = float(np.std(areas) / max(mean_area, 1e-6))
    max_w = max(widths) if widths else 0.0
    width_min_max_ratio = float(min(widths) / max(max_w, 1e-6)) if widths else 0.0

    if height_cv > 0.16:
        failures.append("height_instability")
    elif height_cv > 0.12:
        warnings.append("height_drift")

    if width_min_max_ratio < 0.30:
        failures.append("flat_cardboard_profile")
    elif width_min_max_ratio < 0.42:
        warnings.append("narrow_side_profile")

    # Spin consistency: full-frame + lower-front band [0.45*H, 0.92*H]
    full_mp = bva.compute_motion_profile(rgb_frames, num_windows=8, max_shift=16)
    band_y0 = int(round(0.45 * h))
    band_y1 = min(h, max(band_y0 + 16, int(round(0.92 * h))))
    lower_mp = bva.compute_motion_profile(rgb_frames[:, band_y0:band_y1, :, :], num_windows=8, max_shift=16)

    stall_windows = int(full_mp.get("stall_windows", 0))
    if stall_windows >= 5 or median_raw_diff < 1.5:
        failures.append("static_or_frozen_video")

    dx_curve = list(full_mp.get("dx_curve") or [])
    half = len(dx_curve) // 2
    h1 = float(sum(dx_curve[:half])) if half > 0 else 0.0
    h2 = float(sum(dx_curve[half:])) if half > 0 else 0.0
    if abs(h1) > 40.0 and abs(h2) > 40.0 and (h1 * h2 < 0.0):
        failures.append("ping_pong_reversal_180")

    full_net_dx = float(full_mp.get("net_dx", 0.0))
    lower_net_dx = float(lower_mp.get("net_dx", 0.0))
    full_rev = int(full_mp.get("reversal_windows", 0))

    if lower_net_dx > 40.0 and full_net_dx > 40.0 and full_rev <= 1:
        direction_hint = "ccw"
        warnings.append("likely_ccw_spin")
    elif abs(lower_net_dx) > 40.0 and abs(full_net_dx) > 40.0 and (lower_net_dx * full_net_dx < 0.0):
        direction_hint = "ambiguous"
        warnings.append("ambiguous_spin_direction")
    else:
        direction_hint = "cw"

    failures = _dedupe_preserve(failures)
    warnings = _dedupe_preserve(warnings)
    return {
        "gate": "video",
        "status": _status_from_lists(failures, warnings),
        "failures": failures,
        "warnings": warnings,
        "direction_hint": direction_hint,
        "metrics": {
            "frame_count": int(n),
            "width": int(w),
            "height": int(h),
            "bg_corner_min": round(bg_corner_min, 2),
            "bg_color_cast_max": round(bg_color_cast_max, 2),
            "median_raw_diff": round(median_raw_diff, 3),
            "max_raw_diff": round(max_raw_diff, 3),
            "cut_spike_ratio": round(cut_spike_ratio, 3),
            "loop_closure_iou": round(loop_closure_iou, 4),
            "height_cv": round(height_cv, 4),
            "area_cv": round(area_cv, 4),
            "width_min_max_ratio": round(width_min_max_ratio, 4),
            "full_net_dx": round(full_net_dx, 2),
            "lower_band_net_dx": round(lower_net_dx, 2),
            "half1_dx": round(h1, 2),
            "half2_dx": round(h2, 2),
            "reversal_windows": full_rev,
            "stall_windows": stall_windows,
            "speed_cv": float(full_mp.get("speed_cv", 0.0)),
            "dx_curve": dx_curve,
            "lower_dx_curve": list(lower_mp.get("dx_curve") or []),
        },
    }


def evaluate_video_gate(mp4_path: Path, plant_type: str = "") -> dict[str, Any]:
    """Gate 2: Evaluate a generated 360-degree turntable MP4."""
    path = Path(mp4_path)
    if not path.is_file():
        return {
            "gate": "video",
            "status": "FAIL",
            "failures": ["missing_video_file"],
            "warnings": [],
            "direction_hint": "cw",
            "metrics": {"exists": False, "path": str(path)},
        }
    frames = _load_video_frames(path)
    return evaluate_video_frames(frames, plant_type=plant_type)


def choose_best_key_mode(
    frames: np.ndarray,
    sample_indices: list[int] | None = None,
    puncture_drop_threshold_pct: float = 3.5,
) -> dict[str, Any]:
    """Gate 3 white-petal puncture detector comparing `pockets` vs `strict_pockets`."""
    n = len(frames)
    if n == 0:
        return {
            "recommended_key_mode": "pockets",
            "petal_puncture_detected": False,
            "pockets_fg_pct": 0.0,
            "strict_fg_pct": 0.0,
            "drop_pct": 0.0,
            "rel_drop_pct": 0.0,
            "sample_indices": [],
            "threshold_pct": float(puncture_drop_threshold_pct),
        }

    if sample_indices is None:
        raw_indices = [0, n // 4, n // 2, (3 * n) // 4]
    else:
        raw_indices = list(sample_indices)

    used_indices: list[int] = []
    seen: set[int] = set()
    for idx in raw_indices:
        clamped = max(0, min(n - 1, int(idx)))
        if clamped not in seen:
            seen.add(clamped)
            used_indices.append(clamped)

    pockets_pcts: list[float] = []
    strict_pcts: list[float] = []
    petal_like_pcts: list[float] = []
    diff_chromas: list[float] = []
    for idx in used_indices:
        frame_rgb = np.asarray(frames[idx], dtype=np.uint8)[:, :, :3]
        rgba_pockets = bva.key_white_background_rgba(frame_rgb, key_mode="pockets")
        rgba_strict = bva.key_white_background_rgba(frame_rgb, key_mode="strict_pockets")
        pockets_pcts.append(float((rgba_pockets[:, :, 3] > 20).mean() * 100.0))
        strict_pcts.append(float((rgba_strict[:, :, 3] > 20).mean() * 100.0))

        # Distinguish tinted/shaded light petals from pure-white trapped background holes.
        # Handle 16:9 inputs where key_white_background_rgba may center-crop to square.
        rh, rw = rgba_strict.shape[:2]
        fh, fw = frame_rgb.shape[:2]
        if (rh, rw) != (fh, fw):
            y0 = max(0, (fh - rh) // 2)
            x0 = max(0, (fw - rw) // 2)
            aligned_rgb = frame_rgb[y0 : y0 + rh, x0 : x0 + rw]
        else:
            aligned_rgb = frame_rgb
        diff_mask = (rgba_strict[:, :, 3] > 20) & ~(rgba_pockets[:, :, 3] > 20)
        if diff_mask.any():
            pix = aligned_rgb[diff_mask].astype(np.float32)
            lum = pix.mean(axis=1)
            chroma = pix.max(axis=1) - pix.min(axis=1)
            pl = float(((lum < 238.0) | ((lum < 245.0) & (chroma >= 10.0))).sum()) / float(rh * rw) * 100.0
            petal_like_pcts.append(pl)
            diff_chromas.append(float(np.median(chroma)))
        else:
            petal_like_pcts.append(0.0)
            diff_chromas.append(0.0)

    pockets_fg_pct = float(np.mean(pockets_pcts))
    strict_fg_pct = float(np.mean(strict_pcts))
    drop_pct = max(0.0, strict_fg_pct - pockets_fg_pct)
    rel_drop_pct = (drop_pct / max(strict_fg_pct, 1.0)) * 100.0
    petal_like_pct = float(np.mean(petal_like_pcts))
    med_diff_chroma = float(np.mean(diff_chromas))
    petal_puncture_detected = bool(
        drop_pct > float(puncture_drop_threshold_pct)
        and (
            petal_like_pct >= 3.2
            or (petal_like_pct >= 2.4 and med_diff_chroma >= 10.5)
        )
    )
    recommended_key_mode = "strict_pockets" if petal_puncture_detected else "pockets"

    return {
        "recommended_key_mode": recommended_key_mode,
        "petal_puncture_detected": petal_puncture_detected,
        "pockets_fg_pct": round(pockets_fg_pct, 3),
        "strict_fg_pct": round(strict_fg_pct, 3),
        "drop_pct": round(drop_pct, 3),
        "rel_drop_pct": round(rel_drop_pct, 3),
        "petal_like_pct": round(petal_like_pct, 3),
        "med_diff_chroma": round(med_diff_chroma, 2),
        "sample_indices": used_indices,
        "threshold_pct": float(puncture_drop_threshold_pct),
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def evaluate_atlas_gate(
    plant_dir: Path,
    mp4_path: Path | None = None,
    write_metadata: bool = False,
    runs_root: Path | None = None,
) -> dict[str, Any]:
    """Gate 3: Full atlas audit combining metadata metrics, optional Gate 2 video check, and puncture detection."""
    pdir = Path(plant_dir)
    meta_path = pdir / "metadata.json"
    if not meta_path.is_file():
        return {
            "version": 1,
            "checked_at": int(time.time()),
            "status": "FAIL",
            "reasons": ["missing_metadata_json"],
            "failures": ["missing_metadata_json"],
            "warnings": [],
            "recommended_key_mode": "pockets",
            "metrics": {"metadata_exists": False},
        }

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    failures: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}

    cell_w = int(meta.get("cell_w", 0))
    cell_h = int(meta.get("cell_h", 0))
    metrics["cell_w"] = cell_w
    metrics["cell_h"] = cell_h
    if cell_w < 440 or cell_h < 440:
        failures.append("legacy_low_res_220px")

    pt = meta.get("pivot_tracking") or {}
    rx_med = float(pt.get("rx_med_err_px", 0.0))
    ry_med = float(pt.get("ry_med_err_px", 0.0))
    max_below = float(pt.get("max_below_root_px", 0.0))
    rx_amp = float(pt.get("rx_amp_px", 0.0))
    metrics["rx_med_err_px"] = round(rx_med, 3)
    metrics["ry_med_err_px"] = round(ry_med, 3)
    metrics["max_below_root_px"] = round(max_below, 3)
    metrics["rx_amp_px"] = round(rx_amp, 3)

    # When rx_amp_px == 0.0, #069 basal_core constant-pivot fallback locked rx stationary,
    # so rx_med_err_px reflects raw noisy single-frame calibrator spread rather than output drift.
    if rx_amp == 0.0:
        if rx_med > 22.0:
            warnings.append("root_rx_drift")
    else:
        if rx_med > 12.0:
            failures.append("root_rx_drift")
        elif rx_med > 6.5:
            warnings.append("root_rx_drift")

    # fit_ry uses harmonics=0 (flat ground plane), so cascading tips can yield higher raw ry residual.
    if ry_med > 18.0:
        failures.append("root_ry_drift")
    elif ry_med > 9.0:
        warnings.append("root_ry_drift")

    # Evaluate true bottom-edge clearance in the output cell rather than raw drooping-branch pixels.
    ra = meta.get("root_anchor_px")
    crown_h = float(meta.get("crown_h") or 0.0)
    const_raw_ch = float(pt.get("const_raw_crown_h") or 0.0)
    if isinstance(ra, (list, tuple)) and len(ra) >= 2 and cell_h > 0:
        scale = (crown_h / const_raw_ch) if (crown_h > 0.0 and const_raw_ch > 0.0) else 1.0
        bottom_clearance = float(cell_h) - float(ra[1]) - (max_below * scale)
        metrics["bottom_clearance_px"] = round(bottom_clearance, 2)
        if bottom_clearance < 0.0:
            failures.append("root_below_overflow")
        elif bottom_clearance < 4.0:
            warnings.append("root_below_overflow")
    else:
        if max_below > 48.0:
            failures.append("root_below_overflow")
        elif max_below > 35.0:
            warnings.append("root_below_overflow")

    # rx_amp_px is compensated during slicing when rx_med_err_px <= 4.0.
    if rx_amp > 35.0 or (rx_amp > 20.0 and rx_med > 4.0):
        failures.append("root_rx_wobble")
    elif rx_amp > 22.0:
        warnings.append("root_rx_wobble")

    meta_cut = float(meta.get("cut_spike_ratio", 1.0))
    metrics["cut_spike_ratio"] = round(meta_cut, 3)
    if meta_cut > 2.2:
        failures.append("hard_cut_spike")
    elif meta_cut > 1.8:
        warnings.append("elevated_cut_spike")

    plant_id = str(meta.get("plant_id") or pdir.name.replace("_video36", ""))
    resolved_mp4: Path | None = Path(mp4_path) if mp4_path is not None else None
    if resolved_mp4 is None:
        if runs_root is not None:
            cand = Path(runs_root) / plant_id / "single_360.mp4"
            if cand.is_file():
                resolved_mp4 = cand
        elif _is_within(pdir, REPO_ROOT):
            cand = DEFAULT_RUNS_ROOT / plant_id / "single_360.mp4"
            if cand.is_file():
                resolved_mp4 = cand

    recommended_key_mode = str(meta.get("key_mode") or "pockets")
    if resolved_mp4 is not None and resolved_mp4.is_file():
        frames = _load_video_frames(resolved_mp4)
        vid_res = evaluate_video_frames(frames, plant_type=str(meta.get("plant_type") or ""))
        vid_failures = list(vid_res.get("failures") or [])
        vid_warnings = list(vid_res.get("warnings") or [])
        if bool(meta.get("reverse_spin", False)):
            vid_warnings = [w for w in vid_warnings if w != "likely_ccw_spin"]

        failures.extend(vid_failures)
        warnings.extend(vid_warnings)

        vid_metrics = vid_res.get("metrics") or {}
        for k, v in vid_metrics.items():
            if k == "cut_spike_ratio":
                metrics["video_cut_spike_ratio"] = v
            else:
                metrics[k] = v
        metrics["direction_hint"] = vid_res.get("direction_hint", "cw")

        key_check = choose_best_key_mode(frames)
        recommended_key_mode = str(key_check["recommended_key_mode"])
        metrics["pockets_fg_pct"] = key_check["pockets_fg_pct"]
        metrics["strict_fg_pct"] = key_check["strict_fg_pct"]
        metrics["key_drop_pct"] = key_check["drop_pct"]
        metrics["key_rel_drop_pct"] = key_check["rel_drop_pct"]
        metrics["petal_puncture_detected"] = key_check["petal_puncture_detected"]

        if key_check["petal_puncture_detected"] and str(meta.get("key_mode") or "") == "pockets":
            warnings.append("white_petal_puncture_risk_use_strict_pockets")

    failures = _dedupe_preserve(failures)
    failure_set = set(failures)
    warnings = [w for w in _dedupe_preserve(warnings) if w not in failure_set]
    if "hard_cut_spike" in failure_set:
        warnings = [w for w in warnings if w != "elevated_cut_spike"]

    status = _status_from_lists(failures, warnings)
    qa_gate = {
        "version": 1,
        "checked_at": int(time.time()),
        "status": status,
        "reasons": list(failures) + list(warnings),
        "failures": failures,
        "warnings": warnings,
        "recommended_key_mode": recommended_key_mode,
        "metrics": metrics,
    }

    if write_metadata:
        meta["qa_gate"] = qa_gate
        _atomic_write_json(meta_path, meta)

    return qa_gate


def audit_all_video36_assets(
    lab_root: Path = DEFAULT_LAB_ROOT,
    runs_root: Path | None = None,
    write_metadata: bool = True,
    plant_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Audit all (or filtered) `*_video36` assets under `lab_root` (excluding `*_opt*`)."""
    resolved_lab = Path(lab_root)
    resolved_runs = Path(runs_root) if runs_root is not None else DEFAULT_RUNS_ROOT
    want_ids = set(plant_ids) if plant_ids else None

    counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    results: dict[str, Any] = {}

    if resolved_lab.exists():
        for plant_dir in sorted(resolved_lab.glob("*_video36")):
            if not plant_dir.is_dir() or "_opt" in plant_dir.name:
                continue
            meta_file = plant_dir / "metadata.json"
            if not meta_file.is_file():
                continue
            pid = plant_dir.name[:-8] if plant_dir.name.endswith("_video36") else plant_dir.name.replace("_video36", "")
            if want_ids is not None and pid not in want_ids:
                continue
            mp4_cand = resolved_runs / pid / "single_360.mp4"
            qa = evaluate_atlas_gate(
                plant_dir=plant_dir,
                mp4_path=mp4_cand if mp4_cand.is_file() else None,
                write_metadata=write_metadata,
                runs_root=resolved_runs,
            )
            results[pid] = qa
            st = str(qa.get("status", "FAIL"))
            counts[st] = counts.get(st, 0) + 1

    return {
        "total": len(results),
        "counts": counts,
        "results": results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="3-Stage Quality Gate for Psy Garden 360-deg video36 assets")
    ap.add_argument("--audit-all", action="store_true", help="Audit all plant_*_video36 directories")
    ap.add_argument("--lab-root", type=Path, default=DEFAULT_LAB_ROOT)
    ap.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS_ROOT)
    ap.add_argument("--plant-id", action="append", default=None, help="Filter plant_id(s) for --audit-all")
    ap.add_argument("--no-write", action="store_true", help="Do not write qa_gate into metadata.json")
    ap.add_argument("--check-input", type=Path, default=None, help="Run Gate 1 on a single reference image")
    ap.add_argument("--prompt", default="", help="Optional prompt string for --check-input")
    ap.add_argument("--neg-prompt", default="", help="Optional negative prompt string for --check-input")
    ap.add_argument("--check-video", type=Path, default=None, help="Run Gate 2 on a single MP4")
    ap.add_argument("--check-atlas", type=Path, default=None, help="Run Gate 3 on a single plant_*_video36 dir")
    ap.add_argument("--mp4", type=Path, default=None, help="Optional MP4 path for --check-atlas")
    args = ap.parse_args(argv)

    if args.check_input is not None:
        res = evaluate_input_gate(args.check_input, prompt=args.prompt, neg_prompt=args.neg_prompt)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] != "FAIL" else 1

    if args.check_video is not None:
        res = evaluate_video_gate(args.check_video)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] != "FAIL" else 1

    if args.check_atlas is not None:
        res = evaluate_atlas_gate(
            args.check_atlas,
            mp4_path=args.mp4,
            write_metadata=not args.no_write,
            runs_root=args.runs_root,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] != "FAIL" else 1

    if args.audit_all:
        report = audit_all_video36_assets(
            lab_root=args.lab_root,
            runs_root=args.runs_root,
            write_metadata=not args.no_write,
            plant_ids=args.plant_id,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    ap.error("Specify one of --audit-all, --check-input, --check-video, or --check-atlas")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
