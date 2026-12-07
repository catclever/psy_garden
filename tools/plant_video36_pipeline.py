#!/usr/bin/env python3
"""
Reusable end-to-end pipeline to turn any grounded botanical plant asset into
a cut-free 36-frame (6x6) RGBA WebP 360-degree turntable sprite atlas via:
  Stage 1 (prep)  : Extract high-res 0-deg foreground (black or white bg),
                    generate/clean matching 180-deg rear view (Nano Banana 2.1),
                    lock both stems identically onto 1280x720 #FFFFFF studio frames.
  Stage 2 (video) : Sequentially generate two zero-intermediate-ref 3s 720p halves
                    (0->180 deg & 180->0 deg CW) using gemini-omni-1.2-flash (v1beta),
                    computing hard-cut spike ratios & anti-pendulum metrics.
  Stage 3 (atlas) : Sample 18+18 frames via arc-length motion uniformity, key
                    pure-white background (border/pockets/strict_pockets), smooth root
                    anchors across 36 frames, pack 1320x1320 RGBA WebP, and update
                    src/assets/turntable_lab/video36_index.json.
"""

import argparse
import base64
import json
import math
import re
import shutil
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from scipy import ndimage

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from build_video_turntable_atlas import (
    _compute_segment_sharpness,
    _estimate_horizontal_flow_step,
    _mask_16x9_corner_watermark,
    _split_rgba_hue_layers,
    build_video_atlas,
    compute_foliage_lab_stats,
    compute_motion_profile,
    detect_turntable_frame_root,
    extract_foliage_pigment_mask,
    harmonize_foliage_rgba_to_stats,
    key_white_background_rgba,
)
from generate_video_turntable import (
    _crop_fg,
    _ensure_api_key_silently,
    _find_output_video,
    _load_omni_video_module,
    _place_on_16x9,
    _upload_and_wait,
)
from root_anchor_calibrator import calibrate_root_anchor

MANIFEST_PATH = REPO_ROOT / "src" / "assets" / "plants" / "manifest.json"
CANDIDATES_PROCESSED_DIR = REPO_ROOT / "tools" / "candidates" / "processed"
RUNS_ROOT = REPO_ROOT / "tools" / "candidates" / "video36_runs"
LAB_ROOT = REPO_ROOT / "src" / "assets" / "turntable_lab"

# Clean ASCII labels for Godot HUD & verification captions
KNOWN_LABELS = {
    "plant_0000": "Calathea",
    "plant_0003": "Poppy",
    "plant_0005": "Podocarpus",
    "plant_0013": "Crabapple",
    "plant_0014": "Mexican Snowball",
    "plant_0018": "Fortnight Lily",
    "plant_0019": "Desert Rose",
    "plant_0038": "Lavender",
    "plant_0050": "Golden Barrel Cactus",
    "plant_0054": "Hellebore",
    "plant_0065": "Japanese Maple",
    "plant_0099": "Scarlet Larkspur",
    "plant_0114": "Cyclamen",
    "plant_0125": "Purple Shamrock",
    "plant_0126": "Wisteria",
    "plant_0128": "Dawn Redwood",
    "plant_0130": "Sensitive Plant",
    "plant_0134": "Ginkgo",
    "plant_0177": "Datura",
    "plant_0184": "Bears Paw",
}

DEFAULT_HEIGHT_BY_TYPE = {
    "tree": 195.0,
    "shrub": 155.0,
    "flower": 120.0,
    "groundcover": 140.0,
}


def _load_manifest_record(plant_id: str) -> dict:
    if not MANIFEST_PATH.exists():
        return {"name": plant_id, "display_name": plant_id}
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    for rec in data.get("plants", []):
        if rec.get("name") == plant_id:
            return rec
    return {"name": plant_id, "display_name": plant_id}


def _extract_ascii_genus(rec: dict, plant_id: str) -> str:
    if plant_id in KNOWN_LABELS:
        return KNOWN_LABELS[plant_id]
    ai = rec.get("ai_analysis") or {}
    sci = str(ai.get("scientific_name") or rec.get("latin_name") or "").strip()
    if sci:
        genus = "".join(ch for ch in sci.split()[0] if ch.isascii() and ch.isalnum())
        if genus:
            return genus
    return plant_id


def _pick_gallery_height(rec: dict) -> float:
    ai = rec.get("ai_analysis") or {}
    ptype = str(ai.get("plant_type") or "shrub")
    h_arr = ai.get("suggested_game_height_px")
    if isinstance(h_arr, list) and len(h_arr) >= 2:
        mid = (float(h_arr[0]) + float(h_arr[1])) * 0.5
        if ptype == "tree":
            return round(max(165.0, min(205.0, mid)), 1)
        if ptype == "flower":
            return round(max(115.0, min(145.0, mid * 1.5)), 1)
        if ptype == "groundcover":
            return 140.0
        return round(max(135.0, min(170.0, mid)), 1)
    return DEFAULT_HEIGHT_BY_TYPE.get(ptype, 150.0)


def _resolve_front_source(plant_id: str, rec: dict, override: Path | None) -> Path | None:
    if override is not None:
        return override
    if CANDIDATES_PROCESSED_DIR.exists():
        for pattern in (f"*{plant_id}*v31_3d*", f"*{plant_id}*3d_v*", f"*{plant_id}*grounded*"):
            matched = sorted(CANDIDATES_PROCESSED_DIR.glob(pattern))
            if matched:
                return matched[0]
        matches = sorted(
            p for p in CANDIDATES_PROCESSED_DIR.glob(f"*{plant_id}*")
            if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
        )
        if matches:
            return matches[0]
    return None


def _composite_manifest_rgba(rec: dict) -> Image.Image | None:
    prefix = rec.get("path_prefix")
    layers = rec.get("layer_files") or []
    if not prefix or not layers:
        return None
    base_dir = REPO_ROOT / "src" / prefix
    comp: Image.Image | None = None
    for lf in layers:
        fpath = base_dir / lf.get("file", "")
        if not fpath.exists():
            continue
        im = Image.open(fpath).convert("RGBA")
        if comp is None:
            comp = Image.new("RGBA", im.size, (0, 0, 0, 0))
        comp = Image.alpha_composite(comp, im)
    return comp


