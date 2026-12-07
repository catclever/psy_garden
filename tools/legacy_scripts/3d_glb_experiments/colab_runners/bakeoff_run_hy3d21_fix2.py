import os
import subprocess
from pathlib import Path

venv_py = "/content/venvs/hy3d21/bin/python"
mesh_utils_path = Path("/content/Hunyuan3D-2.1/hy3dpaint/DifferentiableRenderer/mesh_utils.py")
orig_src = mesh_utils_path.read_text()
print("=== ORIGINAL mesh_utils.py ===", flush=True)
print(orig_src, flush=True)

subprocess.run(["uv", "pip", "install", "-p", venv_py, "setuptools<81"], check=True)

bpy_ok = False
for cmd in [
    ["uv", "pip", "install", "-p", venv_py, "bpy==4.0.0", "--extra-index-url", "https://download.blender.org/pypi/"],
    ["uv", "pip", "install", "-p", venv_py, "bpy==3.6.0"],
]:
    print("+ Trying:", " ".join(cmd), flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode == 0:
        bpy_ok = True
        print("Installed bpy successfully!", flush=True)
        break
    else:
        print("bpy install failed:", (r.stderr or r.stdout)[-600:], flush=True)

if not bpy_ok:
    print("Patching mesh_utils.py with trimesh GLB fallback...", flush=True)
    shim = '''import os
from pathlib import Path
from PIL import Image
import trimesh

try:
    import bpy
    HAS_BPY = True
except ImportError:
    bpy = None
    HAS_BPY = False


def convert_obj_to_glb(obj_path, glb_path, *args, **kwargs):
    if HAS_BPY:
        return _orig_convert_obj_to_glb(obj_path, glb_path, *args, **kwargs)
    scene_or_mesh = trimesh.load(obj_path, process=False)
    obj_p = Path(obj_path)
    stem = obj_p.stem
    parent = obj_p.parent
    albedo = None
    metallic = None
    roughness = None
    for cand in [parent / f"{stem}.jpg", parent / f"{stem}.png", parent / f"{stem}_albedo.png", parent / f"{stem}_albedo.jpg"]:
        if cand.exists():
            albedo = Image.open(cand).convert("RGBA")
            break
    for cand in [parent / f"{stem}_metallic.jpg", parent / f"{stem}_metallic.png"]:
        if cand.exists():
            metallic = Image.open(cand).convert("L")
            break
    for cand in [parent / f"{stem}_roughness.jpg", parent / f"{stem}_roughness.png"]:
        if cand.exists():
            roughness = Image.open(cand).convert("L")
            break
    if isinstance(scene_or_mesh, trimesh.Scene):
        geoms = list(scene_or_mesh.geometry.values())
        mesh = trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
    else:
        mesh = scene_or_mesh
    if albedo is not None and hasattr(mesh.visual, "uv") and mesh.visual.uv is not None:
        mr_img = None
        if metallic is not None or roughness is not None:
            w, h = albedo.size
            import numpy as np
            r_arr = np.array(roughness.resize((w, h)) if roughness else Image.new("L", (w, h), 200))
            m_arr = np.array(metallic.resize((w, h)) if metallic else Image.new("L", (w, h), 0))
            mr_arr = np.stack([np.zeros_like(r_arr), r_arr, m_arr], axis=-1)
            mr_img = Image.fromarray(mr_arr, mode="RGB")
        mat = trimesh.visual.material.PBRMaterial(
            baseColorTexture=albedo,
            metallicRoughnessTexture=mr_img,
            metallicFactor=1.0 if metallic is not None else 0.0,
            roughnessFactor=1.0 if roughness is not None else 0.8,
        )
        mesh.visual = trimesh.visual.TextureVisuals(uv=mesh.visual.uv, material=mat)
    Path(glb_path).parent.mkdir(parents=True, exist_ok=True)
    mesh.export(glb_path)
    return glb_path
'''
    if "def convert_obj_to_glb" in orig_src:
        patched = orig_src.replace("import bpy", "try:\n    import bpy\nexcept ImportError:\n    bpy = None")
        patched = patched.replace("def convert_obj_to_glb", "def _orig_convert_obj_to_glb")
        patched = patched + "\n\n" + shim
    else:
        patched = shim + "\n" + orig_src.replace("import bpy", "bpy = None")
    mesh_utils_path.write_text(patched)

res = subprocess.run([venv_py, "/tmp/hy3d21_infer.py"], capture_output=True, text=True)
if res.stdout:
    print(res.stdout[-6000:], flush=True)
if res.stderr:
    print(res.stderr[-6000:], flush=True)
if res.returncode != 0:
    raise RuntimeError(f"hy3d21_infer failed with {res.returncode}")
