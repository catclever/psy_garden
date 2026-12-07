import subprocess

venv_py = "/content/venvs/step1x3d/bin/python"
subprocess.run(["uv", "pip", "install", "-p", venv_py, "wandb==0.18.6", "huggingface-hub==0.26.2"], check=True)
res = subprocess.run([venv_py, "/tmp/step1x3d_infer.py"], capture_output=True, text=True)
if res.stdout:
    print(res.stdout[-6000:], flush=True)
if res.stderr:
    print(res.stderr[-6000:], flush=True)
if res.returncode != 0:
    raise RuntimeError(f"step1x3d_infer failed with {res.returncode}")
