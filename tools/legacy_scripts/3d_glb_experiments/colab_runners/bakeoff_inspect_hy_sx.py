from pathlib import Path

print("=== /content/bakeoff_out ===")
for p in sorted(Path("/content/bakeoff_out").glob("*")):
    print(p.name, p.stat().st_size)

print("\n=== Hunyuan3D-2.1/demo.py ===")
print(Path("/content/Hunyuan3D-2.1/demo.py").read_text())

print("\n=== Step1X-3D/requirements.txt ===")
print(Path("/content/Step1X-3D/requirements.txt").read_text())

print("\n=== Step1X-3D/inference.py ===")
print(Path("/content/Step1X-3D/inference.py").read_text())
