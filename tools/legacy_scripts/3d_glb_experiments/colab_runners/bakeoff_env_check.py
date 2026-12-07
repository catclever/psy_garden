import os, shutil, subprocess
from pathlib import Path

print("=== GPU & TOOLCHAIN ===")
print(subprocess.check_output(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"], text=True).strip())
for cmd in [["nvcc", "--version"], ["python3", "--version"]]:
    try:
        print(subprocess.check_output(cmd, text=True).strip())
    except Exception as e:
        print(cmd, "ERR:", e)
print("cuda dirs:", sorted(str(p) for p in Path("/usr/local").glob("cuda*")))
total, used, free = shutil.disk_usage("/content")
print(f"/content disk free: {free / (1024**3):.1f} GB")

Path("/content/bakeoff_in").mkdir(parents=True, exist_ok=True)
Path("/content/bakeoff_out").mkdir(parents=True, exist_ok=True)
Path("/content/venvs").mkdir(parents=True, exist_ok=True)

if not shutil.which("uv"):
    subprocess.run(["pip", "install", "-q", "uv"], check=True)
print("uv:", subprocess.check_output(["uv", "--version"], text=True).strip())
