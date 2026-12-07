"""Persistent 36F production queue management (`tools/video36_queue.json`)."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from typing import Any

from .runtime import cfg, get_path, is_safe_path_segment, safe_read_json

_QUEUE_LOCK = threading.Lock()


def _atomic_write_json(path: str, payload: dict[str, Any]) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".v36_queue_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _load_queue_doc_unlocked() -> dict[str, Any]:
    qpath = get_path("VIDEO36_QUEUE_FILE")
    data = safe_read_json(qpath)
    if not isinstance(data, dict):
        return {"version": 1, "updated_at": 0, "items": []}
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        raw_items = []
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw_items:
        if isinstance(entry, str):
            pid = entry.strip()
            rec = {"plant_id": pid, "added_at": int(time.time()), "source": "manual", "note": ""}
        elif isinstance(entry, dict):
            pid = str(entry.get("plant_id") or "").strip()
            rec = {
                "plant_id": pid,
                "added_at": int(entry.get("added_at") or time.time()),
                "source": str(entry.get("source") or "manual"),
                "note": str(entry.get("note") or ""),
            }
        else:
            continue
        if not is_safe_path_segment(pid) or pid in seen:
            continue
        seen.add(pid)
        cleaned.append(rec)
    return {
        "version": int(data.get("version") or 1),
        "updated_at": int(data.get("updated_at") or 0),
        "items": cleaned,
    }


def get_queue_ids() -> list[str]:
    """Return ordered list of `plant_id`s currently in the 36F production queue."""
    with _QUEUE_LOCK:
        doc = _load_queue_doc_unlocked()
        return [item["plant_id"] for item in doc["items"]]


def _resolve_queue_stage(pid: str) -> tuple[str, bool, bool, bool]:
    lab_dir = get_path("TURNTABLE_LAB_DIR")
    runs_dir = get_path("VIDEO36_RUNS_DIR")
    mp4_slots = cfg("VIDEO36_MP4_SLOTS") or {
        "half_a": "half_a_0_180.mp4",
        "half_b": "half_b_180_360.mp4",
        "single_360": "single_360.mp4",
    }
    atlas_dir = os.path.join(lab_dir, f"{pid}_video36")
    has_atlas = os.path.isfile(os.path.join(atlas_dir, "metadata.json")) and os.path.isfile(
        os.path.join(atlas_dir, "atlas_36.webp")
    )
    run_dir_pid = os.path.join(runs_dir, pid)
    has_prep = os.path.isfile(os.path.join(run_dir_pid, "prep_meta.json"))
    has_video = (
        os.path.isfile(os.path.join(run_dir_pid, "video_run_summary.json"))
        or (
            os.path.isfile(os.path.join(run_dir_pid, mp4_slots["half_a"]))
            and os.path.isfile(os.path.join(run_dir_pid, mp4_slots["half_b"]))
        )
        or os.path.isfile(os.path.join(run_dir_pid, mp4_slots["single_360"]))
    )
    if has_atlas:
        stage = "atlas_ready"
    elif has_video:
        stage = "video_ready"
    elif has_prep:
        stage = "prep_ready"
    else:
        stage = "queued_only"
    return stage, has_prep, has_video, has_atlas


def get_queue_payload() -> dict[str, Any]:
    """Return enriched 36F queue items and unbuilt 2D asset candidates."""
    with _QUEUE_LOCK:
        doc = _load_queue_doc_unlocked()

    manifest_data = safe_read_json(get_path("MANIFEST_JSON_PATH")) or {}
    manifest_plants: dict[str, dict[str, Any]] = {}
    for rec in manifest_data.get("plants") or []:
        if not isinstance(rec, dict):
            continue
        pid = rec.get("name") or rec.get("id")
        if pid and rec.get("enabled", True):
            manifest_plants[str(pid)] = rec

    jobs = cfg("VIDEO36_JOBS") or {}
    jobs_lock = cfg("VIDEO36_JOBS_LOCK")
    running_by_pid: dict[str, str] = {}
    if jobs_lock is not None:
        with jobs_lock:
            for job in jobs.values():
                if job.get("status") == "running":
                    for p in job.get("plant_ids") or [job.get("plant_id")]:
                        if p:
                            running_by_pid[str(p)] = str(job.get("job_id") or "")

    enriched_items: list[dict[str, Any]] = []
    queue_set: set[str] = set()
    for entry in doc["items"]:
        pid = entry["plant_id"]
        queue_set.add(pid)
        rec = manifest_plants.get(pid, {})
        ai = rec.get("ai_analysis") if isinstance(rec.get("ai_analysis"), dict) else {}
        prep_meta = safe_read_json(os.path.join(get_path("VIDEO36_RUNS_DIR"), pid, "prep_meta.json")) or {}
        atlas_meta = safe_read_json(
            os.path.join(get_path("TURNTABLE_LAB_DIR"), f"{pid}_video36", "metadata.json")
        ) or {}
        stage, has_prep, has_video, has_atlas = _resolve_queue_stage(pid)
        thumb_url = ""
        layers = rec.get("layer_files") or []
        if layers and rec.get("path_prefix"):
            green = next((l for l in layers if l.get("slot") == "green"), layers[0])
            if green and green.get("file"):
                thumb_url = f"/assets/{rec['path_prefix'].lstrip('/')}/{green['file']}"
        enriched_items.append(
            {
                "plant_id": pid,
                "display_name": atlas_meta.get("display_name")
                or prep_meta.get("display_name")
                or rec.get("display_name")
                or pid,
                "plant_type": atlas_meta.get("plant_type")
                or prep_meta.get("plant_type")
                or ai.get("plant_type")
                or "shrub",
                "thumb_url": thumb_url,
                "added_at": entry["added_at"],
                "source": entry["source"],
                "note": entry["note"],
                "stage": stage,
                "has_prep": has_prep,
                "has_video": has_video,
                "has_atlas": has_atlas,
                "running_job_id": running_by_pid.get(pid),
            }
        )

    unbuilt_2d: list[dict[str, Any]] = []
    for pid in sorted(manifest_plants.keys()):
        stage, has_prep, has_video, has_atlas = _resolve_queue_stage(pid)
        if has_atlas or has_prep or has_video:
            continue
        rec = manifest_plants[pid]
        ai = rec.get("ai_analysis") if isinstance(rec.get("ai_analysis"), dict) else {}
        thumb_url = ""
        layers = rec.get("layer_files") or []
        if layers and rec.get("path_prefix"):
            green = next((l for l in layers if l.get("slot") == "green"), layers[0])
            if green and green.get("file"):
                thumb_url = f"/assets/{rec['path_prefix'].lstrip('/')}/{green['file']}"
        unbuilt_2d.append(
            {
                "plant_id": pid,
                "display_name": rec.get("display_name") or pid,
                "plant_type": ai.get("plant_type") or "shrub",
                "thumb_url": thumb_url,
                "in_queue": pid in queue_set,
                "stage": stage,
            }
        )

    return {
        "ok": True,
        "updated_at": doc["updated_at"],
        "queue_ids": [item["plant_id"] for item in enriched_items],
        "items": enriched_items,
        "unbuilt_2d": unbuilt_2d,
        "unbuilt_2d_count": len(unbuilt_2d),
    }


def add_to_queue(plant_ids: list[str], source: str = "manual", note: str = "") -> dict[str, Any]:
    """Add validated `plant_ids` to the persistent 36F production queue."""
    if not isinstance(plant_ids, list) or not plant_ids:
        raise ValueError("plant_ids must be a non-empty list")
    cleaned_ids: list[str] = []
    for raw_pid in plant_ids:
        pid = str(raw_pid or "").strip()
        if not is_safe_path_segment(pid):
            raise ValueError(f"Invalid plant_id: {raw_pid!r}")
        if pid not in cleaned_ids:
            cleaned_ids.append(pid)

    with _QUEUE_LOCK:
        doc = _load_queue_doc_unlocked()
        existing = {item["plant_id"] for item in doc["items"]}
        now = int(time.time())
        added: list[str] = []
        for pid in cleaned_ids:
            if pid not in existing:
                doc["items"].append(
                    {
                        "plant_id": pid,
                        "added_at": now,
                        "source": str(source or "manual"),
                        "note": str(note or ""),
                    }
                )
                existing.add(pid)
                added.append(pid)
        doc["updated_at"] = now
        _atomic_write_json(get_path("VIDEO36_QUEUE_FILE"), doc)

    payload = get_queue_payload()
    payload["added"] = added
    return payload


def remove_from_queue(plant_ids: list[str]) -> dict[str, Any]:
    """Remove validated `plant_ids` from the persistent 36F production queue."""
    if not isinstance(plant_ids, list) or not plant_ids:
        raise ValueError("plant_ids must be a non-empty list")
    remove_set: set[str] = set()
    for raw_pid in plant_ids:
        pid = str(raw_pid or "").strip()
        if not is_safe_path_segment(pid):
            raise ValueError(f"Invalid plant_id: {raw_pid!r}")
        remove_set.add(pid)

    with _QUEUE_LOCK:
        doc = _load_queue_doc_unlocked()
        before = [item["plant_id"] for item in doc["items"]]
        doc["items"] = [item for item in doc["items"] if item["plant_id"] not in remove_set]
        removed = [pid for pid in before if pid in remove_set]
        doc["updated_at"] = int(time.time())
        _atomic_write_json(get_path("VIDEO36_QUEUE_FILE"), doc)

    payload = get_queue_payload()
    payload["removed"] = removed
    return payload


def prep_batch_queue(
    plant_ids: list[str] | None = None,
    mode: str = "2half",
    key_mode: str = "auto",
) -> dict[str, Any]:
    """Trigger `prep` stage jobs for queued species that do not yet have `prep_meta.json`."""
    from .video36 import start_video36_job

    if mode not in ("2half", "4quarter", "single360", "openloop"):
        raise ValueError("Invalid mode")
    if key_mode not in ("auto", "pockets", "strict_pockets", "border_only"):
        raise ValueError("Invalid key_mode")

    if plant_ids is not None:
        if not isinstance(plant_ids, list):
            raise ValueError("plant_ids must be a list")
        target_ids: list[str] = []
        for raw_pid in plant_ids:
            pid = str(raw_pid or "").strip()
            if not is_safe_path_segment(pid):
                raise ValueError(f"Invalid plant_id: {raw_pid!r}")
            if pid not in target_ids:
                target_ids.append(pid)
    else:
        target_ids = get_queue_ids()

    started: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for pid in target_ids:
        stage, has_prep, _has_video, has_atlas = _resolve_queue_stage(pid)
        if has_prep or has_atlas:
            skipped.append({"plant_id": pid, "reason": f"already_{stage}"})
            continue
        try:
            job = start_video36_job(
                plant_id=pid,
                stages="prep",
                mode=mode,
                key_mode=key_mode,
                force=False,
            )
            started.append(job)
        except RuntimeError as exc:
            skipped.append({"plant_id": pid, "reason": f"conflict:{exc}"})

    return {
        "ok": True,
        "status": "accepted" if started else "noop",
        "started": started,
        "job_ids": [j["job_id"] for j in started],
        "started_count": len(started),
        "skipped": skipped,
    }
