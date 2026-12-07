#!/usr/bin/env python3
"""
Phase 1B: 36-Variant Diverse Synthetic Botanical Turntable Dataset Builder (Blender 5.0 / Cycles Metal GPU).

Generates 36 structurally and chromatically diverse grounded 3D botanical turntable videos
(512x512, 81 frames, 16 fps, exact CW 0->360 deg, pure #FFFFFF studio background) across all
6 verified botanical archetypes using fast Metal-GPU inverted-hull ink outlines, plus:
  - Per-video musubi-tuner captions (`videos/<slug>.txt`)
  - Canonical 0-deg and 90-deg keyframe PNGs (`frames0/`, `frames90/`)
  - Per-variant quantitative QA metadata (`meta/<slug>_meta.json`)
  - Dataset manifest (`dataset_manifest.json`) and musubi-tuner config (`dataset_config.toml`)
  - 6x6 36-Plant Overview Wall (`phase1b_36plants_wall.jpg`)

Usage (run with /tmp/psy_garden_venv_bpy/bin/python outside macOS Seatbelt sandbox):
  # Step 1: Fast 3-variant x 2-frame smoke test (<15s) to visually inspect GPU ink & speed
  /tmp/psy_garden_venv_bpy/bin/python tools/turntable_model_lab/phase1b_build_dataset.py --smoke-test

  # Step 2: Full resumable 36-variant dataset render
  /tmp/psy_garden_venv_bpy/bin/python tools/turntable_model_lab/phase1b_build_dataset.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# Ensure sibling imports work regardless of working directory
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

DEFAULT_TEX_DIR = Path("tools/turntable_model_lab/phase1_textures")
DEFAULT_OUT_DIR = Path("tools/turntable_model_lab/phase1b_dataset")
BRAIN_DIR = Path("/Users/kael/.gemini/antigravity/brain/17a5742c-a0d8-4257-87f1-28db90899b2f")
SMOKE_PREVIEW_PATH = BRAIN_DIR / "phase1b_smoke_preview.jpg"
OVERVIEW_WALL_PATH = BRAIN_DIR / "phase1b_36plants_wall.jpg"

SMOKE_TEST_SLUGS: Tuple[str, ...] = (
    "pg_001_arch01_ginkgo_gold",
    "pg_002_arch01_maple_crimson",
    "pg_032_arch06_golden_barrel_classic",
)

ALL_ARCHETYPES: Tuple[str, ...] = (
    "arch01_canopy_tree",
    "arch02_mound_bush",
    "arch03_slender_flower",
    "arch04_rosette_foliage",
    "arch05_carpet_cushion",
    "arch06_ribbed_cactus",
)

ARCHETYPE_ACCENT_RGB: Dict[str, Tuple[int, int, int]] = {
    "arch01_canopy_tree": (196, 146, 36),
    "arch02_mound_bush": (198, 92, 128),
    "arch03_slender_flower": (124, 92, 186),
    "arch04_rosette_foliage": (48, 138, 86),
    "arch05_carpet_cushion": (96, 152, 74),
    "arch06_ribbed_cactus": (182, 108, 52),
}


# ---------------------------------------------------------------------------
# Explicit Deterministic 36-Variant Botanical Catalog (8 + 7 + 6 + 5 + 5 + 5)
# ---------------------------------------------------------------------------
PHASE1B_CATALOG: List[Dict[str, Any]] = [
    # =========================================================================
    # Archetype 1: Canopy Trees (8 variants)
    # =========================================================================
    {
        "slug": "pg_001_arch01_ginkgo_gold",
        "archetype": "arch01_canopy_tree",
        "variant_name": "ginkgo_gold",
        "seed": 42,
        "species_desc": "a golden autumn ginkgo tree with dense fan-shaped amber-gold foliage and a gnarled flared trunk",
        "variant_cfg": {
            "leaf_tex": "leaf_ginkgo_fan.png",
            "neutral_leaf_tint": False,
            "scale_xyz": (1.0, 1.0, 1.0),
        },
    },
    {
        "slug": "pg_002_arch01_maple_crimson",
        "archetype": "arch01_canopy_tree",
        "variant_name": "maple_crimson",
        "seed": 101,
        "species_desc": "a crimson autumn maple tree with rich scarlet-red and burnt-orange broad foliage and dark spreading boughs",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.08,
            "leaf_aspect": 0.88,
            "scale_xyz": (1.08, 1.08, 0.98),
            "mat_hsv": {
                "foliage": (0.212, 1.38, 1.72),
                "bark": (0.48, 0.85, 0.82),
            },
        },
    },
    {
        "slug": "pg_003_arch01_sakura_blossom",
        "archetype": "arch01_canopy_tree",
        "variant_name": "sakura_blossom",
        "seed": 102,
        "species_desc": "a blooming Japanese sakura cherry blossom tree crowned with dense soft pink petals and dark cherry bark",
        "variant_cfg": {
            "leaf_tex": "petal_blossom_pink.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.05,
            "leaf_aspect": 0.96,
            "leaf_taper_base": 0.65,
            "scale_xyz": (1.12, 1.12, 0.96),
            "mat_hsv": {
                "foliage": (0.50, 1.16, 1.05),
                "bark": (0.46, 0.85, 0.64),
            },
        },
    },
    {
        "slug": "pg_004_arch01_oak_emerald",
        "archetype": "arch01_canopy_tree",
        "variant_name": "oak_emerald",
        "seed": 103,
        "species_desc": "a sturdy English oak tree with a broad deep emerald-green leaf canopy and thick furrowed brown trunk",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.12,
            "leaf_aspect": 0.86,
            "scale_xyz": (1.14, 1.14, 0.96),
            "mat_hsv": {
                "foliage": (0.54, 1.12, 0.74),
                "bark": (0.49, 0.82, 0.76),
            },
        },
    },
    {
        "slug": "pg_005_arch01_birch_chartreuse",
        "archetype": "arch01_canopy_tree",
        "variant_name": "birch_chartreuse",
        "seed": 104,
        "species_desc": "a tall slender silver birch tree with bright chartreuse golden-green leaves and pale silvery-white bark",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 0.94,
            "leaf_aspect": 0.82,
            "scale_xyz": (0.78, 0.78, 1.24),
            "mat_hsv": {
                "foliage": (0.445, 1.15, 1.48),
                "bark": (0.50, 0.18, 3.05),
            },
        },
    },
    {
        "slug": "pg_006_arch01_banyan_olive",
        "archetype": "arch01_canopy_tree",
        "variant_name": "banyan_olive",
        "seed": 105,
        "species_desc": "a wide spreading tropical banyan tree with a broad umbrella canopy of warm olive-green foliage and buttressed roots",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.14,
            "leaf_aspect": 0.90,
            "scale_xyz": (1.24, 1.24, 0.86),
            "mat_hsv": {
                "foliage": (0.44, 0.85, 0.70),
                "bark": (0.51, 0.74, 0.74),
            },
        },
    },
    {
        "slug": "pg_007_arch01_beech_copper",
        "archetype": "arch01_canopy_tree",
        "variant_name": "beech_copper",
        "seed": 106,
        "species_desc": "a stately copper beech tree with warm burnished copper-bronze foliage and a rounded stately crown",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.04,
            "leaf_aspect": 0.84,
            "scale_xyz": (0.96, 0.96, 1.08),
            "mat_hsv": {
                "foliage": (0.225, 0.95, 0.95),
                "bark": (0.50, 0.55, 0.92),
            },
        },
    },
    {
        "slug": "pg_008_arch01_elm_jade",
        "archetype": "arch01_canopy_tree",
        "variant_name": "elm_jade",
        "seed": 107,
        "species_desc": "a classic spring-jade elm tree with a lush rounded dome of fresh vibrant jade-green leaves",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "neutral_leaf_tint": True,
            "leaf_size_mul": 1.04,
            "leaf_aspect": 0.85,
            "scale_xyz": (1.03, 1.03, 1.04),
            "mat_hsv": {
                "foliage": (0.53, 1.08, 1.18),
                "bark": (0.50, 0.90, 0.92),
            },
        },
    },
    # =========================================================================
    # Archetype 2: Mound Bushes (7 variants)
    # =========================================================================
    {
        "slug": "pg_009_arch02_hydrangea_pink",
        "archetype": "arch02_mound_bush",
        "variant_name": "hydrangea_pink",
        "seed": 201,
        "species_desc": "a lush blooming pink hydrangea bush covered in rounded rose-pink flower clusters and dense serrated green leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_clusters": 22,
            "scale_xyz": (1.0, 1.0, 1.0),
        },
    },
    {
        "slug": "pg_010_arch02_hydrangea_blue",
        "archetype": "arch02_mound_bush",
        "variant_name": "hydrangea_blue",
        "seed": 202,
        "species_desc": "a full dome-shaped blue hydrangea shrub with vibrant sky-blue flower clusters nestled in cool dark green foliage",
        "variant_cfg": {
            "petal_tex": "petal_blossom_violet.png",
            "num_clusters": 24,
            "scale_xyz": (1.06, 1.06, 0.98),
            "mat_hsv": {
                "petal": (0.35, 1.35, 1.08),
                "foliage": (0.54, 1.04, 0.86),
            },
        },
    },
    {
        "slug": "pg_011_arch02_datura_cream_white",
        "archetype": "arch02_mound_bush",
        "variant_name": "datura_cream_white",
        "seed": 203,
        "species_desc": "an ornamental white flowering datura shrub with luminous ivory-cream blossoms over deep forest-green leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_clusters": 20,
            "scale_xyz": (1.05, 1.05, 0.96),
            "mat_hsv": {
                "petal": (0.50, 0.10, 1.28),
                "foliage": (0.53, 1.08, 0.78),
            },
        },
    },
    {
        "slug": "pg_012_arch02_rose_crimson",
        "archetype": "arch02_mound_bush",
        "variant_name": "rose_crimson",
        "seed": 204,
        "species_desc": "a rich garden rose bush dotted with deep velvety crimson-red blooms and dark emerald foliage",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_clusters": 22,
            "scale_xyz": (0.92, 0.92, 1.12),
            "mat_hsv": {
                "petal": (0.54, 1.85, 0.62),
                "foliage": (0.54, 1.10, 0.80),
            },
        },
    },
    {
        "slug": "pg_013_arch02_forsythia_gold",
        "archetype": "arch02_mound_bush",
        "variant_name": "forsythia_gold",
        "seed": 205,
        "species_desc": "a spreading spring forsythia bush bursting with bright golden-yellow blossoms and fresh lime-green leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_clusters": 26,
            "scale_xyz": (1.14, 1.14, 0.92),
            "mat_hsv": {
                "petal": (0.51, 1.15, 1.12),
                "foliage": (0.48, 1.06, 1.08),
            },
        },
    },
    {
        "slug": "pg_014_arch02_rhododendron_lavender",
        "archetype": "arch02_mound_bush",
        "variant_name": "rhododendron_lavender",
        "seed": 206,
        "species_desc": "a lush lavender rhododendron shrub with abundant soft purple-violet flower clusters and deep evergreen leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_violet.png",
            "num_clusters": 24,
            "scale_xyz": (1.08, 1.08, 1.02),
            "mat_hsv": {
                "petal": (0.52, 1.20, 1.06),
                "foliage": (0.55, 1.08, 0.76),
            },
        },
    },
    {
        "slug": "pg_015_arch02_boxwood_emerald",
        "archetype": "arch02_mound_bush",
        "variant_name": "boxwood_emerald",
        "seed": 207,
        "species_desc": "a dense rounded emerald-green boxwood evergreen bush with layered glossy foliage and no flowers",
        "variant_cfg": {
            "num_clusters": 0,
            "scale_xyz": (0.94, 0.94, 1.04),
            "mat_hsv": {
                "foliage": (0.54, 1.12, 0.84),
            },
        },
    },
    # =========================================================================
    # Archetype 3: Tall Slender Flowers (6 variants)
    # =========================================================================
    {
        "slug": "pg_016_arch03_delphinium_violet",
        "archetype": "arch03_slender_flower",
        "variant_name": "delphinium_violet",
        "seed": 301,
        "species_desc": "tall slender violet delphinium flower stalks with helical purple blossoms and arching basal sword leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_violet.png",
            "bud_tip_hex": "#8c5ee0",
            "stalk_jitter": True,
            "scale_xyz": (0.88, 0.88, 1.14),
            "mat_hsv": {
                "petal": (0.49, 1.24, 0.96),
            },
        },
    },
    {
        "slug": "pg_017_arch03_lily_white_gold",
        "archetype": "arch03_slender_flower",
        "variant_name": "lily_white_gold",
        "seed": 302,
        "species_desc": "graceful white garden lily stalks with pure ivory trumpet blossoms, golden stamens, and lush lance leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "bud_tip_hex": "#f2efe4",
            "stalk_jitter": True,
            "scale_xyz": (1.06, 1.06, 0.96),
            "mat_hsv": {
                "petal": (0.50, 0.08, 1.28),
                "foliage": (0.52, 1.08, 0.90),
            },
        },
    },
    {
        "slug": "pg_018_arch03_iris_golden",
        "archetype": "arch03_slender_flower",
        "variant_name": "iris_golden",
        "seed": 303,
        "species_desc": "tall golden iris flower stalks with luminous amber-yellow petals and crisp upright sword-shaped leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "bud_tip_hex": "#f2c840",
            "stalk_jitter": True,
            "scale_xyz": (1.02, 1.02, 1.02),
            "mat_hsv": {
                "petal": (0.50, 1.14, 1.08),
                "foliage": (0.54, 0.95, 0.96),
            },
        },
    },
    {
        "slug": "pg_019_arch03_hollyhock_rose",
        "archetype": "arch03_slender_flower",
        "variant_name": "hollyhock_rose",
        "seed": 304,
        "species_desc": "tall cottage hollyhock flower spires lined with vibrant rose-pink blossoms and bright green foliage",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "bud_tip_hex": "#e6648c",
            "stalk_jitter": True,
            "scale_xyz": (0.90, 0.90, 1.12),
            "mat_hsv": {
                "petal": (0.49, 1.40, 0.96),
            },
        },
    },
    {
        "slug": "pg_020_arch03_agapanthus_skyblue",
        "archetype": "arch03_slender_flower",
        "variant_name": "agapanthus_skyblue",
        "seed": 305,
        "species_desc": "slender sky-blue agapanthus lily stalks crowned with cerulean blue blossoms and arching strap leaves",
        "variant_cfg": {
            "petal_tex": "petal_blossom_violet.png",
            "bud_tip_hex": "#5cb6e6",
            "stalk_jitter": True,
            "scale_xyz": (1.04, 1.04, 0.98),
            "mat_hsv": {
                "petal": (0.33, 1.32, 1.14),
                "foliage": (0.56, 0.92, 0.94),
            },
        },
    },
    {
        "slug": "pg_021_arch03_gladiolus_coral",
        "archetype": "arch03_slender_flower",
        "variant_name": "gladiolus_coral",
        "seed": 306,
        "species_desc": "upright gladiolus flower spikes with warm coral-apricot trumpet blooms and tapered sword-like foliage",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "bud_tip_hex": "#eb744c",
            "stalk_jitter": True,
            "scale_xyz": (0.94, 0.94, 1.08),
            "mat_hsv": {
                "petal": (0.555, 1.48, 1.04),
                "foliage": (0.50, 1.06, 1.04),
            },
        },
    },
    # =========================================================================
    # Archetype 4: Rosette Foliage (5 variants)
    # =========================================================================
    {
        "slug": "pg_022_arch04_calathea_emerald_burgundy",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "calathea_emerald_burgundy",
        "seed": 401,
        "species_desc": "an ornamental tropical calathea rosette with striped emerald-green leaves and deep burgundy-plum undersides",
        "variant_cfg": {
            "leaf_tex": "leaf_rosette_calathea.png",
            "back_tex": "leaf_rosette_underside.png",
            "scale_xyz": (1.0, 1.0, 1.0),
        },
    },
    {
        "slug": "pg_023_arch04_fern_bright_green",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "fern_bright_green",
        "seed": 402,
        "species_desc": "a lush arching woodland fern rosette with vibrant spring-green serrated fronds radiating from a central crown",
        "variant_cfg": {
            "leaf_tex": "leaf_broad_bush.png",
            "back_tex": None,
            "blade_width_mul": 0.85,
            "petiole_bot_hex": "#2f5728",
            "petiole_top_hex": "#5f9938",
            "scale_xyz": (1.16, 1.16, 0.90),
            "mat_hsv": {
                "foliage": (0.485, 1.12, 1.35),
            },
        },
    },
    {
        "slug": "pg_024_arch04_agave_blue_teal",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "agave_blue_teal",
        "seed": 403,
        "species_desc": "a sculptural desert blue agave rosette with upright dusty blue-teal sword-shaped succulent leaves",
        "variant_cfg": {
            "leaf_tex": "leaf_slender_lance.png",
            "back_tex": None,
            "blade_width_mul": 0.64,
            "petiole_bot_hex": "#335959",
            "petiole_top_hex": "#558282",
            "scale_xyz": (0.90, 0.90, 1.12),
            "mat_hsv": {
                "foliage": (0.69, 0.78, 1.10),
            },
        },
    },
    {
        "slug": "pg_025_arch04_hosta_lime_gold",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "hosta_lime_gold",
        "seed": 404,
        "species_desc": "a low spreading variegated hosta rosette with broad luminous lime-gold striped foliage",
        "variant_cfg": {
            "leaf_tex": "leaf_rosette_calathea.png",
            "back_tex": None,
            "blade_width_mul": 1.10,
            "petiole_bot_hex": "#4a732a",
            "petiole_top_hex": "#85ad32",
            "scale_xyz": (1.18, 1.18, 0.80),
            "mat_hsv": {
                "foliage": (0.415, 1.25, 1.50),
            },
        },
    },
    {
        "slug": "pg_026_arch04_alocasia_bronze_dark",
        "archetype": "arch04_rosette_foliage",
        "variant_name": "alocasia_bronze_dark",
        "seed": 405,
        "species_desc": "a dramatic tall dark bronze alocasia plant with glossy deep bronze-emerald veined leaves and dark wine undersides",
        "variant_cfg": {
            "leaf_tex": "leaf_rosette_calathea.png",
            "back_tex": "leaf_rosette_underside.png",
            "blade_width_mul": 0.96,
            "petiole_bot_hex": "#381822",
            "petiole_top_hex": "#4c362e",
            "scale_xyz": (0.90, 0.90, 1.20),
            "mat_hsv": {
                "foliage": (0.48, 0.56, 0.38),
            },
        },
    },
    # =========================================================================
    # Archetype 5: Low Carpet & Moss Cushions (5 variants)
    # =========================================================================
    {
        "slug": "pg_027_arch05_phlox_pink_moss",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "phlox_pink_moss",
        "seed": 501,
        "species_desc": "a low pillowy green moss phlox groundcover cushion dotted with tiny pink and golden star blossoms",
        "variant_cfg": {
            "petal_tex_a": "petal_blossom_pink.png",
            "petal_tex_b": "petal_blossom_gold.png",
            "num_flowers": 32,
            "flower_mode": "mixed",
            "scale_xyz": (1.0, 1.0, 1.0),
        },
    },
    {
        "slug": "pg_028_arch05_clover_gold_bloom",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "clover_gold_bloom",
        "seed": 502,
        "species_desc": "a lush spreading green clover carpet cushion speckled with cheerful bright golden-yellow meadow blooms",
        "variant_cfg": {
            "petal_tex_b": "petal_blossom_gold.png",
            "num_flowers": 34,
            "flower_mode": "all_b",
            "scale_xyz": (1.06, 1.06, 0.94),
            "mat_hsv": {
                "foliage": (0.49, 1.06, 1.08),
                "petal": (0.51, 1.18, 1.10),
            },
        },
    },
    {
        "slug": "pg_029_arch05_thyme_lavender",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "thyme_lavender",
        "seed": 503,
        "species_desc": "a low creeping wild thyme groundcover mat of sage-green foliage studded with delicate lavender-violet blossoms",
        "variant_cfg": {
            "petal_tex_a": "petal_blossom_violet.png",
            "num_flowers": 36,
            "flower_mode": "all_a",
            "scale_xyz": (1.14, 1.14, 0.82),
            "mat_hsv": {
                "foliage": (0.56, 0.68, 0.88),
                "petal": (0.51, 1.18, 1.08),
            },
        },
    },
    {
        "slug": "pg_030_arch05_alyssum_white_cushion",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "alyssum_white_cushion",
        "seed": 504,
        "species_desc": "a rounded sweet alyssum groundcover pillow covered in snowy ivory-white tiny flowers over deep green tufts",
        "variant_cfg": {
            "petal_tex_a": "petal_blossom_pink.png",
            "num_flowers": 42,
            "flower_mode": "all_a",
            "scale_xyz": (0.96, 0.96, 1.12),
            "mat_hsv": {
                "foliage": (0.53, 1.08, 0.82),
                "petal": (0.50, 0.08, 1.28),
            },
        },
    },
    {
        "slug": "pg_031_arch05_moss_jade_pure",
        "archetype": "arch05_carpet_cushion",
        "variant_name": "moss_jade_pure",
        "seed": 505,
        "species_desc": "a pure velvety jade-emerald forest moss pillow with undulating multi-lobed cushions and no flowers",
        "variant_cfg": {
            "num_flowers": 0,
            "scale_xyz": (1.04, 1.04, 1.06),
            "mat_hsv": {
                "foliage": (0.54, 1.14, 0.92),
            },
        },
    },
    # =========================================================================
    # Archetype 6: Ribbed Cacti (5 variants)
    # =========================================================================
    {
        "slug": "pg_032_arch06_golden_barrel_classic",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "golden_barrel_classic",
        "seed": 601,
        "species_desc": "a classic round 22-ribbed golden barrel cactus with golden spines, fluffy ochre wool apex, and a ring of golden crown flowers",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 22,
            "num_flowers": 9,
            "scale_xyz": (1.0, 1.0, 1.0),
        },
    },
    {
        "slug": "pg_033_arch06_columnar_ribbed_tall",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "columnar_ribbed_tall",
        "seed": 602,
        "species_desc": "a tall upright 14-ribbed columnar desert torch cactus with sage-green fluted ribs, golden spines, and apical pale gold flowers",
        "variant_cfg": {
            "petal_tex": "petal_blossom_gold.png",
            "num_ribs": 14,
            "num_flowers": 6,
            "scale_xyz": (0.62, 0.62, 1.68),
            "mat_hsv": {
                "body": (0.58, 0.72, 0.95),
                "petal": (0.50, 0.52, 1.15),
                "wool": (0.50, 0.55, 1.05),
            },
        },
    },
    {
        "slug": "pg_034_arch06_crimson_crown_barrel",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "crimson_crown_barrel",
        "seed": 603,
        "species_desc": "a broad squat 20-ribbed olive-green barrel cactus topped with a ring of vivid crimson-scarlet crown flowers",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_ribs": 20,
            "num_flowers": 10,
            "scale_xyz": (1.08, 1.08, 0.90),
            "mat_hsv": {
                "body": (0.48, 0.92, 0.85),
                "petal": (0.55, 1.90, 0.66),
            },
        },
    },
    {
        "slug": "pg_035_arch06_sage_silver_cactus",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "sage_silver_cactus",
        "seed": 604,
        "species_desc": "a glaucous dusty sage-silver 18-ribbed barrel cactus covered in frosted silvery-white radial spines and pale cream wool",
        "variant_cfg": {
            "num_ribs": 18,
            "num_flowers": 0,
            "scale_xyz": (0.94, 0.94, 1.14),
            "mat_hsv": {
                "body": (0.62, 0.42, 1.25),
                "spine": (0.50, 0.14, 1.30),
                "wool": (0.50, 0.18, 1.18),
            },
        },
    },
    {
        "slug": "pg_036_arch06_deep_emerald_pink_crown",
        "archetype": "arch06_ribbed_cactus",
        "variant_name": "deep_emerald_pink_crown",
        "seed": 605,
        "species_desc": "a deep emerald-pine 24-ribbed barrel cactus crowned with vibrant rose-magenta blossoms and golden needles",
        "variant_cfg": {
            "petal_tex": "petal_blossom_pink.png",
            "num_ribs": 24,
            "num_flowers": 11,
            "scale_xyz": (1.04, 1.04, 0.96),
            "mat_hsv": {
                "body": (0.56, 1.18, 0.62),
                "petal": (0.48, 1.55, 0.96),
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Caption, Paths, Resume & Config Helpers (Pure Python - No bpy needed)
# ---------------------------------------------------------------------------
def build_caption(species_desc: str) -> str:
    return (
        f"3d_npr_render, a botanical illustration of {species_desc} on a solid pure white studio background, "
        f"psygarden_orbit360cw smooth steady clockwise 360 degree turntable rotation, "
        f"constant scale, fixed camera angle, pure white background"
    )


def variant_paths(out_dir: Path, slug: str) -> Dict[str, Path]:
    return {
        "mp4": out_dir / "videos" / f"{slug}.mp4",
        "txt": out_dir / "videos" / f"{slug}.txt",
        "frame0": out_dir / "frames0" / f"{slug}_frame0.png",
        "frame90": out_dir / "frames90" / f"{slug}_frame90.png",
        "meta": out_dir / "meta" / f"{slug}_meta.json",
    }


def is_variant_complete(out_dir: Path, slug: str) -> bool:
    p = variant_paths(out_dir, slug)
    if not (p["mp4"].exists() and p["mp4"].stat().st_size >= 10_000):
        return False
    if not (p["txt"].exists() and p["txt"].stat().st_size >= 40):
        return False
    if not (p["frame0"].exists() and p["frame0"].stat().st_size >= 1_000):
        return False
    if not (p["frame90"].exists() and p["frame90"].stat().st_size >= 1_000):
        return False
    if not p["meta"].exists():
        return False
    try:
        meta = json.loads(p["meta"].read_text())
        return bool(meta.get("slug") == slug and "w90_over_w0" in meta)
    except Exception:
        return False


def validate_catalog(tex_dir: Path) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    if len(PHASE1B_CATALOG) != 36:
        errors.append(f"Expected 36 catalog items, got {len(PHASE1B_CATALOG)}")

    seen_slugs = set()
    seen_seeds = set()
    arch_counts: Dict[str, int] = {a: 0 for a in ALL_ARCHETYPES}

    for idx, spec in enumerate(PHASE1B_CATALOG, start=1):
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

        if not spec.get("species_desc", "").strip():
            errors.append(f"Missing species_desc on {slug}")

        for tex_key in ("leaf_tex", "back_tex", "petal_tex", "petal_tex_a", "petal_tex_b", "bark_tex"):
            tval = cfg.get(tex_key)
            if tval is not None:
                tp = tex_dir / tval
                if not tp.exists():
                    errors.append(f"Missing texture {tp} referenced by {slug}.{tex_key}")

        sc = cfg.get("scale_xyz", (1.0, 1.0, 1.0))
        if len(sc) != 3 or any(float(v) <= 0.0 for v in sc):
            errors.append(f"Invalid scale_xyz {sc} on {slug}")

        for mat_k, hsv in cfg.get("mat_hsv", {}).items():
            if len(hsv) != 3:
                errors.append(f"Invalid mat_hsv[{mat_k}]={hsv} on {slug}")

    expected_counts = {
        "arch01_canopy_tree": 8,
        "arch02_mound_bush": 7,
        "arch03_slender_flower": 6,
        "arch04_rosette_foliage": 5,
        "arch05_carpet_cushion": 5,
        "arch06_ribbed_cactus": 5,
    }
    if arch_counts != expected_counts:
        errors.append(f"Archetype count mismatch: got {arch_counts}, expected {expected_counts}")

    for s in SMOKE_TEST_SLUGS:
        if s not in seen_slugs:
            errors.append(f"Smoke test slug {s} missing from PHASE1B_CATALOG")

    return len(errors) == 0, errors


def write_dataset_config_toml(out_dir: Path, size: int = 512, frames: int = 81, fps: int = 16) -> Path:
    videos_abs = str((out_dir / "videos").resolve())
    cache_abs = str((out_dir / "cache").resolve())
    toml_text = (
        "# Psy Garden Phase 1B — 36-Variant Botanical Turntable Dataset Config for musubi-tuner (Wan 2.1 LoRA)\n"
        "# Note: When training on Colab/cloud, update video_directory and cache_directory to your cloud dataset path.\n\n"
        "[general]\n"
        f"resolution = [{int(size)}, {int(size)}]\n"
        'caption_extension = ".txt"\n'
        "batch_size = 1\n"
        "enable_bucket = false\n"
        "bucket_no_upscale = false\n\n"
        "[[datasets]]\n"
        f'video_directory = "{videos_abs}"\n'
        f'cache_directory = "{cache_abs}"\n'
        f"target_frames = [{int(frames)}]\n"
        'frame_extraction = "head"\n'
        f"source_fps = {float(fps):.1f}\n"
        "num_repeats = 1\n"
    )
    toml_path = out_dir / "dataset_config.toml"
    toml_path.parent.mkdir(parents=True, exist_ok=True)
    toml_path.write_text(toml_text)
    return toml_path


def write_dataset_manifest(out_dir: Path, blender_version: str = "unknown") -> Tuple[Path, Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    missing: List[str] = []

    for spec in PHASE1B_CATALOG:
        slug = spec["slug"]
        p = variant_paths(out_dir, slug)
        if not is_variant_complete(out_dir, slug):
            missing.append(slug)
            continue
        meta = json.loads(p["meta"].read_text())
        entries.append(
            {
                "slug": slug,
                "archetype": spec["archetype"],
                "variant_name": spec["variant_name"],
                "seed": spec["seed"],
                "caption": build_caption(spec["species_desc"]),
                "video_rel": f"videos/{slug}.mp4",
                "caption_rel": f"videos/{slug}.txt",
                "frame0_rel": f"frames0/{slug}_frame0.png",
                "frame90_rel": f"frames90/{slug}_frame90.png",
                "meta_rel": f"meta/{slug}_meta.json",
                "w0_px": meta.get("w0_px"),
                "w90_px": meta.get("w90_px"),
                "w90_over_w0": meta.get("w90_over_w0"),
                "frame0_vs_frame80_mae": meta.get("frame0_vs_frame80_mae"),
                "front_dx_sign": meta.get("front_dx_sign"),
                "clipped_frames": meta.get("clipped_frames"),
                "pure_white_bg_ok": meta.get("pure_white_bg_ok"),
                "floating_islands_max": meta.get("floating_islands_max"),
                "render_sec": meta.get("render_sec"),
                "sec_per_frame": meta.get("sec_per_frame"),
                "ink_mode": meta.get("ink_mode"),
            }
        )

    def _safe_mean(key: str) -> Optional[float]:
        vals = [float(e[key]) for e in entries if e.get(key) is not None]
        return round(float(np.mean(vals)), 4) if vals else None

    def _safe_max(key: str) -> Optional[float]:
        vals = [float(e[key]) for e in entries if e.get(key) is not None]
        return round(float(np.max(vals)), 4) if vals else None

    summary = {
        "total_catalog_variants": len(PHASE1B_CATALOG),
        "completed_variants": len(entries),
        "missing_variants": missing,
        "blender_version": blender_version,
        "mean_w90_over_w0": _safe_mean("w90_over_w0"),
        "max_frame0_vs_frame80_mae": _safe_max("frame0_vs_frame80_mae"),
        "mean_sec_per_frame": _safe_mean("sec_per_frame"),
        "total_render_sec": round(sum(float(e.get("render_sec") or 0.0) for e in entries), 2),
        "total_clipped_frames": int(sum(int(e.get("clipped_frames") or 0) for e in entries)),
        "all_cw_verified": bool(entries) and all(e.get("front_dx_sign") == -1 for e in entries),
        "all_pure_white_ok": bool(entries) and all(bool(e.get("pure_white_bg_ok")) for e in entries),
        "variants": entries,
    }
    manifest_path = out_dir / "dataset_manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(summary, indent=2))
    return manifest_path, summary


# ---------------------------------------------------------------------------
# Visual Review Sheets (Smoke-Test 3-Row Preview & 6x6 36-Plant Overview Wall)
# ---------------------------------------------------------------------------
def _load_font(size: int):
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


def build_smoke_preview(
    records: List[Tuple[str, Dict[str, Any], np.ndarray, np.ndarray]],
    out_paths: Sequence[Path],
) -> None:
    """Build crisp 3-row smoke-test preview: F00 (0 deg) | F20 (90 deg) with GPU ink speed & metrics."""
    if not records:
        return
    cell = 420
    pad = 14
    top_h = 56
    hdr_h = 34
    cols = 2
    rows = len(records)

    W = pad + cols * (cell + pad)
    H = top_h + rows * (hdr_h + cell + pad) + pad
    canvas = Image.new("RGB", (W, H), (244, 245, 248))
    draw = ImageDraw.Draw(canvas)
    f_title = _load_font(20)
    f_hdr = _load_font(14)
    f_badge = _load_font(13)

    warm_spfs = [float(m.get("frame20_sec", 0.0)) for _, m, _, _ in records]
    avg_warm = float(np.mean(warm_spfs)) if warm_spfs else 0.0
    est_36_min = (36.0 * 81.0 * avg_warm) / 60.0
    ink_mode = records[0][1].get("ink_mode", "gpu_inverted_hull")
    samples = records[0][1].get("samples", 8)

    draw.text(
        (pad, 14),
        f"Phase 1B Smoke Test ({ink_mode}, {samples} spp)  |  warm avg={avg_warm:.2f}s/f  ->  est 36x81F ~ {est_36_min:.1f} min",
        fill=(26, 22, 18),
        font=f_title,
    )

    for r_idx, (slug, meta, img0, img20) in enumerate(records):
        y0 = top_h + r_idx * (hdr_h + cell + pad)
        draw.rectangle([pad, y0, W - pad, y0 + hdr_h - 4], fill=(230, 235, 243))
        hdr_txt = (
            f"{slug}  |  F0={meta.get('frame0_sec', 0):.2f}s  F20={meta.get('frame20_sec', 0):.2f}s  "
            f"(81F~{meta.get('est_81f_warm_sec', 0):.0f}s)  |  w90/w0={meta.get('w90_over_w0', 0):.3f}  "
            f"|  ink={meta.get('ink_thickness', 0):.4f}m  |  clip={meta.get('clipped_frames', 0)}"
        )
        draw.text((pad + 8, y0 + 7), hdr_txt, fill=(28, 24, 20), font=f_hdr)

        y_img = y0 + hdr_h
        for c_idx, (flabel, arr) in enumerate((("F00 (0.0 deg)", img0), ("F20 (90.0 deg)", img20))):
            x_img = pad + c_idx * (cell + pad)
            im = Image.fromarray(arr, mode="RGB").resize((cell, cell), Image.Resampling.LANCZOS)
            canvas.paste(im, (x_img, y_img))
            draw.rectangle([x_img, y_img, x_img + cell - 1, y_img + cell - 1], outline=(198, 204, 214), width=1)
            draw.rectangle([x_img + 5, y_img + 5, x_img + 118, y_img + 25], fill=(248, 249, 252))
            draw.text((x_img + 10, y_img + 7), flabel, fill=(40, 36, 32), font=f_badge)

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(p, quality=93)
        print(f"  [preview] Smoke preview saved -> {p}", flush=True)


def build_overview_wall(out_dir: Path, out_paths: Sequence[Path]) -> None:
    """Build crisp 6x6 36-Plant Overview Wall: each card shows 0-deg | 90-deg mini-pair + w90/w0 badge."""
    cols, rows = 6, 6
    mini = 180
    div_w = 2
    card_w = mini * 2 + div_w
    accent_h = 4
    bar_h = 26
    card_h = accent_h + bar_h + mini
    pad = 10
    top_h = 58

    W = pad + cols * (card_w + pad)
    H = top_h + rows * (card_h + pad) + pad
    canvas = Image.new("RGB", (W, H), (242, 244, 248))
    draw = ImageDraw.Draw(canvas)
    f_title = _load_font(22)
    f_sub = _load_font(13)
    f_card = _load_font(12)
    f_tag = _load_font(11)

    completed = 0
    w_ratios: List[float] = []
    for spec in PHASE1B_CATALOG:
        p = variant_paths(out_dir, spec["slug"])
        if p["meta"].exists():
            try:
                m = json.loads(p["meta"].read_text())
                if "w90_over_w0" in m:
                    completed += 1
                    w_ratios.append(float(m["w90_over_w0"]))
            except Exception:
                pass

    mean_r = float(np.mean(w_ratios)) if w_ratios else 0.0
    draw.text(
        (pad, 10),
        f"Psy Garden Phase 1B — 36-Plant Synthetic Turntable Dataset Overview ({completed}/36 Rendered, 0 deg | 90 deg)",
        fill=(24, 22, 20),
        font=f_title,
    )
    draw.text(
        (pad, 36),
        f"6 Archetypes (8 Trees, 7 Bushes, 6 Slender Flowers, 5 Rosettes, 5 Cushions, 5 Cacti)  |  Mean w90/w0 = {mean_r:.3f}  |  Pure #FFFFFF, 81F CW 16fps",
        fill=(78, 82, 92),
        font=f_sub,
    )

    for idx, spec in enumerate(PHASE1B_CATALOG):
        r, c = divmod(idx, cols)
        x0 = pad + c * (card_w + pad)
        y0 = top_h + r * (card_h + pad)
        slug = spec["slug"]
        arch = spec["archetype"]
        accent = ARCHETYPE_ACCENT_RGB.get(arch, (100, 110, 125))
        p = variant_paths(out_dir, slug)

        # Card background & archetype color accent strip
        draw.rectangle([x0, y0, x0 + card_w - 1, y0 + card_h - 1], fill=(255, 255, 255), outline=(204, 209, 218), width=1)
        draw.rectangle([x0, y0, x0 + card_w - 1, y0 + accent_h - 1], fill=accent)
        draw.rectangle([x0 + 1, y0 + accent_h, x0 + card_w - 2, y0 + accent_h + bar_h - 1], fill=(246, 248, 252))

        title_lbl = f"#{idx + 1:02d} {spec['variant_name']}"
        draw.text((x0 + 6, y0 + accent_h + 6), title_lbl, fill=(28, 26, 24), font=f_card)

        meta: Optional[Dict[str, Any]] = None
        if p["meta"].exists():
            try:
                meta = json.loads(p["meta"].read_text())
            except Exception:
                meta = None

        if meta and "w90_over_w0" in meta:
            ratio = float(meta["w90_over_w0"])
            badge_txt = f"w90/w0={ratio:.2f}"
            badge_col = (24, 118, 56) if 0.72 <= ratio <= 1.28 else (186, 98, 24)
            draw.text((x0 + card_w - 86, y0 + accent_h + 6), badge_txt, fill=badge_col, font=f_card)
        else:
            draw.text((x0 + card_w - 64, y0 + accent_h + 6), "PENDING", fill=(150, 154, 162), font=f_card)

        y_img = y0 + accent_h + bar_h
        if p["frame0"].exists() and p["frame90"].exists():
            im0 = Image.open(p["frame0"]).convert("RGB").resize((mini, mini), Image.Resampling.LANCZOS)
            im90 = Image.open(p["frame90"]).convert("RGB").resize((mini, mini), Image.Resampling.LANCZOS)
            canvas.paste(im0, (x0, y_img))
            canvas.paste(im90, (x0 + mini + div_w, y_img))
            draw.rectangle([x0 + mini, y_img, x0 + mini + div_w - 1, y_img + mini - 1], fill=(224, 228, 234))

            # Subtle angle corner tags
            draw.rectangle([x0 + 3, y_img + 3, x0 + 26, y_img + 18], fill=(248, 249, 252))
            draw.text((x0 + 6, y_img + 4), "0d", fill=(65, 68, 76), font=f_tag)
            x90 = x0 + mini + div_w
            draw.rectangle([x90 + 3, y_img + 3, x90 + 32, y_img + 18], fill=(248, 249, 252))
            draw.text((x90 + 6, y_img + 4), "90d", fill=(65, 68, 76), font=f_tag)
        else:
            draw.rectangle([x0 + 1, y_img, x0 + card_w - 2, y_img + mini - 1], fill=(238, 240, 244))
            draw.text((x0 + card_w // 2 - 42, y_img + mini // 2 - 8), "not rendered", fill=(140, 144, 152), font=f_card)

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(p, quality=92)
        print(f"  [wall] 36-Plant Overview Wall saved -> {p}", flush=True)


# ---------------------------------------------------------------------------
# Main Batch Orchestrator (Lazy-imports bpy pipeline only when rendering)
# ---------------------------------------------------------------------------
def select_variants(
    smoke_test: bool,
    start: int,
    limit: Optional[int],
    slugs: Optional[List[str]],
) -> List[Dict[str, Any]]:
    if smoke_test:
        by_slug = {s["slug"]: s for s in PHASE1B_CATALOG}
        return [by_slug[s] for s in SMOKE_TEST_SLUGS]
    if slugs:
        wanted: List[str] = []
        for item in slugs:
            for part in item.split(","):
                k = part.strip()
                if k:
                    wanted.append(k)
        by_slug = {s["slug"]: s for s in PHASE1B_CATALOG}
        unknown = [k for k in wanted if k not in by_slug]
        if unknown:
            raise ValueError(f"Unknown slug(s): {unknown}")
        return [by_slug[k] for k in wanted]

    sliced = PHASE1B_CATALOG[max(0, start) :]
    if limit is not None:
        sliced = sliced[: max(0, limit)]
    return sliced


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 1B 36-Variant Diverse Synthetic Botanical Dataset Builder")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--tex-dir", type=Path, default=DEFAULT_TEX_DIR)
    parser.add_argument("--frames", type=int, default=81)
    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--samples", type=int, default=8)
    parser.add_argument(
        "--fast-gpu-ink",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Use pure Metal-GPU inverted-hull ink outlines instead of slow CPU Freestyle (default: True)",
    )
    parser.add_argument("--no-denoise", action="store_true", help="Disable Cycles OpenImageDenoise")
    parser.add_argument("--cpu", action="store_true", help="Force Cycles CPU instead of Metal GPU")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Render only 2 frames (F00 & F20) of 3 diverse variants + save phase1b_smoke_preview.jpg",
    )
    parser.add_argument(
        "--resume",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Skip variants whose .mp4, .txt, _frame0.png, _frame90.png, and _meta.json already exist (default: True)",
    )
    parser.add_argument("--start", type=int, default=0, help="Start catalog index (0-based)")
    parser.add_argument("--limit", type=int, default=None, help="Maximum number of variants to render")
    parser.add_argument("--slugs", nargs="*", default=None, help="Explicit subset of variant slugs (space or comma separated)")
    parser.add_argument("--validate-catalog", action="store_true", help="Validate 36-variant catalog & textures without importing bpy")
    parser.add_argument("--rebuild-summary-only", action="store_true", help="Regenerate manifest, dataset_config.toml, and overview wall without rendering")
    args = parser.parse_args()

    ok, errors = validate_catalog(args.tex_dir)
    if not ok:
        raise RuntimeError("Catalog validation failed:\n  - " + "\n  - ".join(errors))

    if args.validate_catalog:
        print(f"[OK] Validated {len(PHASE1B_CATALOG)} variants across 6 archetypes; all textures present in {args.tex_dir}.")
        return

    if args.rebuild_summary_only:
        toml_p = write_dataset_config_toml(args.out_dir, size=args.size, frames=args.frames)
        man_p, summary = write_dataset_manifest(args.out_dir)
        build_overview_wall(args.out_dir, [OVERVIEW_WALL_PATH, args.out_dir / "phase1b_36plants_wall.jpg"])
        print(f"[OK] Rebuilt summary: {summary['completed_variants']}/36 complete -> {man_p}, {toml_p}")
        return

    # Lazy import Blender rendering pipeline ONLY when actually rendering
    import bpy
    import phase1_procedural_plants as p1

    targets = select_variants(
        smoke_test=args.smoke_test,
        start=args.start,
        limit=args.limit,
        slugs=args.slugs,
    )

    print(
        f"=== Phase 1B 36-Variant Botanical Turntable Dataset (Blender {bpy.app.version_string}) ===\n"
        f"Mode={'SMOKE-TEST (3x2F)' if args.smoke_test else f'BATCH ({len(targets)} variants)'}  |  "
        f"Frames={args.frames}, Size={args.size}x{args.size}, Samples={args.samples}, "
        f"FastGPUInk={args.fast_gpu_ink}, Denoise={not args.no_denoise}, Resume={args.resume}\n"
        f"OutDir={args.out_dir}",
        flush=True,
    )

    t_all0 = time.perf_counter()

    if args.smoke_test:
        smoke_dir = args.out_dir / "smoke_test"
        smoke_dir.mkdir(parents=True, exist_ok=True)
        smoke_records: List[Tuple[str, Dict[str, Any], np.ndarray, np.ndarray]] = []
        for idx, spec in enumerate(targets, start=1):
            slug = spec["slug"]
            arch = spec["archetype"]
            arch_idx = ALL_ARCHETYPES.index(arch)
            print(f"\n[SMOKE {idx}/{len(targets)}] {slug} ({arch}, seed={spec['seed']})", flush=True)
            meta, key_imgs, _ = p1.render_archetype(
                archetype=arch,
                arch_idx=arch_idx,
                seed=int(spec["seed"]),
                frames=args.frames,
                size=args.size,
                samples=args.samples,
                tex_dir=args.tex_dir,
                out_dir=smoke_dir,
                use_denoising=not args.no_denoise,
                force_cpu=args.cpu,
                benchmark_only=True,
                fast_gpu_ink=args.fast_gpu_ink,
                variant_cfg=spec.get("variant_cfg"),
                output_slug=slug,
                frame0_path=smoke_dir / f"{slug}_frame0.png",
                frame90_path=smoke_dir / f"{slug}_frame20.png",
            )
            if len(key_imgs) >= 2:
                smoke_records.append((slug, meta, key_imgs[0], key_imgs[-1]))

        build_smoke_preview(smoke_records, [SMOKE_PREVIEW_PATH, smoke_dir / "phase1b_smoke_preview.jpg"])
        wall_sec = time.perf_counter() - t_all0
        warm_spfs = [float(m.get("frame20_sec", 0.0)) for _, m, _, _ in smoke_records]
        avg_warm = float(np.mean(warm_spfs)) if warm_spfs else 0.0
        est_36_min = (36.0 * args.frames * avg_warm) / 60.0
        print(
            f"\n=== SMOKE TEST COMPLETE in {wall_sec:.1f}s ===\n"
            f"Warm avg: {avg_warm:.2f}s/f  |  Projected 36 x {args.frames}F ({36 * args.frames} frames): ~{est_36_min:.1f} min\n"
            f"Preview: {SMOKE_PREVIEW_PATH}",
            flush=True,
        )
        return

    # Full resumable batch render
    rendered_now = 0
    skipped_now = 0
    for idx, spec in enumerate(targets, start=1):
        slug = spec["slug"]
        arch = spec["archetype"]
        arch_idx = ALL_ARCHETYPES.index(arch)
        paths = variant_paths(args.out_dir, slug)

        if args.resume and is_variant_complete(args.out_dir, slug):
            skipped_now += 1
            print(f"[{idx:02d}/{len(targets):02d}] [SKIP] {slug} (already complete)", flush=True)
            continue

        print(
            f"\n[{idx:02d}/{len(targets):02d}] Rendering {slug} ({arch}, seed={spec['seed']}) ...",
            flush=True,
        )
        meta, _, _ = p1.render_archetype(
            archetype=arch,
            arch_idx=arch_idx,
            seed=int(spec["seed"]),
            frames=args.frames,
            size=args.size,
            samples=args.samples,
            tex_dir=args.tex_dir,
            out_dir=args.out_dir,
            use_denoising=not args.no_denoise,
            force_cpu=args.cpu,
            benchmark_only=False,
            fast_gpu_ink=args.fast_gpu_ink,
            variant_cfg=spec.get("variant_cfg"),
            output_slug=slug,
            mp4_path=paths["mp4"],
            frame0_path=paths["frame0"],
            frame90_path=paths["frame90"],
            meta_path=paths["meta"],
        )

        # Write caption .txt and enrich meta JSON with Phase 1B species/caption metadata
        caption = build_caption(spec["species_desc"])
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
        remaining = len(targets) - idx
        if rendered_now > 0 and remaining > 0:
            eta_min = (elapsed / rendered_now) * remaining / 60.0
            print(f"  [PROGRESS] done={idx}/{len(targets)} (rendered={rendered_now}, skipped={skipped_now})  ETA~{eta_min:.1f} min", flush=True)

    # Always write manifest, musubi-tuner config, and 36-plant overview wall
    toml_path = write_dataset_config_toml(args.out_dir, size=args.size, frames=args.frames)
    manifest_path, summary = write_dataset_manifest(args.out_dir, blender_version=bpy.app.version_string)
    build_overview_wall(args.out_dir, [OVERVIEW_WALL_PATH, args.out_dir / "phase1b_36plants_wall.jpg"])

    total_wall = time.perf_counter() - t_all0
    print(
        f"\n=== PHASE 1B BATCH FINISHED in {total_wall / 60.0:.1f} min ({total_wall:.1f}s) ===\n"
        f"Completed: {summary['completed_variants']}/36 (rendered_now={rendered_now}, skipped={skipped_now})\n"
        f"Mean w90/w0: {summary['mean_w90_over_w0']}  |  Max F0-F80 MAE: {summary['max_frame0_vs_frame80_mae']}  |  "
        f"All CW: {summary['all_cw_verified']}  |  All #FFFFFF: {summary['all_pure_white_ok']}  |  "
        f"Clipped frames: {summary['total_clipped_frames']}\n"
        f"Mean speed: {summary['mean_sec_per_frame']}s/f  |  Manifest: {manifest_path}\n"
        f"Musubi config: {toml_path}\n"
        f"Overview wall: {OVERVIEW_WALL_PATH}",
        flush=True,
    )


if __name__ == "__main__":
    main()
