#!/usr/bin/env python3
"""
Phase 2 Remote Colab A100/L4 Runner: Custom Wan2.1-I2V-14B-480P 360-deg Botanical Orbit LoRA
via kohya-ss/musubi-tuner + Same-Session Zero-Shot Blind Inference on Real Psy Garden V3 PNGs.

Stages:
  0. Hardware detection + isolated uv venv (/content/venvs/musubi, Python 3.11) + musubi-tuner setup
  1. Unpack /content/phase2_in/phase1b_dataset.tar.gz, rewrite dataset_config.toml, download
     Wan2.1-I2V-14B-480P weights via dynamically probed HuggingFace filenames, pre-cache VAE/CLIP/T5
  2. Train LoRA (dim=32, alpha=16, 20 epochs, save every 5 epochs, auto VRAM blocks_to_swap guard)
  3. Same-session zero-shot blind inference on held-out real V3 PNGs (/content/phase2_test/*.png)
     using BOTH epoch 10 and epoch 20 checkpoints with explicit caption style disentanglement
     (omitting "3d_npr_render" from positive prompt and adding it to negative prompt).

Usage on Colab:
  python3 /content/phase2_train_wan21_lora.py
  python3 /content/phase2_train_wan21_lora.py --epochs 20 --steps 25
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# ---------------------------------------------------------------------------
# Canonical Colab Remote Paths & Defaults
# ---------------------------------------------------------------------------
VENV_DIR = Path("/content/venvs/musubi")
MUSUBI_DIR = Path("/content/musubi-tuner")
MODELS_DIR = Path("/content/models/wan21")
IN_ARCHIVE = Path("/content/phase2_in/phase1b_dataset.tar.gz")
DATA_DIR = Path("/content/phase2_data")
TEST_DIR = Path("/content/phase2_test")
OUT_DIR = Path("/content/phase2_out")
LORA_DIR = OUT_DIR / "lora"
BLIND_DIR = OUT_DIR / "blind_test"
METRICS_PATH = OUT_DIR / "metrics_phase2.json"

LORA_OUTPUT_NAME = "psygarden_orbit360cw"

# Caption Style Disentanglement:
# Training captions include "3d_npr_render" + "psygarden_orbit360cw".
# At inference on real hand-drawn V3 PNGs, we OMIT "3d_npr_render" from positive
# and explicitly penalize it in negative so motion transfers WITHOUT 3D plastic style leakage.
BLIND_NEG_PROMPT = (
    "3d_npr_render, 3d cg render, plastic, blurry, camera zoom, morphing, "
    "flickering, gray background, flat cardboard, text, watermark, dark shadows"
)
CLEAN_V2_NEG_PROMPT = (
    "blurry, static, freeze, camera zoom, camera pan, scene cut, morphing, "
    "flickering, gray background, flat cardboard, potted plant, flower pot, flowerpot, "
    "text, watermark, dark shadows"
)
ACTIVE_LOG_PATH = OUT_DIR / "phase2_live.log"

KNOWN_PLANT_DESCS: Dict[str, str] = {
    "plant_0134": "a golden ginkgo tree with delicate yellow fan-shaped leaves and dark branches",
    "plant_0050": "a golden barrel cactus with bright yellow spines and golden crown flowers",
    "plant_0000": "a lush ornamental potted green foliage plant with organic leaves",
    "plant_0177": "a blooming ornamental botanical garden plant with crisp leaves and flowers",
}

PINNED_PIP_PACKAGES: Tuple[str, ...] = (
    "torch==2.5.1+cu124",
    "torchvision==0.20.1+cu124",
    "diffusers==0.33.1",
    "transformers==4.51.3",
    "accelerate==1.6.0",
    "safetensors==0.5.3",
    "huggingface-hub==0.30.2",
    "bitsandbytes==0.45.5",
    "einops",
    "easydict",
    "ftfy",
    "opencv-python-headless",
    "pillow",
    "imageio",
    "imageio-ffmpeg",
    "scipy",
    "tqdm",
    "toml",
    "voluptuous",
    "hf-xet",
    "av",
    "ascii-magic",
    "psutil",
    "sentencepiece",
    "protobuf",
)


# ---------------------------------------------------------------------------
# Metrics Persistence & Hardware Probe Helpers
# ---------------------------------------------------------------------------
def save_metrics(metrics: Dict[str, Any], path: Path = METRICS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(metrics, indent=2))
    tmp.replace(path)


def probe_hardware() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "gpu_name": "unknown",
        "vram_gb": 0.0,
        "driver_version": "unknown",
        "ram_gb": 0.0,
        "content_free_gb": 0.0,
    }
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            text=True,
        ).strip()
        if out:
            line = out.splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 3:
                info["gpu_name"] = parts[0]
                info["vram_gb"] = round(float(parts[1]) / 1024.0, 2)
                info["driver_version"] = parts[2]
    except Exception as exc:
        print(f"[warn] nvidia-smi probe failed: {exc}", flush=True)

    try:
        meminfo = Path("/proc/meminfo").read_text()
        m = re.search(r"MemTotal:\s+(\d+)\s+kB", meminfo)
        if m:
            info["ram_gb"] = round(int(m.group(1)) / (1024.0 * 1024.0), 2)
    except Exception:
        pass

    try:
        disk_root = "/content" if Path("/content").exists() else "/"
        _, _, free = shutil.disk_usage(disk_root)
        info["content_free_gb"] = round(free / (1024.0**3), 2)
    except Exception:
        pass

    return info


def select_train_blocks_to_swap(vram_gb: float, dit_precision: str = "fp8", train_fp8_base: bool = True) -> int:
    """Auto-hardware VRAM guard for Wan2.1-I2V-14B training."""
    if not train_fp8_base and dit_precision == "bf16":
        if vram_gb < 35.0:
            return 28
        if vram_gb < 55.0:
            return 20  # Pure BF16 14B (~28.5GB): keep ~20 blocks swapped on A100-40GB
        return 0
    if vram_gb < 35.0:
        return 24  # L4 24GB / 3090
    if vram_gb < 55.0:
        return 4 if train_fp8_base else 8  # A100-40GB
    return 0       # A100-80GB / H100


def select_infer_blocks_to_swap(vram_gb: float, dit_precision: str = "fp8") -> int:
    """Auto-hardware VRAM guard for Wan2.1-I2V-14B inference."""
    if dit_precision == "bf16":
        if vram_gb < 30.0:
            return 24  # L4 24GB
        if vram_gb < 55.0:
            return 8   # A100-40GB (~29.4 GB peak)
        return 0
    if vram_gb < 35.0:
        return 20  # L4 24GB FP8
    return 0       # A100-40GB / A100-80GB FP8


def build_blind_prompt(plant_id: str) -> str:
    desc = KNOWN_PLANT_DESCS.get(
        plant_id,
        "a hand-drawn botanical garden plant with crisp leaves and natural organic volume",
    )
    return (
        f"a botanical ink and watercolor illustration of {desc} on a solid pure white studio background, "
        f"psygarden_orbit360cw smooth steady clockwise 360 degree turntable rotation in place, "
        f"constant scale, fixed camera angle, pure white background"
    )


def build_remote_dataset_toml(
    videos_dir: Path,
    cache_dir: Path,
    size: int = 512,
    frames: int = 81,
    fps: float = 16.0,
) -> str:
    return (
        "[general]\n"
        f"resolution = [{int(size)}, {int(size)}]\n"
        'caption_extension = ".txt"\n'
        "batch_size = 1\n"
        "enable_bucket = false\n"
        "bucket_no_upscale = false\n\n"
        "[[datasets]]\n"
        f'video_directory = "{str(videos_dir)}"\n'
        f'cache_directory = "{str(cache_dir)}"\n'
        f"target_frames = [{int(frames)}]\n"
        'frame_extraction = "head"\n'
        f"source_fps = {float(fps):.1f}\n"
        "num_repeats = 1\n"
    )


# ---------------------------------------------------------------------------
# Subprocess Streaming + Live Peak VRAM Monitor
# ---------------------------------------------------------------------------
class PeakVramMonitor:
    """Background daemon polling nvidia-smi memory.used while a training/inference subprocess runs."""

    def __init__(self, interval_sec: float = 1.0) -> None:
        self.interval_sec = interval_sec
        self.peak_mb: float = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _poll_once(self) -> None:
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                val = float(out.splitlines()[0].strip())
                if val > self.peak_mb:
                    self.peak_mb = val
        except Exception:
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            self._poll_once()
            self._stop.wait(self.interval_sec)

    def __enter__(self) -> "PeakVramMonitor":
        self._poll_once()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._poll_once()

    @property
    def peak_gb(self) -> float:
        return round(self.peak_mb / 1024.0, 2)


def run_stream(
    cmd: Sequence[str],
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[Path] = None,
    track_vram: bool = False,
) -> Tuple[float, float]:
    """Run command with live line-by-line stdout/stderr streaming + persistent log file. Returns (elapsed_sec, peak_vram_gb)."""
    cmd_line = "+ " + " ".join(str(c) for c in cmd)
    print(cmd_line, flush=True)
    log_path = ACTIVE_LOG_PATH
    log_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    mon = PeakVramMonitor(interval_sec=1.0) if track_vram else None
    if mon is not None:
        mon.__enter__()
    try:
        with log_path.open("a", encoding="utf-8", buffering=1) as log_f:
            log_f.write(cmd_line + "\n")
            proc = subprocess.Popen(
                [str(c) for c in cmd],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
                cwd=str(cwd) if cwd is not None else None,
            )
            assert proc.stdout is not None
            tail_lines: List[str] = []
            for line in proc.stdout:
                print(line, end="", flush=True)
                log_f.write(line)
                tail_lines.append(line)
                if len(tail_lines) > 80:
                    tail_lines.pop(0)
            rc = proc.wait()
        elapsed = time.perf_counter() - t0
        if rc != 0:
            raise RuntimeError(
                f"Command failed (rc={rc}) after {elapsed:.1f}s: {cmd}\n"
                f"--- LAST OUTPUT ---\n{''.join(tail_lines[-40:])}"
            )
    finally:
        if mon is not None:
            mon.__exit__(None, None, None)

    peak_gb = mon.peak_gb if mon is not None else 0.0
    return round(elapsed, 2), peak_gb


def build_musubi_env(repo_dir: Path = MUSUBI_DIR) -> Dict[str, str]:
    env = os.environ.copy()
    py_paths = [str(repo_dir / "src"), str(repo_dir / "src" / "musubi_tuner"), str(repo_dir)]
    existing = env.get("PYTHONPATH", "")
    if existing:
        py_paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
    return env


def parse_help_flags(help_text: str) -> Set[str]:
    return set(re.findall(r"--[a-zA-Z0-9][a-zA-Z0-9_-]*", help_text))


def inspect_script_flags(venv_py: Path, script_path: Path, env: Dict[str, str]) -> Set[str]:
    res = subprocess.run(
        [str(venv_py), str(script_path), "--help"],
        capture_output=True,
        text=True,
        env=env,
    )
    combined = (res.stdout or "") + "\n" + (res.stderr or "")
    flags = parse_help_flags(combined)
    if res.returncode != 0 and not flags:
        raise RuntimeError(f"Failed to inspect --help of {script_path}:\n{combined[-2000:]}")
    return flags


def find_musubi_scripts(repo_dir: Path) -> Dict[str, Path]:
    names = (
        "wan_cache_latents.py",
        "wan_cache_text_encoder_outputs.py",
        "wan_train_network.py",
        "wan_generate_video.py",
    )
    found: Dict[str, Path] = {}
    for name in names:
        candidates = [
            repo_dir / "src" / "musubi_tuner" / name,
            repo_dir / name,
        ]
        hit = next((c for c in candidates if c.exists()), None)
        if hit is None:
            matches = list(repo_dir.rglob(name))
            hit = matches[0] if matches else None
        if hit is None:
            raise FileNotFoundError(f"Could not locate {name} inside {repo_dir}")
        found[name] = hit
    return found


def resolve_lora_network_module(venv_py: Path, env: Dict[str, str]) -> str:
    """Resolve whether networks.lora_wan or musubi_tuner.networks.lora_wan imports cleanly."""
    for mod in ("networks.lora_wan", "musubi_tuner.networks.lora_wan"):
        chk = subprocess.run(
            [str(venv_py), "-c", f"import importlib; importlib.import_module({mod!r}); print('OK')"],
            capture_output=True,
            text=True,
            env=env,
        )
        if chk.returncode == 0 and "OK" in chk.stdout:
            return mod
    return "networks.lora_wan"


def patch_musubi_bf16_lora_memory(musubi_dir: Path = MUSUBI_DIR) -> Dict[str, str]:
    """Fix upstream musubi-tuner OOM when merging fp32 LoRA into bf16 DiT with blocks_to_swap > 0."""
    status: Dict[str, str] = {}
    model_py = musubi_dir / "src" / "musubi_tuner" / "wan" / "modules" / "model.py"
    model_src = model_py.read_text(encoding="utf-8")
    orig_model_src = model_src

    target_call = (
        "    sd = load_safetensors_with_lora_and_fp8(\n"
        "        model_files=dit_path,\n"
        "        lora_weights_list=lora_weights_list,\n"
        "        lora_multipliers=lora_multipliers,\n"
        "        fp8_optimization=fp8_scaled,\n"
        "        calc_device=device,\n"
        "        move_to_device=(loading_device == device),\n"
    )
    if "dit_weight_dtype=dit_weight_dtype," not in model_src:
        if target_call not in model_src:
            raise RuntimeError(f"Expected load_safetensors_with_lora_and_fp8 call not found in {model_py}")
        model_src = model_src.replace(target_call, target_call + "        dit_weight_dtype=dit_weight_dtype,\n", 1)

    assign_line = "    info = model.load_state_dict(sd, strict=True, assign=True)\n"
    if assign_line + "    del sd\n" not in model_src:
        if assign_line not in model_src:
            raise RuntimeError(f"Expected assign load_state_dict line not found in {model_py}")
        model_src = model_src.replace(assign_line, assign_line + "    del sd\n", 1)

    if model_src != orig_model_src:
        model_py.write_text(model_src, encoding="utf-8")
        status["model_py"] = "patched"
    else:
        status["model_py"] = "already_patched"

    lora_py = musubi_dir / "src" / "musubi_tuner" / "utils" / "lora_utils.py"
    lora_src = lora_py.read_text(encoding="utf-8")
    orig_lora_src = lora_src

    hook_tail = (
        "            if not keep_on_calc_device and original_device != calc_device:\n"
        "                model_weight = model_weight.to(original_device)  # move back to original device\n"
    )
    cast_guard = (
        "            if not fp8_optimization and dit_weight_dtype is not None and model_weight.dtype != dit_weight_dtype:\n"
        "                model_weight = model_weight.to(dit_weight_dtype)\n"
    )
    if cast_guard not in lora_src:
        if hook_tail not in lora_src:
            raise RuntimeError(f"Expected weight_hook_func return block not found in {lora_py}")
        lora_src = lora_src.replace(hook_tail, cast_guard + hook_tail, 1)

    if lora_src != orig_lora_src:
        lora_py.write_text(lora_src, encoding="utf-8")
        status["lora_utils_py"] = "patched"
    else:
        status["lora_utils_py"] = "already_patched"

    print(f"Musubi BF16 LoRA merge patch status: {status}", flush=True)
    return status


# ---------------------------------------------------------------------------
# Stage 0: Clean Venv & Musubi-Tuner Setup
# ---------------------------------------------------------------------------
def setup_environment(venv_dir: Path, musubi_dir: Path) -> Tuple[Path, Path, Dict[str, Path], Dict[str, str], float]:
    t0 = time.perf_counter()
    venv_py = venv_dir / "bin" / "python"
    venv_acc = venv_dir / "bin" / "accelerate"

    check_import_cmd = [
        str(venv_py),
        "-c",
        (
            "import torch, torchvision, diffusers, transformers, accelerate, safetensors, huggingface_hub, "
            "bitsandbytes, cv2, PIL, imageio, scipy, toml, voluptuous, av, psutil; "
            "print('ENV_OK', torch.__version__, diffusers.__version__, transformers.__version__, accelerate.__version__)"
        ),
    ]

    venv_ready = False
    if venv_py.exists() and venv_acc.exists():
        chk = subprocess.run(check_import_cmd, capture_output=True, text=True)
        if chk.returncode == 0 and "ENV_OK" in chk.stdout:
            print("Reusing existing musubi venv:", chk.stdout.strip(), flush=True)
            venv_ready = True

    if not venv_ready:
        if not shutil.which("uv"):
            run_stream(["pip", "install", "-q", "uv"])
        if venv_dir.exists():
            shutil.rmtree(venv_dir)
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        run_stream(["uv", "venv", "--python", "3.11", str(venv_dir)])
        run_stream(
            [
                "uv",
                "pip",
                "install",
                "-p",
                str(venv_py),
                "--extra-index-url",
                "https://download.pytorch.org/whl/cu124",
                "--index-strategy",
                "unsafe-best-match",
                *PINNED_PIP_PACKAGES,
            ]
        )
        run_stream(check_import_cmd)

    if not (musubi_dir / ".git").exists():
        if musubi_dir.exists():
            shutil.rmtree(musubi_dir)
        run_stream(["git", "clone", "--depth", "1", "https://github.com/kohya-ss/musubi-tuner.git", str(musubi_dir)])
    else:
        print(f"Reusing existing musubi-tuner repo at {musubi_dir}", flush=True)

    run_stream(["uv", "pip", "install", "-p", str(venv_py), "--no-deps", "-e", str(musubi_dir)])
    patch_musubi_bf16_lora_memory(musubi_dir)
    scripts = find_musubi_scripts(musubi_dir)
    env = build_musubi_env(musubi_dir)
    print("Resolved musubi-tuner scripts:", {k: str(v) for k, v in scripts.items()}, flush=True)
    return venv_py, venv_acc, scripts, env, round(time.perf_counter() - t0, 2)


# ---------------------------------------------------------------------------
# Stage 1A: Unpack Dataset & Dynamic HF Weight Resolution/Download
# ---------------------------------------------------------------------------
def unpack_and_configure_dataset(
    archive_path: Path,
    data_dir: Path,
    size: int = 512,
    frames: int = 81,
) -> Tuple[Path, Path, int]:
    data_dir.mkdir(parents=True, exist_ok=True)
    if not archive_path.exists():
        # Allow already-unpacked videos directory if archive was cleaned up
        existing_vids = list(data_dir.rglob("*.mp4"))
        if not existing_vids:
            raise FileNotFoundError(f"Dataset archive missing: {archive_path}")
    else:
        print(f"Unpacking {archive_path} -> {data_dir} ...", flush=True)
        with tarfile.open(archive_path, "r:*") as tf:
            tf.extractall(path=data_dir)

    # Locate videos/ folder regardless of whether archive had a top-level wrapper folder
    videos_dir: Optional[Path] = None
    for cand in [data_dir / "videos", data_dir / "phase1b_dataset" / "videos"]:
        if cand.is_dir() and any(cand.glob("*.mp4")):
            videos_dir = cand
            break
    if videos_dir is None:
        all_mp4s = sorted(p for p in data_dir.rglob("*.mp4") if "blind_test" not in str(p))
        if not all_mp4s:
            raise RuntimeError(f"No .mp4 training videos found under {data_dir}")
        videos_dir = all_mp4s[0].parent

    # Flatten/normalize to /content/phase2_data/videos if nested so remote config path is canonical
    canonical_videos = data_dir / "videos"
    if videos_dir.resolve() != canonical_videos.resolve():
        if canonical_videos.exists() or canonical_videos.is_symlink():
            if canonical_videos.is_symlink():
                canonical_videos.unlink()
            else:
                shutil.rmtree(canonical_videos)
        canonical_videos.symlink_to(videos_dir.resolve())

    mp4s = sorted(canonical_videos.glob("*.mp4"))
    txts = sorted(canonical_videos.glob("*.txt"))
    if not mp4s:
        raise RuntimeError(f"Empty training video directory: {canonical_videos}")
    if len(txts) < len(mp4s):
        raise RuntimeError(f"Missing caption .txt files: found {len(txts)} txts for {len(mp4s)} mp4s")

    cache_dir = data_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    toml_path = data_dir / "dataset_config.toml"
    toml_path.write_text(build_remote_dataset_toml(canonical_videos, cache_dir, size=size, frames=frames))
    print(
        f"Dataset ready: {len(mp4s)} videos & {len(txts)} captions in {canonical_videos}; "
        f"config -> {toml_path}",
        flush=True,
    )
    return toml_path, canonical_videos, len(mp4s)


def resolve_and_download_weights(
    venv_py: Path,
    models_dir: Path,
    env: Dict[str, str],
    dit_precision: str = "fp8",
) -> Dict[str, str]:
    """
    Probe HuggingFace repos via HfApi().list_repo_files() inside the isolated venv and download:
      - DiT:  Comfy-Org/Wan_2.1_ComfyUI_repackaged (i2v 480p 14B fp8_e4m3fn or pure bf16)
      - VAE:  Comfy-Org/Wan_2.1_ComfyUI_repackaged (wan_2.1_vae.safetensors, fallback Wan-AI Wan2.1_VAE.pth)
      - CLIP: Wan-AI/Wan2.1-I2V-14B-480P (models_clip_open-clip-xlm-roberta-large-vit-huge-14.pth)
      - T5:   Wan-AI/Wan2.1-I2V-14B-480P (models_t5_umt5-xxl-enc-bf16.pth)
    """
    models_dir.mkdir(parents=True, exist_ok=True)
    out_json = models_dir / f"_resolved_{dit_precision}_weights.json"

    helper_py = r'''
import json, sys
from pathlib import Path
from huggingface_hub import HfApi, hf_hub_download

models_dir = Path(sys.argv[1])
out_json = Path(sys.argv[2])
dit_precision = sys.argv[3] if len(sys.argv) > 3 else "fp8"
api = HfApi()

comfy_repo = "Comfy-Org/Wan_2.1_ComfyUI_repackaged"
wan_repo = "Wan-AI/Wan2.1-I2V-14B-480P"

print(f"Probing HuggingFace file lists ({dit_precision}): {comfy_repo} & {wan_repo} ...", flush=True)
comfy_files = api.list_repo_files(comfy_repo)
wan_files = api.list_repo_files(wan_repo)

def pick_file(files, exact_prefs, match_predicates):
    file_set = set(files)
    for ex in exact_prefs:
        if ex in file_set:
            return ex
    for pred in match_predicates:
        hits = sorted(f for f in files if pred(f.lower()))
        if hits:
            return hits[0]
    return None

if dit_precision == "bf16":
    dit_exact = [
        "split_files/diffusion_models/wan2.1_i2v_480p_14B_bf16.safetensors",
        "split_files/diffusion_models/wan2.1_i2v_480p_14B_fp16.safetensors",
    ]
    dit_preds = [
        lambda f: "i2v" in f and "480p" in f and "14b" in f and "bf16" in f and f.endswith(".safetensors"),
        lambda f: "i2v" in f and "480p" in f and "14b" in f and "fp16" in f and f.endswith(".safetensors"),
    ]
else:
    dit_exact = [
        "split_files/diffusion_models/wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors",
        "split_files/diffusion_models/wan2.1_i2v_480p_14B_fp8_scaled.safetensors",
        "split_files/diffusion_models/wan2.1_i2v_480p_14B_bf16.safetensors",
    ]
    dit_preds = [
        lambda f: "i2v" in f and "480p" in f and "14b" in f and "fp8" in f and f.endswith(".safetensors"),
        lambda f: "i2v" in f and "480p" in f and "14b" in f and "bf16" in f and f.endswith(".safetensors"),
    ]

dit_file = pick_file(comfy_files, dit_exact, dit_preds)
if not dit_file:
    raise RuntimeError(f"Could not find Wan2.1 I2V 480P 14B DiT in {comfy_repo}")

vae_repo, vae_file = comfy_repo, pick_file(
    comfy_files,
    ["split_files/vae/wan_2.1_vae.safetensors"],
    [lambda f: "vae" in f and "2.1" in f and f.endswith(".safetensors")],
)
if not vae_file:
    vae_repo = wan_repo
    vae_file = pick_file(
        wan_files,
        ["Wan2.1_VAE.pth"],
        [lambda f: "vae" in f and (f.endswith(".pth") or f.endswith(".safetensors"))],
    )
if not vae_file:
    raise RuntimeError("Could not locate Wan2.1 VAE in either HF repo")

clip_file = pick_file(
    wan_files,
    ["models_clip_open-clip-xlm-roberta-large-vit-huge-14.pth"],
    [lambda f: "clip" in f and (f.endswith(".pth") or f.endswith(".safetensors"))],
)
if not clip_file:
    raise RuntimeError(f"Could not locate CLIP vision weights in {wan_repo}")

t5_file = pick_file(
    wan_files,
    ["models_t5_umt5-xxl-enc-bf16.pth"],
    [lambda f: "umt5" in f and "bf16" in f and (f.endswith(".pth") or f.endswith(".safetensors"))],
)
if not t5_file:
    raise RuntimeError(f"Could not locate UMT5-XXL weights in {wan_repo}")

specs = [
    ("dit", comfy_repo, dit_file),
    ("vae", vae_repo, vae_file),
    ("clip", wan_repo, clip_file),
    ("t5", wan_repo, t5_file),
]
resolved = {}
for key, repo, fname in specs:
    print(f"Downloading [{key}] {repo} :: {fname} ...", flush=True)
    local_p = hf_hub_download(
        repo_id=repo,
        filename=fname,
        local_dir=str(models_dir),
    )
    p = Path(local_p)
    sz_gb = p.stat().st_size / (1024**3)
    print(f"  -> {p} ({sz_gb:.2f} GB)", flush=True)
    resolved[key] = str(p)
    resolved[f"{key}_repo_file"] = f"{repo}/{fname}"

out_json.write_text(json.dumps(resolved, indent=2))
print("WEIGHTS_READY", flush=True)
'''
    helper_path = Path("/tmp/phase2_download_weights.py")
    helper_path.write_text(helper_py)
    run_stream([str(venv_py), "-u", str(helper_path), str(models_dir), str(out_json), dit_precision], env=env)
    return json.loads(out_json.read_text())


# ---------------------------------------------------------------------------
# Stage 1B: Pre-cache Latents + CLIP + T5
# ---------------------------------------------------------------------------
def run_precache(
    venv_py: Path,
    scripts: Dict[str, Path],
    dataset_toml: Path,
    weights: Dict[str, str],
    vram_gb: float,
    env: Dict[str, str],
) -> Dict[str, Any]:
    lat_script = scripts["wan_cache_latents.py"]
    txt_script = scripts["wan_cache_text_encoder_outputs.py"]

    lat_flags = inspect_script_flags(venv_py, lat_script, env)
    lat_cmd: List[str] = [
        str(venv_py),
        "-u",
        str(lat_script),
        "--dataset_config",
        str(dataset_toml),
        "--vae",
        weights["vae"],
    ]
    if "--clip" in lat_flags:
        lat_cmd += ["--clip", weights["clip"]]
    if "--i2v" in lat_flags:
        lat_cmd.append("--i2v")
    if vram_gb < 32.0 and "--vae_cache_cpu" in lat_flags:
        lat_cmd.append("--vae_cache_cpu")
    if "--skip_existing" in lat_flags:
        lat_cmd.append("--skip_existing")

    print("\n=== Stage 1B-1: Pre-caching VAE Latents + CLIP Vision Embeddings ===", flush=True)
    lat_sec, lat_vram = run_stream(lat_cmd, env=env, track_vram=True)

    txt_flags = inspect_script_flags(venv_py, txt_script, env)
    txt_cmd: List[str] = [
        str(venv_py),
        "-u",
        str(txt_script),
        "--dataset_config",
        str(dataset_toml),
        "--t5",
        weights["t5"],
        "--batch_size",
        "8" if vram_gb >= 26.0 else "4",
    ]
    if vram_gb < 32.0 and "--fp8_t5" in txt_flags:
        txt_cmd.append("--fp8_t5")
    if "--skip_existing" in txt_flags:
        txt_cmd.append("--skip_existing")

    print("\n=== Stage 1B-2: Pre-caching UMT5-XXL Text Encoder Outputs ===", flush=True)
    txt_sec, txt_vram = run_stream(txt_cmd, env=env, track_vram=True)

    return {
        "latents_sec": lat_sec,
        "latents_peak_vram_gb": lat_vram,
        "text_sec": txt_sec,
        "text_peak_vram_gb": txt_vram,
        "total_cache_sec": round(lat_sec + txt_sec, 2),
    }


# ---------------------------------------------------------------------------
# Stage 2: Train Wan2.1-I2V-14B LoRA via musubi-tuner
# ---------------------------------------------------------------------------
def build_train_command(
    venv_acc: Path,
    train_script: Path,
    train_flags: Set[str],
    weights: Dict[str, str],
    dataset_toml: Path,
    lora_dir: Path,
    network_module: str,
    vram_gb: float,
    output_name: str = LORA_OUTPUT_NAME,
    epochs: int = 20,
    save_every_n_epochs: int = 5,
    dim: int = 32,
    alpha: int = 16,
    lr: float = 2e-4,
    warmup_steps: int = 36,
    flow_shift: float = 5.0,
    seed: int = 42,
    dit_precision: str = "fp8",
    train_fp8_base: bool = True,
    max_train_steps: Optional[int] = None,
    blocks_to_swap_override: Optional[int] = None,
) -> Tuple[List[str], int]:
    blocks_to_swap = (
        int(blocks_to_swap_override)
        if blocks_to_swap_override is not None
        else select_train_blocks_to_swap(vram_gb, dit_precision=dit_precision, train_fp8_base=train_fp8_base)
    )
    cmd: List[str] = [
        str(venv_acc),
        "launch",
        "--num_cpu_threads_per_process",
        "1",
        "--mixed_precision",
        "bf16",
        str(train_script),
        "--task",
        "i2v-14B",
        "--dit",
        weights["dit"],
        "--dataset_config",
        str(dataset_toml),
    ]

    if "--sdpa" in train_flags:
        cmd.append("--sdpa")
    elif "--attn_mode" in train_flags:
        cmd += ["--attn_mode", "sdpa"]

    cmd += [
        "--mixed_precision",
        "bf16",
    ]
    if train_fp8_base and "--fp8_base" in train_flags:
        cmd.append("--fp8_base")

    cmd += [
        "--optimizer_type",
        "adamw8bit",
        "--learning_rate",
        f"{lr}",
        "--lr_scheduler",
        "cosine",
        "--lr_warmup_steps",
        str(warmup_steps),
        "--gradient_checkpointing",
        "--max_data_loader_n_workers",
        "2",
        "--persistent_data_loader_workers",
        "--network_module",
        network_module,
        "--network_dim",
        str(dim),
        "--network_alpha",
        str(alpha),
        "--timestep_sampling",
        "shift",
        "--discrete_flow_shift",
        f"{flow_shift}",
        *(["--max_train_steps", str(int(max_train_steps))] if max_train_steps is not None and "--max_train_steps" in train_flags else ["--max_train_epochs", str(epochs)]),
        "--save_every_n_epochs",
        str(save_every_n_epochs),
        "--seed",
        str(seed),
        "--output_dir",
        str(lora_dir),
        "--output_name",
        output_name,
    ]
    if blocks_to_swap > 0 and "--blocks_to_swap" in train_flags:
        cmd += ["--blocks_to_swap", str(blocks_to_swap)]

    return cmd, blocks_to_swap


def probe_auto_bf16_training(
    venv_acc: Path,
    train_script: Path,
    train_flags: Set[str],
    weights: Dict[str, str],
    dataset_toml: Path,
    probe_dir: Path,
    network_module: str,
    vram_gb: float,
    output_name: str,
    dim: int,
    alpha: int,
    lr: float,
    warmup_steps: int,
    flow_shift: float,
    seed: int,
    env: Dict[str, str],
    max_sec_per_step: float = 16.0,
) -> Tuple[bool, Dict[str, Any]]:
    """Run a 5-step pure-BF16 training smoke test on GPU; keep pure BF16 iff VRAM <= 37.5GB and fast enough."""
    if "--max_train_steps" not in train_flags:
        return True, {"probed": False, "reason": "no --max_train_steps flag; using bf16 directly"}

    if probe_dir.exists():
        shutil.rmtree(probe_dir)
    probe_dir.mkdir(parents=True, exist_ok=True)
    probe_cmd, swap_blocks = build_train_command(
        venv_acc=venv_acc,
        train_script=train_script,
        train_flags=train_flags,
        weights=weights,
        dataset_toml=dataset_toml,
        lora_dir=probe_dir,
        network_module=network_module,
        vram_gb=vram_gb,
        output_name=output_name + "_probe",
        epochs=1,
        save_every_n_epochs=999,
        dim=dim,
        alpha=alpha,
        lr=lr,
        warmup_steps=warmup_steps,
        flow_shift=flow_shift,
        seed=seed,
        dit_precision="bf16",
        train_fp8_base=False,
        max_train_steps=5,
    )
    print(f"\n=== Auto-BF16 5-Step Training Smoke Probe (blocks_to_swap={swap_blocks}) ===", flush=True)
    log_before = ACTIVE_LOG_PATH.stat().st_size if ACTIVE_LOG_PATH.exists() else 0
    try:
        probe_sec, peak_gb = run_stream(probe_cmd, env=env, track_vram=True)
        delta_txt = ""
        if ACTIVE_LOG_PATH.exists():
            with ACTIVE_LOG_PATH.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(log_before)
                delta_txt = f.read()
        step_times = [float(m) for m in re.findall(r"(\d+\.\d+)s/it", delta_txt)]
        it_rates = [float(m) for m in re.findall(r"(\d+\.\d+)it/s", delta_txt)]
        for r in it_rates:
            if r > 0:
                step_times.append(1.0 / r)
        med_sec_step = sorted(step_times)[len(step_times) // 2] if step_times else round(probe_sec / 5.0, 2)
        fast_enough = med_sec_step <= max_sec_per_step and peak_gb <= 37.8
        info = {
            "probed": True,
            "ok": True,
            "blocks_to_swap": swap_blocks,
            "probe_sec": probe_sec,
            "peak_vram_gb": peak_gb,
            "med_sec_per_step": round(med_sec_step, 2),
            "use_pure_bf16_train": fast_enough,
        }
        print(f"Auto-BF16 Probe Result: {info}", flush=True)
        return fast_enough, info
    except Exception as exc:
        info = {
            "probed": True,
            "ok": False,
            "blocks_to_swap": swap_blocks,
            "error": str(exc)[-600:],
            "use_pure_bf16_train": False,
        }
        print(f"Auto-BF16 Probe Failed -> falling back to --fp8_base training: {exc}", flush=True)
        return False, info
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)


def find_lora_checkpoint(lora_dir: Path, base_name: str, epoch: int, max_epochs: int) -> Optional[Path]:
    candidates = [
        lora_dir / f"{base_name}-{epoch:06d}.safetensors",
        lora_dir / f"{base_name}-epoch{epoch:02d}.safetensors",
    ]
    if epoch == max_epochs:
        candidates.insert(0, lora_dir / f"{base_name}.safetensors")
    for c in candidates:
        if c.exists():
            return c
    globs = sorted(lora_dir.glob(f"*{epoch:06d}*.safetensors"))
    if globs:
        return globs[0]
    if epoch == max_epochs:
        all_st = sorted(lora_dir.glob(f"{base_name}*.safetensors"), key=lambda p: p.stat().st_mtime, reverse=True)
        if all_st:
            return all_st[0]
    return None


# ---------------------------------------------------------------------------
# Stage 3: Same-Session Zero-Shot Blind Inference on Real Psy Garden V3 PNGs
# ---------------------------------------------------------------------------
def prepare_test_images(venv_py: Path, test_dir: Path, prep_dir: Path, size: int = 512) -> List[Tuple[str, Path]]:
    """
    Composite held-out real V3 PNGs (possibly RGBA transparent!) onto exact pure white (#FFFFFF)
    at 512x512 so wan_generate_video.py never sees black alpha backgrounds.
    """
    if not test_dir.exists():
        return []

    raw_pngs = sorted(p for p in test_dir.glob("*.png") if not p.name.startswith("."))
    # Prioritize canonical showdown plants first
    priority = {"plant_0134": 0, "plant_0050": 1, "plant_0000": 2, "plant_0177": 3}
    raw_pngs.sort(key=lambda p: (priority.get(p.stem, 99), p.stem))
    if not raw_pngs:
        return []

    prep_dir.mkdir(parents=True, exist_ok=True)
    helper_py = r'''
import json, sys
from pathlib import Path
from PIL import Image

prep_dir = Path(sys.argv[1])
size = int(sys.argv[2])
in_paths = [Path(p) for p in sys.argv[3:]]
out = []

for src in in_paths:
    im = Image.open(src).convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    comp = Image.alpha_composite(bg, im).convert("RGB")
    if comp.width == comp.height:
        final = comp.resize((size, size), Image.Resampling.LANCZOS)
    else:
        final = Image.new("RGB", (size, size), (255, 255, 255))
        comp.thumbnail((size - 16, size - 16), Image.Resampling.LANCZOS)
        final.paste(comp, ((size - comp.width) // 2, (size - comp.height) // 2))
    dst = prep_dir / f"{src.stem}_{size}.png"
    final.save(dst)
    out.append([src.stem, str(dst)])

print("PREPPED_JSON=" + json.dumps(out), flush=True)
'''
    helper_path = Path("/tmp/phase2_prep_test_pngs.py")
    helper_path.write_text(helper_py)
    res = subprocess.run(
        [str(venv_py), str(helper_path), str(prep_dir), str(size), *[str(p) for p in raw_pngs]],
        capture_output=True,
        text=True,
        check=True,
    )
    for line in res.stdout.splitlines():
        if line.startswith("PREPPED_JSON="):
            pairs = json.loads(line.split("=", 1)[1])
            return [(pid, Path(p)) for pid, p in pairs]
    return []


def build_infer_command(
    venv_py: Path,
    gen_script: Path,
    gen_flags: Set[str],
    weights: Dict[str, str],
    lora_ckpt: Path,
    image_path: Path,
    prompt: str,
    save_target: Path,
    vram_gb: float,
    neg_prompt: str = BLIND_NEG_PROMPT,
    size: int = 512,
    frames: int = 81,
    steps: int = 25,
    guidance_scale: float = 6.0,
    flow_shift: float = 5.0,
    lora_multiplier: float = 1.0,
    seed: int = 42,
    dit_precision: str = "fp8",
    infer_blocks_to_swap_override: Optional[int] = None,
) -> List[str]:
    cmd: List[str] = [
        str(venv_py),
        "-u",
        str(gen_script),
        "--task",
        "i2v-14B",
        "--dit",
        weights["dit"],
        "--vae",
        weights["vae"],
        "--t5",
        weights["t5"],
        "--clip",
        weights["clip"],
    ]

    img_flag = "--image_path" if "--image_path" in gen_flags else "--image"
    cmd += [img_flag, str(image_path)]

    cmd += [
        "--prompt",
        prompt,
    ]
    if "--negative_prompt" in gen_flags:
        cmd += ["--negative_prompt", neg_prompt]

    cmd += [
        "--video_size",
        str(size),
        str(size),
        "--video_length",
        str(frames),
        "--infer_steps",
        str(steps),
        "--guidance_scale",
        f"{guidance_scale}",
        "--flow_shift",
        f"{flow_shift}",
        "--seed",
        str(seed),
        "--save_path",
        str(save_target),
    ]

    if "--output_type" in gen_flags:
        cmd += ["--output_type", "video"]
    if "--fps" in gen_flags:
        cmd += ["--fps", "16"]

    if "--lora_weight" in gen_flags:
        cmd += ["--lora_weight", str(lora_ckpt)]
    if "--lora_multiplier" in gen_flags:
        cmd += ["--lora_multiplier", f"{lora_multiplier}"]

    if "--attn_mode" in gen_flags:
        cmd += ["--attn_mode", "sdpa"]
    elif "--sdpa" in gen_flags:
        cmd.append("--sdpa")

    if dit_precision == "fp8":
        if "--fp8" in gen_flags:
            cmd.append("--fp8")
        elif "--fp8_base" in gen_flags:
            cmd.append("--fp8_base")

    if vram_gb < 35.0 and "--fp8_t5" in gen_flags:
        cmd.append("--fp8_t5")

    swap = (
        int(infer_blocks_to_swap_override)
        if infer_blocks_to_swap_override is not None
        else select_infer_blocks_to_swap(vram_gb, dit_precision=dit_precision)
    )
    if swap > 0 and "--blocks_to_swap" in gen_flags:
        cmd += ["--blocks_to_swap", str(swap)]

    return cmd


def run_blind_tests(
    venv_py: Path,
    scripts: Dict[str, Path],
    weights: Dict[str, str],
    lora_dir: Path,
    test_dir: Path,
    prep_dir: Path,
    blind_dir: Path,
    metrics_path: Path,
    vram_gb: float,
    max_epochs: int,
    eval_epochs: Sequence[int],
    size: int,
    frames: int,
    steps: int,
    env: Dict[str, str],
    metrics: Dict[str, Any],
    output_name: str = LORA_OUTPUT_NAME,
    neg_prompt: str = BLIND_NEG_PROMPT,
    guidance_scale: float = 6.0,
    flow_shift: float = 5.0,
    lora_multiplier: float = 1.0,
    dit_precision: str = "fp8",
    infer_blocks_to_swap_override: Optional[int] = None,
) -> Dict[str, Any]:
    gen_script = scripts["wan_generate_video.py"]
    gen_flags = inspect_script_flags(venv_py, gen_script, env)
    test_items = prepare_test_images(venv_py, test_dir, prep_dir, size=size)
    if not test_items:
        print(f"[warn] No held-out test PNGs found in {test_dir}; skipping blind inference.", flush=True)
        return {}

    blind_dir.mkdir(parents=True, exist_ok=True)
    results: Dict[str, Any] = dict(metrics.get("blind_test") or {})

    for ep in eval_epochs:
        ckpt = find_lora_checkpoint(lora_dir, output_name, epoch=ep, max_epochs=max_epochs)
        if ckpt is None:
            print(f"[warn] Checkpoint for epoch {ep} not found in {lora_dir}; skipping.", flush=True)
            continue
        tag = f"ep{ep:02d}"
        for pid, prepped_png in test_items:
            key = f"{tag}_{pid}"
            final_mp4 = blind_dir / f"{key}.mp4"
            if final_mp4.is_file() and final_mp4.stat().st_size > 10_000 and key in results:
                print(f"=== Skipping completed Blind Test [{key}] ({final_mp4.stat().st_size} bytes) ===", flush=True)
                continue
            stage_dir = blind_dir / f"_stage_{key}"
            if stage_dir.exists():
                shutil.rmtree(stage_dir)
            stage_dir.mkdir(parents=True, exist_ok=True)
            stage_target = stage_dir / f"{key}.mp4"

            prompt = build_blind_prompt(pid)
            print(
                f"\n=== Stage 3 Blind Test [{key}] ({dit_precision}) ckpt={ckpt.name} "
                f"cfg={guidance_scale} shift={flow_shift} mult={lora_multiplier} ===",
                flush=True,
            )
            print(f"  prompt: {prompt}", flush=True)

            cmd = build_infer_command(
                venv_py=venv_py,
                gen_script=gen_script,
                gen_flags=gen_flags,
                weights=weights,
                lora_ckpt=ckpt,
                image_path=prepped_png,
                prompt=prompt,
                save_target=stage_target,
                vram_gb=vram_gb,
                neg_prompt=neg_prompt,
                size=size,
                frames=frames,
                steps=steps,
                guidance_scale=guidance_scale,
                flow_shift=flow_shift,
                lora_multiplier=lora_multiplier,
                dit_precision=dit_precision,
                infer_blocks_to_swap_override=infer_blocks_to_swap_override,
            )
            infer_sec, peak_gb = run_stream(cmd, env=env, track_vram=True)

            # Locate generated MP4 whether musubi-tuner treated --save_path as file or directory
            produced: Optional[Path] = None
            if stage_target.is_file() and stage_target.stat().st_size > 1000:
                produced = stage_target
            else:
                mp4s = sorted(stage_dir.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
                if mp4s:
                    produced = mp4s[0]
            if produced is None:
                raise RuntimeError(f"wan_generate_video.py finished but no MP4 found under {stage_dir}")

            shutil.move(str(produced), str(final_mp4))
            shutil.rmtree(stage_dir, ignore_errors=True)

            entry = {
                "checkpoint": str(ckpt),
                "epoch": ep,
                "plant_id": pid,
                "dit_precision": dit_precision,
                "guidance_scale": guidance_scale,
                "flow_shift": flow_shift,
                "lora_multiplier": lora_multiplier,
                "mp4_path": str(final_mp4),
                "mp4_bytes": final_mp4.stat().st_size,
                "infer_sec": infer_sec,
                "peak_vram_gb": peak_gb,
                "prompt": prompt,
                "negative_prompt": neg_prompt,
            }
            results[key] = entry
            metrics["blind_test"] = results
            save_metrics(metrics, metrics_path)
            print(f"  [BLIND DONE] {key}: {infer_sec:.1f}s, peak_vram={peak_gb:.2f}GB, bytes={entry['mp4_bytes']}", flush=True)

    return results


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 2 Colab Runner: Wan2.1-I2V-14B LoRA Training + Blind Inference")
    ap.add_argument("--archive", type=Path, default=IN_ARCHIVE)
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--test-dir", type=Path, default=TEST_DIR)
    ap.add_argument("--models-dir", type=Path, default=MODELS_DIR)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--save-every", type=int, default=5)
    ap.add_argument("--dim", type=int, default=32)
    ap.add_argument("--alpha", type=int, default=16)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--warmup-steps", type=int, default=36)
    ap.add_argument("--size", type=int, default=512)
    ap.add_argument("--frames", type=int, default=81)
    ap.add_argument("--steps", type=int, default=25)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--blocks-to-swap", type=int, default=None, help="Override auto VRAM blocks_to_swap for training")
    ap.add_argument("--infer-blocks-to-swap", type=int, default=None, help="Override blocks_to_swap for blind inference")
    ap.add_argument("--output-name", type=str, default=LORA_OUTPUT_NAME)
    ap.add_argument("--dit-precision", choices=("fp8", "bf16"), default="fp8")
    ap.add_argument("--train-mode", choices=("auto_bf16", "bf16", "fp8_base"), default="fp8_base")
    ap.add_argument("--train-flow-shift", type=float, default=5.0)
    ap.add_argument("--infer-flow-shift", type=float, default=5.0)
    ap.add_argument("--guidance-scale", type=float, default=6.0)
    ap.add_argument("--lora-multiplier", type=float, default=1.0)
    ap.add_argument("--clean-neg-prompt", action="store_true", help="Omit 3d_npr_render & penalize potted plants")
    ap.add_argument("--eval-epochs", nargs="+", type=int, default=[10, 20], help="Epochs to evaluate in Stage 3 blind test")
    ap.add_argument("--skip-cache", action="store_true")
    ap.add_argument("--skip-train", action="store_true")
    ap.add_argument("--skip-infer", action="store_true")
    args = ap.parse_args()

    global ACTIVE_LOG_PATH
    ACTIVE_LOG_PATH = args.out_dir / "phase2_live.log"
    neg_prompt = CLEAN_V2_NEG_PROMPT if args.clean_neg_prompt else BLIND_NEG_PROMPT

    t_all0 = time.perf_counter()
    lora_dir = args.out_dir / "lora"
    blind_dir = args.out_dir / "blind_test"
    metrics_path = args.out_dir / "metrics_phase2.json"
    for d in (args.out_dir, lora_dir, blind_dir):
        d.mkdir(parents=True, exist_ok=True)

    hw = probe_hardware()
    print("=== PHASE 2 HARDWARE ===", json.dumps(hw, indent=2), flush=True)

    metrics: Dict[str, Any] = {
        "stage": "init",
        "hardware": hw,
        "config": {
            "task": "i2v-14B",
            "output_name": args.output_name,
            "dit_precision": args.dit_precision,
            "train_mode": args.train_mode,
            "size": args.size,
            "frames": args.frames,
            "epochs": args.epochs,
            "save_every_n_epochs": args.save_every,
            "network_dim": args.dim,
            "network_alpha": args.alpha,
            "learning_rate": args.lr,
            "warmup_steps": args.warmup_steps,
            "train_flow_shift": args.train_flow_shift,
            "infer_flow_shift": args.infer_flow_shift,
            "guidance_scale": args.guidance_scale,
            "lora_multiplier": args.lora_multiplier,
            "clean_neg_prompt": args.clean_neg_prompt,
            "infer_steps": args.steps,
            "seed": args.seed,
            "eval_epochs": args.eval_epochs,
        },
        "setup": {},
        "weights": {},
        "cache": {},
        "train": {},
        "blind_test": {},
        "error": None,
    }
    if metrics_path.exists():
        try:
            old = json.loads(metrics_path.read_text())
            if isinstance(old.get("blind_test"), dict):
                metrics["blind_test"] = old["blind_test"]
        except Exception:
            pass
    save_metrics(metrics, metrics_path)

    try:
        # Stage 0: Venv & musubi-tuner
        print("\n=== Stage 0: Setting up isolated uv venv & musubi-tuner ===", flush=True)
        venv_py, venv_acc, scripts, env, setup_sec = setup_environment(VENV_DIR, MUSUBI_DIR)
        net_mod = resolve_lora_network_module(venv_py, env)
        metrics["stage"] = "setup_done"
        metrics["setup"] = {
            "setup_sec": setup_sec,
            "venv_py": str(venv_py),
            "network_module": net_mod,
            "scripts": {k: str(v) for k, v in scripts.items()},
        }
        save_metrics(metrics, metrics_path)

        # Stage 1A: Dataset & Weights
        print("\n=== Stage 1A: Unpacking dataset & downloading Wan2.1 weights ===", flush=True)
        dataset_toml, _, num_videos = unpack_and_configure_dataset(
            archive_path=args.archive,
            data_dir=args.data_dir,
            size=args.size,
            frames=args.frames,
        )
        t_dl0 = time.perf_counter()
        weights = resolve_and_download_weights(venv_py, args.models_dir, env, dit_precision=args.dit_precision)
        metrics["stage"] = "weights_ready"
        metrics["weights"] = {**weights, "download_sec": round(time.perf_counter() - t_dl0, 2), "num_train_videos": num_videos}
        save_metrics(metrics, metrics_path)

        # Stage 1B: Pre-cache Latents + CLIP + T5
        if not args.skip_cache:
            cache_stats = run_precache(
                venv_py=venv_py,
                scripts=scripts,
                dataset_toml=dataset_toml,
                weights=weights,
                vram_gb=float(hw["vram_gb"]),
                env=env,
            )
            metrics["stage"] = "cache_done"
            metrics["cache"] = cache_stats
            save_metrics(metrics, metrics_path)

        # Stage 2: Train LoRA
        if not args.skip_train:
            print("\n=== Stage 2: Training Wan2.1-I2V-14B LoRA via musubi-tuner ===", flush=True)
            train_script = scripts["wan_train_network.py"]
            train_flags = inspect_script_flags(venv_py, train_script, env)

            probe_info: Dict[str, Any] = {}
            if args.train_mode == "auto_bf16" and args.dit_precision == "bf16":
                use_pure_bf16, probe_info = probe_auto_bf16_training(
                    venv_acc=venv_acc,
                    train_script=train_script,
                    train_flags=train_flags,
                    weights=weights,
                    dataset_toml=dataset_toml,
                    probe_dir=args.out_dir / "_probe_bf16_lora",
                    network_module=net_mod,
                    vram_gb=float(hw["vram_gb"]),
                    output_name=args.output_name,
                    dim=args.dim,
                    alpha=args.alpha,
                    lr=args.lr,
                    warmup_steps=args.warmup_steps,
                    flow_shift=args.train_flow_shift,
                    seed=args.seed,
                    env=env,
                )
                train_fp8_base = not use_pure_bf16
            elif args.train_mode == "bf16":
                train_fp8_base = False
            else:
                train_fp8_base = True

            train_cmd, swap_blocks = build_train_command(
                venv_acc=venv_acc,
                train_script=train_script,
                train_flags=train_flags,
                weights=weights,
                dataset_toml=dataset_toml,
                lora_dir=lora_dir,
                network_module=net_mod,
                vram_gb=float(hw["vram_gb"]),
                output_name=args.output_name,
                epochs=args.epochs,
                save_every_n_epochs=args.save_every,
                dim=args.dim,
                alpha=args.alpha,
                lr=args.lr,
                warmup_steps=args.warmup_steps,
                flow_shift=args.train_flow_shift,
                seed=args.seed,
                dit_precision=args.dit_precision,
                train_fp8_base=train_fp8_base,
                blocks_to_swap_override=args.blocks_to_swap,
            )
            print(
                f"Auto VRAM guard: vram={hw['vram_gb']}GB dit={args.dit_precision} "
                f"train_fp8_base={train_fp8_base} -> blocks_to_swap={swap_blocks}",
                flush=True,
            )
            train_sec, train_peak_gb = run_stream(train_cmd, env=env, track_vram=True)
            saved_ckpts = sorted(str(p) for p in lora_dir.glob("*.safetensors"))
            metrics["stage"] = "train_done"
            metrics["train"] = {
                "train_sec": train_sec,
                "train_min": round(train_sec / 60.0, 2),
                "peak_vram_gb": train_peak_gb,
                "blocks_to_swap": swap_blocks,
                "train_fp8_base": train_fp8_base,
                "auto_probe": probe_info,
                "checkpoints": saved_ckpts,
            }
            save_metrics(metrics, metrics_path)
            print(f"Training finished in {train_sec / 60.0:.1f} min (peak VRAM {train_peak_gb:.2f} GB); checkpoints={saved_ckpts}", flush=True)

        # Stage 3: Same-Session Blind Inference on Real V3 PNGs
        if not args.skip_infer:
            blind_res = run_blind_tests(
                venv_py=venv_py,
                scripts=scripts,
                weights=weights,
                lora_dir=lora_dir,
                test_dir=args.test_dir,
                prep_dir=args.data_dir / "test_prepped",
                blind_dir=blind_dir,
                metrics_path=metrics_path,
                vram_gb=float(hw["vram_gb"]),
                max_epochs=args.epochs,
                eval_epochs=args.eval_epochs,
                size=args.size,
                frames=args.frames,
                steps=args.steps,
                env=env,
                metrics=metrics,
                output_name=args.output_name,
                neg_prompt=neg_prompt,
                guidance_scale=args.guidance_scale,
                flow_shift=args.infer_flow_shift,
                lora_multiplier=args.lora_multiplier,
                dit_precision=args.dit_precision,
                infer_blocks_to_swap_override=args.infer_blocks_to_swap,
            )
            metrics["stage"] = "done"
            metrics["blind_test"] = blind_res
            metrics["total_wall_sec"] = round(time.perf_counter() - t_all0, 2)
            save_metrics(metrics, metrics_path)

    except Exception:
        metrics["error"] = traceback.format_exc()
        metrics["total_wall_sec"] = round(time.perf_counter() - t_all0, 2)
        save_metrics(metrics, metrics_path)
        print("PHASE2_ERROR:\n" + metrics["error"], flush=True)
        raise

    print(f"\n=== PHASE 2 ALL DONE in {(time.perf_counter() - t_all0) / 60.0:.1f} min -> {metrics_path} ===", flush=True)


if __name__ == "__main__":
    main()
