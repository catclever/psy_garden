#!/usr/bin/env python3
"""Remote Colab runner for Task #065 Phase 0: Wan2.1-I2V-14B + Remade-AI/Rotate zero-training baseline."""

import shutil
import subprocess
import time
from pathlib import Path

t_start = time.perf_counter()

subprocess.run(["pkill", "-9", "-f", "wan21_infer.py"], check=False)
time.sleep(1.0)

print("=== GPU & SYSTEM ===", flush=True)
print(
    subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,driver_version", "--format=csv,noheader"],
        text=True,
    ).strip(),
    flush=True,
)
total, used, free = shutil.disk_usage("/content")
print(f"/content disk free: {free / (1024**3):.1f} GB", flush=True)

for d in ["/content/phase0_in", "/content/phase0_out", "/content/venvs"]:
    Path(d).mkdir(parents=True, exist_ok=True)

venv_py = "/content/venvs/wan21/bin/python"
check_cmd = [
    venv_py,
    "-c",
    "import torch, torchvision, diffusers, transformers, peft, accelerate, bitsandbytes; "
    "from diffusers import AutoencoderKLWan, WanImageToVideoPipeline, WanTransformer3DModel, UniPCMultistepScheduler, BitsAndBytesConfig; "
    "print('IMPORTS_OK', torch.__version__, diffusers.__version__, transformers.__version__, bitsandbytes.__version__)",
]


def sh(cmd):
    print("+", " ".join(cmd), flush=True)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.stdout:
        print(res.stdout[-4000:], flush=True)
    if res.stderr:
        print(res.stderr[-4000:], flush=True)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {cmd}\nSTDERR:\n{res.stderr[-2500:]}")


venv_ready = False
if Path(venv_py).exists():
    chk = subprocess.run(check_cmd, capture_output=True, text=True)
    if chk.returncode == 0:
        print("Reusing existing venv:", chk.stdout.strip(), flush=True)
        venv_ready = True

if not venv_ready:
    if not shutil.which("uv"):
        subprocess.run(["pip", "install", "-q", "uv"], check=True)
    if Path("/content/venvs/wan21").exists():
        shutil.rmtree("/content/venvs/wan21")
    sh(["uv", "venv", "--python", "3.11", "/content/venvs/wan21"])
    sh([
        "uv",
        "pip",
        "install",
        "-p",
        venv_py,
        "--extra-index-url",
        "https://download.pytorch.org/whl/cu124",
        "--index-strategy",
        "unsafe-best-match",
        "torch==2.5.1+cu124",
        "torchvision==0.20.1+cu124",
        "diffusers==0.34.0",
        "transformers==4.51.3",
        "accelerate==1.6.0",
        "peft==0.15.2",
        "huggingface-hub==0.30.2",
        "safetensors==0.5.3",
        "bitsandbytes==0.45.5",
        "numpy==2.2.4",
        "sentencepiece",
        "ftfy",
        "imageio",
        "imageio-ffmpeg",
        "pillow",
        "einops",
        "psutil",
        "hf-xet",
    ])
    sh(check_cmd)

t_setup = time.perf_counter() - t_start
print(f"Wan2.1 setup ready in {t_setup:.1f}s", flush=True)

