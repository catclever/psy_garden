#!/usr/bin/env python3
"""
Phase 2 V2: 60-Variant 49-Frame Diverse Botanical Turntable Dataset Builder (Blender 5.0 / Metal GPU).

Addresses all empirical V1 bottlenecks identified in Task #065 BF16 vs FP8 diagnostics:
  1. 49 frames (Wan VAE 4N+1 = 13 temporal latents @ 16fps = 3.06s full 360 CW orbit):
     - ~2x higher per-frame angular velocity (7.5 deg/frame vs 4.5 deg/frame) to break I2V static lock
     - ~2.6x faster Wan2.1 training & inference attention than 81 frames
     - Still leaves 13 spare frames above 36-frame atlas sampling (`build_video_turntable_atlas.py`)
  2. Expanded 60 pot-free grounded variants (12 Trees, 10 Bushes, 9 Flowers, 9 Rosettes, 8 Cushions,
     12 Ribbed Cacti) to eliminate terracotta-pot hallucination and symmetric cactus stalling.
  3. Zero `"3d_npr_render"` caption entanglement: rotates across 4 clean motion-centric prompt
     templates carrying `psygarden_orbit360cw`, so inference `--negative_prompt` never cancels LoRA.

Usage:
  /tmp/psy_garden_venv_bpy/bin/python tools/turntable_model_lab/phase2_v2_build_dataset.py --validate-only
  /tmp/psy_garden_venv_bpy/bin/python tools/turntable_model_lab/phase2_v2_build_dataset.py --smoke-test
  /tmp/psy_garden_venv_bpy/bin/python tools/turntable_model_lab/phase2_v2_build_dataset.py --resume
"""

from __future__ import annotations

import argparse
import json
import sys
import tarfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from phase1b_build_dataset import (  # noqa: E402
    ALL_ARCHETYPES,
    ARCHETYPE_ACCENT_RGB,
    PHASE1B_CATALOG,
    _load_font,
    is_variant_complete,
    variant_paths,
    write_dataset_config_toml,
)

DEFAULT_TEX_DIR = Path("tools/turntable_model_lab/phase1_textures")
DEFAULT_OUT_DIR = Path("tools/turntable_model_lab/phase2_v2_dataset")
BRAIN_DIR = Path("/Users/kael/.gemini/antigravity/brain/9d26d51e-f955-47d5-9543-cf820d764bd5")
OVERVIEW_WALL_PATH = BRAIN_DIR / "phase2_v2_60plants_wall.jpg"

