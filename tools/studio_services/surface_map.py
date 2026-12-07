"""Surface Map profiles, Material LUT spec, Mood presets, and slicing job runner."""

from __future__ import annotations

import copy
import os
import sys
import threading
import time
from typing import Any

from .runtime import (
    REAL_TOOLS_DIR,
    cfg,
    get_path,
    get_studio_module,
    is_safe_path_segment,
)
from .video36 import check_job_conflicts_unlocked, video36_job_worker


def get_surface_profiles_payload() -> dict[str, Any]:
    """Return SurfaceProfile registry, LUT spec, preview palettes, and Mood presets."""
    import surface_material_pipeline as smp  # type: ignore

    lut_arr = smp.build_material_lut_array()
    return {
        "ok": True,
        "profiles": smp.list_surface_profiles(),
        "material_id": dict(smp.MATERIAL_ID),
        "material_names": {str(k): v for k, v in smp.MATERIAL_NAME_BY_ID.items()},
        "material_preview_rgb": {str(k): list(v) for k, v in smp.MATERIAL_PREVIEW_RGB.items()},
        "color_slot": dict(smp.COLOR_SLOT),
        "slot_names": {str(k): v for k, v in smp.COLOR_SLOT_NAME_BY_ID.items()},
        "slot_preview_rgb": {str(k): list(v) for k, v in smp.SLOT_PREVIEW_RGB.items()},
        "material_lut_spec": {str(k): dict(v) for k, v in smp.MATERIAL_LUT_SPEC.items()},
        "material_lut": {
            "width": 256,
            "height": 2,
            "row0": lut_arr[0].tolist(),
            "row1": lut_arr[1].tolist(),
        },
        "mood_presets": copy.deepcopy(smp.SURFACE_MOOD_PRESETS),
    }


def start_surface_map_job(
    plant_ids: list[str] | None = None,
    *,
    plant_id: str | None = None,
    backend: str = "gemini_flow",
    profile: str = "botanical",
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Validate inputs and asynchronously launch `tools/surface_material_pipeline.py`."""
    import surface_material_pipeline as smp  # type: ignore

    raw_ids: list[str] = []
    if plant_ids is not None:
        if not isinstance(plant_ids, list) or not plant_ids:
            raise ValueError("plant_ids must be a non-empty list")
        raw_ids = [str(x or "").strip() for x in plant_ids]
    elif plant_id is not None and str(plant_id).strip():
        raw_ids = [str(plant_id).strip()]
    else:
        raise ValueError("Missing plant_id or plant_ids")

    dedup_ids: list[str] = []
    for pid in raw_ids:
        if not is_safe_path_segment(pid):
            raise ValueError(f"Invalid plant_id: {pid!r}")
        if pid not in dedup_ids:
            dedup_ids.append(pid)

    backend_clean = str(backend or "gemini_flow").strip()
    if backend_clean not in ("gemini_flow", "heuristic"):
        raise ValueError(f"Invalid backend: {backend!r}")

    profile_clean = str(profile or "botanical").strip()
    smp.get_surface_profile(profile_clean)

    lab_dir = get_path("TURNTABLE_LAB_DIR")
    for pid in dedup_ids:
        atlas_path = os.path.join(lab_dir, f"{pid}_video36", "atlas_36.webp")
        if not os.path.isfile(atlas_path):
            raise ValueError(f"Missing atlas_36.webp for {pid}")

    project_root = get_path("PROJECT_ROOT")
    pipeline_script = os.path.join(project_root, "tools", "surface_material_pipeline.py")
    if not os.path.isfile(pipeline_script):
        pipeline_script = os.path.join(REAL_TOOLS_DIR, "surface_material_pipeline.py")

    cmd = [
        sys.executable,
        pipeline_script,
        "--plants",
        *dedup_ids,
        "--lab-root",
        lab_dir,
        "--manifest-path",
        get_path("MANIFEST_JSON_PATH"),
        "--backend",
        backend_clean,
        "--profile",
        profile_clean,
    ]
    if force_refresh:
        cmd.append("--force-refresh")
    cmd_summary = " ".join(cmd)

    jobs = cfg("VIDEO36_JOBS")
    jobs_lock = cfg("VIDEO36_JOBS_LOCK")
    studio_mod = get_studio_module()
    tools_cwd = os.path.join(project_root, "tools")
    if not os.path.isdir(tools_cwd):
        tools_cwd = REAL_TOOLS_DIR

    with jobs_lock:
        conflict = check_job_conflicts_unlocked(jobs, dedup_ids)
        if conflict:
            raise RuntimeError(conflict)

        prefix = dedup_ids[0] if len(dedup_ids) == 1 else f"surface_batch_{len(dedup_ids)}"
        job_id = f"{prefix}_surf_{int(time.time() * 1000)}"
        job = {
            "job_id": job_id,
            "job_type": "surface_map",
            "plant_id": dedup_ids[0],
            "plant_ids": list(dedup_ids),
            "stages": f"surface:{backend_clean}:{profile_clean}",
            "mode": backend_clean,
            "key_mode": profile_clean,
            "backend": backend_clean,
            "profile": profile_clean,
            "force_refresh": bool(force_refresh),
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

    return {
        "ok": True,
        "job_id": job_id,
        "status": "running",
        "plant_ids": dedup_ids,
        "backend": backend_clean,
        "profile": profile_clean,
        "cmd_summary": cmd_summary,
    }
