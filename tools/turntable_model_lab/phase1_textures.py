#!/usr/bin/env python3
"""
Phase 1A Botanical Watercolor & Sepia-Ink Texture Synthesizer.

Generates 256x256 RGBA hand-drawn botanical watercolor textures (supersampled from 512x512)
with crisp dark sepia/ink outlines (#1d1914), delicate organic veins, and warm multi-tone
watercolor washes for the 6-archetype 3D procedural plant prototypes.

Outputs (in tools/turntable_model_lab/phase1_textures/):
  - leaf_ginkgo_fan.png
  - leaf_broad_bush.png
  - leaf_slender_lance.png
  - leaf_rosette_calathea.png
  - leaf_rosette_underside.png
  - leaf_clover_tuft.png
  - petal_blossom_pink.png
  - petal_blossom_gold.png
  - petal_blossom_violet.png
  - bark_watercolor.png
  - _preview_textures.png  (contact sheet for visual QA)
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Tuple

import numpy as np
from PIL import Image, ImageDraw

INK_RGB = np.array([29.0, 25.0, 20.0], dtype=np.float32)  # #1d1914 dark sepia ink
DEFAULT_OUT_DIR = Path("tools/turntable_model_lab/phase1_textures")


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0 + 1e-8), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _lerp(a: np.ndarray, b: np.ndarray, t: np.ndarray) -> np.ndarray:
    return a * (1.0 - t) + b * t


def _hex_rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)], dtype=np.float32)


def _safe_sin_pow(t: np.ndarray, exp: float) -> np.ndarray:
    """Safe non-negative sin(pi * t)^exp free of float32 NaN at t=1.0."""
    s = np.maximum(np.sin(np.clip(t, 0.0, 1.0) * np.float32(math.pi)), 0.0)
    return np.power(s, np.float32(exp))


def _periodic_value_noise(size: int, freq: int, rng: np.random.Generator) -> np.ndarray:
    """Smooth tileable 2D value noise in [0, 1] of shape (size, size)."""
    grid = rng.random((freq, freq), dtype=np.float32)
    coords = np.linspace(0.0, float(freq), size, endpoint=False, dtype=np.float32)
    ix = np.floor(coords).astype(np.int32)
    fx = coords - ix
    sx = fx * fx * (3.0 - 2.0 * fx)

    ix0 = ix % freq
    ix1 = (ix + 1) % freq

    v00 = grid[np.ix_(ix0, ix0)]
    v10 = grid[np.ix_(ix0, ix1)]
    v01 = grid[np.ix_(ix1, ix0)]
    v11 = grid[np.ix_(ix1, ix1)]

    top = v00 * (1.0 - sx[None, :]) + v10 * sx[None, :]
    bot = v01 * (1.0 - sx[None, :]) + v11 * sx[None, :]
    return top * (1.0 - sx[:, None]) + bot * sx[:, None]


def fbm_noise(size: int, seed: int, octaves: Tuple[int, ...] = (4, 8, 16, 32)) -> np.ndarray:
    """Multi-octave tileable watercolor granulation noise normalized to [0, 1]."""
    rng = np.random.default_rng(seed)
    acc = np.zeros((size, size), dtype=np.float32)
    weight = 1.0
    total_w = 0.0
    for freq in octaves:
        acc += weight * _periodic_value_noise(size, freq, rng)
        total_w += weight
        weight *= 0.55
    acc /= max(total_w, 1e-6)
    acc = (acc - acc.min()) / (acc.max() - acc.min() + 1e-6)
    return acc


def make_uv_grid(size: int) -> Tuple[np.ndarray, np.ndarray]:
    """Return (u, v) in [0, 1] matching Blender UV space (v=0 bottom, v=1 top)."""
    u = np.linspace(0.0, 1.0, size, dtype=np.float32)
    v = np.linspace(1.0, 0.0, size, dtype=np.float32)
    return np.meshgrid(u, v)


def dist_to_segment(
    px: np.ndarray,
    py: np.ndarray,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> Tuple[np.ndarray, np.ndarray]:
    """Distance from each pixel (px, py) to segment AB, and parameter t in [0, 1]."""
    abx = bx - ax
    aby = by - ay
    ab2 = abx * abx + aby * aby + 1e-12
    t = np.clip(((px - ax) * abx + (py - ay) * aby) / ab2, 0.0, 1.0)
    dx = px - (ax + t * abx)
    dy = py - (ay + t * aby)
    return np.sqrt(dx * dx + dy * dy), t


def finalize_rgba_from_sdf(
    rgb: np.ndarray,
    sdf: np.ndarray,
    ink_width: float = 0.0155,
    pool_width: float = 0.038,
    aa_width: float = 0.0045,
    out_size: int = 256,
) -> Image.Image:
    """
    Composite crisp #1d1914 sepia-ink border inside SDF <= 0, subtle watercolor edge
    pooling just inside the border, and ink color bleeding outside alpha to eliminate
    bilinear filter fringes under Cycles Alpha Clip.
    """
    # Subtle watercolor edge pigment pooling just inside the ink border
    pool_t = _smoothstep(-pool_width, -ink_width, sdf) * (
        1.0 - _smoothstep(-ink_width, -ink_width + 0.003, sdf)
    )
    rgb = rgb * (1.0 - 0.14 * pool_t[..., None])

    # Crisp dark sepia ink border sitting cleanly INSIDE alpha mask
    ink_mask = _smoothstep(-ink_width - aa_width, -ink_width + aa_width * 0.5, sdf)
    rgb = _lerp(rgb, INK_RGB[None, None, :], ink_mask[..., None])

    # Clean anti-aliased alpha mask (outside pixels retain INK_RGB -> zero white/grey halo!)
    alpha = 1.0 - _smoothstep(-aa_width, aa_width, sdf)

    rgba_hi = np.empty((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
    rgba_hi[..., :3] = np.clip(rgb, 0.0, 255.0).astype(np.uint8)
    rgba_hi[..., 3] = np.clip(alpha * 255.0, 0.0, 255.0).astype(np.uint8)

    img_hi = Image.fromarray(rgba_hi, mode="RGBA")
    if img_hi.width != out_size:
        r_im = img_hi.convert("RGB").resize((out_size, out_size), Image.Resampling.LANCZOS)
        a_im = img_hi.getchannel("A").resize((out_size, out_size), Image.Resampling.LANCZOS)
        out = r_im.convert("RGBA")
        out.putalpha(a_im)
        return out
    return img_hi


def _profile_sdf(dx: np.ndarray, v: np.ndarray, half_w: np.ndarray, v_bot: float, v_top: np.ndarray | float) -> np.ndarray:
    """True signed distance (negative inside, positive outside) for a symmetric blade profile."""
    d_x = np.abs(dx) - half_w
    d_y = np.maximum(v_bot - v, v - v_top)
    outside = np.sqrt(np.maximum(d_x, 0.0) ** 2 + np.maximum(d_y, 0.0) ** 2)
    inside = np.minimum(np.maximum(d_x, d_y), 0.0)
    return outside + inside


# ---------------------------------------------------------------------------
# 1. Ginkgo Fan Leaf (Bi-lobed golden-amber botanical watercolor, full margin)
# ---------------------------------------------------------------------------
def build_leaf_ginkgo_fan(hi: int = 512, out_size: int = 256) -> Image.Image:
    u, v = make_uv_grid(hi)
    n1 = fbm_noise(hi, seed=101, octaves=(4, 8, 16, 32))
    n2 = fbm_noise(hi, seed=102, octaves=(6, 12, 24))

    # Fan origin at top of petiole (0.50, 0.23) with full clear margin on all 4 sides
    cx, cy = 0.50, 0.23
    dx = u - cx
    dy = v - cy
    r = np.sqrt(dx * dx + dy * dy + 1e-10)
    ang = np.arctan2(dx, dy)  # 0 = straight up

    # Characteristic ginkgo fan wedge (~58 deg half-angle) so outer tips stay inside u in [0.07, 0.93]
    half_ang = 1.00 - 0.14 * np.exp(-r * 4.2)
    ang_abs = np.abs(ang)

    # Undulating outer margin + iconic bi-lobed central cleft
    scallop = (
        0.020 * np.cos(ang * 8.0 + 0.12)
        + 0.011 * np.sin(ang * 14.0 - 0.35)
        + 0.010 * (n1 - 0.5)
    )
    central_cleft = 0.175 * np.exp(-((ang / 0.115) ** 2))
    outer_r = 0.655 - 0.075 * (ang_abs / half_ang) ** 2.2 + scallop - central_cleft

    # Smoothly rounded shoulder intersection between outer arc and straight wedge sides
    d_outer = r - outer_r
    d_side = (ang_abs - half_ang) * np.maximum(r, 0.08)
    d_bot = -dy - 0.012
    # Soft max for rounded lateral corners
    k_corner = 0.032
    h_c = np.clip(0.5 + 0.5 * (d_outer - d_side) / k_corner, 0.0, 1.0)
    d_wedge = d_side * (1.0 - h_c) + d_outer * h_c + k_corner * h_c * (1.0 - h_c)
    d_fan = np.maximum(d_wedge, d_bot)

    # Slender organically curved petiole from (0.50, 0.03) to (0.50, 0.25)
    px_curve = 0.50 + 0.011 * np.sin((v - 0.03) * 14.0)
    d_pet_x = np.abs(u - px_curve) - (0.016 + 0.011 * _smoothstep(0.15, 0.25, v))
    d_pet_y = np.maximum(0.03 - v, v - 0.26)
    d_pet = np.maximum(d_pet_x, d_pet_y)

    # Smooth union of fan blade and petiole
    k = 0.024
    h_u = np.clip(0.5 + 0.5 * (d_pet - d_fan) / k, 0.0, 1.0)
    sdf = d_pet * (1.0 - h_u) + d_fan * h_u - k * h_u * (1.0 - h_u)

    # Warm golden-yellow / amber-chartreuse watercolor wash
    c_base = _hex_rgb("#a8ba3b")     # chartreuse-olive near petiole
    c_mid = _hex_rgb("#f2c633")      # luminous ginkgo buttercup gold
    c_warm = _hex_rgb("#e59624")     # warm honey-amber toward outer rim
    c_light = _hex_rgb("#fbe372")    # sunlit lemon highlight
    c_petiole = _hex_rgb("#887b33")  # woody greenish-ochre petiole

    r_norm = np.clip(r / np.maximum(outer_r, 0.14), 0.0, 1.0)
    rgb = _lerp(c_base[None, None, :], c_mid[None, None, :], _smoothstep(0.04, 0.46, r_norm)[..., None])
    rgb = _lerp(rgb, c_warm[None, None, :], _smoothstep(0.56, 1.00, r_norm)[..., None])

    bloom = _smoothstep(0.32, 0.78, n1) * (1.0 - 0.4 * r_norm)
    rgb = _lerp(rgb, c_light[None, None, :], (0.34 * bloom)[..., None])
    warm_wash = _smoothstep(0.45, 0.85, n2) * _smoothstep(0.35, 0.95, r_norm)
    rgb = _lerp(rgb, _hex_rgb("#d47724")[None, None, :], (0.28 * warm_wash)[..., None])

    pet_t = _smoothstep(0.25, 0.15, v)
    rgb = _lerp(rgb, c_petiole[None, None, :], pet_t[..., None])

    # Delicate dichotomous radial ginkgo veins
    vein_phase1 = np.abs(np.sin(ang * 14.5 + 0.12 * np.sin(r * 11.0)))
    vein_phase2 = np.abs(np.sin(ang * 29.0 - 0.08 * np.cos(r * 15.0)))
    w1 = 0.092 * (1.0 - 0.35 * r_norm)
    w2 = 0.082
    veins1 = (1.0 - _smoothstep(0.0, w1, vein_phase1)) * _smoothstep(0.06, 0.22, r_norm)
    veins2 = (1.0 - _smoothstep(0.0, w2, vein_phase2)) * _smoothstep(0.38, 0.65, r_norm) * 0.65
    veins = np.clip(veins1 + veins2, 0.0, 1.0) * _smoothstep(0.20, 0.27, v)

    vein_col = _lerp(_hex_rgb("#684d1e"), _hex_rgb("#3f2c14"), 0.45)
    rgb = _lerp(rgb, vein_col[None, None, :], (0.48 * veins)[..., None])

    rgb *= (0.94 + 0.11 * (n2 - 0.5))[..., None]
    return finalize_rgba_from_sdf(rgb, sdf, ink_width=0.0155, pool_width=0.042, out_size=out_size)


# ---------------------------------------------------------------------------
# 2. Broad Serrated Bush Leaf (Hydrangea / Rhododendron style)
# ---------------------------------------------------------------------------
def build_leaf_broad_bush(hi: int = 512, out_size: int = 256) -> Image.Image:
    u, v = make_uv_grid(hi)
    n1 = fbm_noise(hi, seed=201, octaves=(4, 8, 16, 32))
    n2 = fbm_noise(hi, seed=202, octaves=(6, 12, 24))

    spine_x = 0.50 + 0.012 * np.sin((v - 0.12) * math.pi * 1.1)
    dx = u - spine_x
    t = np.clip((v - 0.12) / 0.82, 0.0, 1.0)

    # Plump ovate silhouette with crisp organic forward-angled botanical serrations
    base_w = 0.355 * _safe_sin_pow(t, 0.78) * (1.04 - 0.20 * t)
    serr_env = _smoothstep(0.10, 0.24, t) * (1.0 - _smoothstep(0.84, 0.96, t))
    tooth_phase = (t * 10.5) % 1.0
    # Smooth asymmetric serrated tooth (gradual rise, sharp notch)
    tooth_shape = np.where(
        tooth_phase < 0.78,
        tooth_phase / 0.78,
        (1.0 - tooth_phase) / 0.22,
    )
    teeth = (tooth_shape - 0.45) * 0.036 * serr_env
    half_w = np.maximum(base_w + teeth + 0.007 * (n1 - 0.5), 0.001)

    d_blade = _profile_sdf(dx, v, half_w, 0.12, 0.94)
    d_pet = np.maximum(np.abs(dx) - 0.019, np.maximum(0.03 - v, v - 0.16))
    k = 0.018
    hu = np.clip(0.5 + 0.5 * (d_pet - d_blade) / k, 0.0, 1.0)
    sdf = d_pet * (1.0 - hu) + d_blade * hu - k * hu * (1.0 - hu)

    # Rich forest-to-spring green watercolor gradient
    c_deep = _hex_rgb("#2c6835")
    c_mid = _hex_rgb("#51943e")
    c_spring = _hex_rgb("#8fc648")
    c_hl = _hex_rgb("#bde06c")

    edge_ratio = np.clip(np.abs(dx) / np.maximum(half_w, 0.03), 0.0, 1.0)
    grad = np.clip(0.56 * t + 0.44 * edge_ratio, 0.0, 1.0)
    rgb = _lerp(c_deep[None, None, :], c_mid[None, None, :], _smoothstep(0.0, 0.52, grad)[..., None])
    rgb = _lerp(rgb, c_spring[None, None, :], _smoothstep(0.45, 0.95, grad)[..., None])
    rgb = _lerp(rgb, c_hl[None, None, :], (0.30 * _smoothstep(0.42, 0.84, n1) * (0.4 + 0.6 * t))[..., None])

    # Midrib + 7 pairs of curving arcuate lateral veins
    midrib_w = 0.013 * (1.0 - 0.70 * t)
    midrib = (
        (1.0 - _smoothstep(midrib_w * 0.6, midrib_w * 1.4, np.abs(dx)))
        * _smoothstep(0.03, 0.07, v)
        * (1.0 - _smoothstep(0.89, 0.93, v))
    )
    midrib_ink = (
        (1.0 - _smoothstep(midrib_w * 0.9, midrib_w * 1.75, np.abs(dx)))
        * (1.0 - midrib * 0.7)
        * _smoothstep(0.05, 0.12, v)
        * (1.0 - _smoothstep(0.88, 0.93, v))
    )

    vein_acc = np.zeros_like(u)
    for idx in range(7):
        v0 = 0.20 + idx * 0.095
        for side in (-1.0, 1.0):
            s = (side * dx) / 0.34
            valid = (s >= 0.0) & (s <= 1.05)
            vy = v0 + 0.175 * np.power(np.clip(s, 0.0, 1.2), 1.32)
            dv = np.abs(v - vy)
            vw = 0.0085 * (1.0 - 0.55 * np.clip(s, 0.0, 1.0))
            vane = (
                (1.0 - _smoothstep(vw * 0.4, vw * 1.25, dv))
                * valid.astype(np.float32)
                * (1.0 - _smoothstep(0.84, 0.97, edge_ratio))
            )
            vein_acc = np.maximum(vein_acc, vane)

    rgb = _lerp(rgb, _hex_rgb("#b0d672")[None, None, :], (0.55 * midrib)[..., None])
    rgb = _lerp(rgb, _hex_rgb("#1e391b")[None, None, :], (0.50 * vein_acc + 0.38 * midrib_ink)[..., None])
    rgb *= (0.93 + 0.13 * (n2 - 0.5))[..., None]
    return finalize_rgba_from_sdf(rgb, sdf, ink_width=0.0155, pool_width=0.038, out_size=out_size)


# ---------------------------------------------------------------------------
# 3. Slender Lance / Sword Leaf (Lily / Iris / Delphinium style)
# ---------------------------------------------------------------------------
def build_leaf_slender_lance(hi: int = 512, out_size: int = 256) -> Image.Image:
    u, v = make_uv_grid(hi)
    n1 = fbm_noise(hi, seed=301, octaves=(4, 8, 16, 32))
    n2 = fbm_noise(hi, seed=302, octaves=(6, 12, 24))

    t = np.clip((v - 0.03) / 0.93, 0.0, 1.0)
    spine_x = 0.50 + 0.010 * np.sin(t * math.pi)
    dx = u - spine_x

    half_w = 0.165 * _safe_sin_pow(t * 0.95 + 0.04, 0.72) * (1.08 - 0.35 * t)
    half_w = np.maximum(half_w, 0.001)
    sdf = _profile_sdf(dx, v, half_w, 0.03, 0.96)

    c_base = _hex_rgb("#316746")
    c_mid = _hex_rgb("#538d44")
    c_tip = _hex_rgb("#90bb4b")
    rgb = _lerp(c_base[None, None, :], c_mid[None, None, :], _smoothstep(0.0, 0.52, t)[..., None])
    rgb = _lerp(rgb, c_tip[None, None, :], _smoothstep(0.55, 0.98, t)[..., None])
    rgb = _lerp(rgb, _hex_rgb("#b0d365")[None, None, :], (0.26 * _smoothstep(0.40, 0.85, n1))[..., None])

    x_rel = dx / np.maximum(half_w, 0.02)
    vein_grid = np.abs(np.sin(x_rel * math.pi * 4.5))
    long_veins = (1.0 - _smoothstep(0.0, 0.13, vein_grid)) * (1.0 - _smoothstep(0.82, 0.96, np.abs(x_rel)))
    mid_stripe = 1.0 - _smoothstep(0.0, 0.11, np.abs(x_rel))

    rgb = _lerp(rgb, _hex_rgb("#b0d477")[None, None, :], (0.35 * mid_stripe)[..., None])
    rgb = _lerp(rgb, _hex_rgb("#223e23")[None, None, :], (0.44 * long_veins)[..., None])
    rgb *= (0.94 + 0.12 * (n2 - 0.5))[..., None]
    return finalize_rgba_from_sdf(rgb, sdf, ink_width=0.015, pool_width=0.032, out_size=out_size)


# ---------------------------------------------------------------------------
# 4. Rosette Calathea Ornamental Leaf (Front + Burgundy Underside Variant)
# ---------------------------------------------------------------------------
def _calathea_sdf(u: np.ndarray, v: np.ndarray, n1: np.ndarray):
    spine_x = 0.50 + 0.008 * np.sin((v - 0.11) * math.pi * 1.1)
    dx = u - spine_x
    t = np.clip((v - 0.11) / 0.83, 0.0, 1.0)

    # Graceful tropical elliptical-ovate Calathea blade with soft organic margin undulation
    wave = 0.009 * np.sin(t * math.pi * 6.0) * _smoothstep(0.10, 0.24, t) * (1.0 - _smoothstep(0.82, 0.95, t))
    half_w = 0.315 * _safe_sin_pow(t, 0.68) * (1.02 - 0.12 * t) + wave + 0.005 * (n1 - 0.5)
    half_w = np.maximum(half_w, 0.001)

    d_blade = _profile_sdf(dx, v, half_w, 0.11, 0.94)
    d_pet = np.maximum(np.abs(dx) - 0.018, np.maximum(0.03 - v, v - 0.15))
    k = 0.020
    hu = np.clip(0.5 + 0.5 * (d_pet - d_blade) / k, 0.0, 1.0)
    sdf = d_pet * (1.0 - hu) + d_blade * hu - k * hu * (1.0 - hu)
    return sdf, dx, t, half_w


def build_leaf_rosette_calathea(hi: int = 512, out_size: int = 256) -> Tuple[Image.Image, Image.Image]:
    u, v = make_uv_grid(hi)
    n1 = fbm_noise(hi, seed=401, octaves=(4, 8, 16, 32))
    n2 = fbm_noise(hi, seed=402, octaves=(6, 12, 24))

    sdf, dx, t, half_w = _calathea_sdf(u, v, n1)
    x_rel = np.clip(np.abs(dx) / np.maximum(half_w, 0.02), 0.0, 1.2)

    # --- FRONT SURFACE (Ornamental feathered Calathea) ---
    c_deep = _hex_rgb("#1e5636")
    c_mid = _hex_rgb("#357c49")
    c_feather = _hex_rgb("#addb7c")
    c_midrib = _hex_rgb("#cde796")

    rgb_front = _lerp(c_mid[None, None, :], c_deep[None, None, :], _smoothstep(0.42, 0.90, x_rel)[..., None])

    chevron_phase = (t - 0.23 * np.power(np.clip(x_rel, 0.0, 1.0), 1.15)) * 7.5
    stripe_band = np.sin(chevron_phase * math.pi * 2.0)
    feather_mask = (
        _smoothstep(0.16, 0.60, stripe_band)
        * _smoothstep(0.06, 0.18, x_rel)
        * (1.0 - _smoothstep(0.58, 0.80, x_rel))
        * _smoothstep(0.06, 0.16, t)
        * (1.0 - _smoothstep(0.86, 0.96, t))
    )
    rgb_front = _lerp(rgb_front, c_feather[None, None, :], (0.80 * feather_mask)[..., None])

    fine_veins = (
        (1.0 - _smoothstep(0.0, 0.14, np.abs(np.sin(chevron_phase * math.pi * 2.0 + 1.5))))
        * (1.0 - _smoothstep(0.84, 0.97, x_rel))
    )
    rgb_front = _lerp(rgb_front, _hex_rgb("#163520")[None, None, :], (0.45 * fine_veins)[..., None])

    mw = 0.013 * (1.0 - 0.65 * t)
    midrib = (
        (1.0 - _smoothstep(mw * 0.5, mw * 1.3, np.abs(dx)))
        * _smoothstep(0.04, 0.10, v)
        * (1.0 - _smoothstep(0.89, 0.94, v))
    )
    rgb_front = _lerp(rgb_front, c_midrib[None, None, :], (0.74 * midrib)[..., None])
    rgb_front *= (0.93 + 0.13 * (n2 - 0.5))[..., None]

    # --- UNDERSIDE SURFACE (Warm burgundy/plum Calathea back) ---
    c_u_center = _hex_rgb("#963b50")
    c_u_mid = _hex_rgb("#73263b")
    c_u_edge = _hex_rgb("#4f192a")
    rgb_back = _lerp(c_u_center[None, None, :], c_u_mid[None, None, :], _smoothstep(0.15, 0.60, x_rel)[..., None])
    rgb_back = _lerp(rgb_back, c_u_edge[None, None, :], _smoothstep(0.62, 0.98, x_rel)[..., None])
    rgb_back = _lerp(rgb_back, _hex_rgb("#b3576b")[None, None, :], (0.28 * _smoothstep(0.42, 0.82, n1))[..., None])
    rgb_back = _lerp(rgb_back, _hex_rgb("#cc7e89")[None, None, :], (0.52 * midrib)[..., None])
    rgb_back = _lerp(rgb_back, _hex_rgb("#35101c")[None, None, :], (0.46 * fine_veins)[..., None])
    rgb_back *= (0.94 + 0.12 * (n2 - 0.5))[..., None]

    img_front = finalize_rgba_from_sdf(rgb_front, sdf, ink_width=0.0155, pool_width=0.040, out_size=out_size)
    img_back = finalize_rgba_from_sdf(rgb_back, sdf, ink_width=0.0155, pool_width=0.040, out_size=out_size)
    return img_front, img_back


# ---------------------------------------------------------------------------
# 5. Clustered 3-Lobed Clover / Moss Groundcover Tuft
# ---------------------------------------------------------------------------
def _heart_leaflet_sdf(
    u: np.ndarray,
    v: np.ndarray,
    cx: float,
    cy: float,
    angle: float,
    scale: float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Signed distance to a single heart-notched clover leaflet centered around (cx, cy)."""
    ca = math.cos(-angle)
    sa = math.sin(-angle)
    dx = (u - cx) / scale
    dy = (v - cy) / scale
    lx = dx * ca - dy * sa
    ly = dx * sa + dy * ca

    r = np.sqrt(lx * lx + ly * ly + 1e-10)
    th = np.arctan2(lx, ly)
    max_r = 0.94 * np.power(
        np.maximum(np.cos(np.clip(th * 0.95, -math.pi * 0.49, math.pi * 0.49)), 0.0),
        0.74,
    )
    notch = 0.16 * np.exp(-((th / 0.22) ** 2))
    d = (r - (max_r - notch)) * scale
    return d, lx, ly