EXTRA_V2_VARIANTS: List[Dict[str, Any]] = [
    # +4 Canopy Trees (8 -> 12)
    {
        "slug": "pg_037_arch01_ginkgo_amber_open",
        "archetype": "arch01_canopy_tree",
        "variant_name": "ginkgo_amber_open",
        "seed": 1101,
        "species_desc": "a golden autumn ginkgo tree with open airy spreading boughs and amber-yellow fan leaves",
        "variant_cfg": {
            "leaf_tex": "leaf_ginkgo_fan.png",
            "neutral_leaf_tint": False,
            "leaf_size_mul": 0.94,
            "scale_xyz": (1.10, 0.96, 1.04),
            "mat_hsv": {
                "foliage": (0.485, 1.18, 1.06),
                "bark": (0.50, 1.05, 0.72),
            },
        },
    },
    {
        "slug": "pg_038_arch01_olive_cypress_airy",
        "archetype": "arch01_canopy_tree",
        "variant_name": "olive_cypress_airy",
        "seed": 1102,
        "species_desc": "a slender olive-silver ornamental garden tree with gnarled dark bark and layered feathery green foliage",
        "variant_cfg": {
            "leaf_tex": "leaf_slender_lance.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.12,
            "leaf_aspect": 0.68,
            "scale_xyz": (0.84, 0.84, 1.18),
            "mat_hsv": {
                "foliage": (0.53, 0.64, 1.12),
                "bark": (0.50, 0.80, 0.88),
            },
        },
    },
    {
        "slug": "pg_039_arch01_linden_sunlit",
        "archetype": "arch01_canopy_tree",
        "variant_name": "linden_sunlit",
        "seed": 1103,
        "species_desc": "a sunlit golden-lime linden tree with broad spreading heart-shaped foliage and dark gnarled roots",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.06,
            "leaf_aspect": 0.94,
            "scale_xyz": (1.04, 1.08, 0.96),
            "mat_hsv": {
                "foliage": (0.455, 1.16, 1.16),
                "bark": (0.49, 1.10, 0.76),
            },
        },
    },
    {
        "slug": "pg_040_arch01_persimmon_autumn",
        "archetype": "arch01_canopy_tree",
        "variant_name": "persimmon_autumn",
        "seed": 1104,
        "species_desc": "an autumn persimmon canopy tree ablaze with burnt tangerine-orange leaves and dark expressive branches",
        "variant_cfg": {
            "leaf_tex": "leaf_ginkgo_fan.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.02,
            "leaf_aspect": 0.90,
            "scale_xyz": (0.98, 1.05, 1.02),
            "mat_hsv": {
                "foliage": (0.44, 1.38, 1.02),
                "bark": (0.50, 0.95, 0.65),
            },
        },
    },
    # +3 Mound Bushes (7 -> 10)
    {
        "slug": "pg_041_arch02_camellia_coral",
        "archetype": "arch02_mound_bush",
        "variant_name": "camellia_coral",
        "seed": 208,
        "species_desc": "a blooming coral-apricot camellia bush with warm peach-pink blossoms tucked into dark glossy leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_clusters": 21,
            "scale_xyz": (0.98, 1.04, 1.04),
            "mat_hsv": {
                "petal": (0.545, 1.40, 1.08),
                "foliage": (0.54, 1.10, 0.76),
            },
        },
    },
    {
        "slug": "pg_042_arch02_jasmine_ivory",
        "archetype": "arch02_mound_bush",
        "variant_name": "jasmine_ivory",
        "seed": 209,
        "species_desc": "a fragrant white jasmine garden bush studded with small warm cream flowers on bright green twigs",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_clusters": 28,
            "scale_xyz": (1.10, 1.02, 0.94),
            "mat_hsv": {
                "petal": (0.50, 0.16, 1.26),
                "foliage": (0.50, 1.06, 1.04),
            },
        },
    },
    {
        "slug": "pg_043_arch02_spirea_gold_rose",
        "archetype": "arch02_mound_bush",
        "variant_name": "spirea_gold_rose",
        "seed": 210,
        "species_desc": "a sunlit golden-chartreuse spirea shrub flecked with soft magenta flower clusters",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_clusters": 25,
            "scale_xyz": (1.12, 1.08, 0.90),
            "mat_hsv": {
                "petal": (0.48, 1.45, 0.98),
                "foliage": (0.44, 1.18, 1.16),
            },
        },
    },
    # +3 Slender Flowers (6 -> 9)
    {
        "slug": "pg_044_arch03_foxglove_rose",
        "archetype": "arch03_slender_flower",
        "variant_name": "foxglove_rose",
        "seed": 307,
        "species_desc": "slender towering foxglove spikes lined with dusty rose-magenta tubular blooms and basal green leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "bud_tip_hex": "#c95b84",
            "stalk_jitter": True,
            "scale_xyz": (0.86, 0.90, 1.16),
            "mat_hsv": {
                "petal": (0.47, 1.28, 0.94),
                "foliage": (0.53, 1.04, 0.88),
            },
        },
    },
    {
        "slug": "pg_045_arch03_snapdragon_amber",
        "archetype": "arch03_slender_flower",
        "variant_name": "snapdragon_amber",
        "seed": 308,
        "species_desc": "upright amber-orange snapdragon flower stalks crowned with warm tangerine blooms and narrow green leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "bud_tip_hex": "#e88b2e",
            "stalk_jitter": True,
            "scale_xyz": (0.98, 0.94, 1.06),
            "mat_hsv": {
                "petal": (0.46, 1.32, 1.04),
                "foliage": (0.52, 1.00, 0.92),
            },
        },
    },
    {
        "slug": "pg_046_arch03_veronica_indigo",
        "archetype": "arch03_slender_flower",
        "variant_name": "veronica_indigo",
        "seed": 309,
        "species_desc": "tapered indigo-blue veronica flower spires with dense violet-blue florets and crisp lance leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_violet.png",
            "bud_tip_hex": "#4a5fd1",
            "stalk_jitter": True,
            "scale_xyz": (0.94, 0.94, 1.10),
            "mat_hsv": {
                "petal": (0.39, 1.34, 0.94),
                "foliage": (0.54, 1.02, 0.92),
            },
        },
    },
    # +4 Rosette Foliage (5 -> 9)
    {
        "slug": "pg_047_arch04_hosta_blue_jade",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "hosta_blue_jade",
        "seed": 406,
        "species_desc": "a sculptural dusty blue-jade hosta rosette with broad arched ribbed leaves radiating smoothly",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "back_tex": None,
            "blade_width_mul": 1.16,
            "petiole_bot_hex": "#2a4e46",
            "petiole_top_hex": "#487c72",
            "scale_xyz": (1.14, 1.06, 0.86),
            "mat_hsv": {
                "foliage": (0.64, 0.72, 1.08),
            },
        },
    },
    {
        "slug": "pg_048_arch04_fern_autumn_bronze",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "fern_autumn_bronze",
        "seed": 407,
        "species_desc": "an autumn bronze-ochre woodland fern rosette with finely divided warm golden-tan fronds",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "back_tex": None,
            "blade_width_mul": 0.82,
            "petiole_bot_hex": "#4a331d",
            "petiole_top_hex": "#7c5e31",
            "scale_xyz": (1.10, 1.14, 0.92),
            "mat_hsv": {
                "foliage": (0.36, 1.06, 1.08),
            },
        },
    },
    {
        "slug": "pg_049_arch04_agave_amber_edge",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "agave_amber_edge",
        "seed": 408,
        "species_desc": "a sturdy upright olive-green agave succulent rosette with radiating spear-shaped blades",
        "variant_cfg": {
            "leaf_tex": "leaf_slender_lance.png",
            "back_tex": None,
            "blade_width_mul": 0.72,
            "petiole_bot_hex": "#3d4f28",
            "petiole_top_hex": "#6a8244",
            "scale_xyz": (0.94, 0.94, 1.14),
            "mat_hsv": {
                "foliage": (0.47, 0.92, 1.06),
            },
        },
    },
    {
        "slug": "pg_050_arch04_calathea_silver_jade",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "calathea_silver_jade",
        "seed": 409,
        "species_desc": "a variegated silver-jade calathea foliage rosette with patterned pale sage leaves and deep maroon backs",
        "variant_cfg": {
            "leaf_tex": "leaf_rosette_calathea.png",
            "back_tex": "leaf_rosette_underside.png",
            "blade_width_mul": 1.04,
            "scale_xyz": (1.06, 0.98, 1.02),
            "mat_hsv": {
                "foliage": (0.56, 0.58, 1.24),
            },
        },
    },
    # +3 Carpet Cushions (5 -> 8)
    {
        "slug": "pg_051_arch05_saxifrage_rose",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "saxifrage_rose",
        "seed": 506,
        "species_desc": "a compact mossy saxifrage groundcover cushion dotted with vivid crimson-rose miniature star flowers",
        "variant_cfg": {
            "petal_tex_a": "petal_blossom_pink.png",
            "num_flowers": 38,
            "flower_mode": "all_a",
            "scale_xyz": (1.02, 1.02, 1.04),
            "mat_hsv": {
                "foliage": (0.53, 1.08, 0.88),
                "petal": (0.52, 1.68, 0.76),
            },
        },
    },
    {
        "slug": "pg_052_arch05_sedum_gold_mound",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "sedum_gold_mound",
        "seed": 507,
        "species_desc": "a bright chartreuse-gold creeping sedum cushion mound speckled with tiny golden blossoms",
        "variant_cfg": {
            "petal_tex_b": "petal_blossom_gold.png",
            "num_flowers": 28,
            "flower_mode": "all_b",
            "scale_xyz": (1.08, 1.08, 0.94),
            "mat_hsv": {
                "foliage": (0.43, 1.18, 1.24),
                "petal": (0.50, 1.24, 1.12),
            },
        },
    },
    {
        "slug": "pg_053_arch05_moss_emerald_undulating",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "moss_emerald_undulating",
        "seed": 508,
        "species_desc": "an undulating deep emerald woodland moss cushion with crisp dark botanical contours and no blooms",
        "variant_cfg": {
            "num_flowers": 0,
            "scale_xyz": (1.12, 1.00, 1.08),
            "mat_hsv": {
                "foliage": (0.56, 1.16, 0.74),
            },
        },
    },
    # +7 Ribbed Cacti (5 -> 12 total = 20% of dataset to break radial freeze & pot hallucination!)
    {
        "slug": "pg_054_arch06_golden_barrel_16rib_crown",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "golden_barrel_16rib_crown",
        "seed": 606,
        "species_desc": "a broad 16-ribbed emerald barrel cactus with prominent sunlit ribs, golden radial spines, and bright yellow crown flowers",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 16,
            "num_flowers": 7,
            "scale_xyz": (1.06, 1.06, 0.94),
            "mat_hsv": {
                "body": (0.51, 1.10, 0.96),
                "spine": (0.50, 1.25, 1.12),
                "petal": (0.50, 1.22, 1.14),
            },
        },
    },
    {
        "slug": "pg_055_arch06_golden_barrel_26rib_dense",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "golden_barrel_26rib_dense",
        "seed": 607,
        "species_desc": "a dense 26-ribbed golden barrel cactus covered in bright yellow spines, warm wool apex, and clustered golden blooms",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 26,
            "num_flowers": 11,
            "scale_xyz": (1.02, 1.02, 1.00),
            "mat_hsv": {
                "body": (0.52, 1.12, 0.88),
                "spine": (0.50, 1.35, 1.18),
                "petal": (0.50, 1.20, 1.16),
            },
        },
    },
    {
        "slug": "pg_056_arch06_amber_wooly_barrel",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "amber_wooly_barrel",
        "seed": 608,
        "species_desc": "an 18-ribbed deep jade barrel cactus with fluffy amber-cream apical wool and long golden-yellow needle clusters",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 18,
            "num_flowers": 5,
            "scale_xyz": (0.98, 0.98, 1.08),
            "mat_hsv": {
                "body": (0.54, 1.06, 0.80),
                "wool": (0.49, 1.12, 1.14),
                "spine": (0.49, 1.24, 1.14),
            },
        },
    },
    {
        "slug": "pg_057_arch06_blue_torch_columnar",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "blue_torch_columnar",
        "seed": 609,
        "species_desc": "a tall 12-ribbed dusty blue-sage columnar cactus with golden areole spines and pale butter-yellow top blooms",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 12,
            "num_flowers": 8,
            "scale_xyz": (0.68, 0.68, 1.54),
            "mat_hsv": {
                "body": (0.63, 0.66, 0.98),
                "spine": (0.50, 0.82, 1.22),
                "petal": (0.50, 0.70, 1.18),
            },
        },
    },
    {
        "slug": "pg_058_arch06_jade_scarlet_top",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "jade_scarlet_top",
        "seed": 610,
        "species_desc": "a rounded 20-ribbed jade-green barrel cactus with fine cream-gold needles and fiery red-orange crown flowers",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_ribs": 20,
            "num_flowers": 9,
            "scale_xyz": (1.04, 1.04, 0.96),
            "mat_hsv": {
                "body": (0.52, 1.02, 0.90),
                "petal": (0.56, 1.85, 0.82),
            },
        },
    },
    {
        "slug": "pg_059_arch06_lime_melon_cactus",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "lime_melon_cactus",
        "seed": 611,
        "species_desc": "a fluted 15-ribbed chartreuse-olive melon cactus studded with golden spine rosettes and yellow crown flowers",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 15,
            "num_flowers": 6,
            "scale_xyz": (1.08, 1.08, 0.90),
            "mat_hsv": {
                "body": (0.45, 1.08, 1.06),
                "spine": (0.50, 1.20, 1.10),
            },
        },
    },
    {
        "slug": "pg_060_arch06_bronze_gold_barrel",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "bronze_gold_barrel",
        "seed": 612,
        "species_desc": "a dark olive-emerald 24-ribbed barrel cactus illuminated by bright lemon-yellow spine clusters and golden flowers",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 24,
            "num_flowers": 10,
            "scale_xyz": (0.96, 0.96, 1.04),
            "mat_hsv": {
                "body": (0.48, 0.96, 0.74),
                "spine": (0.505, 1.42, 1.20),
                "petal": (0.50, 1.24, 1.15),
            },
        },
    },
]

