#!/usr/bin/env python3
"""
36F Universal Multi-Material Surface Map Offline Pipeline.

Consumes a 6x6 (36-frame) turntable atlas (`atlas_36.webp` + `metadata.json`) and
produces:
  - `atlas_36_surf.webp`: Half-resolution lossless RGBA8 Surface Map
      R = Material_ID (0..255, NEAREST downscale + 2px per-cell dilation)
      G = Color_Slot  (0..255, NEAREST downscale + 2px per-cell dilation)
      B = Translucency & Ink Protect (0..28 on ink outlines, 150..245 on leaf/petal washes, 0..35 on bark)
      A = Soul_Glow   (0 on wood bark, 160..255 on blossoms/stamens/succulent tips, 35..90 upper-canopy on flowerless trees)
  - `surface_preview_sheet.jpg`: 4-panel visual QA sheet across 6 angles (0, 60, 120, 180, 240, 300 deg)
  - Updated `metadata.json` with `surface_*` fields.

Supports pluggable backends:
  - `gemini_flow` (default): Gemini `gemini-nano-banana-2.1` F0 semantic segmentation + 36F flow/Lab/y_norm propagation + joint-bilateral edge snapping
  - `heuristic`: Deterministic CIE Lab + morphological + botanical-context fallback
  - `sam2_video`: Reserved pluggable interface stub for future SAM 2.1 Video Predictor
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import sys
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence, Set as AbstractSet
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from build_video_turntable_atlas import _rgb_to_cie_lab
from generate_video_turntable import _ensure_api_key_silently
from plant_video36_pipeline import (
    LAB_ROOT,
    MANIFEST_PATH,
    rebuild_video36_index,
)

LOGGER = logging.getLogger("surface_material_pipeline")

# ---------------------------------------------------------------------------
# Canonical Universal Surface Map Dictionaries (V2.1)
# ---------------------------------------------------------------------------

MATERIAL_ID: dict[str, int] = {
    "EMPTY": 0,
    # Botanical (1..15)
    "WOOD_BARK": 1,
    "TENDER_STEM": 2,
    "FOLIAGE_LEAF": 3,
    "PETAL_VELVET": 4,
    "FRUIT_WAX": 5,
    "SPORE_BIOLUM": 6,
    # Reserved Character (16..47)
    "HUMAN_SKIN": 16,
    "HAIR_STRAND": 17,
    "EYE_IRIS": 18,
    "EYE_SCLERA": 19,
    # Reserved Garment (48..95)
    "FABRIC_COTTON": 48,
    "FABRIC_SILK": 49,
    "FABRIC_SHEER": 50,
    "LEATHER": 51,
    "METAL_GOLD_SILVER": 52,
    "JADE_GEM": 53,
    # Props (96..127)
    "STONE": 96,
    "MOSS": 97,
    "PAPER_LANTERN": 98,
    "CERAMIC": 99,
}

COLOR_SLOT: dict[str, int] = {
    "LOCKED": 0,
    "PRIMARY_FOLIAGE": 1,
    "PRIMARY_BLOSSOM": 2,
    "SECONDARY_ACCENT": 3,
    "OUTFIT_MAIN": 4,
    "OUTFIT_SUB": 5,
    "OUTFIT_TRIM": 6,
    "ACCESSORY_METAL_GEM": 7,
}

MATERIAL_NAME_BY_ID: dict[int, str] = {v: k for k, v in MATERIAL_ID.items()}
COLOR_SLOT_NAME_BY_ID: dict[int, str] = {v: k for k, v in COLOR_SLOT.items()}

# High-contrast QA preview palettes
MATERIAL_PREVIEW_RGB: dict[int, tuple[int, int, int]] = {
    MATERIAL_ID["EMPTY"]: (26, 28, 32),
    MATERIAL_ID["WOOD_BARK"]: (139, 69, 19),
    MATERIAL_ID["TENDER_STEM"]: (115, 147, 45),
    MATERIAL_ID["FOLIAGE_LEAF"]: (46, 204, 113),
    MATERIAL_ID["PETAL_VELVET"]: (232, 67, 147),
    MATERIAL_ID["FRUIT_WAX"]: (243, 156, 18),
    MATERIAL_ID["SPORE_BIOLUM"]: (0, 206, 201),
    MATERIAL_ID["HUMAN_SKIN"]: (241, 194, 165),
    MATERIAL_ID["HAIR_STRAND"]: (72, 52, 42),
    MATERIAL_ID["EYE_IRIS"]: (52, 152, 219),
    MATERIAL_ID["EYE_SCLERA"]: (236, 240, 241),
    MATERIAL_ID["FABRIC_COTTON"]: (149, 165, 166),
    MATERIAL_ID["FABRIC_SILK"]: (155, 89, 182),
    MATERIAL_ID["FABRIC_SHEER"]: (129, 236, 236),
    MATERIAL_ID["LEATHER"]: (110, 44, 0),
    MATERIAL_ID["METAL_GOLD_SILVER"]: (241, 196, 15),
    MATERIAL_ID["JADE_GEM"]: (26, 188, 156),
    MATERIAL_ID["STONE"]: (127, 140, 141),
    MATERIAL_ID["MOSS"]: (88, 177, 159),
    MATERIAL_ID["PAPER_LANTERN"]: (255, 190, 118),
    MATERIAL_ID["CERAMIC"]: (223, 230, 233),
}

SLOT_PREVIEW_RGB: dict[int, tuple[int, int, int]] = {
    COLOR_SLOT["LOCKED"]: (99, 110, 114),
    COLOR_SLOT["PRIMARY_FOLIAGE"]: (39, 174, 96),
    COLOR_SLOT["PRIMARY_BLOSSOM"]: (181, 52, 113),
    COLOR_SLOT["SECONDARY_ACCENT"]: (241, 196, 15),
    COLOR_SLOT["OUTFIT_MAIN"]: (41, 128, 185),
    COLOR_SLOT["OUTFIT_SUB"]: (142, 68, 173),
    COLOR_SLOT["OUTFIT_TRIM"]: (230, 126, 34),
    COLOR_SLOT["ACCESSORY_METAL_GEM"]: (26, 188, 156),
}

DEFAULT_PILOT_SPECIES = ("plant_0134", "plant_0184", "plant_0099", "plant_0126")
FG_ALPHA_THRESHOLD = 12

# ---------------------------------------------------------------------------
# Authoritative 256x2 Material LUT & Mood Presets (Synced with godot/Plant.gd & Garden.gd)
# ---------------------------------------------------------------------------

MATERIAL_LUT_DEFAULT: dict[str, float] = {
    "sss": 0.0,
    "spec": 0.0,
    "tint_resist": 1.0,
    "glow_mult": 0.0,
    "metallic": 0.0,
    "roughness": 0.9,
    "ink_protect": 1.0,
}

# Mirrors godot/Plant.gd L232-L254 exact values
MATERIAL_LUT_SPEC: dict[int, dict[str, float]] = {
    # Botanical (1..6)
    1: {"sss": 0.00, "spec": 0.04, "tint_resist": 0.90, "glow_mult": 0.00, "metallic": 0.0, "roughness": 0.92, "ink_protect": 1.0},
    2: {"sss": 0.28, "spec": 0.10, "tint_resist": 0.55, "glow_mult": 0.10, "metallic": 0.0, "roughness": 0.75, "ink_protect": 1.0},
    3: {"sss": 0.72, "spec": 0.14, "tint_resist": 0.10, "glow_mult": 0.25, "metallic": 0.0, "roughness": 0.65, "ink_protect": 1.0},
    4: {"sss": 0.85, "spec": 0.10, "tint_resist": 0.00, "glow_mult": 1.00, "metallic": 0.0, "roughness": 0.78, "ink_protect": 1.0},
    5: {"sss": 0.45, "spec": 0.55, "tint_resist": 0.10, "glow_mult": 0.65, "metallic": 0.0, "roughness": 0.28, "ink_protect": 1.0},
    6: {"sss": 0.60, "spec": 0.20, "tint_resist": 0.00, "glow_mult": 1.40, "metallic": 0.0, "roughness": 0.50, "ink_protect": 0.90},
    # Character (16..19)
    16: {"sss": 0.55, "spec": 0.12, "tint_resist": 0.95, "glow_mult": 0.00, "metallic": 0.0, "roughness": 0.65, "ink_protect": 1.0},
    17: {"sss": 0.20, "spec": 0.48, "tint_resist": 0.05, "glow_mult": 0.15, "metallic": 0.0, "roughness": 0.42, "ink_protect": 1.0},
    18: {"sss": 0.30, "spec": 0.85, "tint_resist": 0.00, "glow_mult": 0.80, "metallic": 0.0, "roughness": 0.15, "ink_protect": 1.0},
    19: {"sss": 0.10, "spec": 0.35, "tint_resist": 1.00, "glow_mult": 0.00, "metallic": 0.0, "roughness": 0.35, "ink_protect": 1.0},
    # Garment / Accessory (48..53)
    48: {"sss": 0.15, "spec": 0.05, "tint_resist": 0.05, "glow_mult": 0.10, "metallic": 0.0, "roughness": 0.90, "ink_protect": 1.0},
    49: {"sss": 0.35, "spec": 0.52, "tint_resist": 0.00, "glow_mult": 0.25, "metallic": 0.0, "roughness": 0.32, "ink_protect": 1.0},
    50: {"sss": 0.92, "spec": 0.25, "tint_resist": 0.00, "glow_mult": 0.45, "metallic": 0.0, "roughness": 0.55, "ink_protect": 1.0},
    51: {"sss": 0.05, "spec": 0.32, "tint_resist": 0.20, "glow_mult": 0.00, "metallic": 0.0, "roughness": 0.50, "ink_protect": 1.0},
    52: {"sss": 0.00, "spec": 0.95, "tint_resist": 0.15, "glow_mult": 0.60, "metallic": 1.0, "roughness": 0.14, "ink_protect": 1.0},
    53: {"sss": 0.78, "spec": 0.82, "tint_resist": 0.00, "glow_mult": 1.25, "metallic": 0.0, "roughness": 0.18, "ink_protect": 1.0},
    # Props (96..99)
    96: {"sss": 0.00, "spec": 0.08, "tint_resist": 0.85, "glow_mult": 0.00, "metallic": 0.0, "roughness": 0.88, "ink_protect": 1.0},
    97: {"sss": 0.35, "spec": 0.05, "tint_resist": 0.15, "glow_mult": 0.20, "metallic": 0.0, "roughness": 0.88, "ink_protect": 1.0},
    98: {"sss": 0.95, "spec": 0.06, "tint_resist": 0.05, "glow_mult": 1.50, "metallic": 0.0, "roughness": 0.82, "ink_protect": 1.0},
    99: {"sss": 0.12, "spec": 0.78, "tint_resist": 0.10, "glow_mult": 0.30, "metallic": 0.0, "roughness": 0.16, "ink_protect": 1.0},
}


def build_material_lut_array() -> np.ndarray:
    """Build `(2, 256, 4)` uint8 Material LUT matching `godot/Plant.gd::get_shared_material_lut()`."""
    lut = np.zeros((2, 256, 4), dtype=np.uint8)
    # Row 0 default: (0.0, 0.0, 1.0, 0.0)
    lut[0, :, 2] = 255
    # Row 1 default: (0.0, 0.9, 1.0, 0.0)
    lut[1, :, 1] = int(round(0.9 * 255.0))
    lut[1, :, 2] = 255
    for mat_id, props in MATERIAL_LUT_SPEC.items():
        if 0 <= int(mat_id) < 256:
            idx = int(mat_id)
            lut[0, idx, 0] = int(round(min(max(props["sss"], 0.0), 1.0) * 255.0))
            lut[0, idx, 1] = int(round(min(max(props["spec"], 0.0), 1.0) * 255.0))
            lut[0, idx, 2] = int(round(min(max(props["tint_resist"], 0.0), 1.0) * 255.0))
            lut[0, idx, 3] = int(round(min(max(props["glow_mult"] * 0.5, 0.0), 1.0) * 255.0))
            lut[1, idx, 0] = int(round(min(max(props["metallic"], 0.0), 1.0) * 255.0))
            lut[1, idx, 1] = int(round(min(max(props["roughness"], 0.0), 1.0) * 255.0))
            lut[1, idx, 2] = int(round(min(max(props["ink_protect"], 0.0), 1.0) * 255.0))
            lut[1, idx, 3] = 0
    return lut


# Mirrors godot/Garden.gd::apply_mood_preset (L1999-L2028)
SURFACE_MOOD_PRESETS: dict[str, dict[str, Any]] = {
    "natural": {
        "id": "natural",
        "label": "自然原色 (Natural)",
        "dye_mode": 0,
        "slot_colors": ["#ffffff", "#ffffff", "#ffffff", "#ffffff", "#ffffff", "#ffffff", "#ffffff", "#ffffff"],
        "slot_strengths": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "slot_modes": [0, 0, 0, 0, 0, 0, 0, 0],
        "soul_glow_intensity": 0.0,
        "soul_glow_color": "#ffe094",
        "soul_glow_rgb": [1.0, 0.88, 0.58],
    },
    "moonlight": {
        "id": "moonlight",
        "label": "月光冷调 (Moonlight)",
        "dye_mode": 0,
        "slot_colors": ["#ffffff", "#6b8fc7", "#cce0ff", "#8cebf5", "#6b8fc7", "#cce0ff", "#8cebf5", "#cce0ff"],
        "slot_strengths": [0.0, 1.0, 1.0, 1.0, 0.85, 0.85, 0.85, 0.85],
        "slot_modes": [0, 0, 0, 0, 0, 0, 0, 0],
        "soul_glow_intensity": 0.45,
        "soul_glow_color": "#addbff",
        "soul_glow_rgb": [0.68, 0.86, 1.00],
    },
    "autumn": {
        "id": "autumn",
        "label": "秋意霜染 (Autumn)",
        "dye_mode": 0,
        "slot_colors": ["#ffffff", "#db752e", "#e03d33", "#f5bd38", "#db752e", "#e03d33", "#f5bd38", "#f5bd38"],
        "slot_strengths": [0.0, 1.0, 1.0, 1.0, 0.85, 0.85, 0.85, 0.85],
        "slot_modes": [0, 0, 0, 0, 0, 0, 0, 0],
        "soul_glow_intensity": 0.15,
        "soul_glow_color": "#ffc76b",
        "soul_glow_rgb": [1.00, 0.78, 0.42],
    },
    "dream": {
        "id": "dream",
        "label": "梦境微光 (Dream)",
        "dye_mode": 0,
        "slot_colors": ["#ffffff", "#8f6bd1", "#f285c7", "#7ae6db", "#8f6bd1", "#f285c7", "#7ae6db", "#f285c7"],
        "slot_strengths": [0.0, 1.0, 1.0, 1.0, 0.85, 0.85, 0.85, 0.85],
        "slot_modes": [0, 0, 0, 0, 0, 0, 0, 0],
        "soul_glow_intensity": 0.65,
        "soul_glow_color": "#f5bdff",
        "soul_glow_rgb": [0.96, 0.74, 1.00],
    },
}


class GeminiBackendUnavailableError(RuntimeError):
    """Raised when the Gemini API cannot be reached or returns an error/quota failure."""


# ---------------------------------------------------------------------------
# Atlas & Context Helpers
# ---------------------------------------------------------------------------


def load_asset_context(
    asset_dir: Path,
    meta: dict[str, Any],
    manifest_path: Path | None = None,
    default_asset_type: str = "prop",
) -> dict[str, Any]:
    """Assemble generic asset metadata from `metadata.json` with optional `manifest.json` lookup."""
    asset_id = str(meta.get("asset_id") or meta.get("plant_id") or asset_dir.name.replace("_video36", ""))
    resolved_manifest = manifest_path or MANIFEST_PATH
    rec: dict[str, Any] = {}
    if resolved_manifest is not None and resolved_manifest.exists():
        try:
            m_data = json.loads(resolved_manifest.read_text(encoding="utf-8"))
            for item in m_data.get("plants", []):
                if item.get("name") == asset_id:
                    rec = item
                    break
        except Exception:
            rec = {}

    ai = rec.get("ai_analysis") or {}
    label_ascii = str(meta.get("label_ascii") or asset_id)
    display_name = str(meta.get("display_name") or ai.get("zh_name") or rec.get("display_name") or asset_id)
    asset_type = str(meta.get("asset_type") or meta.get("plant_type") or ai.get("plant_type") or default_asset_type)
    scientific_name = str(meta.get("scientific_name") or ai.get("scientific_name") or rec.get("latin_name") or "")
    brief = str(meta.get("brief") or meta.get("description") or ai.get("brief") or rec.get("description") or "")
    return {
        "plant_id": asset_id,
        "asset_id": asset_id,
        "label_ascii": label_ascii,
        "display_name": display_name,
        "plant_type": asset_type,
        "asset_type": asset_type,
        "scientific_name": scientific_name,
        "brief": brief,
    }


def load_plant_context(plant_dir: Path, meta: dict[str, Any], manifest_path: Path | None = None) -> dict[str, Any]:
    """Assemble botanical metadata from `metadata.json` and `manifest.json`."""
    ctx = load_asset_context(plant_dir, meta, manifest_path=manifest_path, default_asset_type="shrub")
    return {
        "plant_id": ctx["plant_id"],
        "label_ascii": ctx["label_ascii"],
        "display_name": ctx["display_name"],
        "plant_type": ctx["plant_type"],
        "scientific_name": ctx["scientific_name"],
        "brief": ctx["brief"],
    }


def slice_atlas_frames(
    atlas_rgba: np.ndarray, hframes: int = 6, vframes: int = 6, frame_count: int = 36
) -> np.ndarray:
    """Slice a `(vframes*cell_h, hframes*cell_w, 4)` atlas into `(frame_count, cell_h, cell_w, 4)`."""
    atlas_h, atlas_w = atlas_rgba.shape[:2]
    cell_w = atlas_w // hframes
    cell_h = atlas_h // vframes
    frames = np.empty((frame_count, cell_h, cell_w, 4), dtype=np.uint8)
    for idx in range(frame_count):
        row = idx // hframes
        col = idx % hframes
        frames[idx] = atlas_rgba[row * cell_h : (row + 1) * cell_h, col * cell_w : (col + 1) * cell_w]
    return frames


def composite_on_white(rgba: np.ndarray) -> np.ndarray:
    """Alpha-composite an RGBA uint8 image onto solid #FFFFFF white background."""
    rgb = rgba[:, :, :3].astype(np.float32)
    alpha = rgba[:, :, 3:4].astype(np.float32) / 255.0
    comp = rgb * alpha + 255.0 * (1.0 - alpha)
    return np.clip(np.round(comp), 0, 255).astype(np.uint8)


