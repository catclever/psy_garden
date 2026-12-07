#!/usr/bin/env python3
"""
Slice a 360-degree pure-white studio turnaround video into a jitter-free 6x6 (36-frame)
RGBA WebP sprite atlas with border-connected white keying, circular 3-tap temporal smoothing,
and per-frame stem-first root_anchor + crown_h alignment.
"""

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from root_anchor_calibrator import calibrate_root_anchor

DEFAULT_INPUT_MP4 = REPO_ROOT / "tools" / "candidates" / "turntable_lab_sheets" / "plant_0000_video_360_6s.mp4"
DEFAULT_OUT_DIR = REPO_ROOT / "src" / "assets" / "turntable_lab" / "plant_0000_video36"


def _split_rgba_hue_layers(rgba_img: Image.Image) -> tuple[Image.Image, Image.Image, Image.Image]:
    arr = np.array(rgba_img.convert("RGBA"), dtype=np.uint8)
    r = arr[:, :, 0].astype(np.int16)
    g = arr[:, :, 1].astype(np.int16)
    b = arr[:, :, 2].astype(np.int16)
    a = arr[:, :, 3]

    visible = a > 0
    is_red = visible & (((r > g + 15) & (r > b + 15)) | ((r >= g) & (r >= b) & ~((g > r + 15) & (g > b + 15)) & ~((b > r + 15) & (b > g + 15))))
    is_green = visible & ~is_red & (((g > r + 15) & (g > b + 15)) | ((g >= r) & (g >= b)))
    is_blue = visible & ~is_red & ~is_green

    empty = np.zeros_like(arr)
    red_arr = empty.copy()
    green_arr = empty.copy()
    blue_arr = empty.copy()

    red_arr[is_red] = arr[is_red]
    green_arr[is_green] = arr[is_green]
    blue_arr[is_blue] = arr[is_blue]

    return (
        Image.fromarray(red_arr, mode="RGBA"),
        Image.fromarray(green_arr, mode="RGBA"),
        Image.fromarray(blue_arr, mode="RGBA"),
    )


