import json
import os
import subprocess
import time
from pathlib import Path

t_start = time.perf_counter()
venv_py = "/content/venvs/trellis1/bin/python"
env = os.environ.copy()
env["CUDA_HOME"] = "/content/cuda124"
env["CUDA_PATH"] = "/content/cuda124"
env["PATH"] = f"/content/cuda124/bin:/content/venvs/trellis1/bin:{env.get('PATH', '')}"
env["LD_LIBRARY_PATH"] = f"/content/cuda124/lib:{env.get('LD_LIBRARY_PATH', '')}"
gpu_arch = Path("/content/gpu_arch.txt").read_text().strip() if Path("/content/gpu_arch.txt").exists() else "8.0"
env["TORCH_CUDA_ARCH_LIST"] = gpu_arch
env["MAX_JOBS"] = "8"
env["ATTN_BACKEND"] = "xformers"
env["SPCONV_ALGO"] = "native"


def sh(cmd, cwd=None):
    print("+", " ".join(cmd) if isinstance(cmd, list) else cmd, flush=True)
    subprocess.run(cmd, env=env, cwd=cwd, check=True)


if not Path(venv_py).exists():
    sh(["uv", "venv", "--python", "3.10", "/content/venvs/trellis1"])

sh(["uv", "pip", "install", "-p", venv_py, "pip", "setuptools", "wheel", "packaging", "ninja"])
sh([
    "uv", "pip", "install", "-p", venv_py,
    "torch==2.5.1", "torchvision==0.20.1", "xformers==0.0.28.post3",
    "--index-url", "https://download.pytorch.org/whl/cu124",
])
sh([
    "uv", "pip", "install", "-p", venv_py,
    "kaolin==0.17.0", "-f", "https://nvidia-kaolin.s3.us-east-2.amazonaws.com/torch-2.5.1_cu124.html",
])
sh([
    "uv", "pip", "install", "-p", venv_py,
    "spconv-cu120", "pillow", "imageio", "imageio-ffmpeg", "tqdm", "easydict",
    "opencv-python-headless", "scipy", "rembg", "onnxruntime-gpu", "trimesh",
    "open3d", "xatlas", "pyvista", "pymeshfix", "igraph", "transformers",
    "huggingface_hub", "numpy<2",
    "git+https://github.com/EasternJournalist/utils3d.git@9a4eb15e4021b67b12c460c7057d642626897ec8",
])

ext_root = Path("/tmp/ext_trellis1")
ext_root.mkdir(parents=True, exist_ok=True)
if not (ext_root / "nvdiffrast").exists():
    sh(["git", "clone", "--depth", "1", "https://github.com/NVlabs/nvdiffrast.git", str(ext_root / "nvdiffrast")])
sh(["uv", "pip", "install", "-p", venv_py, "--no-build-isolation", str(ext_root / "nvdiffrast")])

if not (ext_root / "diffoctreerast").exists():
    sh(["git", "clone", "--depth", "1", "--recurse-submodules", "https://github.com/JeffreyXiang/diffoctreerast.git", str(ext_root / "diffoctreerast")])
sh(["uv", "pip", "install", "-p", venv_py, "--no-build-isolation", str(ext_root / "diffoctreerast")])

if not (ext_root / "mip-splatting").exists():
    sh(["git", "clone", "--depth", "1", "https://github.com/autonomousvision/mip-splatting.git", str(ext_root / "mip-splatting")])
sh(["uv", "pip", "install", "-p", venv_py, "--no-build-isolation", str(ext_root / "mip-splatting/submodules/diff-gaussian-rasterization")])

t_setup = time.perf_counter() - t_start
print(f"TRELLIS v1 setup done in {t_setup:.1f}s (arch={gpu_arch})", flush=True)

infer_code = f"""
import gc, json, os, sys, time, traceback
from pathlib import Path
import torch
from PIL import Image

sys.path.insert(0, "/content/TRELLIS")
os.environ["ATTN_BACKEND"] = "xformers"
os.environ["SPCONV_ALGO"] = "native"

results = {{"model": "TRELLIS_v1", "setup_sec": {t_setup:.2f}, "plants": {{}}, "error": None}}
try:
    from trellis.pipelines import TrellisImageTo3DPipeline
    from trellis.utils import postprocessing_utils

    print("Loading TRELLIS v1 pipeline...", flush=True)
    t0 = time.perf_counter()
    pipe = TrellisImageTo3DPipeline.from_pretrained("microsoft/TRELLIS-image-large")
    pipe.cuda()
    results["load_sec"] = round(time.perf_counter() - t0, 2)
    print(f"Loaded TRELLIS v1 in {{results['load_sec']}}s", flush=True)

    for pid in ["plant_0050", "plant_0134"]:
        print(f"Running TRELLIS v1 on {{pid}}...", flush=True)
        torch.cuda.reset_peak_memory_stats()
        img = Image.open(f"/content/bakeoff_in/{{pid}}.png")
        ti0 = time.perf_counter()
        outputs = pipe.run(img, seed=1)
        infer_sec = time.perf_counter() - ti0
        te0 = time.perf_counter()
        glb = postprocessing_utils.to_glb(
            outputs["gaussian"][0],
            outputs["mesh"][0],
            simplify=0.90,
            texture_size=2048,
        )
        out_path = Path(f"/content/bakeoff_out/trellis1_{{pid}}.glb")
        glb.export(str(out_path))
        export_sec = time.perf_counter() - te0
        peak_gb = torch.cuda.max_memory_allocated() / (1024**3)
        results["plants"][pid] = {{
            "infer_sec": round(infer_sec, 2),
            "export_sec": round(export_sec, 2),
            "peak_vram_gb": round(peak_gb, 2),
            "glb_bytes": out_path.stat().st_size,
        }}
        print(pid, results["plants"][pid], flush=True)
        del outputs, glb
        gc.collect()
        torch.cuda.empty_cache()
except Exception:
    results["error"] = traceback.format_exc()
    print("TRELLIS1_ERROR:", results["error"], flush=True)

Path("/content/bakeoff_out/metrics_trellis1.json").write_text(json.dumps(results, indent=2))
print("TRELLIS1_DONE")
"""
Path("/tmp/trellis1_infer.py").write_text(infer_code)
sh([venv_py, "/tmp/trellis1_infer.py"])
