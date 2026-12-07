import os
import subprocess
import time
from pathlib import Path

t_start = time.perf_counter()
venv_py = "/content/venvs/step1x3d/bin/python"
env = os.environ.copy()
env["CUDA_HOME"] = "/content/cuda124"
env["CUDA_PATH"] = "/content/cuda124"
env["PATH"] = f"/content/cuda124/bin:/content/venvs/step1x3d/bin:{env.get('PATH', '')}"
env["LD_LIBRARY_PATH"] = f"/content/cuda124/lib:{env.get('LD_LIBRARY_PATH', '')}"
gpu_arch = Path("/content/gpu_arch.txt").read_text().strip() if Path("/content/gpu_arch.txt").exists() else "8.0"
env["TORCH_CUDA_ARCH_LIST"] = gpu_arch
env["MAX_JOBS"] = "8"


def sh(cmd, cwd=None):
    print("+", cmd if isinstance(cmd, str) else " ".join(cmd), flush=True)
    res = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True)
    if res.stdout:
        print(res.stdout[-4000:], flush=True)
    if res.stderr:
        print(res.stderr[-4000:], flush=True)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {cmd}\nSTDERR:\n{res.stderr[-2500:]}")


if not Path(venv_py).exists():
    sh(["uv", "venv", "--python", "3.10", "/content/venvs/step1x3d"])

sh(["uv", "pip", "install", "-p", venv_py, "pip", "setuptools", "wheel", "packaging", "ninja"])
sh([
    "uv", "pip", "install", "-p", venv_py,
    "torch==2.5.1", "torchvision==0.20.1", "torchaudio==2.5.1",
    "--index-url", "https://download.pytorch.org/whl/cu124",
])

skip_prefixes = (
    "deepspeed",
    "gradio",
    "wandb",
    "spaces",
    "git+https://github.com/nvlabs/nvdiffrast",
    "git+https://github.com/facebookresearch/pytorch3d",
)
raw_lines = Path("/content/Step1X-3D/requirements.txt").read_text().splitlines()
clean_reqs = []
for line in raw_lines:
    s = line.strip()
    if not s or s.startswith("#"):
        continue
    low = s.lower()
    if any(low.startswith(p) for p in skip_prefixes):
        continue
    clean_reqs.append(s)

req_path = Path("/tmp/step1x3d_clean_reqs.txt")
req_path.write_text("\n".join(clean_reqs) + "\n")
sh(["uv", "pip", "install", "-p", venv_py, "-r", str(req_path)])

sh([
    "uv", "pip", "install", "-p", venv_py,
    "torch-cluster", "-f", "https://data.pyg.org/whl/torch-2.5.1+cu124.html",
])
sh([
    "uv", "pip", "install", "-p", venv_py,
    "kaolin==0.17.0", "-f", "https://nvidia-kaolin.s3.us-east-2.amazonaws.com/torch-2.5.1_cu124.html",
])

nvdiffrast_dir = Path("/tmp/ext_trellis1/nvdiffrast")
if not nvdiffrast_dir.exists():
    nvdiffrast_dir = Path("/tmp/ext_step1x3d/nvdiffrast")
    nvdiffrast_dir.parent.mkdir(parents=True, exist_ok=True)
    sh(["git", "clone", "--depth", "1", "https://github.com/NVlabs/nvdiffrast.git", str(nvdiffrast_dir)])
sh(["uv", "pip", "install", "-p", venv_py, "--no-build-isolation", str(nvdiffrast_dir)])

p3d_dir = Path("/tmp/ext_step1x3d/pytorch3d")
p3d_dir.parent.mkdir(parents=True, exist_ok=True)
if not p3d_dir.exists():
    sh(["git", "clone", "--depth", "1", "--branch", "stable", "https://github.com/facebookresearch/pytorch3d.git", str(p3d_dir)])
sh(["uv", "pip", "install", "-p", venv_py, "--no-build-isolation", str(p3d_dir)])

for sub in [
    "/content/Step1X-3D/step1x3d_texture/custom_rasterizer",
    "/content/Step1X-3D/step1x3d_texture/differentiable_renderer",
]:
    if Path(sub).exists():
        try:
            sh(["uv", "pip", "install", "-p", venv_py, "--no-build-isolation", sub])
        except subprocess.CalledProcessError:
            sh([venv_py, "setup.py", "install"], cwd=sub)

t_setup = time.perf_counter() - t_start
print(f"Step1X-3D setup done in {t_setup:.1f}s (arch={gpu_arch})", flush=True)