V2_CATALOG: List[Dict[str, Any]] = list(PHASE1B_CATALOG) + EXTRA_V2_VARIANTS

V2_CAPTION_TEMPLATES: Tuple[str, ...] = (
    (
        "a botanical ink and watercolor illustration of {desc} on a solid pure white studio background, "
        "psygarden_orbit360cw smooth steady clockwise 360 degree turntable rotation in place, "
        "constant scale, fixed camera angle, pure white background"
    ),
    (
        "hand-inked botanical artwork of {desc}, isolated on a clean solid white #FFFFFF background, "
        "psygarden_orbit360cw full 360-degree clockwise orbit revealing front, side, and back evenly, "
        "fixed camera and scale"
    ),
    (
        "full-plant botanical specimen of {desc} centered on a pure white studio canvas, "
        "performing psygarden_orbit360cw continuous clockwise 360 degree spin, steady angular speed, no background clutter"
    ),
    (
        "detailed botanical study of {desc} against a solid pure white background, "
        "psygarden_orbit360cw steady 360 degree clockwise turntable rotation completing a seamless full turn"
    ),
)


def build_v2_caption(species_desc: str, idx: int) -> str:
    tmpl = V2_CAPTION_TEMPLATES[idx % len(V2_CAPTION_TEMPLATES)]
    return tmpl.format(desc=species_desc.strip())


