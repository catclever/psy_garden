import shutil
import subprocess
from pathlib import Path

print("=== GPU & TOOLCHAIN ===")
smi = subprocess.check_output(
    [
        "nvidia-smi",
        "--query-gpu=name,memory.total,driver_version,compute_cap",
        "--format=csv,noheader",
    ],
    text=True,
).strip()
print(smi)

first_line = smi.splitlines()[0]
parts = [p.strip() for p in first_line.split(",")]
arch = parts[3] if len(parts) >= 4 and "." in parts[3] else ""
if not arch:
    name_upper = parts[0].upper()
    if "A100" in name_upper:
        arch = "8.0"
    elif "L4" in name_upper:
        arch = "8.9"
    elif "H100" in name_upper:
        arch = "9.0"
    else:
        arch = "8.0"
Path("/content/gpu_arch.txt").write_text(arch + "\n")
print("Detected TORCH_CUDA_ARCH_LIST:", arch)

for cmd in [["nvcc", "--version"], ["python3", "--version"]]:
    try:
        print(subprocess.check_output(cmd, text=True).strip())
    except Exception as e:
        print(cmd, "ERR:", e)

total, used, free = shutil.disk_usage("/content")
print(f"/content disk free: {free / (1024**3):.1f} GB")

for d in ["/content/bakeoff_in", "/content/bakeoff_out", "/content/venvs"]:
    Path(d).mkdir(parents=True, exist_ok=True)

if not shutil.which("uv"):
    subprocess.run(["pip", "install", "-q", "uv"], check=True)
print("uv:", subprocess.check_output(["uv", "--version"], text=True).strip())

cuda124 = Path("/content/cuda124/bin/nvcc")
if not cuda124.exists():
    mm = Path("/tmp/micromamba")
    if not mm.exists():
        print("Downloading micromamba...")
        subprocess.run(
            "curl -Ls https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C /tmp bin/micromamba && mv /tmp/bin/micromamba /tmp/micromamba",
            shell=True,
            check=True,
        )
    print("Installing cuda-12.4.1 into /content/cuda124 ...")
    subprocess.run(
        [
            "/tmp/micromamba",
            "create",
            "-y",
            "-q",
            "-p",
            "/content/cuda124",
            "-c",
            "nvidia/label/cuda-12.4.1",
            "cuda-nvcc",
            "cuda-cudart-dev",
            "cuda-libraries-dev",
            "libcusolver-dev",
            "libcusparse-dev",
            "libcublas-dev",
        ],
        check=True,
    )
print("/content/cuda124 nvcc:", subprocess.check_output(["/content/cuda124/bin/nvcc", "--version"], text=True).strip())

repos = [
    ("TRELLIS", "https://github.com/microsoft/TRELLIS.git", True),
    ("Hunyuan3D-2.1", "https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1.git", False),
    ("Step1X-3D", "https://github.com/stepfun-ai/Step1X-3D.git", False),
]
for name, url, rec in repos:
    dst = Path("/content") / name
    if not dst.exists():
        cmd = ["git", "clone", "--depth", "1"] + (["--recursive"] if rec else []) + [url, str(dst)]
        print("Cloning", name, "...", flush=True)
        subprocess.run(cmd, check=True)

print("\n=== Hunyuan3D-2.1/requirements.txt ===")
req_hy = Path("/content/Hunyuan3D-2.1/requirements.txt")
if req_hy.exists():
    print(req_hy.read_text())

print("\n=== Hunyuan3D-2.1/hy3dpaint/DifferentiableRenderer/compile_mesh_painter.sh ===")
cmp_sh = Path("/content/Hunyuan3D-2.1/hy3dpaint/DifferentiableRenderer/compile_mesh_painter.sh")
if cmp_sh.exists():
    print(cmp_sh.read_text())

print("\n=== Step1X-3D/README.md (lines 90-130) ===")
readme_sx = Path("/content/Step1X-3D/README.md")
if readme_sx.exists():
    lines = readme_sx.read_text().splitlines()
    for i in range(89, min(130, len(lines))):
        print(f"L{i+1}: {lines[i]}")

print("BOOTSTRAP_DONE")