def build_leaf_clover_tuft(hi: int = 512, out_size: int = 256) -> Image.Image:
    u, v = make_uv_grid(hi)
    n1 = fbm_noise(hi, seed=501, octaves=(4, 8, 16, 32))
    n2 = fbm_noise(hi, seed=502, octaves=(8, 16, 32))

    # Well-spread trifoliate shamrock rosette + two lower flanking moss clover buds
    leaflets = [
        # (cx, cy, angle_rad, scale, color_hex)
        (0.50, 0.52,  0.00, 0.41, "#4ca149"),  # top primary clover lobe
        (0.45, 0.48, -1.28, 0.39, "#3a8943"),  # left primary clover lobe
        (0.55, 0.48,  1.28, 0.39, "#5eae49"),  # right primary clover lobe
        (0.28, 0.25, -0.78, 0.26, "#72bc4f"),  # lower-left moss micro-leaf
        (0.72, 0.25,  0.78, 0.26, "#439346"),  # lower-right moss micro-leaf
        (0.50, 0.28,  0.05, 0.25, "#88ca56"),  # sunlit foreground jade bud
    ]

    rgb = np.broadcast_to(INK_RGB[None, None, :], (hi, hi, 3)).copy()
    alpha = np.zeros((hi, hi), dtype=np.float32)

    # Short basal micro-stems converging at (0.50, 0.05)
    stem_d = np.full((hi, hi), 10.0, dtype=np.float32)
    for (lx, ly) in [(0.50, 0.50), (0.28, 0.25), (0.72, 0.25)]:
        ds, _ = dist_to_segment(u, v, 0.50, 0.05, lx, ly)
        stem_d = np.minimum(stem_d, ds - 0.015)
    stem_in = 1.0 - _smoothstep(-0.004, 0.004, stem_d)
    stem_ink = _smoothstep(-0.017, -0.009, stem_d)
    stem_col = _lerp(_hex_rgb("#3e6e31")[None, None, :], INK_RGB[None, None, :], stem_ink[..., None])
    rgb = _lerp(rgb, stem_col, stem_in[..., None])
    alpha = np.maximum(alpha, stem_in)

    for idx, (cx, cy, ang, sc, hex_c) in enumerate(leaflets):
        d, lx, ly = _heart_leaflet_sdf(u, v, cx, cy, ang, sc)
        mask = 1.0 - _smoothstep(-0.0045, 0.0045, d)
        ink_edge = _smoothstep(-0.0185, -0.010, d)

        base_c = _hex_rgb(hex_c)
        light_c = np.minimum(base_c * 1.28 + 18.0, 245.0)
        dark_c = base_c * 0.65

        r_l = np.sqrt(lx * lx + ly * ly)
        col = _lerp(dark_c[None, None, :], base_c[None, None, :], _smoothstep(0.05, 0.45, r_l)[..., None])
        col = _lerp(col, light_c[None, None, :], _smoothstep(0.55, 0.90, r_l)[..., None])

        # Iconic pale clover chevron mark + central vein
        chev = np.exp(-(((r_l - 0.48) / 0.09) ** 2)) * _smoothstep(0.08, 0.25, ly)
        col = _lerp(col, _hex_rgb("#c7e888")[None, None, :], (0.45 * chev)[..., None])
        c_vein = (
            (1.0 - _smoothstep(0.0, 0.045, np.abs(lx)))
            * _smoothstep(0.02, 0.15, ly)
            * (1.0 - _smoothstep(0.65, 0.80, ly))
        )
        col = _lerp(col, _hex_rgb("#21421f")[None, None, :], (0.42 * c_vein)[..., None])

        noise_field = n1 if idx % 2 == 0 else n2
        col *= (0.93 + 0.14 * (noise_field - 0.5))[..., None]
        col = _lerp(col, INK_RGB[None, None, :], ink_edge[..., None])

        rgb = _lerp(rgb, col, mask[..., None])
        alpha = np.maximum(alpha, mask)

    rgb[alpha < 0.05] = INK_RGB

    rgba_hi = np.empty((hi, hi, 4), dtype=np.uint8)
    rgba_hi[..., :3] = np.clip(rgb, 0.0, 255.0).astype(np.uint8)
    rgba_hi[..., 3] = np.clip(alpha * 255.0, 0.0, 255.0).astype(np.uint8)
    img_hi = Image.fromarray(rgba_hi, mode="RGBA")
    r_im = img_hi.convert("RGB").resize((out_size, out_size), Image.Resampling.LANCZOS)
    a_im = img_hi.getchannel("A").resize((out_size, out_size), Image.Resampling.LANCZOS)
    out = r_im.convert("RGBA")
    out.putalpha(a_im)
    return out


