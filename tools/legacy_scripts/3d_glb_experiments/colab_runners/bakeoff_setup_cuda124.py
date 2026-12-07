import os, shutil, subprocess, urllib.request
from pathlib import Path

for rel in [
    "TRELLIS/setup.sh",
    "Hunyuan3D-2.1/demo.py",
    "Hunyuan3D-2.1/hy3dpaint/custom_rasterizer/setup.py",
    "Hunyuan3D-2.1/hy3dpaint/DifferentiableRenderer/compile_mesh_painter.sh",
    "Hunyuan3D-2.1/hy3dpaint/DifferentiableRenderer/setup.py",
    "Step1X-3D/inference.py",
]:
    p = Path("/content") / rel
    if p.exists():
        txt = p.read_text()
        if rel == "TRELLIS/setup.sh":
            print(f"\n=== {rel} (tail) ===")
            print(txt[2400:7500])
        else:
            print(f"\n=== {rel} ===")
            print(txt[:3500])

cuda124 = Path("/content/cuda124/bin/nvcc")
if not cuda124.exists():
    mm = Path("/tmp/micromamba")
    if not mm.exists():
        print("\nDownloading micromamba...")
        subprocess.run(
            "curl -Ls https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C /tmp bin/micromamba && mv /tmp/bin/micromamba /tmp/micromamba",
            shell=True,
            check=True,
        )
    print("Installing cuda-12.4.1 into /content/cuda124 ...")
    subprocess.run(
        [
            "/tmp/micromamba", "create", "-y", "-q", "-p", "/content/cuda124",
            "-c", "nvidia/label/cuda-12.4.1",
            "cuda-nvcc", "cuda-cudart-dev", "cuda-libraries-dev",
            "libcusolver-dev", "libcusparse-dev", "libcublas-dev",
        ],
        check=True,
    )
print("\n=== /content/cuda124/bin/nvcc --version ===")
print(subprocess.check_output(["/content/cuda124/bin/nvcc", "--version"], text=True).strip())
