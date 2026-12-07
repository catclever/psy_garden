import io
import json
import re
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
import video36_qa_gate as qa  # noqa: E402


def _make_prop_lantern_cell(size: int = 440, shift_x: int = 0) -> np.ndarray:
    """Synthetic 440x440 RGBA stone-lantern cell with stone, moss, and glowing paper window."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = size // 2 + shift_x

    # Neutral gray stone roof and pedestal
    draw.polygon(
        [(cx - 95, int(size * 0.24)), (cx + 95, int(size * 0.24)), (cx, int(size * 0.10))],
        fill=(115, 118, 120, 255),
    )
    draw.rectangle([cx - 58, int(size * 0.62), cx + 58, int(size * 0.92)], fill=(108, 110, 112, 255))

    # Warm luminous paper lantern chamber
    draw.rectangle([cx - 48, int(size * 0.26), cx + 48, int(size * 0.60)], fill=(250, 220, 140, 255))

    # Green moss patch on stone base
    draw.ellipse([cx - 50, int(size * 0.72), cx - 6, int(size * 0.86)], fill=(65, 138, 62, 255))

    # Dark ink outline
    draw.line([(cx - 48, int(size * 0.26)), (cx - 48, int(size * 0.60))], fill=(18, 16, 15, 255), width=2)
    return np.array(img, dtype=np.uint8)


def _make_character_cell(size: int = 440, shift_x: int = 0) -> np.ndarray:
    """Synthetic 440x440 RGBA character cell with hair, skin, cotton/silk robe, and jade ornament."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = size // 2 + shift_x

    # Dark hair cap at top (y_norm <= 0.45, low L, low chroma)
    draw.ellipse([cx - 42, int(size * 0.10), cx + 42, int(size * 0.26)], fill=(38, 34, 36, 255))
    # Warm peach skin face (upper region)
    draw.ellipse([cx - 32, int(size * 0.18), cx + 32, int(size * 0.34)], fill=(232, 186, 158, 255))
    # Matte cotton inner robe
    draw.rectangle([cx - 72, int(size * 0.36), cx + 72, int(size * 0.90)], fill=(95, 102, 112, 255))
    # Rich bright silk sash
    draw.rectangle([cx - 64, int(size * 0.48), cx + 64, int(size * 0.58)], fill=(188, 68, 146, 255))
    # Jade pendant (vivid green-teal)
    draw.ellipse([cx - 16, int(size * 0.50), cx + 16, int(size * 0.60)], fill=(44, 188, 142, 255))
    return np.array(img, dtype=np.uint8)


def _make_atlas_from_cell_fn(cell_fn, cell_w: int = 440, hframes: int = 6, vframes: int = 6) -> np.ndarray:
    atlas = np.zeros((vframes * cell_w, hframes * cell_w, 4), dtype=np.uint8)
    for idx in range(hframes * vframes):
        r, c = idx // hframes, idx % hframes
        dx = int(round(8 * np.sin(2.0 * np.pi * idx / (hframes * vframes))))
        atlas[r * cell_w : (r + 1) * cell_w, c * cell_w : (c + 1) * cell_w] = cell_fn(size=cell_w, shift_x=dx)
    return atlas


