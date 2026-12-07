"""2D candidate review, slicing, manifest sync, and asset management services."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
from typing import Any

from .runtime import (
    REAL_TOOLS_DIR,
    get_path,
    get_studio_module,
    get_subprocess,
    is_safe_path_segment,
    use_studio_module,
)


def refresh_plant_manifest() -> None:
    plants_dir = get_path("PLANTS_DIR")
    try:
        if "generate_plant_manifest" in sys.modules:
            import generate_plant_manifest  # type: ignore

            generate_plant_manifest.generate_manifest(plants_dir=plants_dir)
        else:
            draft_mod = "generate_plant_manifest_task_asset_soft_disable_toggle_and_hide_legacy_plants_032"
            if os.path.exists(os.path.join(REAL_TOOLS_DIR, f"{draft_mod}.py")):
                mod = __import__(draft_mod)
                mod.generate_manifest(plants_dir=plants_dir)
            else:
                import generate_plant_manifest  # type: ignore

                generate_plant_manifest.generate_manifest(plants_dir=plants_dir)
    except Exception as exc:
        print(f"⚠️ 刷新 manifest.json 失败: {exc}")


def _load_asset_variant_entry(
    plant_name: str, variant_id: str, item_path: str, path_prefix: str
) -> dict[str, Any] | None:
    """Build a variant metadata dict for GET /api/assets, or None if no PNG layers exist."""
    layers = [f for f in os.listdir(item_path) if f.endswith(".png")]
    if not layers:
        return None

    display_name = plant_name
    true_color = False
    enabled = True
    source_image = None
    status = "ready"
    ai_analysis = None
    root_width = None
    root_ratio = None
    ground_ellipse = None
    width = None
    height = None

    meta_file = os.path.join(item_path, "metadata.json")
    if os.path.exists(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as mf:
                mdata = json.load(mf)
                if isinstance(mdata, dict):
                    display_name = mdata.get("display_name") or mdata.get("name") or plant_name
                    true_color = bool(mdata.get("true_color", False))
                    enabled = mdata.get("enabled") is not False
                    source_image = mdata.get("source_image")
                    status = mdata.get("status", "ready")
                    ai_analysis = mdata.get("ai_analysis")
                    root_width = mdata.get("root_width")
                    root_ratio = mdata.get("root_ratio")
                    ground_ellipse = mdata.get("ground_ellipse")
                    width = mdata.get("width")
                    height = mdata.get("height")
        except Exception:
            pass

    return {
        "plant_name": plant_name,
        "display_name": display_name,
        "variant_id": variant_id,
        "layers": layers,
        "true_color": true_color,
        "enabled": enabled,
        "source_image": source_image,
        "status": status,
        "ai_analysis": ai_analysis,
        "root_width": root_width,
        "root_ratio": root_ratio,
        "ground_ellipse": ground_ellipse,
        "width": width,
        "height": height,
        "path_prefix": path_prefix,
    }


def get_confirmed_candidates() -> dict[str, Any]:
    cand_file = get_path("CONFIRMED_CANDIDATES_FILE")
    plants_file = get_path("CONFIRMED_PLANTS_FILE")
    target_file = cand_file if os.path.exists(cand_file) else plants_file
    if os.path.exists(target_file):
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def save_confirmed_candidates(data: dict[str, Any]) -> None:
    cand_file = get_path("CONFIRMED_CANDIDATES_FILE")
    plants_file = get_path("CONFIRMED_PLANTS_FILE")
    os.makedirs(os.path.dirname(cand_file), exist_ok=True)
    with open(cand_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    try:
        with open(plants_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def find_source_image_for_asset(plant_name: str, variant_id: str | None = None) -> str | None:
    plants_dir = get_path("PLANTS_DIR")
    candidates_dir = get_path("CANDIDATES_DIR")
    project_root = get_path("PROJECT_ROOT")

    if variant_id:
        v_meta = os.path.join(plants_dir, plant_name, variant_id, "metadata.json")
        if os.path.exists(v_meta):
            try:
                with open(v_meta, "r", encoding="utf-8") as f:
                    m = json.load(f)
                    src = m.get("source_image")
                    if src:
                        for sdir in [os.path.join(candidates_dir, "processed"), candidates_dir]:
                            p = os.path.join(sdir, src)
                            if os.path.exists(p):
                                return p
            except Exception:
                pass

    display_name = None
    if variant_id:
        v_meta = os.path.join(plants_dir, plant_name, variant_id, "metadata.json")
        if os.path.exists(v_meta):
            try:
                with open(v_meta, "r", encoding="utf-8") as f:
                    m = json.load(f)
                    display_name = m.get("display_name")
            except Exception:
                pass

    num_part = plant_name.replace("plant_", "")
    search_dirs = [os.path.join(candidates_dir, "processed"), candidates_dir]
    for sdir in search_dirs:
        if not os.path.exists(sdir):
            continue
        files = os.listdir(sdir)
        for fname in files:
            if fname.lower().endswith((".png", ".jpg", ".jpeg")) and plant_name in fname:
                return os.path.join(sdir, fname)
        if display_name:
            for fname in files:
                if fname.lower().endswith((".png", ".jpg", ".jpeg")) and display_name in fname:
                    return os.path.join(sdir, fname)
        if num_part.isdigit():
            target_num_padded = f"_{num_part}_"
            target_num_int = f"_{int(num_part)}_"
            for fname in files:
                if fname.lower().endswith((".png", ".jpg", ".jpeg")) and (
                    target_num_padded in fname or target_num_int in fname
                ):
                    return os.path.join(sdir, fname)

    demo_uncut = {
        "banana": os.path.join(project_root, "src", "assets", "plants", "banana", "v_uncut", "plant_banana.png"),
        "lily": os.path.join(project_root, "src", "assets", "plants", "lily", "v_uncut", "plant_lily.png"),
        "mushroom": os.path.join(
            project_root, "src", "assets", "plants", "mushroom", "v_uncut", "plant_mushroom.png"
        ),
        "bamboo": os.path.join(project_root, "legacy", "plant_bamboo.png"),
        "bonsai": os.path.join(project_root, "legacy", "plant_bonsai.png"),
        "fern": os.path.join(project_root, "legacy", "plant_fern.png"),
    }
    if plant_name in demo_uncut and os.path.exists(demo_uncut[plant_name]):
        return demo_uncut[plant_name]
    return None


def run_build_asset(
    input_path: str, plant_name: str, variant_id: str, display_name: str | None = None
) -> bool:
    plants_dir = get_path("PLANTS_DIR")
    project_root = get_path("PROJECT_ROOT")
    try:
        if REAL_TOOLS_DIR not in sys.path:
            sys.path.insert(0, REAL_TOOLS_DIR)
        import build_plant_asset  # type: ignore

        out_dir = os.path.join(plants_dir, plant_name, variant_id)
        if build_plant_asset.build_asset(input_path, plant_name, variant_id, out_dir, project_root, display_name):
            return True
    except Exception as exc:
        print(f"Direct build_asset failed ({exc}), falling back to subprocess...")

    build_script = os.path.join(project_root, "tools", "build_plant_asset.py")
    if not os.path.isfile(build_script):
        build_script = os.path.join(REAL_TOOLS_DIR, "build_plant_asset.py")
    sub = get_subprocess()
    cmd = ["uv", "run", "python", build_script, input_path, plant_name, str(variant_id)]
    if display_name:
        cmd.append(display_name)
    cwd = os.path.dirname(build_script)
    result = sub.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode == 0:
        return True

    cmd2 = ["python3", build_script, input_path, plant_name, str(variant_id)]
    if display_name:
        cmd2.append(display_name)
    result2 = sub.run(cmd2, cwd=cwd, capture_output=True, text=True)
    if result2.returncode == 0:
        return True

    raise RuntimeError(f"切片脚本执行失败:\n[uv]: {result.stderr}\n[python3]: {result2.stderr}")


def list_candidates() -> list[str]:
    cand_dir = get_path("CANDIDATES_DIR")
    os.makedirs(cand_dir, exist_ok=True)
    return [
        f
        for f in os.listdir(cand_dir)
        if f.lower().endswith((".png", ".jpg", ".jpeg"))
        and not f.startswith(".")
        and os.path.exists(os.path.join(cand_dir, f))
    ]


def list_trash() -> list[str]:
    trash_dir = get_path("TRASH_DIR")
    os.makedirs(trash_dir, exist_ok=True)
    return [
        f
        for f in os.listdir(trash_dir)
        if f.lower().endswith((".png", ".jpg", ".jpeg")) and not f.startswith(".")
    ]


def list_assets() -> list[dict[str, Any]]:
    plants_dir = get_path("PLANTS_DIR")
    os.makedirs(plants_dir, exist_ok=True)
    variants: list[dict[str, Any]] = []
    for plant_name in os.listdir(plants_dir):
        plant_path = os.path.join(plants_dir, plant_name)
        if os.path.isdir(plant_path):
            has_subdirs = False
            for item in os.listdir(plant_path):
                item_path = os.path.join(plant_path, item)
                if os.path.isdir(item_path):
                    has_subdirs = True
                    entry = _load_asset_variant_entry(plant_name, item, item_path, f"{plant_name}/{item}")
                    if entry is not None:
                        variants.append(entry)
            if not has_subdirs:
                entry = _load_asset_variant_entry(plant_name, "default", plant_path, plant_name)
                if entry is not None:
                    variants.append(entry)
    variants.sort(key=lambda x: (x["plant_name"], x["variant_id"]), reverse=True)
    return variants


def delete_candidate(filename: str) -> dict[str, Any]:
    cand_dir = get_path("CANDIDATES_DIR")
    trash_dir = get_path("TRASH_DIR")
    input_path = os.path.join(cand_dir, filename)
    os.makedirs(trash_dir, exist_ok=True)
    trash_path = os.path.join(trash_dir, filename)
    if os.path.exists(input_path):
        shutil.move(input_path, trash_path)
    conf = get_confirmed_candidates()
    if filename in conf:
        del conf[filename]
        save_confirmed_candidates(conf)
    return {"status": "success"}


def restore_trash(filename: str) -> dict[str, Any]:
    cand_dir = get_path("CANDIDATES_DIR")
    trash_dir = get_path("TRASH_DIR")
    trash_path = os.path.join(trash_dir, filename)
    os.makedirs(cand_dir, exist_ok=True)
    cand_path = os.path.join(cand_dir, filename)
    if os.path.exists(trash_path):
        shutil.move(trash_path, cand_path)
    return {"status": "success"}


def purge_trash(filename: str | None = None, purge_all: bool = False) -> dict[str, Any]:
    trash_dir = get_path("TRASH_DIR")
    if purge_all:
        if os.path.exists(trash_dir):
            for fname in os.listdir(trash_dir):
                fp = os.path.join(trash_dir, fname)
                if os.path.isfile(fp) and not fname.startswith("."):
                    os.remove(fp)
    elif filename:
        target_path = os.path.join(trash_dir, filename)
        if os.path.exists(target_path):
            os.remove(target_path)
    return {"status": "success"}


def toggle_confirm_candidate(filename: str) -> dict[str, Any]:
    if not filename:
        raise ValueError("Missing candidate filename")
    confirmed_data = get_confirmed_candidates()
    if filename in confirmed_data:
        del confirmed_data[filename]
        is_confirmed = False
    else:
        confirmed_data[filename] = {"filename": filename, "confirmed_at": int(time.time())}
        is_confirmed = True
    save_confirmed_candidates(confirmed_data)
    return {"status": "success", "is_confirmed": is_confirmed, "confirmed": confirmed_data}


def set_assets_enabled(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list) or "enabled" not in data:
        raise ValueError("Invalid request payload")

    enabled = bool(data["enabled"])
    plants_dir = get_path("PLANTS_DIR")
    plants_real_root = os.path.realpath(plants_dir)
    validated_targets = []

    for item in data["items"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid item entry")
        plant_name = item.get("plant_name")
        variant_id = item.get("variant_id")
        if not is_safe_path_segment(plant_name) or not is_safe_path_segment(variant_id):
            raise ValueError("Unsafe plant_name or variant_id")
        if variant_id == "default":
            variant_dir = os.path.join(plants_dir, plant_name)
        else:
            variant_dir = os.path.join(plants_dir, plant_name, variant_id)
        real_variant = os.path.realpath(variant_dir)
        if real_variant != plants_real_root and not real_variant.startswith(plants_real_root + os.sep):
            raise ValueError("Path escapes plants directory")
        validated_targets.append((plant_name, variant_id, variant_dir))

    updated_count = 0
    for plant_name, variant_id, variant_dir in validated_targets:
        if not os.path.isdir(variant_dir):
            continue
        meta_file = os.path.join(variant_dir, "metadata.json")
        mdata: dict[str, Any] = {}
        if os.path.exists(meta_file):
            try:
                with open(meta_file, "r", encoding="utf-8") as mf:
                    loaded = json.load(mf)
                    if isinstance(loaded, dict):
                        mdata = loaded
            except Exception:
                mdata = {}
        if not mdata:
            mdata = {"name": plant_name, "variant_id": variant_id}
        mdata["enabled"] = enabled
        with open(meta_file, "w", encoding="utf-8") as mf:
            json.dump(mdata, mf, ensure_ascii=False, indent=4)
        updated_count += 1

    refresh_plant_manifest()
    return {"status": "success", "updated": updated_count, "enabled": enabled}


def remove_asset(plant_name: str, variant_id: str) -> dict[str, Any]:
    if not plant_name or not variant_id:
        raise ValueError("Missing plant_name or variant_id")
    if not is_safe_path_segment(plant_name) or not is_safe_path_segment(variant_id):
        raise ValueError("Unsafe plant_name or variant_id")

    cand_dir = get_path("CANDIDATES_DIR")
    plants_dir = get_path("PLANTS_DIR")
    project_root = get_path("PROJECT_ROOT")

    recalled = False
    processed_dir = os.path.join(cand_dir, "processed")
    if os.path.exists(processed_dir):
        for fname in os.listdir(processed_dir):
            if plant_name in fname:
                src_path = os.path.join(processed_dir, fname)
                if os.path.isfile(src_path) or os.path.islink(src_path):
                    shutil.move(src_path, os.path.join(cand_dir, fname))
                    recalled = True

    variant_dir = os.path.join(plants_dir, plant_name, variant_id)
    if os.path.exists(variant_dir):
        shutil.rmtree(variant_dir)

    plant_dir = os.path.join(plants_dir, plant_name)
    if os.path.exists(plant_dir) and not os.listdir(plant_dir):
        os.rmdir(plant_dir)

    css_path = os.path.join(project_root, "src", "styles.css")
    if os.path.exists(css_path):
        with open(css_path, "r", encoding="utf-8") as f:
            css_content = f.read()
        pattern = (
            r"\n*/\* CSS Output for "
            + re.escape(plant_name)
            + r" [^\n]*Variant: "
            + re.escape(variant_id)
            + r"\)[^\n]*\n(?:\.plant-sprite\.plant-"
            + re.escape(plant_name)
            + r"-v"
            + re.escape(variant_id)
            + r"[^\n]*\n*)+"
        )
        new_css_content = re.sub(pattern, "\n", css_content)
        if new_css_content != css_content:
            with open(css_path, "w", encoding="utf-8") as f:
                f.write(new_css_content)

    refresh_plant_manifest()
    return {"status": "success", "recalled_candidate": recalled}


def reslice_asset(plant_name: str, variant_id: str) -> dict[str, Any]:
    if not plant_name or not variant_id:
        raise ValueError("缺少 plant_name 或 variant_id")
    src_path = find_source_image_for_asset(plant_name, variant_id)
    if not src_path or not os.path.exists(src_path):
        raise FileNotFoundError(f"未找到植物 [{plant_name}] 的原始图像，无法执行重切。")

    plants_dir = get_path("PLANTS_DIR")
    display_name = plant_name
    meta_file = os.path.join(plants_dir, plant_name, variant_id, "metadata.json")
    if os.path.exists(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as mf:
                mdata = json.load(mf)
                display_name = mdata.get("display_name", plant_name)
        except Exception:
            pass

    if not run_build_asset(src_path, plant_name, variant_id, display_name):
        raise RuntimeError("真彩切片生成失败")

    return {
        "status": "success",
        "plant_name": plant_name,
        "variant_id": variant_id,
        "source_image": os.path.basename(src_path),
    }


def reslice_batch(items: list[dict[str, Any]]) -> dict[str, Any]:
    if not items:
        raise ValueError("未指定要重切的植物资产列表")
    plants_dir = get_path("PLANTS_DIR")
    succeeded = 0
    failed = 0
    errors = []

    for item in items:
        p_name = item.get("plant_name")
        v_id = item.get("variant_id")
        try:
            src_path = find_source_image_for_asset(p_name, v_id)
            if not src_path or not os.path.exists(src_path):
                raise FileNotFoundError(f"未找到原图: {p_name}")
            display_name = p_name
            meta_file = os.path.join(plants_dir, p_name, v_id, "metadata.json")
            if os.path.exists(meta_file):
                try:
                    with open(meta_file, "r", encoding="utf-8") as mf:
                        mdata = json.load(mf)
                        display_name = mdata.get("display_name", p_name)
                except Exception:
                    pass
            if run_build_asset(src_path, p_name, v_id, display_name):
                succeeded += 1
            else:
                failed += 1
                errors.append(f"{p_name}: 构建失败")
        except Exception as err:
            failed += 1
            errors.append(f"{p_name}: {err}")

    return {
        "status": "success",
        "total": len(items),
        "succeeded": succeeded,
        "failed": failed,
        "errors": errors,
    }


def process_candidate(
    plant_name: str,
    display_name: str,
    filename: str,
    *,
    queue_video36: bool = False,
    auto_prep_video36: bool = False,
) -> dict[str, Any]:
    if not is_safe_path_segment(plant_name) or not is_safe_path_segment(filename):
        raise ValueError("Invalid plant_name or filename")

    cand_dir = get_path("CANDIDATES_DIR")
    plants_dir = get_path("PLANTS_DIR")
    project_root = get_path("PROJECT_ROOT")

    input_path = os.path.join(cand_dir, filename)
    if not os.path.exists(input_path):
        raise FileNotFoundError("Candidate image not found.")

    build_script = os.path.join(project_root, "tools", "build_plant_asset.py")
    if not os.path.isfile(build_script):
        build_script = os.path.join(REAL_TOOLS_DIR, "build_plant_asset.py")
    cmd = ["uv", "run", "python", build_script, input_path, plant_name, "auto"]
    if display_name:
        cmd.append(display_name)
    result = get_subprocess().run(cmd, cwd=os.path.dirname(build_script), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr or "build_plant_asset failed")

    processed_dir = os.path.join(cand_dir, "processed")
    os.makedirs(processed_dir, exist_ok=True)
    shutil.move(input_path, os.path.join(processed_dir, filename))

    conf = get_confirmed_candidates()
    if filename in conf:
        del conf[filename]
        save_confirmed_candidates(conf)

    refresh_plant_manifest()

    plant_dir = os.path.join(plants_dir, plant_name)
    if os.path.exists(plant_dir):
        subdirs = [
            os.path.join(plant_dir, d)
            for d in os.listdir(plant_dir)
            if os.path.isdir(os.path.join(plant_dir, d))
        ]
        if subdirs:
            newest_dir = max(subdirs, key=lambda d: os.path.getmtime(d))
            meta_file = os.path.join(newest_dir, "metadata.json")
            studio_mod = get_studio_module()

            def run_ai_analysis(meta_path: str, p_name: str, d_name: str):
                with use_studio_module(studio_mod):
                    try:
                        import ai_botanist  # type: ignore

                        analysis = ai_botanist.analyze_plant_botany(p_name, d_name)
                        if os.path.exists(meta_path):
                            with open(meta_path, "r", encoding="utf-8") as f:
                                m = json.load(f)
                            m["status"] = "ready"
                            m["ai_analysis"] = analysis
                            with open(meta_path, "w", encoding="utf-8") as f:
                                json.dump(m, f, ensure_ascii=False, indent=4)
                    except Exception as exc:
                        if os.path.exists(meta_path):
                            try:
                                with open(meta_path, "r", encoding="utf-8") as f:
                                    m = json.load(f)
                                m["status"] = "ready"
                                m["ai_analysis"] = {"status": "failed", "brief": f"Error: {exc}"}
                                with open(meta_path, "w", encoding="utf-8") as f:
                                    json.dump(m, f, ensure_ascii=False, indent=4)
                            except Exception:
                                pass
                    finally:
                        refresh_plant_manifest()

            threading.Thread(
                target=run_ai_analysis,
                args=(meta_file, plant_name, display_name),
                daemon=True,
            ).start()

    queued = False
    prep_job_id = None
    if queue_video36 or auto_prep_video36:
        from .video36_queue import add_to_queue

        add_to_queue([plant_name], source="2d_ingest")
        queued = True

    if auto_prep_video36:
        from .video36 import start_video36_job

        try:
            prep_job = start_video36_job(
                plant_id=plant_name,
                stages="prep",
                mode="2half",
                key_mode="auto",
                force=False,
            )
            prep_job_id = prep_job.get("job_id")
        except RuntimeError:
            pass

    return {
        "status": "success",
        "plant_name": plant_name,
        "queued_video36": queued,
        "prep_job_id": prep_job_id,
    }