# ---------------------------------------------------------------------------
# 6. Botanical Blossom Petals (Pink, Gold, Violet) with Radial Shading & Stamen Dots
# ---------------------------------------------------------------------------
def build_petal_blossom(
    palette: str,
    seed: int,
    hi: int = 512,
    out_size: int = 256,
) -> Image.Image:
    u, v = make_uv_grid(hi)
    n1 = fbm_noise(hi, seed=seed, octaves=(4, 8, 16, 32))
    n2 = fbm_noise(hi, seed=seed + 1, octaves=(6, 12, 24))

    dx = u - 0.50
    t = np.clip((v - 0.06) / 0.87, 0.0, 1.0)

    if palette == "gold":
        half_w = 0.295 * _safe_sin_pow(t, 0.72) * (0.78 + 0.55 * t) * (1.0 - 0.18 * t * t)
        top_bound = 0.93 + 0.010 * np.cos(dx * 20.0)
    elif palette == "violet":
        half_w = 0.315 * _safe_sin_pow(t, 0.74) * (0.85 + 0.45 * t)
        top_bound = 0.93 + 0.012 * np.cos(dx * 18.0)
    else:  # pink: plump heart-dimpled petal with smooth signed distance!
        half_w = 0.365 * _safe_sin_pow(t, 0.65) * (0.72 + 0.68 * t)
        top_bound = 0.93 - 0.048 * np.exp(-((dx / 0.115) ** 2)) + 0.008 * np.cos(dx * 24.0)

    half_w = np.maximum(half_w + 0.006 * (n1 - 0.5), 0.001)
    sdf = _profile_sdf(dx, v, half_w, 0.06, top_bound)

    if palette == "pink":
        c_throat = _hex_rgb("#d44878")
        c_mid = _hex_rgb("#f38eb1")
        c_edge = _hex_rgb("#fde1eb")
        c_vein = _hex_rgb("#a8345e")
    elif palette == "gold":
        c_throat = _hex_rgb("#d97816")
        c_mid = _hex_rgb("#f8c126")
        c_edge = _hex_rgb("#fff19e")
        c_vein = _hex_rgb("#a65412")
    else:  # violet
        c_throat = _hex_rgb("#5e3694")
        c_mid = _hex_rgb("#9c6ed6")
        c_edge = _hex_rgb("#e6d5fb")
        c_vein = _hex_rgb("#442470")

    r_th = np.sqrt((dx * 1.15) ** 2 + (v - 0.08) ** 2)
    r_norm = np.clip(r_th / 0.85, 0.0, 1.0)
    rgb = _lerp(c_throat[None, None, :], c_mid[None, None, :], _smoothstep(0.06, 0.54, r_norm)[..., None])
    rgb = _lerp(rgb, c_edge[None, None, :], _smoothstep(0.56, 0.98, r_norm)[..., None])
    rgb = _lerp(rgb, c_mid[None, None, :], (0.22 * _smoothstep(0.35, 0.80, n1))[..., None])

    ang = np.arctan2(dx, np.maximum(v - 0.03, 0.01))
    veins = (
        (1.0 - _smoothstep(0.0, 0.14, np.abs(np.sin(ang * 13.0))))
        * _smoothstep(0.10, 0.26, r_norm)
        * (1.0 - _smoothstep(0.75, 0.96, r_norm))
    )
    rgb = _lerp(rgb, c_vein[None, None, :], (0.36 * veins)[..., None])

    # Warm golden throat glow + botanical golden stamen/pollen dots near base
    gold_glow = np.exp(-((r_th / 0.18) ** 2))
    rgb = _lerp(rgb, _hex_rgb("#f9d448")[None, None, :], (0.55 * gold_glow)[..., None])

    rng = np.random.default_rng(seed + 77)
    stamen_mask = np.zeros((hi, hi), dtype=np.float32)
    stamen_rim = np.zeros((hi, hi), dtype=np.float32)
    for _ in range(11):
        sx = 0.50 + float(rng.uniform(-0.10, 0.10))
        sy = float(rng.uniform(0.12, 0.30))
        sr = float(rng.uniform(0.012, 0.020))
        dd = np.sqrt((u - sx) ** 2 + (v - sy) ** 2)
        stamen_mask = np.maximum(stamen_mask, 1.0 - _smoothstep(sr * 0.65, sr, dd))
        stamen_rim = np.maximum(
            stamen_rim,
            (1.0 - _smoothstep(sr * 0.95, sr * 1.45, dd)) * _smoothstep(sr * 0.55, sr * 0.90, dd),
        )

    rgb = _lerp(rgb, _hex_rgb("#ffd63a")[None, None, :], (0.92 * stamen_mask)[..., None])
    rgb = _lerp(rgb, _hex_rgb("#734510")[None, None, :], (0.65 * stamen_rim)[..., None])

    rgb *= (0.95 + 0.10 * (n2 - 0.5))[..., None]
    return finalize_rgba_from_sdf(rgb, sdf, ink_width=0.0155, pool_width=0.036, out_size=out_size)