def _compute_y_norm(fg_mask: np.ndarray) -> np.ndarray:
    """Compute per-pixel normalized vertical coordinate in [0, 1] over the foreground bbox."""
    h, w = fg_mask.shape
    ys = np.where(fg_mask)[0]
    if len(ys) == 0:
        return np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None] * np.ones((1, w), dtype=np.float32)
    y0, y1 = int(ys.min()), int(ys.max())
    span = float(max(1, y1 - y0))
    row_norm = np.clip((np.arange(h, dtype=np.float32) - float(y0)) / span, 0.0, 1.0)
    return np.broadcast_to(row_norm[:, None], (h, w)).copy()


def _is_succulent_or_spiny_context(ctx: dict[str, Any]) -> bool:
    text = " ".join(
        str(ctx.get(k) or "") for k in ("label_ascii", "display_name", "scientific_name", "brief")
    ).lower()
    keywords = (
        "succulent",
        "bears paw",
        "cotyledon",
        "cactus",
        "echinocactus",
        "echeveria",
        "多肉",
        "熊童子",
        "爪",
        "刺",
        "仙人",
        "浆果",
        "berry",
    )
    return any(kw in text for kw in keywords)


def _is_autumn_foliage_context(ctx: dict[str, Any]) -> bool:
    text = " ".join(
        str(ctx.get(k) or "") for k in ("label_ascii", "display_name", "scientific_name", "brief")
    ).lower()
    keywords = ("ginkgo", "银杏", "autumn", "秋", "金黄", "maple", "枫", "dawn redwood", "水杉")
    return any(kw in text for kw in keywords)


def _is_flowering_context(ctx: dict[str, Any]) -> bool:
    ptype = str(ctx.get("plant_type") or "").lower()
    if ptype == "flower":
        return True
    text = " ".join(
        str(ctx.get(k) or "") for k in ("label_ascii", "display_name", "scientific_name", "brief")
    ).lower()
    keywords = ("花", "flower", "blossom", "petal", "wisteria", "紫藤", "larkspur", "翠雀", "poppy", "datura")
    return any(kw in text for kw in keywords)


def _stem_material_for_context(ctx: dict[str, Any], rgb: np.ndarray | None = None, stem_mask: np.ndarray | None = None) -> int:
    ptype = str(ctx.get("plant_type") or "").lower()
    if ptype in ("tree", "shrub", "bonsai"):
        return MATERIAL_ID["WOOD_BARK"]
    if ptype == "flower":
        return MATERIAL_ID["TENDER_STEM"]
    if rgb is not None and stem_mask is not None and int(stem_mask.sum()) >= 16:
        lab = _rgb_to_cie_lab(rgb[stem_mask])
        if float(np.median(lab[:, 0])) < 44.0 and float(np.median(lab[:, 1])) > -4.0:
            return MATERIAL_ID["WOOD_BARK"]
    if _is_succulent_or_spiny_context(ctx):
        return MATERIAL_ID["WOOD_BARK"]
    return MATERIAL_ID["TENDER_STEM"]


# ---------------------------------------------------------------------------
# Semantic Parsing & Deterministic Heuristic Segmentation
# ---------------------------------------------------------------------------


def _fill_unlabeled_fg_nearest(
    mat: np.ndarray,
    slot: np.ndarray,
    fg_mask: np.ndarray,
    labeled_mask: np.ndarray,
    default_mat: int = MATERIAL_ID["FOLIAGE_LEAF"],
    default_slot: int = COLOR_SLOT["PRIMARY_FOLIAGE"],
) -> tuple[np.ndarray, np.ndarray]:
    """Fill unlabeled foreground pixels from nearest labeled foreground pixel."""
    missing = fg_mask & (~labeled_mask)
    if not missing.any():
        return mat, slot
    if not labeled_mask.any():
        mat_out = mat.copy()
        slot_out = slot.copy()
        mat_out[fg_mask] = int(default_mat)
        slot_out[fg_mask] = int(default_slot)
        return mat_out, slot_out
    _, (ny, nx) = ndimage.distance_transform_edt(~labeled_mask, return_indices=True)
    mat_out = mat.copy()
    slot_out = slot.copy()
    mat_out[missing] = mat[ny[missing], nx[missing]]
    slot_out[missing] = slot[ny[missing], nx[missing]]
    return mat_out, slot_out