class TestSurfaceProfile073(unittest.TestCase):
    def test_profile_registry_and_botanical_backward_compat(self) -> None:
        profiles = smp.list_surface_profiles()
        names = {p["name"] for p in profiles}
        self.assertTrue({"botanical", "prop", "character"}.issubset(names))

        default_prof = smp.get_surface_profile()
        self.assertEqual(default_prof.name, "botanical")
        self.assertIsInstance(default_prof, smp.BotanicalSurfaceProfile)
        self.assertIn(smp.MATERIAL_ID["WOOD_BARK"], default_prof.zero_glow_material_ids)

        with self.assertRaises(ValueError):
            smp.get_surface_profile("nonexistent_profile_xyz")

        # CLI --list-profiles works cleanly
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = smp.main(["--list-profiles"])
        self.assertEqual(rc, 0)
        listed = json.loads(buf.getvalue())
        self.assertTrue(any(item["name"] == "prop" for item in listed))

        # Botanical end-to-end equivalence + surface_profile field
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = root / "plant_9100_video36"
            pdir.mkdir(parents=True)
            atlas = _make_atlas_from_cell_fn(_make_prop_lantern_cell, cell_w=120)
            Image.fromarray(atlas, mode="RGBA").save(pdir / "atlas_36.webp", format="WEBP", quality=90)
            (pdir / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "plant_9100",
                        "label_ascii": "ShrubTest",
                        "plant_type": "shrub",
                        "hframes": 6,
                        "vframes": 6,
                        "frame_count": 36,
                        "cell_w": 120,
                        "cell_h": 120,
                    }
                ),
                encoding="utf-8",
            )
            res = smp.process_plant_surface_map(pdir, backend="heuristic", manifest_path=root / "missing.json")
            self.assertEqual(res["surface_profile"], "botanical")
            meta = json.loads((pdir / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["surface_profile"], "botanical")

    def test_prop_profile_end_to_end_1320_lossless_and_zero_glow_clamp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prop_dir = root / "prop_lantern_01_video36"
            prop_dir.mkdir(parents=True)
            atlas = _make_atlas_from_cell_fn(_make_prop_lantern_cell, cell_w=440)
            Image.fromarray(atlas, mode="RGBA").save(prop_dir / "atlas_36.webp", format="WEBP", quality=90)
            (prop_dir / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "prop_lantern_01",
                        "display_name": "苔藓石灯笼",
                        "label_ascii": "StoneLantern",
                        "asset_type": "prop",
                        "brief": "garden stone lantern with moss and warm paper window",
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
            # Intentionally pass a non-existent manifest.json to confirm Prop profile needs no manifest
            res = smp.process_asset_surface_map(
                prop_dir,
                backend="heuristic",
                manifest_path=root / "does_not_exist_manifest.json",
                profile="prop",
            )
            self.assertEqual(res["surface_profile"], "prop")
            self.assertEqual(res["surface_atlas_size"], [1320, 1320])
            self.assertEqual(res["surface_cell_w"], 220)
            self.assertEqual(res["surface_cell_h"], 220)

            surf = np.array(Image.open(prop_dir / "atlas_36_surf.webp"), dtype=np.uint8)
            self.assertEqual(surf.shape, (1320, 1320, 4))

            # Verify STONE and PAPER_LANTERN present, and zero_glow_material_ids clamped to A == 0
            stone_mask = surf[:, :, 0] == smp.MATERIAL_ID["STONE"]
            lantern_mask = surf[:, :, 0] == smp.MATERIAL_ID["PAPER_LANTERN"]
            moss_mask = surf[:, :, 0] == smp.MATERIAL_ID["MOSS"]
            self.assertTrue(np.any(stone_mask))
            self.assertTrue(np.any(lantern_mask))
            self.assertTrue(np.any(moss_mask))
            # exact=True guarantees R/G survive where A == 0 on STONE
            self.assertEqual(int(surf[stone_mask, 3].max()), 0)
            self.assertEqual(int(surf[stone_mask, 1].max()), smp.COLOR_SLOT["LOCKED"])
            # PAPER_LANTERN emits strong soul glow in its interior
            self.assertGreaterEqual(float(np.median(surf[lantern_mask, 3])), 180.0)
            self.assertGreaterEqual(int(surf[lantern_mask, 3].max()), 190)

            meta = json.loads((prop_dir / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["surface_profile"], "prop")
            self.assertIn(smp.MATERIAL_ID["STONE"], meta["surface_materials_present"])
            self.assertIn(smp.MATERIAL_ID["PAPER_LANTERN"], meta["surface_materials_present"])

    def test_character_and_custom_registered_profile_end_to_end(self) -> None:
        class _CustomSculptureProfile(smp.SurfaceProfile):
            name = "custom_sculpture_test"
            label = "Custom Sculpture"
            description = "Test custom registered profile"
            default_material_id = smp.MATERIAL_ID["CERAMIC"]
            default_slot_id = smp.COLOR_SLOT["OUTFIT_MAIN"]
            zero_glow_material_ids = frozenset({smp.MATERIAL_ID["STONE"], smp.MATERIAL_ID["CERAMIC"]})
            preview_legend = "Custom Sculpture Test"
            slot_labels = {0: "Locked", 4: "Body", 7: "Gem"}

            def build_gemini_prompt(self, context):
                return "custom prompt"

            def parse_semantic_map(self, semantic_rgb, fg_mask, context, orig_rgba=None):
                mat = np.zeros(fg_mask.shape, dtype=np.uint8)
                slot = np.zeros(fg_mask.shape, dtype=np.uint8)
                mat[fg_mask] = smp.MATERIAL_ID["CERAMIC"]
                slot[fg_mask] = smp.COLOR_SLOT["OUTFIT_MAIN"]
                return mat, slot, 1.0

            def heuristic_segment(self, rgba, context):
                fg = rgba[:, :, 3] >= smp.FG_ALPHA_THRESHOLD
                mat = np.zeros(fg.shape, dtype=np.uint8)
                slot = np.zeros(fg.shape, dtype=np.uint8)
                y_norm = smp._compute_y_norm(fg)
                top = fg & (y_norm < 0.35)
                bot = fg & (~top)
                mat[top] = smp.MATERIAL_ID["JADE_GEM"]
                slot[top] = smp.COLOR_SLOT["ACCESSORY_METAL_GEM"]
                mat[bot] = smp.MATERIAL_ID["CERAMIC"]
                slot[bot] = smp.COLOR_SLOT["OUTFIT_MAIN"]
                return mat, slot

            def compute_soul_glow(self, rgb_u8, mat_id, fg_mask, y_norm, *, context, has_accent=None):
                glow = np.where(mat_id == smp.MATERIAL_ID["JADE_GEM"], 200.0, 40.0).astype(np.float32)
                return smp._clamp_soul_glow_u8(glow, fg_mask, mat_id, self.zero_glow_material_ids)

        custom_prof = _CustomSculptureProfile()
        smp.register_surface_profile(custom_prof)
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                # 1) Character profile
                char_dir = root / "char_monk_01_video36"
                char_dir.mkdir(parents=True)
                char_atlas = _make_atlas_from_cell_fn(_make_character_cell, cell_w=440)
                Image.fromarray(char_atlas, mode="RGBA").save(char_dir / "atlas_36.webp", format="WEBP", quality=90)
                (char_dir / "metadata.json").write_text(
                    json.dumps(
                        {
                            "plant_id": "char_monk_01",
                            "display_name": "云游小僧",
                            "asset_type": "character",
                            "hframes": 6,
                            "vframes": 6,
                            "frame_count": 36,
                            "cell_w": 440,
                            "cell_h": 440,
                        }
                    ),
                    encoding="utf-8",
                )
                res_c = smp.process_asset_surface_map(
                    char_dir, backend="heuristic", manifest_path=root / "none.json", profile="character"
                )
                self.assertEqual(res_c["surface_profile"], "character")
                self.assertEqual(res_c["surface_atlas_size"], [1320, 1320])
                surf_c = np.array(Image.open(char_dir / "atlas_36_surf.webp"), dtype=np.uint8)
                skin_mask = surf_c[:, :, 0] == smp.MATERIAL_ID["HUMAN_SKIN"]
                jade_mask = surf_c[:, :, 0] == smp.MATERIAL_ID["JADE_GEM"]
                self.assertTrue(np.any(skin_mask))
                self.assertTrue(np.any(jade_mask))
                # HUMAN_SKIN is in CharacterSurfaceProfile.zero_glow_material_ids -> A == 0, R/G preserved
                self.assertEqual(int(surf_c[skin_mask, 3].max()), 0)
                self.assertTrue(np.all(surf_c[skin_mask, 1] == smp.COLOR_SLOT["PRIMARY_FOLIAGE"]))
                self.assertGreaterEqual(float(np.median(surf_c[jade_mask, 3])), 160.0)
                self.assertGreaterEqual(int(surf_c[jade_mask, 3].max()), 180)

                # 2) Custom registered profile
                cust_dir = root / "prop_jade_statue_video36"
                cust_dir.mkdir(parents=True)
                Image.fromarray(char_atlas, mode="RGBA").save(cust_dir / "atlas_36.webp", format="WEBP", quality=90)
                (cust_dir / "metadata.json").write_text(
                    json.dumps({"plant_id": "prop_jade_statue", "hframes": 6, "vframes": 6, "frame_count": 36}),
                    encoding="utf-8",
                )
                res_k = smp.process_asset_surface_map(
                    cust_dir,
                    backend="heuristic",
                    manifest_path=root / "none.json",
                    profile="custom_sculpture_test",
                )
                self.assertEqual(res_k["surface_profile"], "custom_sculpture_test")
                surf_k = np.array(Image.open(cust_dir / "atlas_36_surf.webp"), dtype=np.uint8)
                cer_mask = surf_k[:, :, 0] == smp.MATERIAL_ID["CERAMIC"]
                self.assertTrue(np.any(cer_mask))
                self.assertEqual(int(surf_k[cer_mask, 3].max()), 0)
        finally:
            smp.SURFACE_PROFILES.pop("custom_sculpture_test", None)

    def test_gemini_cache_isolated_by_profile_and_legacy_compatible(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            asset_dir = root / "prop_lantern_02_video36"
            asset_dir.mkdir(parents=True)
            atlas = _make_atlas_from_cell_fn(_make_prop_lantern_cell, cell_w=120)
            Image.fromarray(atlas, mode="RGBA").save(asset_dir / "atlas_36.webp", format="WEBP", quality=90)
            (asset_dir / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "prop_lantern_02",
                        "label_ascii": "StoneLantern",
                        "hframes": 6,
                        "vframes": 6,
                        "frame_count": 36,
                        "cell_w": 120,
                        "cell_h": 120,
                    }
                ),
                encoding="utf-8",
            )

            saved_atlas = np.array(Image.open(asset_dir / "atlas_36.webp").convert("RGBA"), dtype=np.uint8)
            f0 = saved_atlas[:120, :120]
            fg = f0[:, :, 3] > 0
            f0_white = smp.composite_on_white(f0)
            import hashlib

            img_hash = hashlib.sha256(f0_white.tobytes()).hexdigest()[:16]

            # Write legacy f0_semantic_meta.json WITHOUT "profile" key
            sem = np.full((120, 120, 3), 255, dtype=np.uint8)
            sem[fg] = (0, 255, 0)
            sem[fg & (np.arange(120)[:, None] > 75)] = (255, 0, 0)
            Image.fromarray(sem, mode="RGB").save(asset_dir / "f0_semantic_map.png")
            (asset_dir / "f0_semantic_meta.json").write_text(
                json.dumps(
                    {
                        "plant_id": "prop_lantern_02",
                        "model": "gemini-nano-banana-2.1",
                        "f0_sha256_16": img_hash,
                        "cached_at": 1700000000,
                    }
                ),
                encoding="utf-8",
            )

            # New response for prop & character profiles
            sem_prop = np.full((120, 120, 3), 255, dtype=np.uint8)
            sem_prop[fg] = (255, 0, 0)  # STONE
            sem_prop[fg & (np.arange(120)[:, None] < 65)] = (255, 255, 0)  # PAPER_LANTERN
            buf = io.BytesIO()
            Image.fromarray(sem_prop, mode="RGB").save(buf, format="PNG")
            sem_prop_bytes = buf.getvalue()

            fake_client = mock.MagicMock()
            fake_client.models.generate_content.return_value = SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        content=SimpleNamespace(
                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=sem_prop_bytes))]
                        )
                    )
                ]
            )

            with (
                mock.patch.object(smp, "_ensure_api_key_silently"),
                mock.patch("google.genai.Client", return_value=fake_client),
            ):
                # 1) botanical hits legacy cache (0 Gemini calls)
                res_bot = smp.process_asset_surface_map(
                    asset_dir, backend="gemini_flow", manifest_path=root / "none.json", profile="botanical"
                )
                self.assertEqual(res_bot["backend"], "gemini_flow")
                self.assertEqual(fake_client.models.generate_content.call_count, 0)

                # 2) prop misses legacy botanical cache -> calls Gemini (1 call) and records profile="prop"
                res_prop = smp.process_asset_surface_map(
                    asset_dir, backend="gemini_flow", manifest_path=root / "none.json", profile="prop"
                )
                self.assertEqual(res_prop["backend"], "gemini_flow")
                self.assertEqual(res_prop["surface_profile"], "prop")
                self.assertEqual(fake_client.models.generate_content.call_count, 1)
                cm_prop = json.loads((asset_dir / "f0_semantic_meta.json").read_text(encoding="utf-8"))
                self.assertEqual(cm_prop["profile"], "prop")

                # 3) prop second run hits cache (still 1 call)
                smp.process_asset_surface_map(
                    asset_dir, backend="gemini_flow", manifest_path=root / "none.json", profile="prop"
                )
                self.assertEqual(fake_client.models.generate_content.call_count, 1)

                # 4) character misses prop cache -> calls Gemini (2 calls)
                res_char = smp.process_asset_surface_map(
                    asset_dir, backend="gemini_flow", manifest_path=root / "none.json", profile="character"
                )
                self.assertEqual(res_char["surface_profile"], "character")
                self.assertEqual(fake_client.models.generate_content.call_count, 2)

    def test_non_plant_video36_index_and_qa_gate_and_skip_opt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lab = root / "turntable_lab"
            runs = root / "runs"
            runs.mkdir(parents=True)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"plants": []}), encoding="utf-8")

            valid_dirs = [
                ("plant_0134_video36", "plant_0134", "botanical"),
                ("prop_lantern_01_video36", "prop_lantern_01", "prop"),
                ("char_monk_01_video36", "char_monk_01", "character"),
            ]
            for dname, aid, prof in valid_dirs:
                d = lab / dname
                d.mkdir(parents=True)
                (d / "atlas_36.webp").write_bytes(b"atlas")
                (d / "atlas_36_surf.webp").write_bytes(b"surf")
                (d / "metadata.json").write_text(
                    json.dumps(
                        {
                            "plant_id": aid,
                            "display_name": aid,
                            "plant_type": prof,
                            "cell_w": 440,
                            "cell_h": 440,
                            "cut_spike_ratio": 1.1,
                            "pivot_tracking": {
                                "rx_med_err_px": 1.8,
                                "ry_med_err_px": 1.1,
                                "max_below_root_px": 8.0,
                                "rx_amp_px": 2.0,
                            },
                            "surface_atlas_file": "atlas_36_surf.webp",
                            "surface_cell_w": 220,
                            "surface_cell_h": 220,
                            "surface_profile": prof,
                            "published": True,
                        }
                    ),
                    encoding="utf-8",
                )

            # Experimental *_opt* directories must be ignored by both index & QA audit
            for opt_name in ("prop_lantern_01_opt1_video36", "plant_0134_opt_v2_video36"):
                od = lab / opt_name
                od.mkdir(parents=True)
                (od / "metadata.json").write_text(
                    json.dumps({"plant_id": opt_name, "cell_w": 220, "cell_h": 220, "published": True}),
                    encoding="utf-8",
                )

            idx_path = pvp.rebuild_video36_index(lab_root=lab, manifest_path=manifest)
            idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
            by_id = {item["plant_id"]: item for item in idx_data["species"]}
            self.assertEqual(set(by_id.keys()), {"plant_0134", "prop_lantern_01", "char_monk_01"})
            self.assertEqual(by_id["prop_lantern_01"]["surface_profile"], "prop")
            self.assertEqual(by_id["prop_lantern_01"]["surface_atlas_file"], "atlas_36_surf.webp")
            self.assertEqual(by_id["char_monk_01"]["surface_profile"], "character")

            report = qa.audit_all_video36_assets(lab_root=lab, runs_root=runs, write_metadata=False)
            self.assertEqual(report["total"], 3)
            self.assertEqual(set(report["results"].keys()), {"plant_0134", "prop_lantern_01", "char_monk_01"})
            self.assertEqual(report["counts"]["PASS"], 3)

    def test_material_lut_spec_matches_godot_plant_gd_and_mood_presets(self) -> None:
        plant_gd = (REPO_ROOT / "godot" / "Plant.gd").read_text(encoding="utf-8")
        pattern = re.compile(
            r"_set_lut_entry\(\s*img\s*,\s*(\d+)\s*,\s*"
            r"([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*"
            r"([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)"
        )
        matches = pattern.findall(plant_gd)
        self.assertGreaterEqual(len(matches), 20)

        gd_entries: dict[int, tuple[float, ...]] = {}
        for row in matches:
            mid = int(row[0])
            vals = tuple(float(x) for x in row[1:])
            gd_entries[mid] = vals

        self.assertEqual(set(smp.MATERIAL_LUT_SPEC.keys()), set(gd_entries.keys()))
        keys = ("sss", "spec", "tint_resist", "glow_mult", "metallic", "roughness", "ink_protect")
        for mid, expected_vals in gd_entries.items():
            spec_entry = smp.MATERIAL_LUT_SPEC[mid]
            for k, exp in zip(keys, expected_vals):
                self.assertAlmostEqual(spec_entry[k], exp, places=5, msg=f"Mismatch on mat_id={mid} key={k}")

        lut = smp.build_material_lut_array()
        self.assertEqual(lut.shape, (2, 256, 4))
        self.assertEqual(lut.dtype, np.uint8)
        # Spot-check PAPER_LANTERN (98) and METAL_GOLD_SILVER (52)
        self.assertEqual(int(lut[0, 98, 0]), round(0.95 * 255))
        self.assertEqual(int(lut[0, 98, 3]), round(min(1.50 * 0.5, 1.0) * 255))
        self.assertEqual(int(lut[1, 52, 0]), 255)

        self.assertEqual(set(smp.SURFACE_MOOD_PRESETS.keys()), {"natural", "moonlight", "autumn", "dream"})
        self.assertAlmostEqual(smp.SURFACE_MOOD_PRESETS["moonlight"]["soul_glow_intensity"], 0.45)
        self.assertAlmostEqual(smp.SURFACE_MOOD_PRESETS["autumn"]["soul_glow_intensity"], 0.15)
        self.assertAlmostEqual(smp.SURFACE_MOOD_PRESETS["dream"]["soul_glow_intensity"], 0.65)
        self.assertAlmostEqual(smp.SURFACE_MOOD_PRESETS["natural"]["soul_glow_intensity"], 0.0)


if __name__ == "__main__":
    unittest.main()