def validate_v2_catalog(tex_dir: Path) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    if len(V2_CATALOG) != 60:
        errors.append(f"Expected 60 catalog items, got {len(V2_CATALOG)}")

    seen_slugs = set()
    seen_seeds = set()
    arch_counts: Dict[str, int] = {a: 0 for a in ALL_ARCHETYPES}

    for idx, spec in enumerate(V2_CATALOG):
        slug = spec["slug"]
        arch = spec["archetype"]
        seed = spec["seed"]
        cfg = spec.get("variant_cfg", {})

        if slug in seen_slugs:
            errors.append(f"Duplicate slug: {slug}")
        seen_slugs.add(slug)
        if seed in seen_seeds:
            errors.append(f"Duplicate seed {seed} on {slug}")
        seen_seeds.add(seed)
        if arch not in arch_counts:
            errors.append(f"Invalid archetype {arch} on {slug}")
        else:
            arch_counts[arch] += 1

        cap = build_v2_caption(spec["species_desc"], idx)
        if "3d_npr_render" in cap or "psygarden_orbit360cw" not in cap:
            errors.append(f"Invalid V2 caption rules on {slug}: {cap}")

        for tex_key in ("leaf_tex", "back_tex", "petal_tex", "petal_tex_a", "petal_tex_b", "bark_tex"):
            tval = cfg.get(tex_key)
            if tval is not None:
                tp = tex_dir / tval
                if not tp.exists():
                    errors.append(f"Missing texture {tp} referenced by {slug}.{tex_key}")

    expected_counts = {
        "arch01_canopy_tree": 12,
        "arch02_mound_bush": 10,
        "arch03_slender_flower": 9,
        "arch04_rosette_foliage": 9,
        "arch05_carpet_cushion": 8,
        "arch06_ribbed_cactus": 12,
    }
    if arch_counts != expected_counts:
        errors.append(f"Archetype count mismatch: got {arch_counts}, expected {expected_counts}")
    return len(errors) == 0, errors


