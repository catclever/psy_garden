import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import plant_video36_pipeline as pvp  # noqa: E402
import surface_material_pipeline as smp  # noqa: E402


def _make_synthetic_botanical_cell(
    size: int = 440,
    with_blossom: bool = True,
    with_ink_line: bool = True,
    shift_x: int = 0,
) -> np.ndarray:
    """Create a synthetic 440x440 RGBA botanical frame with bark, leaf, blossom, and dark ink outline."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = size // 2 + shift_x

    # Woody trunk at bottom
    draw.rectangle([cx - 14, int(size * 0.62), cx + 14, int(size * 0.94)], fill=(92, 62, 42, 255))

    # Bright interior watercolor leaves (or golden autumn canopy when without blossom)
    leaf_color = (80, 175, 85, 255) if with_blossom else (238, 196, 54, 255)
    draw.ellipse([cx - 110, int(size * 0.25), cx + 110, int(size * 0.68)], fill=leaf_color)

    if with_blossom:
        # Scarlet blossom at top
        draw.ellipse([cx - 55, int(size * 0.12), cx + 55, int(size * 0.36)], fill=(225, 55, 65, 255))
        # Yellow stamen center
        draw.ellipse([cx - 14, int(size * 0.20), cx + 14, int(size * 0.28)], fill=(248, 224, 65, 255))

    if with_ink_line:
        # Thin 2px dark watercolor ink outline across the leaf/canopy
        draw.line([(cx - 80, int(size * 0.45)), (cx + 80, int(size * 0.45))], fill=(18, 15, 14, 255), width=2)
        draw.line([(cx - 14, int(size * 0.64)), (cx - 14, int(size * 0.92))], fill=(15, 12, 10, 255), width=2)

    return np.array(img, dtype=np.uint8)


def _make_synthetic_atlas(cell_w: int = 440, hframes: int = 6, vframes: int = 6, with_blossom: bool = True) -> np.ndarray:
    atlas = np.zeros((vframes * cell_w, hframes * cell_w, 4), dtype=np.uint8)
    for idx in range(hframes * vframes):
        r, c = idx // hframes, idx % hframes
        dx = int(round(12 * np.sin(2.0 * np.pi * idx / (hframes * vframes))))
        cell = _make_synthetic_botanical_cell(size=cell_w, with_blossom=with_blossom, shift_x=dx)
        atlas[r * cell_w : (r + 1) * cell_w, c * cell_w : (c + 1) * cell_w] = cell
    return atlas


class TestSurfaceMaterialPipeline070(unittest.TestCase):
    def test_canonical_dictionaries(self) -> None:
        expected_mats = {
            "EMPTY": 0,
            "WOOD_BARK": 1,
            "TENDER_STEM": 2,
            "FOLIAGE_LEAF": 3,
            "PETAL_VELVET": 4,
            "FRUIT_WAX": 5,
            "SPORE_BIOLUM": 6,
            "HUMAN_SKIN": 16,
            "HAIR_STRAND": 17,
            "EYE_IRIS": 18,
            "EYE_SCLERA": 19,
            "FABRIC_COTTON": 48,
            "FABRIC_SILK": 49,
            "FABRIC_SHEER": 50,
            "LEATHER": 51,
            "METAL_GOLD_SILVER": 52,
            "JADE_GEM": 53,
            "STONE": 96,
            "MOSS": 97,
            "PAPER_LANTERN": 98,
            "CERAMIC": 99,
        }
        for k, v in expected_mats.items():
            self.assertEqual(smp.MATERIAL_ID[k], v)

        expected_slots = {
            "LOCKED": 0,
            "PRIMARY_FOLIAGE": 1,
            "PRIMARY_BLOSSOM": 2,
            "SECONDARY_ACCENT": 3,
            "OUTFIT_MAIN": 4,
            "OUTFIT_SUB": 5,
            "OUTFIT_TRIM": 6,
            "ACCESSORY_METAL_GEM": 7,
        }
        for k, v in expected_slots.items():
            self.assertEqual(smp.COLOR_SLOT[k], v)

    def test_lossless_rg_roundtrip_and_half_res_1320_sizing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plant_dir = root / "plant_9001_video36"
            plant_dir.mkdir(parents=True)
            atlas = _make_synthetic_atlas(cell_w=440, hframes=6, vframes=6, with_blossom=True)
            Image.fromarray(atlas, mode="RGBA").save(plant_dir / "atlas_36.webp", format="WEBP", quality=90)
            (plant_dir / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "plant_9001",
                        "label_ascii": "Larkspur",
                        "display_name": "红翠雀花",
                        "plant_type": "flower",
                        "atlas_file": "atlas_36.webp",
                        "hframes": 6,
                        "vframes": 6,
                        "frame_count": 36,
                        "cell_w": 440,
                        "cell_h": 440,
                        "front_0deg_frame": 0,
                        "published": True,
                    }
                ),
                encoding="utf-8",
            )
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps({"plants": []}), encoding="utf-8")

            res = smp.process_plant_surface_map(
                plant_dir=plant_dir,
                backend="heuristic",
                manifest_path=manifest_path,
            )
            self.assertEqual(res["surface_atlas_size"], [1320, 1320])
            self.assertEqual(res["surface_cell_w"], 220)
            self.assertEqual(res["surface_cell_h"], 220)
            self.assertTrue((plant_dir / "surface_preview_sheet.jpg").is_file())

            surf_path = plant_dir / "atlas_36_surf.webp"
            self.assertTrue(surf_path.is_file())
            loaded = np.array(Image.open(surf_path), dtype=np.uint8)
            self.assertEqual(loaded.shape, (1320, 1320, 4))

            # Verify zero interpolated/corrupted IDs in R and G
            valid_mats = set(smp.MATERIAL_ID.values())
            valid_slots = set(smp.COLOR_SLOT.values())
            self.assertTrue(set(np.unique(loaded[:, :, 0]).tolist()).issubset(valid_mats))
            self.assertTrue(set(np.unique(loaded[:, :, 1]).tolist()).issubset(valid_slots))

            # Verify exact=True preserves R/G/B where A (Soul_Glow) == 0 (e.g., stem/bark and non-glowing leaves)
            zero_a = loaded[:, :, 3] == 0
            stem_mats = (loaded[:, :, 0] == smp.MATERIAL_ID["WOOD_BARK"]) | (
                loaded[:, :, 0] == smp.MATERIAL_ID["TENDER_STEM"]
            )
            self.assertTrue(np.any(zero_a & stem_mats))
            self.assertTrue(
                np.any(
                    zero_a
                    & (loaded[:, :, 0] == smp.MATERIAL_ID["FOLIAGE_LEAF"])
                    & (loaded[:, :, 1] == smp.COLOR_SLOT["PRIMARY_FOLIAGE"])
                )
            )

            # Verify lossless exact 0-bit-error round-trip
            buf = io.BytesIO()
            Image.fromarray(loaded, mode="RGBA").save(
                buf, format="WEBP", lossless=True, exact=True, method=6
            )
            buf.seek(0)
            reloaded = np.array(Image.open(buf), dtype=np.uint8)
            self.assertTrue(np.array_equal(loaded, reloaded))

            meta = json.loads((plant_dir / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["surface_atlas_file"], "atlas_36_surf.webp")
            self.assertEqual(meta["surface_cell_w"], 220)
            self.assertEqual(meta["surface_cell_h"], 220)
            self.assertEqual(meta["surface_version"], 1)
            self.assertEqual(meta["surface_backend"], "heuristic")
            self.assertGreater(meta["surface_webp_bytes"], 0)

    def test_per_cell_2px_dilation_zero_cross_cell_bleed(self) -> None:
        # Cell 0 has material right on its right edge (x = 439); Cell 1 is completely empty
        mat_0 = np.zeros((440, 440), dtype=np.uint8)
        slot_0 = np.zeros((440, 440), dtype=np.uint8)
        b_0 = np.zeros((440, 440), dtype=np.uint8)
        a_0 = np.zeros((440, 440), dtype=np.uint8)

        mat_0[200:220, 434:440] = smp.MATERIAL_ID["FOLIAGE_LEAF"]
        slot_0[200:220, 434:440] = smp.COLOR_SLOT["PRIMARY_FOLIAGE"]
        b_0[200:220, 434:440] = 200
        a_0[200:220, 434:440] = 50

        mat_1 = np.zeros((440, 440), dtype=np.uint8)
        slot_1 = np.zeros((440, 440), dtype=np.uint8)
        b_1 = np.zeros((440, 440), dtype=np.uint8)
        a_1 = np.zeros((440, 440), dtype=np.uint8)

        cell_0_half = smp.downscale_and_dilate_cell(mat_0, slot_0, b_0, a_0, 220, 220, dilation_px=2)
        cell_1_half = smp.downscale_and_dilate_cell(mat_1, slot_1, b_1, a_1, 220, 220, dilation_px=2)

        # Verify cell 0 dilated 2px upward/downward/leftward inside cell 0
        self.assertEqual(int(cell_0_half[98, 219, 0]), smp.MATERIAL_ID["FOLIAGE_LEAF"])
        self.assertEqual(int(cell_0_half[97, 219, 0]), 0)
        self.assertEqual(int(cell_0_half[105, 215, 0]), smp.MATERIAL_ID["FOLIAGE_LEAF"])
        self.assertEqual(int(cell_0_half[105, 214, 0]), 0)

        # Pack into 2x1 atlas and verify ZERO cross-cell bleed into cell 1
        atlas_half = smp.pack_surface_atlas([cell_0_half, cell_1_half], hframes=2, vframes=1)
        self.assertEqual(atlas_half.shape, (220, 440, 4))
        self.assertEqual(int(atlas_half[:, 220:, 0].max()), 0)
        self.assertEqual(int(atlas_half[:, 220:, 1].max()), 0)
        self.assertEqual(int(atlas_half[:, 220:, 2].max()), 0)
        self.assertEqual(int(atlas_half[:, 220:, 3].max()), 0)

    def test_ink_line_b_protection_and_soul_glow_rules(self) -> None:
        cell = _make_synthetic_botanical_cell(size=440, with_blossom=False, with_ink_line=True)
        fg = cell[:, :, 3] > 0
        rgb = cell[:, :, :3]
        y_norm = smp._compute_y_norm(fg)

        mat = np.zeros((440, 440), dtype=np.uint8)
        # Bark at bottom, golden leaf canopy at middle/top
        is_bark = fg & (y_norm > 0.68)
        is_leaf = fg & (~is_bark)
        mat[is_bark] = smp.MATERIAL_ID["WOOD_BARK"]
        mat[is_leaf] = smp.MATERIAL_ID["FOLIAGE_LEAF"]

        b_chan = smp.compute_translucency_ink_b(rgb, mat, fg, alpha_u8=cell[:, :, 3])
        a_chan = smp.compute_soul_glow_a(rgb, mat, fg, y_norm, has_floral_accent=False)

        # Dark ink line across golden leaf (y = 198, x = 180..260) must be pressed to 0..28
        ink_row = int(440 * 0.45)
        ink_patch_b = b_chan[ink_row, 180:260]
        self.assertLessEqual(int(ink_patch_b.max()), 28)

        # Bright interior leaf wash away from ink line must have high translucency 150..245
        interior_leaf_b = b_chan[160:180, 180:260]
        self.assertGreaterEqual(int(interior_leaf_b.min()), 150)
        self.assertLessEqual(int(interior_leaf_b.max()), 245)

        # Wood bark must have low B (0..35) and strictly 0 Soul_Glow A
        bark_vals_b = b_chan[is_bark]
        self.assertLessEqual(int(bark_vals_b.max()), 35)
        self.assertEqual(int(a_chan[is_bark].max()), 0)

        # Flowerless autumn tree upper canopy glow must lie in 35..90
        upper_canopy_a = a_chan[130:170, 180:260]
        self.assertGreaterEqual(int(upper_canopy_a.min()), 35)
        self.assertLessEqual(int(upper_canopy_a.max()), 90)

        # Now check blossom focal glow (160..255)
        cell_fl = _make_synthetic_botanical_cell(size=440, with_blossom=True, with_ink_line=True)
        fg_fl = cell_fl[:, :, 3] > 0
        mat_fl = np.zeros((440, 440), dtype=np.uint8)
        mat_fl[fg_fl] = smp.MATERIAL_ID["FOLIAGE_LEAF"]
        mat_fl[fg_fl & (np.arange(440)[:, None] < 150)] = smp.MATERIAL_ID["PETAL_VELVET"]
        a_fl = smp.compute_soul_glow_a(
            cell_fl[:, :, :3], mat_fl, fg_fl, smp._compute_y_norm(fg_fl), has_floral_accent=True
        )
        petal_a = a_fl[mat_fl == smp.MATERIAL_ID["PETAL_VELVET"]]
        self.assertGreaterEqual(int(petal_a.min()), 160)
        self.assertLessEqual(int(petal_a.max()), 255)

    def test_rebuild_video36_index_surface_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lab = root / "turntable_lab"
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"plants": []}), encoding="utf-8")

            # Species A: has surface_atlas_file on disk
            dir_a = lab / "plant_0134_video36"
            dir_a.mkdir(parents=True)
            (dir_a / "atlas_36.webp").write_bytes(b"fake")
            (dir_a / "atlas_36_surf.webp").write_bytes(b"fake_surf")
            (dir_a / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "plant_0134",
                        "label_ascii": "Ginkgo",
                        "display_name": "银杏",
                        "plant_type": "tree",
                        "atlas_file": "atlas_36.webp",
                        "surface_atlas_file": "atlas_36_surf.webp",
                        "surface_cell_w": 220,
                        "surface_cell_h": 220,
                        "published": True,
                    }
                ),
                encoding="utf-8",
            )

            # Species B: metadata mentions surface_atlas_file, but file is missing on disk
            dir_b = lab / "plant_0000_video36"
            dir_b.mkdir(parents=True)
            (dir_b / "atlas_36.webp").write_bytes(b"fake")
            (dir_b / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "plant_0000",
                        "label_ascii": "Calathea",
                        "display_name": "孔雀竹芋",
                        "plant_type": "groundcover",
                        "atlas_file": "atlas_36.webp",
                        "surface_atlas_file": "atlas_36_surf.webp",
                        "surface_cell_w": 220,
                        "surface_cell_h": 220,
                        "published": True,
                    }
                ),
                encoding="utf-8",
            )

            # Species C: unpublished draft
            dir_c = lab / "plant_0184_video36"
            dir_c.mkdir(parents=True)
            (dir_c / "atlas_36_surf.webp").write_bytes(b"fake_surf")
            (dir_c / "metadata.json").write_text(
                json.dumps({"plant_id": "plant_0184", "surface_atlas_file": "atlas_36_surf.webp", "published": False}),
                encoding="utf-8",
            )

            idx_path = pvp.rebuild_video36_index(lab_root=lab, manifest_path=manifest)
            payload = json.loads(idx_path.read_text(encoding="utf-8"))
            by_id = {s["plant_id"]: s for s in payload["species"]}

            self.assertIn("plant_0134", by_id)
            self.assertEqual(by_id["plant_0134"]["surface_atlas_file"], "atlas_36_surf.webp")
            self.assertEqual(by_id["plant_0134"]["surface_cell_w"], 220)
            self.assertEqual(by_id["plant_0134"]["surface_cell_h"], 220)

            self.assertIn("plant_0000", by_id)
            self.assertNotIn("surface_atlas_file", by_id["plant_0000"])
            self.assertNotIn("surface_cell_w", by_id["plant_0000"])

            self.assertNotIn("plant_0184", by_id)

    def test_sam2_video_stub_interface(self) -> None:
        backend = smp.get_backend("sam2_video", checkpoint_path=Path("/tmp/sam2.1.pt"), device="cpu")
        self.assertIsInstance(backend, smp.Sam2VideoBackend)
        self.assertEqual(backend.name, "sam2_video")
        with self.assertRaises(NotImplementedError):
            backend.build_video_predictor()
        dummy_frames = np.zeros((2, 64, 64, 4), dtype=np.uint8)
        with self.assertRaises(NotImplementedError):
            backend.segment_sequence(dummy_frames, 0, {"plant_id": "char_01"})

    def test_gemini_flow_caches_f0_and_falls_back_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plant_dir = root / "plant_9002_video36"
            plant_dir.mkdir(parents=True)
            atlas = _make_synthetic_atlas(cell_w=120, hframes=6, vframes=6, with_blossom=True)
            Image.fromarray(atlas, mode="RGBA").save(plant_dir / "atlas_36.webp", format="WEBP", quality=90)
            (plant_dir / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "plant_9002",
                        "label_ascii": "Larkspur",
                        "plant_type": "flower",
                        "hframes": 6,
                        "vframes": 6,
                        "frame_count": 36,
                        "cell_w": 120,
                        "cell_h": 120,
                        "front_0deg_frame": 0,
                    }
                ),
                encoding="utf-8",
            )
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps({"plants": []}), encoding="utf-8")

            # Build fake flat-color semantic PNG matching F0 silhouette
            f0 = atlas[:120, :120]
            fg = f0[:, :, 3] > 0
            sem = np.full((120, 120, 3), 255, dtype=np.uint8)
            sem[fg] = (0, 255, 0)
            sem[fg & (np.arange(120)[:, None] < 40)] = (0, 0, 255)
            sem[fg & (np.arange(120)[:, None] > 80)] = (255, 0, 0)
            buf = io.BytesIO()
            Image.fromarray(sem, mode="RGB").save(buf, format="PNG")
            sem_png_bytes = buf.getvalue()

            fake_client = mock.MagicMock()
            fake_client.models.generate_content.return_value = SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        content=SimpleNamespace(
                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=sem_png_bytes))]
                        )
                    )
                ]
            )

            with (
                mock.patch.object(smp, "_ensure_api_key_silently"),
                mock.patch("google.genai.Client", return_value=fake_client),
            ):
                res1 = smp.process_plant_surface_map(plant_dir, backend="gemini_flow", manifest_path=manifest_path)
                self.assertEqual(res1["backend"], "gemini_flow")
                self.assertEqual(fake_client.models.generate_content.call_count, 1)
                self.assertTrue((plant_dir / "f0_semantic_map.png").is_file())

                # Second run must hit cache and make zero additional Gemini API calls
                res2 = smp.process_plant_surface_map(plant_dir, backend="gemini_flow", manifest_path=manifest_path)
                self.assertEqual(res2["backend"], "gemini_flow")
                self.assertEqual(fake_client.models.generate_content.call_count, 1)

            # Force refresh while Gemini errors -> graceful heuristic fallback
            fake_client.models.generate_content.side_effect = RuntimeError("429 quota exceeded")
            with (
                mock.patch.object(smp, "_ensure_api_key_silently"),
                mock.patch("google.genai.Client", return_value=fake_client),
            ):
                res3 = smp.process_plant_surface_map(
                    plant_dir, backend="gemini_flow", manifest_path=manifest_path, force_refresh=True
                )
                self.assertEqual(res3["backend"], "heuristic")


if __name__ == "__main__":
    unittest.main()
