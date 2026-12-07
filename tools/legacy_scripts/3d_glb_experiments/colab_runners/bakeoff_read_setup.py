from pathlib import Path
s = Path("/content/TRELLIS/setup.sh").read_text()
lines = s.splitlines()
print("\n".join(lines[110:]))
print("\n=== HY3D21 README tail ===")
r = Path("/content/Hunyuan3D-2.1/README.md").read_text()
for idx, line in enumerate(r.splitlines()):
    if any(k in line.lower() for k in ["install", "custom_rasterizer", "realesrgan", "wget", "curl", "pip ", "bash ", "compile"]):
        print(f"L{idx+1}: {line}")
print("\n=== Step1X README install ===")
r2 = Path("/content/Step1X-3D/README.md").read_text()
for idx, line in enumerate(r2.splitlines()):
    if any(k in line.lower() for k in ["install", "pip ", "conda", "nvdiffrast", "pytorch3d", "python ", "inference"]):
        print(f"L{idx+1}: {line}")