def key_white_background_rgba(rgb_frame: np.ndarray, key_mode: str = "pockets") -> np.ndarray:
    """Border-connected white keying with physical distance-to-white matte unmixing & pocket clearing."""
    h, w, _ = rgb_frame.shape
    side = min(h, w)
    y0 = (h - side) // 2
    x0 = (w - side) // 2
    sq = rgb_frame[y0 : y0 + side, x0 : x0 + side, :3].astype(np.uint8)
    sq_f = sq.astype(np.float32)

    r_min = sq_f.min(axis=2)
    r_max = sq_f.max(axis=2)
    chroma = r_max - r_min
    d_white = np.linalg.norm(255.0 - sq_f, axis=2)
    conn_3x3 = np.ones((3, 3), dtype=bool)

    # Exterior pure/off-white background connected to borders (isotropic Euclidean sphere around #FFFFFF)
    pure_white = d_white < 38.0 if key_mode == "pockets" else ((r_min > 234.0) & (chroma < 22.0))
    labeled_bg, num_bg = ndimage.label(pure_white, structure=np.ones((3, 3), dtype=np.int32))
    border_labels = set()
    if num_bg > 0:
        border_labels.update(np.unique(labeled_bg[0, :]).tolist())
        border_labels.update(np.unique(labeled_bg[-1, :]).tolist())
        border_labels.update(np.unique(labeled_bg[:, 0]).tolist())
        border_labels.update(np.unique(labeled_bg[:, -1]).tolist())
    border_labels.discard(0)

    ext_bg = np.isin(labeled_bg, list(border_labels)) if border_labels else np.zeros((side, side), dtype=bool)

    if key_mode == "pockets":
        # Enclosed pure/off-white pockets between overlapping branches or stems
        enclosed_core = (d_white <= 40.0) & (~ext_bg)
        labeled_enc, num_enc = ndimage.label(enclosed_core, structure=np.ones((3, 3), dtype=np.int32))
        if num_enc > 0:
            enc_counts = np.bincount(labeled_enc.ravel())
            valid_enc = np.where(enc_counts[1:] >= 3)[0] + 1
            if len(valid_enc) > 0:
                enc_seeds = np.isin(labeled_enc, valid_enc)
                enclosed_bg = ndimage.binary_propagation(
                    enc_seeds,
                    mask=((d_white <= 54.0) & (~ext_bg)),
                    structure=conn_3x3,
                )
                ext_bg = ext_bg | enclosed_bg
    elif key_mode == "strict_pockets":
        # Protect watercolor white/lavender petals while clearing larger pure-white background gaps between branches
        enclosed_core = (r_min >= 249.0) & (chroma <= 5.0) & (~ext_bg)
        labeled_enc, num_enc = ndimage.label(enclosed_core, structure=np.ones((3, 3), dtype=np.int32))
        if num_enc > 0:
            enc_counts = np.bincount(labeled_enc.ravel())
            valid_enc = np.where(enc_counts[1:] >= 24)[0] + 1
            if len(valid_enc) > 0:
                enc_seeds = np.isin(labeled_enc, valid_enc)
                cand_pockets = ndimage.binary_propagation(
                    enc_seeds,
                    mask=((r_min >= 244.0) & (chroma <= 9.0) & (~ext_bg)),
                    structure=conn_3x3,
                )
                # Reject specular highlights inside white/cream/lavender petals bounded by bright petals
                lbl_pock, num_pock = ndimage.label(cand_pockets, structure=np.ones((3, 3), dtype=np.int32))
                if num_pock > 0:
                    luma = sq_f.mean(axis=2)
                    bright_petal_px = (
                        (luma >= 182.0)
                        & ((sq_f[:, :, 1] - sq_f[:, :, 0]) < 8.0)
                        & ((sq_f[:, :, 1] - sq_f[:, :, 2]) < 14.0)
                    )
                    pock_slices = ndimage.find_objects(lbl_pock)
                    approved_ids = []
                    for pid in range(1, num_pock + 1):
                        sl = pock_slices[pid - 1]
                        if sl is None:
                            continue
                        y_a = max(0, sl[0].start - 3)
                        y_b = min(side, sl[0].stop + 3)
                        x_a = max(0, sl[1].start - 3)
                        x_b = min(side, sl[1].stop + 3)
                        sub_comp = lbl_pock[y_a:y_b, x_a:x_b] == pid
                        sub_ring = (
                            ndimage.binary_dilation(sub_comp, iterations=3)
                            & (~cand_pockets[y_a:y_b, x_a:x_b])
                            & (~ext_bg[y_a:y_b, x_a:x_b])
                        )
                        if not np.any(sub_ring):
                            continue
                        ring_luma = float(luma[y_a:y_b, x_a:x_b][sub_ring].mean())
                        ring_petal_ratio = float(bright_petal_px[y_a:y_b, x_a:x_b][sub_ring].mean())
                        if ring_luma < 178.0 and ring_petal_ratio < 0.35:
                            approved_ids.append(pid)
                    if approved_ids:
                        ext_bg = ext_bg | np.isin(lbl_pock, approved_ids)

    # Outer matte zone propagation: geodesic distance-to-white clearing & unmix band
    if key_mode == "pockets":
        near_bg = ndimage.binary_dilation(ext_bg, iterations=8, structure=conn_3x3) & (~ext_bg)
        clear_mask = (d_white <= 54.0) | ((d_white <= 72.0) & (chroma <= 22.0))
        ext_bg = ndimage.binary_propagation(ext_bg, mask=(ext_bg | (near_bg & clear_mask)), structure=conn_3x3)
        matte_seeds = ndimage.binary_dilation(ext_bg, iterations=1, structure=conn_3x3) & (~ext_bg)
        matte_band = ndimage.binary_propagation(
            matte_seeds & (d_white <= 135.0),
            mask=(near_bg & (d_white <= 135.0)),
            structure=conn_3x3,
        )
        edge_band = matte_band | (ndimage.binary_dilation(ext_bg, iterations=3, structure=conn_3x3) & (~ext_bg))
    else:
        soft_white = (r_min > 218.0) & (chroma < 28.0)
        ext_bg = ext_bg | (ndimage.binary_dilation(ext_bg, iterations=2) & soft_white)
        edge_band = ndimage.binary_dilation(ext_bg, iterations=3, structure=conn_3x3) & (~ext_bg)

    fg_binary = ~ext_bg
    # Keep largest component + nearby pieces (dist <= 20px), discard compression specks
    labeled_fg, num_fg = ndimage.label(fg_binary, structure=np.ones((3, 3), dtype=np.int32))
    if num_fg > 1:
        counts = np.bincount(labeled_fg.ravel())
        main_id = int(1 + np.argmax(counts[1:]))
        slices = ndimage.find_objects(labeled_fg)
        ms = slices[main_id - 1]
        my0, my1 = ms[0].start, ms[0].stop - 1
        mx0, mx1 = ms[1].start, ms[1].stop - 1
        keep_mask = np.zeros_like(fg_binary)
        keep_mask[labeled_fg == main_id] = True
        for cid in range(1, num_fg + 1):
            if cid == main_id:
                continue
            cs = slices[cid - 1]
            if cs is None:
                continue
            cy0, cy1 = cs[0].start, cs[0].stop - 1
            cx0, cx1 = cs[1].start, cs[1].stop - 1
            dx = max(0, cx0 - mx1, mx0 - cx1)
            dy = max(0, cy0 - my1, my0 - cy1)
            if math.hypot(dx, dy) <= 20.0 and counts[cid] >= 12:
                keep_mask[labeled_fg == cid] = True
        fg_binary = keep_mask
        edge_band = edge_band & fg_binary

    alpha = np.where(fg_binary, 255.0, 0.0)
    if key_mode == "pockets":
        soft_a = np.clip((d_white - 54.0) / 91.0, 0.0, 1.0) * 255.0
        # Physical validity floor keeps dark ink edges from clipping negative during white unmixing
        phys_floor_a = np.clip((255.0 - r_min) / 245.0, 0.0, 1.0) * 255.0
        comb_a = np.maximum(soft_a, phys_floor_a)
        alpha[edge_band] = np.minimum(alpha[edge_band], comb_a[edge_band])
    else:
        bg_dist = 255.0 - r_min
        soft_alpha = np.clip((bg_dist - 10.0) / 38.0, 0.0, 1.0) * 255.0
        alpha[edge_band] = np.minimum(alpha[edge_band], soft_alpha[edge_band])

    # Clear stray isolated faint alpha outside fg_binary
    alpha[alpha < 8.0] = 0.0

    # Physical white unmixing on semi-transparent boundary pixels: F = (C - (1 - a) * W) / a
    out_rgb = sq_f.copy()
    semi = (alpha > 0.0) & (alpha < 254.5)
    a_norm = np.maximum(alpha[semi] / 255.0, 0.05)[:, None]
    out_rgb[semi] = np.clip((out_rgb[semi] - 255.0 * (1.0 - a_norm)) / a_norm, 0.0, 255.0)
    out_rgb[alpha <= 0.0] = 0.0

    rgba = np.zeros((side, side, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.round(out_rgb).astype(np.uint8)
    rgba[:, :, 3] = np.round(alpha).astype(np.uint8)
    return rgba


def _detect_basal_core_root(rgba: np.ndarray) -> tuple[float, float]:
    """Stable foreground basal-zone centroid & ground line for bushy/non-woody plants."""
    fg = rgba[:, :, 3] > 38
    ys, xs = np.where(fg)
    if len(xs) == 0:
        return rgba.shape[1] * 0.5, rgba.shape[0] * 0.9
    top_y, bot_y = int(ys.min()), int(ys.max())
    vis_h = max(1, bot_y - top_y + 1)
    band = ys >= (top_y + 0.78 * vis_h)
    bx = xs[band] if band.any() else xs
    return float(np.median(bx)), float(np.percentile(ys, 99.5))


def detect_turntable_frame_root(rgba: np.ndarray, plant_type: str = "") -> dict:
    """Detect frame root anchor, prioritizing strict brown woody trunk shaft on trees/shrubs."""
    h, w, _ = rgba.shape
    a = rgba[:, :, 3]
    fg = a > 38
    ys, xs = np.where(fg)
    if len(xs) == 0:
        return {
            "rx": w * 0.5,
            "ry": h * 0.9,
            "top_y": 0.0,
            "bot_y": float(max(0, h - 1)),
            "fg_w": float(w),
            "conf": 0.1,
            "mode": "empty",
        }

    top_y, bot_y = int(ys.min()), int(ys.max())
    min_x, max_x = int(xs.min()), int(xs.max())
    vis_h = max(1, bot_y - top_y + 1)
    vis_w = max(1, max_x - min_x + 1)
    fg_area = int(fg.sum())

    if plant_type.lower() in ("tree", "shrub", "bonsai"):
        r = rgba[:, :, 0].astype(np.int16)
        g = rgba[:, :, 1].astype(np.int16)
        b = rgba[:, :, 2].astype(np.int16)
        c_max = np.maximum(np.maximum(r, g), b)
        c_min = np.minimum(np.minimum(r, g), b)
        chroma = c_max - c_min
        # Desaturated brown/umber bark (rejects high-chroma yellow/ochre/amber autumn leaves & purple foliage) + grey/charcoal bark
        warm_bark = (
            (r >= g + 4)
            & ((r - g) <= 50)
            & (r >= b + 8)
            & (g >= b - 3)
            & (chroma <= 72)
            & (r <= 160)
            & (g <= 135)
        )
        grey_bark = (chroma <= 22) & (c_max >= 18) & (c_max <= 135)
        woody = fg & (warm_bark | grey_bark)

        x_lo = int(min_x + 0.14 * vis_w)
        x_hi = int(max_x - 0.14 * vis_w)
        y68 = int(top_y + 0.68 * vis_h)
        y84 = int(top_y + 0.84 * vis_h)
        y72 = int(top_y + 0.72 * vis_h)

        woody_shaft = np.zeros_like(woody)
        woody_shaft[y68 : bot_y + 1, x_lo : x_hi + 1] = woody[y68 : bot_y + 1, x_lo : x_hi + 1]
        woody_bot = np.zeros_like(woody)
        woody_bot[y72 : bot_y + 1, x_lo : x_hi + 1] = woody[y72 : bot_y + 1, x_lo : x_hi + 1]
        woody_ground = np.zeros_like(woody)
        woody_ground[y84 : bot_y + 1, x_lo : x_hi + 1] = woody[y84 : bot_y + 1, x_lo : x_hi + 1]

        if int(woody_shaft.sum()) >= max(120, int(0.006 * fg_area)) and int(woody_bot.sum()) >= max(80, int(0.004 * fg_area)):
            col_hist = (
                woody_ground.sum(axis=0).astype(np.float64) * 2.5
                + woody_shaft.sum(axis=0).astype(np.float64) * 0.5
            )
            col_smooth = ndimage.gaussian_filter1d(col_hist, sigma=max(5.0, 0.025 * vis_w))
            col_peak = float(np.argmax(col_smooth))
            ref_mask = woody_ground if int(woody_ground.sum()) >= 40 else woody_shaft
            sy, sx = np.where(ref_mask)
            in_shaft_corr = np.abs(sx - col_peak) <= max(24.0, 0.14 * vis_w)
            in_shaft_count = int(in_shaft_corr.sum())
            rx = float(np.median(sx[in_shaft_corr])) if in_shaft_count >= 25 else col_peak

            wy, wx = np.where(woody_bot)
            in_bot_corr = np.abs(wx - rx) <= max(35.0, 0.22 * vis_w)
            ry = float(np.percentile(wy[in_bot_corr], 97.5)) if int(in_bot_corr.sum()) >= 20 else float(np.percentile(wy, 97.5))
            if ry >= top_y + 0.85 * vis_h:
                conf = float(min(3.0, in_shaft_count / 200.0))
                return {
                    "rx": rx,
                    "ry": ry,
                    "top_y": float(top_y),
                    "bot_y": float(bot_y),
                    "fg_w": float(vis_w),
                    "conf": conf,
                    "mode": "woody_shaft",
                }

    pil_rgba = Image.fromarray(rgba, mode="RGBA")
    red_img, green_img, blue_img = _split_rgba_hue_layers(pil_rgba)
    cal = calibrate_root_anchor(red_img, green_img, blue_img)
    return {
        "rx": float(cal["root_x"]),
        "ry": float(cal["root_y"]),
        "top_y": float(top_y),
        "bot_y": float(bot_y),
        "fg_w": float(vis_w),
        "conf": 1.0,
        "mode": "calibrator",
    }


def _fit_periodic_huber(
    vals: list[float],
    weights: list[float],
    harmonics: int = 1,
    iters: int = 12,
) -> tuple[np.ndarray, np.ndarray]:
    """Fit a closed 360-deg Fourier curve via weighted Huber IRLS for rigid-pivot lock."""
    n = len(vals)
    theta = np.linspace(0.0, 2.0 * np.pi, n, endpoint=False)
    cols = [np.ones(n, dtype=np.float64)]
    for k in range(1, harmonics + 1):
        cols.append(np.cos(k * theta))
        cols.append(np.sin(k * theta))
    design = np.column_stack(cols)
    y = np.asarray(vals, dtype=np.float64)
    w0 = np.maximum(np.asarray(weights, dtype=np.float64), 1e-3)
    w = w0.copy()
    coef = np.zeros(design.shape[1], dtype=np.float64)
    for _ in range(iters):
        sqw = np.sqrt(w)
        coef, *_ = np.linalg.lstsq(design * sqw[:, None], y * sqw, rcond=None)
        res = y - design @ coef
        mad = float(np.median(np.abs(res)))
        scale = max(1.4826 * mad, 1.5)
        abs_res = np.abs(res)
        huber = np.where(abs_res <= 1.5 * scale, 1.0, (1.5 * scale) / np.maximum(abs_res, 1e-6))
        w = np.maximum(w0 * huber, 1e-3)
    return design @ coef, coef


def _estimate_horizontal_flow_step(f0: np.ndarray, f1: np.ndarray, max_shift: int = 16) -> float:
    """Estimate signed horizontal foreground displacement dx (in full-res px) from f0 to f1.
    Negative dx = front-hemisphere features moving right-to-left (clockwise spin viewed from above).
    """
    h, w = f0.shape[:2]
    scale = 2 if (h >= 300 and w >= 400) else 1
    a = f0[::scale, ::scale, :3].astype(np.float32)
    b = f1[::scale, ::scale, :3].astype(np.float32)

    fg = ((255.0 - a.min(axis=2)) > 25.0) | ((255.0 - b.min(axis=2)) > 25.0)
    ys, xs = np.where(fg)
    if len(xs) < 64:
        return 0.0

    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    fg_h, fg_w = y1 - y0, x1 - x0
    if fg_h < 12 or fg_w < 12:
        return 0.0

    max_s = max(2, int(round(max_shift / scale)))
    # Focus on rotating canopy above static root base and inside outer silhouette limbs
    cy0 = y0 + int(0.08 * fg_h)
    cy1 = y0 + max(int(0.80 * fg_h), int(0.08 * fg_h) + 8)
    cy1 = min(cy1, a.shape[0])
    cx0 = x0 + int(0.18 * fg_w)
    cx1 = x1 - int(0.18 * fg_w)
    if cx1 - cx0 < 2 * max_s + 8:
        pad = (2 * max_s + 8 - (cx1 - cx0)) // 2 + 1
        cx0 = max(0, cx0 - pad)
        cx1 = min(a.shape[1], cx1 + pad)
    if cy1 - cy0 < 6 or cx1 - cx0 < 2 * max_s + 6:
        return 0.0

    patch_a = a[cy0:cy1, cx0:cx1]
    if float(np.abs(patch_a[:, 1:, :] - patch_a[:, :-1, :]).mean()) < 1.2:
        return 0.0

    # Combine RGB + horizontal gradient to resist shimmer/flicker and lock onto ink/leaf edges
    ga = np.zeros_like(a)
    gb = np.zeros_like(b)
    ga[:, 1:, :] = (a[:, 1:, :] - a[:, :-1, :]) * 1.5
    gb[:, 1:, :] = (b[:, 1:, :] - b[:, :-1, :]) * 1.5
    fa = np.concatenate([a * 0.6, ga * 0.4], axis=2)[cy0:cy1, cx0:cx1]
    fb = np.concatenate([b * 0.6, gb * 0.4], axis=2)[cy0:cy1, cx0:cx1]

    bh, bw = fa.shape[:2]
    n_bands = min(4, max(1, bh // 8))
    band_edges = np.linspace(0, bh, n_bands + 1, dtype=int)
    shifts = list(range(-max_s, max_s + 1))
    zero_idx = max_s
    band_dxs: list[float] = []

    for bi in range(n_bands):
        r0, r1 = int(band_edges[bi]), int(band_edges[bi + 1])
        if r1 - r0 < 4:
            continue
        pa = fa[r0:r1]
        pb = fb[r0:r1]
        if float(np.abs( patch_a[r0:r1, 1:, :] - patch_a[r0:r1, :-1, :] ).mean()) < 1.0:
            continue
        costs = np.empty(len(shifts), dtype=np.float64)
        for si, s in enumerate(shifts):
            if s < 0:
                k = -s
                costs[si] = float(np.abs(pa[:, k:, :] - pb[:, : bw - k, :]).mean())
            elif s > 0:
                costs[si] = float(np.abs(pa[:, : bw - s, :] - pb[:, s:, :]).mean())
            else:
                costs[si] = float(np.abs(pa - pb).mean())

        best_idx = int(np.argmin(costs))
        sub = 0.0
        interp_gain = float(costs[zero_idx] - costs[best_idx])
        if 0 < best_idx < len(shifts) - 1:
            c_m, c_0, c_p = costs[best_idx - 1], costs[best_idx], costs[best_idx + 1]
            denom = c_m - 2.0 * c_0 + c_p
            if denom > 1e-6:
                sub = float(np.clip(0.5 * (c_m - c_p) / denom, -0.5, 0.5))
                interp_gain += 0.5 * abs(c_m - c_p) * abs(sub)
        dx_px = (shifts[best_idx] + sub) * float(scale)
        if interp_gain < 0.05 or abs(dx_px) < 0.10:
            band_dxs.append(0.0)
        else:
            band_dxs.append(dx_px)

    if not band_dxs:
        return 0.0
    return float(np.median(band_dxs))


def _summarize_step_dx(step_dx: np.ndarray, num_windows: int = 8) -> dict:
    if len(step_dx) == 0:
        return {
            "dx_curve": [],
            "net_dx": 0.0,
            "dominant_sign": -1,
            "reversal_windows": 0,
            "stall_windows": 0,
            "speed_cv": 0.0,
        }
    w_count = min(int(num_windows), max(1, len(step_dx)))
    chunks = np.array_split(step_dx, w_count)
    dx_curve = [round(float(ch.sum()), 2) for ch in chunks]
    net_dx = round(float(step_dx.sum()), 2)
    dom_sign = -1 if net_dx <= 0.0 else 1
    reversal_windows = int(sum(1 for w in dx_curve if w * dom_sign < -2.5))
    stall_windows = int(sum(1 for w in dx_curve if abs(w) < 1.5))
    mean_abs = max(abs(float(np.mean(dx_curve))), 1e-6)
    speed_cv = round(float(np.std(dx_curve) / mean_abs), 3)
    return {
        "dx_curve": dx_curve,
        "net_dx": net_dx,
        "dominant_sign": int(dom_sign),
        "reversal_windows": reversal_windows,
        "stall_windows": stall_windows,
        "speed_cv": speed_cv,
    }


def compute_motion_profile(frames_seg: np.ndarray, num_windows: int = 8, max_shift: int = 16) -> dict:
    n = len(frames_seg)
    if n < 2:
        return _summarize_step_dx(np.zeros(0, dtype=np.float64), num_windows=num_windows)
    step_dx = np.array(
        [_estimate_horizontal_flow_step(frames_seg[i], frames_seg[i + 1], max_shift=max_shift) for i in range(n - 1)],
        dtype=np.float64,
    )
    return _summarize_step_dx(step_dx, num_windows=num_windows)


def _enforce_strictly_increasing_indices(raw_indices: list[int], max_idx: int) -> list[int]:
    count = len(raw_indices)
    if count == 0 or max_idx + 1 < count:
        return raw_indices
    out = [int(np.clip(k, 0, max_idx)) for k in raw_indices]
    for i in range(1, count):
        if out[i] <= out[i - 1]:
            out[i] = out[i - 1] + 1
    out[-1] = min(out[-1], max_idx)
    for i in range(count - 2, -1, -1):
        if out[i] >= out[i + 1]:
            out[i] = out[i + 1] - 1
    return out


def _compute_segment_sharpness(frames_seg: np.ndarray) -> np.ndarray:
    """Measure per-frame interior foreground edge sharpness (mean horizontal luma gradient)."""
    vals = np.zeros(len(frames_seg), dtype=np.float64)
    for i, f in enumerate(frames_seg):
        fg = (255 - f[:, :, :3].min(axis=2)) > 45
        m = fg[:, 1:] & fg[:, :-1]
        if not np.any(m):
            continue
        luma = f[:, :, :3].astype(np.float32).mean(axis=2)
        gx = np.abs(luma[:, 1:] - luma[:, :-1])
        vals[i] = float(gx[m].mean())
    return vals


def _snap_indices_away_from_blur(indices: list[int], sharpness: np.ndarray, max_idx: int) -> list[int]:
    """Locally nudge interior sampled indices by at most +-1 frame off single-frame blur dips."""
    count = len(indices)
    if count <= 2 or len(sharpness) <= max_idx:
        return indices
    med_sh = float(np.median(sharpness[: max_idx + 1]))
    if med_sh < 1.0:
        return indices
    out = list(indices)
    blur_thresh = 0.82 * med_sh
    for j in range(1, count - 1):
        cur = out[j]
        if sharpness[cur] >= blur_thresh:
            continue
        lo = max(out[j - 1] + 1, cur - 1)
        hi = min(out[j + 1] - 1, max_idx, cur + 1)
        if lo > hi:
            continue
        best_k = cur
        best_score = float(sharpness[cur])
        for cand in range(lo, hi + 1):
            sc = float(sharpness[cand]) - 0.15 * abs(cand - cur)
            if sc > best_score + 0.4:
                best_score = sc
                best_k = cand
        out[j] = best_k
    return out


def _cap_interior_index_gaps(indices: list[int], w_ang: np.ndarray, max_gap_mult: float = 1.22) -> list[int]:
    """Smooth isolated multi-frame interior gaps inside the active rotation span without pulling dead zones."""
    if len(indices) < 4 or len(w_ang) == 0:
        return indices
    pos = w_ang[w_ang > 0.05]
    if len(pos) == 0:
        return indices
    active_steps = np.where(w_ang >= 0.25 * float(np.median(pos)))[0]
    if len(active_steps) < 3:
        return indices
    first_spin = int(active_steps[0])
    last_spin = int(active_steps[-1]) + 1
    in_span = [j for j, idx in enumerate(indices) if first_spin <= idx <= last_spin]
    if len(in_span) < 3:
        return indices
    j0, j1 = in_span[0], in_span[-1]
    avg_step = float(indices[j1] - indices[j0]) / float(max(j1 - j0, 1))
    max_gap = max(2, int(math.floor(max_gap_mult * avg_step)))
    out = list(indices)
    for _ in range(16):
        changed = False
        for j in range(j0, j1):
            if out[j + 1] - out[j] > max_gap:
                if j > j0 and (out[j] + 1) < out[j + 1] and (out[j] + 1) - out[j - 1] <= max_gap:
                    out[j] += 1
                    changed = True
                if (
                    out[j + 1] - out[j] > max_gap
                    and (j + 1) < j1
                    and (out[j + 1] - 1) > out[j]
                    and out[j + 2] - (out[j + 1] - 1) <= max_gap
                ):
                    out[j + 1] -= 1
                    changed = True
        if not changed:
            break
    return out


def _sample_segment_indices(
    frames_seg: np.ndarray, count: int, sampling: str, is_closure: bool = False
) -> tuple[list[int], dict]:
    n = len(frames_seg)
    if n < 2:
        raise RuntimeError(f"Expected >= 2 frames in segment, got {n}")
    frames_f = frames_seg.astype(np.float32)
    diffs = np.array([float(np.abs(frames_f[i + 1] - frames_f[i]).mean()) for i in range(n - 1)], dtype=np.float64)
    median_raw_diff = float(np.median(diffs))
    max_raw_diff = float(np.max(diffs))
    cut_spike_ratio = round(max_raw_diff / max(median_raw_diff, 1e-6), 2)

    step_dx = np.array(
        [_estimate_horizontal_flow_step(frames_seg[i], frames_seg[i + 1], max_shift=16) for i in range(n - 1)],
        dtype=np.float64,
    )
    sharpness = _compute_segment_sharpness(frames_seg)
    med_sh = float(np.median(sharpness)) if len(sharpness) else 0.0
    blur_frames = int(np.sum(sharpness < 0.78 * med_sh)) if med_sh >= 1.0 else 0
    motion_profile = _summarize_step_dx(step_dx, num_windows=8)
    sampling_metric = "linear"

    if sampling == "arclength" and n > count:
        dom_sign = -1.0 if float(step_dx.sum()) <= 0.0 else 1.0
        w_ang = np.maximum(step_dx * dom_sign, 0.0)
        if len(w_ang) >= 3:
            w_ang = ndimage.convolve1d(w_ang, np.array([0.25, 0.5, 0.25], dtype=np.float64), mode="nearest")
        if is_closure and float(w_ang.sum()) >= 8.0:
            w_flow_norm = w_ang / max(float(w_ang.sum()), 1e-6)
            w_diff_act = np.maximum(diffs - 1.0, 0.0)
            w_diff_norm = w_diff_act / max(float(w_diff_act.sum()), 1e-6)
            w_use = 0.55 * w_flow_norm + 0.45 * w_diff_norm
            sampling_metric = "hybrid_closure_flow_l1"
        elif float(w_ang.sum()) >= 8.0:
            pos = w_ang[w_ang > 0.05]
            floor_w = 0.06 * float(np.median(pos)) if len(pos) else 0.05
            w_use = np.maximum(w_ang, max(floor_w, 1e-4))
            sampling_metric = "optical_flow_dx"
        else:
            w_use = np.maximum(diffs, 0.25 * max(median_raw_diff, 1e-6))
            sampling_metric = "l1_diff_fallback"
        cum = np.concatenate([[0.0], np.cumsum(w_use)])
        targets = np.linspace(0.0, cum[-1], count, endpoint=False)
        raw_idx = [int(np.clip(np.searchsorted(cum, t, side="left"), 0, n - 2)) for t in targets]
        indices = _enforce_strictly_increasing_indices(raw_idx, n - 2)
        indices = _snap_indices_away_from_blur(indices, sharpness, n - 2)
        if sampling_metric == "optical_flow_dx":
            indices = _cap_interior_index_gaps(indices, w_ang, max_gap_mult=1.22)
        elif sampling_metric == "hybrid_closure_flow_l1":
            indices = _cap_interior_index_gaps(indices, w_use * 100.0, max_gap_mult=1.22)
    else:
        indices = np.linspace(0, max(0, n - 2), count, dtype=int).tolist()

    return indices, {
        "segment_frames": int(n),
        "median_raw_diff": round(median_raw_diff, 3),
        "max_raw_diff": round(max_raw_diff, 3),
        "cut_spike_ratio": cut_spike_ratio,
        "sharpness_median": round(med_sh, 2),
        "blur_frames": blur_frames,
        "sampling_metric": sampling_metric,
        "motion_profile": motion_profile,
    }


def _infer_path_prefix(out_dir: Path, explicit_prefix: str | None) -> str:
    if explicit_prefix:
        return explicit_prefix.strip("/")
    src_root = (REPO_ROOT / "src").resolve()
    try:
        return out_dir.resolve().relative_to(src_root).as_posix()
    except ValueError:
        return "assets/turntable_lab/plant_0000_video36"


def _mask_16x9_corner_watermark(frame_rgb: np.ndarray) -> np.ndarray:
    """Whiten extreme bottom-right corner badge on landscape frames (e.g. Google Flow watermark)."""
    arr = np.array(frame_rgb, copy=True)
    h, w = arr.shape[:2]
    if w >= int(h * 1.35):
        y0 = int(round(h * 0.87))
        x0 = int(round(w * 0.85))
        arr[y0:, x0:, :3] = 255
    return arr


_XYZ_M = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ],
    dtype=np.float64,
)
_XYZ_M_INV = np.array(
    [
        [3.2404542, -1.5371385, -0.4985314],
        [-0.9692660, 1.8760108, 0.0415560],
        [0.0556434, -0.2040259, 1.0572252],
    ],
    dtype=np.float64,
)
_XYZ_D65_WHITE = np.array([0.95047, 1.00000, 1.08883], dtype=np.float64)


def _rgb_to_cie_lab(rgb_u8: np.ndarray) -> np.ndarray:
    """Convert `(N, 3)` sRGB values in [0, 255] to CIE L*a*b* (D65)."""
    srgb = np.clip(np.asarray(rgb_u8, dtype=np.float64) / 255.0, 0.0, 1.0)
    lin = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    xyz = (lin @ _XYZ_M.T) / _XYZ_D65_WHITE
    delta = 6.0 / 29.0
    f = np.where(xyz > delta**3, np.cbrt(xyz), xyz / (3.0 * delta**2) + 4.0 / 29.0)
    L = 116.0 * f[..., 1] - 16.0
    a = 500.0 * (f[..., 0] - f[..., 1])
    b = 200.0 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], axis=-1)