def write_v2_manifest(out_dir: Path, frames: int, blender_version: Optional[str] = None) -> Tuple[Path, Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    missing: List[str] = []
    for idx, spec in enumerate(V2_CATALOG):
        slug = spec["slug"]
        if not is_variant_complete(out_dir, slug):
            missing.append(slug)
            continue
        p = variant_paths(out_dir, slug)
        meta = json.loads(p["meta"].read_text())
        entries.append(
            {
                "slug": slug,
                "archetype": spec["archetype"],
                "variant_name": spec["variant_name"],
                "seed": spec["seed"],
                "caption": build_v2_caption(spec["species_desc"], idx),
                "video_rel": f"videos/{slug}.mp4",
                "caption_rel": f"videos/{slug}.txt",
                "frame0_rel": f"frames0/{slug}_frame0.png",
                "frame90_rel": f"frames90/{slug}_frame90.png",
                "meta_rel": f"meta/{slug}_meta.json",
                "w0_px": meta.get("w0_px"),
                "w90_px": meta.get("w90_px"),
                "w90_over_w0": meta.get("w90_over_w0"),
                "frame_end_mae": meta.get("frame0_vs_frame80_mae"),
                "clipped_frames": meta.get("clipped_frames"),
                "pure_white_bg_ok": meta.get("pure_white_bg_ok"),
                "floating_islands_max": meta.get("floating_islands_max"),
                "render_sec": meta.get("render_sec"),
                "sec_per_frame": meta.get("sec_per_frame"),
            }
        )

    def _safe_mean(key: str) -> Optional[float]:
        vals = [float(e[key]) for e in entries if e.get(key) is not None]
        return round(float(np.mean(vals)), 4) if vals else None

    def _safe_max(key: str) -> Optional[float]:
        vals = [float(e[key]) for e in entries if e.get(key) is not None]
        return round(float(np.max(vals)), 4) if vals else None

    summary = {
        "total_catalog_variants": len(V2_CATALOG),
        "completed_variants": len(entries),
        "missing_variants": missing,
        "frames_per_video": frames,
        "blender_version": blender_version,
        "mean_w90_over_w0": _safe_mean("w90_over_w0"),
        "max_frame_end_mae": _safe_max("frame_end_mae"),
        "mean_sec_per_frame": _safe_mean("sec_per_frame"),
        "total_render_sec": round(sum(float(e.get("render_sec") or 0.0) for e in entries), 2),
        "total_clipped_frames": int(sum(int(e.get("clipped_frames") or 0) for e in entries)),
        "all_pure_white_ok": bool(entries) and all(bool(e.get("pure_white_bg_ok")) for e in entries),
        "variants": entries,
    }
    manifest_path = out_dir / "dataset_manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(summary, indent=2))
    return manifest_path, summary


def build_v2_overview_wall(out_dir: Path, out_paths: Sequence[Path], frames: int) -> None:
    cols = 6
    rows = 10
    sub = 136
    inner_gap = 4
    pad = 12
    top_h = 54
    tile_w = sub * 2 + inner_gap + 12
    tile_h = sub + 42

    W = pad + cols * (tile_w + pad)
    H = top_h + rows * (tile_h + pad) + pad
    canvas = Image.new("RGB", (W, H), (242, 244, 248))
    draw = ImageDraw.Draw(canvas)
    f_title = _load_font(20)
    f_sub = _load_font(12)
    f_lbl = _load_font(11)
    f_sm = _load_font(10)

    man_p = out_dir / "dataset_manifest.json"
    man = json.loads(man_p.read_text()) if man_p.exists() else {}
    draw.text(
        (pad, 8),
        f"Psy Garden Phase 2 V2 — 60-Plant {frames}F Botanical Turntable Dataset ({man.get('completed_variants', 0)}/60)",
        fill=(24, 24, 28),
        font=f_title,
    )
    draw.text(
        (pad, 33),
        f"12 Trees, 10 Bushes, 9 Flowers, 9 Rosettes, 8 Cushions, 12 Cacti | Mean w90/w0={man.get('mean_w90_over_w0')} | No 3d_npr_render tag | Pure #FFFFFF",
        fill=(72, 76, 84),
        font=f_sub,
    )

    for idx, spec in enumerate(V2_CATALOG):
        r, c = divmod(idx, cols)
        x0 = pad + c * (tile_w + pad)
        y0 = top_h + r * (tile_h + pad)
        slug = spec["slug"]
        arch = spec["archetype"]
        accent = ARCHETYPE_ACCENT_RGB.get(arch, (90, 90, 90))
        paths = variant_paths(out_dir, slug)

        draw.rectangle([x0, y0, x0 + tile_w, y0 + tile_h], fill=(255, 255, 255), outline=(206, 210, 218))
        draw.rectangle([x0, y0, x0 + tile_w, y0 + 3], fill=accent)
        draw.text((x0 + 6, y0 + 6), f"#{idx + 1:02d} {spec['variant_name']}", fill=(28, 28, 32), font=f_lbl)

        if paths["meta"].exists():
            meta = json.loads(paths["meta"].read_text())
            w_r = float(meta.get("w90_over_w0", 0.0))
            r_col = (22, 124, 52) if w_r >= 0.75 else (196, 42, 42)
            draw.text((x0 + tile_w - 66, y0 + 6), f"w={w_r:.2f}", fill=r_col, font=f_lbl)

        img_y = y0 + 24
        for sub_idx, (kp, tag) in enumerate(((paths["frame0"], "0d"), (paths["frame90"], "90d"))):
            sx = x0 + 6 + sub_idx * (sub + inner_gap)
            if kp.exists():
                im = Image.open(kp).convert("RGB").resize((sub, sub), Image.Resampling.LANCZOS)
                canvas.paste(im, (sx, img_y))
            draw.rectangle([sx, img_y, sx + sub - 1, img_y + sub - 1], outline=(224, 226, 232))
            draw.text((sx + 3, img_y + 2), tag, fill=(75, 78, 86), font=f_sm)

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(p, quality=92)


def pack_tarball(out_dir: Path, tar_path: Path) -> Path:
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w:gz") as tf:
        for rel in ("videos", "dataset_config.toml", "dataset_manifest.json"):
            src = out_dir / rel
            if src.exists():
                tf.add(src, arcname=rel)
    return tar_path


def main() -> None:
    ap = argparse.ArgumentParser(description="Build 60-variant 49-frame Phase 2 V2 botanical turntable dataset")
    ap.add_argument("--tex-dir", type=Path, default=DEFAULT_TEX_DIR)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--tar-out", type=Path, default=Path("tools/turntable_model_lab/phase2_v2_dataset.tar.gz"))
    ap.add_argument("--frames", type=int, default=49)
    ap.add_argument("--size", type=int, default=512)
    ap.add_argument("--samples", type=int, default=8)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--validate-only", action="store_true")
    ap.add_argument("--smoke-test", action="store_true", help="Render 1 variant x 2 frames to verify V2 setup")
    ap.add_argument("--rebuild-summary-only", action="store_true")
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--no-denoise", action="store_true")
    args = ap.parse_args()

    ok, errors = validate_v2_catalog(args.tex_dir)
    if not ok:
        raise RuntimeError("V2 Catalog validation failed:\n  - " + "\n  - ".join(errors))
    if args.validate_only:
        print(f"[OK] Validated {len(V2_CATALOG)} V2 variants across 6 archetypes; zero 3d_npr_render caption tags.")
        return

    if args.rebuild_summary_only:
        toml_p = write_dataset_config_toml(args.out_dir, size=args.size, frames=args.frames)
        man_p, summary = write_v2_manifest(args.out_dir, frames=args.frames)
        build_v2_overview_wall(args.out_dir, [OVERVIEW_WALL_PATH, args.out_dir / "phase2_v2_60plants_wall.jpg"], args.frames)
        if summary["completed_variants"] == 60:
            pack_tarball(args.out_dir, args.tar_out)
        print(f"[OK] Rebuilt V2 summary: {summary['completed_variants']}/60 complete -> {man_p}, {toml_p}")
        return

    import bpy  # noqa: E402
    import phase1_procedural_plants as p1  # noqa: E402

    targets = V2_CATALOG[:1] if args.smoke_test else V2_CATALOG[args.start :]
    if not args.smoke_test and args.limit is not None:
        targets = targets[: args.limit]

    print(
        f"=== Phase 2 V2 Botanical Dataset Builder (Blender {bpy.app.version_string}) ===\n"
        f"Targets={len(targets)}  Frames={args.frames}  Size={args.size}  Samples={args.samples}  OutDir={args.out_dir}",
        flush=True,
    )

    t_all0 = time.perf_counter()
    if args.smoke_test:
        spec = V2_CATALOG[53]  # pg_054_arch06_golden_barrel_16rib_crown (new cactus variant)
        smoke_dir = args.out_dir / "smoke_test"
        arch = spec["archetype"]
        meta, _, _ = p1.render_archetype(
            archetype=arch,
            arch_idx=ALL_ARCHETYPES.index(arch),
            seed=int(spec["seed"]),
            frames=args.frames,
            size=args.size,
            samples=args.samples,
            tex_dir=args.tex_dir,
            out_dir=smoke_dir,
            use_denoising=not args.no_denoise,
            force_cpu=args.cpu,
            benchmark_only=True,
            fast_gpu_ink=True,
            variant_cfg=spec.get("variant_cfg"),
            output_slug=spec["slug"],
            frame0_path=smoke_dir / f"{spec['slug']}_f0.png",
            frame90_path=smoke_dir / f"{spec['slug']}_f90.png",
        )
        print("SMOKE_OK", json.dumps(meta, indent=2), flush=True)
        return

    rendered_now = 0
    skipped_now = 0
    for local_i, spec in enumerate(targets, start=1):
        global_i = V2_CATALOG.index(spec)
        slug = spec["slug"]
        arch = spec["archetype"]
        paths = variant_paths(args.out_dir, slug)
        if args.resume and is_variant_complete(args.out_dir, slug):
            skipped_now += 1
            print(f"[{local_i:02d}/{len(targets):02d}] [SKIP] {slug}", flush=True)
            continue

        print(f"\n[{local_i:02d}/{len(targets):02d}] Rendering {slug} ({arch}, seed={spec['seed']}) ...", flush=True)
        meta, _, _ = p1.render_archetype(
            archetype=arch,
            arch_idx=ALL_ARCHETYPES.index(arch),
            seed=int(spec["seed"]),
            frames=args.frames,
            size=args.size,
            samples=args.samples,
            tex_dir=args.tex_dir,
            out_dir=args.out_dir,
            use_denoising=not args.no_denoise,
            force_cpu=args.cpu,
            benchmark_only=False,
            fast_gpu_ink=True,
            variant_cfg=spec.get("variant_cfg"),
            output_slug=slug,
            mp4_path=paths["mp4"],
            frame0_path=paths["frame0"],
            frame90_path=paths["frame90"],
            meta_path=paths["meta"],
        )

        caption = build_v2_caption(spec["species_desc"], global_i)
        paths["txt"].parent.mkdir(parents=True, exist_ok=True)
        paths["txt"].write_text(caption + "\n")

        meta["variant_name"] = spec["variant_name"]
        meta["species_desc"] = spec["species_desc"]
        meta["caption"] = caption
        meta["caption_path"] = str(paths["txt"])
        meta["scale_xyz"] = list(spec.get("variant_cfg", {}).get("scale_xyz", (1.0, 1.0, 1.0)))
        paths["meta"].write_text(json.dumps(meta, indent=2))
        rendered_now += 1

        elapsed = time.perf_counter() - t_all0
        rem = len(targets) - local_i
        if rendered_now > 0 and rem > 0:
            eta_min = (elapsed / rendered_now) * rem / 60.0
            print(f"  [PROGRESS] done={local_i}/{len(targets)} rendered={rendered_now} ETA~{eta_min:.1f} min", flush=True)

    toml_p = write_dataset_config_toml(args.out_dir, size=args.size, frames=args.frames)
    man_p, summary = write_v2_manifest(args.out_dir, frames=args.frames, blender_version=bpy.app.version_string)
    build_v2_overview_wall(args.out_dir, [OVERVIEW_WALL_PATH, args.out_dir / "phase2_v2_60plants_wall.jpg"], args.frames)
    tar_p = pack_tarball(args.out_dir, args.tar_out)
    print(
        f"\n=== V2 DATASET DONE ({(time.perf_counter() - t_all0) / 60.0:.1f} min) ===\n"
        f"Completed={summary['completed_variants']}/60  Mean w90/w0={summary['mean_w90_over_w0']}  "
        f"MaxEndMAE={summary['max_frame_end_mae']}  Clipped={summary['total_clipped_frames']}  WhiteOK={summary['all_pure_white_ok']}\n"
        f"Toml={toml_p}  Manifest={man_p}  Tar={tar_p} ({tar_p.stat().st_size / (1024**2):.1f} MB)",
        flush=True,
    )


if __name__ == "__main__":
    main()
