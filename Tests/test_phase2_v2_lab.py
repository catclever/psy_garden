#!/usr/bin/env python3
"""Unit tests for Task #065 Phase 2 V2 dataset catalog and Wan2.1 BF16 trainer/inference CLI builders."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAB_DIR = ROOT / "tools" / "turntable_model_lab"
if str(LAB_DIR) not in sys.path:
    sys.path.insert(0, str(LAB_DIR))

import phase2_train_wan21_lora as p2  # noqa: E402
import phase2_v2_build_dataset as p2d  # noqa: E402


class TestPhase2V2Lab(unittest.TestCase):
    def test_v2_catalog_balanced_and_decoupled(self) -> None:
        ok, errs = p2d.validate_v2_catalog(ROOT / "tools" / "turntable_model_lab" / "phase1_textures")
        self.assertTrue(ok, f"Catalog validation errors: {errs}")
        self.assertIn("diffusers==0.33.1", p2.PINNED_PIP_PACKAGES)
        self.assertEqual(len(p2d.V2_CATALOG), 60)
        captions = {p2d.build_v2_caption(s["species_desc"], i) for i, s in enumerate(p2d.V2_CATALOG)}
        self.assertEqual(len(captions), 60)
        for cap in captions:
            self.assertNotIn("3d_npr_render", cap)
            self.assertIn("psygarden_orbit360cw", cap)

    def test_v2_train_and_infer_bf16_commands(self) -> None:
        train_flags = {"--sdpa", "--fp8_base", "--blocks_to_swap", "--max_train_steps"}
        weights = {
            "dit": "/m/wan_bf16.safetensors",
            "vae": "/m/vae.safetensors",
            "t5": "/m/t5.pth",
            "clip": "/m/clip.pth",
        }
        cmd, swap = p2.build_train_command(
            venv_acc=Path("/venv/bin/accelerate"),
            train_script=Path("/m/wan_train_network.py"),
            train_flags=train_flags,
            weights=weights,
            dataset_toml=Path("/d/dataset.toml"),
            lora_dir=Path("/out/lora"),
            network_module="networks.lora_wan",
            vram_gb=40.0,
            output_name="psygarden_orbit360cw_v2",
            epochs=25,
            save_every_n_epochs=5,
            dim=32,
            alpha=32,
            lr=2e-4,
            warmup_steps=60,
            flow_shift=3.0,
            dit_precision="bf16",
            train_fp8_base=False,
        )
        self.assertEqual(swap, 20)
        self.assertNotIn("--fp8_base", cmd)
        self.assertIn("3.0", cmd)
        self.assertIn("psygarden_orbit360cw_v2", cmd)

        gen_flags = {"--image_path", "--negative_prompt", "--lora_weight", "--lora_multiplier", "--attn_mode", "--fp8", "--blocks_to_swap"}
        icmd = p2.build_infer_command(
            venv_py=Path("/venv/bin/python"),
            gen_script=Path("/m/wan_generate_video.py"),
            gen_flags=gen_flags,
            weights=weights,
            lora_ckpt=Path("/out/lora/psygarden_orbit360cw_v2.safetensors"),
            image_path=Path("/d/test/plant_0134.png"),
            prompt=p2.build_blind_prompt("plant_0134"),
            save_target=Path("/out/ep25_plant_0134.mp4"),
            vram_gb=40.0,
            neg_prompt=p2.CLEAN_V2_NEG_PROMPT,
            frames=49,
            guidance_scale=6.0,
            flow_shift=3.0,
            lora_multiplier=1.0,
            dit_precision="bf16",
        )
        self.assertNotIn("--fp8", icmd)
        self.assertNotIn("3d_npr_render", p2.CLEAN_V2_NEG_PROMPT)
        self.assertIn("8", icmd)

    def test_patch_musubi_bf16_lora_memory_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td)
            model_p = mroot / "src" / "musubi_tuner" / "wan" / "modules" / "model.py"
            lora_p = mroot / "src" / "musubi_tuner" / "utils" / "lora_utils.py"
            model_p.parent.mkdir(parents=True)
            lora_p.parent.mkdir(parents=True)
            model_p.write_text(
                "    sd = load_safetensors_with_lora_and_fp8(\n"
                "        model_files=dit_path,\n"
                "        lora_weights_list=lora_weights_list,\n"
                "        lora_multipliers=lora_multipliers,\n"
                "        fp8_optimization=fp8_scaled,\n"
                "        calc_device=device,\n"
                "        move_to_device=(loading_device == device),\n"
                "    )\n"
                "    info = model.load_state_dict(sd, strict=True, assign=True)\n",
                encoding="utf-8",
            )
            lora_p.write_text(
                "            if not keep_on_calc_device and original_device != calc_device:\n"
                "                model_weight = model_weight.to(original_device)  # move back to original device\n",
                encoding="utf-8",
            )
            st1 = p2.patch_musubi_bf16_lora_memory(mroot)
            self.assertEqual(st1, {"model_py": "patched", "lora_utils_py": "patched"})
            self.assertIn("dit_weight_dtype=dit_weight_dtype,", model_p.read_text(encoding="utf-8"))
            self.assertIn("del sd", model_p.read_text(encoding="utf-8"))
            self.assertIn("model_weight.to(dit_weight_dtype)", lora_p.read_text(encoding="utf-8"))

            st2 = p2.patch_musubi_bf16_lora_memory(mroot)
            self.assertEqual(st2, {"model_py": "already_patched", "lora_utils_py": "already_patched"})


if __name__ == "__main__":
    unittest.main()