# ---------------------------------------------------------------------------
# 7. Seamless Warm Sepia-Brown Furrowed Bark with Hand-Drawn Ink Hatching
# ---------------------------------------------------------------------------
def build_bark_watercolor(hi: int = 512, out_size: int = 256) -> Image.Image:
    u, v = make_uv_grid(hi)
    n_coarse = fbm_noise(hi, seed=701, octaves=(4, 8, 16))
    n_fine = fbm_noise(hi, seed=702, octaves=(8, 16, 32, 64))

    # Mostly vertical, gently braided organic bark furrows (strictly periodic in u and v!)
    u_warp = u + 0.014 * np.sin(v * math.pi * 2.0) + 0.026 * (n_coarse - 0.5)
    ridge1 = 0.5 + 0.5 * np.sin(u_warp * math.pi * 14.0)
    ridge2 = 0.5 + 0.5 * np.sin((u_warp * 1.5 + 0.03 * np.cos(v * math.pi * 4.0)) * math.pi * 22.0)
    ridge3 = 0.5 + 0.5 * np.sin((u_warp * 2.0 + 0.06 * (n_fine - 0.5)) * math.pi * 34.0)
    furrow = np.clip(0.50 * ridge1 + 0.32 * ridge2 + 0.18 * ridge3, 0.0, 1.0)

    c_crevice = _hex_rgb("#3e2b1d")   # deep warm sepia bark furrow
    c_mid = _hex_rgb("#735139")       # rich sepia-chestnut watercolor bark
    c_ridge = _hex_rgb("#9e7a58")     # warm tan-ochre ridge highlight

    rgb = _lerp(c_crevice[None, None, :], c_mid[None, None, :], _smoothstep(0.12, 0.54, furrow)[..., None])
    rgb = _lerp(rgb, c_ridge[None, None, :], _smoothstep(0.60, 0.93, furrow)[..., None])

    # Subtle watercolor mottling
    rgb = _lerp(rgb, _hex_rgb("#866345")[None, None, :], (0.28 * n_coarse)[..., None])

    # Crisp vertical hand-drawn pen-and-ink hatching lines concentrated in furrows
    hatch1 = 1.0 - _smoothstep(0.0, 0.13, np.abs(np.sin(u_warp * math.pi * 22.0)))
    hatch2 = 1.0 - _smoothstep(0.0, 0.11, np.abs(np.sin((u_warp + 0.015) * math.pi * 42.0)))
    dash_v = _smoothstep(0.24, 0.58, 0.5 + 0.5 * np.sin(v * math.pi * 6.0 + u * math.pi * 10.0 + n_fine * 5.0))
    ink_lines = np.clip(hatch1 * 0.85 + hatch2 * 0.45, 0.0, 1.0) * (1.0 - _smoothstep(0.20, 0.68, furrow)) * dash_v

    # Occasional fine horizontal lenticel ink ticks
    lenticels = (
        (1.0 - _smoothstep(0.0, 0.07, np.abs(np.sin(v * math.pi * 28.0 + n_coarse * 4.0))))
        * _smoothstep(0.74, 0.88, n_fine)
        * 0.50
    )

    rgb = _lerp(rgb, INK_RGB[None, None, :], np.clip(0.76 * ink_lines + lenticels, 0.0, 0.85)[..., None])
    rgb *= (0.93 + 0.14 * (n_fine - 0.5))[..., None]

    arr = np.clip(rgb, 0.0, 255.0).astype(np.uint8)
    img = Image.fromarray(arr, mode="RGB").resize((out_size, out_size), Image.Resampling.LANCZOS)
    return img.convert("RGBA")


