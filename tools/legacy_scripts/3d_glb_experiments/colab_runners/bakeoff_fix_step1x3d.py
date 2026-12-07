import subprocess

venv_py = "/content/venvs/step1x3d/bin/python"
subprocess.run(["uv", "pip", "install", "-p", venv_py, "setuptools==75.8.0"], check=True)
subprocess.run([venv_py, "/tmp/step1x3d_infer.py"], check=True)
