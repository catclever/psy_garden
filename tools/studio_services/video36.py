"""36F turntable registry, job execution, QA audit, reslice, and publish services."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .runtime import (
    REAL_TOOLS_DIR,
    cfg,
    get_path,
    get_studio_module,
    get_subprocess,
    is_safe_path_segment,
    safe_read_json,
    use_studio_module,
)


def resolve_video36_python_cmd(args_list: list[str], require_genai: bool = True) -> list[str]:
    project_root = get_path("PROJECT_ROOT")
    pipeline_script = os.path.join(project_root, "tools", "plant_video36_pipeline.py")
    if not os.path.isfile(pipeline_script):
        pipeline_script = os.path.join(REAL_TOOLS_DIR, "plant_video36_pipeline.py")
    required_mods = (
        ("google.genai", "PIL", "numpy", "scipy")
        if require_genai
        else ("PIL", "numpy", "scipy")
    )
    has_deps = True
    for mod in required_mods:
        try:
            __import__(mod)
        except Exception:
            has_deps = False
            break
    if has_deps:
        return [sys.executable, pipeline_script, *args_list]
    if not require_genai:
        return [
            "uv",
            "run",
            "--offline",
            "--with",
            "pillow",
            "--with",
            "numpy",
            "--with",
            "scipy",
            "--with",
            "imageio[ffmpeg]",
            "python",
            pipeline_script,
            *args_list,
        ]
    return [
        "uv",
        "run",
        "--offline",
        "--with",
        "google-genai>=2.30.1",
        "--with",
        "pillow",
        "--with",
        "numpy",
        "--with",
        "scipy",
        "--with",
        "imageio[ffmpeg]",
        "python",
        pipeline_script,
        *args_list,
    ]


def resolve_video36_file_path(plant_id: str, filename: str) -> str | None:
    allowlist = cfg("VIDEO36_FILE_ALLOWLIST") or set()
    if not is_safe_path_segment(plant_id) or not is_safe_path_segment(filename):
        return None
    if filename not in allowlist:
        return None
    lab_dir = get_path("TURNTABLE_LAB_DIR")
    runs_dir = get_path("VIDEO36_RUNS_DIR")
    candidates = [
        (lab_dir, os.path.join(lab_dir, f"{plant_id}_video36", filename)),
        (runs_dir, os.path.join(runs_dir, plant_id, filename)),
    ]
    for base_dir, cand in candidates:
        real_base = os.path.realpath(base_dir)
        real_cand = os.path.realpath(cand)
        if real_cand.startswith(real_base + os.sep) and os.path.isfile(real_cand):
            return real_cand
    return None


def serialize_video36_job(job: dict[str, Any]) -> dict[str, Any]:
    out = {
        "job_id": job["job_id"],
        "plant_id": job["plant_id"],
        "stages": job["stages"],
        "mode": job["mode"],
        "key_mode": job["key_mode"],
        "status": job["status"],
        "started_at": job["started_at"],
        "ended_at": job["ended_at"],
        "returncode": job["returncode"],
        "log_tail": list(job["logs"][-80:]),
    }
    if "plant_ids" in job:
        out["plant_ids"] = list(job["plant_ids"])
    if "job_type" in job:
        out["job_type"] = job["job_type"]
    if "backend" in job:
        out["backend"] = job["backend"]
    if "profile" in job:
        out["profile"] = job["profile"]
    if "cmd_summary" in job:
        out["cmd_summary"] = job["cmd_summary"]
    return out


def _infer_asset_domain(pid: str, plant_type: str, atlas_meta: dict[str, Any] | None) -> str:
    meta = atlas_meta or {}
    explicit = str(meta.get("asset_domain") or meta.get("surface_profile") or "").strip().lower()
    if explicit in ("botanical", "prop", "character"):
        return explicit
    pt = str(meta.get("asset_type") or plant_type or "").strip().lower()
    low_pid = pid.lower()
    if low_pid.startswith("prop_") or pt in ("prop", "lantern", "stone", "ceramic", "furniture"):
        return "prop"
    if low_pid.startswith("char_") or pt in ("character", "npc", "avatar", "human"):
        return "character"
    return "botanical"


def collect_video36_list() -> dict[str, Any]:
    from .video36_queue import get_queue_ids

    manifest_data = safe_read_json(get_path("MANIFEST_JSON_PATH")) or {}
    manifest_plants: dict[str, dict[str, Any]] = {}
    for rec in manifest_data.get("plants") or []:
        if not isinstance(rec, dict):
            continue
        pid = rec.get("name") or rec.get("id")
        if pid and rec.get("enabled", True):
            manifest_plants[str(pid)] = rec

    index_data = safe_read_json(get_path("VIDEO36_INDEX_PATH")) or {}
    published_ids = [
        str(sp.get("plant_id"))
        for sp in (index_data.get("species") or [])
        if isinstance(sp, dict) and sp.get("plant_id")
    ]
    published_set = set(published_ids)

    queue_ids = get_queue_ids()
    queue_set = set(queue_ids)

    runs_dir = get_path("VIDEO36_RUNS_DIR")
    lab_dir = get_path("TURNTABLE_LAB_DIR")
    all_ids: set[str] = set(manifest_plants.keys()) | queue_set
    if os.path.isdir(runs_dir):
        for entry in os.listdir(runs_dir):
            if is_safe_path_segment(entry) and os.path.isdir(os.path.join(runs_dir, entry)):
                all_ids.add(entry)
    if os.path.isdir(lab_dir):
        for entry in os.listdir(lab_dir):
            if entry.endswith("_video36") and "_opt" not in entry and os.path.isdir(os.path.join(lab_dir, entry)):
                pid = entry[: -len("_video36")]
                if is_safe_path_segment(pid):
                    all_ids.add(pid)

    jobs = cfg("VIDEO36_JOBS") or {}
    jobs_lock = cfg("VIDEO36_JOBS_LOCK") or threading.Lock()
    with jobs_lock:
        active_by_pid: dict[str, dict[str, Any]] = {}
        latest_by_pid: dict[str, dict[str, Any]] = {}
        for job in jobs.values():
            pids = job.get("plant_ids") or [job.get("plant_id")]
            ser = serialize_video36_job(job)
            for pid in pids:
                if not pid:
                    continue
                pid_s = str(pid)
                if job.get("status") == "running":
                    active_by_pid[pid_s] = ser
                prev = latest_by_pid.get(pid_s)
                if prev is None or job["started_at"] >= prev["started_at"]:
                    latest_by_pid[pid_s] = ser

    mp4_slots_cfg = cfg("VIDEO36_MP4_SLOTS") or {
        "half_a": "half_a_0_180.mp4",
        "half_b": "half_b_180_360.mp4",
        "single_360": "single_360.mp4",
    }
    allowlist = cfg("VIDEO36_FILE_ALLOWLIST") or set()

    items: list[dict[str, Any]] = []
    qa_counts = {"PASS": 0, "WARN": 0, "FAIL": 0, "UNCHECKED": 0}
    surface_counts = {"ready": 0, "missing": 0}
    unbuilt_2d_count = 0

    for pid in sorted(all_ids):
        rec = manifest_plants.get(pid, {})
        ai = rec.get("ai_analysis") if isinstance(rec.get("ai_analysis"), dict) else {}
        prep_meta = safe_read_json(os.path.join(runs_dir, pid, "prep_meta.json"))
        video_summary = safe_read_json(os.path.join(runs_dir, pid, "video_run_summary.json"))
        flow_prompts = safe_read_json(os.path.join(runs_dir, pid, "flow_prompts.json"))
        if flow_prompts is None and prep_meta is not None:
            try:
                import plant_video36_pipeline  # type: ignore

                flow_prompts = plant_video36_pipeline.build_flow_prompts(prep_meta)
            except Exception:
                flow_prompts = None

        run_dir_pid = os.path.join(runs_dir, pid)
        mp4_slots = {
            slot: os.path.isfile(os.path.join(run_dir_pid, fname))
            for slot, fname in mp4_slots_cfg.items()
        }

        atlas_dir = os.path.join(lab_dir, f"{pid}_video36")
        atlas_meta = safe_read_json(os.path.join(atlas_dir, "metadata.json"))
        atlas_webp = os.path.join(atlas_dir, "atlas_36.webp")

        has_atlas = atlas_meta is not None and os.path.isfile(atlas_webp)
        has_prep = prep_meta is not None
        has_video = (
            video_summary is not None
            or (mp4_slots["half_a"] and mp4_slots["half_b"])
            or mp4_slots["single_360"]
        )
        published = bool(has_atlas and atlas_meta.get("published") is not False and pid in published_set)

        if pid in manifest_plants and not (has_atlas or has_prep or has_video):
            unbuilt_2d_count += 1

        qa_gate = atlas_meta.get("qa_gate") if isinstance(atlas_meta, dict) else None
        if not isinstance(qa_gate, dict):
            qa_gate = None
        qa_status = str((qa_gate or {}).get("status") or ("UNCHECKED" if has_atlas else "NONE"))
        qa_reasons = list((qa_gate or {}).get("reasons") or [])
        qa_recommended_key_mode = str((qa_gate or {}).get("recommended_key_mode") or "")
        cell_w = int((atlas_meta or {}).get("cell_w") or 0)
        reverse_spin = bool((atlas_meta or {}).get("reverse_spin") or False)
        key_mode = str((atlas_meta or {}).get("key_mode") or "")
        if has_atlas and qa_status in qa_counts:
            qa_counts[qa_status] += 1

        files_map: dict[str, str] = {}
        for fname in sorted(allowlist):
            if resolve_video36_file_path(pid, fname) is not None:
                files_map[fname] = f"/api/video36/file/{pid}/{fname}"

        surf_atlas_name = str((atlas_meta or {}).get("surface_atlas_file") or "atlas_36_surf.webp").strip()
        if not is_safe_path_segment(surf_atlas_name):
            surf_atlas_name = "atlas_36_surf.webp"
        has_surface_map = bool(
            has_atlas
            and (
                surf_atlas_name in files_map
                or resolve_video36_file_path(pid, surf_atlas_name) is not None
            )
        )
        if has_atlas:
            if has_surface_map:
                surface_counts["ready"] += 1
            else:
                surface_counts["missing"] += 1

        surface_cell_w = (
            int((atlas_meta or {}).get("surface_cell_w") or (max(1, cell_w // 2) if cell_w else 0))
            if has_surface_map
            else 0
        )
        surface_cell_h = (
            int(
                (atlas_meta or {}).get("surface_cell_h")
                or (max(1, int((atlas_meta or {}).get("cell_h") or cell_w) // 2) if cell_w else 0)
            )
            if has_surface_map
            else 0
        )
        plant_type = (
            (atlas_meta or {}).get("plant_type")
            or (atlas_meta or {}).get("asset_type")
            or (prep_meta or {}).get("plant_type")
            or ai.get("plant_type")
            or "shrub"
        )
        asset_domain = _infer_asset_domain(pid, str(plant_type), atlas_meta)
        surface_profile = str(
            (atlas_meta or {}).get("surface_profile")
            or (asset_domain if has_surface_map else "")
        )
        surface_backend = str((atlas_meta or {}).get("surface_backend") or "")
        surface_materials_present = [
            int(x) for x in ((atlas_meta or {}).get("surface_materials_present") or [])
        ]
        surface_slots_present = [
            int(x) for x in ((atlas_meta or {}).get("surface_slots_present") or [])
        ]

        thumb_url = ""
        layers = rec.get("layer_files") or []
        if layers and rec.get("path_prefix"):
            green = next((l for l in layers if l.get("slot") == "green"), layers[0])
            if green and green.get("file"):
                thumb_url = f"/assets/{rec['path_prefix'].lstrip('/')}/{green['file']}"
        if not thumb_url and "ref_000.png" in files_map:
            thumb_url = files_map["ref_000.png"]

        display_name = (
            (atlas_meta or {}).get("display_name")
            or (prep_meta or {}).get("display_name")
            or rec.get("display_name")
            or pid
        )
        label_ascii = (
            (atlas_meta or {}).get("label_ascii")
            or (prep_meta or {}).get("label_ascii")
            or pid
        )

        items.append(
            {
                "plant_id": pid,
                "display_name": display_name,
                "label_ascii": label_ascii,
                "plant_type": plant_type,
                "asset_domain": asset_domain,
                "has_2d_asset": bool(rec),
                "in_queue": pid in queue_set,
                "thumb_url": thumb_url,
                "has_prep": has_prep,
                "has_video": has_video,
                "has_atlas": has_atlas,
                "published": published,
                "qa_status": qa_status,
                "qa_reasons": qa_reasons,
                "qa_recommended_key_mode": qa_recommended_key_mode,
                "cell_w": cell_w,
                "reverse_spin": reverse_spin,
                "key_mode": key_mode,
                "has_surface_map": has_surface_map,
                "surface_atlas_file": surf_atlas_name if has_surface_map else "",
                "surface_cell_w": surface_cell_w,
                "surface_cell_h": surface_cell_h,
                "surface_backend": surface_backend,
                "surface_profile": surface_profile,
                "surface_materials_present": surface_materials_present,
                "surface_slots_present": surface_slots_present,
                "has_surface_preview": "surface_preview_sheet.jpg" in files_map,
                "has_f0_semantic_map": "f0_semantic_map.png" in files_map,
                "prep_meta": prep_meta,
                "video_summary": video_summary,
                "flow_prompts": flow_prompts,
                "mp4_slots": mp4_slots,
                "atlas_meta": atlas_meta,
                "files": files_map,
                "active_job": active_by_pid.get(pid) or latest_by_pid.get(pid),
            }
        )

    items.sort(key=lambda x: (0 if x["has_atlas"] else (1 if x["has_prep"] else 2), x["plant_id"]))
    return {
        "updated_at": index_data.get("updated_at"),
        "published_ids": published_ids,
        "qa_counts": qa_counts,
        "surface_counts": surface_counts,
        "queue_ids": queue_ids,
        "unbuilt_2d_count": unbuilt_2d_count,
        "items": items,
    }


def video36_job_worker(job_id: str, cmd: list[str], cwd: str, studio_mod=None) -> None:
    with use_studio_module(studio_mod):
        jobs = cfg("VIDEO36_JOBS")
        jobs_lock = cfg("VIDEO36_JOBS_LOCK")
        sub = get_subprocess()
        try:
            proc = sub.Popen(
                cmd,
                cwd=cwd,
                stdout=sub.PIPE,
                stderr=sub.STDOUT,
                text=True,
                bufsize=1,
            )
            if proc.stdout is not None:
                for line in proc.stdout:
                    clean_line = line.rstrip("\r\n")
                    with jobs_lock:
                        job = jobs.get(job_id)
                        if job is not None:
                            job["logs"].append(clean_line)
                            if len(job["logs"]) > 400:
                                del job["logs"][:-400]
            rc = proc.wait()
            with jobs_lock:
                job = jobs.get(job_id)
                if job is not None:
                    job["returncode"] = int(rc)
                    job["ended_at"] = time.time()
                    job["status"] = "succeeded" if rc == 0 else "failed"
        except Exception as exc:
            with jobs_lock:
                job = jobs.get(job_id)
                if job is not None:
                    job["logs"].append(f"ERROR: {exc}")
                    job["returncode"] = -1
                    job["ended_at"] = time.time()
                    job["status"] = "failed"


def check_job_conflicts_unlocked(jobs: dict[str, Any], target_pids: list[str]) -> str | None:
    target_set = set(target_pids)
    for existing in jobs.values():
        if existing.get("status") != "running":
            continue
        existing_pids = set(existing.get("plant_ids") or [existing.get("plant_id")])
        overlap = sorted(target_set & existing_pids)
        if overlap:
            return f"Job already running for {overlap[0]}: {existing['job_id']}"
    return None


def start_video36_job(
    plant_id: str,
    stages: str,
    mode: str,
    key_mode: str = "auto",
    force: bool = False,
    mirror_q0_for_270: bool = False,
    draft: bool = False,
) -> dict[str, Any]:
    if not is_safe_path_segment(plant_id):
        raise ValueError("Invalid plant_id")
    if stages not in ("prep", "video", "atlas", "all"):
        raise ValueError("Invalid stages")
    if mode not in ("2half", "4quarter", "single360", "openloop"):
        raise ValueError("Invalid mode")
    if key_mode not in ("auto", "pockets", "strict_pockets", "border_only"):
        raise ValueError("Invalid key_mode")

    jobs = cfg("VIDEO36_JOBS")
    jobs_lock = cfg("VIDEO36_JOBS_LOCK")
    studio_mod = get_studio_module()
    tools_cwd = os.path.join(get_path("PROJECT_ROOT"), "tools")
    if not os.path.isdir(tools_cwd):
        tools_cwd = REAL_TOOLS_DIR

    with jobs_lock:
        conflict = check_job_conflicts_unlocked(jobs, [plant_id])
        if conflict:
            raise RuntimeError(conflict)

        job_id = f"{plant_id}_{int(time.time() * 1000)}"
        args_list = [
            "--plant-id",
            plant_id,
            "--stages",
            stages,
            "--mode",
            mode,
            "--key-mode",
            key_mode,
        ]
        if force:
            args_list.append("--force")
        if draft:
            args_list.append("--draft")
        if mirror_q0_for_270 and mode == "4quarter":
            args_list.append("--mirror-q0-for-270")

        cmd = resolve_video36_python_cmd(args_list)
        job = {
            "job_id": job_id,
            "job_type": "video36",
            "plant_id": plant_id,
            "plant_ids": [plant_id],
            "stages": stages,
            "mode": mode,
            "key_mode": key_mode,
            "status": "running",
            "started_at": time.time(),
            "ended_at": None,
            "returncode": None,
            "logs": [f"$ {' '.join(cmd)}"],
        }
        jobs[job_id] = job

    t = threading.Thread(
        target=video36_job_worker,
        args=(job_id, cmd, tools_cwd, studio_mod),
        daemon=True,
    )
    t.start()
    return serialize_video36_job(job)


def start_video36_reslice_job(
    plant_id: str,
    key_mode: str | None = None,
    reverse_spin: bool | None = None,
    toggle_reverse: bool = False,
    sampling: str = "linear",
    auto_key_mode: bool = False,
    preserve_published: bool = True,
    mode: str | None = None,
) -> dict[str, Any]:
    if not is_safe_path_segment(plant_id):
        raise ValueError("Invalid plant_id")
    if sampling not in ("linear", "arclength"):
        raise ValueError("Invalid sampling")

    lab_dir = get_path("TURNTABLE_LAB_DIR")
    runs_dir = get_path("VIDEO36_RUNS_DIR")
    mp4_slots = cfg("VIDEO36_MP4_SLOTS") or {
        "half_a": "half_a_0_180.mp4",
        "half_b": "half_b_180_360.mp4",
        "single_360": "single_360.mp4",
    }

    atlas_meta = safe_read_json(os.path.join(lab_dir, f"{plant_id}_video36", "metadata.json")) or {}
    allowed_key_modes = ("pockets", "strict_pockets", "border_only")
    if key_mode is None or key_mode == "":
        existing_km = str(atlas_meta.get("key_mode") or "")
        resolved_key_mode = existing_km if existing_km in allowed_key_modes else "pockets"
    else:
        if key_mode not in allowed_key_modes:
            raise ValueError("Invalid key_mode")
        resolved_key_mode = key_mode

    current_reverse = bool(atlas_meta.get("reverse_spin", False))
    if toggle_reverse:
        resolved_reverse = not current_reverse
    elif reverse_spin is not None:
        resolved_reverse = bool(reverse_spin)
    else:
        resolved_reverse = current_reverse

    currently_published = bool(atlas_meta.get("published", False))
    use_draft = (not currently_published) if preserve_published else True

    if mode:
        if mode not in ("2half", "4quarter", "single360", "openloop"):
            raise ValueError("Invalid mode")
        resolved_mode = mode
    else:
        run_dir_pid = os.path.join(runs_dir, plant_id)
        has_single = os.path.isfile(os.path.join(run_dir_pid, mp4_slots["single_360"]))
        has_2half = os.path.isfile(os.path.join(run_dir_pid, mp4_slots["half_a"])) and os.path.isfile(
            os.path.join(run_dir_pid, mp4_slots["half_b"])
        )
        if has_single:
            resolved_mode = "single360"
        elif has_2half:
            resolved_mode = "2half"
        else:
            resolved_mode = "single360"

    jobs = cfg("VIDEO36_JOBS")
    jobs_lock = cfg("VIDEO36_JOBS_LOCK")
    studio_mod = get_studio_module()
    tools_cwd = os.path.join(get_path("PROJECT_ROOT"), "tools")
    if not os.path.isdir(tools_cwd):
        tools_cwd = REAL_TOOLS_DIR

    with jobs_lock:
        conflict = check_job_conflicts_unlocked(jobs, [plant_id])
        if conflict:
            raise RuntimeError(conflict)

        job_id = f"{plant_id}_{int(time.time() * 1000)}"
        args_list = [
            "--plant-id",
            plant_id,
            "--mode",
            resolved_mode,
            "--stages",
            "atlas",
            "--key-mode",
            resolved_key_mode,
            "--sampling",
            sampling,
        ]
        if resolved_reverse:
            args_list.append("--reverse-first-half")
        if auto_key_mode:
            args_list.append("--auto-key-mode")
        if use_draft:
            args_list.append("--draft")

        cmd = resolve_video36_python_cmd(args_list, require_genai=False)
        cmd_summary = " ".join(cmd)
        job = {
            "job_id": job_id,
            "job_type": "reslice",
            "plant_id": plant_id,
            "plant_ids": [plant_id],
            "stages": "atlas",
            "mode": resolved_mode,
            "key_mode": resolved_key_mode,
            "cmd_summary": cmd_summary,
            "status": "running",
            "started_at": time.time(),
            "ended_at": None,
            "returncode": None,
            "logs": [f"$ {cmd_summary}"],
        }
        jobs[job_id] = job

    t = threading.Thread(
        target=video36_job_worker,
        args=(job_id, cmd, tools_cwd, studio_mod),
        daemon=True,
    )
    t.start()
    serialized = serialize_video36_job(job)
    serialized["cmd_summary"] = cmd_summary
    serialized["reverse_spin"] = resolved_reverse
    serialized["sampling"] = sampling
    serialized["draft"] = use_draft
    return serialized


def run_video36_qa_audit(plant_ids: list[str] | None = None) -> dict[str, Any]:
    if plant_ids is not None:
        if not isinstance(plant_ids, list):
            raise ValueError("plant_ids must be a list")
        for pid in plant_ids:
            if not is_safe_path_segment(pid):
                raise ValueError(f"Invalid plant_id: {pid}")
    import video36_qa_gate  # type: ignore

    res = video36_qa_gate.audit_all_video36_assets(
        lab_root=Path(get_path("TURNTABLE_LAB_DIR")),
        runs_root=Path(get_path("VIDEO36_RUNS_DIR")),
        write_metadata=True,
        plant_ids=plant_ids,
    )
    if not isinstance(res, dict):
        res = {}
    return {
        "ok": True,
        "total": int(res.get("total") or 0),
        "counts": dict(res.get("counts") or {}),
        "results": dict(res.get("results") or {}),
    }


def publish_video36_batch(
    plant_ids: list[str] | None = None,
    only_pass_drafts: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    lab_root = Path(get_path("TURNTABLE_LAB_DIR"))
    target_meta_paths: list[tuple[str, Path]] = []

    if plant_ids is not None:
        if not isinstance(plant_ids, list):
            raise ValueError("plant_ids must be a list")
        for pid in plant_ids:
            if not is_safe_path_segment(pid):
                raise ValueError(f"Invalid plant_id: {pid}")
            target_meta_paths.append((str(pid), lab_root / f"{pid}_video36" / "metadata.json"))
    else:
        if lab_root.is_dir():
            for meta_file in sorted(lab_root.glob("*_video36/metadata.json")):
                if "_opt" in meta_file.parent.name:
                    continue
                pid = meta_file.parent.name[: -len("_video36")]
                if is_safe_path_segment(pid):
                    target_meta_paths.append((pid, meta_file))

    published_list: list[str] = []
    skipped_list: list[dict[str, str]] = []

    for pid, meta_path in target_meta_paths:
        if not meta_path.is_file():
            skipped_list.append({"plant_id": pid, "reason": "missing_metadata"})
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("metadata.json is not a JSON object")
        except Exception as exc:
            skipped_list.append({"plant_id": pid, "reason": f"invalid_metadata:{exc}"})
            continue

        if meta.get("published") is True:
            skipped_list.append({"plant_id": pid, "reason": "already_published"})
            continue

        if not force:
            cell_w = int(meta.get("cell_w") or 0)
            if cell_w < 440:
                res_reason = "low_res_220px" if cell_w in (0, 220) else f"low_res_{cell_w}px"
                skipped_list.append({"plant_id": pid, "reason": res_reason})
                continue

            qa_gate = meta.get("qa_gate") if isinstance(meta.get("qa_gate"), dict) else None
            qa_status = str((qa_gate or {}).get("status") or "UNCHECKED")
            if qa_status != "PASS":
                skipped_list.append({"plant_id": pid, "reason": f"qa_not_pass:{qa_status}"})
                continue

        meta["published"] = True
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        published_list.append(pid)

    import plant_video36_pipeline  # type: ignore

    out_path = plant_video36_pipeline.rebuild_video36_index(
        lab_root=lab_root,
        manifest_path=Path(get_path("MANIFEST_JSON_PATH")),
    )
    idx_data = safe_read_json(str(out_path)) or {}
    return {
        "ok": True,
        "status": "success",
        "published": published_list,
        "skipped": skipped_list,
        "published_count": len(published_list),
        "index_species_count": len(idx_data.get("species") or []),
    }


def publish_video36_asset(plant_id: str, published: bool) -> dict[str, Any]:
    if not is_safe_path_segment(plant_id):
        raise ValueError("Invalid plant_id")
    lab_dir = get_path("TURNTABLE_LAB_DIR")
    atlas_dir = os.path.join(lab_dir, f"{plant_id}_video36")
    meta_path = os.path.join(atlas_dir, "metadata.json")
    if not os.path.isfile(meta_path):
        raise FileNotFoundError(f"Missing metadata.json for {plant_id}")
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    qa_gate = meta.get("qa_gate") if isinstance(meta.get("qa_gate"), dict) else None
    qa_status = str((qa_gate or {}).get("status") or "UNCHECKED")
    qa_warnings = []
    cell_w = int(meta.get("cell_w") or 0)
    if cell_w and cell_w < 440:
        qa_warnings.append(f"low_res_{cell_w}px")
    if qa_status == "FAIL":
        qa_warnings.extend(list((qa_gate or {}).get("failures") or (qa_gate or {}).get("reasons") or ["qa_fail"]))
    elif qa_status == "WARN":
        qa_warnings.extend(list((qa_gate or {}).get("warnings") or (qa_gate or {}).get("reasons") or ["qa_warn"]))

    meta["published"] = bool(published)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    import plant_video36_pipeline  # type: ignore

    out_path = plant_video36_pipeline.rebuild_video36_index(
        lab_root=Path(lab_dir),
        manifest_path=Path(get_path("MANIFEST_JSON_PATH")),
    )
    idx_data = safe_read_json(str(out_path)) or {}
    return {
        "status": "success",
        "plant_id": plant_id,
        "published": bool(published),
        "index_species_count": len(idx_data.get("species") or []),
        "qa_status": qa_status,
        "qa_warnings": qa_warnings,
    }


def save_uploaded_video36_mp4(
    plant_id: str,
    slot: str,
    raw_bytes: bytes,
    auto_atlas: bool = False,
    key_mode: str = "auto",
) -> dict[str, Any]:
    mp4_slots_cfg = cfg("VIDEO36_MP4_SLOTS") or {
        "half_a": "half_a_0_180.mp4",
        "half_b": "half_b_180_360.mp4",
        "single_360": "single_360.mp4",
    }
    max_bytes = int(cfg("MAX_VIDEO36_MP4_BYTES") or 120 * 1024 * 1024)

    if not is_safe_path_segment(plant_id):
        raise ValueError("Invalid plant_id")
    if slot not in mp4_slots_cfg:
        raise ValueError(f"Invalid MP4 slot: {slot}")
    if not raw_bytes:
        raise ValueError("Empty upload body")
    if len(raw_bytes) > max_bytes:
        raise ValueError("Uploaded file exceeds 120 MB limit")

    runs_dir = get_path("VIDEO36_RUNS_DIR")
    runs_real = os.path.realpath(runs_dir)
    target_dir = os.path.join(runs_dir, plant_id)
    os.makedirs(target_dir, exist_ok=True)
    real_dir = os.path.realpath(target_dir)
    if real_dir != runs_real and not real_dir.startswith(runs_real + os.sep):
        raise ValueError("Unsafe upload directory")

    filename = mp4_slots_cfg[slot]
    out_path = os.path.join(real_dir, filename)
    with open(out_path, "wb") as f:
        f.write(raw_bytes)

    mp4_slots = {s: os.path.isfile(os.path.join(real_dir, fn)) for s, fn in mp4_slots_cfg.items()}
    if slot == "single_360":
        ready_for_atlas = mp4_slots["single_360"]
        rec_mode = "single360"
    else:
        ready_for_atlas = mp4_slots["half_a"] and mp4_slots["half_b"]
        rec_mode = "2half"

    auto_job = None
    if auto_atlas and ready_for_atlas:
        auto_job = start_video36_job(
            plant_id=plant_id,
            stages="atlas",
            mode=rec_mode,
            key_mode=key_mode,
            force=True,
            draft=True,
        )

    return {
        "status": "success",
        "plant_id": plant_id,
        "slot": slot,
        "filename": filename,
        "bytes": len(raw_bytes),
        "mp4_slots": mp4_slots,
        "ready_for_atlas": ready_for_atlas,
        "recommended_mode": rec_mode,
        "auto_job": auto_job,
    }