# ---------------------------------------------------------------------------
# Preview Contact Sheet for Visual Inspection
# ---------------------------------------------------------------------------
def build_preview_sheet(textures: dict[str, Image.Image], out_path: Path) -> None:
    cols = 5
    rows = (len(textures) + cols - 1) // cols
    cell = 256
    pad = 16
    label_h = 28
    W = pad + cols * (cell + pad)
    H = pad + rows * (cell + label_h + pad)
    canvas = Image.new("RGB", (W, H), (242, 240, 235))
    draw = ImageDraw.Draw(canvas)

    for idx, (name, im) in enumerate(textures.items()):
        r, c = divmod(idx, cols)
        x = pad + c * (cell + pad)
        y = pad + r * (cell + label_h + pad)
        card = Image.new("RGB", (cell, cell), (255, 255, 255))
        card.paste(im, (0, 0), im if im.mode == "RGBA" else None)
        canvas.paste(card, (x, y))
        draw.rectangle([x, y, x + cell - 1, y + cell - 1], outline=(190, 185, 178), width=1)
        draw.text((x + 6, y + cell + 6), name, fill=(35, 30, 26))

    canvas.save(out_path)


def generate_all_textures(out_dir: Path, size: int = 256) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    hi = size * 2

    calathea_front, calathea_back = build_leaf_rosette_calathea(hi=hi, out_size=size)
    textures: dict[str, Image.Image] = {
        "leaf_ginkgo_fan.png": build_leaf_ginkgo_fan(hi=hi, out_size=size),
        "leaf_broad_bush.png": build_leaf_broad_bush(hi=hi, out_size=size),
        "leaf_slender_lance.png": build_leaf_slender_lance(hi=hi, out_size=size),
        "leaf_rosette_calathea.png": calathea_front,
        "leaf_rosette_underside.png": calathea_back,
        "leaf_clover_tuft.png": build_leaf_clover_tuft(hi=hi, out_size=size),
        "petal_blossom_pink.png": build_petal_blossom("pink", seed=601, hi=hi, out_size=size),
        "petal_blossom_gold.png": build_petal_blossom("gold", seed=602, hi=hi, out_size=size),
        "petal_blossom_violet.png": build_petal_blossom("violet", seed=603, hi=hi, out_size=size),
        "bark_watercolor.png": build_bark_watercolor(hi=hi, out_size=size),
    }

    paths: dict[str, Path] = {}
    for fname, im in textures.items():
        p = out_dir / fname
        im.save(p)
        paths[fname] = p
        arr = np.asarray(im)
        opaque_pct = float((arr[..., 3] > 115).mean() * 100.0)
        print(f"  [tex] {fname:28s} {im.width}x{im.height} RGBA  opaque={opaque_pct:5.1f}%  -> {p}")

    preview_p = out_dir / "_preview_textures.png"
    build_preview_sheet(textures, preview_p)
    print(f"  [preview] Contact sheet -> {preview_p}")
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description="Synthesize Phase 1A botanical watercolor RGBA textures.")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--size", type=int, default=256)
    args = parser.parse_args()
    generate_all_textures(args.out_dir, size=args.size)


if __name__ == "__main__":
    main()
