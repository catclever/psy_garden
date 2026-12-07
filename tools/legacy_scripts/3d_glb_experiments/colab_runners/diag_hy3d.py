import subprocess
res = subprocess.run(
    ["uv", "pip", "install", "-p", "/content/venvs/hy3d21/bin/python", "--no-build-isolation", "-r", "/tmp/hy3d21_clean_reqs.txt"],
    capture_output=True,
    text=True,
)
print("RC:", res.returncode)
print("STDOUT:\n", res.stdout[-3000:])
print("STDERR:\n", res.stderr[-3000:])