def _cie_lab_to_rgb(lab: np.ndarray) -> np.ndarray:
    """Convert `(N, 3)` CIE L*a*b* (D65) back to clipped uint8 sRGB."""
    lab_arr = np.asarray(lab, dtype=np.float64)
    fy = (lab_arr[..., 0] + 16.0) / 116.0
    fx = fy + lab_arr[..., 1] / 500.0
    fz = fy - lab_arr[..., 2] / 200.0
    delta = 6.0 / 29.0
    f = np.stack([fx, fy, fz], axis=-1)
    xyz_n = np.where(f > delta, f**3, 3.0 * (delta**2) * (f - 4.0 / 29.0))
    xyz = xyz_n * _XYZ_D65_WHITE
    lin = np.clip(xyz @ _XYZ_M_INV.T, 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * (lin ** (1.0 / 2.4)) - 0.055)
    return np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)


def extract_foliage_pigment_mask(rgb_u8: np.ndarray, alpha_u8: np.ndarray | None = None) -> np.ndarray:
    """Identify pigmented foliage/petal foreground pixels while excluding bark, ink outlines, and white petals."""
    rgb = np.asarray(rgb_u8, dtype=np.uint8)
    rmax = rgb[:, :, 0:3].max(axis=2).astype(np.int16)
    rmin = rgb[:, :, 0:3].min(axis=2).astype(np.int16)
    chroma = rmax - rmin
    fg = (alpha_u8 >= 200) if alpha_u8 is not None else ((255 - rmin) > 45)
    not_bark = rmax >= 95
    not_white_petal = ~((rmin >= 225) & (chroma <= 24))
    return fg & not_bark & not_white_petal & (chroma >= 14)


