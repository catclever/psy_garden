import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
import urllib.error
import urllib.request

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import batch_video36_prep as bvp  # noqa: E402
import botanist_studio  # noqa: E402
import build_video_turntable_atlas as bvta  # noqa: E402
import plant_video36_pipeline as pvp  # noqa: E402


def _make_plant_png(path: Path, size=(256, 256), width=80, color=(40, 150, 70, 255)):
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = size[0] // 2
    draw.rectangle([cx - width // 2, 24, cx + width // 2, size[1] - 16], fill=color)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)


def _make_16x9_white_plant(cx_offset=0, box_w=120, add_corner_watermark=False):
    arr = np.full((360, 640, 3), 255, dtype=np.uint8)
    cx = 320 + cx_offset
    arr[40:330, cx - box_w // 2 : cx + box_w // 2] = (35, 145, 65)
    if add_corner_watermark:
        arr[320:355, 560:635] = (40, 40, 40)
    return arr


class TestVideo36BatchPrepAndFlow049(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="psy_garden_v36_batch_049_")
        self.tmp_path = Path(self.tmpdir)
        self.plants_dir = self.tmp_path / "src" / "assets" / "plants"
        self.lab_dir = self.tmp_path / "src" / "assets" / "turntable_lab"
        self.runs_dir = self.tmp_path / "tools" / "candidates" / "video36_runs"
        self.export_dir = self.tmp_path / "tools" / "candidates" / "flow_export"
        self.processed_dir = self.tmp_path / "tools" / "candidates" / "processed"
        for d in (self.plants_dir, self.lab_dir, self.runs_dir, self.export_dir, self.processed_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.manifest_path = self.plants_dir / "manifest.json"
        _make_plant_png(self.plants_dir / "plant_8001" / "01" / "layer_green.png", width=84)
        _make_plant_png(self.plants_dir / "plant_8002" / "01" / "layer_green.png", width=84)
        self.manifest_path.write_text(
            json.dumps(
                {
                    "total_species": 2,
                    "plants": [
                        {
                            "name": "plant_8001",
                            "display_name": "测试银杏",
                            "enabled": True,
                            "true_color": True,
                            "width": 256,
                            "height": 256,
                            "root_width": 24,
                            "path_prefix": "assets/plants/plant_8001/01",
                            "layer_files": [{"slot": "green", "file": "layer_green.png"}],
                            "ai_analysis": {
                                "scientific_name": "Ginkgo biloba",
                                "plant_type": "tree",
                                "suggested_game_height_px": [180, 210],
                            },
                        },
                        {
                            "name": "plant_8002",
                            "display_name": "测试含羞草",
                            "enabled": True,
                            "true_color": True,
                            "width": 256,
                            "height": 256,
                            "root_width": 28,
                            "path_prefix": "assets/plants/plant_8002/01",
                            "layer_files": [{"slot": "green", "file": "layer_green.png"}],
                            "ai_analysis": {
                                "scientific_name": "Mimosa pudica",
                                "plant_type": "groundcover",
                                "suggested_game_height_px": [50, 75],
                            },
                        },
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_mask_16x9_corner_watermark(self):
        frame = np.full((720, 1280, 3), 255, dtype=np.uint8)
        frame[120:620, 500:780] = (30, 150, 60)  # Centered plant
        frame[645:710, 1110:1270] = (20, 20, 20)  # Synthetic bottom-right Veo watermark
        cleaned = bvta._mask_16x9_corner_watermark(frame)
        self.assertTrue(np.all(cleaned[645:710, 1110:1270] == 255))
        self.assertTrue(np.all(cleaned[120:620, 500:780] == (30, 150, 60)))

        sq = np.full((720, 720, 3), 255, dtype=np.uint8)
        sq[645:710, 630:710] = (20, 20, 20)
        sq_out = bvta._mask_16x9_corner_watermark(sq)
        self.assertTrue(np.all(sq_out[645:710, 630:710] == (20, 20, 20)))

    def test_single360_atlas_draft_and_watermark_clean(self):
        from types import SimpleNamespace

        run_dir = self.runs_dir / "plant_8001"
        run_dir.mkdir(parents=True, exist_ok=True)
        single_mp4 = run_dir / "single_360.mp4"
        single_mp4.write_bytes(b"fake_mp4_header")

        frames = np.stack(
            [
                _make_16x9_white_plant(box_w=100 + (i % 5) * 6, add_corner_watermark=True)
                for i in range(18)
            ],
            axis=0,
        )

        prep_meta = {
            "plant_id": "plant_8001",
            "mode": "2half",
            "display_name": "测试银杏",
            "label_ascii": "Ginkgo",
            "scientific_name": "Ginkgo biloba",
            "plant_type": "tree",
            "resolved_key_mode": "pockets",
            "root_width": 24.0,
            "gallery_height_px": 195.0,
        }
        args = argparse.Namespace(
            plant_id="plant_8001",
            mode="single360",
            key_mode="auto",
            draft=True,
            reverse_first_half=False,
            reverse_second_half=False,
        )

        fake_iio_v3 = SimpleNamespace(imread=mock.MagicMock(return_value=frames))
        fake_iio = SimpleNamespace(v3=fake_iio_v3)

        with (
            mock.patch.dict(sys.modules, {"imageio": fake_iio, "imageio.v3": fake_iio_v3}),
            mock.patch.object(pvp, "LAB_ROOT", self.lab_dir),
            mock.patch.object(pvp, "MANIFEST_PATH", self.manifest_path),
        ):
            meta = pvp.run_atlas_stage(args, prep_meta, run_dir)

        self.assertFalse(meta["published"])
        self.assertFalse(meta["stitched"])
        atlas_webp = self.lab_dir / "plant_8001_video36" / "atlas_36.webp"
        self.assertTrue(atlas_webp.is_file())
        with Image.open(atlas_webp) as im:
            self.assertEqual(im.size, (1320, 1320))
            self.assertEqual(im.mode, "RGBA")

        idx_data = json.loads((self.lab_dir / "video36_index.json").read_text(encoding="utf-8"))
        self.assertEqual(idx_data["species"], [])

    def test_batch_prep_tier1_list_keep_best_retry_and_flow_bundle(self):
        tier1_ids = bvp.parse_list_file(TOOLS_DIR / "video36_tier1_batch.txt")
        self.assertEqual(len(tier1_ids), 16)
        self.assertEqual(len(set(tier1_ids)), 16)

        calls = {"plant_8001": 0, "plant_8002": 0}

        def fake_synthesize_rear(front_sq_path: Path, out_raw_path: Path, species_desc: str, model: str, timeout: int):
            pid = out_raw_path.parent.name
            calls[pid] = calls.get(pid, 0) + 1
            if pid == "plant_8001":
                if calls[pid] == 1:
                    # Low-IoU initial rear silhouette (~0.25) -> triggers retry
                    _make_plant_png(out_raw_path, size=(256, 256), width=26, color=(35, 130, 55, 255))
                else:
                    # Retry succeeds with matched silhouette (IoU > 0.90)
                    _make_plant_png(out_raw_path, size=(256, 256), width=84, color=(35, 130, 55, 255))
            else:
                if calls[pid] == 1:
                    # Attempt 1 moderate mismatch (~0.55)
                    _make_plant_png(out_raw_path, size=(256, 256), width=48, color=(35, 130, 55, 255))
                else:
                    # Retry degrades (~0.18) -> must keep attempt 1
                    _make_plant_png(out_raw_path, size=(256, 256), width=16, color=(35, 130, 55, 255))

        args = bvp.build_arg_parser().parse_args(
            [
                "--plant-ids",
                "plant_8001,plant_8002",
                "--workers",
                "2",
                "--min-iou",
                "0.78",
                "--max-retries",
                "1",
                "--no-skip-existing",
                "--export-flow-dir",
                str(self.export_dir),
            ]
        )

        with (
            mock.patch.object(pvp, "REPO_ROOT", self.tmp_path),
            mock.patch.object(pvp, "MANIFEST_PATH", self.manifest_path),
            mock.patch.object(pvp, "RUNS_ROOT", self.runs_dir),
            mock.patch.object(pvp, "LAB_ROOT", self.lab_dir),
            mock.patch.object(pvp, "CANDIDATES_PROCESSED_DIR", self.processed_dir),
            mock.patch.object(pvp, "_ensure_api_key_silently", return_value=None),
            mock.patch.object(pvp, "_synthesize_rear_image", side_effect=fake_synthesize_rear),
        ):
            summary = bvp.run_batch(args)

        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["pass"], 1)
        self.assertEqual(summary["review"], 1)
        by_id = {r["plant_id"]: r for r in summary["results"]}
        self.assertGreaterEqual(by_id["plant_8001"]["mirror_silhouette_iou"], 0.85)
        self.assertEqual(by_id["plant_8001"]["qc_status"], "PASS")
        self.assertGreater(by_id["plant_8002"]["mirror_silhouette_iou"], 0.45)
        self.assertEqual(by_id["plant_8002"]["qc_status"], "REVIEW")

        bundle_8001 = Path(by_id["plant_8001"]["flow_bundle"])
        for req in ("000_front.png", "180_rear.png", "check_000_vs_180.jpg", "prompts.txt"):
            self.assertTrue((bundle_8001 / req).is_file(), f"Missing {req} in Flow bundle")

        self.assertTrue((self.runs_dir / "prep_batch_report.json").is_file())
        self.assertTrue((self.runs_dir / "prep_batch_report.md").is_file())
        self.assertTrue((self.runs_dir / "prep_batch_contact_sheet.jpg").is_file())

    def test_studio_flow_prompts_and_upload_mp4(self):
        run_dir = self.runs_dir / "plant_8001"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "prep_meta.json").write_text(
            json.dumps(
                {
                    "plant_id": "plant_8001",
                    "display_name": "测试银杏",
                    "label_ascii": "Ginkgo",
                    "scientific_name": "Ginkgo biloba",
                    "plant_type": "tree",
                    "mirror_silhouette_iou": 0.91,
                    "resolved_key_mode": "pockets",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        index_path = self.lab_dir / "video36_index.json"
        index_path.write_text(json.dumps({"updated_at": 1700000000, "species": []}), encoding="utf-8")

        fake_jobs = {}
        with (
            mock.patch.object(botanist_studio, "PROJECT_ROOT", self.tmpdir),
            mock.patch.object(botanist_studio, "PLANTS_DIR", str(self.plants_dir)),
            mock.patch.object(botanist_studio, "MANIFEST_JSON_PATH", str(self.manifest_path)),
            mock.patch.object(botanist_studio, "VIDEO36_RUNS_DIR", str(self.runs_dir)),
            mock.patch.object(botanist_studio, "TURNTABLE_LAB_DIR", str(self.lab_dir)),
            mock.patch.object(botanist_studio, "VIDEO36_INDEX_PATH", str(index_path)),
            mock.patch.object(botanist_studio, "VIDEO36_JOBS", fake_jobs),
        ):
            server = botanist_studio.ThreadingStudioServer(
                ("127.0.0.1", 0), botanist_studio.RequestHandler
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(f"{base_url}/") as resp:
                    html = resp.read().decode("utf-8")
                for marker in ("v36AutoAtlasChk", "copyFlowPrompt", "uploadVideo36Mp4", "single360"):
                    self.assertIn(marker, html)

                # Upload single_360 MP4
                req_up = urllib.request.Request(
                    f"{base_url}/api/video36/upload_mp4?plant_id=plant_8001&slot=single_360&auto_atlas=0",
                    data=b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64,
                    headers={"Content-Type": "video/mp4"},
                    method="POST",
                )
                with urllib.request.urlopen(req_up) as resp:
                    self.assertEqual(resp.status, 200)
                    up_res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(up_res["status"], "success")
                self.assertTrue(up_res["ready_for_atlas"])
                self.assertTrue((run_dir / "single_360.mp4").is_file())

                # Invalid slot -> 400
                req_bad = urllib.request.Request(
                    f"{base_url}/api/video36/upload_mp4?plant_id=plant_8001&slot=invalid_slot",
                    data=b"1234",
                    headers={"Content-Type": "video/mp4"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad)
                self.assertEqual(ctx.exception.code, 400)

                # List endpoint exposes flow_prompts & mp4_slots
                with urllib.request.urlopen(f"{base_url}/api/video36/list") as resp:
                    v36_list = json.loads(resp.read().decode("utf-8"))
                by_id = {it["plant_id"]: it for it in v36_list["items"]}
                item = by_id["plant_8001"]
                self.assertTrue(item["mp4_slots"]["single_360"])
                self.assertFalse(item["mp4_slots"]["half_a"])
                self.assertIn("half_a", item["flow_prompts"])
                self.assertIn("single_360", item["flow_prompts"])
                self.assertIn("q0", item["flow_prompts"])
            finally:
                server.shutdown()
                server.server_close()

    def test_optical_flow_arclength_sampling_and_reversal_profile(self):
        rng = np.random.default_rng(42)

        def render_cylinder_frame(angle_rad: float, shimmer: bool = False) -> np.ndarray:
            h, w = 360, 640
            arr = np.full((h, w, 3), 255, dtype=np.uint8)
            xs = np.arange(200, 440, dtype=np.float32)
            nx = (xs - 320.0) / 120.0
            inside = np.abs(nx) <= 1.0
            theta = np.arcsin(np.clip(nx[inside], -1.0, 1.0)) + angle_rad
            # Textured multi-frequency botanical canopy stripes
            tex = (
                0.55 * np.sin(theta * 5.0)
                + 0.30 * np.cos(theta * 11.0 + 0.7)
                + 0.15 * np.sin(theta * 19.0)
            )
            col_g = np.clip(115.0 + 55.0 * tex, 30.0, 195.0).astype(np.uint8)
            col_r = np.clip(45.0 + 35.0 * tex, 15.0, 120.0).astype(np.uint8)
            xs_in = xs[inside].astype(int)
            for y in range(48, 312):
                phase_y = int((y // 18) % 2) * 2
                arr[y, xs_in, 0] = np.roll(col_r, phase_y)
                arr[y, xs_in, 1] = np.roll(col_g, phase_y)
                arr[y, xs_in, 2] = 50
            if shimmer:
                noise = rng.integers(-16, 17, size=(264, len(xs_in), 1), dtype=np.int16)
                patch = arr[48:312, xs_in, :].astype(np.int16) + noise
                arr[48:312, xs_in, :] = np.clip(patch, 10, 220).astype(np.uint8)
            return arr

        # Frames 0..9: stationary with shimmer noise; Frames 10..31: steady CW spin (front shifts right-to-left)
        angles = [0.0] * 10 + list(np.linspace(0.0, 1.35, 22)[1:])
        frames = np.stack([render_cylinder_frame(ang, shimmer=(idx < 10)) for idx, ang in enumerate(angles)], axis=0)
        indices, stats = bvta._sample_segment_indices(frames, 9, "arclength")
        self.assertEqual(stats["sampling_metric"], "optical_flow_dx")
        self.assertEqual(len(indices), 9)
        self.assertEqual(indices, sorted(set(indices)))
        # Stationary shimmer zone [0..9] should receive <= 2 samples, leaving >= 7 for real spin [10..31]
        stationary_picks = [k for k in indices if k < 9]
        self.assertLessEqual(len(stationary_picks), 2)
        self.assertEqual(stats["motion_profile"]["reversal_windows"], 0)
        self.assertLess(stats["motion_profile"]["net_dx"], -20.0)

        # Mid-clip reversal sequence: CW for 0..15, then reverses CCW for 16..31
        rev_angles = list(np.linspace(0.0, 1.1, 16)) + list(np.linspace(1.1, 0.0, 16))
        rev_frames = np.stack([render_cylinder_frame(ang) for ang in rev_angles], axis=0)
        rev_mp = bvta.compute_motion_profile(rev_frames, num_windows=8)
        self.assertGreaterEqual(rev_mp["reversal_windows"], 2)

    def test_4quarter_prep_plump_side_retry_and_flow_prompts(self):
        side_90_calls = {"count": 0}

        def fake_rear(front_sq_path: Path, out_raw_path: Path, species_desc: str, model: str, timeout: int):
            _make_plant_png(out_raw_path, size=(256, 256), width=84, color=(35, 130, 55, 255))

        def fake_side(src_sq_path: Path, out_raw_path: Path, species_desc: str, angle_deg: int, model: str, timeout: int):
            if angle_deg == 90:
                side_90_calls["count"] += 1
                # Attempt 1 too narrow (24/84 ~= 0.29 < 0.68), Retry plump (76/84 ~= 0.90)
                w = 24 if side_90_calls["count"] == 1 else 76
                _make_plant_png(out_raw_path, size=(256, 256), width=w, color=(40, 140, 60, 255))
            else:
                _make_plant_png(out_raw_path, size=(256, 256), width=76, color=(40, 140, 60, 255))

        args = argparse.Namespace(
            plant_id="plant_8001",
            mode="4quarter",
            stages="prep",
            front_image=None,
            right_image=None,
            back_image=None,
            left_image=None,
            key_mode="auto",
            image_model="gemini-nano-banana-2.1",
            timeout=60,
            force=True,
        )
        run_dir = self.runs_dir / "plant_8001_4q"
        with (
            mock.patch.object(pvp, "REPO_ROOT", self.tmp_path),
            mock.patch.object(pvp, "MANIFEST_PATH", self.manifest_path),
            mock.patch.object(pvp, "RUNS_ROOT", self.runs_dir),
            mock.patch.object(pvp, "CANDIDATES_PROCESSED_DIR", self.processed_dir),
            mock.patch.object(pvp, "_ensure_api_key_silently", return_value=None),
            mock.patch.object(pvp, "_synthesize_rear_image", side_effect=fake_rear),
            mock.patch.object(pvp, "_synthesize_side_image", side_effect=fake_side),
        ):
            rec = pvp._load_manifest_record("plant_8001")
            prep_meta = pvp.run_prep_stage(args, rec, run_dir)
            bundle = pvp.export_flow_bundle("plant_8001", run_dir, prep_meta, export_root=self.export_dir)

        self.assertEqual(side_90_calls["count"], 2)
        self.assertGreaterEqual(prep_meta["right_width_ratio"], 0.80)
        self.assertEqual(prep_meta["qc_status"], "PASS")
        self.assertTrue((run_dir / "ref_4views_check.jpg").is_file())
        for req in ("000_front.png", "090_right.png", "180_rear.png", "270_left.png", "check_4views.jpg", "prompts.txt"):
            self.assertTrue((bundle / req).is_file(), f"Missing {req} in 4quarter Flow bundle")

    def test_openloop_proportional_stitch_atlas(self):
        from types import SimpleNamespace

        run_dir = self.runs_dir / "plant_8001_open"
        run_dir.mkdir(parents=True, exist_ok=True)
        seg1 = run_dir / "openloop_prefix.mp4"
        seg2 = run_dir / "openloop_close.mp4"
        seg1.write_bytes(b"fake_mp4_1")
        seg2.write_bytes(b"fake_mp4_2")
        (run_dir / "openloop_plan.json").write_text(
            json.dumps(
                {
                    "closure_mode": "short_arc",
                    "reverse_spin": False,
                    "segments": [str(seg1), str(seg2)],
                    "segment_counts": [27, 9],
                }
            ),
            encoding="utf-8",
        )
        frames_27 = np.stack([_make_16x9_white_plant(box_w=96 + (i % 4) * 4) for i in range(36)], axis=0)
        frames_9 = np.stack([_make_16x9_white_plant(box_w=96 + (i % 3) * 4) for i in range(16)], axis=0)

        def fake_imread(p, plugin=None):
            return frames_27 if "prefix" in str(p) else frames_9

        prep_meta = {
            "plant_id": "plant_8001",
            "mode": "openloop",
            "display_name": "测试银杏",
            "label_ascii": "Ginkgo",
            "scientific_name": "Ginkgo biloba",
            "plant_type": "tree",
            "resolved_key_mode": "pockets",
            "root_width": 24.0,
            "gallery_height_px": 195.0,
        }
        args = argparse.Namespace(
            plant_id="plant_8001",
            mode="openloop",
            key_mode="auto",
            draft=True,
            reverse_first_half=False,
            reverse_second_half=False,
        )
        fake_iio_v3 = SimpleNamespace(imread=fake_imread)
        fake_iio = SimpleNamespace(v3=fake_iio_v3)
        with (
            mock.patch.dict(sys.modules, {"imageio": fake_iio, "imageio.v3": fake_iio_v3}),
            mock.patch.object(pvp, "LAB_ROOT", self.lab_dir),
            mock.patch.object(pvp, "MANIFEST_PATH", self.manifest_path),
        ):
            meta = pvp.run_atlas_stage(args, prep_meta, run_dir)
        self.assertTrue(meta["stitched"])
        self.assertEqual([s["sampled_count"] for s in meta["segment_stats"]], [27, 9])
        self.assertEqual(len(meta["sampled_indices"]), 36)

    def test_openloop_pivot_color_and_width_lock(self):
        from types import SimpleNamespace

        run_dir = self.runs_dir / "plant_8001_open_lock"
        run_dir.mkdir(parents=True, exist_ok=True)
        ref_000_path = run_dir / "ref_000.png"
        out_piv = run_dir / "openloop_piv_test.png"

        def make_tree_frame(canopy_half_w: int, foliage_rgb: tuple[int, int, int]) -> np.ndarray:
            arr = np.full((720, 1280, 3), 255, dtype=np.uint8)
            yy, xx = np.ogrid[:720, :1280]
            canopy = ((xx - 640) / float(canopy_half_w)) ** 2 + ((yy - 320) / 225.0) ** 2 <= 1.0
            arr[canopy] = foliage_rgb
            # Woody bark trunk anchored cleanly at (640, 635)
            arr[480:636, 616:664] = (72, 54, 38)
            return arr

        ref_arr = make_tree_frame(260, (190, 148, 42))
        Image.fromarray(ref_arr, mode="RGB").save(ref_000_path)
        ref_w = pvp._measure_frame_fg_width_arr(ref_arr)

        drifted_arr = make_tree_frame(232, (162, 152, 74))
        lock_info = pvp._clean_video_frame_for_upload(
            drifted_arr, out_piv, plant_type="tree", ref_000_path=ref_000_path
        )
        self.assertTrue(lock_info["color_locked"])
        self.assertGreater(lock_info["sx_applied"], 1.0)

        with Image.open(out_piv) as piv_im:
            self.assertEqual(piv_im.size, (1280, 720))
            piv_rgb = np.array(piv_im.convert("RGB"), dtype=np.uint8)
        for corner in (piv_rgb[0, 0], piv_rgb[0, -1], piv_rgb[-1, 0], piv_rgb[-1, -1]):
            self.assertEqual(tuple(int(v) for v in corner), (255, 255, 255))

        fol_mask = bvta.extract_foliage_pigment_mask(piv_rgb)
        rg_diff = float(piv_rgb[fol_mask, 0].mean() - piv_rgb[fol_mask, 1].mean())
        self.assertGreaterEqual(rg_diff, 28.0)
        self.assertGreaterEqual(pvp._measure_frame_fg_width_arr(piv_rgb), int(0.96 * ref_w))

        # Bidirectional width clamping on an over-wide splay frame (~580px > ref_w)
        out_splay_piv = run_dir / "openloop_piv_splay_test.png"
        splay_arr = make_tree_frame(290, (190, 148, 42))
        splay_info = pvp._clean_video_frame_for_upload(
            splay_arr, out_splay_piv, plant_type="tree", ref_000_path=ref_000_path
        )
        self.assertLess(splay_info["sx_applied"], 1.0)
        with Image.open(out_splay_piv) as sp_im:
            sp_rgb = np.array(sp_im.convert("RGB"), dtype=np.uint8)
        self.assertLessEqual(pvp._measure_frame_fg_width_arr(sp_rgb), int(1.03 * ref_w))

        # Verify is_closure=True triggers hybrid flow + convergence sampling
        xs_c = np.arange(380, 900, dtype=np.float32)

        def render_clos(t: int) -> np.ndarray:
            arr = make_tree_frame(260, (190, 148, 42))
            if t < 18:
                phase = t * 0.12
                band = (85 + 65 * np.sin((xs_c - 640.0) * 0.08 + phase)).astype(np.uint8)
                arr[150:420, 380:900, 0] = np.clip(band + 45, 0, 255)
                arr[150:420, 380:900, 1] = band
            else:
                phase = 17 * 0.12
                band = (85 + 65 * np.sin((xs_c - 640.0) * 0.08 + phase)).astype(np.uint8)
                arr[150:420, 380:900, 0] = np.clip(band + 45, 0, 255)
                arr[150:420, 380:900, 1] = band
                arr[210 + (t - 18) * 2 : 340, 560:720] = (175, 140, 42)
            return arr

        clos_frames = np.stack([render_clos(t) for t in range(32)], axis=0)
        clos_idx, clos_st = bvta._sample_segment_indices(clos_frames, 9, "arclength", is_closure=True)
        self.assertEqual(clos_st["sampling_metric"], "hybrid_closure_flow_l1")
        self.assertEqual(len(clos_idx), 9)
        self.assertEqual(clos_idx, sorted(set(clos_idx)))

        seg1 = run_dir / "openloop_prefix.mp4"
        seg2 = run_dir / "openloop_close.mp4"
        frames_a = np.stack([make_tree_frame(260 - (i % 3) * 4, (190, 148, 42)) for i in range(24)], axis=0)
        frames_b = np.stack([make_tree_frame(234 + (i % 3) * 4, (164, 150, 70)) for i in range(24)], axis=0)
        fake_iio_v3 = SimpleNamespace(imread=lambda p, plugin=None: frames_a if "prefix" in str(p) else frames_b)
        fake_iio = SimpleNamespace(v3=fake_iio_v3)
        atlas_dir = self.lab_dir / "plant_8001_openlock_video36"
        with mock.patch.dict(sys.modules, {"imageio": fake_iio, "imageio.v3": fake_iio_v3}):
            meta = bvta.build_video_atlas(
                input_mp4=seg1,
                out_dir=atlas_dir,
                frame_count=36,
                sampling="linear",
                stitch_segments=[seg1, seg2],
                segment_frame_counts=[18, 18],
                plant_id="plant_8001",
                plant_type="tree",
                published=False,
                harmonize_openloop=True,
            )
        self.assertTrue(meta["harmonize_openloop"])
        self.assertIn("phase_shift_frames", meta)
        self.assertGreaterEqual(meta["phase_shift_frames"], 0)
        with Image.open(atlas_dir / "atlas_36.webp") as aim:
            self.assertEqual(aim.size, (1320, 1320))
            self.assertEqual(aim.mode, "RGBA")

    def test_auto_key_mode_branch_holes_vs_white_petals(self):
        # 1) Tree with enclosed pure-white gaps (~3% inside dark branches) must resolve to pockets
        tree = np.full((256, 256, 4), (255, 255, 255, 0), dtype=np.uint8)
        yy, xx = np.ogrid[:256, :256]
        in_canopy = ((xx - 128) ** 2 + (yy - 128) ** 2) <= 92**2
        tree[in_canopy] = (182, 146, 44, 255)
        # Draw dark branch rings enclosing a pure-white background pocket (30x30px = ~3.4% of opaque canopy)
        tree[90:136, 105:151] = (55, 42, 30, 255)
        tree[98:128, 113:143] = (255, 255, 255, 255)
        km_tree, ratio_tree = pvp._detect_auto_key_mode(Image.fromarray(tree, mode="RGBA"))
        self.assertEqual(km_tree, "pockets")
        self.assertLess(ratio_tree, 0.015)

        # 2) Flower with bright creamy-white petals ringed by luminous petals must preserve strict_pockets
        flower = np.full((256, 256, 4), (255, 255, 255, 0), dtype=np.uint8)
        flower[in_canopy] = (46, 115, 58, 255)
        petal_circle = ((xx - 128) ** 2 + (yy - 108) ** 2) <= 44**2
        flower[petal_circle] = (244, 243, 238, 255)
        km_flw, ratio_flw = pvp._detect_auto_key_mode(Image.fromarray(flower, mode="RGBA"))
        self.assertEqual(km_flw, "strict_pockets")
        self.assertGreaterEqual(ratio_flw, 0.015)

        # 3) key_white_background_rgba(..., key_mode="pockets") must strip outer RGB=(216,218,214) ghost halo to alpha=0
        halo_rgb = np.full((256, 256, 3), 255, dtype=np.uint8)
        halo_rgb[((xx - 128) ** 2 + (yy - 128) ** 2) <= 72**2] = (182, 146, 44)
        outer_halo = (((xx - 128) ** 2 + (yy - 128) ** 2) > 72**2) & (((xx - 128) ** 2 + (yy - 128) ** 2) <= 76**2)
        halo_rgb[outer_halo] = (216, 218, 214)
        keyed = bvta.key_white_background_rgba(halo_rgb, key_mode="pockets")
        self.assertEqual(int(keyed[outer_halo, 3].max()), 0)

    def test_cap_interior_index_gaps_smooths_jump_without_touching_dead_zone(self):
        indices = [0, 9, 13, 17, 20, 27, 31, 35]
        w_ang = np.zeros(36, dtype=np.float64)
        w_ang[9:] = 3.0
        capped = bvta._cap_interior_index_gaps(indices, w_ang, max_gap_mult=1.22)
        self.assertEqual([k for k in capped if k < 9], [0])
        self.assertEqual(capped[0], 0)
        self.assertEqual(capped[-1], 35)
        self.assertEqual(capped, sorted(set(capped)))
        interior_gaps = [capped[i + 1] - capped[i] for i in range(1, len(capped) - 1)]
        self.assertLessEqual(max(interior_gaps), 5)

    def test_closure_sampling_preserves_continuous_frames_and_unmixes_tinted_halo(self):
        from scipy import ndimage

        xs_c = np.arange(380, 900, dtype=np.float32)
        frames = []
        for t in range(48):
            arr = np.full((720, 1280, 3), 255, dtype=np.uint8)
            yy, xx = np.ogrid[:720, :1280]
            canopy = ((xx - 640) / 260.0) ** 2 + ((yy - 320) / 225.0) ** 2 <= 1.0
            arr[canopy] = (190, 148, 42)
            band = (85 + 75 * np.sin((xs_c - 640.0) * 0.65 + t * 0.35)).astype(np.uint8)
            arr[170:440, 380:900, 0] = np.clip(band + 45, 0, 255)
            arr[170:440, 380:900, 1] = band
            arr[480:636, 616:664] = (72, 54, 38)
            if 22 <= t <= 27:
                # Even during mid-clip softness, continuous frames must NOT be skipped with a huge multi-frame gap
                arr[150:480, 360:920] = ndimage.gaussian_filter(
                    arr[150:480, 360:920], sigma=(5.0, 5.0, 0.0)
                )
            frames.append(arr)
        frames_arr = np.stack(frames, axis=0)
        clos_idx, clos_st = bvta._sample_segment_indices(frames_arr, 9, "arclength", is_closure=True)
        self.assertEqual(clos_st["sampling_metric"], "hybrid_closure_flow_l1")
        self.assertEqual(len(clos_idx), 9)
        self.assertEqual(clos_idx, sorted(set(clos_idx)))
        max_gap = max(clos_idx[i + 1] - clos_idx[i] for i in range(len(clos_idx) - 1))
        self.assertLessEqual(max_gap, 7)

        # Verify Color Unmixing clears faint cream-yellow fading halo RGB=(242, 232, 185) & neutral gray=(216, 218, 214)
        halo_rgb = np.full((256, 256, 3), 255, dtype=np.uint8)
        yy2, xx2 = np.ogrid[:256, :256]
        dist = np.hypot(xx2 - 128, yy2 - 128)
        core = dist <= 64.0
        cream_ghost = (dist > 64.0) & (dist <= 68.0)
        neutral_halo = (dist > 68.0) & (dist <= 71.0)
        halo_rgb[core] = (190, 148, 42)
        halo_rgb[cream_ghost] = (242, 232, 185)
        halo_rgb[neutral_halo] = (216, 218, 214)
        keyed = bvta.key_white_background_rgba(halo_rgb, key_mode="pockets")
        self.assertEqual(int(keyed[neutral_halo, 3].max()), 0)
        self.assertLess(int(keyed[cream_ghost, 3].max()), 100)
        # Unmixed translucent foliage retains golden hue instead of chalky white (R,G >> B)
        unmix_r = float(keyed[cream_ghost, 0].mean())
        unmix_b = float(keyed[cream_ghost, 2].mean())
        self.assertGreater(unmix_r - unmix_b, 80.0)

    def test_resolve_cell_anchor_y_eliminates_below_root_shrink_deadzone(self):
        # Clean grounded plants (<= 8px below root at 440px) keep exact default anchor [424]
        anchor_clean, ep, _ = bvta._resolve_cell_anchor_y(
            cell_size=440,
            max_above_raw=418.0,
            max_below_raw=8.48,
            const_crown_h=418.0,
            target_crown_h=376.0,
        )
        self.assertEqual(anchor_clean, 424)
        self.assertEqual(ep, 8)

        # Dead-zone case (8px < est_below <= 12px, e.g. ginkgo side roots 10.2..12.9px):
        # lifts anchor minimally so bottom_allow >= 1.0 without shrinking tree height below 376px
        for raw_below in (10.21, 11.75, 12.93):
            anchor_y, ep, _ = bvta._resolve_cell_anchor_y(
                cell_size=440,
                max_above_raw=420.0,
                max_below_raw=raw_below,
                const_crown_h=420.0,
                target_crown_h=376.0,
            )
            des_s = 376.0 / 420.0
            bottom_allow = float(440 - ep - anchor_y) / raw_below
            top_allow = float(anchor_y - ep) / 420.0
            self.assertGreaterEqual(bottom_allow / des_s, 1.0)
            self.assertGreaterEqual(top_allow / des_s, 1.0)
            self.assertGreaterEqual(anchor_y, 416)

        # Deep hanging foliage (> avail_h) proportions vertical margin cleanly inside [0.76*440, 424]
        anchor_hang, _, _ = bvta._resolve_cell_anchor_y(
            cell_size=440,
            max_above_raw=376.0,
            max_below_raw=80.0,
            const_crown_h=420.0,
            target_crown_h=376.0,
        )
        self.assertTrue(int(440 * 0.76) <= anchor_hang < 410)


if __name__ == "__main__":
    unittest.main(verbosity=2)
