import subprocess
from pathlib import Path

paint_code = r'''
import gc, json, os, shutil, sys, time, traceback
from pathlib import Path
import torch

os.chdir("/content/Hunyuan3D-2.1")
sys.path.insert(0, "/content/Hunyuan3D-2.1/hy3dshape")
sys.path.insert(0, "/content/Hunyuan3D-2.1/hy3dpaint")
sys.path.insert(0, "/content/Hunyuan3D-2.1")

metrics_path = Path("/content/bakeoff_out/metrics_hy3d21.json")
results = json.loads(metrics_path.read_text()) if metrics_path.exists() else {"model": "Hunyuan3D-2.1", "plants": {}}
results["error"] = None

try:
    try:
        from torchvision_fix import apply_fix
        apply_fix()
    except Exception as e:
        print("torchvision_fix warning:", e, flush=True)

    from textureGenPipeline import Hunyuan3DPaintPipeline, Hunyuan3DPaintConfig

    rgba_dir = Path("/tmp/hy3d_in")
    raw_dir = Path("/tmp/hy3d_raw")

    print("Loading Hunyuan3D-2.1 paint pipeline (6 views, 512px)...", flush=True)
    tp0 = time.perf_counter()
    conf = Hunyuan3DPaintConfig(6, 512)
    conf.realesrgan_ckpt_path = "hy3dpaint/ckpt/RealESRGAN_x4plus.pth"
    conf.multiview_cfg_path = "hy3dpaint/cfgs/hunyuan-paint-pbr.yaml"
    conf.custom_pipeline = "hy3dpaint/hunyuanpaintpbr"

    paint_pipeline = None
    last_err = None
    for attempt in range(1, 4):
        try:
            paint_pipeline = Hunyuan3DPaintPipeline(conf)
            break
        except Exception as e:
            last_err = e
            print(f"Paint load attempt {attempt} failed: {type(e).__name__}: {e}", flush=True)
            time.sleep(3)
    if paint_pipeline is None:
        raise last_err

    results["paint_load_sec"] = round(time.perf_counter() - tp0, 2)

    for pid in ["plant_0050", "plant_0134"]:
        print(f"Running Hunyuan3D-2.1 paint on {pid}...", flush=True)
        torch.cuda.reset_peak_memory_stats()
        out_path = Path(f"/content/bakeoff_out/hy3d21_{pid}.glb")
        tp1 = time.perf_counter()
        res_path = paint_pipeline(
            mesh_path=str(raw_dir / f"{pid}.glb"),
            image_path=str(rgba_dir / f"{pid}.png"),
            output_mesh_path=str(out_path),
        )
        paint_sec = time.perf_counter() - tp1
        paint_vram = torch.cuda.max_memory_allocated() / (1024**3)
        if res_path and Path(res_path).exists() and Path(res_path) != out_path and not out_path.exists():
            shutil.copy2(res_path, out_path)
        entry = results["plants"].setdefault(pid, {})
        entry["paint_sec"] = round(paint_sec, 2)
        entry["paint_peak_vram_gb"] = round(paint_vram, 2)
        entry["peak_vram_gb"] = round(max(entry.get("shape_peak_vram_gb", 0.0), paint_vram), 2)
        entry["glb_bytes"] = out_path.stat().st_size if out_path.exists() else 0
        print(pid, "paint:", entry, flush=True)
        gc.collect()
        torch.cuda.empty_cache()

except Exception:
    results["error"] = traceback.format_exc()
    print("HY3D21_ERROR:", results["error"], flush=True)

metrics_path.write_text(json.dumps(results, indent=2))
print("HY3D21_PAINT_DONE")
'''
Path("/tmp/hy3d21_paint_only.py").write_text(paint_code)
res = subprocess.run(["/content/venvs/hy3d21/bin/python", "/tmp/hy3d21_paint_only.py"], capture_output=True, text=True)
if res.stdout:
    print(res.stdout[-6000:], flush=True)
if res.stderr:
    print(res.stderr[-6000:], flush=True)
if res.returncode != 0:
    raise RuntimeError(f"hy3d21_paint_only failed with {res.returncode}")