def compute_foliage_lab_stats(
    rgb_u8: np.ndarray, alpha_u8: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray] | None:
    """Compute `(mean_lab, std_lab)` over foliage pixels; returns None if too few pigmented pixels."""
    mask = extract_foliage_pigment_mask(rgb_u8, alpha_u8)
    if int(mask.sum()) < 64:
        return None
    lab = _rgb_to_cie_lab(rgb_u8[:, :, :3][mask])
    return lab.mean(axis=0), np.maximum(lab.std(axis=0), 1.0)


def harmonize_foliage_rgba_to_stats(
    rgba: np.ndarray,
    ref_stats: tuple[np.ndarray, np.ndarray] | None,
    l_blend: float = 0.45,
    ab_blend: float = 0.85,
) -> np.ndarray:
    """Align foliage CIE L*a*b* mean/std toward reference stats while leaving alpha, bark, and white intact."""
    if ref_stats is None:
        return rgba
    rgb = rgba[:, :, :3]
    alpha = rgba[:, :, 3] if rgba.shape[2] >= 4 else None
    mask = extract_foliage_pigment_mask(rgb, alpha)
    if int(mask.sum()) < 64:
        return rgba
    mu_ref, sd_ref = ref_stats
    lab = _rgb_to_cie_lab(rgb[mask])
    mu = lab.mean(axis=0)
    sd = np.maximum(lab.std(axis=0), 1.0)

    matched = lab.copy()
    l_gain = float(np.clip(sd_ref[0] / sd[0], 0.80, 1.25))
    t_l = (lab[:, 0] - mu[0]) * l_gain + mu_ref[0]
    matched[:, 0] = (1.0 - l_blend) * lab[:, 0] + l_blend * t_l
    for ch in (1, 2):
        ab_gain = float(np.clip(sd_ref[ch] / sd[ch], 0.75, 1.35))
        t_ch = (lab[:, ch] - mu[ch]) * ab_gain + mu_ref[ch]
        matched[:, ch] = (1.0 - ab_blend) * lab[:, ch] + ab_blend * t_ch

    out = rgba.copy()
    out[:, :, :3][mask] = _cie_lab_to_rgb(matched)
    return out