def _align_and_classify_semantic_rgb(
    semantic_rgb: np.ndarray,
    fg_mask: np.ndarray,
    prototypes: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """
    Resize & silhouette-align a flat-color semantic RGB map against `fg_mask`,
    then classify valid chromatic foreground pixels against `prototypes` (K, 3).
    Returns `(cls_idx, valid_chrom, r, g, b, iou)`.
    """
    h, w = fg_mask.shape
    if semantic_rgb.shape[:2] != (h, w):
        sem_img = Image.fromarray(semantic_rgb[:, :, :3], mode="RGB").resize(
            (w, h), Image.Resampling.BILINEAR
        )
        sem = np.array(sem_img, dtype=np.uint8)
    else:
        sem = semantic_rgb[:, :, :3].astype(np.uint8)

    sem_f = sem.astype(np.float32)
    r, g, b = sem_f[:, :, 0], sem_f[:, :, 1], sem_f[:, :, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    chroma = cmax - cmin

    sem_fg = (cmin < 225.0) | (chroma >= 30.0)
    union = float((fg_mask | sem_fg).sum())
    iou = float((fg_mask & sem_fg).sum()) / union if union > 0.0 else 0.0

    # If slightly misaligned, check bounding-box align fallback when IoU is weak
    if iou < 0.50 and sem_fg.any() and fg_mask.any():
        sy, sx = np.where(sem_fg)
        fy, fx = np.where(fg_mask)
        sb = (int(sx.min()), int(sy.min()), int(sx.max()) + 1, int(sy.max()) + 1)
        fb = (int(fx.min()), int(fy.min()), int(fx.max()) + 1, int(fy.max()) + 1)
        crop = Image.fromarray(sem, mode="RGB").crop(sb).resize(
            (max(1, fb[2] - fb[0]), max(1, fb[3] - fb[1])), Image.Resampling.BILINEAR
        )
        aligned = np.full_like(sem, 255)
        aligned[fb[1] : fb[3], fb[0] : fb[2]] = np.array(crop, dtype=np.uint8)
        al_f = aligned.astype(np.float32)
        al_fg = (al_f.min(axis=2) < 225.0) | ((al_f.max(axis=2) - al_f.min(axis=2)) >= 30.0)
        al_union = float((fg_mask | al_fg).sum())
        al_iou = float((fg_mask & al_fg).sum()) / al_union if al_union > 0.0 else 0.0
        if al_iou > iou + 0.08:
            sem_f = al_f
            r, g, b = sem_f[:, :, 0], sem_f[:, :, 1], sem_f[:, :, 2]
            cmax = np.maximum(np.maximum(r, g), b)
            cmin = np.minimum(np.minimum(r, g), b)
            chroma = cmax - cmin
            iou = al_iou

    diff = sem_f[:, :, None, :] - prototypes[None, None, :, :]
    dist2 = (diff * diff).sum(axis=3)
    cls_idx = np.argmin(dist2, axis=2)
    valid_chrom = fg_mask & (chroma >= 40.0) & (cmin < 210.0)
    return cls_idx, valid_chrom, r, g, b, iou


def _filter_bright_yellow_specks(
    yellow_mask: np.ndarray,
    r: np.ndarray,
    g: np.ndarray,
    b: np.ndarray,
    fg_area: int,
) -> np.ndarray:
    """Reject muddy RED+GREEN blends and tiny isolated JPEG chroma-bleed specks."""
    ym = yellow_mask & (r >= 175.0) & (g >= 175.0) & (b <= 125.0)
    min_accent_px = max(24, int(0.004 * fg_area))
    if not ym.any() or int(ym.sum()) < min_accent_px:
        return np.zeros_like(ym)
    lbl_y, n_y = ndimage.label(ym, structure=np.ones((3, 3), dtype=np.int32))
    if n_y > 0:
        counts = np.bincount(lbl_y.ravel())
        keep_ids = np.where(counts[1:] >= 12)[0] + 1
        ym = np.isin(lbl_y, keep_ids)
        if int(ym.sum()) < min_accent_px:
            return np.zeros_like(ym)
    return ym


def parse_semantic_color_map(
    semantic_rgb: np.ndarray,
    fg_mask: np.ndarray,
    plant_context: dict[str, Any],
    orig_rgba: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, float]:
    """
    Parse a Gemini flat-color semantic map (RED/GREEN/BLUE/YELLOW on #FFFFFF)
    into `(Material_ID, Color_Slot, iou_with_fg)` strictly clamped inside `fg_mask`.
    """
    h, w = fg_mask.shape
    prototypes = np.array(
        [
            [255.0, 0.0, 0.0],    # 0: RED -> stem/wood
            [0.0, 255.0, 0.0],    # 1: GREEN -> foliage
            [0.0, 0.0, 255.0],    # 2: BLUE -> petal
            [255.0, 255.0, 0.0],  # 3: YELLOW -> accent/stamen/tip/berry
        ],
        dtype=np.float32,
    )
    cls_idx, valid_chrom, r, g, b, iou = _align_and_classify_semantic_rgb(
        semantic_rgb, fg_mask, prototypes
    )

    red_mask = valid_chrom & (cls_idx == 0)
    green_mask = valid_chrom & (cls_idx == 1)
    blue_mask = valid_chrom & (cls_idx == 2)
    yellow_raw = valid_chrom & (cls_idx == 3)
    if _is_autumn_foliage_context(plant_context) and not _is_flowering_context(plant_context):
        yellow_mask = np.zeros_like(yellow_raw)
    else:
        yellow_mask = _filter_bright_yellow_specks(yellow_raw, r, g, b, int(fg_mask.sum()))

    orig_rgb = orig_rgba[:, :, :3] if orig_rgba is not None else None
    stem_mat = _stem_material_for_context(plant_context, orig_rgb, red_mask)
    accent_mat = (
        MATERIAL_ID["FRUIT_WAX"]
        if _is_succulent_or_spiny_context(plant_context) and not blue_mask.any()
        else MATERIAL_ID["SPORE_BIOLUM"]
    )
    if _is_succulent_or_spiny_context(plant_context):
        accent_mat = MATERIAL_ID["FRUIT_WAX"]

    mat = np.zeros((h, w), dtype=np.uint8)
    slot = np.zeros((h, w), dtype=np.uint8)

    mat[red_mask] = stem_mat
    slot[red_mask] = COLOR_SLOT["LOCKED"]

    mat[green_mask] = MATERIAL_ID["FOLIAGE_LEAF"]
    slot[green_mask] = COLOR_SLOT["PRIMARY_FOLIAGE"]

    mat[blue_mask] = MATERIAL_ID["PETAL_VELVET"]
    slot[blue_mask] = COLOR_SLOT["PRIMARY_BLOSSOM"]

    mat[yellow_mask] = accent_mat
    slot[yellow_mask] = COLOR_SLOT["SECONDARY_ACCENT"]

    labeled = red_mask | green_mask | blue_mask | yellow_mask
    mat, slot = _fill_unlabeled_fg_nearest(
        mat,
        slot,
        fg_mask,
        labeled,
        default_mat=MATERIAL_ID["FOLIAGE_LEAF"],
        default_slot=COLOR_SLOT["PRIMARY_FOLIAGE"],
    )
    mat[~fg_mask] = MATERIAL_ID["EMPTY"]
    slot[~fg_mask] = COLOR_SLOT["LOCKED"]
    return mat, slot, round(iou, 4)


def heuristic_segment_frame(
    rgba: np.ndarray, plant_context: dict[str, Any]
) -> tuple[np.ndarray, np.ndarray]:
    """
    Deterministic botanical segmentation fallback using CIE L*a*b*, chroma,
    spatial y_norm, and species context.
    """
    h, w = rgba.shape[:2]
    fg_mask = rgba[:, :, 3] >= FG_ALPHA_THRESHOLD
    mat = np.zeros((h, w), dtype=np.uint8)
    slot = np.zeros((h, w), dtype=np.uint8)
    if not fg_mask.any():
        return mat, slot

    rgb = rgba[:, :, :3]
    lab = _rgb_to_cie_lab(rgb.reshape(-1, 3)).reshape(h, w, 3)
    L, a, b = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]
    cmax = rgb.max(axis=2).astype(np.float32)
    cmin = rgb.min(axis=2).astype(np.float32)
    chroma = cmax - cmin
    y_norm = _compute_y_norm(fg_mask)

    is_succulent = _is_succulent_or_spiny_context(plant_context)
    is_autumn = _is_autumn_foliage_context(plant_context)
    is_flower = _is_flowering_context(plant_context)
    ptype = str(plant_context.get("plant_type") or "").lower()

    # 1. Dark ink lines are deferred to nearest interior label
    ink_like = fg_mask & (L < 22.0)

    # 2. Woody bark / stems
    neutral_bark = fg_mask & (~ink_like) & (chroma <= 24.0) & (L < 62.0)
    warm_bark = (
        fg_mask
        & (~ink_like)
        & (L < 55.0)
        & (a >= -2.0)
        & (a <= 24.0)
        & (b >= 2.0)
        & (b <= 34.0)
        & (chroma <= 68.0)
    )
    if ptype in ("tree", "shrub", "bonsai"):
        # Central lower trunk bias
        xs = np.where(fg_mask)[1]
        cx = float(np.median(xs))
        fg_w = float(max(1, int(xs.max()) - int(xs.min()) + 1))
        xx = np.broadcast_to(np.arange(w, dtype=np.float32)[None, :], (h, w))
        trunk_zone = (np.abs(xx - cx) <= 0.16 * fg_w) & (y_norm >= 0.62) & (L < 64.0) & (b < 38.0)
        woody = neutral_bark | warm_bark | (fg_mask & (~ink_like) & trunk_zone)
    else:
        woody = neutral_bark | (warm_bark & (y_norm >= 0.45))

    stem_mat = _stem_material_for_context(plant_context, rgb, woody)

    # 3. Green leaves (always foliage unless herbaceous vertical stem)
    green_leaf = fg_mask & (~ink_like) & (~woody) & (a <= -5.0)

    # 4. Autumn / Golden foliage (e.g., Ginkgo)
    if is_autumn and not is_flower:
        gold_leaf = fg_mask & (~ink_like) & (~woody) & (~green_leaf) & (b >= 16.0) & (L >= 36.0)
        leaf_mask = green_leaf | gold_leaf
        petal_mask = np.zeros((h, w), dtype=bool)
        accent_mask = np.zeros((h, w), dtype=bool)
    elif is_succulent:
        # Bears Paw / Cactus: thick green leaves + reddish/amber claw tips or golden spines
        tip_or_spine = (
            fg_mask
            & (~ink_like)
            & (~woody)
            & (~green_leaf)
            & ((a >= 8.0) | ((b >= 22.0) & (a >= -4.0)))
        )
        leaf_mask = green_leaf | (fg_mask & (~ink_like) & (~woody) & (~tip_or_spine) & (L >= 45.0) & (a < 8.0))
        petal_mask = np.zeros((h, w), dtype=bool)
        accent_mask = tip_or_spine
    else:
        # Flowering shrubs / herbs (e.g., Scarlet Larkspur, Wisteria)
        # Lavender / Violet / Blue blossoms (Wisteria) or Scarlet / Pink / Red blossoms (Larkspur)
        violet_petal = fg_mask & (~ink_like) & (~woody) & (~green_leaf) & ((b <= -5.0) | ((a >= 4.0) & (b <= 10.0) & (L >= 32.0)))
        scarlet_petal = fg_mask & (~ink_like) & (~woody) & (~green_leaf) & (a >= 20.0) & (b >= -4.0)
        white_petal = (
            fg_mask
            & (~ink_like)
            & (~woody)
            & (~green_leaf)
            & (L >= 76.0)
            & (chroma <= 24.0)
            & (y_norm <= 0.78)
            if is_flower
            else np.zeros((h, w), dtype=bool)
        )
        petal_raw = violet_petal | scarlet_petal | white_petal
        # Yellow stamens / centers near petals
        stamen_cand = (
            fg_mask
            & (~ink_like)
            & (~woody)
            & (~green_leaf)
            & (~petal_raw)
            & (b >= 22.0)
            & (L >= 52.0)
            & (a >= -6.0)
            & (a < 26.0)
        )
        if petal_raw.any():
            near_petal = ndimage.binary_dilation(petal_raw, iterations=6)
            accent_mask = stamen_cand & near_petal
            petal_mask = petal_raw
        else:
            accent_mask = stamen_cand
            petal_mask = np.zeros((h, w), dtype=bool)
        leaf_mask = green_leaf | (fg_mask & (~ink_like) & (~woody) & (~petal_mask) & (~accent_mask) & (a < 6.0))

    mat[woody] = stem_mat
    slot[woody] = COLOR_SLOT["LOCKED"]

    mat[leaf_mask] = MATERIAL_ID["FOLIAGE_LEAF"]
    slot[leaf_mask] = COLOR_SLOT["PRIMARY_FOLIAGE"]

    mat[petal_mask] = MATERIAL_ID["PETAL_VELVET"]
    slot[petal_mask] = COLOR_SLOT["PRIMARY_BLOSSOM"]

    if accent_mask.any():
        accent_mat = MATERIAL_ID["FRUIT_WAX"] if is_succulent else MATERIAL_ID["SPORE_BIOLUM"]
        mat[accent_mask] = accent_mat
        slot[accent_mask] = COLOR_SLOT["SECONDARY_ACCENT"]

    labeled = woody | leaf_mask | petal_mask | accent_mask
    mat, slot = _fill_unlabeled_fg_nearest(mat, slot, fg_mask, labeled)
    mat[~fg_mask] = MATERIAL_ID["EMPTY"]
    slot[~fg_mask] = COLOR_SLOT["LOCKED"]
    return mat, slot


# ---------------------------------------------------------------------------
# F0 Appearance Model & 36-Frame Propagation + Joint-Bilateral Edge Snapping
# ---------------------------------------------------------------------------


def _extract_class_prototypes(
    f0_rgba: np.ndarray,
    f0_mat: np.ndarray,
    f0_slot: np.ndarray,
) -> list[dict[str, Any]]:
    """
    Build multi-centroid `(L, a, b, y_norm)` appearance prototypes per `(mat_id, slot_id)`
    observed in F0, excluding dark ink outlines when interior pixels are available.
    """
    h, w = f0_mat.shape
    fg = f0_rgba[:, :, 3] >= FG_ALPHA_THRESHOLD
    fg_core = f0_rgba[:, :, 3] >= 120
    lab = _rgb_to_cie_lab(f0_rgba[:, :, :3].reshape(-1, 3)).reshape(h, w, 3)
    y_norm = _compute_y_norm(fg)

    pairs = sorted({(int(m), int(s)) for m, s in zip(f0_mat[fg], f0_slot[fg]) if m > 0})
    classes: list[dict[str, Any]] = []
    for mat_id, slot_id in pairs:
        cls_mask = fg & (f0_mat == mat_id) & (f0_slot == slot_id)
        eroded = ndimage.binary_erosion(cls_mask, structure=np.ones((3, 3), dtype=bool))
        core_cls = eroded if int(eroded.sum()) >= 24 else cls_mask
        interior = core_cls & fg_core & (lab[:, :, 0] >= 24.0)
        sample_mask = interior if int(interior.sum()) >= 24 else core_cls
        feats = np.column_stack(
            [
                lab[:, :, 0][sample_mask],
                lab[:, :, 1][sample_mask],
                lab[:, :, 2][sample_mask],
                y_norm[sample_mask] * 35.0,
            ]
        )
        # Quantile-stratified sub-centroids (captures highlight / midtone / shadow washes)
        if len(feats) >= 60:
            order = np.argsort(feats[:, 0])
            splits = np.array_split(feats[order], 4)
            centroids = np.array([sp.mean(axis=0) for sp in splits if len(sp) > 0], dtype=np.float32)
        else:
            centroids = feats.mean(axis=0, keepdims=True).astype(np.float32)
        stds = np.maximum(feats.std(axis=0), np.array([10.0, 8.0, 8.0, 12.0])).astype(np.float32)
        classes.append(
            {
                "mat_id": mat_id,
                "slot_id": slot_id,
                "centroids": centroids,
                "stds": stds,
                "prior": float(cls_mask.sum()) / float(max(1, int(fg.sum()))),
            }
        )
    return classes


def _compute_appearance_probs(
    lab: np.ndarray, y_norm: np.ndarray, fg_mask: np.ndarray, classes: list[dict[str, Any]]
) -> np.ndarray:
    """Evaluate per-pixel softmax probabilities across F0 `(mat_id, slot_id)` classes."""
    h, w = fg_mask.shape
    num_cls = len(classes)
    if num_cls == 0:
        return np.zeros((h, w, 0), dtype=np.float32)
    if num_cls == 1:
        probs = np.zeros((h, w, 1), dtype=np.float32)
        probs[fg_mask, 0] = 1.0
        return probs

    feat = np.stack([lab[:, :, 0], lab[:, :, 1], lab[:, :, 2], y_norm * 35.0], axis=-1).astype(np.float32)
    fg_feat = feat[fg_mask]
    logits = np.empty((len(fg_feat), num_cls), dtype=np.float32)
    for ci, cls in enumerate(classes):
        centroids = cls["centroids"]
        stds = cls["stds"]
        # Minimum normalized distance across class sub-centroids
        diff = (fg_feat[:, None, :] - centroids[None, :, :]) / stds[None, None, :]
        d2 = (diff * diff).sum(axis=2).min(axis=1)
        logits[:, ci] = -0.5 * d2 + 0.50 * float(np.log(max(cls["prior"], 1e-4)))

    logits -= logits.max(axis=1, keepdims=True)
    exp_l = np.exp(np.clip(logits, -20.0, 0.0))
    fg_probs = exp_l / np.maximum(exp_l.sum(axis=1, keepdims=True), 1e-6)

    probs = np.zeros((h, w, num_cls), dtype=np.float32)
    probs[fg_mask] = fg_probs
    return probs


def _estimate_band_horizontal_flow(
    f0_rgb: np.ndarray, f1_rgb: np.ndarray, fg0: np.ndarray, fg1: np.ndarray, max_shift: int = 20
) -> np.ndarray:
    """
    Estimate smooth per-row horizontal displacement `dx(y)` in pixels from `f0` to `f1`
    over foreground vertical bands (supports rotating canopy + stationary central root).
    """
    h, w = fg0.shape
    fg = fg0 | fg1
    ys, xs = np.where(fg)
    if len(xs) < 64:
        return np.zeros(h, dtype=np.float32)

    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    fg_h, fg_w = y1 - y0, x1 - x0
    if fg_h < 12 or fg_w < 16:
        return np.zeros(h, dtype=np.float32)

    a = f0_rgb.astype(np.float32)
    b = f1_rgb.astype(np.float32)
    ga = np.zeros_like(a)
    gb = np.zeros_like(b)
    ga[:, 1:, :] = (a[:, 1:, :] - a[:, :-1, :]) * 1.4
    gb[:, 1:, :] = (b[:, 1:, :] - b[:, :-1, :]) * 1.4
    fa = np.concatenate([a * 0.65, ga * 0.35], axis=2)
    fb = np.concatenate([b * 0.65, gb * 0.35], axis=2)

    cx0 = max(0, x0 + int(0.08 * fg_w))
    cx1 = min(w, x1 - int(0.08 * fg_w))
    if cx1 - cx0 < 2 * max_shift + 8:
        cx0, cx1 = max(0, x0), min(w, x1)
    if cx1 - cx0 < 12:
        return np.zeros(h, dtype=np.float32)

    n_bands = min(8, max(2, fg_h // 24))
    edges = np.linspace(y0, y1, n_bands + 1, dtype=int)
    band_centers: list[float] = []
    band_dxs: list[float] = []
    shifts = list(range(-max_shift, max_shift + 1))

    for bi in range(n_bands):
        r0, r1 = int(edges[bi]), int(edges[bi + 1])
        if r1 - r0 < 4:
            continue
        pa = fa[r0:r1, cx0:cx1]
        pb = fb[r0:r1, cx0:cx1]
        bw = pa.shape[1]
        ms = min(max_shift, max(2, bw // 4))
        sub_shifts = [s for s in shifts if -ms <= s <= ms]
        costs = np.empty(len(sub_shifts), dtype=np.float64)
        for si, s in enumerate(sub_shifts):
            if s < 0:
                k = -s
                costs[si] = float(np.abs(pa[:, k:, :] - pb[:, : bw - k, :]).mean())
            elif s > 0:
                costs[si] = float(np.abs(pa[:, : bw - s, :] - pb[:, s:, :]).mean())
            else:
                costs[si] = float(np.abs(pa - pb).mean())
        best_i = int(np.argmin(costs))
        dx_val = float(sub_shifts[best_i])
        band_centers.append(0.5 * (r0 + r1))
        band_dxs.append(dx_val)

    if not band_dxs:
        return np.zeros(h, dtype=np.float32)

    y_coords = np.arange(h, dtype=np.float32)
    dx_curve = np.interp(y_coords, np.array(band_centers, dtype=np.float32), np.array(band_dxs, dtype=np.float32))
    return ndimage.gaussian_filter1d(dx_curve, sigma=max(6.0, fg_h * 0.06)).astype(np.float32)


def _warp_probs_horizontal(probs: np.ndarray, dx_y: np.ndarray, target_fg: np.ndarray) -> np.ndarray:
    """Warp `(H, W, C)` probabilities by horizontal row shift `dx(y)` and mask by `target_fg`."""
    h, w, c = probs.shape
    yy = np.broadcast_to(np.arange(h, dtype=np.float32)[:, None], (h, w))
    xx = np.broadcast_to(np.arange(w, dtype=np.float32)[None, :], (h, w))
    src_x = np.clip(xx - dx_y[:, None], 0.0, float(w - 1))
    x0 = np.floor(src_x).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    wx = (src_x - x0)[:, :, None]
    warped = probs[yy.astype(np.int32), x0] * (1.0 - wx) + probs[yy.astype(np.int32), x1] * wx
    # Small spatial blur relaxes strict 2D projection under 3D parallax
    for ci in range(c):
        warped[:, :, ci] = ndimage.gaussian_filter(warped[:, :, ci], sigma=1.2)
    warped[~target_fg] = 0.0
    s = warped.sum(axis=2, keepdims=True)
    valid = target_fg & (s[:, :, 0] > 1e-4)
    warped[valid] = warped[valid] / s[valid]
    return warped


def _joint_bilateral_refine_probs(
    probs: np.ndarray,
    lab: np.ndarray,
    fg_mask: np.ndarray,
    radius: int = 2,
    sigma_l: float = 16.0,
    sigma_ab: float = 18.0,
    sigma_spatial: float = 1.8,
    passes: int = 2,
) -> np.ndarray:
    """
    Fast vectorized joint-bilateral refinement guided by grayscale luminance `L` and
    mild CIE `a,b` chroma so label boundaries snap cleanly to fine branches and petal edges.
    """
    h, w, c = probs.shape
    if c <= 1 or not fg_mask.any():
        return probs

    # Pad arrays so shifted slice indexing has zero wraparound
    pad = radius
    lab_p = np.pad(lab.astype(np.float32), ((pad, pad), (pad, pad), (0, 0)), mode="edge")
    fg_p = np.pad(fg_mask.astype(np.float32), ((pad, pad), (pad, pad)), mode="constant", constant_values=0.0)
    # Suppress direct self-weight of dark ink lines so ink adopts surrounding non-ink material
    ink_suppress = np.where(lab_p[:, :, 0] < 22.0, 0.15, 1.0) * fg_p

    cur = probs.copy()
    inv_2l = 1.0 / (2.0 * sigma_l * sigma_l)
    inv_2ab = 1.0 / (2.0 * sigma_ab * sigma_ab)
    inv_2s = 1.0 / (2.0 * sigma_spatial * sigma_spatial)

    L0 = lab[:, :, 0]
    a0 = lab[:, :, 1]
    b0 = lab[:, :, 2]

    for _ in range(passes):
        cur_p = np.pad(cur, ((pad, pad), (pad, pad), (0, 0)), mode="constant", constant_values=0.0)
        acc = np.zeros_like(cur)
        wsum = np.zeros((h, w), dtype=np.float32)

        for dy in range(-radius, radius + 1):
            y_slice = slice(pad + dy, pad + dy + h)
            for dx in range(-radius, radius + 1):
                x_slice = slice(pad + dx, pad + dx + w)
                sp_w = float(np.exp(-(dy * dy + dx * dx) * inv_2s))
                dL = lab_p[y_slice, x_slice, 0] - L0
                da = lab_p[y_slice, x_slice, 1] - a0
                db = lab_p[y_slice, x_slice, 2] - b0
                wt = sp_w * ink_suppress[y_slice, x_slice] * np.exp(
                    -(dL * dL) * inv_2l - (da * da + db * db) * inv_2ab
                )
                acc += cur_p[y_slice, x_slice] * wt[:, :, None]
                wsum += wt

        good = fg_mask & (wsum > 1e-6)
        nxt = np.zeros_like(cur)
        nxt[good] = acc[good] / wsum[good, None]
        # Preserve original probability where neighborhood had zero valid weight
        fallback = fg_mask & (~good)
        nxt[fallback] = cur[fallback]
        cur = nxt

    return cur


def propagate_labels_36_frames(
    frames_rgba: np.ndarray,
    f0_idx: int,
    f0_mat: np.ndarray,
    f0_slot: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Propagate `(Material_ID, Color_Slot)` from F0 across all `N` frames using:
      1. Bi-directional horizontal foreground flow around F0
      2. F0 CIE L*a*b* + y_norm appearance likelihood
      3. Grayscale/Lab joint-bilateral edge snapping
    """
    n_frames, h, w, _ = frames_rgba.shape
    f0 = int(f0_idx) % n_frames
    classes = _extract_class_prototypes(frames_rgba[f0], f0_mat, f0_slot)

    mats = np.zeros((n_frames, h, w), dtype=np.uint8)
    slots = np.zeros((n_frames, h, w), dtype=np.uint8)
    if not classes:
        return mats, slots

    cls_mats = np.array([c["mat_id"] for c in classes], dtype=np.uint8)
    cls_slots = np.array([c["slot_id"] for c in classes], dtype=np.uint8)
    num_cls = len(classes)

    fgs = frames_rgba[:, :, :, 3] >= FG_ALPHA_THRESHOLD
    labs = np.empty((n_frames, h, w, 3), dtype=np.float32)
    y_norms = np.empty((n_frames, h, w), dtype=np.float32)
    app_probs = np.empty((n_frames, h, w, num_cls), dtype=np.float32)

    for t in range(n_frames):
        labs[t] = _rgb_to_cie_lab(frames_rgba[t, :, :, :3].reshape(-1, 3)).reshape(h, w, 3)
        y_norms[t] = _compute_y_norm(fgs[t])
        app_probs[t] = _compute_appearance_probs(labs[t], y_norms[t], fgs[t], classes)

    # F0 exact one-hot initialization
    probs_all = np.zeros((n_frames, h, w, num_cls), dtype=np.float32)
    for ci, c in enumerate(classes):
        mask = fgs[f0] & (f0_mat == c["mat_id"]) & (f0_slot == c["slot_id"])
        probs_all[f0, mask, ci] = 1.0

    # Bi-directional sequential flow propagation around F0 (0->180 and 0->-180)
    half_steps = n_frames // 2
    for direction in (1, -1):
        prev_idx = f0
        for step in range(1, half_steps + 1):
            if direction == -1 and n_frames % 2 == 0 and step == half_steps:
                # 180-deg frame already reached from +1 direction; blend both priors!
                cur_idx = (f0 - step) % n_frames
                dx_y = _estimate_band_horizontal_flow(
                    frames_rgba[prev_idx, :, :, :3],
                    frames_rgba[cur_idx, :, :, :3],
                    fgs[prev_idx],
                    fgs[cur_idx],
                )
                warped_rev = _warp_probs_horizontal(probs_all[prev_idx], dx_y, fgs[cur_idx])
                blended = 0.5 * probs_all[cur_idx] + 0.5 * (0.45 * warped_rev + 0.55 * app_probs[cur_idx])
                probs_all[cur_idx] = _joint_bilateral_refine_probs(blended, labs[cur_idx], fgs[cur_idx])
                break

            cur_idx = (f0 + direction * step) % n_frames
            dx_y = _estimate_band_horizontal_flow(
                frames_rgba[prev_idx, :, :, :3],
                frames_rgba[cur_idx, :, :, :3],
                fgs[prev_idx],
                fgs[cur_idx],
            )
            warped = _warp_probs_horizontal(probs_all[prev_idx], dx_y, fgs[cur_idx])
            # Decay flow prior slightly further from F0 so newly revealed rear foliage relies on Lab+y_norm
            flow_weight = float(max(0.22, 0.55 - 0.015 * step))
            has_warped = warped.sum(axis=2, keepdims=True) > 1e-4
            fused = np.where(
                has_warped,
                flow_weight * warped + (1.0 - flow_weight) * app_probs[cur_idx],
                app_probs[cur_idx],
            )
            # Dark ink pixels should follow spatial/bilateral neighbors rather than black Lab score
            ink_px = fgs[cur_idx] & (labs[cur_idx, :, :, 0] < 22.0)
            if ink_px.any() and has_warped.any():
                fused[ink_px] = np.where(has_warped[ink_px], warped[ink_px], app_probs[cur_idx][ink_px])
            probs_all[cur_idx] = _joint_bilateral_refine_probs(fused, labs[cur_idx], fgs[cur_idx])
            prev_idx = cur_idx

    # Refine F0 lightly as well only to remove isolated single-pixel salt/pepper while preserving F0 fidelity
    probs_all[f0] = _joint_bilateral_refine_probs(probs_all[f0], labs[f0], fgs[f0], radius=1, passes=1)

    for t in range(n_frames):
        best = np.argmax(probs_all[t], axis=2)
        fg = fgs[t]
        mats[t, fg] = cls_mats[best[fg]]
        slots[t, fg] = cls_slots[best[fg]]
        mats[t, ~fg] = MATERIAL_ID["EMPTY"]
        slots[t, ~fg] = COLOR_SLOT["LOCKED"]

    return mats, slots


# ---------------------------------------------------------------------------
# Channel B (Translucency & Ink Protect) & Channel A (Soul Glow)
# ---------------------------------------------------------------------------


def compute_translucency_ink_b(
    rgb_u8: np.ndarray,
    mat_id: np.ndarray,
    fg_mask: np.ndarray,
    alpha_u8: np.ndarray | None = None,
) -> np.ndarray:
    """
    Compute scalar `B` channel (0..255):
      - Dark watercolor ink outlines (low L + morphological black-hat ridge): pressed to 0..28
      - Bright interior watercolor washes on leaves/petals: 150..245
      - Wood bark: 0..35
    Strictly scalar optical weight (NEVER 2D SDF pillow normals).
    """
    h, w = fg_mask.shape
    if alpha_u8 is not None:
        comp_rgb = composite_on_white(np.dstack([rgb_u8[:, :, :3], alpha_u8]))
    else:
        comp_rgb = np.where(fg_mask[:, :, None], rgb_u8[:, :, :3], np.uint8(255))
    lab = _rgb_to_cie_lab(comp_rgb.reshape(-1, 3)).reshape(h, w, 3)
    L = lab[:, :, 0].astype(np.float32)
    L[~fg_mask] = 100.0

    # Morphological black-hat dark ridge detector (captures thin dark ink strokes)
    L_closed = ndimage.grey_closing(L, size=(5, 5))
    blackhat = np.maximum(L_closed - L, 0.0)

    w_dark = np.clip((32.0 - L) / 16.0, 0.0, 1.0)
    w_ridge = np.clip((blackhat - 7.0) / 14.0, 0.0, 1.0) * np.clip((58.0 - L) / 28.0, 0.0, 1.0)
    ink_w = np.maximum(w_dark, w_ridge)

    # Material base translucency
    base_b = np.zeros((h, w), dtype=np.float32)
    is_wood = (
        (mat_id == MATERIAL_ID["WOOD_BARK"])
        | (mat_id == MATERIAL_ID["LEATHER"])
        | (mat_id == MATERIAL_ID["STONE"])
        | (mat_id == MATERIAL_ID["METAL_GOLD_SILVER"])
    )
    is_stem = mat_id == MATERIAL_ID["TENDER_STEM"]
    is_leaf = mat_id == MATERIAL_ID["FOLIAGE_LEAF"]
    is_petal = (
        (mat_id == MATERIAL_ID["PETAL_VELVET"])
        | (mat_id == MATERIAL_ID["FABRIC_SHEER"])
        | (mat_id == MATERIAL_ID["PAPER_LANTERN"])
    )
    is_wax_or_spore = (
        (mat_id == MATERIAL_ID["FRUIT_WAX"])
        | (mat_id == MATERIAL_ID["SPORE_BIOLUM"])
        | (mat_id == MATERIAL_ID["JADE_GEM"])
    )
    is_ceramic_or_cotton = (
        (mat_id == MATERIAL_ID["CERAMIC"])
        | (mat_id == MATERIAL_ID["FABRIC_COTTON"])
        | (mat_id == MATERIAL_ID["EYE_SCLERA"])
    )
    is_moss_or_skin = (
        (mat_id == MATERIAL_ID["MOSS"])
        | (mat_id == MATERIAL_ID["HUMAN_SKIN"])
        | (mat_id == MATERIAL_ID["FABRIC_SILK"])
    )
    is_other_fg = (
        fg_mask
        & (~is_wood)
        & (~is_stem)
        & (~is_leaf)
        & (~is_petal)
        & (~is_wax_or_spore)
        & (~is_ceramic_or_cotton)
        & (~is_moss_or_skin)
    )

    base_b[is_wood] = np.clip(10.0 + 0.30 * L[is_wood], 0.0, 35.0)
    base_b[is_stem] = np.clip(45.0 + 0.55 * L[is_stem], 45.0, 95.0)
    base_b[is_leaf] = np.clip(120.0 + 1.35 * L[is_leaf], 125.0, 240.0)
    base_b[is_petal] = np.clip(145.0 + 1.15 * L[is_petal], 155.0, 244.0)
    base_b[is_wax_or_spore] = np.clip(110.0 + 1.15 * L[is_wax_or_spore], 115.0, 220.0)
    base_b[is_ceramic_or_cotton] = np.clip(32.0 + 0.48 * L[is_ceramic_or_cotton], 32.0, 88.0)
    base_b[is_moss_or_skin] = np.clip(82.0 + 0.92 * L[is_moss_or_skin], 85.0, 178.0)
    base_b[is_other_fg] = np.clip(90.0 + 1.0 * L[is_other_fg], 90.0, 190.0)

    ink_target = np.clip(L * 0.65, 0.0, 24.0)
    b_out = base_b * (1.0 - ink_w) + ink_target * ink_w
    b_out[~fg_mask] = 0.0
    b_u8 = np.clip(np.round(b_out / 4.0) * 4.0, 0, 252).astype(np.uint8)
    b_u8[~fg_mask] = 0
    return b_u8


def compute_soul_glow_a(
    rgb_u8: np.ndarray,
    mat_id: np.ndarray,
    fg_mask: np.ndarray,
    y_norm: np.ndarray,
    has_floral_accent: bool,
) -> np.ndarray:
    """
    Compute `A` channel (Soul_Glow 0..255):
      - 0 on wood bark & empty
      - 160..255 soft focal glow on blossoms, stamens, and succulent tips
      - 35..90 gentle upper-canopy glow for flowerless autumn trees (e.g. Ginkgo)
    """
    h, w = fg_mask.shape
    lab = _rgb_to_cie_lab(rgb_u8.reshape(-1, 3)).reshape(h, w, 3)
    L = lab[:, :, 0].astype(np.float32)

    glow = np.zeros((h, w), dtype=np.float32)
    is_petal = mat_id == MATERIAL_ID["PETAL_VELVET"]
    is_accent = (mat_id == MATERIAL_ID["FRUIT_WAX"]) | (mat_id == MATERIAL_ID["SPORE_BIOLUM"])
    is_leaf = mat_id == MATERIAL_ID["FOLIAGE_LEAF"]

    if is_petal.any():
        glow[is_petal] = np.clip(165.0 + 0.70 * L[is_petal], 160.0, 235.0)
    if is_accent.any():
        glow[is_accent] = np.clip(185.0 + 0.75 * L[is_accent], 185.0, 255.0)

    if (not has_floral_accent) and is_leaf.any():
        canopy = np.clip((0.86 - y_norm) / 0.76, 0.0, 1.0) * np.clip((L - 28.0) / 55.0, 0.20, 1.0)
        leaf_glow = np.where(canopy > 0.05, 36.0 + 52.0 * canopy, 0.0)
        glow[is_leaf] = np.clip(leaf_glow[is_leaf], 0.0, 88.0)

    # Gentle spatial softening while clamping wood bark and empty strictly to 0
    if glow.max() > 0.0:
        glow = ndimage.gaussian_filter(glow, sigma=1.1)
        if is_petal.any():
            glow[is_petal] = np.clip(glow[is_petal], 160.0, 252.0)
        if is_accent.any():
            glow[is_accent] = np.clip(glow[is_accent], 176.0, 252.0)
        if (not has_floral_accent) and is_leaf.any():
            canopy = np.clip((0.86 - y_norm) / 0.76, 0.0, 1.0)
            upper = is_leaf & (canopy > 0.15)
            glow[upper] = np.clip(glow[upper], 36.0, 88.0)
            glow[is_leaf & (~upper)] = np.clip(glow[is_leaf & (~upper)], 0.0, 88.0)

    no_glow = (~fg_mask) | (mat_id == MATERIAL_ID["WOOD_BARK"]) | (mat_id == MATERIAL_ID["TENDER_STEM"])
    glow[no_glow] = 0.0
    a_u8 = np.clip(np.round(glow / 4.0) * 4.0, 0, 252).astype(np.uint8)
    a_u8[no_glow] = 0
    return a_u8


# ---------------------------------------------------------------------------
# Half-Resolution Downscaling & Per-Cell 2px Dilation
# ---------------------------------------------------------------------------


def _downscale_b_preserve_ink(b_full: np.ndarray, fg_full: np.ndarray, surf_w: int, surf_h: int) -> np.ndarray:
    """Downscale scalar `B` while preserving thin dark ink-protect lines (`B <= 28`)."""
    h, w = b_full.shape
    if h == surf_h * 2 and w == surf_w * 2:
        b_blocks = b_full.reshape(surf_h, 2, surf_w, 2)
        fg_blocks = fg_full.reshape(surf_h, 2, surf_w, 2)
        b_min = b_blocks.min(axis=(1, 3))
        ink_in_block = fg_blocks.any(axis=(1, 3)) & (b_min <= 28)
        fg_sum = fg_blocks.sum(axis=(1, 3))
        b_fg_sum = np.where(fg_blocks, b_blocks, 0).sum(axis=(1, 3))
        b_mean = np.where(fg_sum > 0, np.round(b_fg_sum / np.maximum(fg_sum, 1)), 0).astype(np.uint8)
        return np.where(ink_in_block, b_min, b_mean).astype(np.uint8)
    return np.array(
        Image.fromarray(b_full, mode="L").resize((surf_w, surf_h), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )


def downscale_and_dilate_cell(
    mat_full: np.ndarray,
    slot_full: np.ndarray,
    b_full: np.ndarray,
    a_full: np.ndarray,
    surf_w: int,
    surf_h: int,
    dilation_px: int = 2,
    zero_glow_material_ids: Sequence[int] | AbstractSet[int] = (MATERIAL_ID["WOOD_BARK"],),
) -> np.ndarray:
    """
    Downscale one cell to `(surf_h, surf_w)` using STRICT NEAREST for `R` & `G`,
    and apply `dilation_px` nearest-value morphological foreground dilation
    STRICTLY clamped inside this cell (zero cross-cell bleed).
    """
    r_half = np.array(
        Image.fromarray(mat_full.astype(np.uint8), mode="L").resize((surf_w, surf_h), Image.Resampling.NEAREST),
        dtype=np.uint8,
    )
    g_half = np.array(
        Image.fromarray(slot_full.astype(np.uint8), mode="L").resize((surf_w, surf_h), Image.Resampling.NEAREST),
        dtype=np.uint8,
    )
    fg_full = mat_full > MATERIAL_ID["EMPTY"]
    b_half = _downscale_b_preserve_ink(b_full, fg_full, surf_w, surf_h)
    a_half = np.array(
        Image.fromarray(a_full.astype(np.uint8), mode="L").resize((surf_w, surf_h), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )

    fg_half = r_half > MATERIAL_ID["EMPTY"]
    b_half[~fg_half] = 0
    a_half[~fg_half] = 0
    for zg_id in zero_glow_material_ids:
        a_half[r_half == int(zg_id)] = 0

    if dilation_px > 0 and fg_half.any():
        dilated_fg = ndimage.binary_dilation(
            fg_half, structure=np.ones((3, 3), dtype=bool), iterations=int(dilation_px)
        )
        _, (ny, nx) = ndimage.distance_transform_edt(~fg_half, return_indices=True)
        fill = dilated_fg & (~fg_half)
        if fill.any():
            r_half[fill] = r_half[ny[fill], nx[fill]]
            g_half[fill] = g_half[ny[fill], nx[fill]]
            b_half[fill] = b_half[ny[fill], nx[fill]]
            a_half[fill] = a_half[ny[fill], nx[fill]]

    return np.stack([r_half, g_half, b_half, a_half], axis=-1).astype(np.uint8)


def pack_surface_atlas(cells_rgba: list[np.ndarray], hframes: int = 6, vframes: int = 6) -> np.ndarray:
    """Pack per-cell half-res RGBA arrays into `(vframes*surf_h, hframes*surf_w, 4)`."""
    if not cells_rgba:
        raise ValueError("cells_rgba cannot be empty")
    surf_h, surf_w = cells_rgba[0].shape[:2]
    atlas = np.zeros((vframes * surf_h, hframes * surf_w, 4), dtype=np.uint8)
    for idx, cell in enumerate(cells_rgba):
        row = idx // hframes
        col = idx % hframes
        atlas[row * surf_h : (row + 1) * surf_h, col * surf_w : (col + 1) * surf_w] = cell
    return atlas


# ---------------------------------------------------------------------------
# Visual QA Sheet (`surface_preview_sheet.jpg`)
# ---------------------------------------------------------------------------


def _colorize_ids(ids: np.ndarray, palette: dict[int, tuple[int, int, int]]) -> np.ndarray:
    h, w = ids.shape
    out = np.full((h, w, 3), (26, 28, 32), dtype=np.uint8)
    for val in np.unique(ids):
        iv = int(val)
        color = palette.get(iv, ((iv * 67) % 200 + 40, (iv * 131) % 200 + 40, (iv * 197) % 200 + 40))
        out[ids == iv] = color
    return out


def _render_b_a_panel(surf_cell: np.ndarray) -> np.ndarray:
    """Render B (cyan translucency + crimson ink-protect lines) & A (golden soul glow)."""
    r = surf_cell[:, :, 0]
    b = surf_cell[:, :, 2].astype(np.float32)
    a = surf_cell[:, :, 3].astype(np.float32)
    fg = r > 0

    panel = np.full((surf_cell.shape[0], surf_cell.shape[1], 3), (24, 26, 30), dtype=np.float32)
    # Translucency in cool cyan-blue
    panel[fg, 0] = 35.0 + 0.35 * b[fg]
    panel[fg, 1] = 45.0 + 0.72 * b[fg]
    panel[fg, 2] = 60.0 + 0.76 * b[fg]

    # Highlight protected dark ink lines (B <= 28 inside foreground)
    ink = fg & (b <= 28.0)
    panel[ink] = np.array([220.0, 50.0, 75.0], dtype=np.float32)

    # Overlay Soul_Glow (A) as warm amber-gold glow
    glow_n = a / 255.0
    panel[fg, 0] = np.clip(panel[fg, 0] + 190.0 * glow_n[fg], 0, 255)
    panel[fg, 1] = np.clip(panel[fg, 1] + 150.0 * glow_n[fg], 0, 255)
    panel[fg, 2] = np.clip(panel[fg, 2] * (1.0 - 0.55 * glow_n[fg]) + 35.0 * glow_n[fg], 0, 255)
    return np.clip(np.round(panel), 0, 255).astype(np.uint8)


def save_surface_preview_sheet(
    frames_rgba: np.ndarray,
    surf_cells: list[np.ndarray],
    f0_idx: int,
    out_jpg: Path,
    plant_label: str,
    backend_name: str,
    legend_text: str | None = None,
    profile_name: str | None = None,
) -> Path:
    """
    Generate 4-panel visual QA sheet (`Original | R Material | G Slot | B Ink/Translucency & A Glow`)
    across 6 angles (`0, 60, 120, 180, 240, 300 deg`).
    """
    n_frames = len(frames_rgba)
    surf_h, surf_w = surf_cells[0].shape[:2]
    angles = (0, 60, 120, 180, 240, 300)
    indices = [(int(f0_idx) + round(deg * n_frames / 360.0)) % n_frames for deg in angles]

    header_h = 44
    row_label_w = 150
    panel_w = row_label_w + len(angles) * surf_w
    panel_h = header_h + 4 * surf_h
    canvas = Image.new("RGB", (panel_w, panel_h), (24, 26, 30))
    draw = ImageDraw.Draw(canvas)

    prof_tag = f" | profile={profile_name}" if profile_name else ""
    draw.text((12, 8), f"{plant_label} | backend={backend_name}{prof_tag} | 4-panel Surface QA", fill=(240, 240, 232))
    draw.text(
        (12, 24),
        legend_text or "R: Brown=Bark Green=Leaf Pink=Petal Gold=Wax Cyan=Spore | B+A: Red=InkProtect Cyan=Trans Gold=Glow",
        fill=(185, 190, 198),
    )

    row_titles = [
        "1. Original",
        "2. R Material",
        "3. G Slot",
        "4. B Ink/Trans + A Glow",
    ]
    for r_i, title in enumerate(row_titles):
        ry = header_h + r_i * surf_h
        draw.text((10, ry + surf_h // 2 - 6), title, fill=(225, 225, 215))

    for c_i, (deg, f_idx) in enumerate(zip(angles, indices)):
        cx = row_label_w + c_i * surf_w
        # Original composited on light studio card
        orig_comp = composite_on_white(frames_rgba[f_idx])
        orig_half = Image.fromarray(orig_comp, mode="RGB").resize((surf_w, surf_h), Image.Resampling.LANCZOS)
        surf_cell = surf_cells[f_idx]
        fg_cell = surf_cell[:, :, 0] > 0
        mat_rgb = Image.fromarray(_colorize_ids(surf_cell[:, :, 0], MATERIAL_PREVIEW_RGB), mode="RGB")
        slot_arr = _colorize_ids(surf_cell[:, :, 1], SLOT_PREVIEW_RGB)
        slot_arr[~fg_cell] = (26, 28, 32)
        slot_rgb = Image.fromarray(slot_arr, mode="RGB")
        ba_rgb = Image.fromarray(_render_b_a_panel(surf_cell), mode="RGB")

        canvas.paste(orig_half, (cx, header_h))
        canvas.paste(mat_rgb, (cx, header_h + surf_h))
        canvas.paste(slot_rgb, (cx, header_h + 2 * surf_h))
        canvas.paste(ba_rgb, (cx, header_h + 3 * surf_h))
        draw.text((cx + 6, header_h + 4), f"{deg}deg (F{f_idx:02d})", fill=(30, 30, 30))

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_jpg, quality=92)
    return out_jpg


# ---------------------------------------------------------------------------
# Declarative SurfaceProfile Architecture & Registry
# ---------------------------------------------------------------------------


def _clamp_soul_glow_u8(
    glow: np.ndarray,
    fg_mask: np.ndarray,
    mat_id: np.ndarray,
    zero_glow_material_ids: AbstractSet[int],
) -> np.ndarray:
    """Quantize Soul_Glow to 0..252 (step 4) and strictly zero-clamp forbidden materials."""
    no_glow = ~fg_mask
    for zg_id in zero_glow_material_ids:
        no_glow = no_glow | (mat_id == int(zg_id))
    glow = glow.copy()
    glow[no_glow] = 0.0
    a_u8 = np.clip(np.round(glow / 4.0) * 4.0, 0, 252).astype(np.uint8)
    a_u8[no_glow] = 0
    return a_u8


class SurfaceProfile(ABC):
    """Declarative domain profile encapsulating context, prompts, parsing, heuristics, and optical rules."""

    name: str = "base"
    label: str = "Base"
    description: str = ""
    default_material_id: int = MATERIAL_ID["FOLIAGE_LEAF"]
    default_slot_id: int = COLOR_SLOT["PRIMARY_FOLIAGE"]
    zero_glow_material_ids: frozenset[int] = frozenset({MATERIAL_ID["WOOD_BARK"]})
    preview_legend: str = ""
    slot_labels: dict[int, str] = {}

    def load_context(
        self,
        asset_dir: Path,
        meta: dict[str, Any],
        manifest_path: Path | None = None,
    ) -> dict[str, Any]:
        return load_asset_context(asset_dir, meta, manifest_path=manifest_path, default_asset_type=self.name)

    @abstractmethod
    def build_gemini_prompt(self, context: dict[str, Any]) -> str:
        """Build the F0 flat-color semantic segmentation prompt for Gemini."""

    @abstractmethod
    def parse_semantic_map(
        self,
        semantic_rgb: np.ndarray,
        fg_mask: np.ndarray,
        context: dict[str, Any],
        orig_rgba: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float]:
        """Parse Gemini semantic RGB image into `(Material_ID, Color_Slot, iou)`."""

    @abstractmethod
    def heuristic_segment(
        self,
        rgba: np.ndarray,
        context: dict[str, Any],
    ) -> tuple[np.ndarray, np.ndarray]:
        """Deterministic offline CIE Lab segmentation fallback."""

    @abstractmethod
    def compute_soul_glow(
        self,
        rgb_u8: np.ndarray,
        mat_id: np.ndarray,
        fg_mask: np.ndarray,
        y_norm: np.ndarray,
        *,
        context: dict[str, Any],
        has_accent: bool | None = None,
    ) -> np.ndarray:
        """Compute `A` channel (Soul_Glow 0..255)."""

    def compute_translucency_b(
        self,
        rgb_u8: np.ndarray,
        mat_id: np.ndarray,
        fg_mask: np.ndarray,
        alpha_u8: np.ndarray | None = None,
        *,
        context: dict[str, Any] | None = None,
    ) -> np.ndarray:
        return compute_translucency_ink_b(rgb_u8, mat_id, fg_mask, alpha_u8=alpha_u8)

    def has_sequence_accent(
        self,
        sequence_mats: list[np.ndarray] | np.ndarray,
        context: dict[str, Any],
    ) -> bool:
        return False

    def to_metadata_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "default_material_id": int(self.default_material_id),
            "default_slot_id": int(self.default_slot_id),
            "zero_glow_material_ids": sorted(int(v) for v in self.zero_glow_material_ids),
            "preview_legend": self.preview_legend,
            "slot_labels": {str(int(k)): str(v) for k, v in self.slot_labels.items()},
        }


class BotanicalSurfaceProfile(SurfaceProfile):
    """Default botanical profile (100% equivalent to original plant pipeline)."""

    name = "botanical"
    label = "植物材质 (Botanical)"
    description = "适用于花草树木、多肉及菌菇等植物 36F 资产（木质枝干/嫩茎/叶片/花瓣/蜡质果刺/孢子）"
    default_material_id = MATERIAL_ID["FOLIAGE_LEAF"]
    default_slot_id = COLOR_SLOT["PRIMARY_FOLIAGE"]
    zero_glow_material_ids = frozenset({MATERIAL_ID["WOOD_BARK"], MATERIAL_ID["TENDER_STEM"]})
    preview_legend = "R: Brown=Bark Green=Leaf Pink=Petal Gold=Wax Cyan=Spore | B+A: Red=InkProtect Cyan=Trans Gold=Glow"
    slot_labels = {
        COLOR_SLOT["LOCKED"]: "锁定底色 (木质枝干/茎)",
        COLOR_SLOT["PRIMARY_FOLIAGE"]: "叶冠主色 (Foliage)",
        COLOR_SLOT["PRIMARY_BLOSSOM"]: "主花瓣色 (Blossom)",
        COLOR_SLOT["SECONDARY_ACCENT"]: "花蕊/果刺点缀 (Accent)",
    }

    def load_context(
        self,
        asset_dir: Path,
        meta: dict[str, Any],
        manifest_path: Path | None = None,
    ) -> dict[str, Any]:
        return load_plant_context(asset_dir, meta, manifest_path=manifest_path)

    def build_gemini_prompt(self, context: dict[str, Any]) -> str:
        label = context.get("label_ascii") or context.get("plant_id") or "plant"
        sci = context.get("scientific_name") or ""
        ptype = context.get("plant_type") or "plant"
        brief = context.get("brief") or ""
        species_line = f"{sci} ({label}, {ptype})" if sci else f"{label} ({ptype})"
        extra = f" Botanical notes: {brief}" if brief else ""
        return (
            f"Create a flat-color semantic segmentation map for this {species_line} botanical illustration.{extra} "
            "STRICT PIXEL-SILHOUETTE LOCK: Paint 100% strictly inside the exact outer pixel contour of this plant image "
            "on a pure solid #FFFFFF white background. Do NOT shift, crop, resize, add, or remove any branch, leaf, or flower. "
            "Recolor EVERY plant pixel to one of these exact flat solid colors with zero shading, zero gradients, and zero black outlines:\n"
            "- Pure RED (#FF0000): ALL woody trunks, bark, branches, twigs, and stems.\n"
            "- Pure GREEN (#00FF00): ALL leaves, foliage, needles, and succulent leaf bodies (even if the leaves in the original "
            "illustration are golden-yellow, autumn orange, red, purple, or variegated—color ALL leaves pure #00FF00 GREEN).\n"
            "- Pure BLUE (#0000FF): ALL flower petals, blossoms, and flower buds.\n"
            "- Pure YELLOW (#FFFF00): ALL stamens/flower centers, berries/fruits, succulent red claw tips, or cactus spines.\n"
            "- Pure WHITE (#FFFFFF): empty background ONLY."
        )

    def parse_semantic_map(
        self,
        semantic_rgb: np.ndarray,
        fg_mask: np.ndarray,
        context: dict[str, Any],
        orig_rgba: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float]:
        return parse_semantic_color_map(semantic_rgb, fg_mask, context, orig_rgba=orig_rgba)

    def heuristic_segment(
        self,
        rgba: np.ndarray,
        context: dict[str, Any],
    ) -> tuple[np.ndarray, np.ndarray]:
        return heuristic_segment_frame(rgba, context)

    def has_sequence_accent(
        self,
        sequence_mats: list[np.ndarray] | np.ndarray,
        context: dict[str, Any],
    ) -> bool:
        mats_arr = np.asarray(sequence_mats)
        floral_mask = (
            (mats_arr == MATERIAL_ID["PETAL_VELVET"])
            | (mats_arr == MATERIAL_ID["FRUIT_WAX"])
            | (mats_arr == MATERIAL_ID["SPORE_BIOLUM"])
        )
        fg_total = int((mats_arr > 0).sum())
        return fg_total > 0 and (float(floral_mask.sum()) / float(fg_total)) >= 0.01

    def compute_soul_glow(
        self,
        rgb_u8: np.ndarray,
        mat_id: np.ndarray,
        fg_mask: np.ndarray,
        y_norm: np.ndarray,
        *,
        context: dict[str, Any],
        has_accent: bool | None = None,
    ) -> np.ndarray:
        return compute_soul_glow_a(
            rgb_u8,
            mat_id,
            fg_mask,
            y_norm,
            has_floral_accent=bool(has_accent),
        )


class PropSurfaceProfile(SurfaceProfile):
    """Profile for garden props & architecture (stone lanterns, moss, ceramic, wood, metal)."""

    name = "prop"
    label = "庭院器物 (Prop)"
    description = "适用于石灯笼、水景、陶瓷盆钵、木构家具与庭院摆件（STONE/MOSS/PAPER_LANTERN/CERAMIC/WOOD_BARK/METAL）"
    default_material_id = MATERIAL_ID["STONE"]
    default_slot_id = COLOR_SLOT["LOCKED"]
    zero_glow_material_ids = frozenset(
        {MATERIAL_ID["STONE"], MATERIAL_ID["WOOD_BARK"], MATERIAL_ID["LEATHER"]}
    )
    preview_legend = (
        "R: Gray=Stone Teal=Moss Amber=PaperLantern Silver=Ceramic Brown=Wood Gold=Metal | "
        "B+A: Red=Ink Cyan=Trans Gold=Glow"
    )
    slot_labels = {
        COLOR_SLOT["LOCKED"]: "锁定底色 (石材/木构)",
        COLOR_SLOT["PRIMARY_FOLIAGE"]: "苔藓/主釉色 (Moss/Glaze)",
        COLOR_SLOT["PRIMARY_BLOSSOM"]: "陶瓷/器物副色 (Ceramic)",
        COLOR_SLOT["SECONDARY_ACCENT"]: "纸灯笼/透光光源 (Lantern)",
        COLOR_SLOT["ACCESSORY_METAL_GEM"]: "金属/玉饰件 (Metal/Trim)",
    }

    @staticmethod
    def _is_wood_dominant(context: dict[str, Any], orig_rgb: np.ndarray | None = None, mask: np.ndarray | None = None) -> bool:
        text = " ".join(str(context.get(k) or "") for k in ("label_ascii", "display_name", "asset_type", "brief")).lower()
        if any(kw in text for kw in ("wood", "timber", "bamboo", "bench", "pavilion", "木", "竹", "亭", "架")):
            return True
        if orig_rgb is not None and mask is not None and int(mask.sum()) >= 16:
            lab = _rgb_to_cie_lab(orig_rgb[mask])
            if float(np.median(lab[:, 1])) > 4.0 and float(np.median(lab[:, 2])) > 8.0 and float(np.median(lab[:, 0])) < 55.0:
                return True
        return False

    @staticmethod
    def _is_ceramic_dominant(context: dict[str, Any]) -> bool:
        text = " ".join(str(context.get(k) or "") for k in ("label_ascii", "display_name", "asset_type", "brief")).lower()
        return any(kw in text for kw in ("ceramic", "porcelain", "pottery", "vase", "glaze", "瓷", "陶", "釉", "盆"))

    def build_gemini_prompt(self, context: dict[str, Any]) -> str:
        label = context.get("label_ascii") or context.get("display_name") or context.get("plant_id") or "prop"
        atype = context.get("asset_type") or "courtyard prop"
        brief = context.get("brief") or ""
        extra = f" Prop notes: {brief}" if brief else ""
        return (
            f"Create a flat-color semantic segmentation map for this {label} ({atype}) garden prop illustration.{extra} "
            "STRICT PIXEL-SILHOUETTE LOCK: Paint 100% strictly inside the exact outer pixel contour of this object "
            "on a pure solid #FFFFFF white background. Do NOT shift, crop, resize, add, or remove any part. "
            "Recolor EVERY object pixel to one of these exact flat solid colors with zero shading, zero gradients, and zero black outlines:\n"
            "- Pure RED (#FF0000): ALL solid stone, rock, slate, brick, timber, or wooden structural bodies.\n"
            "- Pure GREEN (#00FF00): ALL moss, lichen patches, glazed ceramic surfaces, or main painted body panels.\n"
            "- Pure BLUE (#0000FF): ALL metallic fittings, bronze/brass/gold/silver trims, rivets, chains, or jade ornaments.\n"
            "- Pure YELLOW (#FFFF00): ALL paper lantern windows, glowing cores, warm lampshades, or translucent light panels.\n"
            "- Pure WHITE (#FFFFFF): empty background ONLY."
        )

    def parse_semantic_map(
        self,
        semantic_rgb: np.ndarray,
        fg_mask: np.ndarray,
        context: dict[str, Any],
        orig_rgba: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float]:
        h, w = fg_mask.shape
        prototypes = np.array(
            [
                [255.0, 0.0, 0.0],    # 0: RED -> stone / wood
                [0.0, 255.0, 0.0],    # 1: GREEN -> moss / ceramic glaze
                [0.0, 0.0, 255.0],    # 2: BLUE -> metal / trim
                [255.0, 255.0, 0.0],  # 3: YELLOW -> paper lantern / light source
            ],
            dtype=np.float32,
        )
        cls_idx, valid_chrom, r, g, b, iou = _align_and_classify_semantic_rgb(
            semantic_rgb, fg_mask, prototypes
        )
        red_mask = valid_chrom & (cls_idx == 0)
        green_mask = valid_chrom & (cls_idx == 1)
        blue_mask = valid_chrom & (cls_idx == 2)
        yellow_mask = _filter_bright_yellow_specks(
            valid_chrom & (cls_idx == 3), r, g, b, int(fg_mask.sum())
        )

        orig_rgb = orig_rgba[:, :, :3] if orig_rgba is not None else None
        struct_mat = (
            MATERIAL_ID["WOOD_BARK"]
            if self._is_wood_dominant(context, orig_rgb, red_mask)
            else MATERIAL_ID["STONE"]
        )
        green_mat = (
            MATERIAL_ID["CERAMIC"]
            if self._is_ceramic_dominant(context)
            else MATERIAL_ID["MOSS"]
        )

        mat = np.zeros((h, w), dtype=np.uint8)
        slot = np.zeros((h, w), dtype=np.uint8)

        mat[red_mask] = struct_mat
        slot[red_mask] = COLOR_SLOT["LOCKED"]

        mat[green_mask] = green_mat
        slot[green_mask] = (
            COLOR_SLOT["PRIMARY_BLOSSOM"]
            if green_mat == MATERIAL_ID["CERAMIC"]
            else COLOR_SLOT["PRIMARY_FOLIAGE"]
        )

        mat[blue_mask] = MATERIAL_ID["METAL_GOLD_SILVER"]
        slot[blue_mask] = COLOR_SLOT["ACCESSORY_METAL_GEM"]

        mat[yellow_mask] = MATERIAL_ID["PAPER_LANTERN"]
        slot[yellow_mask] = COLOR_SLOT["SECONDARY_ACCENT"]

        labeled = red_mask | green_mask | blue_mask | yellow_mask
        mat, slot = _fill_unlabeled_fg_nearest(
            mat,
            slot,
            fg_mask,
            labeled,
            default_mat=self.default_material_id,
            default_slot=self.default_slot_id,
        )
        mat[~fg_mask] = MATERIAL_ID["EMPTY"]
        slot[~fg_mask] = COLOR_SLOT["LOCKED"]
        return mat, slot, round(iou, 4)

    def heuristic_segment(
        self,
        rgba: np.ndarray,
        context: dict[str, Any],
    ) -> tuple[np.ndarray, np.ndarray]:
        h, w = rgba.shape[:2]
        fg_mask = rgba[:, :, 3] >= FG_ALPHA_THRESHOLD
        mat = np.zeros((h, w), dtype=np.uint8)
        slot = np.zeros((h, w), dtype=np.uint8)
        if not fg_mask.any():
            return mat, slot

        rgb = rgba[:, :, :3]
        lab = _rgb_to_cie_lab(rgb.reshape(-1, 3)).reshape(h, w, 3)
        L, a, b = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]
        cmax = rgb.max(axis=2).astype(np.float32)
        cmin = rgb.min(axis=2).astype(np.float32)
        chroma = cmax - cmin
        y_norm = _compute_y_norm(fg_mask)
        ink_like = fg_mask & (L < 20.0)

        text = " ".join(str(context.get(k) or "") for k in ("label_ascii", "display_name", "asset_type", "brief")).lower()
        has_lantern_hint = any(kw in text for kw in ("lantern", "lamp", "light", "灯", "灯笼", "烛"))
        is_ceramic_hint = self._is_ceramic_dominant(context)
        is_wood_hint = self._is_wood_dominant(context)

        # 1. Warm paper lantern / luminous core
        lantern_mask = (
            fg_mask
            & (~ink_like)
            & (
                ((L >= 68.0) & (b >= 12.0) & (a >= -4.0))
                | (has_lantern_hint & (L >= 64.0) & (b >= 4.0) & (y_norm >= 0.14) & (y_norm <= 0.82))
            )
        )
        # 2. Green moss patches
        moss_mask = fg_mask & (~ink_like) & (~lantern_mask) & (a <= -6.0) & (L >= 20.0)
        # 3. Metallic gold/bronze trims
        metal_mask = (
            fg_mask
            & (~ink_like)
            & (~lantern_mask)
            & (~moss_mask)
            & (L >= 46.0)
            & (b >= 22.0)
            & (a >= 2.0)
            & (chroma >= 42.0)
        )
        # 4. Wood bark / timber
        wood_mask = (
            fg_mask
            & (~ink_like)
            & (~lantern_mask)
            & (~moss_mask)
            & (~metal_mask)
            & (L < 58.0)
            & (a >= 2.0)
            & (a <= 26.0)
            & (b >= 6.0)
            & (b <= 38.0)
            & (chroma >= 14.0)
        )
        if is_wood_hint:
            wood_mask = wood_mask | (
                fg_mask & (~ink_like) & (~lantern_mask) & (~moss_mask) & (~metal_mask) & (b >= 4.0)
            )
        # 5. Ceramic glaze vs Stone base
        rem = fg_mask & (~ink_like) & (~lantern_mask) & (~moss_mask) & (~metal_mask) & (~wood_mask)
        if is_ceramic_hint:
            ceramic_mask = rem
            stone_mask = np.zeros((h, w), dtype=bool)
        else:
            ceramic_mask = rem & ((chroma >= 28.0) | (L >= 76.0))
            stone_mask = rem & (~ceramic_mask)

        mat[stone_mask] = MATERIAL_ID["STONE"]
        slot[stone_mask] = COLOR_SLOT["LOCKED"]

        mat[wood_mask] = MATERIAL_ID["WOOD_BARK"]
        slot[wood_mask] = COLOR_SLOT["LOCKED"]

        mat[moss_mask] = MATERIAL_ID["MOSS"]
        slot[moss_mask] = COLOR_SLOT["PRIMARY_FOLIAGE"]

        mat[ceramic_mask] = MATERIAL_ID["CERAMIC"]
        slot[ceramic_mask] = COLOR_SLOT["PRIMARY_BLOSSOM"]

        mat[metal_mask] = MATERIAL_ID["METAL_GOLD_SILVER"]
        slot[metal_mask] = COLOR_SLOT["ACCESSORY_METAL_GEM"]

        mat[lantern_mask] = MATERIAL_ID["PAPER_LANTERN"]
        slot[lantern_mask] = COLOR_SLOT["SECONDARY_ACCENT"]

        labeled = stone_mask | wood_mask | moss_mask | ceramic_mask | metal_mask | lantern_mask
        mat, slot = _fill_unlabeled_fg_nearest(
            mat,
            slot,
            fg_mask,
            labeled,
            default_mat=self.default_material_id,
            default_slot=self.default_slot_id,
        )
        mat[~fg_mask] = MATERIAL_ID["EMPTY"]
        slot[~fg_mask] = COLOR_SLOT["LOCKED"]
        return mat, slot

    def has_sequence_accent(
        self,
        sequence_mats: list[np.ndarray] | np.ndarray,
        context: dict[str, Any],
    ) -> bool:
        mats_arr = np.asarray(sequence_mats)
        accent_mask = (
            (mats_arr == MATERIAL_ID["PAPER_LANTERN"])
            | (mats_arr == MATERIAL_ID["METAL_GOLD_SILVER"])
            | (mats_arr == MATERIAL_ID["JADE_GEM"])
        )
        fg_total = int((mats_arr > 0).sum())
        return fg_total > 0 and (float(accent_mask.sum()) / float(fg_total)) >= 0.005

    def compute_soul_glow(
        self,
        rgb_u8: np.ndarray,
        mat_id: np.ndarray,
        fg_mask: np.ndarray,
        y_norm: np.ndarray,
        *,
        context: dict[str, Any],
        has_accent: bool | None = None,
    ) -> np.ndarray:
        h, w = fg_mask.shape
        lab = _rgb_to_cie_lab(rgb_u8.reshape(-1, 3)).reshape(h, w, 3)
        L = lab[:, :, 0].astype(np.float32)

        glow = np.zeros((h, w), dtype=np.float32)
        is_lantern = mat_id == MATERIAL_ID["PAPER_LANTERN"]
        is_metal = mat_id == MATERIAL_ID["METAL_GOLD_SILVER"]
        is_ceramic = mat_id == MATERIAL_ID["CERAMIC"]
        is_moss = mat_id == MATERIAL_ID["MOSS"]

        if is_lantern.any():
            glow[is_lantern] = np.clip(184.0 + 0.72 * L[is_lantern], 184.0, 252.0)
        if is_metal.any():
            glow[is_metal] = np.clip(48.0 + 0.72 * L[is_metal], 48.0, 120.0)
        if is_ceramic.any():
            glow[is_ceramic] = np.clip(20.0 + 0.40 * L[is_ceramic], 20.0, 60.0)
        if (not has_accent) and is_moss.any():
            glow[is_moss] = np.clip(24.0 + 0.35 * L[is_moss], 24.0, 56.0)

        if glow.max() > 0.0:
            glow = ndimage.gaussian_filter(glow, sigma=1.0)
            if is_lantern.any():
                glow[is_lantern] = np.clip(glow[is_lantern], 180.0, 252.0)

        return _clamp_soul_glow_u8(glow, fg_mask, mat_id, self.zero_glow_material_ids)


class CharacterSurfaceProfile(SurfaceProfile):
    """Profile for characters, skin, hair, eyes, garments, and jade/metal accessories."""

    name = "character"
    label = "人物服饰 (Character)"
    description = "适用于庭院人物、NPC、古风服饰与发饰玉佩（SKIN/HAIR/IRIS/COTTON/SILK/SHEER/METAL/JADE）"
    default_material_id = MATERIAL_ID["FABRIC_COTTON"]
    default_slot_id = COLOR_SLOT["OUTFIT_MAIN"]
    zero_glow_material_ids = frozenset(
        {MATERIAL_ID["HUMAN_SKIN"], MATERIAL_ID["EYE_SCLERA"], MATERIAL_ID["LEATHER"]}
    )
    preview_legend = (
        "R: Peach=Skin Brown=Hair Blue=Iris Gray=Cotton Purple=Silk Cyan=Sheer Gold=Metal Jade=Gem | "
        "B+A: Red=Ink Cyan=Trans Gold=Glow"
    )
    slot_labels = {
        COLOR_SLOT["LOCKED"]: "锁定底色 (眼白/皮革)",
        COLOR_SLOT["PRIMARY_FOLIAGE"]: "人物肤色 (Skin)",
        COLOR_SLOT["PRIMARY_BLOSSOM"]: "人物发色 (Hair)",
        COLOR_SLOT["SECONDARY_ACCENT"]: "人物眼瞳 (Eye Iris)",
        COLOR_SLOT["OUTFIT_MAIN"]: "服饰主布料 (Outfit Main)",
        COLOR_SLOT["OUTFIT_SUB"]: "服饰副色/绸缎 (Outfit Sub)",
        COLOR_SLOT["OUTFIT_TRIM"]: "薄纱/披帛滚边 (Sheer/Trim)",
        COLOR_SLOT["ACCESSORY_METAL_GEM"]: "金银发簪/玉佩 (Metal/Jade)",
    }

    def build_gemini_prompt(self, context: dict[str, Any]) -> str:
        label = context.get("label_ascii") or context.get("display_name") or context.get("plant_id") or "character"
        atype = context.get("asset_type") or "character"
        brief = context.get("brief") or ""
        extra = f" Character notes: {brief}" if brief else ""
        return (
            f"Create a flat-color semantic segmentation map for this {label} ({atype}) character illustration.{extra} "
            "STRICT PIXEL-SILHOUETTE LOCK: Paint 100% strictly inside the exact outer pixel contour of this character "
            "on a pure solid #FFFFFF white background. Do NOT shift, crop, resize, add, or remove any limb, hair strand, or cloth fold. "
            "Recolor EVERY character pixel to one of these exact flat solid colors with zero shading, zero gradients, and zero black outlines:\n"
            "- Pure RED (#FF0000): ALL exposed human skin (face, neck, hands).\n"
            "- Pure BLUE (#0000FF): ALL hair strands, eyebrows, and headwear hairpieces.\n"
            "- Pure GREEN (#00FF00): ALL main cotton/linen/silk garments, robes, and sleeves.\n"
            "- Pure YELLOW (#FFFF00): ALL metallic ornaments, hairpins, buckles, and jade/gemstone pendants.\n"
            "- Pure CYAN (#00FFFF): ALL translucent sheer veils, gauze sashes, or ribbons.\n"
            "- Pure WHITE (#FFFFFF): empty background ONLY."
        )

    def parse_semantic_map(
        self,
        semantic_rgb: np.ndarray,
        fg_mask: np.ndarray,
        context: dict[str, Any],
        orig_rgba: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float]:
        h, w = fg_mask.shape
        prototypes = np.array(
            [
                [255.0, 0.0, 0.0],    # 0: RED -> HUMAN_SKIN
                [0.0, 255.0, 0.0],    # 1: GREEN -> FABRIC_COTTON
                [0.0, 0.0, 255.0],    # 2: BLUE -> HAIR_STRAND
                [255.0, 255.0, 0.0],  # 3: YELLOW -> JADE_GEM / METAL_GOLD_SILVER
                [0.0, 255.0, 255.0],  # 4: CYAN -> FABRIC_SHEER
                [255.0, 0.0, 255.0],  # 5: MAGENTA -> FABRIC_SILK
            ],
            dtype=np.float32,
        )
        cls_idx, valid_chrom, r, g, b, iou = _align_and_classify_semantic_rgb(
            semantic_rgb, fg_mask, prototypes
        )
        red_mask = valid_chrom & (cls_idx == 0)
        green_mask = valid_chrom & (cls_idx == 1)
        blue_mask = valid_chrom & (cls_idx == 2)
        yellow_mask = _filter_bright_yellow_specks(
            valid_chrom & (cls_idx == 3), r, g, b, int(fg_mask.sum())
        )
        cyan_mask = valid_chrom & (cls_idx == 4)
        magenta_mask = valid_chrom & (cls_idx == 5)

        mat = np.zeros((h, w), dtype=np.uint8)
        slot = np.zeros((h, w), dtype=np.uint8)

        mat[red_mask] = MATERIAL_ID["HUMAN_SKIN"]
        slot[red_mask] = COLOR_SLOT["PRIMARY_FOLIAGE"]

        mat[blue_mask] = MATERIAL_ID["HAIR_STRAND"]
        slot[blue_mask] = COLOR_SLOT["PRIMARY_BLOSSOM"]

        mat[green_mask] = MATERIAL_ID["FABRIC_COTTON"]
        slot[green_mask] = COLOR_SLOT["OUTFIT_MAIN"]

        mat[magenta_mask] = MATERIAL_ID["FABRIC_SILK"]
        slot[magenta_mask] = COLOR_SLOT["OUTFIT_SUB"]

        mat[cyan_mask] = MATERIAL_ID["FABRIC_SHEER"]
        slot[cyan_mask] = COLOR_SLOT["OUTFIT_TRIM"]

        # Differentiate Jade vs Gold/Silver when orig_rgba is available
        if yellow_mask.any():
            if orig_rgba is not None:
                orig_lab = _rgb_to_cie_lab(orig_rgba[:, :, :3].reshape(-1, 3)).reshape(h, w, 3)
                is_jade = yellow_mask & (orig_lab[:, :, 1] <= -5.0)
                is_metal = yellow_mask & (~is_jade)
                mat[is_jade] = MATERIAL_ID["JADE_GEM"]
                mat[is_metal] = MATERIAL_ID["METAL_GOLD_SILVER"]
            else:
                mat[yellow_mask] = MATERIAL_ID["JADE_GEM"]
            slot[yellow_mask] = COLOR_SLOT["ACCESSORY_METAL_GEM"]

        labeled = red_mask | green_mask | blue_mask | yellow_mask | cyan_mask | magenta_mask
        mat, slot = _fill_unlabeled_fg_nearest(
            mat,
            slot,
            fg_mask,
            labeled,
            default_mat=self.default_material_id,
            default_slot=self.default_slot_id,
        )
        mat[~fg_mask] = MATERIAL_ID["EMPTY"]
        slot[~fg_mask] = COLOR_SLOT["LOCKED"]
        return mat, slot, round(iou, 4)

    def heuristic_segment(
        self,
        rgba: np.ndarray,
        context: dict[str, Any],
    ) -> tuple[np.ndarray, np.ndarray]:
        h, w = rgba.shape[:2]
        fg_mask = rgba[:, :, 3] >= FG_ALPHA_THRESHOLD
        mat = np.zeros((h, w), dtype=np.uint8)
        slot = np.zeros((h, w), dtype=np.uint8)
        if not fg_mask.any():
            return mat, slot

        rgb = rgba[:, :, :3]
        alpha = rgba[:, :, 3]
        lab = _rgb_to_cie_lab(rgb.reshape(-1, 3)).reshape(h, w, 3)
        L, a, b = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]
        cmax = rgb.max(axis=2).astype(np.float32)
        cmin = rgb.min(axis=2).astype(np.float32)
        chroma = cmax - cmin
        y_norm = _compute_y_norm(fg_mask)
        ink_like = fg_mask & (L < 18.0)

        # 1. Semi-transparent sheer gauze/veil
        sheer_mask = fg_mask & (~ink_like) & (alpha < 215)
        # 2. Skin (upper/mid warm peach/tan tones)
        skin_mask = (
            fg_mask
            & (~ink_like)
            & (~sheer_mask)
            & (y_norm <= 0.60)
            & (L >= 45.0)
            & (a >= 3.0)
            & (a <= 26.0)
            & (b >= 6.0)
            & (b <= 32.0)
        )
        # 3. Hair (dark desaturated mass in upper head region)
        hair_mask = (
            fg_mask
            & (~ink_like)
            & (~sheer_mask)
            & (~skin_mask)
            & (y_norm <= 0.45)
            & (L < 42.0)
            & (chroma <= 36.0)
        )
        # 4. Jade & Metal accessories
        jade_mask = (
            fg_mask
            & (~ink_like)
            & (~sheer_mask)
            & (~skin_mask)
            & (~hair_mask)
            & (a <= -12.0)
            & (L >= 42.0)
            & (chroma >= 28.0)
        )
        metal_mask = (
            fg_mask
            & (~ink_like)
            & (~sheer_mask)
            & (~skin_mask)
            & (~hair_mask)
            & (~jade_mask)
            & (L >= 52.0)
            & (b >= 28.0)
            & (chroma >= 45.0)
        )
        # 5. Silk vs Cotton garments
        rem = (
            fg_mask
            & (~ink_like)
            & (~sheer_mask)
            & (~skin_mask)
            & (~hair_mask)
            & (~jade_mask)
            & (~metal_mask)
        )
        silk_mask = rem & (L >= 52.0) & (chroma >= 30.0)
        cotton_mask = rem & (~silk_mask)

        mat[skin_mask] = MATERIAL_ID["HUMAN_SKIN"]
        slot[skin_mask] = COLOR_SLOT["PRIMARY_FOLIAGE"]

        mat[hair_mask] = MATERIAL_ID["HAIR_STRAND"]
        slot[hair_mask] = COLOR_SLOT["PRIMARY_BLOSSOM"]

        mat[cotton_mask] = MATERIAL_ID["FABRIC_COTTON"]
        slot[cotton_mask] = COLOR_SLOT["OUTFIT_MAIN"]

        mat[silk_mask] = MATERIAL_ID["FABRIC_SILK"]
        slot[silk_mask] = COLOR_SLOT["OUTFIT_SUB"]

        mat[sheer_mask] = MATERIAL_ID["FABRIC_SHEER"]
        slot[sheer_mask] = COLOR_SLOT["OUTFIT_TRIM"]

        mat[metal_mask] = MATERIAL_ID["METAL_GOLD_SILVER"]
        slot[metal_mask] = COLOR_SLOT["ACCESSORY_METAL_GEM"]

        mat[jade_mask] = MATERIAL_ID["JADE_GEM"]
        slot[jade_mask] = COLOR_SLOT["ACCESSORY_METAL_GEM"]

        labeled = skin_mask | hair_mask | cotton_mask | silk_mask | sheer_mask | metal_mask | jade_mask
        mat, slot = _fill_unlabeled_fg_nearest(
            mat,
            slot,
            fg_mask,
            labeled,
            default_mat=self.default_material_id,
            default_slot=self.default_slot_id,
        )
        mat[~fg_mask] = MATERIAL_ID["EMPTY"]
        slot[~fg_mask] = COLOR_SLOT["LOCKED"]
        return mat, slot

    def has_sequence_accent(
        self,
        sequence_mats: list[np.ndarray] | np.ndarray,
        context: dict[str, Any],
    ) -> bool:
        mats_arr = np.asarray(sequence_mats)
        accent_mask = (
            (mats_arr == MATERIAL_ID["JADE_GEM"])
            | (mats_arr == MATERIAL_ID["EYE_IRIS"])
            | (mats_arr == MATERIAL_ID["METAL_GOLD_SILVER"])
        )
        fg_total = int((mats_arr > 0).sum())
        return fg_total > 0 and (float(accent_mask.sum()) / float(fg_total)) >= 0.004

    def compute_soul_glow(
        self,
        rgb_u8: np.ndarray,
        mat_id: np.ndarray,
        fg_mask: np.ndarray,
        y_norm: np.ndarray,
        *,
        context: dict[str, Any],
        has_accent: bool | None = None,
    ) -> np.ndarray:
        h, w = fg_mask.shape
        lab = _rgb_to_cie_lab(rgb_u8.reshape(-1, 3)).reshape(h, w, 3)
        L = lab[:, :, 0].astype(np.float32)

        glow = np.zeros((h, w), dtype=np.float32)
        is_jade = mat_id == MATERIAL_ID["JADE_GEM"]
        is_iris = mat_id == MATERIAL_ID["EYE_IRIS"]
        is_metal = mat_id == MATERIAL_ID["METAL_GOLD_SILVER"]
        is_sheer = mat_id == MATERIAL_ID["FABRIC_SHEER"]
        is_silk = mat_id == MATERIAL_ID["FABRIC_SILK"]

        if is_jade.any():
            glow[is_jade] = np.clip(170.0 + 0.72 * L[is_jade], 170.0, 252.0)
        if is_iris.any():
            glow[is_iris] = np.clip(144.0 + 0.68 * L[is_iris], 144.0, 220.0)
        if is_metal.any():
            glow[is_metal] = np.clip(84.0 + 0.65 * L[is_metal], 84.0, 160.0)
        if is_sheer.any():
            glow[is_sheer] = np.clip(48.0 + 0.55 * L[is_sheer], 48.0, 112.0)
        if is_silk.any():
            glow[is_silk] = np.clip(20.0 + 0.36 * L[is_silk], 20.0, 56.0)

        if glow.max() > 0.0:
            glow = ndimage.gaussian_filter(glow, sigma=0.9)
            if is_jade.any():
                glow[is_jade] = np.clip(glow[is_jade], 168.0, 252.0)

        return _clamp_soul_glow_u8(glow, fg_mask, mat_id, self.zero_glow_material_ids)


SURFACE_PROFILES: dict[str, SurfaceProfile] = {}


def register_surface_profile(profile: SurfaceProfile) -> SurfaceProfile:
    """Register a SurfaceProfile instance in the global `SURFACE_PROFILES` registry."""
    if not isinstance(profile, SurfaceProfile):
        raise TypeError(f"Expected SurfaceProfile instance, got {type(profile).__name__}")
    key = str(getattr(profile, "name", "") or "").strip()
    if not key:
        raise ValueError("SurfaceProfile.name must be a non-empty string")
    SURFACE_PROFILES[key] = profile
    return profile


def get_surface_profile(name: str = "botanical") -> SurfaceProfile:
    """Resolve a registered `SurfaceProfile` by name (defaults to `'botanical'`)."""
    key = str(name or "botanical").strip()
    if key not in SURFACE_PROFILES:
        raise ValueError(f"Unsupported surface profile: {name!r} (available: {sorted(SURFACE_PROFILES)})")
    return SURFACE_PROFILES[key]


def list_surface_profiles() -> list[dict[str, Any]]:
    """Return serializable metadata dictionaries for all registered `SurfaceProfile`s."""
    return [p.to_metadata_dict() for p in SURFACE_PROFILES.values()]


register_surface_profile(BotanicalSurfaceProfile())
register_surface_profile(PropSurfaceProfile())
register_surface_profile(CharacterSurfaceProfile())


# ---------------------------------------------------------------------------
# Pluggable Backends
# ---------------------------------------------------------------------------


class SurfaceBackend(ABC):
    name: str = "base"

    @abstractmethod
    def segment_sequence(
        self,
        frames_rgba: np.ndarray,
        f0_idx: int,
        plant_context: dict[str, Any],
        cache_dir: Path | None = None,
        force_refresh: bool = False,
        profile: SurfaceProfile | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return `(mats_36, slots_36)` of shape `(N, H, W)` uint8."""


class HeuristicBackend(SurfaceBackend):
    name = "heuristic"

    def segment_sequence(
        self,
        frames_rgba: np.ndarray,
        f0_idx: int,
        plant_context: dict[str, Any],
        cache_dir: Path | None = None,
        force_refresh: bool = False,
        profile: SurfaceProfile | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        active_profile = profile or get_surface_profile("botanical")
        f0 = int(f0_idx) % len(frames_rgba)
        f0_mat, f0_slot = active_profile.heuristic_segment(frames_rgba[f0], plant_context)
        return propagate_labels_36_frames(frames_rgba, f0, f0_mat, f0_slot)


class GeminiFlowBackend(SurfaceBackend):
    name = "gemini_flow"

    def __init__(self, image_model: str = "gemini-nano-banana-2.1", timeout: int = 180):
        self.image_model = image_model
        self.timeout = int(timeout)

    @staticmethod
    def build_semantic_prompt(
        plant_context: dict[str, Any],
        profile: SurfaceProfile | None = None,
    ) -> str:
        active_profile = profile or get_surface_profile("botanical")
        return active_profile.build_gemini_prompt(plant_context)

    def _fetch_f0_semantic_rgb(
        self,
        f0_rgba: np.ndarray,
        plant_context: dict[str, Any],
        cache_dir: Path | None,
        force_refresh: bool,
        profile: SurfaceProfile | None = None,
    ) -> np.ndarray:
        active_profile = profile or get_surface_profile("botanical")
        f0_white = composite_on_white(f0_rgba)
        img_hash = hashlib.sha256(f0_white.tobytes()).hexdigest()[:16]
        cache_png = (cache_dir / "f0_semantic_map.png") if cache_dir else None
        cache_meta = (cache_dir / "f0_semantic_meta.json") if cache_dir else None

        if (
            not force_refresh
            and cache_png is not None
            and cache_meta is not None
            and cache_png.is_file()
            and cache_meta.is_file()
        ):
            try:
                cm = json.loads(cache_meta.read_text(encoding="utf-8"))
                # Legacy caches without a `profile` field default to "botanical"
                cached_profile = str(cm.get("profile") or "botanical")
                if (
                    cm.get("f0_sha256_16") == img_hash
                    and cm.get("model") == self.image_model
                    and cached_profile == active_profile.name
                ):
                    LOGGER.info("Using cached F0 semantic map (%s): %s", cached_profile, cache_png)
                    return np.array(Image.open(cache_png).convert("RGB"), dtype=np.uint8)
            except Exception:
                pass

        try:
            _ensure_api_key_silently()
            from google import genai
            from google.genai import types
        except Exception as exc:
            raise GeminiBackendUnavailableError(f"Gemini SDK/API key unavailable: {exc}") from exc

        import io

        prompt = self.build_semantic_prompt(plant_context, profile=active_profile)

        try:
            client = genai.Client(
                http_options=types.HttpOptions(
                    api_version="v1beta",
                    timeout=self.timeout * 1000,
                    retry_options=types.HttpRetryOptions(attempts=1),
                )
            )
            resp = client.models.generate_content(
                model=self.image_model,
                contents=[prompt, Image.fromarray(f0_white, mode="RGB")],
                config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
            )
            img_bytes = None
            for cand in getattr(resp, "candidates", None) or []:
                content = getattr(cand, "content", None)
                for part in getattr(content, "parts", None) or []:
                    inline = getattr(part, "inline_data", None)
                    data = getattr(inline, "data", None) if inline is not None else None
                    if data:
                        img_bytes = data if isinstance(data, (bytes, bytearray)) else base64.b64decode(data)
                        break
                if img_bytes:
                    break
            if not img_bytes:
                raise RuntimeError("No image bytes returned in generate_content response")
            sem_img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        except Exception as exc:
            raise GeminiBackendUnavailableError(f"Gemini image edit failed: {exc}") from exc

        sem_arr = np.array(sem_img, dtype=np.uint8)
        if cache_png is not None and cache_meta is not None:
            cache_png.parent.mkdir(parents=True, exist_ok=True)
            sem_img.save(cache_png)
            cache_meta.write_text(
                json.dumps(
                    {
                        "plant_id": plant_context.get("plant_id"),
                        "profile": active_profile.name,
                        "model": self.image_model,
                        "f0_sha256_16": img_hash,
                        "cached_at": int(time.time()),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        return sem_arr

    def segment_sequence(
        self,
        frames_rgba: np.ndarray,
        f0_idx: int,
        plant_context: dict[str, Any],
        cache_dir: Path | None = None,
        force_refresh: bool = False,
        profile: SurfaceProfile | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        active_profile = profile or get_surface_profile("botanical")
        f0 = int(f0_idx) % len(frames_rgba)
        f0_rgba = frames_rgba[f0]
        fg0 = f0_rgba[:, :, 3] >= FG_ALPHA_THRESHOLD

        sem_rgb = self._fetch_f0_semantic_rgb(
            f0_rgba, plant_context, cache_dir, force_refresh, profile=active_profile
        )
        f0_mat, f0_slot, iou = active_profile.parse_semantic_map(
            sem_rgb, fg0, plant_context, orig_rgba=f0_rgba
        )
        if iou < 0.25:
            raise GeminiBackendUnavailableError(
                f"Gemini F0 semantic map silhouette mismatch (IoU={iou:.3f} < 0.25)"
            )
        LOGGER.info("Gemini F0 semantic map parsed (profile=%s, IoU=%.3f)", active_profile.name, iou)
        return propagate_labels_36_frames(frames_rgba, f0, f0_mat, f0_slot)


class Sam2VideoBackend(SurfaceBackend):
    """
    Reserved pluggable interface stub for future SAM 2.1 Video Predictor
    (complex character outfits, overlapping cloth layers, and accessories).
    """

    name = "sam2_video"

    def __init__(self, checkpoint_path: Path | None = None, model_cfg: str = "sam2.1_hiera_l.yaml", device: str = "cuda"):
        self.checkpoint_path = checkpoint_path
        self.model_cfg = model_cfg
        self.device = device

    def build_video_predictor(self) -> Any:
        raise NotImplementedError(
            "SAM 2.1 Video Predictor backend is a reserved stub for complex character outfits; "
            "install sam2 and provide checkpoint_path to enable."
        )

    def segment_sequence(
        self,
        frames_rgba: np.ndarray,
        f0_idx: int,
        plant_context: dict[str, Any],
        cache_dir: Path | None = None,
        force_refresh: bool = False,
        profile: SurfaceProfile | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        raise NotImplementedError(
            "Sam2VideoBackend.segment_sequence is a reserved stub for future SAM 2.1 Video Predictor "
            "multi-frame mask propagation on complex character outfits."
        )


def get_backend(backend_name: str, **kwargs: Any) -> SurfaceBackend:
    if backend_name == "gemini_flow":
        return GeminiFlowBackend(
            image_model=str(kwargs.get("image_model", "gemini-nano-banana-2.1")),
            timeout=int(kwargs.get("timeout", 180)),
        )
    if backend_name == "heuristic":
        return HeuristicBackend()
    if backend_name == "sam2_video":
        return Sam2VideoBackend(
            checkpoint_path=kwargs.get("checkpoint_path"),
            model_cfg=str(kwargs.get("model_cfg", "sam2.1_hiera_l.yaml")),
            device=str(kwargs.get("device", "cuda")),
        )
    raise ValueError(f"Unsupported surface backend: {backend_name!r}")


# ---------------------------------------------------------------------------
# Main Pipeline Driver
# ---------------------------------------------------------------------------


def process_plant_surface_map(
    plant_dir: Path,
    backend: str = "gemini_flow",
    manifest_path: Path | None = None,
    force_refresh: bool = False,
    strict_gemini: bool = False,
    image_model: str = "gemini-nano-banana-2.1",
    timeout: int = 180,
    profile: str = "botanical",
) -> dict[str, Any]:
    """Run the 36F Surface Map pipeline on one `<asset_id>_video36` directory."""
    profile_obj = get_surface_profile(profile)

    meta_path = plant_dir / "metadata.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Missing metadata.json in {plant_dir}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))

    atlas_name = str(meta.get("atlas_file") or "atlas_36.webp")
    atlas_path = plant_dir / atlas_name
    if not atlas_path.is_file():
        raise FileNotFoundError(f"Missing atlas file {atlas_path}")

    hframes = int(meta.get("hframes", 6))
    vframes = int(meta.get("vframes", 6))
    frame_count = int(meta.get("frame_count", hframes * vframes))
    f0_idx = int(meta.get("front_0deg_frame", 0)) % frame_count

    atlas_rgba = np.array(Image.open(atlas_path).convert("RGBA"), dtype=np.uint8)
    frames_rgba = slice_atlas_frames(atlas_rgba, hframes=hframes, vframes=vframes, frame_count=frame_count)
    _, cell_h, cell_w, _ = frames_rgba.shape
    surf_cell_w = max(1, cell_w // 2)
    surf_cell_h = max(1, cell_h // 2)

    asset_context = profile_obj.load_context(plant_dir, meta, manifest_path=manifest_path)

    backend_impl = get_backend(backend, image_model=image_model, timeout=timeout)
    actual_backend = backend_impl.name
    try:
        mats_36, slots_36 = backend_impl.segment_sequence(
            frames_rgba=frames_rgba,
            f0_idx=f0_idx,
            plant_context=asset_context,
            cache_dir=plant_dir,
            force_refresh=force_refresh,
            profile=profile_obj,
        )
    except GeminiBackendUnavailableError as exc:
        if strict_gemini or backend != "gemini_flow":
            raise
        LOGGER.warning(
            "[%s] Gemini API unavailable/quota-hit (%s); falling back cleanly to heuristic backend.",
            asset_context["plant_id"],
            exc,
        )
        fallback_impl = HeuristicBackend()
        actual_backend = fallback_impl.name
        mats_36, slots_36 = fallback_impl.segment_sequence(
            frames_rgba=frames_rgba,
            f0_idx=f0_idx,
            plant_context=asset_context,
            cache_dir=plant_dir,
            force_refresh=force_refresh,
            profile=profile_obj,
        )

    has_accent = profile_obj.has_sequence_accent(mats_36, asset_context)

    surf_cells: list[np.ndarray] = []
    for t in range(frame_count):
        fg_t = frames_rgba[t, :, :, 3] >= FG_ALPHA_THRESHOLD
        rgb_t = frames_rgba[t, :, :, :3]
        y_norm_t = _compute_y_norm(fg_t)
        b_full = profile_obj.compute_translucency_b(
            rgb_t, mats_36[t], fg_t, alpha_u8=frames_rgba[t, :, :, 3], context=asset_context
        )
        a_full = profile_obj.compute_soul_glow(
            rgb_t,
            mats_36[t],
            fg_t,
            y_norm_t,
            context=asset_context,
            has_accent=has_accent,
        )
        cell_half = downscale_and_dilate_cell(
            mats_36[t],
            slots_36[t],
            b_full,
            a_full,
            surf_cell_w,
            surf_cell_h,
            dilation_px=2,
            zero_glow_material_ids=profile_obj.zero_glow_material_ids,
        )
        surf_cells.append(cell_half)

    surf_atlas = pack_surface_atlas(surf_cells, hframes=hframes, vframes=vframes)
    surf_path = plant_dir / "atlas_36_surf.webp"
    # exact=True prevents libwebp lossless encoder from zeroing R/G/B where A (Soul_Glow) == 0.
    Image.fromarray(surf_atlas, mode="RGBA").save(
        surf_path, format="WEBP", lossless=True, exact=True, method=6
    )
    surf_bytes = surf_path.stat().st_size

    preview_path = plant_dir / "surface_preview_sheet.jpg"
    save_surface_preview_sheet(
        frames_rgba=frames_rgba,
        surf_cells=surf_cells,
        f0_idx=f0_idx,
        out_jpg=preview_path,
        plant_label=f"{asset_context['plant_id']} ({asset_context['label_ascii']})",
        backend_name=actual_backend,
        legend_text=profile_obj.preview_legend or None,
        profile_name=profile_obj.name,
    )

    fg_surf = surf_atlas[:, :, 0] > MATERIAL_ID["EMPTY"]
    materials_present = sorted(int(v) for v in np.unique(surf_atlas[:, :, 0][fg_surf])) if fg_surf.any() else []
    slots_present = sorted(int(v) for v in np.unique(surf_atlas[:, :, 1][fg_surf])) if fg_surf.any() else []

    meta["surface_atlas_file"] = "atlas_36_surf.webp"
    meta["surface_cell_w"] = surf_cell_w
    meta["surface_cell_h"] = surf_cell_h
    meta["surface_version"] = 1
    meta["surface_backend"] = actual_backend
    meta["surface_profile"] = profile_obj.name
    meta["surface_materials_present"] = materials_present
    meta["surface_slots_present"] = slots_present
    meta["surface_webp_bytes"] = int(surf_bytes)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "plant_id": asset_context["plant_id"],
        "backend": actual_backend,
        "surface_profile": profile_obj.name,
        "surface_atlas_path": str(surf_path),
        "preview_sheet_path": str(preview_path),
        "surface_cell_w": surf_cell_w,
        "surface_cell_h": surf_cell_h,
        "surface_atlas_size": [int(surf_atlas.shape[1]), int(surf_atlas.shape[0])],
        "surface_webp_bytes": int(surf_bytes),
        "surface_materials_present": materials_present,
        "surface_slots_present": slots_present,
    }


process_asset_surface_map = process_plant_surface_map


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Generate 36F Universal Multi-Material Surface Maps")
    parser.add_argument(
        "--plants",
        nargs="+",
        default=list(DEFAULT_PILOT_SPECIES),
        help="Asset IDs (e.g. plant_0134 prop_lantern_01) or explicit directory paths",
    )
    parser.add_argument("--lab-root", type=Path, default=LAB_ROOT)
    parser.add_argument("--manifest-path", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--backend", choices=["gemini_flow", "heuristic", "sam2_video"], default="gemini_flow")
    parser.add_argument("--profile", default="botanical", help="SurfaceProfile name (default: botanical)")
    parser.add_argument("--list-profiles", action="store_true", help="List available SurfaceProfiles as JSON and exit")
    parser.add_argument("--image-model", default="gemini-nano-banana-2.1")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--force-refresh", action="store_true", help="Ignore cached F0 semantic map")
    parser.add_argument("--strict-gemini", action="store_true", help="Do not fall back to heuristic if Gemini fails")
    parser.add_argument("--skip-index-rebuild", action="store_true")
    args = parser.parse_args(argv)

    if args.list_profiles:
        print(json.dumps(list_surface_profiles(), ensure_ascii=False, indent=2))
        return 0

    # Validate profile early before running assets
    get_surface_profile(args.profile)

    results = []
    for target in args.plants:
        p = Path(target)
        plant_dir = p if p.is_dir() else (args.lab_root / f"{target}_video36")
        res = process_plant_surface_map(
            plant_dir=plant_dir,
            backend=args.backend,
            manifest_path=args.manifest_path,
            force_refresh=args.force_refresh,
            strict_gemini=args.strict_gemini,
            image_model=args.image_model,
            timeout=args.timeout,
            profile=args.profile,
        )
        results.append(res)
        print(json.dumps(res, ensure_ascii=False))

    if not args.skip_index_rebuild:
        rebuild_video36_index(lab_root=args.lab_root, manifest_path=args.manifest_path)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
