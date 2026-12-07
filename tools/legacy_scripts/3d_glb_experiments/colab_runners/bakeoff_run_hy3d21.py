import os
import subprocess
import time
from pathlib import Path

t_start = time.perf_counter()
venv_py = "/content/venvs/hy3d21/bin/python"
env = os.environ.copy()
env["CUDA_HOME"] = "/content/cuda124"
env["CUDA_PATH"] = "/content/cuda124"
env["PATH"] = f"/content/cuda124/bin:/content/venvs/hy3d21/bin:{env.get('PATH', '')}"
env["LD_LIBRARY_PATH"] = f"/content/cuda124/lib:{env.get('LD_LIBRARY_PATH', '')}"
gpu_arch = Path("/content/gpu_arch.txt").read_text().strip() if Path("/content/gpu_arch.txt").exists() else "8.0"
env["TORCH_CUDA_ARCH_LIST"] = gpu_arch
env["MAX_JOBS"] = "8"


def sh(cmd, cwd=None, shell=False):
    print("+", cmd if isinstance(cmd, str) else " ".join(cmd), flush=True)
    res = subprocess.run(cmd, env=env, cwd=cwd, shell=shell, capture_output=True, text=True)
    if res.stdout:
        print(res.stdout[-4000:], flush=True)
    if res.stderr:
        print(res.stderr[-4000:], flush=True)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {cmd}\nSTDERR:\n{res.stderr[-2500:]}\nSTDOUT:\n{res.stdout[-1500:]}")


if not Path(venv_py).exists():
    sh(["uv", "venv", "--python", "3.10", "/content/venvs/hy3d21"])

sh(["uv", "pip", "install", "-p", venv_py, "pip", "setuptools", "wheel", "packaging", "ninja"])
sh([
    "uv", "pip", "install", "-p", venv_py,
    "torch==2.5.1", "torchvision==0.20.1", "torchaudio==2.5.1",
    "--index-url", "https://download.pytorch.org/whl/cu124",
])

skip_prefixes = (
    "deepspeed",
    "gradio",
    "fastapi",
    "uvicorn",
    "tb_nightly",
    "pythreejs",
    "wandb",
    "spaces",
    "bpy",
    "torch==",
    "torchvision",
    "torchaudio",
    "xformers",
)
raw_lines = Path("/content/Hunyuan3D-2.1/requirements.txt").read_text().splitlines()
clean_reqs = []
for line in raw_lines:
    s = line.strip()
    if not s or s.startswith("#") or s.startswith("--extra-index-url") or s.startswith("--index-url"):
        continue
    low = s.lower()
    if any(low.startswith(p) for p in skip_prefixes):
        continue
    clean_reqs.append(s)

req_path = Path("/tmp/hy3d21_clean_reqs.txt")
req_path.write_text("\n".join(clean_reqs) + "\n")
try:
    sh(["uv", "pip", "install", "-p", venv_py, "-r", str(req_path)])
except subprocess.CalledProcessError:
    print("Retrying clean reqs with --no-build-isolation...", flush=True)
    sh(["uv", "pip", "install", "-p", venv_py, "--no-build-isolation", "-r", str(req_path)])

sh([
    "uv", "pip", "install", "-p", venv_py, "--no-build-isolation",
    "/content/Hunyuan3D-2.1/hy3dpaint/custom_rasterizer",
])

includes = subprocess.check_output([venv_py, "-m", "pybind11", "--includes"], env=env, text=True).strip()
ext_suffix = subprocess.check_output(
    [venv_py, "-c", "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))"],
    env=env,
    text=True,
).strip()
compile_cmd = f"c++ -O3 -Wall -shared -std=c++11 -fPIC {includes} mesh_inpaint_processor.cpp -o mesh_inpaint_processor{ext_suffix}"
sh(compile_cmd, cwd="/content/Hunyuan3D-2.1/hy3dpaint/DifferentiableRenderer", shell=True)

ckpt_dir = Path("/content/Hunyuan3D-2.1/hy3dpaint/ckpt")
ckpt_dir.mkdir(parents=True, exist_ok=True)
esrgan_path = ckpt_dir / "RealESRGAN_x4plus.pth"
if not esrgan_path.exists():
    sh(["curl", "-L", "-o", str(esrgan_path), "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth"])

t_setup = time.perf_counter() - t_start
print(f"Hunyuan3D-2.1 setup done in {t_setup:.1f}s (arch={gpu_arch})", flush=True)