def _resolve_cell_anchor_y(
    cell_size: int,
    max_above_raw: float,
    max_below_raw: float,
    const_crown_h: float,
    target_crown_h: float,
) -> tuple[int, int, int]:
    """Compute bottom-aligned root Y anchor and margins, lifting whenever below-root extent exceeds bottom headroom."""
    scale_unit = float(cell_size) / 220.0
    edge_pad = max(4, int(round(4.0 * scale_unit)))
    bottom_margin = max(8, int(round(8.0 * scale_unit)))
    default_anchor_y = cell_size - bottom_margin
    default_below_cap = float(bottom_margin - edge_pad)
    des_s = target_crown_h / max(const_crown_h, 24.0)
    est_below_px = max_below_raw * des_s
    if est_below_px <= default_below_cap:
        return default_anchor_y, edge_pad, bottom_margin

    est_above_px = max_above_raw * des_s
    avail_h = float(cell_size - 2 * edge_pad)
    if est_above_px + est_below_px <= avail_h:
        needed_below_px = int(math.ceil(est_below_px)) + edge_pad
    else:
        below_ratio = max_below_raw / max(max_above_raw + max_below_raw, 1.0)
        needed_below_px = int(math.ceil(below_ratio * avail_h)) + edge_pad
    cell_anchor_y = int(
        np.clip(cell_size - max(bottom_margin, needed_below_px), int(cell_size * 0.76), default_anchor_y)
    )
    return cell_anchor_y, edge_pad, bottom_margin


