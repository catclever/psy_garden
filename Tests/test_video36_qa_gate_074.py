#!/usr/bin/env python3
"""Unit tests for Task #074: 3-Stage Video36 QA Gate, pipeline hooks, and dynamic batch triage."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import imageio.v3 as iio
import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
LAB_DIR = TOOLS_DIR / "turntable_model_lab"
for _p in (str(TOOLS_DIR), str(LAB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import phase3_v2_batch_infer as p3  # noqa: E402
import video36_qa_gate as qa  # noqa: E402


def _make_turntable_frames(
    n_frames: int = 49,
    size: int = 256,
    bg_rgb: tuple[int, int, int] = (255, 255, 255),
    mode: str = "smooth_cw",
) -> np.ndarray:
    """Synthesize deterministic pure-numpy 49-frame turntable plant animations."""
    yy, xx = np.mgrid[0:size, 0:size]
    cy = size * 0.52
    cx = size * 0.50
    ry = size * 0.36
    rx = size * 0.28

    # High-contrast periodic botanical stripe texture inside an elliptical canopy
    frames = np.empty((n_frames, size, size, 3), dtype=np.uint8)
    period = 48.0  # pixel period matching full 360-deg revolution across n_frames - 1

    for i in range(n_frames):
        frame = np.empty((size, size, 3), dtype=np.uint8)
        frame[:, :, 0] = bg_rgb[0]
        frame[:, :, 1] = bg_rgb[1]
        frame[:, :, 2] = bg_rgb[2]

        t = float(i) / float(max(n_frames - 1, 1))
        cur_cx = cx
        if mode == "smooth_cw":
            # Front texture moves right-to-left (negative dx) by 2*period for crisp flow
            phase = +2.0 * period * t
        elif mode == "static":
            phase = 0.0
        elif mode == "ping_pong":
            # First half moves right-to-left (dx < 0), second half reverses left-to-right (dx > 0)
            if t <= 0.5:
                phase = +3.0 * period * (t * 2.0)
            else:
                phase = +3.0 * period * ((1.0 - t) * 2.0)
        elif mode == "open_loop":
            phase = +2.0 * period * t
            cur_cx = (size * 0.30) + (size * 0.40) * t
        else:
            phase = +2.0 * period * t

        ell = (((yy - cy) / ry) ** 2 + ((xx - cur_cx) / rx) ** 2) <= 1.0
        # Add sturdy stem at base
        stem = (np.abs(xx - cur_cx) <= size * 0.04) & (yy >= int(cy + ry * 0.65)) & (yy <= int(size * 0.91))
        mask = ell | stem

        # Periodic leaf rib texture (period=24px so phase shift by integer*period closes 0..N-1 seamlessly)
        u = (xx.astype(np.float32) + phase) * (2.0 * np.pi / 24.0)
        v = yy.astype(np.float32) * (2.0 * np.pi / 32.0)
        wave = np.sin(u) * 0.65 + np.cos(2.0 * u + 0.5 * v) * 0.35

        r_val = np.clip(45.0 + 35.0 * wave, 12.0, 120.0).astype(np.uint8)
        g_val = np.clip(115.0 + 65.0 * wave, 35.0, 195.0).astype(np.uint8)
        b_val = np.clip(50.0 + 30.0 * wave, 15.0, 115.0).astype(np.uint8)

        frame[:, :, 0] = np.where(mask, r_val, frame[:, :, 0])
        frame[:, :, 1] = np.where(mask, g_val, frame[:, :, 1])
        frame[:, :, 2] = np.where(mask, b_val, frame[:, :, 2])
        frames[i] = frame

    return frames


def _write_mp4(path: Path, frames: np.ndarray, fps: int = 16) -> Path:
    iio.imwrite(str(path), frames, fps=fps, plugin="FFMPEG")
    return path


class TestVideo36QAGate074(unittest.TestCase):
    # ---- Gate 1: Input Image & Prompt ----
    def test_gate1_valid_white_plant_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "ref_000_sq.png"
            im = Image.new("RGB", (512, 512), (255, 255, 255))
            im.paste((42, 115, 52), (140, 70, 372, 440))
            im.save(img_p)

            res = qa.evaluate_input_gate(
                img_p,
                prompt=p3.build_v2_prompt("a lush botanical shrub"),
                neg_prompt=p3.CLEAN_V2_NEG_PROMPT,
            )
            self.assertEqual(res["status"], "PASS", res)
            self.assertEqual(res["failures"], [])
            self.assertEqual(res["warnings"], [])
            self.assertFalse(res["metrics"]["has_light_blossoms"])

    def test_gate1_gray_background_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "gray_bg.png"
            im = Image.new("RGB", (512, 512), (210, 210, 210))
            im.paste((40, 110, 50), (140, 70, 372, 440))
            im.save(img_p)

            res = qa.evaluate_input_gate(img_p)
            self.assertEqual(res["status"], "FAIL")
            self.assertIn("non_white_background", res["failures"])

    def test_gate1_clipped_border_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "clipped.png"
            im = Image.new("RGB", (512, 512), (255, 255, 255))
            # Touches top border (y=0) -> border_margin_min == 0.0 < 0.02
            im.paste((40, 110, 50), (150, 0, 360, 360))
            im.save(img_p)

            res = qa.evaluate_input_gate(img_p)
            self.assertEqual(res["status"], "FAIL")
            self.assertIn("border_clipped", res["failures"])

    def test_gate1_entangled_style_token_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "ok.png"
            im = Image.new("RGB", (512, 512), (255, 255, 255))
            im.paste((40, 110, 50), (140, 70, 372, 440))
            im.save(img_p)

            res_pos = qa.evaluate_input_gate(img_p, prompt="3d_npr_render botanical shrub")
            self.assertEqual(res_pos["status"], "FAIL")
            self.assertIn("entangled_style_token", res_pos["failures"])

            res_neg = qa.evaluate_input_gate(img_p, prompt="botanical shrub", neg_prompt="blurry, 3d_npr_render")
            self.assertEqual(res_neg["status"], "FAIL")
            self.assertIn("entangled_style_token", res_neg["failures"])

    def test_gate1_light_blossom_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "white_blossoms.png"
            im = Image.new("RGB", (512, 512), (255, 255, 255))
            # Dark green foliage base
            im.paste((38, 108, 45), (140, 70, 372, 440))
            # Creamy-white blossoms (lum=236, chroma=8 -> inside [210, 252) and chroma <= 35)
            im.paste((240, 236, 232), (160, 90, 350, 220))
            im.save(img_p)

            res = qa.evaluate_input_gate(img_p)
            self.assertEqual(res["status"], "PASS", res)
            self.assertTrue(res["metrics"]["has_light_blossoms"])
            self.assertGreaterEqual(res["metrics"]["light_blossom_ratio"], 0.08)

    # ---- Gate 2: Generated Video ----
    def test_gate2_smooth_49f_rotating_plant_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp4_p = _write_mp4(Path(td) / "smooth.mp4", _make_turntable_frames(mode="smooth_cw"))
            res = qa.evaluate_video_gate(mp4_p, plant_type="shrub")
            self.assertEqual(res["status"], "PASS", res)
            self.assertEqual(res["failures"], [])
            self.assertEqual(res["direction_hint"], "cw")
            self.assertGreaterEqual(res["metrics"]["loop_closure_iou"], 0.90)

    def test_gate2_static_frozen_video_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp4_p = _write_mp4(Path(td) / "static.mp4", _make_turntable_frames(mode="static"))
            res = qa.evaluate_video_gate(mp4_p)
            self.assertEqual(res["status"], "FAIL")
            self.assertIn("static_or_frozen_video", res["failures"])

    def test_gate2_color_cast_green_corners_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            frames = _make_turntable_frames(bg_rgb=(215, 252, 215), mode="smooth_cw")
            mp4_p = _write_mp4(Path(td) / "green_cast.mp4", frames)
            res = qa.evaluate_video_gate(mp4_p)
            self.assertEqual(res["status"], "FAIL")
            self.assertIn("bg_color_cast", res["failures"])

    def test_gate2_ping_pong_180_reversal_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp4_p = _write_mp4(Path(td) / "ping_pong.mp4", _make_turntable_frames(mode="ping_pong"))
            res = qa.evaluate_video_gate(mp4_p)
            self.assertEqual(res["status"], "FAIL")
            self.assertIn("ping_pong_reversal_180", res["failures"])

    def test_gate2_open_loop_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp4_p = _write_mp4(Path(td) / "open_loop.mp4", _make_turntable_frames(mode="open_loop"))
            res = qa.evaluate_video_gate(mp4_p)
            self.assertEqual(res["status"], "FAIL")
            self.assertIn("open_loop_mismatch", res["failures"])

    # ---- Gate 3: Key-Mode Puncture Detector ----
    def test_gate3_choose_key_mode_dark_green_with_pockets(self) -> None:
        frame = np.full((256, 256, 3), 255, dtype=np.uint8)
        # Solid dark-green canopy with two small trapped white background pockets between branches
        frame[40:220, 56:200] = (35, 95, 42)
        frame[90:102, 95:107] = (255, 255, 255)
        frame[130:142, 145:157] = (255, 255, 255)
        frames = np.stack([frame] * 4, axis=0)

        res = qa.choose_best_key_mode(frames)
        self.assertEqual(res["recommended_key_mode"], "pockets", res)
        self.assertFalse(res["petal_puncture_detected"])
        self.assertLessEqual(res["drop_pct"], 3.5)

    def test_gate3_choose_key_mode_creamy_white_petals_uses_strict_pockets(self) -> None:
        frame = np.full((256, 256, 3), 255, dtype=np.uint8)
        # Dark-green foliage frame surrounding large creamy-white blossoms (d_white ~ 32 <= 40)
        frame[36:220, 48:208] = (38, 102, 44)
        # Creamy-white petals enclosed inside foliage (eaten by `pockets`, preserved by `strict_pockets`)
        frame[60:170, 74:182] = (240, 238, 232)
        frames = np.stack([frame] * 4, axis=0)

        res = qa.choose_best_key_mode(frames)
        self.assertTrue(res["petal_puncture_detected"], res)
        self.assertEqual(res["recommended_key_mode"], "strict_pockets")
        self.assertGreater(res["drop_pct"], 3.5)

    # ---- Gate 3: Full Atlas Audit ----
    def test_gate3_atlas_220px_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "plant_0177_video36"
            pdir.mkdir()
            (pdir / "metadata.json").write_text(
                json.dumps(
                    {
                        "plant_id": "plant_0177",
                        "plant_type": "flower",
                        "cell_w": 220,
                        "cell_h": 220,
                        "cut_spike_ratio": 1.2,
                        "key_mode": "border_only",
                        "pivot_tracking": {
                            "rx_med_err_px": 2.0,
                            "ry_med_err_px": 1.2,
                            "max_below_root_px": 10.0,
                            "rx_amp_px": 2.5,
                        },
                    }
                ),
                encoding="utf-8",
            )
            res = qa.evaluate_atlas_gate(pdir, write_metadata=False)
            self.assertEqual(res["status"], "FAIL")
            self.assertIn("legacy_low_res_220px", res["failures"])

    def test_gate3_atlas_440px_clean_passes_and_writes_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "plant_0099_video36"
            pdir.mkdir()
            meta_p = pdir / "metadata.json"
            meta_p.write_text(
                json.dumps(
                    {
                        "plant_id": "plant_0099",
                        "plant_type": "flower",
                        "cell_w": 440,
                        "cell_h": 440,
                        "cut_spike_ratio": 1.25,
                        "key_mode": "pockets",
                        "pivot_tracking": {
                            "rx_med_err_px": 2.1,
                            "ry_med_err_px": 1.4,
                            "max_below_root_px": 14.0,
                            "rx_amp_px": 3.0,
                        },
                    }
                ),
                encoding="utf-8",
            )
            res = qa.evaluate_atlas_gate(pdir, write_metadata=True)
            self.assertEqual(res["status"], "PASS", res)
            self.assertEqual(res["version"], 1)

            reloaded = json.loads(meta_p.read_text(encoding="utf-8"))
            self.assertIn("qa_gate", reloaded)
            self.assertEqual(reloaded["qa_gate"]["status"], "PASS")

    def test_gate3_atlas_high_rx_drift_warns_and_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "plant_0005_video36"
            pdir.mkdir()
            meta_p = pdir / "metadata.json"

            base = {
                "plant_id": "plant_0005",
                "plant_type": "tree",
                "cell_w": 440,
                "cell_h": 440,
                "cut_spike_ratio": 1.15,
                "key_mode": "pockets",
                "pivot_tracking": {
                    "rx_med_err_px": 7.4,
                    "ry_med_err_px": 1.0,
                    "max_below_root_px": 10.0,
                    "rx_amp_px": 4.0,
                },
            }
            meta_p.write_text(json.dumps(base), encoding="utf-8")
            res_warn = qa.evaluate_atlas_gate(pdir, write_metadata=False)
            self.assertEqual(res_warn["status"], "WARN")
            self.assertIn("root_rx_drift", res_warn["warnings"])

            base["pivot_tracking"]["rx_med_err_px"] = 13.5
            meta_p.write_text(json.dumps(base), encoding="utf-8")
            res_fail = qa.evaluate_atlas_gate(pdir, write_metadata=False)
            self.assertEqual(res_fail["status"], "FAIL")
            self.assertIn("root_rx_drift", res_fail["failures"])

            # Constant-pivot lock (rx_amp_px == 0.0) tolerates raw calibrator spread
            base["pivot_tracking"]["rx_amp_px"] = 0.0
            base["pivot_tracking"]["rx_med_err_px"] = 15.0
            meta_p.write_text(json.dumps(base), encoding="utf-8")
            res_const = qa.evaluate_atlas_gate(pdir, write_metadata=False)
            self.assertEqual(res_const["status"], "PASS")

    def test_gate3_audit_all_counts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lab_root = Path(td) / "lab"
            runs_root = Path(td) / "runs"
            runs_root.mkdir()
            for pid, cell in (("plant_0101", 440), ("plant_0102", 220)):
                d = lab_root / f"{pid}_video36"
                d.mkdir(parents=True)
                (d / "metadata.json").write_text(
                    json.dumps(
                        {
                            "plant_id": pid,
                            "cell_w": cell,
                            "cell_h": cell,
                            "cut_spike_ratio": 1.1,
                            "pivot_tracking": {
                                "rx_med_err_px": 1.5,
                                "ry_med_err_px": 1.0,
                                "max_below_root_px": 5.0,
                                "rx_amp_px": 2.0,
                            },
                        }
                    ),
                    encoding="utf-8",
                )

            report = qa.audit_all_video36_assets(lab_root=lab_root, runs_root=runs_root, write_metadata=True)
            self.assertEqual(report["total"], 2)
            self.assertEqual(report["counts"]["PASS"], 1)
            self.assertEqual(report["counts"]["FAIL"], 1)

    # ---- Phase 3 Dynamic Manifest Specs & Gate 1 Bundle Integration ----
    def test_build_species_specs_from_manifest_clean_and_unentangled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_p = Path(td) / "manifest.json"
            manifest_p.write_text(
                json.dumps(
                    {
                        "plants": [
                            {
                                "name": "plant_0201",
                                "display_name": "山茶花",
                                "ai_analysis": {
                                    "zh_name": "山茶花",
                                    "scientific_name": "Camellia japonica",
                                    "plant_type": "shrub",
                                    "growth_habit": "bush",
                                    "brief": "常绿灌木，盛开洁白或粉红色花瓣，3d_npr_render flowerpot。",
                                },
                            },
                            {
                                "name": "plant_0202",
                                "display_name": "黑松",
                                "ai_analysis": {
                                    "zh_name": "黑松",
                                    "scientific_name": "Pinus thunbergii",
                                    "plant_type": "tree",
                                    "growth_habit": "canopy",
                                    "brief": "常绿乔木，针叶浓绿。",
                                },
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            specs = p3.build_species_specs_from_manifest(["plant_0201", "plant_0202"], manifest_path=manifest_p)
            self.assertEqual(len(specs), 2)
            self.assertEqual(specs[0]["plant_id"], "plant_0201")
            self.assertEqual(specs[0]["display_name"], "山茶花")
            self.assertEqual(specs[0]["plant_type"], "shrub")
            self.assertIn("Camellia japonica", specs[0]["desc"])
            for sp in specs:
                prompt = p3.build_v2_prompt(sp["desc"])
                self.assertNotIn("3d_npr_render", sp["desc"].lower())
                self.assertNotIn("flowerpot", sp["desc"].lower())
                self.assertNotIn("3d_npr_render", prompt.lower())
                self.assertIn("psygarden_orbit360cw", prompt)

    def test_prepare_local_bundle_enforces_gate1_fail_and_records_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            runs_root = root / "runs"
            (runs_root / "plant_0014").mkdir(parents=True)
            # Gray background should trigger Gate 1 FAIL
            bad = Image.new("RGB", (512, 512), (200, 200, 200))
            bad.paste((40, 120, 50), (140, 70, 370, 440))
            bad.save(runs_root / "plant_0014" / "ref_000_sq.png")

            subset = (p3.PHASE3_SPECIES[0],)
            with self.assertRaises(RuntimeError):
                p3.prepare_local_bundle(
                    runs_root=runs_root,
                    bundle_dir=root / "b_fail",
                    tar_path=root / "b_fail.tar.gz",
                    species=subset,
                )

            # With allow_gate_warn=True, proceeds and records input_gate in info & jobs.json
            info = p3.prepare_local_bundle(
                runs_root=runs_root,
                bundle_dir=root / "b_ok",
                tar_path=root / "b_ok.tar.gz",
                species=subset,
                allow_gate_warn=True,
            )
            self.assertIn("input_gate", info)
            self.assertEqual(info["input_gate"]["counts"]["FAIL"], 1)
            jobs = json.loads((root / "b_ok" / "jobs.json").read_text(encoding="utf-8"))
            self.assertEqual(jobs["input_gate"]["failed_plant_ids"], ["plant_0014"])


if __name__ == "__main__":
    unittest.main()