infer_code = f"""
import gc, json, os, shutil, sys, time, traceback
from pathlib import Path
import torch
from PIL import Image

os.chdir("/content/Hunyuan3D-2.1")
sys.path.insert(0, "/content/Hunyuan3D-2.1/hy3dshape")
sys.path.insert(0, "/content/Hunyuan3D-2.1/hy3dpaint")
sys.path.insert(0, "/content/Hunyuan3D-2.1")

results = {{"model": "Hunyuan3D-2.1", "setup_sec": {t_setup:.2f}, "plants": {{}}, "error": None}}
try:
    try:
        from torchvision_fix import apply_fix
        apply_fix()
    except Exception as e:
        print("torchvision_fix warning:", e, flush=True)

    from hy3dshape.rembg import BackgroundRemover
    from hy3dshape.pipelines import Hunyuan3DDiTFlowMatchingPipeline
    from textureGenPipeline import Hunyuan3DPaintPipeline, Hunyuan3DPaintConfig

    rgba_dir = Path("/tmp/hy3d_in")
    rgba_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = Path("/tmp/hy3d_raw")
    raw_dir.mkdir(parents=True, exist_ok=True)

    rembg = BackgroundRemover()
    for pid in ["plant_0050", "plant_0134"]:
        img = Image.open(f"/content/bakeoff_in/{{pid}}.png")
        if img.mode != "RGBA":
            img = rembg(img.convert("RGB"))
        img.save(rgba_dir / f"{{pid}}.png")
    del rembg
    gc.collect()
    torch.cuda.empty_cache()

    print("Loading Hunyuan3D-2.1 shape pipeline...", flush=True)
    t0 = time.perf_counter()
    pipeline_shapegen = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained("tencent/Hunyuan3D-2.1")
    results["shape_load_sec"] = round(time.perf_counter() - t0, 2)

    for pid in ["plant_0050", "plant_0134"]:
        print(f"Running Hunyuan3D-2.1 shape on {{pid}}...", flush=True)
        torch.cuda.reset_peak_memory_stats()
        img = Image.open(rgba_dir / f"{{pid}}.png").convert("RGBA")
        ts0 = time.perf_counter()
        mesh = pipeline_shapegen(image=img)[0]
        raw_path = raw_dir / f"{{pid}}.glb"
        mesh.export(str(raw_path))
        shape_sec = time.perf_counter() - ts0
        shape_vram = torch.cuda.max_memory_allocated() / (1024**3)
        results["plants"][pid] = {{
            "shape_sec": round(shape_sec, 2),
            "shape_peak_vram_gb": round(shape_vram, 2),
        }}
        print(pid, "shape:", results["plants"][pid], flush=True)
        del mesh
        gc.collect()
        torch.cuda.empty_cache()

    del pipeline_shapegen
    gc.collect()
    torch.cuda.empty_cache()

    print("Loading Hunyuan3D-2.1 paint pipeline (6 views, 512px)...", flush=True)
    tp0 = time.perf_counter()
    conf = Hunyuan3DPaintConfig(6, 512)
    conf.realesrgan_ckpt_path = "hy3dpaint/ckpt/RealESRGAN_x4plus.pth"
    conf.multiview_cfg_path = "hy3dpaint/cfgs/hunyuan-paint-pbr.yaml"
    conf.custom_pipeline = "hy3dpaint/hunyuanpaintpbr"
    paint_pipeline = Hunyuan3DPaintPipeline(conf)
    results["paint_load_sec"] = round(time.perf_counter() - tp0, 2)

    for pid in ["plant_0050", "plant_0134"]:
        print(f"Running Hunyuan3D-2.1 paint on {{pid}}...", flush=True)
        torch.cuda.reset_peak_memory_stats()
        out_path = Path(f"/content/bakeoff_out/hy3d21_{{pid}}.glb")
        tp1 = time.perf_counter()
        res_path = paint_pipeline(
            mesh_path=str(raw_dir / f"{{pid}}.glb"),
            image_path=str(rgba_dir / f"{{pid}}.png"),
            output_mesh_path=str(out_path),
        )
        paint_sec = time.perf_counter() - tp1
        paint_vram = torch.cuda.max_memory_allocated() / (1024**3)
        if res_path and Path(res_path).exists() and Path(res_path) != out_path and not out_path.exists():
            shutil.copy2(res_path, out_path)
        results["plants"][pid]["paint_sec"] = round(paint_sec, 2)
        results["plants"][pid]["paint_peak_vram_gb"] = round(paint_vram, 2)
        results["plants"][pid]["peak_vram_gb"] = round(max(results["plants"][pid]["shape_peak_vram_gb"], paint_vram), 2)
        results["plants"][pid]["glb_bytes"] = out_path.stat().st_size if out_path.exists() else 0
        print(pid, "paint:", results["plants"][pid], flush=True)
        gc.collect()
        torch.cuda.empty_cache()

except Exception:
    results["error"] = traceback.format_exc()
    print("HY3D21_ERROR:", results["error"], flush=True)

Path("/content/bakeoff_out/metrics_hy3d21.json").write_text(json.dumps(results, indent=2))
print("HY3D21_DONE")
"""
Path("/tmp/hy3d21_infer.py").write_text(infer_code)
sh([venv_py, "/tmp/hy3d21_infer.py"])
