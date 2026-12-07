#!/usr/bin/env python3
"""
Phase 2 BF16 Diagnostic Re-Inference Runner (Task #065).

Isolates FP8 inference color-blowout vs trained LoRA behavior by running Stage 3
`wan_generate_video.py` on the pure `bf16` Wan2.1-I2V-14B-480P base DiT (NO `--fp8`)
using already-trained `ep10` and `ep20` LoRA checkpoints from `phase2_out/lora/`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

VENV_DIR = Path("/content/venvs/musubi")
MUSUBI_DIR = Path("/content/musubi-tuner")
MODELS_DIR = Path("/content/models/wan21_bf16")
LORA_DIR = Path("/content/phase2_lora")
TEST_DIR = Path("/content/phase2_test")
PREP_DIR = Path("/content/phase2_bf16_prepped")
OUT_DIR = Path("/content/phase2_bf16_out")
METRICS_PATH = OUT_DIR / "metrics_bf16_reinfer.json"

BLIND_NEG_PROMPT = (
    "3d_npr_render, 3d cg render, plastic, blurry, camera zoom, morphing, "
    "flickering, gray background, flat cardboard, text, watermark, dark shadows"
)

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
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
            text=True,
        ).strip()
        if out:
            parts = [p.strip() for p in out.splitlines()[0].split(",")]
            if len(parts) >= 3:
                info["gpu_name"] = parts[0]
                info["vram_gb"] = round(float(parts[1]) / 1024.0, 2)
                info["driver_version"] = parts[2]
    except Exception as exc:
        print(f"[warn] nvidia-smi failed: {exc}", flush=True)

    try:
        meminfo = Path("/proc/meminfo").read_text()
        m = re.search(r"MemTotal:\s+(\d+)\s+kB", meminfo)
        if m:
            info["ram_gb"] = round(int(m.group(1)) / (1024.0 * 1024.0), 2)
    except Exception:
        pass

    try:
        _, _, free = shutil.disk_usage("/content" if Path("/content").exists() else "/")
        info["content_free_gb"] = round(free / (1024.0**3), 2)
    except Exception:
        pass
    return info


class PeakVramMonitor:
    """Polls GPU memory usage once per second during subprocess execution."""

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
    track_vram: bool = False,
) -> Tuple[float, float]:
    cmd_line = "+ " + " ".join(str(c) for c in cmd)
    print(cmd_line, flush=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    log_path = OUT_DIR / "phase2_bf16_live.log"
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
            )
            assert proc.stdout is not None
            tail: List[str] = []
            for line in proc.stdout:
                print(line, end="", flush=True)
                log_f.write(line)
                tail.append(line)
                if len(tail) > 80:
                    tail.pop(0)
            rc = proc.wait()
        elapsed = time.perf_counter() - t0
        if rc != 0:
            raise RuntimeError(
                f"Command failed (rc={rc}) after {elapsed:.1f}s: {cmd}\n"
                f"--- LAST OUTPUT ---\n{''.join(tail[-40:])}"
            )
    finally:
        if mon is not None:
            mon.__exit__(None, None, None)
    return round(elapsed, 2), (mon.peak_gb if mon is not None else 0.0)


def build_musubi_env(repo_dir: Path = MUSUBI_DIR) -> Dict[str, str]:
    env = os.environ.copy()
    py_paths = [str(repo_dir / "src"), str(repo_dir / "src" / "musubi_tuner"), str(repo_dir)]
    if env.get("PYTHONPATH"):
        py_paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
    return env


def patch_musubi_bf16_lora_memory(musubi_dir: Path = MUSUBI_DIR) -> Dict[str, str]:
    """Fix upstream musubi-tuner OOM when merging fp32 LoRA into bf16 DiT with blocks_to_swap > 0.

    load_wan_model() omitted `dit_weight_dtype=dit_weight_dtype` when calling
    load_safetensors_with_lora_and_fp8(), causing bf16 base weights merged with fp32 LoRA
    deltas to promote to ~56 GB fp32 in CPU RAM before model.to(bf16) duplicated another 28 GB.
    """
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
        model_src = model_src.replace(
            target_call,
            target_call + "        dit_weight_dtype=dit_weight_dtype,\n",
            1,
        )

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


def setup_environment(venv_dir: Path = VENV_DIR, musubi_dir: Path = MUSUBI_DIR) -> Tuple[Path, Path, Dict[str, str], float]:
    t0 = time.perf_counter()
    venv_py = venv_dir / "bin" / "python"

    check_cmd = [
        str(venv_py),
        "-c",
        (
            "import torch, torchvision, diffusers, transformers, accelerate, safetensors, huggingface_hub, "
            "bitsandbytes, cv2, PIL, imageio, scipy, toml, voluptuous, av, psutil; "
            "print('ENV_OK', torch.__version__, diffusers.__version__, transformers.__version__)"
        ),
    ]
    ready = False
    if venv_py.exists():
        chk = subprocess.run(check_cmd, capture_output=True, text=True)
        if chk.returncode == 0 and "ENV_OK" in chk.stdout:
            print("Reusing existing venv:", chk.stdout.strip(), flush=True)
            ready = True

    if not ready:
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
        run_stream(check_cmd)

    if not (musubi_dir / ".git").exists():
        if musubi_dir.exists():
            shutil.rmtree(musubi_dir)
        run_stream(["git", "clone", "--depth", "1", "https://github.com/kohya-ss/musubi-tuner.git", str(musubi_dir)])
    run_stream(["uv", "pip", "install", "-p", str(venv_py), "--no-deps", "-e", str(musubi_dir)])

    patch_musubi_bf16_lora_memory(musubi_dir)
    env = build_musubi_env(musubi_dir)
    gen_script = musubi_dir / "src" / "musubi_tuner" / "wan_generate_video.py"
    if not gen_script.exists():
        hits = list(musubi_dir.rglob("wan_generate_video.py"))
        if not hits:
            raise FileNotFoundError(f"wan_generate_video.py not found in {musubi_dir}")
        gen_script = hits[0]
    return venv_py, gen_script, env, round(time.perf_counter() - t0, 2)


def resolve_and_download_bf16_weights(venv_py: Path, models_dir: Path, env: Dict[str, str]) -> Dict[str, str]:
    models_dir.mkdir(parents=True, exist_ok=True)
    out_json = models_dir / "_resolved_bf16_weights.json"

    helper_py = r'''
import json, sys
from pathlib import Path
from huggingface_hub import HfApi, hf_hub_download

models_dir = Path(sys.argv[1])
out_json = Path(sys.argv[2])
api = HfApi()

comfy_repo = "Comfy-Org/Wan_2.1_ComfyUI_repackaged"
wan_repo = "Wan-AI/Wan2.1-I2V-14B-480P"

print(f"Probing HuggingFace repos: {comfy_repo} & {wan_repo} ...", flush=True)
comfy_files = api.list_repo_files(comfy_repo)
wan_files = api.list_repo_files(wan_repo)

def pick_file(files, exact_prefs, match_predicates):
    fset = set(files)
    for ex in exact_prefs:
        if ex in fset:
            return ex
    for pred in match_predicates:
        hits = sorted(f for f in files if pred(f.lower()))
        if hits:
            return hits[0]
    return None

dit_file = pick_file(
    comfy_files,
    [
        "split_files/diffusion_models/wan2.1_i2v_480p_14B_bf16.safetensors",
        "split_files/diffusion_models/wan2.1_i2v_480p_14B_fp16.safetensors",
    ],
    [
        lambda f: "i2v" in f and "480p" in f and "14b" in f and "bf16" in f and f.endswith(".safetensors"),
        lambda f: "i2v" in f and "480p" in f and "14b" in f and "fp16" in f and f.endswith(".safetensors"),
    ],
)
if not dit_file:
    raise RuntimeError(f"Could not find pure bf16/fp16 Wan2.1 I2V 480P 14B DiT in {comfy_repo}")

vae_repo, vae_file = comfy_repo, pick_file(
    comfy_files,
    ["split_files/vae/wan_2.1_vae.safetensors"],
    [lambda f: "vae" in f and "2.1" in f and f.endswith(".safetensors")],
)
if not vae_file:
    vae_repo = wan_repo
    vae_file = pick_file(wan_files, ["Wan2.1_VAE.pth"], [lambda f: "vae" in f])

clip_file = pick_file(
    wan_files,
    ["models_clip_open-clip-xlm-roberta-large-vit-huge-14.pth"],
    [lambda f: "clip" in f and (f.endswith(".pth") or f.endswith(".safetensors"))],
)
t5_file = pick_file(
    wan_files,
    ["models_t5_umt5-xxl-enc-bf16.pth"],
    [lambda f: "umt5" in f and "bf16" in f and (f.endswith(".pth") or f.endswith(".safetensors"))],
)

specs = [
    ("dit", comfy_repo, dit_file),
    ("vae", vae_repo, vae_file),
    ("clip", wan_repo, clip_file),
    ("t5", wan_repo, t5_file),
]
resolved = {}
for key, repo, fname in specs:
    print(f"Downloading [{key}] {repo} :: {fname} ...", flush=True)
    local_p = hf_hub_download(repo_id=repo, filename=fname, local_dir=str(models_dir))
    p = Path(local_p)
    print(f"  -> {p} ({p.stat().st_size / (1024**3):.2f} GB)", flush=True)
    resolved[key] = str(p)
    resolved[f"{key}_repo_file"] = f"{repo}/{fname}"

out_json.write_text(json.dumps(resolved, indent=2))
print("BF16_WEIGHTS_READY", flush=True)
'''
    helper_path = Path("/tmp/phase2_download_bf16_weights.py")
    helper_path.write_text(helper_py)
    t0 = time.perf_counter()
    run_stream([str(venv_py), "-u", str(helper_path), str(models_dir), str(out_json)], env=env)
    data = json.loads(out_json.read_text())
    data["download_sec"] = round(time.perf_counter() - t0, 2)
    return data


def inspect_script_flags(venv_py: Path, script_path: Path, env: Dict[str, str]) -> Set[str]:
    res = subprocess.run([str(venv_py), str(script_path), "--help"], capture_output=True, text=True, env=env)
    combined = (res.stdout or "") + "\n" + (res.stderr or "")
    flags = set(re.findall(r"--[a-zA-Z0-9][a-zA-Z0-9_-]*", combined))
    if res.returncode != 0 and not flags:
        raise RuntimeError(f"Failed --help on {script_path}:\n{combined[-2000:]}")
    return flags


def prepare_test_images(venv_py: Path, test_dir: Path, prep_dir: Path, size: int = 512) -> Dict[str, Path]:
    raw_pngs = sorted(p for p in test_dir.glob("*.png") if not p.name.startswith("."))
    if not raw_pngs:
        raise FileNotFoundError(f"No test PNGs found in {test_dir}")
    prep_dir.mkdir(parents=True, exist_ok=True)
    helper_py = r'''
import json, sys
from pathlib import Path
from PIL import Image

prep_dir = Path(sys.argv[1])
size = int(sys.argv[2])
out = {}
for src_s in sys.argv[3:]:
    src = Path(src_s)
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
    out[src.stem] = str(dst)
print("PREPPED_JSON=" + json.dumps(out), flush=True)
'''
    helper_path = Path("/tmp/phase2_bf16_prep_pngs.py")
    helper_path.write_text(helper_py)
    res = subprocess.run(
        [str(venv_py), str(helper_path), str(prep_dir), str(size), *[str(p) for p in raw_pngs]],
        capture_output=True,
        text=True,
        check=True,
    )
    for line in res.stdout.splitlines():
        if line.startswith("PREPPED_JSON="):
            raw = json.loads(line.split("=", 1)[1])
            return {k: Path(v) for k, v in raw.items()}
    raise RuntimeError("Missing PREPPED_JSON output")


def build_blind_prompt(plant_id: str) -> str:
    desc = KNOWN_PLANT_DESCS.get(
        plant_id,
        "a hand-drawn botanical garden plant with crisp leaves and natural organic volume",
    )
    return (
        f"a botanical ink and watercolor illustration of {desc} on a solid pure white studio background, "
        f"psygarden_orbit360cw smooth steady clockwise 360 degree turntable rotation, "
        f"constant scale, fixed camera angle, pure white background"
    )


def select_bf16_infer_blocks_to_swap(vram_gb: float) -> int:
    """VRAM guard for pure BF16 14B inference (28 GB DiT weights)."""
    if vram_gb < 30.0:
        return 24  # L4 24GB
    if vram_gb < 55.0:
        return 8   # A100-40GB (~26 GB peak)
    return 0       # A100-80GB / H100


def main() -> None:
    t_all = time.perf_counter()
    hw = probe_hardware()
    prev_runs: Dict[str, Any] = {}
    if METRICS_PATH.is_file():
        try:
            prev_data = json.loads(METRICS_PATH.read_text(encoding="utf-8"))
            if isinstance(prev_data.get("runs"), dict):
                prev_runs = prev_data["runs"]
        except Exception:
            prev_runs = {}

    metrics: Dict[str, Any] = {
        "stage": "init",
        "hardware": hw,
        "weights": {},
        "runs": prev_runs,
        "error": None,
    }
    save_metrics(metrics)

    try:
        venv_py, gen_script, env, setup_sec = setup_environment()
        metrics["setup_sec"] = setup_sec
        metrics["stage"] = "setup_done"
        save_metrics(metrics)

        weights = resolve_and_download_bf16_weights(venv_py, MODELS_DIR, env)
        metrics["weights"] = weights
        metrics["stage"] = "weights_ready"
        save_metrics(metrics)

        gen_flags = inspect_script_flags(venv_py, gen_script, env)
        prepped = prepare_test_images(venv_py, TEST_DIR, PREP_DIR, size=512)

        ep10_ckpt = LORA_DIR / "psygarden_orbit360cw-000010.safetensors"
        ep20_ckpt = LORA_DIR / "psygarden_orbit360cw.safetensors"
        for p in (ep10_ckpt, ep20_ckpt):
            if not p.exists():
                raise FileNotFoundError(f"Missing LoRA checkpoint: {p}")

        jobs = [
            ("bf16_ep10_plant_0134", ep10_ckpt, "plant_0134", 1.0, 5.0),
            ("bf16_ep20_plant_0134", ep20_ckpt, "plant_0134", 1.0, 5.0),
            ("bf16_ep20_m075_plant_0134", ep20_ckpt, "plant_0134", 0.75, 5.0),
            ("bf16_ep10_plant_0050", ep10_ckpt, "plant_0050", 1.0, 5.0),
            ("bf16_ep20_plant_0050", ep20_ckpt, "plant_0050", 1.0, 5.0),
        ]

        swap = select_bf16_infer_blocks_to_swap(hw["vram_gb"])
        metrics["blocks_to_swap"] = swap
        metrics["stage"] = "running_bf16_infer"
        save_metrics(metrics)

        for key, ckpt, pid, mult, cfg in jobs:
            if pid not in prepped:
                raise FileNotFoundError(f"Test PNG for {pid} not found in {TEST_DIR}")
            final_mp4 = OUT_DIR / f"{key}.mp4"
            if final_mp4.is_file() and final_mp4.stat().st_size > 10000 and key in metrics.get("runs", {}):
                print(f"\n=== Skipping completed [{key}] ({final_mp4.stat().st_size} bytes) ===", flush=True)
                continue
            stage_dir = OUT_DIR / f"_stage_{key}"
            if stage_dir.exists():
                shutil.rmtree(stage_dir)
            stage_dir.mkdir(parents=True, exist_ok=True)
            stage_target = stage_dir / f"{key}.mp4"
            prompt = build_blind_prompt(pid)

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
                "--image_path" if "--image_path" in gen_flags else "--image",
                str(prepped[pid]),
                "--prompt",
                prompt,
            ]
            if "--negative_prompt" in gen_flags:
                cmd += ["--negative_prompt", BLIND_NEG_PROMPT]
            cmd += [
                "--video_size",
                "512",
                "512",
                "--video_length",
                "81",
                "--infer_steps",
                "25",
                "--guidance_scale",
                f"{cfg}",
                "--flow_shift",
                "5.0",
                "--seed",
                "42",
                "--save_path",
                str(stage_target),
            ]
            if "--output_type" in gen_flags:
                cmd += ["--output_type", "video"]
            if "--fps" in gen_flags:
                cmd += ["--fps", "16"]
            if "--lora_weight" in gen_flags:
                cmd += ["--lora_weight", str(ckpt)]
            if "--lora_multiplier" in gen_flags:
                cmd += ["--lora_multiplier", f"{mult}"]
            if "--attn_mode" in gen_flags:
                cmd += ["--attn_mode", "sdpa"]
            elif "--sdpa" in gen_flags:
                cmd.append("--sdpa")
            if swap > 0 and "--blocks_to_swap" in gen_flags:
                cmd += ["--blocks_to_swap", str(swap)]

            print(f"\n=== BF16 Re-Infer [{key}] mult={mult} cfg={cfg} swap={swap} ===", flush=True)
            infer_sec, peak_gb = run_stream(cmd, env=env, track_vram=True)

            produced: Optional[Path] = None
            if stage_target.is_file() and stage_target.stat().st_size > 1000:
                produced = stage_target
            else:
                mp4s = sorted(stage_dir.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
                if mp4s:
                    produced = mp4s[0]
            if produced is None:
                raise RuntimeError(f"No MP4 produced in {stage_dir}")

            shutil.move(str(produced), str(final_mp4))
            shutil.rmtree(stage_dir, ignore_errors=True)
            metrics["runs"][key] = {
                "checkpoint": ckpt.name,
                "plant_id": pid,
                "lora_multiplier": mult,
                "guidance_scale": cfg,
                "blocks_to_swap": swap,
                "mp4_bytes": final_mp4.stat().st_size,
                "infer_sec": infer_sec,
                "peak_vram_gb": peak_gb,
            }
            save_metrics(metrics)
            print(f"  [DONE] {key}: {infer_sec:.1f}s, peak_vram={peak_gb:.2f}GB, bytes={final_mp4.stat().st_size}", flush=True)

        metrics["stage"] = "done"
        metrics["total_wall_sec"] = round(time.perf_counter() - t_all, 2)
        save_metrics(metrics)
        print(f"BF16_REINFER_DONE total_wall_sec={metrics['total_wall_sec']}", flush=True)
    except Exception as exc:
        metrics["stage"] = "error"
        metrics["error"] = f"{type(exc).__name__}: {exc}"
        metrics["traceback"] = traceback.format_exc()
        save_metrics(metrics)
        raise


if __name__ == "__main__":
    main()
