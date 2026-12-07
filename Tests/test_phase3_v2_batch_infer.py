import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "turntable_model_lab"))
import phase3_v2_batch_infer as p3


class TestPhase3V2BatchInfer(unittest.TestCase):
    def test_v2_prompt_has_no_negative_style_entanglement(self) -> None:
        prompt = p3.build_v2_prompt("a crisp botanical test shrub")
        self.assertIn("psygarden_orbit360cw", prompt)
        self.assertNotIn("3d_npr_render", prompt)
        self.assertNotIn("3d_npr_render", p3.CLEAN_V2_NEG_PROMPT)
        self.assertIn("flowerpot", p3.CLEAN_V2_NEG_PROMPT)

    def test_select_bf16_blocks_to_swap(self) -> None:
        self.assertEqual(p3.select_bf16_infer_blocks_to_swap(22.5), 24)
        self.assertEqual(p3.select_bf16_infer_blocks_to_swap(39.6), 8)
        self.assertEqual(p3.select_bf16_infer_blocks_to_swap(79.6), 0)

    def test_prepare_local_bundle_outputs_pure_white_512_rgb(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            runs_root = root / "runs"
            bundle_dir = root / "bundle"
            tar_path = root / "bundle.tar.gz"
            (runs_root / "plant_0014").mkdir(parents=True)
            sample = Image.new("RGBA", (1024, 1024), (255, 255, 255, 0))
            sample.paste((40, 120, 60, 255), (300, 300, 700, 800))
            sample.save(runs_root / "plant_0014" / "ref_000_sq.png")

            subset = (p3.PHASE3_SPECIES[0],)
            info = p3.prepare_local_bundle(
                runs_root=runs_root,
                bundle_dir=bundle_dir,
                tar_path=tar_path,
                size=512,
                species=subset,
            )
            self.assertEqual(info["count"], 1)
            self.assertTrue(tar_path.is_file())

            out_im = Image.open(bundle_dir / "images" / "plant_0014.png")
            self.assertEqual(out_im.mode, "RGB")
            self.assertEqual(out_im.size, (512, 512))
            self.assertEqual(out_im.getpixel((0, 0)), (255, 255, 255))

            jobs = json.loads((bundle_dir / "jobs.json").read_text(encoding="utf-8"))
            self.assertEqual(jobs["lora_sha256"], p3.EP20_LORA_SHA256)
            self.assertEqual(jobs["jobs"][0]["frames"], 49)
            self.assertEqual(jobs["jobs"][0]["flow_shift"], 3.0)

    def test_pipeline_cli_accepts_sampling_linear(self) -> None:
        pipeline_src = (
            Path(__file__).resolve().parents[1] / "tools" / "plant_video36_pipeline.py"
        ).read_text(encoding="utf-8")
        self.assertIn('"--sampling", choices=["arclength", "linear"]', pipeline_src)
        self.assertIn('sampling=sampling_mode', pipeline_src)

    def test_detect_basal_core_root_ignores_top_outliers(self) -> None:
        import numpy as np

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import build_video_turntable_atlas as bva

        rgba = np.zeros((200, 200, 4), dtype=np.uint8)
        # Wide crown offset right, dense basal cluster centered at x=90
        rgba[20:100, 120:180] = (60, 130, 60, 255)
        rgba[140:185, 80:101] = (90, 70, 50, 255)
        rx, ry = bva._detect_basal_core_root(rgba)
        self.assertGreaterEqual(rx, 85.0)
        self.assertLessEqual(rx, 95.0)
        self.assertGreaterEqual(ry, 180.0)

    def test_legacy5_profile_prompts_and_ids(self) -> None:
        species = p3.SPECIES_PROFILES["legacy5"]
        self.assertEqual(
            [s["plant_id"] for s in species],
            ["plant_0000", "plant_0003", "plant_0005", "plant_0013", "plant_0054"],
        )
        for s in species:
            prompt = p3.build_v2_prompt(s["desc"])
            self.assertIn("psygarden_orbit360cw", prompt)
            self.assertNotIn("3d_npr_render", prompt)

    def test_unknown_plant_id_raises_before_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lora_p = root / p3.EP20_LORA_FILENAME
            lora_p.write_bytes(b"wrong")
            with self.assertRaises(RuntimeError):
                p3.run_remote_batch(
                    bundle_dir=root,
                    lora_path=lora_p,
                    out_dir=root / "out",
                    only_plant_ids=["plant_9999"],
                )


if __name__ == "__main__":
    unittest.main()
