#!/usr/bin/env python3
"""
Concurrent resumable V3.1 15-degree elevated spherical 3D botanical asset generator,
V3 layer ingester (`--ingest`), and zero-cost `single360` Flow bundle preparer.

Usage examples:
  python tools/batch_regen_v31_3d.py --plants plant_0134,plant_0013,plant_0054 --concurrency 3 --force
  python tools/batch_regen_v31_3d.py --plants plant_0134,plant_0013,plant_0054 --skip-existing --ingest --prep-single360
  python tools/batch_regen_v31_3d.py --all-enabled --concurrency 4 --skip-existing
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import json
import math
import re
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_plant_asset  # noqa: E402
import generate_plant_manifest  # noqa: E402
import plant_video36_pipeline as pvp  # noqa: E402

PROCESSED_DIR = pvp.CANDIDATES_PROCESSED_DIR
PLANTS_DIR = pvp.REPO_ROOT / "src" / "assets" / "plants"
INGEST_LOCK = threading.Lock()

SPECIES_HINTS = {
    "plant_0134": (
        "mature golden-autumn Ginkgo biloba maidenhair tree with vibrant golden-yellow and chartreuse fan-shaped leaves; "
        "dense multi-layered clusters of golden fan leaves and foreground limbs extending forward across and in front of the "
        "furrowed brown trunk (never a bare exposed trunk splitting symmetrically left and right)"
    ),
    "plant_0013": (
        "Malus 'Royalty' ornamental purple-crimson crabapple tree bursting with deep burgundy-purple glossy foliage and vivid "
        "magenta-rose spring blossoms arranged in a thick spherical canopy whose foreground flowering branches drape toward "
        "the viewer across the dark-bark trunk"
    ),
    "plant_0054": (
        "Helleborus orientalis Lenten rose perennial clump with lush leathery dark-green palmately divided basal leaves and "
        "10-12 creamy-white / greenish-white nodding cup-shaped flowers with subtle pale-rose edges and golden stamen rings; "
        "clean bare basal stems meeting directly on pure #FFFFFF white background at bottom-center with ZERO soil clump, "
        "ZERO pebbles, and ZERO dark dirt patches"
    ),
}

MORPHOLOGY_GUIDANCE = {
    "tree": (
        "rounded, full-volume 3D ovoid tree crown where prominent front-facing leafy/flowering branches reach forward "
        "toward the camera and overlap the upper and middle trunk, with deeper shaded rear foliage behind it—NEVER draw "
        "a flat pressed-herbarium Y-fork with a bare trunk separating flat left and right branches"
    ),
    "shrub": (
        "compact, plump dome-shaped 3D shrub mound whose woody twigs, foliage, and flowers radiate outward in all 360 "
        "horizontal directions around the intact bottom-center stem crown, with prominent foreground clusters overlapping "
        "the central stems"
    ),
    "flower": (
        "lush 3D radial multi-stemmed perennial clump with angled and foreshortened foreground blossoms, buds, and foliage "
        "projecting forward toward the viewer in front of the central stems, plus deeper mid-ground and rear blooms behind—"
        "never a flat circular wreath, single stem, or pressed planar fan"
    ),
    "groundcover": (
        "dense, plump self-supporting domed 3D cushion/rosette cluster seen slightly from above with layered front-to-back "
        "leaf depth rising from a single clean basal stem crown at bottom-center"
    ),
}


def load_manifest_index() -> tuple[dict[str, dict], list[str]]:
    data = json.loads(pvp.MANIFEST_PATH.read_text(encoding="utf-8"))
    by_id: dict[str, dict] = {}
    ordered: list[str] = []
    for rec in data.get("plants") or []:
        if not isinstance(rec, dict):
            continue
        pid = str(rec.get("name") or "").strip()
        if pid:
            by_id[pid] = rec
            ordered.append(pid)
    return by_id, ordered


def resolve_plant_ids(args: argparse.Namespace, ordered_ids: list[str]) -> list[str]:
    if args.plants:
        out: list[str] = []
        for tok in args.plants.replace(",", " ").split():
            if tok and tok not in out:
                out.append(tok)
        return out
    if args.plants_file:
        path = Path(args.plants_file)
        if not path.exists():
            raise FileNotFoundError(f"Missing plants file: {path}")
        out = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            clean = raw.split("#", 1)[0].strip()
            for tok in clean.replace(",", " ").split():
                if tok and tok not in out:
                    out.append(tok)
        return out
    if args.all_enabled:
        return list(ordered_ids)
    raise ValueError("Specify --plants, --plants-file, or --all-enabled")


def safe_zh_slug(rec: dict, plant_id: str) -> str:
    ai = rec.get("ai_analysis") if isinstance(rec.get("ai_analysis"), dict) else {}
    raw = str(ai.get("zh_name") or rec.get("display_name") or plant_id).strip()
    raw = re.sub(r"\s*\([^)]*\)\s*", "", raw).strip()
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", raw).strip("_")
    return slug or plant_id


def build_v31_3d_prompt(rec: dict, plant_id: str) -> str:
    ai = rec.get("ai_analysis") if isinstance(rec.get("ai_analysis"), dict) else {}
    sci = str(ai.get("scientific_name") or rec.get("latin_name") or "").strip()
    zh = str(ai.get("zh_name") or rec.get("display_name") or plant_id).strip()
    ptype = str(ai.get("plant_type") or "shrub").strip().lower()
    if ptype not in MORPHOLOGY_GUIDANCE:
        ptype = "shrub"
    habit = str(ai.get("growth_habit") or "bush").strip()
    brief = str(ai.get("brief") or "").strip()
    morph_text = MORPHOLOGY_GUIDANCE[ptype]
    species_hint = SPECIES_HINTS.get(plant_id, "")

    subject = f"{sci} ({zh}, botanical {ptype}, {habit} habit)" if sci else f"{zh} ({ptype}, {habit} habit)"
    parts = [
        f"Generate a 1:1 square botanical game asset illustration of a complete, freestanding, grounded whole specimen of {subject}.",
    ]
    if species_hint:
        parts.append(f"Botanical appearance: {species_hint}.")
    elif brief:
        parts.append(f"Species notes: {brief}")

    parts.append(
        f"3D SPHERICAL PERSPECTIVE (V3.1 TURNTABLE-READY): Render from a subtle 15-degree elevated front camera angle with a {morph_text}. "
        "Include strong foreground-to-background 3D depth overlap—explicitly place foreshortened branches, leaves, or blossoms extending "
        "forward toward the viewer in front of the central stem/trunk, deeper darker shaded rear foliage peeking behind, and slight natural "
        "asymmetry between left and right sides so a 3D video generator immediately sees a thick, spherical radial volume rather than a flat "
        "2D cutout."
    )
    parts.append(
        "GROUNDED CLEAN BASE: The intact basal woody trunk, stem cluster, or root crown rests cleanly and upright at bottom-center "
        "on pure #FFFFFF white. Leave roughly 6% pure white margin on all four edges so nothing touches or gets cropped by the canvas border. "
        "Strictly ZERO soil clumps, ZERO dirt mounds, ZERO pebbles, ZERO pots, ZERO floor/cast shadows, ZERO paper grain or vignette, "
        "and ZERO text or labels."
    )
    parts.append(
        "STYLE & PURE WHITE BACKGROUND: Semi-realistic botanical watercolor and crisp fine dark-ink line art in rich, vibrant natural true "
        "colors isolated on a 100% pure solid #FFFFFF white background across all 4 corners and exterior edges."
    )
    return " ".join(parts)


def _check_v31_image_qc(img_path: Path) -> dict:
    with Image.open(img_path) as im:
        rgb = np.array(im.convert("RGB"), dtype=np.uint8)
    h, w, _ = rgb.shape
    square_ok = w == h and w >= 512
    r_min = rgb.min(axis=2)

    corner_patches = [
        r_min[:16, :16],
        r_min[:16, -16:],
        r_min[-16:, :16],
        r_min[-16:, -16:],
    ]
    corner_min = min(int(p.mean()) for p in corner_patches)
    corners_pure_white = all(float((p >= 235).mean()) >= 0.98 for p in corner_patches)

    border = np.concatenate([r_min[:4, :].ravel(), r_min[-4:, :].ravel(), r_min[4:-4, :4].ravel(), r_min[4:-4, -4:].ravel()])
    border_spill_ratio = round(float((border < 235).mean()), 4)
    fg_ratio = round(float(((255 - r_min) > 25).mean()), 4)

    reasons = []
    if not square_ok:
        reasons.append(f"non_square_or_small({w}x{h})")
    if not corners_pure_white:
        reasons.append(f"dirty_corners(min_mean={corner_min})")
    if border_spill_ratio > 0.005:
        reasons.append(f"border_crop({border_spill_ratio:.4f})")
    if not (0.12 <= fg_ratio <= 0.85):
        reasons.append(f"bad_fg_ratio({fg_ratio:.4f})")

    return {
        "passed": len(reasons) == 0,
        "width": int(w),
        "height": int(h),
        "corner_min_mean": corner_min,
        "border_spill_ratio": border_spill_ratio,
        "fg_ratio": fg_ratio,
        "reasons": reasons,
    }


def _generate_single_v31_image(
    plant_id: str,
    rec: dict,
    out_path: Path,
    model: str,
    timeout: int,
    max_retries: int,
) -> tuple[dict, int]:
    pvp._ensure_api_key_silently()
    from google import genai
    from google.genai import types

    img_timeout = min(int(timeout), 180)
    prompt = build_v31_3d_prompt(rec, plant_id)
    last_qc: dict = {}
    attempts_used = 0

    for attempt in range(max_retries + 1):
        attempts_used = attempt + 1
        client = genai.Client(
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=img_timeout * 1000,
                retry_options=types.HttpRetryOptions(attempts=1),
            )
        )
        interaction = client.interactions.create(
            api_version="v1beta",
            model=model,
            input=[{"type": "text", "text": prompt}],
            timeout=float(img_timeout),
        )
        raw_bytes = pvp._extract_output_image_bytes(interaction, client)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im.convert("RGB").save(out_path, format="PNG")
        last_qc = _check_v31_image_qc(out_path)
        if last_qc["passed"]:
            return last_qc, attempts_used
        print(f"[v31_3d] {plant_id} attempt {attempts_used} QC warn: {last_qc['reasons']}")

    return last_qc, attempts_used


def _ingest_v31_variant(plant_id: str, rec: dict, img_path: Path) -> dict:
    plant_dir = PLANTS_DIR / plant_id
    with INGEST_LOCK:
        numeric_ids: list[tuple[int, str]] = []
        active_prev: list[Path] = []
        if plant_dir.is_dir():
            for sub in sorted(plant_dir.iterdir()):
                if not sub.is_dir() or sub.name in generate_plant_manifest.SKIP_VARIANTS:
                    continue
                if sub.name.isdigit():
                    numeric_ids.append((int(sub.name), sub.name))
                meta_p = sub / "metadata.json"
                if meta_p.is_file():
                    try:
                        m = json.loads(meta_p.read_text(encoding="utf-8"))
                        if m.get("enabled", True) is not False:
                            active_prev.append(sub)
                    except Exception:
                        pass

        next_num = (max(n for n, _ in numeric_ids) + 1) if numeric_ids else 1
        next_vid = f"{next_num:02d}"
        out_dir = plant_dir / next_vid
        ai = rec.get("ai_analysis") if isinstance(rec.get("ai_analysis"), dict) else None
        display_name = str(rec.get("display_name") or (ai or {}).get("zh_name") or plant_id)

        ok = build_plant_asset.build_asset(
            str(img_path),
            plant_id,
            next_vid,
            str(out_dir),
            str(pvp.REPO_ROOT),
            display_name=display_name,
            inject_css=False,
        )
        if not ok:
            raise RuntimeError(f"build_asset failed for {plant_id}/{next_vid}")

        new_meta_path = out_dir / "metadata.json"
        new_meta = json.loads(new_meta_path.read_text(encoding="utf-8"))
        new_meta["display_name"] = display_name
        if ai is not None:
            new_meta["ai_analysis"] = ai
        new_meta["status"] = "ready"
        new_meta["enabled"] = True
        new_meta_path.write_text(json.dumps(new_meta, ensure_ascii=False, indent=4), encoding="utf-8")

        disabled_prev: list[str] = []
        for prev_dir in active_prev:
            if prev_dir.name == next_vid:
                continue
            prev_meta_p = prev_dir / "metadata.json"
            if prev_meta_p.is_file():
                pm = json.loads(prev_meta_p.read_text(encoding="utf-8"))
                pm["enabled"] = False
                prev_meta_p.write_text(json.dumps(pm, ensure_ascii=False, indent=4), encoding="utf-8")
                disabled_prev.append(prev_dir.name)

        return {
            "variant_id": next_vid,
            "disabled_variants": disabled_prev,
            "root_anchor": new_meta.get("root_anchor"),
            "root_width": new_meta.get("root_width"),
        }


def _prep_single360_bundle(plant_id: str, rec: dict, img_path: Path) -> dict:
    run_dir = pvp.RUNS_ROOT / plant_id
    ns = argparse.Namespace(
        plant_id=plant_id,
        mode="single360",
        stages="prep",
        front_image=img_path,
        right_image=None,
        back_image=None,
        left_image=None,
        key_mode="auto",
        image_model="gemini-nano-banana-2.1",
        video_model="gemini-omni-1.2-flash",
        duration="4s",
        resolution="720p",
        timeout=300,
        force=False,
        draft=True,
        segment="all",
        half="both",
        mirror_q0_for_270=False,
        reverse_first_half=False,
        reverse_second_half=False,
    )
    prep_meta = pvp.run_prep_stage(ns, rec, run_dir)
    bundle_dir = pvp.export_flow_bundle(plant_id, run_dir, prep_meta)
    return {
        "ref_000": prep_meta.get("ref_000"),
        "resolved_key_mode": prep_meta.get("resolved_key_mode"),
        "flow_bundle": str(bundle_dir),
    }


def _save_contact_sheet(results: list[dict], out_jpg: Path) -> Path | None:
    tiles: list[tuple[str, Path, bool]] = []
    for item in results:
        p = item.get("output_path")
        if p and Path(p).is_file():
            qc = item.get("qc") or {}
            label = f"{item['plant_id']} {item.get('zh_name', '')} fg={qc.get('fg_ratio', '?')} {'OK' if qc.get('passed') else 'WARN'}"
            tiles.append((label, Path(p), bool(qc.get("passed", False))))
    if not tiles:
        return None

    cols = min(3, max(1, len(tiles)))
    rows = math.ceil(len(tiles) / cols)
    tile_w, tile_h = 460, 488
    sheet = Image.new("RGB", (cols * tile_w, rows * tile_h), (248, 250, 252))
    draw = ImageDraw.Draw(sheet)

    for idx, (label, img_p, passed) in enumerate(tiles):
        r, c = divmod(idx, cols)
        x0, y0 = c * tile_w, r * tile_h
        banner_col = (34, 139, 34) if passed else (200, 120, 20)
        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + 26], fill=banner_col)
        draw.text((x0 + 8, y0 + 6), label[:64], fill=(255, 255, 255))
        with Image.open(img_p) as im:
            sq = im.convert("RGB").resize((tile_w - 8, tile_w - 8), Image.Resampling.LANCZOS)
        sheet.paste(sq, (x0 + 4, y0 + 28))
        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], outline=banner_col, width=2)

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_jpg, quality=92)
    return out_jpg


def _process_one(plant_id: str, rec: dict, args: argparse.Namespace) -> dict:
    t0 = time.time()
    zh = safe_zh_slug(rec, plant_id)
    out_path = PROCESSED_DIR / f"candidate_{plant_id}_{zh}_v31_3d.png"
    res: dict = {
        "plant_id": plant_id,
        "zh_name": zh,
        "output_path": str(out_path),
        "status": "FAILED",
        "skipped_gen": False,
        "attempts": 0,
        "qc": None,
        "ingest": None,
        "prep_single360": None,
        "error": None,
    }
    try:
        if args.skip_existing and (not args.force) and out_path.is_file():
            qc = _check_v31_image_qc(out_path)
            if qc["passed"]:
                res["skipped_gen"] = True
                res["qc"] = qc
            else:
                qc, attempts = _generate_single_v31_image(
                    plant_id, rec, out_path, args.image_model, args.timeout, args.max_retries
                )
                res["qc"] = qc
                res["attempts"] = attempts
        else:
            qc, attempts = _generate_single_v31_image(
                plant_id, rec, out_path, args.image_model, args.timeout, args.max_retries
            )
            res["qc"] = qc
            res["attempts"] = attempts

        if args.ingest:
            res["ingest"] = _ingest_v31_variant(plant_id, rec, out_path)

        res["status"] = "PASS" if (res["qc"] or {}).get("passed", False) else "REVIEW"
    except Exception as exc:
        res["error"] = f"{type(exc).__name__}: {exc}"
    res["elapsed_sec"] = round(time.time() - t0, 2)
    return res


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch regenerate V3.1 15-deg elevated spherical 3D plant assets")
    parser.add_argument("--plants", default="", help="Comma/space-separated plant IDs")
    parser.add_argument("--plants-file", default="", help="Text file of plant IDs")
    parser.add_argument("--all-enabled", action="store_true", help="Run against all enabled species in manifest.json")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--image-model", default="gemini-nano-banana-2.1")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--skip-existing", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--ingest", action="store_true", help="Slice into next sequential variant & rebuild manifest.json")
    parser.add_argument("--prep-single360", action="store_true", help="Run zero-cost single360 prep & Flow export bundle")
    args = parser.parse_args()

    by_id, ordered = load_manifest_index()
    target_ids = resolve_plant_ids(args, ordered)
    unknown = [pid for pid in target_ids if pid not in by_id]
    if unknown:
        raise KeyError(f"Plant IDs not found in manifest.json: {unknown}")

    results_by_id: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=max(1, int(args.concurrency))) as pool:
        futures = {pool.submit(_process_one, pid, by_id[pid], args): pid for pid in target_ids}
        for fut in as_completed(futures):
            pid = futures[fut]
            item = fut.result()
            results_by_id[pid] = item
            print(f"[v31_3d] {pid} ({item['zh_name']}) -> {item['status']} ({item['elapsed_sec']}s)")

    ordered_results = [results_by_id[pid] for pid in target_ids]
    if args.ingest:
        manifest = generate_plant_manifest.generate_manifest(plants_dir=str(PLANTS_DIR))
        print(f"[v31_3d] Rebuilt manifest.json -> {manifest['total_species']} enabled species")
    if args.prep_single360:
        for item in ordered_results:
            if item["error"] or not Path(item["output_path"]).is_file():
                continue
            latest_rec = pvp._load_manifest_record(item["plant_id"])
            item["prep_single360"] = _prep_single360_bundle(item["plant_id"], latest_rec, Path(item["output_path"]))
        if args.ingest:
            pvp.rebuild_video36_index()

    sheet_path = _save_contact_sheet(ordered_results, PROCESSED_DIR / "v31_3d_batch_contact_sheet.jpg")
    report = {
        "generated_at": int(time.time()),
        "total": len(ordered_results),
        "pass": sum(1 for r in ordered_results if r["status"] == "PASS"),
        "review": sum(1 for r in ordered_results if r["status"] == "REVIEW"),
        "failed": sum(1 for r in ordered_results if r["status"] == "FAILED"),
        "contact_sheet": str(sheet_path) if sheet_path else None,
        "results": ordered_results,
    }
    report_path = PROCESSED_DIR / "v31_3d_batch_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
