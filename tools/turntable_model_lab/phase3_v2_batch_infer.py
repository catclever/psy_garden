#!/usr/bin/env python3
"""Phase 3 Studio Batch Generator using V2 ep20 Wan2.1-I2V-14B LoRA (Kanban #068).

Two execution modes:
1. Local bundle prep (`--prepare-local`):
   Reads the 12 already-prepped `ref_000_sq.png` images under `tools/candidates/video36_runs/`,
   validates pure-white #FFFFFF background, normalizes to 512x512 RGB, writes `jobs.json`
   with clean motion-centric V2 prompts + `CLEAN_V2_NEG_PROMPT`, and packs `phase3_bundle.tar.gz`.
2. Remote Colab BF16 inference (`--run-remote`):
   Sets up pinned musubi-tuner + pure BF16 Wan2.1-I2V-14B-480P weights + applies
   `patch_musubi_bf16_lora_memory()`, verifies V2 ep20 LoRA SHA256, runs 49-frame 25-step
   inference (`cfg=6.0`, `flow_shift=3.0`, `lora_multiplier=1.0`, pure `bf16`) with
   idempotent skip/resume across all 12 plants, and packs `phase3_results.tar.gz`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

EP20_LORA_FILENAME = "psygarden_orbit360cw_v2-000020.safetensors"
EP20_LORA_SIZE_BYTES = 718443976
EP20_LORA_SHA256 = "dbdbc8ee74940fdb523345128708bad4396a8b0a4c935d6e3283515e43888d4d"

CLEAN_V2_NEG_PROMPT = (
    "blurry, static, freeze, camera zoom, camera pan, scene cut, morphing, "
    "flickering, gray background, flat cardboard, potted plant, flower pot, flowerpot, "
    "text, watermark, dark shadows"
)

# 12 prepped species verified in tools/candidates/video36_runs/ with existing ref_000_sq.png
PHASE3_SPECIES: Tuple[Dict[str, str], ...] = (
    {
        "plant_id": "plant_0014",
        "display_name": "月影",
        "plant_type": "groundcover",
        "desc": "a multi-stemmed branching flowering shrub with ovate green leaves and delicate clusters of small creamy-white blossoms",
    },
    {
        "plant_id": "plant_0018",
        "display_name": "黃扇鳶尾",
        "plant_type": "flower",
        "desc": "a perennial fortnight lily with tall curving sword-shaped green leaves and pale golden-yellow blossoms patterned with brown spots",
    },
    {
        "plant_id": "plant_0019",
        "display_name": "沙漠玫瑰",
        "plant_type": "shrub",
        "desc": "a sculpted desert rose shrub with a gnarled spreading brown caudex trunk, deep green leaves, and bright pink funnel-shaped flowers",
    },
    {
        "plant_id": "plant_0038",
        "display_name": "狹葉薰衣草",
        "plant_type": "shrub",
        "desc": "an English lavender shrub with narrow green foliage, branching woody stems, and tall violet-purple flower spikes",
    },
    {
        "plant_id": "plant_0065",
        "display_name": "鸡爪槭",
        "plant_type": "tree",
        "desc": "a graceful Japanese maple tree with finely branching woody trunks and delicate layered fresh green palmate foliage",
    },
    {
        "plant_id": "plant_0099",
        "display_name": "红翠雀花",
        "plant_type": "flower",
        "desc": "an arching branching flowering shrub with glossy green leaves and clusters of vibrant scarlet-red blossoms",
    },
    {
        "plant_id": "plant_0114",
        "display_name": "仙客来",
        "plant_type": "flower",
        "desc": "a compact cyclamen plant with a mound of silver-patterned dark green heart-shaped leaves and tall upright vivid magenta-pink swept-back petals",
    },
    {
        "plant_id": "plant_0125",
        "display_name": "南美三角酢浆草",
        "plant_type": "groundcover",
        "desc": "a lush purple shamrock bush with dense deep maroon-purple triangular clover leaves and small pale lavender-pink blossoms",
    },
    {
        "plant_id": "plant_0126",
        "display_name": "紫藤属",
        "plant_type": "shrub",
        "desc": "a mature wisteria tree-vine with a thick gnarled woody trunk, fresh green leaves, and dense cascading racemes of soft violet-purple flowers",
    },
    {
        "plant_id": "plant_0128",
        "display_name": "水杉",
        "plant_type": "tree",
        "desc": "a symmetrical conical dawn redwood tree with a straight sturdy brown trunk and tiered sprays of lush fresh green feathery leaves",
    },
    {
        "plant_id": "plant_0130",
        "display_name": "含羞草",
        "plant_type": "groundcover",
        "desc": "a bushy sensitive plant with soft pale-green feathery compound leaves and round fluffy pastel-pink flower heads",
    },
    {
        "plant_id": "plant_0184",
        "display_name": "熊童子",
        "plant_type": "groundcover",
        "desc": "a branching succulent shrub with thick woody stems, plump rounded green leaves, and drooping clusters of tiny creamy-white bells",
    },
)

LEGACY5_SPECIES: Tuple[Dict[str, str], ...] = (
    {
        "plant_id": "plant_0000",
        "display_name": "孔雀竹芋",
        "plant_type": "groundcover",
        "desc": "a tufted peacock calathea plant with broad oval leaves patterned in dark green and pale cream feather stripes and rich burgundy-purple undersides",
    },
    {
        "plant_id": "plant_0003",
        "display_name": "虞美人",
        "plant_type": "flower",
        "desc": "a delicate clump of red corn poppies with finely divided fresh green foliage, slender arching stems, drooping buds, and silky bright scarlet-red blossoms",
    },
    {
        "plant_id": "plant_0005",
        "display_name": "羅漢松",
        "plant_type": "tree",
        "desc": "a sculpted evergreen podocarpus bonsai tree with a gnarled twisting brown trunk, weathered roots, and layered cloud-like pads of dense deep green needles",
    },
    {
        "plant_id": "plant_0013",
        "display_name": "王族海棠",
        "plant_type": "tree",
        "desc": "a lush ornamental royalty crabapple tree with a sturdy dark brown trunk, dense deep burgundy-purple foliage, and abundant clusters of vivid magenta-crimson blossoms",
    },
    {
        "plant_id": "plant_0054",
        "display_name": "鐵筷子屬",
        "plant_type": "flower",
        "desc": "a clumping hellebore flowering plant with deeply divided dark green palmate leaves and nodding cup-shaped creamy-white and pale-green blossoms",
    },
)

SPECIES_PROFILES: Dict[str, Tuple[Dict[str, str], ...]] = {
    "phase3_12": PHASE3_SPECIES,
    "legacy5": LEGACY5_SPECIES,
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


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(4 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def build_v2_prompt(desc: str) -> str:
    return (
        f"a botanical ink and watercolor illustration of {desc} on a solid pure white studio background, "
        "psygarden_orbit360cw smooth steady clockwise 360 degree turntable rotation in place, "
        "constant scale, fixed camera angle, pure white background"
    )


_PLANT_TYPE_FORM_PHRASES: Dict[str, str] = {
    "tree": "ornamental tree with a sturdy woody trunk and layered branching foliage",
    "shrub": "branching botanical shrub with natural woody stems and lush foliage",
    "flower": "flowering herbaceous plant with slender stems, natural leaves, and vivid blossoms",
    "groundcover": "low clumping groundcover plant with dense natural foliage",
    "bonsai": "sculpted miniature bonsai tree with a gnarled woody trunk and layered foliage",
}

_GROWTH_HABIT_ADJECTIVES: Dict[str, str] = {
    "bush": "bushy ",
    "rosette": "rosette-forming ",
    "slender": "slender upright ",
    "vine": "arching trailing ",
    "climbing": "arching trailing ",
    "canopy": "broad-canopy ",
    "carpet": "cushion-forming ",
    "succulent": "sculpted succulent ",
    "cactus": "sculpted ribbed cactus ",
}

_BRIEF_TRAIT_HINTS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("羽状", "羽狀"), "feathery compound leaves"),
    (("掌状", "掌狀"), "palmate leaves"),
    (("针状", "針狀", "针叶", "針葉"), "fine needle-like foliage"),
    (("肉质", "肉質", "多肉"), "plump succulent leaves"),
    (("斑纹", "斑紋", "条纹", "條紋"), "patterned leaves"),
    (("银", "銀"), "silvery foliage highlights"),
    (("紫红", "紫紅", "暗红", "暗紅"), "deep burgundy-purple tones"),
    (("红", "紅", "赤", "绯", "緋"), "red accents"),
    (("粉", "桃红", "桃紅"), "pink tones"),
    (("白", "乳白", "雪白"), "creamy-white petals"),
    (("黄", "黃", "金"), "golden-yellow accents"),
    (("紫", "蓝紫", "藍紫"), "violet-purple tones"),
    (("蓝", "藍"), "blue tones"),
    (("橙", "橘"), "orange accents"),
    (("花", "瓣"), "delicate blossoms"),
    (("果", "浆果", "漿果"), "small botanical berries"),
    (("刺",), "fine spines"),
)

_FORBIDDEN_DESC_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"\b3d_npr_render\b", re.IGNORECASE),
    re.compile(r"\bpotted\s+plant\b", re.IGNORECASE),
    re.compile(r"\bflower\s*pot\b", re.IGNORECASE),
    re.compile(r"\bpotted\b", re.IGNORECASE),
)


def _sanitize_botanical_desc(text: str) -> str:
    cleaned = text
    for pat in _FORBIDDEN_DESC_PATTERNS:
        cleaned = pat.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;")
    return cleaned or "a botanical specimen with natural stems and foliage"


def build_species_specs_from_manifest(
    plant_ids: Sequence[str],
    manifest_path: Path = Path("src/assets/plants/manifest.json"),
) -> Tuple[Dict[str, str], ...]:
    """Build clean, unentangled English botanical specs from `manifest.json` for arbitrary plant IDs."""
    m_path = Path(manifest_path)
    if not m_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {m_path}")

    data = json.loads(m_path.read_text(encoding="utf-8"))
    by_id: Dict[str, Dict[str, Any]] = {}
    for rec in data.get("plants", []):
        name = str(rec.get("name") or "").strip()
        if name and name not in by_id:
            by_id[name] = rec

    specs: List[Dict[str, str]] = []
    for raw_pid in plant_ids:
        pid = str(raw_pid).strip()
        if not pid:
            continue
        if pid not in by_id:
            raise KeyError(f"Plant ID not found in manifest {m_path}: {pid}")
        rec = by_id[pid]
        ai = rec.get("ai_analysis") or {}
        display_name = str(ai.get("zh_name") or rec.get("display_name") or pid).strip()
        sci = str(ai.get("scientific_name") or rec.get("latin_name") or "").strip()
        # Keep ASCII scientific name tokens only so captions stay clean English
        sci_clean = " ".join(
            tok for tok in re.split(r"\s+", sci) if tok and all(ch.isascii() for ch in tok)
        ).strip()
        ptype = str(ai.get("plant_type") or "shrub").strip().lower()
        habit = str(ai.get("growth_habit") or "").strip().lower()
        brief = str(ai.get("brief") or "").strip()

        base_phrase = _PLANT_TYPE_FORM_PHRASES.get(
            ptype, "botanical plant specimen with natural stems and foliage"
        )
        habit_adj = _GROWTH_HABIT_ADJECTIVES.get(habit, "")
        sci_part = f"{sci_clean} " if sci_clean else ""

        traits: List[str] = []
        for keywords, phrase in _BRIEF_TRAIT_HINTS:
            if any(kw in brief for kw in keywords):
                if phrase not in traits:
                    traits.append(phrase)
            if len(traits) >= 3:
                break
        trait_clause = f", featuring {', '.join(traits)}" if traits else ""

        raw_desc = f"a {habit_adj}{sci_part}{base_phrase}{trait_clause}"
        desc = _sanitize_botanical_desc(raw_desc)
        specs.append(
            {
                "plant_id": pid,
                "display_name": display_name,
                "plant_type": ptype or "shrub",
                "scientific_name": sci_clean,
                "desc": desc,
            }
        )
    return tuple(specs)


def _parse_plant_ids_args(
    plant_ids_args: Optional[Sequence[str]],
    plant_ids_file: Optional[Path],
) -> List[str]:
    ordered: List[str] = []
    seen: Set[str] = set()

    def _add_token(tok: str) -> None:
        cleaned = tok.strip()
        if cleaned and not cleaned.startswith("#") and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)

    for raw in plant_ids_args or ():
        for part in str(raw).split(","):
            _add_token(part)
    if plant_ids_file is not None:
        p = Path(plant_ids_file)
        if not p.is_file():
            raise FileNotFoundError(f"Plant IDs file not found: {p}")
        for line in p.read_text(encoding="utf-8").splitlines():
            head = line.split("#", 1)[0].strip()
            for part in head.split(","):
                _add_token(part)
    return ordered


def _load_video36_qa_gate():
    tools_dir = Path(__file__).resolve().parents[1]
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import video36_qa_gate

    return video36_qa_gate


def select_bf16_infer_blocks_to_swap(vram_gb: float) -> int:
    """VRAM guard for pure BF16 14B inference (28 GB DiT weights)."""
    if vram_gb < 30.0:
        return 24  # L4 24GB
    if vram_gb < 55.0:
        return 8   # A100-40GB (~29 GB peak)
    return 0       # A100-80GB / H100


def prepare_local_bundle(
    runs_root: Path = Path("tools/candidates/video36_runs"),
    bundle_dir: Path = Path("tools/turntable_model_lab/phase3_bundle"),
    tar_path: Path = Path("tools/turntable_model_lab/phase3_bundle.tar.gz"),
    size: int = 512,
    species: Sequence[Dict[str, str]] = PHASE3_SPECIES,
    allow_gate_warn: bool = False,
    skip_input_gate: bool = False,
) -> Dict[str, Any]:
    from PIL import Image

    img_dir = bundle_dir / "images"
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    img_dir.mkdir(parents=True, exist_ok=True)

    qa_mod = None if skip_input_gate else _load_video36_qa_gate()
    gate_counts: Dict[str, int] = {"PASS": 0, "WARN": 0, "FAIL": 0}
    gate_results: Dict[str, Any] = {}
    failed_pids: List[str] = []
    warned_pids: List[str] = []

    jobs: List[Dict[str, Any]] = []
    for item in species:
        pid = item["plant_id"]
        src_png = runs_root / pid / "ref_000_sq.png"
        if not src_png.is_file():
            raise FileNotFoundError(f"Missing prepped square input image: {src_png}")

        prompt_text = build_v2_prompt(item["desc"])
        gate_res: Optional[Dict[str, Any]] = None
        if qa_mod is not None:
            gate_res = qa_mod.evaluate_input_gate(
                src_png,
                prompt=prompt_text,
                neg_prompt=CLEAN_V2_NEG_PROMPT,
            )
            st = str(gate_res.get("status", "FAIL"))
            gate_counts[st] = gate_counts.get(st, 0) + 1
            gate_results[pid] = gate_res
            if st == "FAIL":
                failed_pids.append(pid)
            elif st == "WARN":
                warned_pids.append(pid)

        im = Image.open(src_png).convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        comp = Image.alpha_composite(bg, im).convert("RGB")
        if comp.width == comp.height:
            out_img = comp.resize((size, size), Image.Resampling.LANCZOS)
        else:
            out_img = Image.new("RGB", (size, size), (255, 255, 255))
            comp.thumbnail((size - 16, size - 16), Image.Resampling.LANCZOS)
            out_img.paste(comp, ((size - comp.width) // 2, (size - comp.height) // 2))

        dst_png = img_dir / f"{pid}.png"
        out_img.save(dst_png)
        job_entry: Dict[str, Any] = {
            "plant_id": pid,
            "display_name": item["display_name"],
            "plant_type": item["plant_type"],
            "image_rel": f"images/{pid}.png",
            "image_sha256": sha256_file(dst_png),
            "prompt": prompt_text,
            "negative_prompt": CLEAN_V2_NEG_PROMPT,
            "size": size,
            "frames": 49,
            "steps": 25,
            "guidance_scale": 6.0,
            "flow_shift": 3.0,
            "lora_multiplier": 1.0,
            "seed": 42,
        }
        if gate_res is not None:
            job_entry["input_gate"] = gate_res
        jobs.append(job_entry)

    input_gate_summary: Dict[str, Any] = (
        {"skipped": True}
        if skip_input_gate
        else {
            "skipped": False,
            "counts": gate_counts,
            "failed_plant_ids": failed_pids,
            "warned_plant_ids": warned_pids,
            "results": gate_results,
        }
    )

    if failed_pids and not skip_input_gate and not allow_gate_warn:
        details = "; ".join(
            f"{pid}={gate_results[pid].get('failures')}" for pid in failed_pids
        )
        raise RuntimeError(
            f"Gate 1 input check FAILED for {len(failed_pids)} plant(s): {details}. "
            "Fix input images/prompts or pass --allow-gate-warn / --skip-input-gate."
        )
    if failed_pids and allow_gate_warn:
        print(
            f"[warn] Continuing despite Gate 1 FAIL on {failed_pids} (--allow-gate-warn enabled)",
            flush=True,
        )

    manifest = {
        "schema_version": 1,
        "lora_filename": EP20_LORA_FILENAME,
        "lora_size_bytes": EP20_LORA_SIZE_BYTES,
        "lora_sha256": EP20_LORA_SHA256,
        "count": len(jobs),
        "input_gate": input_gate_summary,
        "jobs": jobs,
    }
    jobs_path = bundle_dir / "jobs.json"
    jobs_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(jobs_path, arcname="jobs.json")
        for j in jobs:
            tf.add(bundle_dir / j["image_rel"], arcname=j["image_rel"])

    return {
        "bundle_dir": str(bundle_dir),
        "tar_path": str(tar_path),
        "tar_bytes": tar_path.stat().st_size,
        "tar_sha256": sha256_file(tar_path),
        "count": len(jobs),
        "input_gate": input_gate_summary,
    }


def save_metrics(metrics: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def probe_hardware(work_dir: Path) -> Dict[str, Any]:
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
        _, _, free = shutil.disk_usage(str(work_dir if work_dir.exists() else Path("/")))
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
    log_path: Path,
    env: Optional[Dict[str, str]] = None,
    track_vram: bool = False,
) -> Tuple[float, float]:
    cmd_line = "+ " + " ".join(str(c) for c in cmd)
    print(cmd_line, flush=True)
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


def build_musubi_env(repo_dir: Path) -> Dict[str, str]:
    env = os.environ.copy()
    py_paths = [str(repo_dir / "src"), str(repo_dir / "src" / "musubi_tuner"), str(repo_dir)]
    if env.get("PYTHONPATH"):
        py_paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
    return env


def patch_musubi_bf16_lora_memory(musubi_dir: Path) -> Dict[str, str]:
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


def setup_environment(
    venv_dir: Path,
    musubi_dir: Path,
    log_path: Path,
) -> Tuple[Path, Path, Dict[str, str], float]:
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
            run_stream(["pip", "install", "-q", "uv"], log_path=log_path)
        if venv_dir.exists():
            shutil.rmtree(venv_dir)
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        run_stream(["uv", "venv", "--python", "3.11", str(venv_dir)], log_path=log_path)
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
            ],
            log_path=log_path,
        )
        run_stream(check_cmd, log_path=log_path)

    editable_sentinel = musubi_dir / ".phase3_editable_ready"
    if not (musubi_dir / ".git").exists():
        if musubi_dir.exists():
            shutil.rmtree(musubi_dir)
        editable_sentinel.unlink(missing_ok=True)
        run_stream(["git", "clone", "--depth", "1", "https://github.com/kohya-ss/musubi-tuner.git", str(musubi_dir)], log_path=log_path)

    if not (ready and editable_sentinel.is_file()):
        run_stream(["uv", "pip", "install", "-p", str(venv_py), "--no-deps", "-e", str(musubi_dir)], log_path=log_path)
        patch_musubi_bf16_lora_memory(musubi_dir)
        editable_sentinel.write_text("ok\n", encoding="utf-8")
    else:
        patch_musubi_bf16_lora_memory(musubi_dir)
    env = build_musubi_env(musubi_dir)
    gen_script = musubi_dir / "src" / "musubi_tuner" / "wan_generate_video.py"
    if not gen_script.exists():
        hits = list(musubi_dir.rglob("wan_generate_video.py"))
        if not hits:
            raise FileNotFoundError(f"wan_generate_video.py not found in {musubi_dir}")
        gen_script = hits[0]
    return venv_py, gen_script, env, round(time.perf_counter() - t0, 2)


def resolve_and_download_bf16_weights(
    venv_py: Path,
    models_dir: Path,
    env: Dict[str, str],
    log_path: Path,
) -> Dict[str, Any]:
    models_dir.mkdir(parents=True, exist_ok=True)
    out_json = models_dir / "_resolved_bf16_weights.json"
    if out_json.is_file():
        cached = json.loads(out_json.read_text())
        if all(Path(cached.get(k, "")).is_file() for k in ("dit", "vae", "clip", "t5")):
            print("Reusing cached BF16 weights from", out_json, flush=True)
            return cached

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
    helper_path = Path("/tmp/phase3_download_bf16_weights.py")
    helper_path.write_text(helper_py)
    t0 = time.perf_counter()
    run_stream([str(venv_py), "-u", str(helper_path), str(models_dir), str(out_json)], log_path=log_path, env=env)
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


def _lightweight_video_gate2_standalone(mp4_path: Path) -> Dict[str, Any]:
    """Self-contained pure numpy/imageio Gate 2 check for standalone Colab execution."""
    import imageio.v3 as iio
    import numpy as np

    try:
        frames = iio.imread(str(mp4_path), plugin="FFMPEG")
    except Exception:
        frames = iio.imread(str(mp4_path))
    arr = np.asarray(frames, dtype=np.uint8)
    failures: List[str] = []
    warnings: List[str] = []

    if arr.ndim != 4 or arr.shape[0] < 2 or arr.shape[3] < 3:
        return {"gate": "video", "status": "FAIL", "failures": ["invalid_video_spec"], "warnings": [], "metrics": {}}

    rgb = arr[:, :, :, :3]
    n, h, w = rgb.shape[:3]
    if n < 36 or h < 256 or w < 256:
        failures.append("invalid_video_spec")

    p = max(1, min(8, h, w))
    bg_indices = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1})
    bg_corner_min = 255.0
    bg_color_cast_max = 0.0
    for idx in bg_indices:
        fr = rgb[idx]
        for patch in (fr[:p, :p], fr[:p, w - p :], fr[h - p :, :p], fr[h - p :, w - p :]):
            pf = patch.astype(np.float32)
            bg_corner_min = min(bg_corner_min, float(pf.min()))
            bg_color_cast_max = max(bg_color_cast_max, float((pf.max(axis=2) - pf.min(axis=2)).max()))
    if bg_corner_min < 235.0:
        failures.append("bg_dark_or_gray")
    elif bg_corner_min < 245.0:
        warnings.append("bg_off_white")
    if bg_color_cast_max > 18.0:
        failures.append("bg_color_cast")
    elif bg_color_cast_max > 12.0:
        warnings.append("bg_slight_color_cast")

    fr_f = rgb.astype(np.float32)
    diffs = np.array([float(np.abs(fr_f[i + 1] - fr_f[i]).mean()) for i in range(n - 1)], dtype=np.float64)
    med_diff = float(np.median(diffs))
    max_diff = float(np.max(diffs))
    cut_spike = max_diff / max(med_diff, 1e-6) if max_diff > 0.0 else 0.0
    if cut_spike > 2.2:
        failures.append("hard_cut_spike")
    elif cut_spike > 1.8:
        warnings.append("elevated_cut_spike")

    sil_idx = np.linspace(0, n - 1, min(12, n), dtype=int).tolist()
    masks = [(rgb[i] < 242).any(axis=2) for i in sil_idx]
    union_l = float((masks[0] | masks[-1]).sum())
    loop_iou = float((masks[0] & masks[-1]).sum()) / union_l if union_l > 0.0 else 0.0
    if loop_iou < 0.65:
        failures.append("open_loop_mismatch")
    elif loop_iou < 0.78:
        warnings.append("loose_loop_closure")

    hs: List[float] = []
    ws: List[float] = []
    for m in masks:
        ys, xs = np.where(m)
        if len(xs) == 0:
            hs.append(0.0)
            ws.append(0.0)
        else:
            hs.append(float(ys.max() - ys.min() + 1))
            ws.append(float(xs.max() - xs.min() + 1))
    h_cv = float(np.std(hs) / max(float(np.mean(hs)), 1e-6))
    w_ratio = float(min(ws) / max(max(ws), 1e-6)) if ws else 0.0
    if h_cv > 0.16:
        failures.append("height_instability")
    elif h_cv > 0.12:
        warnings.append("height_drift")
    if w_ratio < 0.30:
        failures.append("flat_cardboard_profile")
    elif w_ratio < 0.42:
        warnings.append("narrow_side_profile")

    # Lightweight horizontal flow steps for static & 180-deg ping-pong detection
    scale = 2 if (h >= 300 and w >= 400) else 1
    max_s = max(2, int(round(16 / scale)))
    step_dx: List[float] = []
    for i in range(n - 1):
        a = rgb[i, ::scale, ::scale].astype(np.float32)
        b = rgb[i + 1, ::scale, ::scale].astype(np.float32)
        fg = ((255.0 - a.min(axis=2)) > 25.0) | ((255.0 - b.min(axis=2)) > 25.0)
        ys, xs = np.where(fg)
        if len(xs) < 64:
            step_dx.append(0.0)
            continue
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        fh, fw = y1 - y0, x1 - x0
        cy0 = y0 + int(0.08 * fh)
        cy1 = min(a.shape[0], y0 + max(int(0.80 * fh), int(0.08 * fh) + 8))
        cx0 = x0 + int(0.18 * fw)
        cx1 = x1 - int(0.18 * fw)
        if cx1 - cx0 < 2 * max_s + 6 or cy1 - cy0 < 6:
            step_dx.append(0.0)
            continue
        pa = a[cy0:cy1, cx0:cx1]
        pb = b[cy0:cy1, cx0:cx1]
        bw = pa.shape[1]
        shifts = list(range(-max_s, max_s + 1))
        costs = []
        for s in shifts:
            if s < 0:
                k = -s
                costs.append(float(np.abs(pa[:, k:, :] - pb[:, : bw - k, :]).mean()))
            elif s > 0:
                costs.append(float(np.abs(pa[:, : bw - s, :] - pb[:, s:, :]).mean()))
            else:
                costs.append(float(np.abs(pa - pb).mean()))
        best_i = int(np.argmin(costs))
        gain = costs[max_s] - costs[best_i]
        dx = float(shifts[best_i] * scale) if gain >= 0.05 else 0.0
        step_dx.append(dx)

    dx_arr = np.asarray(step_dx, dtype=np.float64)
    chunks = np.array_split(dx_arr, min(8, max(1, len(dx_arr))))
    dx_curve = [round(float(ch.sum()), 2) for ch in chunks]
    stall_windows = int(sum(1 for v in dx_curve if abs(v) < 1.5))
    if stall_windows >= 5 or med_diff < 1.5:
        failures.append("static_or_frozen_video")
    half = len(dx_curve) // 2
    h1 = float(sum(dx_curve[:half])) if half > 0 else 0.0
    h2 = float(sum(dx_curve[half:])) if half > 0 else 0.0
    if abs(h1) > 40.0 and abs(h2) > 40.0 and (h1 * h2 < 0.0):
        failures.append("ping_pong_reversal_180")

    status = "FAIL" if failures else ("WARN" if warnings else "PASS")
    return {
        "gate": "video",
        "status": status,
        "failures": failures,
        "warnings": warnings,
        "metrics": {
            "frame_count": int(n),
            "bg_corner_min": round(bg_corner_min, 2),
            "bg_color_cast_max": round(bg_color_cast_max, 2),
            "median_raw_diff": round(med_diff, 3),
            "cut_spike_ratio": round(cut_spike, 3),
            "loop_closure_iou": round(loop_iou, 4),
            "height_cv": round(h_cv, 4),
            "width_min_max_ratio": round(w_ratio, 4),
            "stall_windows": stall_windows,
            "half1_dx": round(h1, 2),
            "half2_dx": round(h2, 2),
        },
    }


def evaluate_remote_mp4_gate2(mp4_path: Path, plant_type: str = "") -> Dict[str, Any]:
    """Run Gate 2 on a freshly generated MP4 (uses `video36_qa_gate` if available, else standalone fallback)."""
    try:
        qa_mod = _load_video36_qa_gate()
        return qa_mod.evaluate_video_gate(mp4_path, plant_type=plant_type)
    except Exception:
        return _lightweight_video_gate2_standalone(mp4_path)


def _build_remote_infer_cmd(
    venv_py: Path,
    gen_script: Path,
    weights: Dict[str, Any],
    gen_flags: Set[str],
    img_path: Path,
    job: Dict[str, Any],
    lora_path: Path,
    stage_target: Path,
    hw: Dict[str, Any],
    swap: int,
    seed: int,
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
        "--image_path" if "--image_path" in gen_flags else "--image",
        str(img_path),
        "--prompt",
        job["prompt"],
    ]
    if "--negative_prompt" in gen_flags:
        cmd += ["--negative_prompt", job["negative_prompt"]]
    cmd += [
        "--video_size",
        str(job["size"]),
        str(job["size"]),
        "--video_length",
        str(job["frames"]),
        "--infer_steps",
        str(job["steps"]),
        "--guidance_scale",
        f"{job['guidance_scale']}",
        "--flow_shift",
        f"{job['flow_shift']}",
        "--seed",
        str(seed),
        "--save_path",
        str(stage_target),
    ]
    if "--output_type" in gen_flags:
        cmd += ["--output_type", "video"]
    if "--fps" in gen_flags:
        cmd += ["--fps", "16"]
    if "--lora_weight" in gen_flags:
        cmd += ["--lora_weight", str(lora_path)]
    if "--lora_multiplier" in gen_flags:
        cmd += ["--lora_multiplier", f"{job['lora_multiplier']}"]
    if "--attn_mode" in gen_flags:
        cmd += ["--attn_mode", "sdpa"]
    elif "--sdpa" in gen_flags:
        cmd.append("--sdpa")
    if hw["vram_gb"] < 35.0 and "--fp8_t5" in gen_flags:
        cmd.append("--fp8_t5")
    if swap > 0 and "--blocks_to_swap" in gen_flags:
        cmd += ["--blocks_to_swap", str(swap)]
    return cmd


def _find_staged_mp4(stage_target: Path, stage_dir: Path) -> Path:
    if stage_target.is_file() and stage_target.stat().st_size > 10000:
        return stage_target
    mp4s = sorted(stage_dir.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    if mp4s:
        return mp4s[0]
    raise RuntimeError(f"No MP4 produced in {stage_dir}")


def run_remote_batch(
    bundle_dir: Path = Path("/content/phase3_bundle"),
    lora_path: Path = Path(f"/content/phase3_lora/{EP20_LORA_FILENAME}"),
    out_dir: Path = Path("/content/phase3_out"),
    venv_dir: Path = Path("/content/venvs/musubi"),
    musubi_dir: Path = Path("/content/musubi-tuner"),
    models_dir: Path = Path("/content/models/wan21_bf16"),
    only_plant_ids: Optional[Sequence[str]] = None,
    setup_only: bool = False,
    retry_on_gate_fail: bool = False,
) -> None:
    t_all = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = out_dir / "metrics_phase3.json"
    log_path = out_dir / "phase3_live.log"

    if not lora_path.is_file():
        raise FileNotFoundError(f"Missing LoRA checkpoint: {lora_path}")
    lora_size = lora_path.stat().st_size
    lora_sha = sha256_file(lora_path)
    if lora_size != EP20_LORA_SIZE_BYTES or lora_sha != EP20_LORA_SHA256:
        raise RuntimeError(
            f"LoRA mismatch! expected size={EP20_LORA_SIZE_BYTES} sha={EP20_LORA_SHA256}, "
            f"got size={lora_size} sha={lora_sha}"
        )

    manifest = json.loads((bundle_dir / "jobs.json").read_text(encoding="utf-8"))
    jobs: List[Dict[str, Any]] = manifest["jobs"]

    prev_runs: Dict[str, Any] = {}
    if metrics_path.is_file():
        try:
            prev_data = json.loads(metrics_path.read_text(encoding="utf-8"))
            if isinstance(prev_data.get("runs"), dict):
                prev_runs = prev_data["runs"]
        except Exception:
            prev_runs = {}

    hw = probe_hardware(out_dir)
    metrics: Dict[str, Any] = {
        "stage": "init",
        "lora_filename": EP20_LORA_FILENAME,
        "lora_sha256": lora_sha,
        "hardware": hw,
        "total_jobs": len(jobs),
        "completed_jobs": 0,
        "runs": prev_runs,
        "error": None,
    }
    save_metrics(metrics, metrics_path)

    try:
        venv_py, gen_script, env, setup_sec = setup_environment(venv_dir, musubi_dir, log_path)
        metrics["setup_sec"] = setup_sec
        metrics["stage"] = "setup_done"
        save_metrics(metrics, metrics_path)

        weights = resolve_and_download_bf16_weights(venv_py, models_dir, env, log_path)
        metrics["weights"] = weights
        metrics["stage"] = "weights_ready"
        save_metrics(metrics, metrics_path)

        gen_flags = inspect_script_flags(venv_py, gen_script, env)
        swap = select_bf16_infer_blocks_to_swap(hw["vram_gb"])
        metrics["blocks_to_swap"] = swap
        if setup_only:
            metrics["stage"] = "weights_ready"
            save_metrics(metrics, metrics_path)
            print("PHASE3_SETUP_ONLY_READY", flush=True)
            return

        selected_jobs = jobs
        if only_plant_ids:
            want_set = set(only_plant_ids)
            selected_jobs = [j for j in jobs if j["plant_id"] in want_set]
            missing_ids = sorted(want_set - {j["plant_id"] for j in selected_jobs})
            if missing_ids:
                raise ValueError(f"Unknown plant_id(s) requested: {missing_ids}")

        metrics["stage"] = "running_phase3_infer"
        save_metrics(metrics, metrics_path)

        for idx, job in enumerate(selected_jobs, start=1):
            pid = job["plant_id"]
            img_path = bundle_dir / job["image_rel"]
            if not img_path.is_file():
                raise FileNotFoundError(f"Missing input image: {img_path}")

            final_mp4 = out_dir / f"{pid}.mp4"
            if final_mp4.is_file() and final_mp4.stat().st_size > 50000 and pid in metrics["runs"]:
                print(f"\n=== [{idx}/{len(selected_jobs)}] Skipping completed {pid} ({final_mp4.stat().st_size} bytes) ===", flush=True)
                metrics["completed_jobs"] = sum(1 for j in jobs if j["plant_id"] in metrics["runs"])
                save_metrics(metrics, metrics_path)
                continue

            stage_dir = out_dir / f"_stage_{pid}"
            if stage_dir.exists():
                shutil.rmtree(stage_dir)
            stage_dir.mkdir(parents=True, exist_ok=True)
            seed_1 = int(job.get("seed", 42))
            stage_target = stage_dir / f"{pid}.mp4"
            cmd = _build_remote_infer_cmd(
                venv_py=venv_py,
                gen_script=gen_script,
                weights=weights,
                gen_flags=gen_flags,
                img_path=img_path,
                job=job,
                lora_path=lora_path,
                stage_target=stage_target,
                hw=hw,
                swap=swap,
                seed=seed_1,
            )

            print(f"\n=== [{idx}/{len(selected_jobs)}] Phase 3 V2 ep20 [{pid} {job['display_name']}] seed={seed_1} swap={swap} ===", flush=True)
            infer_sec, peak_gb = run_stream(cmd, log_path=log_path, env=env, track_vram=True)
            produced = _find_staged_mp4(stage_target, stage_dir)

            gate2_status: Optional[str] = None
            gate2_retried = False
            final_seed = seed_1
            gate2_failures: List[str] = []
            gate2_warnings: List[str] = []

            if retry_on_gate_fail:
                g2_1 = evaluate_remote_mp4_gate2(produced, plant_type=str(job.get("plant_type", "")))
                gate2_status = str(g2_1.get("status", "PASS"))
                gate2_failures = list(g2_1.get("failures") or [])
                gate2_warnings = list(g2_1.get("warnings") or [])
                if gate2_status == "FAIL":
                    gate2_retried = True
                    retry_seed = 1024 if seed_1 != 1024 else 2048
                    print(
                        f"  [Gate 2 RETRY] {pid} failed seed={seed_1} ({gate2_failures}); "
                        f"retrying ONCE with seed={retry_seed}...",
                        flush=True,
                    )
                    attempt1_mp4 = stage_dir / f"{pid}_seed{seed_1}.mp4"
                    shutil.move(str(produced), str(attempt1_mp4))
                    retry_stage_dir = stage_dir / f"retry_{retry_seed}"
                    retry_stage_dir.mkdir(parents=True, exist_ok=True)
                    retry_target = retry_stage_dir / f"{pid}.mp4"
                    cmd_retry = _build_remote_infer_cmd(
                        venv_py=venv_py,
                        gen_script=gen_script,
                        weights=weights,
                        gen_flags=gen_flags,
                        img_path=img_path,
                        job=job,
                        lora_path=lora_path,
                        stage_target=retry_target,
                        hw=hw,
                        swap=swap,
                        seed=retry_seed,
                    )
                    infer_sec_2, peak_gb_2 = run_stream(cmd_retry, log_path=log_path, env=env, track_vram=True)
                    infer_sec = round(infer_sec + infer_sec_2, 2)
                    peak_gb = max(peak_gb, peak_gb_2)
                    attempt2_mp4 = _find_staged_mp4(retry_target, retry_stage_dir)
                    g2_2 = evaluate_remote_mp4_gate2(attempt2_mp4, plant_type=str(job.get("plant_type", "")))
                    st2 = str(g2_2.get("status", "FAIL"))
                    fail2 = list(g2_2.get("failures") or [])
                    warn2 = list(g2_2.get("warnings") or [])
                    adopt_retry = (st2 != "FAIL") or (len(fail2) < len(gate2_failures))
                    if adopt_retry:
                        produced = attempt2_mp4
                        final_seed = retry_seed
                        gate2_status = st2
                        gate2_failures = fail2
                        gate2_warnings = warn2
                        print(
                            f"  [Gate 2 RETRY] Adopted seed={retry_seed} for {pid} (status={st2}, failures={fail2})",
                            flush=True,
                        )
                    else:
                        produced = attempt1_mp4
                        print(
                            f"  [Gate 2 RETRY] Kept seed={seed_1} for {pid} (attempt1 failures={len(gate2_failures)} <= retry {len(fail2)})",
                            flush=True,
                        )

            shutil.move(str(produced), str(final_mp4))
            shutil.rmtree(stage_dir, ignore_errors=True)

            mp4_sha = sha256_file(final_mp4)
            metrics["runs"][pid] = {
                "plant_id": pid,
                "display_name": job["display_name"],
                "plant_type": job["plant_type"],
                "checkpoint": EP20_LORA_FILENAME,
                "blocks_to_swap": swap,
                "mp4_bytes": final_mp4.stat().st_size,
                "mp4_sha256": mp4_sha,
                "infer_sec": infer_sec,
                "peak_vram_gb": peak_gb,
                "gate2_status": gate2_status,
                "gate2_retried": gate2_retried,
                "final_seed": final_seed,
                "gate2_failures": gate2_failures,
                "gate2_warnings": gate2_warnings,
            }
            metrics["completed_jobs"] = sum(1 for j in jobs if j["plant_id"] in metrics["runs"])
            save_metrics(metrics, metrics_path)
            print(
                f"  [DONE {idx}/{len(selected_jobs)}] {pid}: {infer_sec:.1f}s, peak_vram={peak_gb:.2f}GB, "
                f"bytes={final_mp4.stat().st_size}, seed={final_seed}, gate2={gate2_status}",
                flush=True,
            )

        all_done = all((out_dir / f"{j['plant_id']}.mp4").is_file() for j in jobs)
        if all_done and not only_plant_ids:
            tar_out = out_dir / "phase3_results.tar.gz"
            with tarfile.open(tar_out, "w:gz") as tf:
                for j in jobs:
                    mp4 = out_dir / f"{j['plant_id']}.mp4"
                    tf.add(mp4, arcname=f"{j['plant_id']}.mp4")
                tf.add(metrics_path, arcname="metrics_phase3.json")

            metrics["results_tar"] = str(tar_out)
            metrics["results_tar_bytes"] = tar_out.stat().st_size
            metrics["results_tar_sha256"] = sha256_file(tar_out)
            metrics["stage"] = "done"
        else:
            metrics["stage"] = "done_partial" if not all_done else "done"
        metrics["total_wall_sec"] = round(time.perf_counter() - t_all, 2)
        save_metrics(metrics, metrics_path)
        print(f"PHASE3_BATCH_DONE stage={metrics['stage']} completed={metrics['completed_jobs']}/{len(jobs)}", flush=True)
    except Exception as exc:
        metrics["stage"] = "error"
        metrics["error"] = f"{type(exc).__name__}: {exc}"
        metrics["traceback"] = traceback.format_exc()
        save_metrics(metrics, metrics_path)
        raise


def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 3 Studio V2 ep20 batch runner")
    ap.add_argument("--prepare-local", action="store_true", help="Build 512x512 RGB bundle & jobs.json locally")
    ap.add_argument("--profile", choices=sorted(SPECIES_PROFILES.keys()), default="phase3_12", help="Species batch profile for --prepare-local")
    ap.add_argument("--plant-ids", action="append", default=None, help="Comma-separated or repeatable plant_id(s) for dynamic --prepare-local")
    ap.add_argument("--plant-ids-file", type=Path, default=None, help="File with one plant_id per line for dynamic --prepare-local")
    ap.add_argument("--batch-name", default=None, help="Batch name (e.g. batch1_30) setting default bundle/tar paths")
    ap.add_argument("--manifest-path", type=Path, default=Path("src/assets/plants/manifest.json"))
    ap.add_argument("--runs-root", type=Path, default=Path("tools/candidates/video36_runs"))
    ap.add_argument("--allow-gate-warn", action="store_true", help="Allow --prepare-local to proceed even if Gate 1 emits FAIL")
    ap.add_argument("--skip-input-gate", action="store_true", help="Skip Gate 1 input validation during --prepare-local")
    ap.add_argument("--run-remote", action="store_true", help="Run Wan2.1 BF16 V2 ep20 inference on Colab VM")
    ap.add_argument("--retry-on-gate-fail", action="store_true", help="Run Gate 2 on generated MP4 and retry once with seed=1024 on FAIL")
    ap.add_argument("--setup-only", action="store_true", help="Only setup venv, patch musubi, and download BF16 weights")
    ap.add_argument("--plant-id", action="append", default=None, help="Run specific plant_id(s) instead of full batch")
    ap.add_argument("--bundle-dir", type=Path, default=None)
    ap.add_argument("--tar-path", type=Path, default=None)
    ap.add_argument("--lora-path", type=Path, default=Path(f"/content/phase3_lora/{EP20_LORA_FILENAME}"))
    ap.add_argument("--out-dir", type=Path, default=Path("/content/phase3_out"))
    args = ap.parse_args()

    if args.prepare_local:
        dynamic_ids = _parse_plant_ids_args(args.plant_ids, args.plant_ids_file)
        if dynamic_ids:
            species_list = build_species_specs_from_manifest(dynamic_ids, manifest_path=args.manifest_path)
        else:
            species_list = SPECIES_PROFILES[args.profile]

        if args.batch_name:
            safe_batch = re.sub(r"[^\w-]+", "_", str(args.batch_name).strip()).strip("_")
            default_bundle = Path(f"tools/turntable_model_lab/{safe_batch}_bundle")
            default_tar = Path(f"tools/turntable_model_lab/{safe_batch}_bundle.tar.gz")
        elif args.profile == "legacy5":
            default_bundle = Path("tools/turntable_model_lab/phase3b_legacy5_bundle")
            default_tar = Path("tools/turntable_model_lab/phase3b_legacy5_bundle.tar.gz")
        else:
            default_bundle = Path("tools/turntable_model_lab/phase3_bundle")
            default_tar = Path("tools/turntable_model_lab/phase3_bundle.tar.gz")

        info = prepare_local_bundle(
            runs_root=args.runs_root,
            bundle_dir=args.bundle_dir or default_bundle,
            tar_path=args.tar_path or default_tar,
            species=species_list,
            allow_gate_warn=args.allow_gate_warn,
            skip_input_gate=args.skip_input_gate,
        )
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return

    if args.run_remote:
        run_remote_batch(
            bundle_dir=args.bundle_dir or Path("/content/phase3_bundle"),
            lora_path=args.lora_path,
            out_dir=args.out_dir,
            only_plant_ids=args.plant_id,
            setup_only=args.setup_only,
            retry_on_gate_fail=args.retry_on_gate_fail,
        )
        return

    ap.error("Specify --prepare-local or --run-remote")


if __name__ == "__main__":
    main()
