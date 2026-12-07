# 3D Image-to-GLB Experiment Archive (Deprecated for Foliage)

Archived on **2026-12-01** after the 4-engine single-image-to-3D bake-off (`TRELLIS v1`, `Hunyuan3D-2.1`, `Step1X-3D`, `TRELLIS.2`) on `plant_0050` (Golden Barrel Cactus) and `plant_0134` (Ginkgo Tree).

## Archived Scripts
- [`render_glb_turntable.py`](render_glb_turntable.py) — C99 Studio HBAO / Unlit 36-frame GLB turntable renderer (`440px` `atlas_36.webp`).
- [`colab_gpu_probe.py`](colab_gpu_probe.py) — Zero-CU Colab GPU availability probe (`A100-HighRAM` / `A100-Std` / `L4`).
- [`colab_runners/`](colab_runners/) — Google Colab bake-off bootstrap, CUDA 12.4 toolchain setup, and per-model runner scripts (`TRELLIS v1`, `Hunyuan3D-2.1`, `Step1X-3D`).

## Summary Verdict
- **Fine-leaf / hand-drawn ink-outlined trees & herbs**: Single-image 3D mesh generators fail systematically (clay clumps, confetti tearing, or PS2 cross-billboard planes). Production uses **`Openloop Video 36F`** (`440px` unified HD spec).
- **Compact solid cacti/succulents**: `Hunyuan3D-2.1` (zero-gate, Colab L4 `13.7GB` peak) remains a viable optional fallback.
- Raw `.glb` outputs, metrics JSONs, and `440px` bake-off renders remain under `tools/candidates/glb_lab/`.
