import subprocess
from pathlib import Path

repos = [
    ("TRELLIS", "https://github.com/microsoft/TRELLIS.git", True),
    ("Hunyuan3D-2.1", "https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1.git", False),
    ("Step1X-3D", "https://github.com/stepfun-ai/Step1X-3D.git", False),
]
for name, url, rec in repos:
    dst = Path("/content") / name
    if not dst.exists():
        cmd = ["git", "clone", "--depth", "1"] + (["--recursive"] if rec else []) + [url, str(dst)]
        print("Cloning", name, "...")
        subprocess.run(cmd, check=True)

for rel in [
    "TRELLIS/setup.sh",
    "TRELLIS/example.py",
    "Hunyuan3D-2.1/requirements.txt",
    "Hunyuan3D-2.1/README.md",
    "Step1X-3D/requirements.txt",
    "Step1X-3D/README.md",
]:
    p = Path("/content") / rel
    if p.exists():
        print(f"\n===== {rel} =====")
        print(p.read_text()[:3500])
for repo in ["Hunyuan3D-2.1", "Step1X-3D"]:
    print(f"\n===== {repo} py/sh files =====")
    for f in sorted((Path("/content") / repo).glob("*")):
        if f.is_file():
            print(" ", f.name)
    for f in sorted((Path("/content") / repo).glob("*/*")):
        if f.suffix in (".py", ".sh"):
            print(" ", f.relative_to(Path("/content") / repo))