def build_video_atlas(
    input_mp4: Path,
    out_dir: Path,
    reverse_spin: bool = False,
    frame_count: int = 36,
    cell_size: int = 440,
    target_crown_h: float = 376.0,
    sampling: str = "arclength",
    stitch_second_half: Path | None = None,
    second_half_start: int = 48,
    second_half_end: int = -1,
    reverse_first_half: bool = False,
    reverse_second_half: bool = False,
    stitch_segments: list[Path] | None = None,
    segment_frame_counts: list[int] | None = None,
    path_prefix: str | None = None,
    key_mode: str = "pockets",
    plant_id: str = "plant_0000",
    display_name: str = "孔雀竹芋",
    label_ascii: str = "Calathea",
    plant_type: str = "groundcover",
    root_width: float = 22.0,
    lab_height: float = 150.0,
    mask_corner_watermark: bool = True,
    published: bool = True,
    harmonize_openloop: bool = False,
) -> dict:
    import imageio.v3 as iio

    selected_frames: list[np.ndarray] = []
    if stitch_segments is not None and len(stitch_segments) >= 2:
        k_seg = len(stitch_segments)
        if segment_frame_counts is not None and len(segment_frame_counts) == k_seg and sum(segment_frame_counts) == frame_count:
            seg_counts = [int(c) for c in segment_frame_counts]
        else:
            base_c, rem_c = divmod(frame_count, k_seg)
            seg_counts = [base_c + (1 if idx < rem_c else 0) for idx in range(k_seg)]

        all_indices: list[int] = []
        seg_stats_list: list[dict] = []
        seam_boundaries: list[int] = []
        total_raw_frames = 0

        for seg_idx, seg_path in enumerate(stitch_segments):
            seg_frames = iio.imread(str(seg_path), plugin="FFMPEG")
            n_seg = len(seg_frames)
            if n_seg < 8:
                raise RuntimeError(f"Expected >= 8 frames in segment {seg_path}, got {n_seg}")
            idx_seg, st_seg = _sample_segment_indices(
                seg_frames,
                seg_counts[seg_idx],
                sampling,
                is_closure=bool(harmonize_openloop and seg_idx == k_seg - 1),
            )
            if seg_idx > 0:
                seam_boundaries.append(len(selected_frames))
            selected_frames.extend(seg_frames[k] for k in idx_seg)
            all_indices.extend(int(total_raw_frames + k) for k in idx_seg)
            st_seg["segment_path"] = str(seg_path)
            st_seg["sampled_count"] = len(idx_seg)
            seg_stats_list.append(st_seg)
            total_raw_frames += n_seg

        if reverse_spin and len(selected_frames) >= 2:
            selected_frames = [selected_frames[0]] + list(reversed(selected_frames[1:]))
            all_indices = [all_indices[0]] + list(reversed(all_indices[1:]))
            seam_boundaries = [frame_count - b for b in reversed(seam_boundaries) if 0 < frame_count - b < frame_count]

        indices = all_indices
        median_raw_diff = round(float(np.mean([s["median_raw_diff"] for s in seg_stats_list])), 3)
        max_raw_diff = round(float(max(s["max_raw_diff"] for s in seg_stats_list)), 3)
        cut_spike_ratio = round(float(max(s["cut_spike_ratio"] for s in seg_stats_list)), 2)
        n_frames = int(total_raw_frames)
        seam_diffs = [
            round(float(np.abs(selected_frames[b].astype(np.float32) - selected_frames[b - 1].astype(np.float32)).mean()), 3)
            for b in seam_boundaries
        ]
        extra_meta = {
            "stitched": True,
            "stitch_mode": f"{k_seg}_segments",
            "segment_stats": seg_stats_list,
            "seam_diffs": seam_diffs,
            "loop_seam_diff": round(float(np.abs(selected_frames[0].astype(np.float32) - selected_frames[-1].astype(np.float32)).mean()), 3),
        }
    elif stitch_second_half is not None:
        frames1 = iio.imread(str(input_mp4), plugin="FFMPEG")
        n1 = len(frames1)
        if n1 < 8:
            raise RuntimeError(f"Expected >= 8 frames in {input_mp4}, got {n1}")
        frames2_all = iio.imread(str(stitch_second_half), plugin="FFMPEG")
        end2 = len(frames2_all) if second_half_end < 0 else min(len(frames2_all), second_half_end)
        seg2 = frames2_all[max(0, second_half_start) : end2]
        if len(seg2) < 8:
            raise RuntimeError(f"Expected >= 8 frames in second half segment [{second_half_start}:{end2}], got {len(seg2)}")

        seg1 = frames1[::-1] if reverse_first_half else frames1
        seg2_ord = seg2[::-1] if reverse_second_half else seg2

        half1 = frame_count // 2
        half2 = frame_count - half1
        idx1, stats1 = _sample_segment_indices(seg1, half1, sampling)
        idx2, stats2 = _sample_segment_indices(seg2_ord, half2, sampling)

        selected_frames = [seg1[k] for k in idx1] + [seg2_ord[k] for k in idx2]
        indices = idx1 + [int(k + max(0, second_half_start)) for k in idx2]
        median_raw_diff = round((stats1["median_raw_diff"] + stats2["median_raw_diff"]) * 0.5, 3)
        max_raw_diff = round(max(stats1["max_raw_diff"], stats2["max_raw_diff"]), 3)
        cut_spike_ratio = round(max(stats1["cut_spike_ratio"], stats2["cut_spike_ratio"]), 2)
        n_frames = int(n1 + len(seg2))
        extra_meta = {
            "stitched": True,
            "first_half_stats": stats1,
            "second_half_stats": stats2,
            "stitch_seam_diff": round(float(np.abs(selected_frames[half1].astype(np.float32) - selected_frames[half1 - 1].astype(np.float32)).mean()), 3),
            "loop_seam_diff": round(float(np.abs(selected_frames[0].astype(np.float32) - selected_frames[-1].astype(np.float32)).mean()), 3),
        }
    else:
        frames1 = iio.imread(str(input_mp4), plugin="FFMPEG")
        n1 = len(frames1)
        if n1 < 8:
            raise RuntimeError(f"Expected >= 8 frames in {input_mp4}, got {n1}")
        n_frames = n1
        indices, stats = _sample_segment_indices(frames1, frame_count, sampling)
        if reverse_spin:
            indices = [indices[0]] + list(reversed(indices[1:]))
        selected_frames = [frames1[k] for k in indices]
        median_raw_diff = stats["median_raw_diff"]
        max_raw_diff = stats["max_raw_diff"]
        cut_spike_ratio = stats["cut_spike_ratio"]
        extra_meta = {
            "stitched": False,
            "loop_seam_diff": round(float(np.abs(selected_frames[0].astype(np.float32) - selected_frames[-1].astype(np.float32)).mean()), 3),
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    processed_rgba: list[np.ndarray] = []
    raw_metrics: list[dict] = []

    for frame_rgb in selected_frames:
        clean_rgb = _mask_16x9_corner_watermark(frame_rgb) if mask_corner_watermark else frame_rgb
        rgba = key_white_background_rgba(clean_rgb, key_mode=key_mode)
        processed_rgba.append(rgba)
        raw_metrics.append(detect_turntable_frame_root(rgba, plant_type=plant_type))

    if harmonize_openloop and len(processed_rgba) >= 2:
        ref_lab_stats = compute_foliage_lab_stats(processed_rgba[0][:, :, :3], processed_rgba[0][:, :, 3])
        if ref_lab_stats is not None:
            for i in range(1, frame_count):
                processed_rgba[i] = harmonize_foliage_rgba_to_stats(
                    processed_rgba[i], ref_lab_stats, l_blend=0.40, ab_blend=0.80
                )

    raw_rxs = [m["rx"] for m in raw_metrics]
    raw_rys = [m["ry"] for m in raw_metrics]
    raw_tops = [m["top_y"] for m in raw_metrics]
    raw_confs = [m["conf"] for m in raw_metrics]

    fit_rx, coef_rx = _fit_periodic_huber(raw_rxs, raw_confs, harmonics=1)
    fit_ry, coef_ry = _fit_periodic_huber(raw_rys, raw_confs, harmonics=0)
    init_rx_err = float(np.median(np.abs(np.asarray(raw_rxs, dtype=np.float64) - fit_rx)))
    init_ry_err = float(np.median(np.abs(np.asarray(raw_rys, dtype=np.float64) - fit_ry)))

    if init_rx_err > 8.0 or init_ry_err > 18.0:
        basal_pts = [_detect_basal_core_root(rgba) for rgba in processed_rgba]
        raw_rxs = [pt[0] for pt in basal_pts]
        raw_rys = [pt[1] for pt in basal_pts]
        raw_confs = [1.0] * frame_count
        for m, pt in zip(raw_metrics, basal_pts):
            m["rx"], m["ry"], m["mode"] = pt[0], pt[1], "basal_core"
        fit_rx, coef_rx = _fit_periodic_huber(raw_rxs, raw_confs, harmonics=0)
        fit_ry, coef_ry = _fit_periodic_huber(raw_rys, raw_confs, harmonics=0)

    raw_crown_hs = [max(24.0, float(fit_ry[i] - raw_tops[i])) for i in range(frame_count)]
    const_crown_h = float(np.median(raw_crown_hs))

    smoothed = []
    for i in range(frame_count):
        smoothed.append(
            {
                "rx": float(fit_rx[i]),
                "ry": float(fit_ry[i]),
                "crown_h": const_crown_h,
                "fg_w": raw_metrics[i]["fg_w"],
            }
        )

    hframes, vframes = 6, 6
    atlas_w = hframes * cell_size
    atlas_h = vframes * cell_size
    atlas_img = Image.new("RGBA", (atlas_w, atlas_h), (0, 0, 0, 0))

    contact_sheet = Image.new("RGB", (atlas_w, atlas_h), (111, 102, 75))
    cs_draw = ImageDraw.Draw(contact_sheet)

    bboxes: list[tuple[int, int, int, int] | None] = []
    for i in range(frame_count):
        alpha = processed_rgba[i][:, :, 3]
        ys, xs = np.where(alpha > 8)
        if len(xs) == 0:
            bboxes.append(None)
        else:
            bboxes.append((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))

    max_below_raw = max(
        (max(0.0, float(bbox[3]) - smoothed[i]["ry"]) for i, bbox in enumerate(bboxes) if bbox is not None),
        default=0.0,
    )
    max_above_raw = max(
        (max(24.0, smoothed[i]["ry"] - float(bbox[1])) for i, bbox in enumerate(bboxes) if bbox is not None),
        default=const_crown_h,
    )
    scale_unit = float(cell_size) / 220.0
    cell_anchor_x = cell_size // 2
    cell_anchor_y, edge_pad, _bottom_margin = _resolve_cell_anchor_y(
        cell_size=cell_size,
        max_above_raw=max_above_raw,
        max_below_raw=max_below_raw,
        const_crown_h=const_crown_h,
        target_crown_h=target_crown_h,
    )

    sx_factors = [1.0] * frame_count
    if harmonize_openloop and bboxes and bboxes[0] is not None:
        ref_aspect = float(bboxes[0][2] - bboxes[0][0]) / max(smoothed[0]["crown_h"], 24.0)
        if ref_aspect >= 0.65:
            for i in range(1, frame_count):
                bbox = bboxes[i]
                if bbox is None:
                    continue
                cur_w = float(bbox[2] - bbox[0])
                cur_aspect = cur_w / max(smoothed[i]["crown_h"], 24.0)
                if 0.72 * ref_aspect <= cur_aspect <= 1.25 * ref_aspect and abs(cur_aspect - ref_aspect) > 0.012 * ref_aspect:
                    sx_factors[i] = float(
                        np.clip(1.0 + 0.80 * ((ref_aspect / max(cur_aspect, 1e-4)) - 1.0), 0.88, 1.12)
                    )

    shrink = 1.0
    for i in range(frame_count):
        bbox = bboxes[i]
        if bbox is None:
            continue
        fx0, fy0, fx1, fy1 = bbox
        sm = smoothed[i]
        des_s = target_crown_h / max(sm["crown_h"], 24.0)
        des_sx = des_s * sx_factors[i]
        left_allow = float(cell_anchor_x - edge_pad) / max(sm["rx"] - float(fx0), 12.0)
        right_allow = float(cell_size - edge_pad - cell_anchor_x) / max(float(fx1) - sm["rx"], 12.0)
        top_allow = float(cell_anchor_y - edge_pad) / max(sm["ry"] - float(fy0), 12.0)
        shrink = min(shrink, left_allow / des_sx, right_allow / des_sx, top_allow / des_s)
        if float(fy1) > sm["ry"]:
            bottom_allow = float(cell_size - edge_pad - cell_anchor_y) / max(float(fy1) - sm["ry"], 1.0)
            shrink = min(shrink, bottom_allow / des_s)

    effective_crown_h = round(max(48.0 * scale_unit, target_crown_h * max(shrink, 0.25)), 2)

    mode_counts: dict[str, int] = {}
    for m in raw_metrics:
        md = str(m["mode"])
        mode_counts[md] = mode_counts.get(md, 0) + 1
    rx_errs = np.abs(np.asarray(raw_rxs, dtype=np.float64) - fit_rx)
    ry_errs = np.abs(np.asarray(raw_rys, dtype=np.float64) - fit_ry)
    pivot_tracking = {
        "modes": mode_counts,
        "rx_amp_px": round(float(math.hypot(coef_rx[1], coef_rx[2])), 2) if len(coef_rx) >= 3 else 0.0,
        "rx_med_err_px": round(float(np.median(rx_errs)), 2),
        "ry_med_err_px": round(float(np.median(ry_errs)), 2),
        "max_below_root_px": round(float(max_below_raw), 2),
        "const_raw_crown_h": round(float(const_crown_h), 2),
    }

    rendered_cells: list[Image.Image | None] = [None] * frame_count
    for i in range(frame_count):
        bbox = bboxes[i]
        if bbox is None:
            continue
        rgba = processed_rgba[i]
        sm = smoothed[i]
        x0, y0, x1, y1 = bbox
        crop_pil = Image.fromarray(rgba[y0:y1, x0:x1], mode="RGBA")
        local_rx = sm["rx"] - float(x0)
        local_ry = sm["ry"] - float(y0)

        scale = effective_crown_h / max(sm["crown_h"], 24.0)
        scale_x = scale * sx_factors[i]
        nw = max(1, int(round(crop_pil.width * scale_x)))
        nh = max(1, int(round(crop_pil.height * scale)))
        resized = crop_pil.resize((nw, nh), Image.Resampling.LANCZOS)

        px_in_cell = int(round(cell_anchor_x - local_rx * scale_x))
        py_in_cell = int(round(cell_anchor_y - local_ry * scale))

        # Clamp strictly inside own cell to guarantee zero bleed into neighbor frames
        src_x0 = max(0, -px_in_cell)
        src_y0 = max(0, -py_in_cell)
        src_x1 = min(nw, cell_size - px_in_cell)
        src_y1 = min(nh, cell_size - py_in_cell)
        if src_x1 > src_x0 and src_y1 > src_y0:
            clipped = resized.crop((src_x0, src_y0, src_x1, src_y1))
            dst_x = max(0, px_in_cell)
            dst_y = max(0, py_in_cell)
            cell_im = Image.new("RGBA", (cell_size, cell_size), (0, 0, 0, 0))
            cell_im.paste(clipped, (dst_x, dst_y))
            rendered_cells[i] = cell_im

    # In openloop mode, bidirectional closure clips reconcile forward->backward topology inside the
    # closure segment rather than at the final frame. Align the minimum-IoU closure transition to the
    # 35->0 wrap boundary so pre-F00 lead-in frames precede F00 and 0..35 has no mid-strip seam.
    phase_shift_frames = 0
    seg_stats_meta = extra_meta.get("segment_stats")
    if harmonize_openloop and isinstance(seg_stats_meta, list) and len(seg_stats_meta) >= 2 and frame_count >= 6:
        k_close = int(seg_stats_meta[-1].get("sampled_count", 0))
        if 2 <= k_close < frame_count and all(c is not None for c in rendered_cells):
            cell_masks = [np.asarray(c)[:, :, 3] > 20 for c in rendered_cells]

            def _step_iou(idx_a: int) -> float:
                ma = cell_masks[idx_a]
                mb = cell_masks[(idx_a + 1) % frame_count]
                union = int((ma | mb).sum())
                return float(int((ma & mb).sum())) / float(max(union, 1))

            cand_steps = range(max(1, frame_count - k_close), frame_count)
            seam_step = min(cand_steps, key=_step_iou)
            if seam_step < frame_count - 1 and _step_iou(seam_step) < _step_iou(frame_count - 1):
                start_idx = seam_step + 1
                phase_shift_frames = frame_count - start_idx
                rendered_cells = rendered_cells[start_idx:] + rendered_cells[:start_idx]
                selected_frames = selected_frames[start_idx:] + selected_frames[:start_idx]
                indices = indices[start_idx:] + indices[:start_idx]
                extra_meta["loop_seam_diff"] = round(
                    float(np.abs(selected_frames[0].astype(np.float32) - selected_frames[-1].astype(np.float32)).mean()),
                    3,
                )
    extra_meta["phase_shift_frames"] = int(phase_shift_frames)
    extra_meta["front_0deg_frame"] = int(phase_shift_frames % max(frame_count, 1))

    for i, cell_im in enumerate(rendered_cells):
        if cell_im is None:
            continue
        row, col = divmod(i, hframes)
        cx0 = col * cell_size
        cy0 = row * cell_size
        atlas_img.paste(cell_im, (cx0, cy0))

        cs_draw.rectangle([cx0, cy0, cx0 + cell_size - 1, cy0 + cell_size - 1], outline=(95, 88, 66), width=1)
        cs_draw.line([cx0 + 10, cy0 + cell_anchor_y, cx0 + cell_size - 10, cy0 + cell_anchor_y], fill=(165, 185, 145), width=1)
        contact_sheet.paste(cell_im, (cx0, cy0), cell_im)
        cs_draw.ellipse(
            [cx0 + cell_anchor_x - 3, cy0 + cell_anchor_y - 3, cx0 + cell_anchor_x + 3, cy0 + cell_anchor_y + 3],
            fill=(235, 50, 50),
        )
        ang_deg = int(round(i * (360.0 / frame_count)))
        cs_draw.text((cx0 + 6, cy0 + 4), f"F{i:02d} {ang_deg:03d}d", fill=(245, 240, 220))

    atlas_path = out_dir / "atlas_36.webp"
    atlas_img.save(atlas_path, format="WEBP", quality=88, method=6, lossless=False)

    cs_path = out_dir / "video_36_contact_sheet.jpg"
    contact_sheet.save(cs_path, quality=92)

    selected_motion = compute_motion_profile(
        np.stack(selected_frames, axis=0),
        num_windows=min(12, max(4, len(selected_frames) - 1)),
        max_shift=24,
    )
    resolved_prefix = _infer_path_prefix(out_dir, path_prefix)
    metadata = {
        "generated_at": int(time.time()),
        "plant_id": plant_id,
        "label_ascii": label_ascii or plant_id,
        "display_name": display_name or label_ascii or plant_id,
        "plant_type": plant_type,
        "atlas_file": "atlas_36.webp",
        "path_prefix": resolved_prefix,
        "hframes": hframes,
        "vframes": vframes,
        "frame_count": frame_count,
        "cell_w": cell_size,
        "cell_h": cell_size,
        "atlas_w": atlas_w,
        "atlas_h": atlas_h,
        "root_anchor_px": [float(cell_anchor_x), float(cell_anchor_y)],
        "root_uv_y": round(float(cell_anchor_y) / float(cell_size), 4),
        "crown_h": float(effective_crown_h),
        "root_width": float(root_width),
        "default_lab_height_px": float(lab_height),
        "key_mode": key_mode,
        "reverse_spin": bool(reverse_spin),
        "harmonize_openloop": bool(harmonize_openloop),
        "sampling_mode": sampling,
        "median_raw_diff": round(median_raw_diff, 3),
        "max_raw_diff": round(max_raw_diff, 3),
        "cut_spike_ratio": cut_spike_ratio,
        "source_frames_total": int(n_frames),
        "sampled_indices": indices,
        "webp_bytes": int(atlas_path.stat().st_size),
        "published": bool(published),
        "pivot_tracking": pivot_tracking,
        "selected_motion_profile": selected_motion,
        **extra_meta,
    }
    meta_path = out_dir / "metadata.json"
    meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    return metadata


def main() -> int:
    parser = argparse.ArgumentParser(description="Slice 360-deg video into 6x6 RGBA WebP sprite atlas")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT_MP4)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--reverse", action="store_true", help="Reverse frame order if generated video spun CCW")
    parser.add_argument("--frame-count", type=int, default=36)
    parser.add_argument("--cell-size", type=int, default=440)
    parser.add_argument("--crown-h", type=float, default=None)
    parser.add_argument("--sampling", choices=["arclength", "linear"], default="arclength")
    parser.add_argument("--stitch-second-half", type=Path, default=None)
    parser.add_argument("--second-half-start", type=int, default=48)
    parser.add_argument("--second-half-end", type=int, default=-1)
    parser.add_argument("--reverse-first-half", action="store_true")
    parser.add_argument("--reverse-second-half", action="store_true")
    parser.add_argument("--stitch-segments", nargs="+", type=Path, default=None, help="Multiple sequential MP4 segments (e.g. 4 quarters)")
    parser.add_argument("--path-prefix", default=None)
    parser.add_argument("--key-mode", choices=["pockets", "strict_pockets", "border_only"], default="pockets")
    parser.add_argument("--plant-id", default="plant_0000")
    parser.add_argument("--display-name", default="孔雀竹芋")
    parser.add_argument("--label-ascii", default="Calathea")
    parser.add_argument("--plant-type", default="groundcover")
    parser.add_argument("--root-width", type=float, default=22.0)
    parser.add_argument("--lab-height", type=float, default=150.0)
    args = parser.parse_args()

    target_crown_h = args.crown_h if args.crown_h is not None else round(188.0 * (args.cell_size / 220.0), 2)
    build_video_atlas(
        input_mp4=args.input,
        out_dir=args.out_dir,
        reverse_spin=args.reverse,
        frame_count=args.frame_count,
        cell_size=args.cell_size,
        target_crown_h=target_crown_h,
        sampling=args.sampling,
        stitch_second_half=args.stitch_second_half,
        second_half_start=args.second_half_start,
        second_half_end=args.second_half_end,
        reverse_first_half=args.reverse_first_half,
        reverse_second_half=args.reverse_second_half,
        stitch_segments=args.stitch_segments,
        path_prefix=args.path_prefix,
        key_mode=args.key_mode,
        plant_id=args.plant_id,
        display_name=args.display_name,
        label_ascii=args.label_ascii,
        plant_type=args.plant_type,
        root_width=args.root_width,
        lab_height=args.lab_height,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