infer_code = f"""
import gc, json, os, sys, time, traceback
from pathlib import Path
import torch
import trimesh

os.chdir("/content/Step1X-3D")
sys.path.insert(0, "/content/Step1X-3D")

results = {{"model": "Step1X-3D", "setup_sec": {t_setup:.2f}, "plants": {{}}, "error": None}}
try:
    from step1x3d_geometry.models.pipelines.pipeline import Step1X3DGeometryPipeline
    from step1x3d_geometry.models.pipelines.pipeline_utils import reduce_face, remove_degenerate_face
    from step1x3d_texture.pipelines.step1x_3d_texture_synthesis_pipeline import Step1X3DTexturePipeline

    raw_dir = Path("/tmp/step1x_raw")
    raw_dir.mkdir(parents=True, exist_ok=True)

    print("Loading Step1X-3D geometry pipeline...", flush=True)
    t0 = time.perf_counter()
    geom_pipe = Step1X3DGeometryPipeline.from_pretrained(
        "stepfun-ai/Step1X-3D", subfolder="Step1X-3D-Geometry-1300m"
    ).to("cuda")
    results["geom_load_sec"] = round(time.perf_counter() - t0, 2)

    for pid in ["plant_0050", "plant_0134"]:
        print(f"Running Step1X-3D geometry on {{pid}}...", flush=True)
        torch.cuda.reset_peak_memory_stats()
        generator = torch.Generator(device=geom_pipe.device)
        generator.manual_seed(2025)
        tg0 = time.perf_counter()
        out = geom_pipe(
            f"/content/bakeoff_in/{{pid}}.png",
            guidance_scale=7.5,
            num_inference_steps=50,
            generator=generator,
        )
        raw_path = raw_dir / f"{{pid}}.glb"
        out.mesh[0].export(str(raw_path))
        geom_sec = time.perf_counter() - tg0
        geom_vram = torch.cuda.max_memory_allocated() / (1024**3)
        results["plants"][pid] = {{
            "geom_sec": round(geom_sec, 2),
            "geom_peak_vram_gb": round(geom_vram, 2),
        }}
        print(pid, "geom:", results["plants"][pid], flush=True)
        del out
        gc.collect()
        torch.cuda.empty_cache()

    del geom_pipe
    gc.collect()
    torch.cuda.empty_cache()

    print("Loading Step1X-3D texture pipeline...", flush=True)
    tt0 = time.perf_counter()
    tex_pipe = Step1X3DTexturePipeline.from_pretrained(
        "stepfun-ai/Step1X-3D", subfolder="Step1X-3D-Texture"
    )
    results["tex_load_sec"] = round(time.perf_counter() - tt0, 2)

    for pid in ["plant_0050", "plant_0134"]:
        print(f"Running Step1X-3D texture on {{pid}}...", flush=True)
        torch.cuda.reset_peak_memory_stats()
        mesh = trimesh.load(str(raw_dir / f"{{pid}}.glb"))
        mesh = remove_degenerate_face(mesh)
        mesh = reduce_face(mesh)
        tt1 = time.perf_counter()
        textured_mesh = tex_pipe(f"/content/bakeoff_in/{{pid}}.png", mesh, seed=2025)
        out_path = Path(f"/content/bakeoff_out/step1x3d_{{pid}}.glb")
        textured_mesh.export(str(out_path))
        tex_sec = time.perf_counter() - tt1
        tex_vram = torch.cuda.max_memory_allocated() / (1024**3)
        results["plants"][pid]["tex_sec"] = round(tex_sec, 2)
        results["plants"][pid]["tex_peak_vram_gb"] = round(tex_vram, 2)
        results["plants"][pid]["peak_vram_gb"] = round(max(results["plants"][pid]["geom_peak_vram_gb"], tex_vram), 2)
        results["plants"][pid]["glb_bytes"] = out_path.stat().st_size if out_path.exists() else 0
        print(pid, "tex:", results["plants"][pid], flush=True)
        del mesh, textured_mesh
        gc.collect()
        torch.cuda.empty_cache()

except Exception:
    results["error"] = traceback.format_exc()
    print("STEP1X3D_ERROR:", results["error"], flush=True)

Path("/content/bakeoff_out/metrics_step1x3d.json").write_text(json.dumps(results, indent=2))
print("STEP1X3D_DONE")
"""
Path("/tmp/step1x3d_infer.py").write_text(infer_code)
sh([venv_py, "/tmp/step1x3d_infer.py"])
