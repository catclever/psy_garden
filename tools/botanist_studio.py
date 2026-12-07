"""Botanist Studio V2 thin entrypoint and backward-compatible test facade."""

from __future__ import annotations

import os
import subprocess
import sys
import threading

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import ai_botanist  # noqa: E402,F401
from studio_services import (  # noqa: E402
    assets_2d,
    bind_studio_module,
    surface_map,
    use_studio_module,
    video36,
    video36_queue,
)
from studio_services.http_server import (  # noqa: E402
    StudioRequestHandler,
    ThreadingStudioServer,
    render_studio_html,
)
from studio_services.runtime import is_safe_path_segment, safe_read_json  # noqa: E402

PORT = int(os.environ.get("PORT", 18087))
PROJECT_ROOT = os.path.dirname(TOOLS_DIR)
CANDIDATES_DIR = os.path.join(PROJECT_ROOT, "tools", "candidates")
TRASH_DIR = os.path.join(PROJECT_ROOT, "tools", "trash")
PLANTS_DIR = os.path.join(PROJECT_ROOT, "src", "assets", "plants")
MANIFEST_JSON_PATH = os.path.join(PLANTS_DIR, "manifest.json")
VIDEO36_RUNS_DIR = os.path.join(CANDIDATES_DIR, "video36_runs")
TURNTABLE_LAB_DIR = os.path.join(PROJECT_ROOT, "src", "assets", "turntable_lab")
VIDEO36_INDEX_PATH = os.path.join(TURNTABLE_LAB_DIR, "video36_index.json")
CONFIRMED_CANDIDATES_FILE = os.path.join(PROJECT_ROOT, "tools", "confirmed_candidates.json")
CONFIRMED_PLANTS_FILE = os.path.join(PROJECT_ROOT, "tools", "confirmed_plants.json")
VIDEO36_QUEUE_FILE = os.path.join(PROJECT_ROOT, "tools", "video36_queue.json")

VIDEO36_JOBS: dict = {}
VIDEO36_JOBS_LOCK = threading.Lock()
VIDEO36_FILE_ALLOWLIST = {
    "ref_000_vs_180_check.jpg",
    "ref_4views_check.jpg",
    "raw_preview_36.jpg",
    "video_36_contact_sheet.jpg",
    "atlas_36.webp",
    "atlas_36_surf.webp",
    "surface_preview_sheet.jpg",
    "f0_semantic_map.png",
    "ref_000.png",
    "ref_090.png",
    "ref_180.png",
    "ref_270.png",
    "flow_prompts.txt",
    "flow_prompts.json",
}
VIDEO36_MP4_SLOTS = {
    "half_a": "half_a_0_180.mp4",
    "half_b": "half_b_180_360.mp4",
    "single_360": "single_360.mp4",
}
MAX_VIDEO36_MP4_BYTES = 120 * 1024 * 1024

_SELF_MODULE = sys.modules[__name__]
bind_studio_module(_SELF_MODULE)
HTML_CONTENT = render_studio_html()


def _bind_fn(fn):
    def _wrapped(*args, **kwargs):
        with use_studio_module(_SELF_MODULE):
            return fn(*args, **kwargs)

    _wrapped.__name__ = fn.__name__
    _wrapped.__doc__ = fn.__doc__
    return _wrapped


refresh_plant_manifest = _bind_fn(assets_2d.refresh_plant_manifest)
_is_safe_path_segment = is_safe_path_segment
_load_asset_variant_entry = _bind_fn(assets_2d._load_asset_variant_entry)
get_confirmed_candidates = _bind_fn(assets_2d.get_confirmed_candidates)
save_confirmed_candidates = _bind_fn(assets_2d.save_confirmed_candidates)
find_source_image_for_asset = _bind_fn(assets_2d.find_source_image_for_asset)
run_build_asset = _bind_fn(assets_2d.run_build_asset)
_safe_read_json = safe_read_json
_resolve_video36_python_cmd = _bind_fn(video36.resolve_video36_python_cmd)
_resolve_video36_file_path = _bind_fn(video36.resolve_video36_file_path)
_serialize_video36_job = video36.serialize_video36_job
_collect_video36_list = _bind_fn(video36.collect_video36_list)
_video36_job_worker = video36.video36_job_worker
_start_video36_job = _bind_fn(video36.start_video36_job)
_start_video36_reslice_job = _bind_fn(video36.start_video36_reslice_job)
_run_video36_qa_audit = _bind_fn(video36.run_video36_qa_audit)
_publish_video36_batch = _bind_fn(video36.publish_video36_batch)
_publish_video36_asset = _bind_fn(video36.publish_video36_asset)
_save_uploaded_video36_mp4 = _bind_fn(video36.save_uploaded_video36_mp4)
get_surface_profiles_payload = _bind_fn(surface_map.get_surface_profiles_payload)
start_surface_map_job = _bind_fn(surface_map.start_surface_map_job)
get_video36_queue_payload = _bind_fn(video36_queue.get_queue_payload)


class RequestHandler(StudioRequestHandler):
    _studio_module = _SELF_MODULE


def main() -> None:
    with ThreadingStudioServer(("", PORT), RequestHandler) as httpd:
        print(f"\n🌱 Botanist Studio V2 (造物审查终端) 已启动！")
        print(f"🌐 请在浏览器中打开: http://localhost:{PORT}")
        print("⚠️ 按 Ctrl+C 停止服务\n")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print(f"\n🛑 正在安全释放 {PORT} 端口...")
            httpd.server_close()
            print("✅ 服务已完全停止。")


if __name__ == "__main__":
    main()