infer_code = f'''
import gc, json, time, traceback
from pathlib import Path
import psutil
import torch
from PIL import Image
from transformers import AutoTokenizer, CLIPVisionModel, UMT5EncoderModel
from diffusers import (
    AutoencoderKLWan,
    BitsAndBytesConfig,
    UniPCMultistepScheduler,
    WanImageToVideoPipeline,
    WanTransformer3DModel,
)
from diffusers.utils import export_to_video

torch.backends.cuda.matmul.allow_tf32 = True

model_id = "Wan-AI/Wan2.1-I2V-14B-480P-Diffusers"
lora_repo = "Remade-AI/Rotate"
lora_weight = "rotate_20_epochs.safetensors"
num_steps = 25

vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
ram_gb = psutil.virtual_memory().total / (1024**3)
gpu_name = torch.cuda.get_device_name(0)

results = {{
    "model": model_id,
    "lora": f"{{lora_repo}}/{{lora_weight}}",
    "gpu_name": gpu_name,
    "vram_gb": round(vram_gb, 2),
    "ram_gb": round(ram_gb, 2),
    "setup_sec": round({t_setup:.2f}, 2),
    "num_inference_steps": num_steps,
    "load_mode": None,
    "load_sec": None,
    "plants": {{}},
    "error": None,
}}

def save_metrics():
    Path("/content/phase0_out/metrics_phase0.json").write_text(json.dumps(results, indent=2))

def log_mem(tag):
    vm = psutil.virtual_memory()
    vram_alloc = torch.cuda.memory_allocated() / (1024**3)
    vram_res = torch.cuda.memory_reserved() / (1024**3)
    print(f"[MEM {{tag}}] RAM={{vm.used/(1024**3):.1f}}/{{vm.total/(1024**3):.1f}}GB VRAM_alloc={{vram_alloc:.2f}}GB VRAM_res={{vram_res:.2f}}GB", flush=True)

neg_prompt = (
    "blurry, photorealistic 3d render, messy clay, dark shadows, gray background, "
    "camera zoom, camera pan, morphing, flickering, extra objects, text, watermark"
)
jobs = [
    (
        "plant_0134",
        "A hand-drawn botanical ink and watercolor illustration of a golden ginkgo tree with crisp dark outlines and delicate yellow fan-shaped leaves on a solid pure white studio background. The ginkgo tree performs a smooth steady r0t4tion 360 degrees rotation in place on an invisible turntable, constant scale, fixed camera angle, pure white background.",
    ),
    (
        "plant_0050",
        "A botanical illustration of a golden barrel cactus with bright yellow spines and yellow crown flowers on a solid pure white studio background. The cactus performs a smooth steady r0t4tion 360 degrees rotation in place on an invisible turntable, constant scale, fixed camera angle, pure white background.",
    ),
]

try:
    t0 = time.perf_counter()
    print(f"Stage 1: Pre-encoding prompts with UMT5-XXL on {{gpu_name}}...", flush=True)
    tokenizer = AutoTokenizer.from_pretrained(model_id, subfolder="tokenizer")
    text_encoder = UMT5EncoderModel.from_pretrained(
        model_id, subfolder="text_encoder", torch_dtype=torch.bfloat16
    ).to("cuda")
    log_mem("text_encoder_on_cuda")

    def encode_text(text: str):
        # Match WanImageToVideoPipeline._get_t5_prompt_embeds
        text_inputs = tokenizer(
            [text],
            padding="max_length",
            max_length=512,
            truncation=True,
            add_special_tokens=True,
            return_attention_mask=True,
            return_tensors="pt",
        )
        ids = text_inputs.input_ids.to("cuda")
        mask = text_inputs.attention_mask.to("cuda")
        seq_lens = mask.gt(0).sum(dim=1).long()
        with torch.no_grad():
            embeds = text_encoder(ids, mask).last_hidden_state
        embeds = embeds.to(dtype=torch.bfloat16)
        embeds = [u[:v] for u, v in zip(embeds, seq_lens)]
        embeds = torch.stack(
            [torch.cat([u, u.new_zeros(512 - u.size(0), u.size(1))]) for u in embeds],
            dim=0,
        )
        return embeds.cpu()

    neg_embeds_cpu = encode_text(neg_prompt)
    prompt_embeds_map = {{pid: encode_text(prompt) for pid, prompt in jobs}}
    print("Prompts encoded cleanly:", {{k: list(v.shape) for k, v in prompt_embeds_map.items()}}, flush=True)

    del text_encoder, tokenizer
    gc.collect()
    torch.cuda.empty_cache()
    log_mem("after_text_encoder_freed")

    print(f"Stage 2: Loading CLIP image_encoder, Wan VAE, and Wan2.1-14B transformer (vram={{vram_gb:.1f}}GB)...", flush=True)
    image_encoder = CLIPVisionModel.from_pretrained(model_id, subfolder="image_encoder", torch_dtype=torch.float32)
    vae = AutoencoderKLWan.from_pretrained(model_id, subfolder="vae", torch_dtype=torch.float32)

    if vram_gb >= 38.0:
        transformer = WanTransformer3DModel.from_pretrained(
            model_id, subfolder="transformer", torch_dtype=torch.bfloat16
        )
        pipe = WanImageToVideoPipeline.from_pretrained(
            model_id,
            transformer=transformer,
            vae=vae,
            image_encoder=image_encoder,
            text_encoder=None,
            tokenizer=None,
            torch_dtype=torch.bfloat16,
        )
        pipe.load_lora_weights(lora_repo, weight_name=lora_weight, adapter_name="rotate")
        pipe.set_adapters(["rotate"], adapter_weights=[1.0])
        pipe.fuse_lora(lora_scale=1.0)
        pipe.unload_lora_weights()
        pipe.vae.enable_tiling()
        if vram_gb >= 55.0:
            pipe.transformer.to("cuda")
            pipe.image_encoder.to("cuda")
            pipe.vae.to("cuda")
            load_mode = "bf16_cuda_full_no_text_encoder"
        else:
            pipe.enable_model_cpu_offload()
            load_mode = "bf16_model_cpu_offload_no_text_encoder"
    else:
        try:
            qcfg = BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_compute_dtype=torch.bfloat16,
                bnb_4bit_use_double_quant=True,
            )
            transformer = WanTransformer3DModel.from_pretrained(
                model_id,
                subfolder="transformer",
                quantization_config=qcfg,
                torch_dtype=torch.bfloat16,
            )
            pipe = WanImageToVideoPipeline.from_pretrained(
                model_id,
                transformer=transformer,
                vae=vae,
                image_encoder=image_encoder,
                text_encoder=None,
                tokenizer=None,
                torch_dtype=torch.bfloat16,
            )
            pipe.load_lora_weights(lora_repo, weight_name=lora_weight, adapter_name="rotate")
            pipe.set_adapters(["rotate"], adapter_weights=[1.0])
            for pname, param in pipe.transformer.named_parameters():
                if "lora" in pname.lower():
                    param.data = param.data.to(device="cuda", dtype=torch.bfloat16)
            pipe.image_encoder.to("cuda")
            pipe.vae.to("cuda")
            pipe.vae.enable_tiling()
            print("Transformer param devices:", {{str(p.device) for p in pipe.transformer.parameters()}}, flush=True)
            load_mode = "nf4_gpu_resident_no_text_encoder"
        except Exception as e:
            print("NF4 + LoRA path failed, falling back to bf16 block_level group_offloading:", type(e).__name__, e, flush=True)
            gc.collect()
            torch.cuda.empty_cache()
            from diffusers.hooks import apply_group_offloading
            transformer = WanTransformer3DModel.from_pretrained(
                model_id, subfolder="transformer", torch_dtype=torch.bfloat16
            )
            pipe = WanImageToVideoPipeline.from_pretrained(
                model_id,
                transformer=transformer,
                vae=vae,
                image_encoder=image_encoder,
                text_encoder=None,
                tokenizer=None,
                torch_dtype=torch.bfloat16,
            )
            pipe.load_lora_weights(lora_repo, weight_name=lora_weight, adapter_name="rotate")
            pipe.set_adapters(["rotate"], adapter_weights=[1.0])
            pipe.fuse_lora(lora_scale=1.0)
            pipe.unload_lora_weights()
            apply_group_offloading(
                pipe.transformer,
                onload_device=torch.device("cuda"),
                offload_device=torch.device("cpu"),
                offload_type="block_level",
                num_blocks_per_group=1,
                use_stream=True,
            )
            pipe.image_encoder.to("cuda")
            pipe.vae.to("cuda")
            pipe.vae.enable_tiling()
            load_mode = "bf16_block1_stream_group_offload"

    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config, flow_shift=5.0)
    results["load_mode"] = load_mode
    results["load_sec"] = round(time.perf_counter() - t0, 2)
    save_metrics()
    log_mem("pipeline_ready")
    print(f"Pipeline ready in {{results['load_sec']}}s via {{load_mode}}", flush=True)

    for pid, _ in jobs:
        print(f"=== Inferring {{pid}} (512x512, 81 frames, {{num_steps}} steps) ===", flush=True)
        torch.cuda.reset_peak_memory_stats()
        img = Image.open(f"/content/phase0_in/{{pid}}.png").convert("RGB").resize((512, 512), Image.Resampling.LANCZOS)
        ti0 = time.perf_counter()
        gen = torch.Generator(device="cpu").manual_seed(42)

        def step_cb(_pipe, step_idx, _t, cb_kwargs):
            s = step_idx + 1
            elapsed = time.perf_counter() - ti0
            eta = (elapsed / s) * (num_steps - s)
            peak = torch.cuda.max_memory_allocated() / (1024**3)
            print(f"  [{{pid}}] step {{s}}/{{num_steps}} elapsed={{elapsed:.1f}}s eta={{eta:.1f}}s peak_vram={{peak:.2f}}GB", flush=True)
            return cb_kwargs

        p_emb = prompt_embeds_map[pid].to(device="cuda", dtype=torch.bfloat16)
        n_emb = neg_embeds_cpu.to(device="cuda", dtype=torch.bfloat16)
        out = pipe(
            image=img,
            prompt_embeds=p_emb,
            negative_prompt_embeds=n_emb,
            height=512,
            width=512,
            num_frames=81,
            num_inference_steps=num_steps,
            guidance_scale=6.0,
            generator=gen,
            callback_on_step_end=step_cb,
        )
        frames = out.frames[0]
        out_mp4 = Path(f"/content/phase0_out/wan21_rotate_{{pid}}.mp4")
        export_to_video(frames, str(out_mp4), fps=16)
        infer_sec = time.perf_counter() - ti0
        peak_gb = torch.cuda.max_memory_allocated() / (1024**3)
        results["plants"][pid] = {{
            "infer_sec": round(infer_sec, 2),
            "peak_vram_gb": round(peak_gb, 2),
            "mp4_bytes": out_mp4.stat().st_size,
            "num_frames": len(frames),
        }}
        save_metrics()
        print(f"DONE {{pid}}:", results["plants"][pid], flush=True)
        del out, frames, p_emb, n_emb
        gc.collect()
        torch.cuda.empty_cache()

except Exception:
    results["error"] = traceback.format_exc()
    print("PHASE0_ERROR:", results["error"], flush=True)

save_metrics()
print("PHASE0_DONE", flush=True)
'''

Path("/tmp/wan21_infer.py").write_text(infer_code)
print("+ streaming /tmp/wan21_infer.py", flush=True)
proc = subprocess.Popen(
    [venv_py, "-u", "/tmp/wan21_infer.py"],
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    bufsize=1,
)
for line in proc.stdout:
    print(line, end="", flush=True)
rc = proc.wait()
if rc != 0:
    raise RuntimeError(f"wan21_infer.py failed with returncode {rc}")