def _key_black_background_rgba(rgb_arr: np.ndarray) -> np.ndarray:
    """Flood-fill exterior black background removal preserving dark bark and interior shadows."""
    h, w, _ = rgb_arr.shape
    side = min(h, w)
    y0 = (h - side) // 2
    x0 = (w - side) // 2
    sq = rgb_arr[y0 : y0 + side, x0 : x0 + side, :3].astype(np.uint8)

    r_max = sq.max(axis=2)
    pure_black = r_max < 20
    labeled_bg, num_bg = ndimage.label(pure_black, structure=np.ones((3, 3), dtype=np.int32))
    border_labels = set()
    if num_bg > 0:
        border_labels.update(np.unique(labeled_bg[0, :]).tolist())
        border_labels.update(np.unique(labeled_bg[-1, :]).tolist())
        border_labels.update(np.unique(labeled_bg[:, 0]).tolist())
        border_labels.update(np.unique(labeled_bg[:, -1]).tolist())
    border_labels.discard(0)

    ext_bg = np.isin(labeled_bg, list(border_labels)) if border_labels else np.zeros((side, side), dtype=bool)

    enclosed_dark = (r_max <= 10) & (~ext_bg)
    labeled_enc, num_enc = ndimage.label(enclosed_dark, structure=np.ones((3, 3), dtype=np.int32))
    if num_enc > 0:
        enc_counts = np.bincount(labeled_enc.ravel())
        valid_enc = np.where(enc_counts[1:] >= 4)[0] + 1
        if len(valid_enc) > 0:
            enc_seeds = np.isin(labeled_enc, valid_enc)
            enclosed_bg = ndimage.binary_propagation(
                enc_seeds,
                mask=((r_max < 22) & (~ext_bg)),
                structure=np.ones((3, 3), dtype=bool),
            )
            ext_bg = ext_bg | enclosed_bg

    soft_black = r_max < 36
    ext_bg = ext_bg | (ndimage.binary_dilation(ext_bg, iterations=2) & soft_black)

    fg_binary = ~ext_bg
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
            if math.hypot(dx, dy) <= 40.0 and counts[cid] >= 8:
                keep_mask[labeled_fg == cid] = True
        fg_binary = keep_mask
        ext_bg = ~fg_binary

    edge_band = ndimage.binary_dilation(ext_bg, iterations=3) & fg_binary
    alpha = np.where(fg_binary, 255.0, 0.0)
    soft_alpha = np.clip((r_max.astype(np.float32) - 10.0) / 30.0, 0.0, 1.0) * 255.0
    alpha[edge_band] = np.minimum(alpha[edge_band], soft_alpha[edge_band])
    alpha[alpha < 8.0] = 0.0

    out_rgb = sq.astype(np.float32)
    semi = (alpha > 0.0) & (alpha < 254.5)
    a_norm = np.maximum(alpha[semi] / 255.0, 0.05)[:, None]
    out_rgb[semi] = np.clip(out_rgb[semi] / a_norm, 0.0, 255.0)
    out_rgb[alpha <= 0.0] = 0.0

    rgba = np.zeros((side, side, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.round(out_rgb).astype(np.uint8)
    rgba[:, :, 3] = np.round(alpha).astype(np.uint8)
    return rgba


def _extract_clean_rgba(img: Image.Image, white_key_mode: str = "strict_pockets") -> tuple[Image.Image, str]:
    rgba_in = img.convert("RGBA")
    arr = np.array(rgba_in, dtype=np.uint8)
    h, w, _ = arr.shape
    corners = [arr[0, 0], arr[0, w - 1], arr[h - 1, 0], arr[h - 1, w - 1]]
    if any(int(c[3]) < 128 for c in corners):
        return rgba_in, "alpha"
    white_corners = sum(1 for c in corners if int(min(c[:3])) > 200)
    if white_corners >= 2:
        out = key_white_background_rgba(arr[:, :, :3], key_mode=white_key_mode)
        return Image.fromarray(out, mode="RGBA"), "white"
    out = _key_black_background_rgba(arr[:, :, :3])
    return Image.fromarray(out, mode="RGBA"), "black"


def _calibrate_and_align_16x9(
    rgba_img: Image.Image,
    target_crown_h: float = 540.0,
    override_anchor_uv: list[float] | None = None,
    plant_type: str = "",
) -> tuple[Image.Image, Image.Image, list[float]]:
    arr = np.array(rgba_img.convert("RGBA"), dtype=np.uint8)
    alpha = arr[:, :, 3]
    ys, xs = np.where(alpha > 12)
    if len(xs) == 0:
        raise RuntimeError("Foreground mask empty after extraction")
    x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    fg_rgba = Image.fromarray(arr[y0:y1, x0:x1], mode="RGBA")
    if override_anchor_uv is not None:
        anchor_uv = [float(override_anchor_uv[0]), float(override_anchor_uv[1])]
    else:
        fg_arr = np.array(fg_rgba, dtype=np.uint8)
        det = detect_turntable_frame_root(fg_arr, plant_type=plant_type)
        anchor_uv = [
            round(float(det["rx"]) / max(fg_rgba.width, 1), 4),
            round(float(det["ry"]) / max(fg_rgba.height, 1), 4),
        ]
        # Wide-base spherical / cushion specimens (e.g. barrel cactus) can pull root detectors toward side spines
        if abs(anchor_uv[0] - 0.5) > 0.18:
            bot_mask = fg_arr[int(fg_rgba.height * 0.88) :, :, 3] > 12
            _, bot_xs = np.where(bot_mask)
            if len(bot_xs) > 0 and float(bot_xs.max() - bot_xs.min()) / max(fg_rgba.width, 1) > 0.35:
                anchor_uv[0] = round(float(bot_xs.mean()) / max(fg_rgba.width, 1), 4)

    # Composite foreground onto pure white before 16:9 placement
    fg_white = Image.new("RGB", fg_rgba.size, (255, 255, 255))
    fg_white.paste(fg_rgba, (0, 0), fg_rgba)
    frame_16x9 = _place_on_16x9(fg_white, anchor_uv, crown_h_target=target_crown_h)

    # Also emit a balanced 1024x1024 square pure-white reference for image-to-image 180-deg generation
    sq = Image.new("RGB", (1024, 1024), (255, 255, 255))
    cw, ch = fg_white.size
    box = 860
    s = min(box / max(cw, 1), box / max(ch, 1))
    nw, nh = max(1, int(round(cw * s))), max(1, int(round(ch * s)))
    sq_fg = fg_white.resize((nw, nh), Image.Resampling.LANCZOS)
    px = int(round(512.0 - anchor_uv[0] * nw))
    py = int(round(920.0 - anchor_uv[1] * nh))
    px = max(32, min(1024 - 32 - nw, px))
    py = max(32, min(1024 - 32 - nh, py))
    sq.paste(sq_fg, (px, py))
    return frame_16x9, sq, anchor_uv


def _detect_auto_key_mode(rgba_img: Image.Image) -> tuple[str, float]:
    rgba_in = rgba_img.convert("RGBA")
    white_bg = Image.new("RGB", rgba_in.size, (255, 255, 255))
    white_bg.paste(rgba_in, (0, 0), rgba_in)
    arr = key_white_background_rgba(np.array(white_bg, dtype=np.uint8), key_mode="strict_pockets")
    opaque = arr[:, :, 3] >= 200
    n_op = int(opaque.sum())
    if n_op == 0:
        return "pockets", 0.0
    rgb = arr[:, :, :3]
    rmin = rgb.min(axis=2)
    chroma = rgb.max(axis=2).astype(np.int16) - rmin.astype(np.int16)
    bright_white_fg = opaque & (rmin >= 238) & (chroma <= 18)
    ratio = float(bright_white_fg.sum()) / float(n_op)
    mode = "strict_pockets" if ratio >= 0.015 else "pockets"
    return mode, round(ratio, 4)


def _extract_output_image_bytes(interaction, client) -> bytes:
    out_img = getattr(interaction, "output_image", None)
    if out_img is None:
        for step in reversed(getattr(interaction, "steps", None) or []):
            if getattr(step, "type", None) != "model_output":
                continue
            for item in reversed(getattr(step, "content", None) or []):
                if getattr(item, "type", None) == "image":
                    out_img = item
                    break
            if out_img is not None:
                break
    if out_img is None:
        raise RuntimeError(f"No output_image in interaction {getattr(interaction, 'id', None)}")
    data = getattr(out_img, "data", None)
    if data:
        return data if isinstance(data, (bytes, bytearray)) else base64.b64decode(data)
    uri = getattr(out_img, "uri", None)
    if uri:
        return client.files.download(file=uri)
    raise RuntimeError("output_image contained neither data nor uri")


def _compute_mirror_iou(img_a_path: Path, img_b_path: Path) -> float:
    a = np.array(Image.open(img_a_path).convert("RGB"), dtype=np.uint8)
    b = np.array(Image.open(img_b_path).convert("RGB"), dtype=np.uint8)
    ma = (255 - a.min(axis=2)) > 45
    mb_flip = ((255 - b.min(axis=2)) > 45)[:, ::-1]
    union = float((ma | mb_flip).sum())
    if union <= 0.0:
        return 0.0
    return round(float((ma & mb_flip).sum()) / union, 4)


def _create_image_interaction_with_retry(
    client,
    model: str,
    prompt: str,
    b64_images: list[str] | str,
    img_timeout: int,
    max_attempts: int = 2,
):
    imgs = [b64_images] if isinstance(b64_images, str) else list(b64_images)
    inputs = [{"type": "text", "text": prompt}] + [
        {"type": "image", "data": b64, "mime_type": "image/png"} for b64 in imgs
    ]
    last_err = None
    for attempt in range(1, max_attempts + 1):
        try:
            return client.interactions.create(
                api_version="v1beta",
                model=model,
                input=inputs,
                timeout=float(img_timeout),
            )
        except Exception as exc:
            last_err = exc
            if attempt < max_attempts and "timeout" in str(exc).lower():
                print(f"[image retry] Transient timeout ({attempt}/{max_attempts}); retrying in 3s...")
                time.sleep(3.0)
                continue
            raise
    raise last_err


def _make_relit_mirrored_guide(front_sq_path: Path, out_guide_path: Path) -> None:
    """Horizontally mirror front_sq_path while preserving the original macro left-to-right studio lighting."""
    orig = np.array(Image.open(front_sq_path).convert("RGB"), dtype=np.float32)
    flip = orig[:, ::-1, :].copy()
    fg_orig = (255.0 - orig.min(axis=2)) > 35.0
    fg_flip = fg_orig[:, ::-1]

    w_o = fg_orig.astype(np.float32)
    num_o = ndimage.gaussian_filter(orig * w_o[:, :, None], sigma=(55, 55, 0))
    den_o = np.maximum(ndimage.gaussian_filter(w_o, sigma=55), 1e-3)[:, :, None]
    env_orig = num_o / den_o
    env_flip = env_orig[:, ::-1, :]

    foliage = fg_flip & (flip.max(axis=2) >= 85.0)
    gain = np.clip(env_orig / np.maximum(env_flip, 30.0), 0.55, 1.75)
    relit = flip.copy()
    relit[foliage] = np.clip(flip[foliage] * (0.12 + 0.88 * gain[foliage]), 0.0, 250.0)
    Image.fromarray(relit.astype(np.uint8), mode="RGB").save(out_guide_path)


def _synthesize_rear_image(front_sq_path: Path, out_raw_path: Path, species_desc: str, model: str, timeout: int) -> None:
    _ensure_api_key_silently()
    from google import genai
    from google.genai import types

    flipped_path = front_sq_path.with_name(front_sq_path.stem + "_flipped.png")
    _make_relit_mirrored_guide(front_sq_path, flipped_path)
    b64_guide = base64.b64encode(flipped_path.read_bytes()).decode("utf-8")
    prompt = (
        f"This image is the studio-relit horizontally-mirrored silhouette guide for the 180-degree rear view of a {species_desc} "
        "botanical illustration. STRICT PIXEL-SILHOUETTE & LIGHTING LOCK: Paint 100% strictly inside the exact outer pixel contour "
        "of this plant image—do NOT expand, shrink, shift, re-center, add, or remove any outer branch, leaf tip, or flower silhouette, "
        "and KEEP this exact left-to-right studio illumination gradient (sunlit highlights on the same side and shaded tones on the "
        "same side as shown in this guide). Only repaint the interior branch/leaf occlusion into the true 180-degree REAR view seen "
        "from behind the plant (reversing front-to-back depth occlusion so rear branches/stems pass in front, showing leaf undersides, "
        "calyxes, sepals, and rear petal faces). Keep exact hand-drawn botanical watercolor brushwork and fine dark ink outlines "
        "isolated on pure solid #FFFFFF white background, with zero floor shadow, zero soil line, zero pot, zero grid, and zero text."
    )
    img_timeout = min(max(int(timeout), 180), 240)
    client = genai.Client(
        http_options=types.HttpOptions(
            api_version="v1beta",
            timeout=img_timeout * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
    )
    print(f"Synthesizing light-consistent 180-deg rear view from relit mirrored guide with '{model}'...")
    interaction = _create_image_interaction_with_retry(client, model, prompt, b64_guide, img_timeout)
    img_bytes = _extract_output_image_bytes(interaction, client)
    out_raw_path.write_bytes(img_bytes)
    print(f"Saved raw synthesized 180-deg rear image -> {out_raw_path} ({len(img_bytes)} bytes)")


def _measure_fg_width_px(rgb_path: Path) -> int:
    arr = np.array(Image.open(rgb_path).convert("RGB"), dtype=np.uint8)
    mask = (255 - arr.min(axis=2)) > 45
    xs = np.where(mask.sum(axis=0) >= 3)[0]
    return int(xs.max() - xs.min() + 1) if len(xs) else 0


def _synthesize_side_image(
    src_sq_path: Path,
    out_raw_path: Path,
    species_desc: str,
    angle_deg: int,
    model: str,
    timeout: int,
) -> None:
    _ensure_api_key_silently()
    from google import genai
    from google.genai import types

    img_timeout = min(max(int(timeout), 180), 240)
    client = genai.Client(
        http_options=types.HttpOptions(
            api_version="v1beta",
            timeout=img_timeout * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
    )

    if angle_deg == 270:
        flipped_path = src_sq_path.with_name("ref_090_sq_flipped.png")
        Image.open(src_sq_path).transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(flipped_path)
        b64_img = base64.b64encode(flipped_path.read_bytes()).decode("utf-8")
        prompt = (
            f"This image is the horizontally-mirrored silhouette of the 90-degree right-side view of this exact {species_desc} plant. "
            "STRICT PIXEL-SILHOUETTE LOCK: Paint 100% strictly inside the exact outer pixel contour of this "
            "horizontally-mirrored plant image. Do NOT narrow, shrink, shift, or re-center any outer branch, leaf tip, "
            "or flower silhouette—keep the exact mirrored crown width, height, and bottom-center trunk/stem base while "
            "repainting the interior surfaces into the true 270-degree LEFT-SIDE view seen from the exact opposite side "
            "(reversing front-to-back depth occlusion so branches, leaves, and blossoms that were farther away now pass "
            "in front, showing accurate bark, leaf undersides, sepals, and side/rear petal faces). "
            "Keep exact hand-drawn botanical watercolor brushwork and fine dark ink outlines isolated on pure solid #FFFFFF white "
            "background, with zero floor shadow, zero soil line, zero pot, zero grid, and zero text."
        )
        print(f"Synthesizing 270-deg left-side view from mirrored 90-deg input with '{model}'...")
    else:
        b64_img = base64.b64encode(src_sq_path.read_bytes()).decode("utf-8")
        prompt = (
            f"This is the 0-degree front view of a full-volume three-dimensional {species_desc} botanical specimen "
            "seen from a gentle 15-degree elevated three-quarter studio perspective. "
            "Draw the exact same individual plant rotated 90 degrees clockwise when viewed from above, seen from its "
            "90-degree RIGHT-SIDE view at the exact same 15-degree elevated camera angle. "
            "Maintain a plump, rounded, spherical/ovoid 3D canopy silhouette that is 80% to 98% as wide as the 0-degree "
            "front view—with lush foreground branches, leaves, and blossoms pointing directly toward the viewer in front "
            "of the central trunk, deep background branches behind the trunk, and rich lateral branches extending wide to "
            "both viewer-left and viewer-right (STRICTLY NEVER draw a narrow, compressed, or flat 2D side profile). "
            "Keep the exact same species, trunk/stem thickness, exact total height, bottom-center root/stem anchor, "
            "foliage density, flower count, and hand-drawn botanical watercolor brushwork with fine dark ink outlines. "
            "Isolate cleanly on a pure solid #FFFFFF white background, with zero floor shadow, zero soil line, zero pot, "
            "zero grid, and zero text."
        )
        print(f"Synthesizing 90-deg right-side view from front input with '{model}'...")

    interaction = _create_image_interaction_with_retry(client, model, prompt, b64_img, img_timeout)
    img_bytes = _extract_output_image_bytes(interaction, client)
    out_raw_path.write_bytes(img_bytes)
    print(f"Saved raw synthesized {angle_deg}-deg side image -> {out_raw_path} ({len(img_bytes)} bytes)")


def _make_prep_comparison_jpg(ref_000_path: Path, ref_180_path: Path, out_jpg: Path, title_left: str, title_right: str) -> None:
    im0 = Image.open(ref_000_path).convert("RGB").resize((640, 360), Image.Resampling.LANCZOS)
    im1 = Image.open(ref_180_path).convert("RGB").resize((640, 360), Image.Resampling.LANCZOS)
    panel = Image.new("RGB", (1280, 400), (111, 102, 75))
    panel.paste(im0, (0, 36))
    panel.paste(im1, (640, 36))
    d = ImageDraw.Draw(panel)
    # Show root anchor alignment horizontal guide + red root dots at scaled (320, 353.5) and (960, 353.5)
    ay = int(round(36 + 635 * 0.5))
    d.line([0, ay, 1280, ay], fill=(220, 80, 80), width=1)
    d.ellipse([320 - 4, ay - 4, 320 + 4, ay + 4], fill=(235, 45, 45))
    d.ellipse([960 - 4, ay - 4, 960 + 4, ay + 4], fill=(235, 45, 45))
    d.text((16, 10), title_left, fill=(245, 245, 235))
    d.text((656, 10), title_right, fill=(245, 245, 235))
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    panel.save(out_jpg, quality=92)


def _make_4views_comparison_jpg(view_paths: list[Path], titles: list[str], out_jpg: Path) -> None:
    cell_w, cell_h = 480, 270
    panel = Image.new("RGB", (cell_w * len(view_paths), cell_h + 34), (111, 102, 75))
    d = ImageDraw.Draw(panel)
    scale = cell_w / 1280.0
    ay = int(round(30 + 635.0 * scale))
    for i, (vp, title) in enumerate(zip(view_paths, titles)):
        x0 = i * cell_w
        im = Image.open(vp).convert("RGB").resize((cell_w, cell_h), Image.Resampling.LANCZOS)
        panel.paste(im, (x0, 30))
        d.text((x0 + 12, 8), title, fill=(245, 245, 235))
        d.ellipse([x0 + cell_w // 2 - 4, ay - 4, x0 + cell_w // 2 + 4, ay + 4], fill=(235, 45, 45))
    d.line([0, ay, panel.width, ay], fill=(220, 80, 80), width=1)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    panel.save(out_jpg, quality=92)


def _build_quarter_prompt_text(species_desc: str, start_desc: str, end_desc: str, mid_motion: str) -> str:
    return (
        f"One single continuous unbroken locked-camera 90-degree 3D studio turntable quarter-turn animation of this exact "
        f"full-volume three-dimensional {species_desc} plant (rendered in crisp botanical watercolor and fine dark ink line art) "
        "on a pure solid #FFFFFF seamless white background, with ZERO cuts, ZERO jump cuts, ZERO cross-dissolves, and ZERO pauses. "
        f"Use the first image ({start_desc}) as the exact starting frame and the second image ({end_desc}) as the exact final frame. "
        "Right from the very first frame, smoothly rotate the entire 3D plant clockwise when viewed from above at a steady uniform "
        f"angular velocity (30 degrees per second, moving visible front branches steadily from right to left across the central trunk) "
        f"around its fixed bottom-center trunk or stem axis—{mid_motion}—until arriving cleanly at the exact {end_desc} on the final frame. "
        "Maintain full plump 3D spherical branch and foliage volume in parallax across every frame (NEVER flatten into a 2D cardboard "
        "cutout, fade, morph-dissolve, stall, or reverse direction). Locked static tripod camera, zero camera pan, zero zoom, zero floor "
        "shadows, zero turntable pedestal, completely rigid foliage with zero wind sway, exact hand-drawn botanical watercolor and fine "
        "dark ink outline style on every frame. Silent video."
    )


def build_flow_prompts(prep_meta: dict) -> dict[str, str]:
    """Build Google Flow / Omni Start-End video prompts tailored to a prepped plant."""
    pid = str(prep_meta.get("plant_id") or "")
    sci = str(prep_meta.get("scientific_name") or "").strip()
    label = str(prep_meta.get("label_ascii") or pid).strip()
    ptype = str(prep_meta.get("plant_type") or "shrub").strip()
    species_desc = f"{sci} ({label}, {ptype})" if sci else f"{label} ({ptype})"

    half_a = (
        f"One single continuous unbroken locked-camera 180-degree 3D studio turntable half-turn animation of this full-volume "
        f"three-dimensional {species_desc} plant (rendered in crisp botanical watercolor and fine dark ink line art) on a pure "
        "solid #FFFFFF seamless white background, with ZERO cuts, ZERO jump cuts, ZERO cross-dissolves, and ZERO pauses. "
        "Treat the plant as a solid, deeply three-dimensional spherical specimen whose branches, leaves, and blossoms extend outward "
        "in all 360 horizontal directions around its central stem—NOT a flat 2D paper cutout or cardboard sheet. Use the first "
        "image (0-degree front view) as the starting frame and the second image (180-degree rear view) as the final frame. "
        "The camera is bolted completely stationary—NEVER orbit the camera. Right from the very first frame, smoothly rotate the "
        "3D plant itself clockwise when viewed from above at a steady constant angular velocity around its fixed bottom-center trunk "
        "axis so that ALL near-side foreground branches and leaves in front of the trunk sweep continuously from viewer-RIGHT to "
        "viewer-LEFT across the screen (bringing the right-hand branches of the 0-degree view forward across the front center, while "
        "the left-hand branches recede behind the trunk from left to right) until arriving cleanly at the exact 180-degree rear view "
        "on the final frame. Maintain a plump, wide, lush 3D rounded crown silhouette (80% to 95% as wide as the front view) at mid-clip—"
        "NEVER flatten, thin out, reverse direction, or cross-dissolve. Rigid 3D physical rotation only, zero camera pan, zero zoom, "
        "zero floor shadows, zero turntable pedestal, zero wind sway, exact botanical watercolor and fine dark ink outline style on "
        "every frame. Silent video."
    )
    half_b = (
        f"One single continuous unbroken locked-camera 180-degree 3D studio turntable continuation half-turn animation of this "
        f"full-volume three-dimensional {species_desc} plant (rendered in crisp botanical watercolor and fine dark ink line art) "
        "on a pure solid #FFFFFF seamless white background, with ZERO cuts, ZERO jump cuts, ZERO cross-dissolves, and ZERO "
        "pauses. Treat the plant as a solid, deeply three-dimensional spherical specimen whose branches, leaves, and blossoms extend "
        "outward in all 360 horizontal directions around its central stem—NOT a flat 2D paper cutout or cardboard sheet. Use the "
        "first image (180-degree rear view) as the starting frame and the second image (0-degree front view) as the final frame. "
        "The camera is bolted completely stationary—NEVER orbit the camera. Right from the very first frame, continue rotating the "
        "3D plant in the exact same clockwise direction when viewed from above at a steady constant angular velocity around its fixed "
        "bottom-center trunk axis so that ALL near-side foreground branches and leaves in front of the trunk sweep continuously from "
        "viewer-RIGHT to viewer-LEFT across the screen (bringing the right-hand branches of the 180-degree view forward across the "
        "front center, while left-hand branches pass behind the trunk from left to right) until arriving cleanly at the exact 0-degree "
        "front view on the final frame. Maintain a plump, wide, lush 3D rounded crown silhouette (80% to 95% as wide as the front view) "
        "at mid-clip—NEVER flatten, thin out, reverse direction, bounce back, or cross-dissolve. Rigid 3D physical continuation only, "
        "zero camera pan, zero zoom, zero floor shadows, zero turntable pedestal, zero wind sway, exact botanical watercolor and fine "
        "dark ink outline style on every frame. Silent video."
    )
    single_360 = (
        f"One single continuous unbroken locked-camera 360-degree full revolution studio turntable animation of this full-volume "
        f"three-dimensional {species_desc} plant (rendered in crisp botanical watercolor and fine dark ink line art) on a pure "
        "solid #FFFFFF seamless white background, with ZERO cuts, ZERO jump cuts, ZERO cross-dissolves, and ZERO pauses. "
        "Treat the plant as a solid, deeply three-dimensional radial specimen whose branches, leaves, and blossoms extend outward "
        "in all 360 horizontal directions (maintaining about 65% to 90% crown width at both 90-degree and 270-degree side profiles)—"
        "NOT a flat 2D paper cutout. Use the provided 0-degree front view as both the exact starting frame and exact final loop frame. "
        "Right from the very first frame, smoothly rotate the entire 3D plant clockwise when viewed from above at a steady uniform angular velocity "
        "around its fixed bottom-center trunk or stem axis, passing clearly through the full 180-degree rear view at the midpoint of the clip "
        "(showing the back side of the canopy and branches facing away from the viewer) as well as the 90-degree right and 270-degree left profiles "
        "before continuing in the exact same clockwise direction back to the exact 0-degree front view on the final frame—"
        "NEVER reverse direction, bounce back, flatten into a 2D card, or sway in wind. Locked static tripod "
        "camera, zero pan, zero zoom, zero floor shadows, zero turntable pedestal, pure solid #FFFFFF background. Silent video."
    )
    q0 = _build_quarter_prompt_text(
        species_desc,
        "0-degree front view",
        "90-degree right-side view",
        "turning through a lush, full-volume 3D front-right three-quarter view as right-side branches swing smoothly toward the camera",
    )
    q1 = _build_quarter_prompt_text(
        species_desc,
        "90-degree right-side view",
        "180-degree rear view",
        "turning through a lush, full-volume 3D rear-right three-quarter view as back branches and foliage undersides swing smoothly into view",
    )
    q2 = _build_quarter_prompt_text(
        species_desc,
        "180-degree rear view",
        "270-degree left-side view",
        "turning through a lush, full-volume 3D rear-left three-quarter view as left-side branches swing smoothly toward the camera",
    )
    q3 = _build_quarter_prompt_text(
        species_desc,
        "270-degree left-side view",
        "0-degree front view",
        "turning through a lush, full-volume 3D front-left three-quarter view as front branches and blossoms swing smoothly back into view",
    )
    openloop_360 = (
        f"One single continuous unbroken locked-camera 3D studio turntable animation of this exact full-volume "
        f"three-dimensional {species_desc} plant (rendered in crisp botanical watercolor and fine dark ink line art) on a pure "
        "solid #FFFFFF seamless white background, with ZERO cuts, ZERO jump cuts, ZERO cross-dissolves, and ZERO pauses. "
        "Use this image as the exact starting frame (0-degree front view). The camera is bolted completely stationary—NEVER orbit, "
        "pan, or zoom the camera. Right from the very first frame, smoothly and continuously rotate the entire 3D plant clockwise "
        "when viewed from above at a steady uniform angular velocity (45 degrees per second) around its fixed bottom-center trunk "
        "or stem axis: all near-side foreground branches and leaves in front of the trunk sweep continuously from viewer-RIGHT to "
        "viewer-LEFT across the screen, while far-side branches pass in 3D parallax from left to right behind the trunk. Pass "
        "smoothly through the 90-degree right-side view, the true 180-degree rear view (where dense rear foliage naturally wraps "
        "behind and occludes the front trunk fork), and the 270-degree left-side view while maintaining a plump, rounded 3D "
        "spherical crown silhouette (80% to 95% as wide as the front view) and crisp ink outlines on every frame—NEVER reverse "
        "direction, oscillate, cross-dissolve, flatten into a 2D card, or sway in wind. Pure solid #FFFFFF background, zero floor "
        "shadows, zero turntable pedestal. Silent video."
    )
    return {
        "half_a": half_a,
        "half_b": half_b,
        "single_360": single_360,
        "openloop_360": openloop_360,
        "q0": q0,
        "q1": q1,
        "q2": q2,
        "q3": q3,
    }


def write_flow_prompt_files(prep_meta: dict, run_dir: Path) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    prompts = build_flow_prompts(prep_meta)
    json_path = run_dir / "flow_prompts.json"
    txt_path = run_dir / "flow_prompts.txt"
    json_path.write_text(json.dumps(prompts, ensure_ascii=False, indent=2), encoding="utf-8")

    pid = str(prep_meta.get("plant_id") or "")
    zh = str(prep_meta.get("display_name") or pid)
    sci = str(prep_meta.get("scientific_name") or "")
    iou = prep_meta.get("mirror_silhouette_iou", "")
    lines = [
        f"=== {zh} ({pid}) {sci} | IoU={iou} | key_mode={prep_meta.get('resolved_key_mode', 'pockets')} ===",
        "",
        "[1] Half A (000_front.png -> 180_rear.png)",
        prompts["half_a"],
        "",
        "[2] Half B (180_rear.png -> 000_front.png)",
        prompts["half_b"],
        "",
        "[3] Single 360 Loop Test (Start=000_front.png, Optional End=000_front.png)",
        prompts["single_360"],
        "",
        "[4] Quarter Q0 (000_front.png -> 090_right.png)",
        prompts["q0"],
        "",
        "[5] Quarter Q1 (090_right.png -> 180_rear.png)",
        prompts["q1"],
        "",
        "[6] Quarter Q2 (180_rear.png -> 270_left.png)",
        prompts["q2"],
        "",
        "[7] Quarter Q3 (270_left.png -> 000_front.png)",
        prompts["q3"],
        "",
    ]
    txt_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "prompts": prompts,
        "flow_prompts_json": str(json_path),
        "flow_prompts_txt": str(txt_path),
    }


def export_flow_bundle(
    plant_id: str,
    run_dir: Path,
    prep_meta: dict,
    export_root: Path | None = None,
) -> Path:
    """Copy ready-to-upload Flow start/end frames, check sheet, and prompts into a friendly folder."""
    root = export_root if export_root is not None else (RUNS_ROOT.parent / "flow_export")
    raw_name = str(prep_meta.get("display_name") or prep_meta.get("label_ascii") or plant_id).strip()
    safe_name = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", raw_name).strip("_") or plant_id
    bundle_dir = root / f"{plant_id}_{safe_name}"
    bundle_dir.mkdir(parents=True, exist_ok=True)

    txt_src = run_dir / "flow_prompts.txt"
    if not txt_src.exists():
        write_flow_prompt_files(prep_meta, run_dir)

    copy_map = [
        (run_dir / "ref_000.png", bundle_dir / "000_front.png"),
        (run_dir / "ref_180.png", bundle_dir / "180_rear.png"),
        (run_dir / "ref_000_vs_180_check.jpg", bundle_dir / "check_000_vs_180.jpg"),
        (txt_src, bundle_dir / "prompts.txt"),
    ]
    if (run_dir / "ref_090.png").exists():
        copy_map.append((run_dir / "ref_090.png", bundle_dir / "090_right.png"))
    if (run_dir / "ref_270.png").exists():
        copy_map.append((run_dir / "ref_270.png", bundle_dir / "270_left.png"))
    if (run_dir / "ref_4views_check.jpg").exists():
        copy_map.append((run_dir / "ref_4views_check.jpg", bundle_dir / "check_4views.jpg"))
    for src, dst in copy_map:
        if src.exists():
            shutil.copy2(src, dst)
    return bundle_dir


def run_prep_stage(args: argparse.Namespace, rec: dict, run_dir: Path) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    ai = rec.get("ai_analysis") or {}
    sci = str(ai.get("scientific_name") or "").strip()
    zh = str(ai.get("zh_name") or rec.get("display_name") or args.plant_id).strip()
    ptype = str(ai.get("plant_type") or "shrub").strip()
    label_ascii = _extract_ascii_genus(rec, args.plant_id)
    species_desc = f"{sci} ({label_ascii}, {ptype})" if sci else f"{label_ascii} ({ptype})"

    front_src = _resolve_front_source(args.plant_id, rec, args.front_image)
    if front_src is not None and front_src.exists():
        raw_front_img = Image.open(front_src)
        front_rgba, detected_bg = _extract_clean_rgba(raw_front_img, white_key_mode="border_only")
        src_desc = str(front_src)
    else:
        front_rgba = _composite_manifest_rgba(rec)
        if front_rgba is None:
            raise RuntimeError(f"Could not locate high-res or manifest layers for {args.plant_id}")
        detected_bg = "manifest_rgba"
        src_desc = f"manifest:{rec.get('path_prefix')}"

    auto_km, bright_ratio = _detect_auto_key_mode(front_rgba)
    resolved_key_mode = auto_km if args.key_mode == "auto" else args.key_mode

    ref_000_path = run_dir / "ref_000.png"
    ref_000_sq_path = run_dir / "ref_000_sq.png"
    frame0, sq0, anchor0 = _calibrate_and_align_16x9(front_rgba, target_crown_h=540.0, plant_type=ptype)
    frame0.save(ref_000_path)
    sq0.save(ref_000_sq_path)

    if args.mode in ("single360", "openloop"):
        prep_meta = {
            "plant_id": args.plant_id,
            "mode": args.mode,
            "display_name": zh,
            "label_ascii": label_ascii,
            "scientific_name": sci,
            "plant_type": ptype,
            "front_source": src_desc,
            "front_bg": detected_bg,
            "back_source": None,
            "back_bg": None,
            "front_anchor_uv": anchor0,
            "back_anchor_uv": None,
            "mirror_silhouette_iou": None,
            "bright_white_fg_ratio": bright_ratio,
            "resolved_key_mode": resolved_key_mode,
            "root_width": float(rec.get("root_width") or 22.0),
            "gallery_height_px": _pick_gallery_height(rec),
            "ref_000": str(ref_000_path),
            "ref_180": None,
            "check_jpg": None,
            "qc_status": "PASS",
        }
        prompt_info = write_flow_prompt_files(prep_meta, run_dir)
        prep_meta["flow_prompts_json"] = prompt_info["flow_prompts_json"]
        prep_meta["flow_prompts_txt"] = prompt_info["flow_prompts_txt"]

        (run_dir / "prep_meta.json").write_text(json.dumps(prep_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(prep_meta, ensure_ascii=False, indent=2))
        return prep_meta

    ref_180_raw = run_dir / "ref_180_raw.png"
    if args.back_image is not None:
        if not args.back_image.exists():
            raise FileNotFoundError(f"Back image not found: {args.back_image}")
        Image.open(args.back_image).save(ref_180_raw)
        back_source = str(args.back_image)
    elif (not ref_180_raw.exists()) or args.force:
        _synthesize_rear_image(ref_000_sq_path, ref_180_raw, species_desc, args.image_model, args.timeout)
        back_source = f"generated:{args.image_model}"
    else:
        back_source = f"cached:{ref_180_raw}"

    raw_back_img = Image.open(ref_180_raw)
    back_rgba, back_bg = _extract_clean_rgba(raw_back_img, white_key_mode="border_only")
    ref_180_path = run_dir / "ref_180.png"
    mirrored_back_anchor = [round(1.0 - anchor0[0], 4), round(anchor0[1], 4)]
    frame180, _, anchor180 = _calibrate_and_align_16x9(
        back_rgba, target_crown_h=540.0, override_anchor_uv=mirrored_back_anchor
    )
    frame180.save(ref_180_path)

    mirror_iou = _compute_mirror_iou(ref_000_path, ref_180_path)
    if mirror_iou < 0.78:
        print(f"[prep WARNING] {args.plant_id} mirror_silhouette_iou={mirror_iou:.4f} < 0.78 (risk of snap/ghost in 2half)")

    check_jpg = run_dir / "ref_000_vs_180_check.jpg"
    _make_prep_comparison_jpg(
        ref_000_path,
        ref_180_path,
        check_jpg,
        f"{args.plant_id} {label_ascii} 0-deg ({detected_bg})",
        f"{args.plant_id} {label_ascii} 180-deg ({back_bg}) IoU={mirror_iou:.3f}",
    )

    prep_meta = {
        "plant_id": args.plant_id,
        "mode": args.mode,
        "display_name": zh,
        "label_ascii": label_ascii,
        "scientific_name": sci,
        "plant_type": ptype,
        "front_source": src_desc,
        "front_bg": detected_bg,
        "back_source": back_source,
        "back_bg": back_bg,
        "front_anchor_uv": anchor0,
        "back_anchor_uv": anchor180,
        "mirror_silhouette_iou": mirror_iou,
        "bright_white_fg_ratio": bright_ratio,
        "resolved_key_mode": resolved_key_mode,
        "root_width": float(rec.get("root_width") or 22.0),
        "gallery_height_px": _pick_gallery_height(rec),
        "ref_000": str(ref_000_path),
        "ref_180": str(ref_180_path),
        "check_jpg": str(check_jpg),
    }

    if args.mode == "4quarter":
        front_w = _measure_fg_width_px(ref_000_path)
        ref_090_raw = run_dir / "ref_090_raw.png"
        generated_090 = False
        if args.right_image is not None:
            if not args.right_image.exists():
                raise FileNotFoundError(f"Right-side image not found: {args.right_image}")
            Image.open(args.right_image).save(ref_090_raw)
            right_source = str(args.right_image)
        elif (not ref_090_raw.exists()) or args.force:
            _synthesize_side_image(ref_000_sq_path, ref_090_raw, species_desc, 90, args.image_model, args.timeout)
            right_source = f"generated:{args.image_model}"
            generated_090 = True
        else:
            right_source = f"cached:{ref_090_raw}"

        right_rgba, right_bg = _extract_clean_rgba(Image.open(ref_090_raw), white_key_mode="border_only")
        ref_090_path = run_dir / "ref_090.png"
        ref_090_sq_path = run_dir / "ref_090_sq.png"
        frame90, sq90, anchor90 = _calibrate_and_align_16x9(right_rgba, target_crown_h=540.0, plant_type=ptype)
        frame90.save(ref_090_path)
        sq90.save(ref_090_sq_path)

        right_w = _measure_fg_width_px(ref_090_path)
        right_width_ratio = round(right_w / max(front_w, 1), 3)
        min_side_ratio = 0.68
        if generated_090 and right_width_ratio < min_side_ratio:
            print(
                f"[4quarter prep RETRY] {args.plant_id} 90-deg side view too narrow "
                f"(width_ratio={right_width_ratio:.3f} < {min_side_ratio}); retrying once..."
            )
            retry_raw = run_dir / "ref_090_retry_raw.png"
            retry_16x9 = run_dir / "ref_090_retry.png"
            retry_sq = run_dir / "ref_090_retry_sq.png"
            _synthesize_side_image(ref_000_sq_path, retry_raw, species_desc, 90, args.image_model, args.timeout)
            r_rgba, r_bg = _extract_clean_rgba(Image.open(retry_raw), white_key_mode="border_only")
            r_frame90, r_sq90, r_anchor90 = _calibrate_and_align_16x9(r_rgba, target_crown_h=540.0, plant_type=ptype)
            r_frame90.save(retry_16x9)
            r_sq90.save(retry_sq)
            r_w = _measure_fg_width_px(retry_16x9)
            r_ratio = round(r_w / max(front_w, 1), 3)
            if r_ratio >= right_width_ratio:
                shutil.move(str(retry_raw), str(ref_090_raw))
                shutil.move(str(retry_16x9), str(ref_090_path))
                shutil.move(str(retry_sq), str(ref_090_sq_path))
                right_bg, anchor90, right_w, right_width_ratio = r_bg, r_anchor90, r_w, r_ratio
                right_source = f"generated_retry:{args.image_model}"
                print(f"[4quarter prep RETRY] Adopted wider 90-deg retry (width_ratio={right_width_ratio:.3f})")
            else:
                for p_tmp in (retry_raw, retry_16x9, retry_sq):
                    p_tmp.unlink(missing_ok=True)
                print(f"[4quarter prep RETRY] Kept attempt 1 (width_ratio={right_width_ratio:.3f} > retry {r_ratio:.3f})")

        ref_270_raw = run_dir / "ref_270_raw.png"
        if args.left_image is not None:
            if not args.left_image.exists():
                raise FileNotFoundError(f"Left-side image not found: {args.left_image}")
            Image.open(args.left_image).save(ref_270_raw)
            left_source = str(args.left_image)
        elif (not ref_270_raw.exists()) or args.force or generated_090:
            _synthesize_side_image(ref_090_sq_path, ref_270_raw, species_desc, 270, args.image_model, args.timeout)
            left_source = f"generated:{args.image_model}"
        else:
            left_source = f"cached:{ref_270_raw}"

        left_rgba, left_bg = _extract_clean_rgba(Image.open(ref_270_raw), white_key_mode="border_only")
        ref_270_path = run_dir / "ref_270.png"
        mirrored_side_anchor = [round(1.0 - anchor90[0], 4), round(anchor90[1], 4)]
        frame270, _, anchor270 = _calibrate_and_align_16x9(
            left_rgba, target_crown_h=540.0, override_anchor_uv=mirrored_side_anchor
        )
        frame270.save(ref_270_path)
        left_w = _measure_fg_width_px(ref_270_path)
        left_width_ratio = round(left_w / max(front_w, 1), 3)

        check_4views_jpg = run_dir / "ref_4views_check.jpg"
        _make_4views_comparison_jpg(
            [ref_000_path, ref_090_path, ref_180_path, ref_270_path],
            [
                f"{args.plant_id} {label_ascii} 0d (w={front_w}px)",
                f"90d Right (r={right_width_ratio:.2f})",
                f"180d Rear (IoU={mirror_iou:.2f})",
                f"270d Left (r={left_width_ratio:.2f})",
            ],
            check_4views_jpg,
        )
        prep_meta.update(
            {
                "right_source": right_source,
                "right_bg": right_bg,
                "left_source": left_source,
                "left_bg": left_bg,
                "right_anchor_uv": anchor90,
                "left_anchor_uv": anchor270,
                "front_width_px": front_w,
                "right_width_px": right_w,
                "left_width_px": left_w,
                "right_width_ratio": right_width_ratio,
                "left_width_ratio": left_width_ratio,
                "ref_090": str(ref_090_path),
                "ref_270": str(ref_270_path),
                "check_4views_jpg": str(check_4views_jpg),
            }
        )

    side_ok = True if args.mode != "4quarter" else (prep_meta.get("right_width_ratio", 1.0) >= 0.65)
    prep_meta["qc_status"] = "PASS" if (mirror_iou >= 0.78 and side_ok) else "REVIEW"
    prompt_info = write_flow_prompt_files(prep_meta, run_dir)
    prep_meta["flow_prompts_json"] = prompt_info["flow_prompts_json"]
    prep_meta["flow_prompts_txt"] = prompt_info["flow_prompts_txt"]
    export_flow_bundle(args.plant_id, run_dir, prep_meta)

    (run_dir / "prep_meta.json").write_text(json.dumps(prep_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(prep_meta, ensure_ascii=False, indent=2))
    return prep_meta


def _measure_frame_fg_width_arr(frame_rgb: np.ndarray) -> int:
    mask = (255 - frame_rgb[:, :, :3].min(axis=2)) > 45
    xs = np.where(mask.sum(axis=0) >= 3)[0]
    return int(xs.max() - xs.min() + 1) if len(xs) else 0


def _compute_window_color_and_width_jumps(frames: np.ndarray, num_windows: int = 8) -> dict:
    n = len(frames)
    edges = np.linspace(0, n, num_windows + 1, dtype=int)
    front_w = max(1, _measure_frame_fg_width_arr(frames[0]))
    win_rgb: list[np.ndarray | None] = []
    win_w: list[float] = []
    for k in range(num_windows):
        a, b = int(edges[k]), max(int(edges[k]) + 1, int(edges[k + 1]))
        sub = frames[a:b]
        w_vals = [_measure_frame_fg_width_arr(fr) for fr in sub]
        win_w.append(float(np.mean(w_vals)))
        mid_fr = sub[len(sub) // 2][:, :, :3]
        fmask = extract_foliage_pigment_mask(mid_fr)
        if int(fmask.sum()) >= 32:
            win_rgb.append(mid_fr[fmask].astype(np.float64).mean(axis=0))
        else:
            fg = (255 - mid_fr.min(axis=2)) > 45
            win_rgb.append(mid_fr[fg].astype(np.float64).mean(axis=0) if int(fg.sum()) >= 32 else None)

    c_jumps = [
        float(np.abs(win_rgb[i + 1] - win_rgb[i]).mean())
        for i in range(len(win_rgb) - 1)
        if win_rgb[i] is not None and win_rgb[i + 1] is not None
    ]
    w_jumps = [abs(win_w[i + 1] - win_w[i]) / float(front_w) for i in range(len(win_w) - 1)]
    return {
        "max_color_jump_l1": round(max(c_jumps) if c_jumps else 0.0, 3),
        "max_width_jump_ratio": round(max(w_jumps) if w_jumps else 0.0, 4),
    }


def _compute_frame_stats(frames: np.ndarray) -> dict:
    n = len(frames)
    if n < 8:
        raise RuntimeError(f"Decoded too few frames ({n})")
    frames_f = frames.astype(np.float32)
    diffs = [float(np.abs(frames_f[i + 1] - frames_f[i]).mean()) for i in range(n - 1)]
    med = float(np.median(diffs))
    mx = float(max(diffs))
    ratio = round(mx / max(med, 1e-6), 2)
    top5 = sorted([(round(d, 2), idx) for idx, d in enumerate(diffs)], reverse=True)[:5]

    widths = [_measure_frame_fg_width_arr(f) for f in frames]
    min_w = min(widths)
    max_w = max(widths)
    min_w_frame = widths.index(min_w)
    ref_w = max(widths[0], widths[-1], 1)
    sh = _compute_segment_sharpness(frames)
    med_sh = float(np.median(sh)) if len(sh) else 0.0
    min_sh_ratio = round(float(np.min(sh)) / max(med_sh, 1e-6), 3) if med_sh >= 1.0 else 1.0
    blur_frames = int(np.sum(sh < 0.78 * med_sh)) if med_sh >= 1.0 else 0
    win_jumps = _compute_window_color_and_width_jumps(frames, num_windows=8)

    return {
        "total_frames": int(n),
        "median_diff": round(med, 3),
        "max_diff": round(mx, 3),
        "cut_spike_ratio": ratio,
        "top_5_jumps": top5,
        "front_width_px": int(widths[0]),
        "end_width_px": int(widths[-1]),
        "max_width_px": int(max_w),
        "min_width_px": int(min_w),
        "min_width_frame": int(min_w_frame),
        "min_width_ratio": round(min_w / ref_w, 3),
        "sharpness_median": round(med_sh, 2),
        "sharpness_min_ratio": min_sh_ratio,
        "blur_frames": blur_frames,
        "max_color_jump_l1": win_jumps["max_color_jump_l1"],
        "max_width_jump_ratio": win_jumps["max_width_jump_ratio"],
        "motion_profile": compute_motion_profile(frames, num_windows=8),
    }


def _analyze_mp4(mp4_path: Path) -> tuple[np.ndarray, dict]:
    import imageio.v3 as iio

    frames = iio.imread(str(mp4_path), plugin="FFMPEG")
    if len(frames) < 8:
        raise RuntimeError(f"Decoded too few frames ({len(frames)}) from {mp4_path}")
    return frames, _compute_frame_stats(frames)


def _maybe_trim_tail_snap(mp4_path: Path, trimmed_mp4_path: Path, chained_png_path: Path) -> tuple[Path, Path, dict]:
    import imageio.v3 as iio

    frames, stats = _analyze_mp4(mp4_path)
    n = len(frames)
    ratio = float(stats["cut_spike_ratio"])
    max_idx = int(stats["top_5_jumps"][0][1])

    if ratio >= 2.2 and max_idx >= int(n * 0.65) and max_idx >= 36:
        trimmed = frames[: max_idx + 1]
        cand_stats = _compute_frame_stats(trimmed)
        if float(cand_stats["cut_spike_ratio"]) < ratio * 0.85:
            iio.imwrite(str(trimmed_mp4_path), trimmed, plugin="FFMPEG", fps=24)
            _, trimmed_stats = _analyze_mp4(trimmed_mp4_path)
            trimmed_stats["auto_trimmed_at_frame"] = max_idx
            trimmed_stats["orig_cut_spike_ratio"] = ratio
            Image.fromarray(trimmed[-1]).save(chained_png_path)
            print(
                f"[auto-heal] Trimmed tail snap on {mp4_path.name} at frame {max_idx}: "
                f"cut_spike_ratio {ratio} -> {trimmed_stats['cut_spike_ratio']}"
            )
            return trimmed_mp4_path, chained_png_path, trimmed_stats

    if trimmed_mp4_path.exists():
        trimmed_mp4_path.unlink()
    Image.fromarray(frames[-1]).save(chained_png_path)
    return mp4_path, chained_png_path, stats


def _extract_output_video(interaction):
    output_video = _find_output_video(interaction)
    if output_video is not None:
        return output_video
    for item in reversed(getattr(interaction, "outputs", None) or []):
        if getattr(item, "type", None) == "video":
            return item
    return None


def _get_interaction_with_retry(client, interaction_id: str, omni_mod, max_attempts: int = 4):
    from google.genai import errors

    last_err = None
    for attempt in range(1, max_attempts + 1):
        try:
            return client.interactions.get(interaction_id, api_version="v1beta", timeout=30.0)
        except errors.APIError:
            raise
        except Exception as exc:
            last_err = exc
            print(
                f"Transient GET error ({attempt}/{max_attempts}) for {interaction_id}: "
                f"{omni_mod.sanitize_error(exc)}"
            )
            if attempt < max_attempts:
                time.sleep(3.0)
    raise RuntimeError(
        f"Polling interaction {interaction_id} failed after {max_attempts} network retries: "
        f"{omni_mod.sanitize_error(last_err)}"
    )


def _generate_single_half_video(
    client,
    omni_mod,
    first_uri: str,
    first_mime: str,
    last_uri: str | None,
    last_mime: str | None,
    prompt_text: str,
    out_mp4: Path,
    model: str,
    duration: str,
    resolution: str,
    timeout: int,
    force: bool = False,
) -> tuple[str | None, float]:
    from google import genai
    from google.genai import errors

    input_parts = [
        {"type": "image", "uri": first_uri, "mime_type": first_mime},
    ]
    if last_uri and last_mime:
        input_parts.append({"type": "image", "uri": last_uri, "mime_type": last_mime})
    input_parts.append({"type": "text", "text": prompt_text})
    video_config = {
        "type": "video",
        "delivery": "uri",
        "aspect_ratio": "16:9",
        "duration": omni_mod.parse_and_validate_duration(duration),
        "resolution": omni_mod.parse_and_validate_resolution(resolution),
    }
    id_file = out_mp4.with_suffix(".interaction_id.txt")
    t0 = time.time()
    interaction = None
    interaction_id = None

    if id_file.exists() and not force:
        saved_id = id_file.read_text(encoding="utf-8").strip()
        if saved_id:
            interaction_id = saved_id
            print(f"Resuming polling for existing interaction {interaction_id}...")
            try:
                interaction = _get_interaction_with_retry(client, interaction_id, omni_mod)
            except errors.APIError as e:
                raise RuntimeError(f"API Error resuming interaction {interaction_id}: {omni_mod.sanitize_error(e)}")

    last_log_t = t0
    for create_attempt in range(1, 4):
        if interaction is None:
            try:
                interaction = client.interactions.create(
                    api_version="v1beta",
                    model=model,
                    input=input_parts,
                    response_format=video_config,
                    background=True,
                    timeout=60.0,
                )
            except errors.APIError as e:
                err_msg = str(e).lower()
                if getattr(e, "code", None) == 400 and "background" in err_msg:
                    print(
                        f"background=True unsupported for '{model}' ({omni_mod.sanitize_error(e)}); "
                        "falling back once to synchronous create (attempts=1)..."
                    )
                    try:
                        interaction = client.interactions.create(
                            api_version="v1beta",
                            model=model,
                            input=input_parts,
                            response_format=video_config,
                            timeout=float(timeout),
                        )
                    except errors.APIError as sync_err:
                        raise RuntimeError(f"API Error generating video: {omni_mod.sanitize_error(sync_err)}")
                else:
                    raise RuntimeError(f"API Error generating video: {omni_mod.sanitize_error(e)}")

            interaction_id = getattr(interaction, "id", None)
            if interaction_id:
                id_file.write_text(str(interaction_id), encoding="utf-8")

        succeeded = False
        while True:
            status = str(getattr(interaction, "status", "") or "").lower()
            if status in ("failed", "incomplete"):
                err_obj = (
                    getattr(interaction, "errors", None)
                    or getattr(interaction, "error", None)
                    or getattr(interaction, "status_message", None)
                )
                if err_obj is None and hasattr(interaction, "model_dump"):
                    dump = interaction.model_dump(exclude_none=True)
                    err_obj = {k: dump[k] for k in ("status", "errors", "error", "status_message") if k in dump}
                err_detail = omni_mod.sanitize_error(err_obj) if err_obj else "none"
                is_quota_err = "RESOURCE_EXHAUSTED" in err_detail.upper()
                if id_file.exists():
                    id_file.unlink()
                if is_quota_err:
                    if create_attempt == 1:
                        wait_s = 20.0
                        print(
                            f"[omni retry {create_attempt}/3] Interaction {interaction_id} ended with status={status}, "
                            f"detail={err_detail}; sleeping {wait_s:.0f}s before recreating once..."
                        )
                        time.sleep(wait_s)
                        interaction = None
                        interaction_id = None
                        break
                    raise RuntimeError(
                        f"GEMINI_RESOURCE_EXHAUSTED: Interaction {interaction_id} ended with status={status}, detail={err_detail}"
                    )
                if create_attempt < 3:
                    wait_s = 8.0 * create_attempt
                    print(
                        f"[omni retry {create_attempt}/3] Interaction {interaction_id} ended with status={status}, "
                        f"detail={err_detail}; sleeping {wait_s:.0f}s before recreating..."
                    )
                    time.sleep(wait_s)
                    interaction = None
                    interaction_id = None
                    break
                raise RuntimeError(f"Interaction {interaction_id} ended with status={status}, detail={err_detail}")
            if status == "cancelled":
                err_obj = (
                    getattr(interaction, "errors", None)
                    or getattr(interaction, "error", None)
                    or getattr(interaction, "status_message", None)
                )
                err_detail = omni_mod.sanitize_error(err_obj) if err_obj else "none"
                if id_file.exists():
                    id_file.unlink()
                raise RuntimeError(f"Interaction {interaction_id} ended with status={status}, detail={err_detail}")

            output_video = _extract_output_video(interaction)
            if status == "completed":
                succeeded = True
                break
            if status == "" and output_video is not None:
                succeeded = True
                break
            if status not in ("in_progress", "queued", "running", "pending", "", "failed", "incomplete", "cancelled"):
                succeeded = True
                break

            if time.time() - t0 > float(timeout):
                raise TimeoutError(
                    f"Polling interaction {interaction_id} exceeded {timeout}s; re-run to resume without re-creating"
                )
            if not interaction_id:
                succeeded = True
                break

            time.sleep(5.0)
            try:
                interaction = _get_interaction_with_retry(client, interaction_id, omni_mod)
            except errors.APIError as e:
                raise RuntimeError(f"API Error polling interaction {interaction_id}: {omni_mod.sanitize_error(e)}")

            now = time.time()
            if now - last_log_t >= 15.0:
                cur_status = str(getattr(interaction, "status", "") or "")
                print(f"Polling {interaction_id}... status={cur_status} ({now - t0:.1f}s elapsed)")
                last_log_t = now
        if succeeded:
            break

    output_video = _extract_output_video(interaction)
    if not output_video:
        raise RuntimeError(
            f"No video output in interaction {interaction_id} (status={getattr(interaction, 'status', None)})"
        )

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    if getattr(output_video, "uri", None):
        try:
            omni_mod.download_video_file(output_video, str(out_mp4), client=client)
        except Exception as dl_err:
            print(f"Retrying download with default client: {omni_mod.sanitize_error(dl_err)}")
            omni_mod.download_video_file(output_video, str(out_mp4), client=genai.Client())
    elif getattr(output_video, "data", None):
        raw = output_video.data
        raw_bytes = raw if isinstance(raw, (bytes, bytearray)) else base64.b64decode(raw)
        out_mp4.write_bytes(raw_bytes)
    else:
        raise RuntimeError(f"Video output lacked uri and data in {interaction_id}")

    if not out_mp4.exists() or out_mp4.stat().st_size == 0:
        raise RuntimeError(f"Downloaded video file missing or empty: {out_mp4}")

    if id_file.exists():
        id_file.unlink()

    return interaction_id, round(time.time() - t0, 2)


def _save_preview_grid(labeled_frames: list[tuple[str, np.ndarray]], cols: int, rows: int, out_jpg: Path) -> None:
    cell_w, cell_h = 240, 200
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)

    for idx_pos, (label, arr) in enumerate(labeled_frames[: cols * rows]):
        r, c = divmod(idx_pos, cols)
        x0, y0 = c * cell_w, r * cell_h
        fh, fw, _ = arr.shape
        cx = fw // 2
        half_crop = min(fh // 2, cx, fw - cx)
        sq = Image.fromarray(arr[:, cx - half_crop : cx + half_crop, :]).resize(
            (cell_w - 8, cell_h - 24), Image.Resampling.LANCZOS
        )
        sheet.paste(sq, (x0 + 4, y0 + 2))
        draw.rectangle([x0, y0, x0 + cell_w - 1, y0 + cell_h - 1], outline=(210, 210, 210), width=1)
        draw.text((x0 + 8, y0 + cell_h - 18), label, fill=(20, 20, 20))

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_jpg, quality=90)


def _save_combined_preview(frames_a: np.ndarray, frames_b: np.ndarray, out_jpg: Path) -> None:
    idx_a = np.linspace(0, max(0, len(frames_a) - 2), 18, dtype=int)
    idx_b = np.linspace(0, max(0, len(frames_b) - 2), 18, dtype=int)
    combined = [("A", int(k), frames_a[int(k)]) for k in idx_a] + [("B", int(k), frames_b[int(k)]) for k in idx_b]
    labeled = [(f"F{idx_pos:02d} ({tag}#{f_idx})", arr) for idx_pos, (tag, f_idx, arr) in enumerate(combined)]
    _save_preview_grid(labeled, 6, 6, out_jpg)


def _save_single_segment_preview(frames: np.ndarray, tag: str, out_jpg: Path) -> None:
    idxs = np.linspace(0, max(0, len(frames) - 1), 9, dtype=int)
    labeled = [(f"{tag}#{int(k)}", frames[int(k)]) for k in idxs]
    _save_preview_grid(labeled, 3, 3, out_jpg)


def _save_four_quarter_preview(quarter_frames: list[tuple[str, np.ndarray]], out_jpg: Path) -> None:
    labeled: list[tuple[str, np.ndarray]] = []
    idx_pos = 0
    for qtag, frames in quarter_frames:
        idxs = np.linspace(0, max(0, len(frames) - 2), 9, dtype=int)
        for k in idxs:
            labeled.append((f"F{idx_pos:02d} ({qtag.upper()}#{int(k)})", frames[int(k)]))
            idx_pos += 1
    _save_preview_grid(labeled, 6, 6, out_jpg)


def _save_single360_preview(frames: np.ndarray, out_jpg: Path) -> None:
    idxs = np.linspace(0, max(0, len(frames) - 2), 36, dtype=int)
    labeled = [(f"F{idx_pos:02d} (S#{int(f_idx)})", frames[int(f_idx)]) for idx_pos, f_idx in enumerate(idxs)]
    _save_preview_grid(labeled, 6, 6, out_jpg)


def _clean_video_frame_for_upload(
    frame_rgb: np.ndarray,
    out_png: Path,
    plant_type: str = "tree",
    ref_000_path: Path | None = None,
) -> dict:
    """Re-extract foreground, lock foliage CIE Lab palette + aspect width to ref_000, and align on 1280x720."""
    arr = _mask_16x9_corner_watermark(frame_rgb)[:, :, :3].copy()
    pil_raw = Image.fromarray(arr, mode="RGB").filter(ImageFilter.UnsharpMask(radius=1.2, percent=115, threshold=3))
    rgba_pil, _ = _extract_clean_rgba(pil_raw, white_key_mode="border_only")
    rgba_arr = np.array(rgba_pil, dtype=np.uint8)
    sx_applied = 1.0
    color_locked = False

    if ref_000_path is not None and ref_000_path.exists():
        ref_rgba_pil, _ = _extract_clean_rgba(Image.open(ref_000_path), white_key_mode="border_only")
        ref_arr = np.array(ref_rgba_pil, dtype=np.uint8)
        ref_stats = compute_foliage_lab_stats(ref_arr[:, :, :3], ref_arr[:, :, 3])
        if ref_stats is not None:
            rgba_arr = harmonize_foliage_rgba_to_stats(rgba_arr, ref_stats, l_blend=0.45, ab_blend=0.85)
            color_locked = True
        ry, rx = np.where(ref_arr[:, :, 3] > 12)
        cy, cx = np.where(rgba_arr[:, :, 3] > 12)
        if len(rx) > 0 and len(cx) > 0:
            ref_w = int(rx.max() - rx.min() + 1)
            ref_h = int(ry.max() - ry.min() + 1)
            cur_w = int(cx.max() - cx.min() + 1)
            cur_h = int(cy.max() - cy.min() + 1)
            ref_aspect = float(ref_w) / max(float(ref_h), 1.0)
            cur_aspect = float(cur_w) / max(float(cur_h), 1.0)
            if ref_aspect >= 0.65 and (0.72 * ref_aspect <= cur_aspect <= 1.25 * ref_aspect) and abs(cur_aspect - ref_aspect) > 0.012 * ref_aspect:
                sx_applied = float(np.clip(ref_aspect / max(cur_aspect, 1e-4), 0.90, 1.14))
                rgba_pil = Image.fromarray(rgba_arr, mode="RGBA").resize(
                    (max(1, int(round(rgba_arr.shape[1] * sx_applied))), rgba_arr.shape[0]),
                    Image.Resampling.LANCZOS,
                )
            else:
                rgba_pil = Image.fromarray(rgba_arr, mode="RGBA")
        else:
            rgba_pil = Image.fromarray(rgba_arr, mode="RGBA")
    else:
        rgba_pil = Image.fromarray(rgba_arr, mode="RGBA")

    aligned_16x9, _, _ = _calibrate_and_align_16x9(rgba_pil, target_crown_h=540.0, plant_type=plant_type)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    aligned_16x9.save(out_png)
    return {
        "color_locked": color_locked,
        "sx_applied": round(sx_applied, 4),
        "out_width_px": _measure_frame_fg_width_arr(np.array(aligned_16x9, dtype=np.uint8)),
    }


def _run_openloop_video_stage(
    args: argparse.Namespace,
    prep_meta: dict,
    run_dir: Path,
    client,
    omni_mod,
    species_desc: str,
) -> dict:
    import imageio.v3 as iio

    open_mp4 = run_dir / "openloop_raw.mp4"
    prefix_mp4 = run_dir / "openloop_prefix.mp4"
    self_trim_mp4 = run_dir / "openloop_self360.mp4"
    piv_png = run_dir / "openloop_piv.png"
    close_mp4 = run_dir / "openloop_close.mp4"
    plan_path = run_dir / "openloop_plan.json"

    open_duration = "6s" if getattr(args, "duration", "3s") == "3s" else args.duration
    need_open = args.force or not open_mp4.exists()

    def _eval_open_qc(st: dict) -> tuple[bool, float, list[str]]:
        mp = st.get("motion_profile") or {}
        rev = int(mp.get("reversal_windows", 0))
        net_dx = float(mp.get("net_dx", 0.0))
        spike = float(st.get("cut_spike_ratio", 1.0))
        min_wr = float(st.get("min_width_ratio", 1.0))
        reasons: list[str] = []
        if rev > 0:
            reasons.append(f"reversal_windows={rev}")
        if abs(net_dx) < 110.0:
            reasons.append(f"insufficient_spin_dx={net_dx}")
        if spike > 2.15:
            reasons.append(f"cut_spike_ratio={spike}")
        if min_wr < 0.62:
            reasons.append(f"min_width_ratio={min_wr}")
        # Prefer negative net_dx (CW right-to-left) slightly, while penalizing reversals & cuts heavily
        dir_bonus = 15.0 if net_dx <= -110.0 else 0.0
        score = (
            (-rev * 80.0)
            + min(abs(net_dx), 360.0) * 0.25
            + dir_bonus
            - max(0.0, spike - 1.5) * 30.0
            + min_wr * 25.0
        )
        return len(reasons) == 0, round(score, 3), reasons

    uri_000, mime_000 = _upload_and_wait(client, prep_meta["ref_000"], "image/png", omni_mod.normalize_file_uri)
    prompt_open = build_flow_prompts(prep_meta)["openloop_360"]

    id_open, el_open = (None, 0.0)
    if need_open:
        print(f"\n[{args.plant_id}] Stage 2A (openloop): Generating first-frame-only continuous spin ({open_duration})...")
        id_open, el_open = _generate_single_half_video(
            client, omni_mod, uri_000, mime_000, None, None, prompt_open, open_mp4,
            args.video_model, open_duration, args.resolution, args.timeout, force=args.force,
        )

    frames_open, stats_open = _analyze_mp4(open_mp4)
    ok_o, sc_o, rsn_o = _eval_open_qc(stats_open)
    stats_open["qc_pass"] = ok_o
    stats_open["qc_score"] = sc_o
    stats_open["qc_reasons"] = rsn_o
    if need_open and not ok_o:
        print(
            f"[{args.plant_id}] [openloop QC RETRY] Open-loop spin failed gate "
            f"({', '.join(rsn_o)}, dx_curve={stats_open.get('motion_profile', {}).get('dx_curve')}); retrying once..."
        )
        bak_o = open_mp4.with_name("openloop_raw_attempt1.mp4")
        shutil.copy2(open_mp4, bak_o)
        id_o2, el_o2 = _generate_single_half_video(
            client, omni_mod, uri_000, mime_000, None, None, prompt_open, open_mp4,
            args.video_model, open_duration, args.resolution, args.timeout, force=True,
        )
        el_open = round(el_open + el_o2, 2)
        fr_o2, st_o2 = _analyze_mp4(open_mp4)
        ok_o2, sc_o2, rsn_o2 = _eval_open_qc(st_o2)
        st_o2["qc_pass"] = ok_o2
        st_o2["qc_score"] = sc_o2
        st_o2["qc_reasons"] = rsn_o2
        if ok_o2 or sc_o2 >= sc_o:
            id_open, frames_open, stats_open = id_o2, fr_o2, st_o2
            bak_o.unlink(missing_ok=True)
            print(f"[{args.plant_id}] [openloop QC RETRY] Adopted open-loop retry (score {sc_o} -> {sc_o2})")
        else:
            shutil.move(str(bak_o), str(open_mp4))
            print(f"[{args.plant_id}] [openloop QC RETRY] Restored open-loop attempt 1 (score {sc_o} > retry {sc_o2})")

    print(f"[{args.plant_id}] Open-loop raw stats:", json.dumps(stats_open))

    n = len(frames_open)
    step_dx = np.array(
        [_estimate_horizontal_flow_step(frames_open[i], frames_open[i + 1], max_shift=16) for i in range(n - 1)],
        dtype=np.float64,
    )
    sharpness = _compute_segment_sharpness(frames_open)
    dom_sign = -1.0 if float(step_dx.sum()) <= 0.0 else 1.0
    fwd = np.maximum(step_dx * dom_sign, 0.0)
    cum_rot = np.concatenate([[0.0], np.cumsum(fwd)])
    total_rot = float(cum_rot[-1])

    f0 = frames_open[0].astype(np.float32)
    l1_to_start = np.array([float(np.abs(frames_open[t].astype(np.float32) - f0).mean()) for t in range(n)], dtype=np.float64)
    med_sh_open = float(np.median(sharpness)) if len(sharpness) else 0.0

    # Detect first sustained cross-dissolve / blur streak (>= 3 consecutive frames < 0.82 * med_sh) after frame 32
    first_blur_streak = None
    if med_sh_open >= 1.0:
        sh_thresh = 0.82 * med_sh_open
        for t in range(32, n - 2):
            if sharpness[t] < sh_thresh and sharpness[t + 1] < sh_thresh and sharpness[t + 2] < sh_thresh:
                first_blur_streak = t
                break

    # Self-closure is accepted ONLY if ZERO blur streak occurred before the return frame
    peak_l1 = float(np.max(l1_to_start[8:])) if n > 8 else 0.0
    cand_self = [
        t for t in range(36, first_blur_streak if first_blur_streak is not None else n)
        if cum_rot[t] >= 75.0 and float(np.max(l1_to_start[:t])) >= 0.75 * peak_l1
    ]
    best_self_t = min(cand_self, key=lambda t: l1_to_start[t]) if cand_self else None
    best_self_l1 = float(l1_to_start[best_self_t]) if best_self_t is not None else 999.0

    id_close, el_close = (None, 0.0)
    stats_close = None
    raw_preview_jpg = run_dir / "raw_preview_36.jpg"

    if best_self_t is not None and best_self_l1 <= 5.5:
        print(
            f"[{args.plant_id}] Crisp open-loop naturally closed 360-deg at frame #{best_self_t} "
            f"(l1_to_start={best_self_l1:.3f}, cum_rot={cum_rot[best_self_t]:.1f}px)!"
        )
        trimmed_self = frames_open[: best_self_t + 1]
        iio.imwrite(str(self_trim_mp4), trimmed_self, plugin="FFMPEG", fps=24)
        _save_single360_preview(trimmed_self, raw_preview_jpg)
        plan = {
            "closure_mode": "self_360",
            "reverse_spin": bool(dom_sign > 0),
            "single_mp4": str(self_trim_mp4),
            "self_end_frame": int(best_self_t),
            "self_l1_to_start": round(best_self_l1, 3),
            "total_rot_px": round(float(cum_rot[best_self_t]), 2),
        }
    else:
        ref_000_path = Path(prep_meta["ref_000"])
        front_w_ref = max(1, int(stats_open.get("front_width_px", 556)))

        # Truncate Seg 1 strictly BEFORE any late cross-dissolve streak with a 6-frame safety margin
        if first_blur_streak is not None and first_blur_streak >= 36:
            t_piv1 = max(32, first_blur_streak - 6)
            print(
                f"[{args.plant_id}] Seg 1 crisp open-loop prefix truncated at frame #{t_piv1} "
                f"(before blur at #{first_blur_streak}, rot1={cum_rot[t_piv1]:.1f}px)"
            )
        else:
            t_piv1 = int(np.clip(np.searchsorted(cum_rot, 0.55 * total_rot), 32, n - 4))
        lo_p1, hi_p1 = max(32, t_piv1 - 4), t_piv1
        t_piv1 = max(
            range(lo_p1, hi_p1 + 1),
            key=lambda k: float(sharpness[k]) + 12.0 * (_measure_frame_fg_width_arr(frames_open[k]) / front_w_ref),
        )

        seg1_frames = frames_open[: t_piv1 + 1]
        iio.imwrite(str(prefix_mp4), seg1_frames, plugin="FFMPEG", fps=24)
        ptype_cur = str(prep_meta.get("plant_type") or "tree")
        piv1_lock = _clean_video_frame_for_upload(
            frames_open[t_piv1], piv_png, plant_type=ptype_cur, ref_000_path=ref_000_path
        )
        print(f"[{args.plant_id}] Seg 1 locked pivot #{t_piv1}: {json.dumps(piv1_lock)}")
        rot1 = float(cum_rot[t_piv1])

        if dom_sign < 0:
            dir_words = "clockwise when viewed from above"
            sweep_words = "from viewer-RIGHT to viewer-LEFT across the front of the central trunk"
        else:
            dir_words = "counter-clockwise when viewed from above"
            sweep_words = "from viewer-LEFT to viewer-RIGHT across the front of the central trunk"

        # Advance pure open-loop continuation steps until cumulative forward rotation >= 215px (~260-275 deg, strictly > 180 deg)
        # so the final closure arc (< 100 deg) is guaranteed to take the forward shortest geodesic path!
        seg_paths_open: list[Path] = [prefix_mp4]
        seg_frames_open: list[np.ndarray] = [seg1_frames]
        seg_rots_open: list[float] = [rot1]
        cur_piv_png = piv_png
        cum_total = rot1
        step_idx = 2
        ran_new_open_step = False

        prompt_cont = (
            f"One single continuous unbroken locked-camera 3D studio turntable continuation animation of this exact "
            f"full-volume three-dimensional {species_desc} plant (rendered in crisp botanical watercolor and fine dark ink line art) "
            "on a pure solid #FFFFFF seamless white background, with ZERO cuts, ZERO jump cuts, ZERO cross-dissolves, and ZERO pauses. "
            "Use this image as the exact starting frame. The camera is bolted completely stationary—NEVER orbit, pan, or zoom the camera, "
            "and NEVER introduce any foreground branch or object entering from the screen edges. "
            f"Right from the very first frame, continue rotating the entire 3D plant smoothly in the {dir_words} direction at a steady "
            f"uniform angular velocity (45 degrees per second) around its fixed bottom-center trunk or stem axis—with all near-side "
            f"foreground branches and leaves sweeping continuously {sweep_words}, while far-side branches pass in 3D parallax behind "
            "the trunk (showing natural rear foliage occluding the front trunk fork as it turns past the back side). Maintain plump "
            "3D spherical crown volume and crisp ink outlines on every frame—NEVER reverse direction, cross-dissolve, or sway. Silent video."
        )

        est_circum_px = max(220.0, 0.675 * float(front_w_ref))
        min_open_rot = round(0.77 * est_circum_px, 1)
        target_open_rot = round(0.81 * est_circum_px, 1)

        while cum_total < min_open_rot and step_idx <= 5:
            s_mp4 = run_dir / f"openloop_seg{step_idx}.mp4"
            s_trim_mp4 = run_dir / f"openloop_seg{step_idx}_prefix.mp4"
            next_piv_png = run_dir / f"openloop_piv{step_idx}.png"
            need_s = args.force or need_open or ran_new_open_step or (not s_mp4.exists())
            if need_s:
                uri_p, mime_p = _upload_and_wait(client, str(cur_piv_png), "image/png", omni_mod.normalize_file_uri)
                print(
                    f"\n[{args.plant_id}] Stage 2B-{step_idx - 1} (openloop seg{step_idx}): "
                    f"Advancing open-loop from {cur_piv_png.name} (cum={cum_total:.1f}px, 3s, no last-frame)..."
                )
                try:
                    _, el_s = _generate_single_half_video(
                        client, omni_mod, uri_p, mime_p, None, None, prompt_cont, s_mp4,
                        args.video_model, "3s", args.resolution, args.timeout, force=True,
                    )
                    el_open = round(el_open + el_s, 2)
                    ran_new_open_step = True
                except Exception as init_seg_err:
                    if "GEMINI_RESOURCE_EXHAUSTED" in str(init_seg_err):
                        raise
                    if cum_total >= 0.62 * est_circum_px:
                        print(
                            f"[{args.plant_id}] [openloop seg{step_idx} ABORT-TO-CLOSURE] Omni failed at "
                            f"cum={cum_total:.1f}px ({init_seg_err}); closing cleanly from {cur_piv_png.name}!"
                        )
                        s_mp4.unlink(missing_ok=True)
                        break
                    raise

            def _find_early_splay(frames_arr: np.ndarray) -> int | None:
                return next(
                    (t for t in range(8, len(frames_arr) - 1) if _measure_frame_fg_width_arr(frames_arr[t]) > int(1.045 * front_w_ref)),
                    None,
                )

            fr_s, st_s = _analyze_mp4(s_mp4)
            mp_s = st_s.get("motion_profile") or {}
            splay_s = _find_early_splay(fr_s)
            bad_s = (
                (float(mp_s.get("net_dx", 0.0)) * dom_sign) < 25.0
                or int(mp_s.get("reversal_windows", 0)) > 0
                or float(st_s.get("cut_spike_ratio", 1.0)) > 2.2
                or int(st_s.get("max_width_px", 0)) > int(1.22 * max(int(st_s.get("front_width_px", 1)), 1))
                or (splay_s is not None and splay_s < 20)
            )
            if need_s and bad_s:
                print(
                    f"[{args.plant_id}] [openloop seg{step_idx} RETRY] Failed QC "
                    f"(spike={st_s.get('cut_spike_ratio')}, max_w={st_s.get('max_width_px')}, splay={splay_s}, "
                    f"dx={mp_s.get('dx_curve')}); sleeping 6s before retrying once..."
                )
                time.sleep(6.0)
                uri_p, mime_p = _upload_and_wait(client, str(cur_piv_png), "image/png", omni_mod.normalize_file_uri)
                try:
                    _, el_sr = _generate_single_half_video(
                        client, omni_mod, uri_p, mime_p, None, None, prompt_cont, s_mp4,
                        args.video_model, "3s", args.resolution, args.timeout, force=True,
                    )
                    el_open = round(el_open + el_sr, 2)
                except Exception as seg_err:
                    if "GEMINI_RESOURCE_EXHAUSTED" in str(seg_err):
                        raise
                    print(f"[{args.plant_id}] [openloop seg{step_idx} RETRY] Transient failure ({seg_err})")
                fr_s, st_s = _analyze_mp4(s_mp4)
                mp_s = st_s.get("motion_profile") or {}
                splay_s = _find_early_splay(fr_s)
                bad_s = (
                    (float(mp_s.get("net_dx", 0.0)) * dom_sign) < 25.0
                    or int(mp_s.get("reversal_windows", 0)) > 0
                    or float(st_s.get("cut_spike_ratio", 1.0)) > 2.2
                    or int(st_s.get("max_width_px", 0)) > int(1.22 * max(int(st_s.get("front_width_px", 1)), 1))
                    or (splay_s is not None and splay_s < 20)
                )

            if (bad_s or (splay_s is not None and splay_s < 18)) and cum_total >= 0.62 * est_circum_px:
                print(
                    f"[{args.plant_id}] [openloop seg{step_idx} ABORT-TO-CLOSURE] Segment remained noisy after retry at "
                    f"cum={cum_total:.1f}px; discarding {s_mp4.name} and closing from {cur_piv_png.name}!"
                )
                s_mp4.unlink(missing_ok=True)
                s_trim_mp4.unlink(missing_ok=True)
                next_piv_png.unlink(missing_ok=True)
                break

            print(f"[{args.plant_id}] Open-loop Seg {step_idx} stats:", json.dumps(st_s))
            ns = len(fr_s)
            sdx_s = np.array(
                [_estimate_horizontal_flow_step(fr_s[i], fr_s[i + 1], max_shift=16) for i in range(ns - 1)],
                dtype=np.float64,
            )
            sh_s = _compute_segment_sharpness(fr_s)
            med_sh_s = float(np.median(sh_s)) if len(sh_s) else 0.0
            cum_s = np.concatenate([[0.0], np.cumsum(np.maximum(sdx_s * dom_sign, 0.0))])
            blur_s = None
            if med_sh_s >= 1.0:
                for t in range(20, ns - 2):
                    if sh_s[t] < 0.82 * med_sh_s and sh_s[t + 1] < 0.82 * med_sh_s:
                        blur_s = t
                        break
            max_ts = (blur_s - 5) if (blur_s is not None and blur_s >= 25) else (ns - 2)
            if splay_s is not None and splay_s >= 18:
                max_ts = min(max_ts, splay_s - 3)
            want_rs = min(float(cum_s[max_ts]), max(42.0, target_open_rot - cum_total))
            min_piv_t = min(20, max_ts)
            t_piv_s = int(np.clip(np.searchsorted(cum_s, want_rs), min_piv_t, max_ts))
            lo_ps, hi_ps = max(14, t_piv_s - 3), t_piv_s
            t_piv_s = max(
                range(lo_ps, hi_ps + 1),
                key=lambda k: float(sh_s[k]) - 25.0 * abs(_measure_frame_fg_width_arr(fr_s[k]) / front_w_ref - 1.0),
            )
            s_out = fr_s[: t_piv_s + 1]
            iio.imwrite(str(s_trim_mp4), s_out, plugin="FFMPEG", fps=24)
            piv_s_lock = _clean_video_frame_for_upload(
                fr_s[t_piv_s], next_piv_png, plant_type=ptype_cur, ref_000_path=ref_000_path
            )
            print(f"[{args.plant_id}] Seg {step_idx} locked pivot #{t_piv_s}: {json.dumps(piv_s_lock)}")
            r_s = float(cum_s[t_piv_s])
            seg_paths_open.append(s_trim_mp4)
            seg_frames_open.append(s_out)
            seg_rots_open.append(r_s)
            cum_total += r_s
            cur_piv_png = next_piv_png
            print(f"[{args.plant_id}] Seg {step_idx} crisp prefix truncated at #{t_piv_s} (rot={r_s:.1f}px, cum={cum_total:.1f}px)")
            step_idx += 1

        close_start_png = cur_piv_png
        need_close = args.force or need_open or ran_new_open_step or (not close_mp4.exists())
        rem_deg = int(np.clip(round(360.0 * (1.0 - cum_total / max(est_circum_px, 1.0))), 45, 110))
        start_deg = 360 - rem_deg
        prompt_close = (
            f"One single continuous unbroken locked-camera {rem_deg}-degree 3D studio turntable loop-closure animation of this exact "
            f"full-volume three-dimensional {species_desc} plant (rendered in crisp botanical watercolor and fine dark ink line art) "
            "on a pure solid #FFFFFF seamless white background, with ZERO cuts, ZERO jump cuts, ZERO cross-dissolves, and ZERO pauses. "
            f"Use the first image (~{start_deg}-degree front-side three-quarter view) as the exact starting frame and the second image (0-degree front view) "
            "as the exact final loop frame. The camera is bolted completely stationary—NEVER orbit the camera. Right from the very first "
            f"frame, continue rotating the 3D plant smoothly in the exact same {dir_words} direction at a steady uniform angular velocity "
            f"around its fixed bottom-center trunk or stem axis—with near-side foreground branches and leaves sweeping steadily {sweep_words}—"
            "until arriving seamlessly at the exact 0-degree front view on the final frame. Maintain plump 3D spherical crown volume and "
            "consistent studio lighting across every frame, NEVER reverse direction, bounce back, or cross-dissolve. Silent video."
        )

        if need_close:
            uri_piv, mime_piv = _upload_and_wait(client, str(close_start_png), "image/png", omni_mod.normalize_file_uri)
            print(
                f"\n[{args.plant_id}] Stage 2B-close (openloop geodesic closure): Bridging {close_start_png.name} "
                f"(cum_rot={cum_total:.1f}px, ~{rem_deg}deg) -> ref_000.png (3s)..."
            )
            id_close, el_close = _generate_single_half_video(
                client, omni_mod, uri_piv, mime_piv, uri_000, mime_000, prompt_close, close_mp4,
                args.video_model, "3s", args.resolution, args.timeout, force=True,
            )

        def _score_closure(st_c: dict) -> tuple[bool, float]:
            mpc = st_c.get("motion_profile") or {}
            fwd_c = float(mpc.get("net_dx", 0.0)) * dom_sign
            rev_c = int(mpc.get("reversal_windows", 0))
            stl_c = int(mpc.get("stall_windows", 0))
            spk_c = float(st_c.get("cut_spike_ratio", 1.0))
            blr_c = int(st_c.get("blur_frames", 0))
            c_jump = float(st_c.get("max_color_jump_l1", 0.0))
            w_jump = float(st_c.get("max_width_jump_ratio", 0.0))
            ok_c = (
                (fwd_c >= 15.0)
                and (rev_c == 0)
                and (spk_c <= 2.05)
                and (stl_c <= 2)
                and (blr_c <= 2)
                and (c_jump <= 14.0)
                and (w_jump <= 0.085)
            )
            sc_c = (
                (60.0 if fwd_c >= 15.0 else -120.0)
                + min(max(fwd_c, 0.0), 110.0) * 0.35
                - rev_c * 60.0
                - max(0.0, spk_c - 1.55) * 35.0
                - stl_c * 8.0
                - max(0, blr_c - 2) * 5.0
                - max(0.0, c_jump - 10.0) * 3.0
                - max(0.0, w_jump - 0.05) * 250.0
            )
            return ok_c, round(sc_c, 3)

        frames_close, stats_close = _analyze_mp4(close_mp4)
        close_ok, sc_c1 = _score_closure(stats_close)
        stats_close["qc_pass"] = close_ok
        stats_close["qc_score"] = sc_c1
        best_id, best_frames, best_stats, best_ok, best_sc = (
            id_close, frames_close, stats_close, close_ok, sc_c1
        )
        max_close_retries = 3
        if need_close and not best_ok:
            bak_best = close_mp4.with_name("openloop_close_best.mp4")
            shutil.copy2(close_mp4, bak_best)
            for retry_idx in range(1, max_close_retries + 1):
                if best_ok:
                    break
                mp_c = best_stats.get("motion_profile") or {}
                print(
                    f"[{args.plant_id}] [openloop closure RETRY {retry_idx}/{max_close_retries}] Closure failed gate "
                    f"(score={best_sc}, blur={best_stats.get('blur_frames')}, spike={best_stats.get('cut_spike_ratio')}, "
                    f"dx_curve={mp_c.get('dx_curve')}); sleeping 6s before retry..."
                )
                time.sleep(6.0)
                uri_piv, mime_piv = _upload_and_wait(client, str(close_start_png), "image/png", omni_mod.normalize_file_uri)
                try:
                    id_ci, el_ci = _generate_single_half_video(
                        client, omni_mod, uri_piv, mime_piv, uri_000, mime_000, prompt_close, close_mp4,
                        args.video_model, "3s", args.resolution, args.timeout, force=True,
                    )
                except Exception as retry_err:
                    if "GEMINI_RESOURCE_EXHAUSTED" in str(retry_err):
                        raise
                    print(
                        f"[{args.plant_id}] [openloop closure RETRY {retry_idx}/{max_close_retries}] "
                        f"Transient failure ({retry_err}); continuing..."
                    )
                    continue
                el_close = round(el_close + el_ci, 2)
                fr_ci, st_ci = _analyze_mp4(close_mp4)
                ok_ci, sc_ci = _score_closure(st_ci)
                st_ci["qc_pass"] = ok_ci
                st_ci["qc_score"] = sc_ci
                if (ok_ci and not best_ok) or (ok_ci == best_ok and sc_ci >= best_sc):
                    print(
                        f"[{args.plant_id}] [openloop closure RETRY {retry_idx}] Adopted retry "
                        f"(score {best_sc} -> {sc_ci}, blur={st_ci.get('blur_frames')})"
                    )
                    best_id, best_frames, best_stats, best_ok, best_sc = id_ci, fr_ci, st_ci, ok_ci, sc_ci
                    shutil.copy2(close_mp4, bak_best)
                else:
                    print(
                        f"[{args.plant_id}] [openloop closure RETRY {retry_idx}] Kept best "
                        f"(best={best_sc} > cand={sc_ci}, blur={st_ci.get('blur_frames')})"
                    )
            shutil.move(str(bak_best), str(close_mp4))
            id_close, frames_close, stats_close = best_id, best_frames, best_stats

        print(f"[{args.plant_id}] Open-loop closure stats:", json.dumps(stats_close))

        rot_close = max(20.0, abs(float(stats_close["motion_profile"]["net_dx"])))
        all_rots = seg_rots_open + [rot_close]
        tot_r = max(sum(all_rots), 1e-6)
        min_seg_cnt = 3 if len(all_rots) >= 6 else (4 if len(all_rots) >= 5 else 5)
        raw_cnts = [max(min_seg_cnt, int(round(36.0 * r / tot_r))) for r in all_rots]
        close_floor = 9 if rot_close >= 60.0 else min_seg_cnt
        if raw_cnts[-1] < close_floor:
            raw_cnts[-1] = close_floor
        while sum(raw_cnts) > 36:
            cands = [i for i in range(len(raw_cnts) - 1) if raw_cnts[i] > min_seg_cnt]
            if not cands:
                mx_i = max(range(len(raw_cnts)), key=lambda i: raw_cnts[i])
            else:
                mx_i = max(cands, key=lambda i: raw_cnts[i])
            raw_cnts[mx_i] -= 1
        while sum(raw_cnts) < 36:
            mn_i = max(range(len(raw_cnts)), key=lambda i: all_rots[i] / max(raw_cnts[i], 1))
            raw_cnts[mn_i] += 1

        seg_list = [str(p) for p in seg_paths_open] + [str(close_mp4)]
        cnt_list = [int(c) for c in raw_cnts]
        all_seg_frames = seg_frames_open + [frames_close]
        labeled = []
        pos_cur = 0
        for si, (s_fr, s_cnt) in enumerate(zip(all_seg_frames, cnt_list)):
            tag = f"O{si + 1}" if si < len(seg_frames_open) else "C"
            idxs_s = np.linspace(0, max(0, len(s_fr) - 2), s_cnt, dtype=int)
            for k in idxs_s:
                labeled.append((f"F{pos_cur:02d} ({tag}#{int(k)})", s_fr[int(k)]))
                pos_cur += 1
        _save_preview_grid(labeled, 6, 6, raw_preview_jpg)

        plan = {
            "closure_mode": f"short_arc_{len(seg_paths_open)}step",
            "reverse_spin": bool(dom_sign > 0),
            "segments": seg_list,
            "segment_counts": cnt_list,
            "pivot1_frame_idx": int(t_piv1),
            "open_rots_px": [round(r, 2) for r in seg_rots_open],
            "rot_close_px": round(rot_close, 2),
            "best_self_l1_to_start": round(best_self_l1, 3),
        }

    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "plant_id": args.plant_id,
        "mode": "openloop",
        "open_duration": open_duration,
        "openloop_raw_mp4": str(open_mp4),
        "openloop_close_mp4": str(close_mp4) if close_mp4.exists() else None,
        "openloop_interaction_id": id_open,
        "closure_interaction_id": id_close,
        "elapsed_sec": {"openloop": el_open, "closure": el_close},
        "openloop_stats": stats_open,
        "closure_stats": stats_close,
        "plan": plan,
        "raw_preview_jpg": str(raw_preview_jpg),
    }
    (run_dir / "video_run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def _run_single360_video_stage(args: argparse.Namespace, prep_meta: dict, run_dir: Path, client, omni_mod) -> dict:
    single_mp4 = run_dir / "single_360.mp4"
    need_single = args.force or not single_mp4.exists()
    duration = "4s" if getattr(args, "duration", "3s") == "3s" else args.duration

    id_s, elapsed_s = (None, 0.0)
    if need_single:
        uri_000, mime_000 = _upload_and_wait(client, prep_meta["ref_000"], "image/png", omni_mod.normalize_file_uri)
        prompt_single = build_flow_prompts(prep_meta)["single_360"]
        print(f"\n[{args.plant_id}] Stage 2 (single360): Generating full 360-deg loop ({duration})...")
        id_s, elapsed_s = _generate_single_half_video(
            client,
            omni_mod,
            uri_000,
            mime_000,
            uri_000,
            mime_000,
            prompt_single,
            single_mp4,
            args.video_model,
            duration,
            args.resolution,
            args.timeout,
            force=args.force,
        )

    frames_s, stats_s = (_analyze_mp4(single_mp4) if single_mp4.exists() else (None, None))
    if stats_s is not None:
        print(f"[{args.plant_id}] Single 360 stats:", json.dumps(stats_s))

    raw_preview_jpg = None
    if frames_s is not None:
        raw_preview_jpg = run_dir / "raw_preview_36.jpg"
        _save_single360_preview(frames_s, raw_preview_jpg)

    summary = {
        "plant_id": args.plant_id,
        "mode": "single360",
        "duration": duration,
        "single_360_mp4": str(single_mp4) if single_mp4.exists() else None,
        "single_360_interaction_id": id_s,
        "elapsed_sec": {"single_360": elapsed_s},
        "single_360_stats": stats_s,
        "raw_preview_jpg": str(raw_preview_jpg) if raw_preview_jpg is not None else None,
    }
    (run_dir / "video_run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def _run_2half_video_stage(args: argparse.Namespace, prep_meta: dict, run_dir: Path, client, omni_mod, species_desc: str) -> dict:
    half_a_mp4 = run_dir / "half_a_0_180.mp4"
    half_b_mp4 = run_dir / "half_b_180_360.mp4"

    seg_sel = getattr(args, "segment", "all")
    half_sel = getattr(args, "half", "both")
    if seg_sel in ("a", "b"):
        half_sel = seg_sel
    want_a = half_sel in ("both", "a")
    want_b = half_sel in ("both", "b")
    need_a = want_a and (args.force or not half_a_mp4.exists())
    need_b = want_b and (args.force or not half_b_mp4.exists())

    uri_000 = mime_000 = uri_180 = mime_180 = None
    if need_a or need_b:
        uri_000, mime_000 = _upload_and_wait(client, prep_meta["ref_000"], "image/png", omni_mod.normalize_file_uri)
        uri_180, mime_180 = _upload_and_wait(client, prep_meta["ref_180"], "image/png", omni_mod.normalize_file_uri)

    flow_prompts = build_flow_prompts(prep_meta)
    prompt_a = flow_prompts["half_a"]
    prompt_b = flow_prompts["half_b"]

    def _eval_half_qc(stats_h: dict) -> tuple[bool, float, list[str]]:
        mp = stats_h.get("motion_profile") or {}
        rev = int(mp.get("reversal_windows", 0))
        net_dx = float(mp.get("net_dx", 0.0))
        spike = float(stats_h.get("cut_spike_ratio", 1.0))
        min_wr = float(stats_h.get("min_width_ratio", 1.0))
        blur_f = int(stats_h.get("blur_frames", 0))
        reasons: list[str] = []
        if rev > 0:
            reasons.append(f"reversal_windows={rev}")
        if net_dx > -20.0:
            reasons.append(f"weak_or_ccw_net_dx={net_dx}")
        if spike > 2.05:
            reasons.append(f"cut_spike_ratio={spike}")
        if min_wr < 0.62:
            reasons.append(f"min_width_ratio={min_wr}")
        if blur_f >= 5:
            reasons.append(f"blur_frames={blur_f}")
        score = (
            (-rev * 60.0)
            + min(abs(min(net_dx, 0.0)), 140.0) * 0.5
            - max(0.0, net_dx) * 4.0
            - max(0.0, spike - 1.55) * 25.0
            - max(0, blur_f - 2) * 4.0
            + min_wr * 25.0
        )
        return len(reasons) == 0, round(score, 3), reasons

    def _run_half_with_qc(
        label: str,
        need_flag: bool,
        first_u: str | None,
        first_m: str | None,
        last_u: str | None,
        last_m: str | None,
        prompt_h: str,
        mp4_h: Path,
    ) -> tuple[str | None, float, np.ndarray | None, dict | None]:
        hid, hel = (None, 0.0)
        if need_flag:
            print(f"\n[{args.plant_id}] Stage 2{label}: Generating Half {label} ({args.duration})...")
            hid, hel = _generate_single_half_video(
                client, omni_mod, first_u, first_m, last_u, last_m, prompt_h, mp4_h,
                args.video_model, args.duration, args.resolution, args.timeout, force=args.force,
            )
        if not mp4_h.exists():
            return hid, hel, None, None
        fr_h, st_h = _analyze_mp4(mp4_h)
        ok_h, sc_h, rsn_h = _eval_half_qc(st_h)
        st_h["qc_pass"] = ok_h
        st_h["qc_score"] = sc_h
        st_h["qc_reasons"] = rsn_h
        if need_flag and not ok_h:
            print(
                f"[{args.plant_id}] [2half QC RETRY] Half {label} failed gate "
                f"({', '.join(rsn_h)}, dx_curve={st_h.get('motion_profile', {}).get('dx_curve')}); retrying once..."
            )
            bak_h = mp4_h.with_name(f"{mp4_h.stem}_attempt1.mp4")
            shutil.copy2(mp4_h, bak_h)
            hid2, hel2 = _generate_single_half_video(
                client, omni_mod, first_u, first_m, last_u, last_m, prompt_h, mp4_h,
                args.video_model, args.duration, args.resolution, args.timeout, force=True,
            )
            hel = round(hel + hel2, 2)
            fr_h2, st_h2 = _analyze_mp4(mp4_h)
            ok_h2, sc_h2, rsn_h2 = _eval_half_qc(st_h2)
            st_h2["qc_pass"] = ok_h2
            st_h2["qc_score"] = sc_h2
            st_h2["qc_reasons"] = rsn_h2
            st_h2["retried_from_score"] = sc_h
            if ok_h2 or sc_h2 >= sc_h:
                hid, fr_h, st_h = hid2, fr_h2, st_h2
                bak_h.unlink(missing_ok=True)
                print(f"[{args.plant_id}] [2half QC RETRY] Adopted Half {label} retry (score {sc_h} -> {sc_h2})")
            else:
                shutil.move(str(bak_h), str(mp4_h))
                st_h["retry_rejected_score"] = sc_h2
                print(f"[{args.plant_id}] [2half QC RETRY] Restored Half {label} attempt 1 (score {sc_h} > retry {sc_h2})")
        print(f"[{args.plant_id}] Half {label} stats:", json.dumps(st_h))
        return hid, hel, fr_h, st_h

    id_a, elapsed_a, frames_a, stats_a = _run_half_with_qc(
        "A", need_a, uri_000, mime_000, uri_180, mime_180, prompt_a, half_a_mp4
    )
    id_b, elapsed_b, frames_b, stats_b = _run_half_with_qc(
        "B", need_b, uri_180, mime_180, uri_000, mime_000, prompt_b, half_b_mp4
    )

    mid_direct_mad = None
    mid_mirror_mad = None
    raw_preview_jpg = None
    if frames_a is not None and frames_b is not None:
        mid_a = frames_a[len(frames_a) // 2].astype(np.float32)
        mid_b = frames_b[len(frames_b) // 2].astype(np.float32)
        mid_direct_mad = round(float(np.abs(mid_a - mid_b).mean()), 3)
        mid_mirror_mad = round(float(np.abs(mid_a - mid_b[:, ::-1, :]).mean()), 3)
        raw_preview_jpg = run_dir / "raw_preview_36.jpg"
        _save_combined_preview(frames_a, frames_b, raw_preview_jpg)

    summary = {
        "plant_id": args.plant_id,
        "mode": "2half",
        "half_a_mp4": str(half_a_mp4) if half_a_mp4.exists() else None,
        "half_b_mp4": str(half_b_mp4) if half_b_mp4.exists() else None,
        "half_a_interaction_id": id_a,
        "half_b_interaction_id": id_b,
        "elapsed_sec": {"half_a": elapsed_a, "half_b": elapsed_b},
        "half_a_stats": stats_a,
        "half_b_stats": stats_b,
        "mid_a_vs_mid_b_mad": mid_direct_mad,
        "mid_a_vs_mirrored_mid_b_mad": mid_mirror_mad,
        "raw_preview_jpg": str(raw_preview_jpg) if raw_preview_jpg is not None else None,
    }
    (run_dir / "video_run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def run_video_stage(args: argparse.Namespace, prep_meta: dict, run_dir: Path) -> dict:
    _ensure_api_key_silently()
    omni_mod = _load_omni_video_module()
    from google import genai
    from google.genai import types

    species_desc = f"{prep_meta.get('scientific_name') or prep_meta['label_ascii']} ({prep_meta['plant_type']})"
    client = genai.Client(
        http_options=types.HttpOptions(
            api_version="v1beta",
            timeout=180 * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
    )

    if getattr(args, "mode", "2half") == "openloop":
        return _run_openloop_video_stage(args, prep_meta, run_dir, client, omni_mod, species_desc)
    if getattr(args, "mode", "2half") == "single360":
        return _run_single360_video_stage(args, prep_meta, run_dir, client, omni_mod)
    if getattr(args, "mode", "2half") == "2half":
        return _run_2half_video_stage(args, prep_meta, run_dir, client, omni_mod, species_desc)

    if "ref_090" not in prep_meta or "ref_270" not in prep_meta:
        raise FileNotFoundError("Missing ref_090/ref_270 in prep_meta.json; run --stages prep --mode 4quarter first")

    quarter_specs = [
        (
            "q0",
            run_dir / "q0_0_90.mp4",
            "ref_000",
            "ref_090",
            "0-degree front view",
            "90-degree right-side view",
            "turning through a lush, full-volume 3D front-right three-quarter view as right-side branches swing smoothly toward the camera",
        ),
        (
            "q1",
            run_dir / "q1_90_180.mp4",
            "ref_090",
            "ref_180",
            "90-degree right-side view",
            "180-degree rear view",
            "turning through a lush, full-volume 3D rear-right three-quarter view as back branches and foliage undersides swing smoothly into view",
        ),
        (
            "q2",
            run_dir / "q2_180_270.mp4",
            "ref_180",
            "ref_270",
            "180-degree rear view",
            "270-degree left-side view",
            "turning through a lush, full-volume 3D rear-left three-quarter view as left-side branches swing smoothly toward the camera",
        ),
        (
            "q3",
            run_dir / "q3_270_360.mp4",
            "ref_270",
            "ref_000",
            "270-degree left-side view",
            "0-degree front view",
            "turning through a lush, full-volume 3D front-left three-quarter view as front branches and blossoms swing smoothly back into view",
        ),
    ]

    seg_sel = getattr(args, "segment", "all")
    if seg_sel == "all":
        want_keys = {"q0", "q1", "q2", "q3"}
    elif seg_sel == "q0":
        # Cascading rule: regenerating q0 updates ref_090_chained.png, so q1 must also refresh
        want_keys = {"q0", "q1"}
    elif seg_sel == "q2":
        # Cascading rule: regenerating q2 updates ref_270_chained.png, so q3 must also refresh
        want_keys = {"q2", "q3"}
    elif seg_sel in {"q1", "q3"}:
        want_keys = {seg_sel}
    else:
        raise ValueError(f"--segment {seg_sel} is only valid with --mode 2half")

    uploaded: dict[str, tuple[str, str]] = {}

    def _upload_ref(path_obj: Path) -> tuple[str, str]:
        p_str = str(path_obj)
        if p_str not in uploaded:
            uploaded[p_str] = _upload_and_wait(client, p_str, "image/png", omni_mod.normalize_file_uri)
        return uploaded[p_str]

    def _build_quarter_prompt(start_desc: str, end_desc: str, mid_motion: str) -> str:
        return _build_quarter_prompt_text(species_desc, start_desc, end_desc, mid_motion)

    def _eval_quarter_qc(stats_q: dict) -> tuple[bool, float, list[str]]:
        mp = stats_q.get("motion_profile") or {}
        rev = int(mp.get("reversal_windows", 0))
        net_dx = float(mp.get("net_dx", 0.0))
        spike = float(stats_q.get("cut_spike_ratio", 1.0))
        min_wr = float(stats_q.get("min_width_ratio", 1.0))
        blur_f = int(stats_q.get("blur_frames", 0))
        reasons: list[str] = []
        if rev > 0:
            reasons.append(f"reversal_windows={rev}")
        if net_dx > -3.0:
            reasons.append(f"weak_or_ccw_net_dx={net_dx}")
        if spike > 2.8:
            reasons.append(f"cut_spike_ratio={spike}")
        if min_wr < 0.58:
            reasons.append(f"min_width_ratio={min_wr}")
        if blur_f >= 7:
            reasons.append(f"cross_dissolve_blur_frames={blur_f}")
        score = (
            (-rev * 50.0)
            + min(abs(min(net_dx, 0.0)), 60.0)
            - max(0.0, net_dx) * 4.0
            - max(0.0, spike - 1.8) * 15.0
            - max(0, blur_f - 4) * 3.0
            + min_wr * 20.0
        )
        return len(reasons) == 0, round(score, 3), reasons

    def _postprocess_quarter(qk_cur: str, qmp4_cur: Path) -> tuple[Path, np.ndarray, dict]:
        if qk_cur == "q0":
            q_act, _, st_q = _maybe_trim_tail_snap(qmp4_cur, q0_trim_mp4, ref_090_chained)
            fr_q, _ = _analyze_mp4(q_act)
        elif qk_cur == "q2":
            q_act, _, st_q = _maybe_trim_tail_snap(qmp4_cur, q2_trim_mp4, ref_270_chained)
            fr_q, _ = _analyze_mp4(q_act)
        else:
            q_act = qmp4_cur
            fr_q, st_q = _analyze_mp4(qmp4_cur)
        return q_act, fr_q, st_q

    quarter_ids: dict[str, str | None] = {}
    quarter_elapsed: dict[str, float] = {}
    quarter_stats: dict[str, dict | None] = {}
    quarter_frames: dict[str, np.ndarray] = {}
    active_mp4s: dict[str, str | None] = {}

    q0_mp4, q0_trim_mp4, ref_090_chained = quarter_specs[0][1], run_dir / "q0_0_90_trimmed.mp4", run_dir / "ref_090_chained.png"
    q2_mp4, q2_trim_mp4, ref_270_chained = quarter_specs[2][1], run_dir / "q2_180_270_trimmed.mp4", run_dir / "ref_270_chained.png"

    for qk, qmp4, _skey, _ekey, start_desc, end_desc, mid_motion in quarter_specs:
        if qk == "q0":
            start_path, end_path = Path(prep_meta["ref_000"]), Path(prep_meta["ref_090"])
        elif qk == "q1":
            start_path = ref_090_chained if ref_090_chained.exists() else Path(prep_meta["ref_090"])
            end_path = Path(prep_meta["ref_180"])
        elif qk == "q2":
            start_path = Path(prep_meta["ref_180"])
            if getattr(args, "mirror_q0_for_270", False) and ref_090_chained.exists():
                end_path = run_dir / "ref_270_from_q0.png"
                Image.open(ref_090_chained).transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(end_path)
            else:
                end_path = Path(prep_meta["ref_270"])
        else:
            start_path = ref_270_chained if ref_270_chained.exists() else Path(prep_meta["ref_270"])
            end_path = Path(prep_meta["ref_000"])

        freshly_generated = False
        if qk in want_keys and (args.force or not qmp4.exists()):
            s_uri, s_mime = _upload_ref(start_path)
            e_uri, e_mime = _upload_ref(end_path)
            prompt = _build_quarter_prompt(start_desc, end_desc, mid_motion)
            print(f"\n[{args.plant_id}] Stage 2 {qk.upper()}: Generating ({start_path.name} -> {end_path.name}, {args.duration})...")
            qid, qel = _generate_single_half_video(
                client, omni_mod, s_uri, s_mime, e_uri, e_mime, prompt, qmp4,
                args.video_model, args.duration, args.resolution, args.timeout, force=args.force,
            )
            quarter_ids[qk] = qid
            quarter_elapsed[qk] = qel
            freshly_generated = True
        else:
            quarter_ids[qk] = None
            quarter_elapsed[qk] = 0.0

        if qmp4.exists():
            q_active, frames_q, stats_q = _postprocess_quarter(qk, qmp4)
            qc_ok, qc_score, qc_reasons = _eval_quarter_qc(stats_q)
            stats_q["qc_pass"] = qc_ok
            stats_q["qc_score"] = qc_score
            stats_q["qc_reasons"] = qc_reasons

            if freshly_generated and not qc_ok:
                print(
                    f"[{args.plant_id}] [4quarter QC RETRY] {qk.upper()} failed motion gate "
                    f"({', '.join(qc_reasons)}, dx_curve={stats_q.get('motion_profile', {}).get('dx_curve')}); "
                    f"retrying {qk.upper()} once..."
                )
                bak_mp4 = qmp4.with_name(f"{qmp4.stem}_attempt1.mp4")
                shutil.copy2(qmp4, bak_mp4)
                s_uri, s_mime = _upload_ref(start_path)
                e_uri, e_mime = _upload_ref(end_path)
                prompt = _build_quarter_prompt(start_desc, end_desc, mid_motion)
                qid2, qel2 = _generate_single_half_video(
                    client, omni_mod, s_uri, s_mime, e_uri, e_mime, prompt, qmp4,
                    args.video_model, args.duration, args.resolution, args.timeout, force=True,
                )
                quarter_elapsed[qk] = round(quarter_elapsed[qk] + qel2, 2)
                q_active2, frames_q2, stats_q2 = _postprocess_quarter(qk, qmp4)
                qc_ok2, qc_score2, qc_reasons2 = _eval_quarter_qc(stats_q2)
                stats_q2["qc_pass"] = qc_ok2
                stats_q2["qc_score"] = qc_score2
                stats_q2["qc_reasons"] = qc_reasons2
                stats_q2["retried_from_score"] = qc_score
                if qc_ok2 or qc_score2 >= qc_score:
                    q_active, frames_q, stats_q = q_active2, frames_q2, stats_q2
                    quarter_ids[qk] = qid2
                    bak_mp4.unlink(missing_ok=True)
                    print(f"[{args.plant_id}] [4quarter QC RETRY] Adopted {qk.upper()} retry (score {qc_score} -> {qc_score2})")
                else:
                    shutil.move(str(bak_mp4), str(qmp4))
                    q_active, frames_q, stats_q = _postprocess_quarter(qk, qmp4)
                    stats_q["qc_pass"] = qc_ok
                    stats_q["qc_score"] = qc_score
                    stats_q["qc_reasons"] = qc_reasons
                    stats_q["retry_rejected_score"] = qc_score2
                    print(f"[{args.plant_id}] [4quarter QC RETRY] Restored {qk.upper()} attempt 1 (score {qc_score} > retry {qc_score2})")

            active_mp4s[qk] = str(q_active)
            quarter_frames[qk] = frames_q
            quarter_stats[qk] = stats_q
            print(f"[{args.plant_id}] {qk.upper()} active stats ({q_active.name}):", json.dumps(stats_q))
            if qk in want_keys and len(want_keys) == 1:
                _save_single_segment_preview(frames_q, qk.upper(), run_dir / f"{qk}_preview_9.jpg")
        else:
            active_mp4s[qk] = None
            quarter_stats[qk] = None

    raw_preview_jpg = None
    if len(quarter_frames) == 4:
        raw_preview_jpg = run_dir / "raw_preview_36.jpg"
        _save_four_quarter_preview([(qk, quarter_frames[qk]) for qk, *_ in quarter_specs], raw_preview_jpg)

    summary = {
        "plant_id": args.plant_id,
        "mode": "4quarter",
        "quarters_mp4": active_mp4s,
        "raw_quarters_mp4": {qk: (str(qmp4) if qmp4.exists() else None) for qk, qmp4, *_ in quarter_specs},
        "quarter_interaction_ids": quarter_ids,
        "elapsed_sec": quarter_elapsed,
        "quarter_stats": quarter_stats,
        "raw_preview_jpg": str(raw_preview_jpg) if raw_preview_jpg is not None else None,
    }
    (run_dir / "video_run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def rebuild_video36_index(lab_root: Path | None = None, manifest_path: Path | None = None) -> Path:
    resolved_lab_root = lab_root or LAB_ROOT
    resolved_manifest_path = manifest_path or MANIFEST_PATH
    manifest_by_id = {}
    if resolved_manifest_path.exists():
        m_data = json.loads(resolved_manifest_path.read_text(encoding="utf-8"))
        manifest_by_id = {p.get("name"): p for p in m_data.get("plants", []) if p.get("name")}

    species = []
    for meta_file in sorted(resolved_lab_root.glob("*_video36/metadata.json")):
        if "_opt" in meta_file.parent.name:
            continue
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if meta.get("published") is False:
            continue
        dir_stem = meta_file.parent.name[:-8] if meta_file.parent.name.endswith("_video36") else meta_file.parent.name.replace("_video36", "")
        pid = str(meta.get("plant_id") or meta.get("asset_id") or dir_stem)
        rec = manifest_by_id.get(pid, {})
        ai = rec.get("ai_analysis") or {}
        ptype = str(meta.get("plant_type") or meta.get("asset_type") or ai.get("plant_type") or "shrub")
        gallery_h = _pick_gallery_height(rec) if rec else float(meta.get("default_lab_height_px", 150.0))
        entry = {
            "plant_id": pid,
            "label_ascii": str(meta.get("label_ascii") or _extract_ascii_genus(rec, pid)),
            "display_name": str(meta.get("display_name") or rec.get("display_name") or pid),
            "plant_type": ptype,
            "path_prefix": str(meta.get("path_prefix") or f"assets/turntable_lab/{meta_file.parent.name}"),
            "atlas_file": str(meta.get("atlas_file") or "atlas_36.webp"),
            "hframes": int(meta.get("hframes", 6)),
            "vframes": int(meta.get("vframes", 6)),
            "frame_count": int(meta.get("frame_count", 36)),
            "root_anchor_px": meta.get("root_anchor_px", [110.0, 212.0]),
            "crown_h": float(meta.get("crown_h", 188.0)),
            "root_width": float(meta.get("root_width", rec.get("root_width") or 22.0)),
            "gallery_height_px": gallery_h,
            "webp_bytes": int(meta.get("webp_bytes", 0)),
        }
        surface_profile = str(meta.get("surface_profile") or "").strip()
        if surface_profile:
            entry["surface_profile"] = surface_profile
        surface_atlas_file = str(meta.get("surface_atlas_file") or "").strip()
        if surface_atlas_file and (meta_file.parent / surface_atlas_file).is_file():
            entry["surface_atlas_file"] = surface_atlas_file
            entry["surface_cell_w"] = int(
                meta.get("surface_cell_w") or max(1, int(meta.get("cell_w", 440)) // 2)
            )
            entry["surface_cell_h"] = int(
                meta.get("surface_cell_h") or max(1, int(meta.get("cell_h", 440)) // 2)
            )
        species.append(entry)

    resolved_lab_root.mkdir(parents=True, exist_ok=True)
    out_path = resolved_lab_root / "video36_index.json"
    payload = {"updated_at": int(time.time()), "species": species}
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Updated {out_path} with {len(species)} species: {[s['plant_id'] for s in species]}")
    return out_path


def _load_video36_qa_gate():
    import video36_qa_gate

    return video36_qa_gate


def run_atlas_stage(args: argparse.Namespace, prep_meta: dict, run_dir: Path) -> dict:
    out_dir = LAB_ROOT / f"{args.plant_id}_video36"
    resolved_key = prep_meta["resolved_key_mode"] if args.key_mode == "auto" else args.key_mode
    mode = getattr(args, "mode", prep_meta.get("mode", "2half"))
    published = not bool(getattr(args, "draft", False))
    sampling_mode = str(getattr(args, "sampling", "arclength"))
    cell_size = int(getattr(args, "cell_size", 440))
    crown_h_arg = getattr(args, "crown_h", None)
    target_crown_h = float(crown_h_arg) if crown_h_arg is not None else round(188.0 * (cell_size / 220.0), 2)
    catalog_plant_type = str(prep_meta.get("plant_type") or "shrub")
    plant_type_override = getattr(args, "plant_type_override", None)
    atlas_plant_type = str(plant_type_override).strip() if plant_type_override else catalog_plant_type

    if mode == "4quarter":
        q_stems = ("q0_0_90", "q1_90_180", "q2_180_270", "q3_270_360")
        q_paths = []
        missing = []
        for stem in q_stems:
            trim_p = run_dir / f"{stem}_trimmed.mp4"
            raw_p = run_dir / f"{stem}.mp4"
            if trim_p.exists():
                q_paths.append(trim_p)
            elif raw_p.exists():
                q_paths.append(raw_p)
            else:
                missing.append(f"{stem}.mp4")
        if missing:
            raise FileNotFoundError(f"Missing 4-quarter video files in {run_dir}: {missing}; run --stages video --mode 4quarter first")
        meta = build_video_atlas(
            input_mp4=q_paths[0],
            out_dir=out_dir,
            reverse_spin=False,
            frame_count=36,
            cell_size=cell_size,
            target_crown_h=target_crown_h,
            sampling=sampling_mode,
            stitch_segments=q_paths,
            path_prefix=f"assets/turntable_lab/{args.plant_id}_video36",
            key_mode=resolved_key,
            plant_id=args.plant_id,
            display_name=prep_meta["display_name"],
            label_ascii=prep_meta["label_ascii"],
            plant_type=atlas_plant_type,
            root_width=float(prep_meta["root_width"]),
            lab_height=float(prep_meta["gallery_height_px"]),
            published=published,
        )
    elif mode == "openloop":
        plan_path = run_dir / "openloop_plan.json"
        if not plan_path.exists():
            raise FileNotFoundError(f"Missing {plan_path}; run --stages video --mode openloop first")
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        rev_flag = bool(plan.get("reverse_spin", False)) ^ bool(getattr(args, "reverse_first_half", False))
        if plan.get("closure_mode") == "self_360":
            meta = build_video_atlas(
                input_mp4=Path(plan["single_mp4"]),
                out_dir=out_dir,
                reverse_spin=rev_flag,
                frame_count=36,
                cell_size=cell_size,
                target_crown_h=target_crown_h,
                sampling=sampling_mode,
                path_prefix=f"assets/turntable_lab/{args.plant_id}_video36",
                key_mode=resolved_key,
                plant_id=args.plant_id,
                display_name=prep_meta["display_name"],
                label_ascii=prep_meta["label_ascii"],
                plant_type=atlas_plant_type,
                root_width=float(prep_meta["root_width"]),
                lab_height=float(prep_meta["gallery_height_px"]),
                published=published,
                harmonize_openloop=True,
            )
        else:
            seg_paths = [Path(p) for p in plan["segments"]]
            seg_counts = [int(c) for c in plan["segment_counts"]]
            meta = build_video_atlas(
                input_mp4=seg_paths[0],
                out_dir=out_dir,
                reverse_spin=rev_flag,
                frame_count=36,
                cell_size=cell_size,
                target_crown_h=target_crown_h,
                sampling=sampling_mode,
                stitch_segments=seg_paths,
                segment_frame_counts=seg_counts,
                path_prefix=f"assets/turntable_lab/{args.plant_id}_video36",
                key_mode=resolved_key,
                plant_id=args.plant_id,
                display_name=prep_meta["display_name"],
                label_ascii=prep_meta["label_ascii"],
                plant_type=atlas_plant_type,
                root_width=float(prep_meta["root_width"]),
                lab_height=float(prep_meta["gallery_height_px"]),
                published=published,
                harmonize_openloop=True,
            )
    elif mode == "single360":
        single_mp4 = run_dir / "single_360.mp4"
        if not single_mp4.exists():
            raise FileNotFoundError(f"Missing {single_mp4}; upload or generate single_360.mp4 first")
        if getattr(args, "auto_key_mode", False):
            try:
                import imageio.v3 as iio

                qa_mod = _load_video36_qa_gate()
                raw_frames = iio.imread(str(single_mp4), plugin="FFMPEG")
                km_res = qa_mod.choose_best_key_mode(raw_frames)
                if km_res.get("petal_puncture_detected"):
                    print(
                        f"[{args.plant_id}] [Gate 3 auto-key-mode] White-petal puncture detected "
                        f"(drop={km_res['drop_pct']}% > {km_res['threshold_pct']}%); "
                        f"switching key_mode '{resolved_key}' -> 'strict_pockets'"
                    )
                    resolved_key = "strict_pockets"
                else:
                    print(
                        f"[{args.plant_id}] [Gate 3 auto-key-mode] No white-petal puncture "
                        f"(drop={km_res['drop_pct']}%); keeping key_mode '{resolved_key}'"
                    )
            except Exception as exc:
                print(f"[{args.plant_id}] [warn] Gate 3 auto-key-mode skipped: {exc}")
        meta = build_video_atlas(
            input_mp4=single_mp4,
            out_dir=out_dir,
            reverse_spin=bool(getattr(args, "reverse_first_half", False)),
            frame_count=36,
            cell_size=cell_size,
            target_crown_h=target_crown_h,
            sampling=sampling_mode,
            stitch_second_half=None,
            path_prefix=f"assets/turntable_lab/{args.plant_id}_video36",
            key_mode=resolved_key,
            plant_id=args.plant_id,
            display_name=prep_meta["display_name"],
            label_ascii=prep_meta["label_ascii"],
            plant_type=atlas_plant_type,
            root_width=float(prep_meta["root_width"]),
            lab_height=float(prep_meta["gallery_height_px"]),
            published=published,
        )
    else:
        half_a_mp4 = run_dir / "half_a_0_180.mp4"
        half_b_mp4 = run_dir / "half_b_180_360.mp4"
        if not half_a_mp4.exists() or not half_b_mp4.exists():
            raise FileNotFoundError(f"Missing half video files in {run_dir}; run --stages video --mode 2half first")
        meta = build_video_atlas(
            input_mp4=half_a_mp4,
            out_dir=out_dir,
            reverse_spin=False,
            frame_count=36,
            cell_size=cell_size,
            target_crown_h=target_crown_h,
            sampling=sampling_mode,
            stitch_second_half=half_b_mp4,
            second_half_start=0,
            second_half_end=-1,
            reverse_first_half=args.reverse_first_half,
            reverse_second_half=args.reverse_second_half,
            path_prefix=f"assets/turntable_lab/{args.plant_id}_video36",
            key_mode=resolved_key,
            plant_id=args.plant_id,
            display_name=prep_meta["display_name"],
            label_ascii=prep_meta["label_ascii"],
            plant_type=atlas_plant_type,
            root_width=float(prep_meta["root_width"]),
            lab_height=float(prep_meta["gallery_height_px"]),
            published=published,
        )

    meta_path = out_dir / "metadata.json"
    if plant_type_override and atlas_plant_type != catalog_plant_type:
        meta["plant_type"] = catalog_plant_type
        meta["root_detector_plant_type_override"] = atlas_plant_type
        if meta_path.is_file():
            tmp_meta = meta_path.with_suffix(".json.tmp")
            tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_meta.replace(meta_path)

    single_mp4_cand = run_dir / "single_360.mp4"
    single_mp4_if_exists = single_mp4_cand if single_mp4_cand.is_file() else None
    try:
        qa_mod = _load_video36_qa_gate()
        qa_gate = qa_mod.evaluate_atlas_gate(
            out_dir,
            mp4_path=single_mp4_if_exists,
            write_metadata=True,
        )
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        else:
            meta["qa_gate"] = qa_gate
        print(json.dumps({"plant_id": args.plant_id, "qa_gate": qa_gate}, ensure_ascii=False, indent=2))
    except Exception as exc:
        print(f"[{args.plant_id}] [warn] Gate 3 atlas audit skipped: {exc}")

    rebuild_video36_index()
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="End-to-end 360-deg Video Turntable Atlas Pipeline (openloop / 4quarter / 2half / single360)")
    parser.add_argument("--plant-id", required=True, help="Manifest plant ID, e.g. plant_0005")
    parser.add_argument("--mode", choices=["openloop", "4quarter", "2half", "single360"], default="2half")
    parser.add_argument("--stages", choices=["all", "prep", "video", "atlas"], default="all")
    parser.add_argument("--front-image", type=Path, default=None)
    parser.add_argument("--right-image", type=Path, default=None, help="Explicit 90-deg right-side image")
    parser.add_argument("--back-image", type=Path, default=None)
    parser.add_argument("--left-image", type=Path, default=None, help="Explicit 270-deg left-side image")
    parser.add_argument("--key-mode", choices=["auto", "pockets", "strict_pockets", "border_only"], default="auto")
    parser.add_argument("--auto-key-mode", action="store_true", help="Run Gate 3 white-petal puncture check in single360 atlas stage and switch to strict_pockets if needed")
    parser.add_argument("--plant-type-override", default=None, help="Override plant_type for root-anchor detection during atlas slicing while preserving catalog plant_type in metadata.json")
    parser.add_argument("--sampling", choices=["arclength", "linear"], default="arclength", help="Frame sampling strategy for 36F atlas slicing")
    parser.add_argument("--image-model", default="gemini-nano-banana-2.1")
    parser.add_argument("--video-model", default="gemini-omni-1.2-flash")
    parser.add_argument("--duration", default="3s")
    parser.add_argument("--resolution", default="720p")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--draft", action="store_true", help="Mark generated atlas as published=False draft in metadata.json")
    parser.add_argument("--segment", choices=["all", "q0", "q1", "q2", "q3", "a", "b"], default="all")
    parser.add_argument("--half", choices=["both", "a", "b"], default="both", help="2half alias for --segment")
    parser.add_argument("--mirror-q0-for-270", action="store_true", help="Use horizontally flipped chained Q0 end frame as Q2 270-deg guide")
    parser.add_argument("--reverse-first-half", action="store_true")
    parser.add_argument("--reverse-second-half", action="store_true")
    parser.add_argument("--cell-size", type=int, default=440)
    parser.add_argument("--crown-h", type=float, default=None)
    args = parser.parse_args()

    rec = _load_manifest_record(args.plant_id)
    run_dir = RUNS_ROOT / args.plant_id
    prep_meta_path = run_dir / "prep_meta.json"

    if args.stages in ("all", "prep"):
        prep_meta = run_prep_stage(args, rec, run_dir)
    else:
        if not prep_meta_path.exists():
            raise FileNotFoundError(f"Missing {prep_meta_path}; run --stages prep first")
        prep_meta = json.loads(prep_meta_path.read_text(encoding="utf-8"))

    if args.stages in ("all", "video"):
        run_video_stage(args, prep_meta, run_dir)

    if args.stages in ("all", "atlas"):
        run_atlas_stage(args, prep_meta, run_dir)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
