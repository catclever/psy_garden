"""HTTP server, route dispatch, and HTML assembly for Botanist Studio V2."""

from __future__ import annotations

import http.server
import json
import os
import socketserver
import sys
import traceback
import urllib.parse
from typing import Any

from . import assets_2d, surface_map, video36, video36_queue
from .runtime import (
    REAL_TOOLS_DIR,
    cfg,
    get_path,
    is_safe_path_segment,
    use_studio_module,
)

STUDIO_UI_DIR = os.path.join(REAL_TOOLS_DIR, "studio_ui")
STUDIO_UI_ALLOWLIST = ("index.html", "studio.css", "surface_webgl.js", "app.js")


def render_studio_html() -> str:
    """Assemble the standalone Studio HTML document from `tools/studio_ui/`."""
    index_path = os.path.join(STUDIO_UI_DIR, "index.html")
    css_path = os.path.join(STUDIO_UI_DIR, "studio.css")
    webgl_path = os.path.join(STUDIO_UI_DIR, "surface_webgl.js")
    app_path = os.path.join(STUDIO_UI_DIR, "app.js")

    with open(index_path, "r", encoding="utf-8") as f:
        html = f.read()
    with open(css_path, "r", encoding="utf-8") as f:
        css = f.read()
    with open(webgl_path, "r", encoding="utf-8") as f:
        webgl_js = f.read()
    with open(app_path, "r", encoding="utf-8") as f:
        app_js = f.read()

    html = html.replace("<!-- STUDIO_CSS -->", f"<style>\n{css}\n</style>")
    html = html.replace("<!-- STUDIO_SURFACE_WEBGL_JS -->", f"<script>\n{webgl_js}\n</script>")
    html = html.replace("<!-- STUDIO_APP_JS -->", f"<script>\n{app_js}\n</script>")
    return html


class StudioRequestHandler(http.server.BaseHTTPRequestHandler):
    _studio_module = None

    def _resolve_studio_module(self):
        if self._studio_module is not None:
            return self._studio_module
        return sys.modules.get(self.__class__.__module__)

    def log_message(self, format, *args):
        return

    def _send_json(self, status_code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self, default_empty: bool = False) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", 0))
        post_data = self.rfile.read(content_length) if content_length > 0 else (b"{}" if default_empty else b"")
        raw_txt = post_data.decode("utf-8").strip()
        if not raw_txt and default_empty:
            return {}
        data = json.loads(raw_txt)
        if not isinstance(data, dict):
            raise ValueError("Invalid JSON object")
        return data

    def _serve_file(self, file_path: str) -> None:
        try:
            file_path = urllib.parse.unquote(file_path)
        except Exception:
            pass

        if os.path.exists(file_path) and os.path.isfile(file_path):
            self.send_response(200)
            low = file_path.lower()
            if low.endswith(".png"):
                self.send_header("Content-type", "image/png")
            elif low.endswith((".jpg", ".jpeg")):
                self.send_header("Content-type", "image/jpeg")
            elif low.endswith(".webp"):
                self.send_header("Content-type", "image/webp")
            elif low.endswith(".mp4"):
                self.send_header("Content-type", "video/mp4")
            elif low.endswith(".json"):
                self.send_header("Content-type", "application/json; charset=utf-8")
            elif low.endswith(".txt"):
                self.send_header("Content-type", "text/plain; charset=utf-8")
            elif low.endswith(".css"):
                self.send_header("Content-type", "text/css; charset=utf-8")
            elif low.endswith(".js"):
                self.send_header("Content-type", "application/javascript; charset=utf-8")
            elif low.endswith(".html"):
                self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()
            with open(file_path, "rb") as f:
                try:
                    self.wfile.write(f.read())
                except (BrokenPipeError, ConnectionResetError):
                    pass
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self) -> None:
        with use_studio_module(self._resolve_studio_module()):
            self._handle_get()

    def _handle_get(self) -> None:
        parsed_path = urllib.parse.urlparse(self.path).path
        unquoted_path = urllib.parse.unquote(parsed_path)

        if parsed_path == "/":
            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(render_studio_html().encode("utf-8"))

        elif unquoted_path.startswith("/studio_ui/"):
            fname = unquoted_path[len("/studio_ui/") :]
            if not is_safe_path_segment(fname) or fname not in STUDIO_UI_ALLOWLIST:
                self._send_json(404, {"status": "error", "error": "Not found"})
                return
            self._serve_file(os.path.join(STUDIO_UI_DIR, fname))

        elif parsed_path == "/api/candidates":
            self._send_json(200, assets_2d.list_candidates())

        elif parsed_path == "/api/trash":
            self._send_json(200, assets_2d.list_trash())

        elif parsed_path in ("/api/confirmed_candidates", "/api/confirmed_plants"):
            self._send_json(200, assets_2d.get_confirmed_candidates())

        elif parsed_path == "/api/video36/list":
            self._send_json(200, video36.collect_video36_list())

        elif parsed_path == "/api/video36/surface/profiles":
            try:
                self._send_json(200, surface_map.get_surface_profiles_payload())
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})

        elif parsed_path == "/api/video36/queue":
            try:
                self._send_json(200, video36_queue.get_queue_payload())
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})

        elif parsed_path == "/api/video36/jobs":
            jobs = cfg("VIDEO36_JOBS") or {}
            jobs_lock = cfg("VIDEO36_JOBS_LOCK")
            with jobs_lock:
                serialized_list = [video36.serialize_video36_job(j) for j in jobs.values()]
            serialized_list.sort(key=lambda j: j["started_at"], reverse=True)
            self._send_json(200, {"jobs": serialized_list})

        elif parsed_path.startswith("/api/video36/jobs/"):
            job_id = unquoted_path[len("/api/video36/jobs/") :]
            if not is_safe_path_segment(job_id):
                self._send_json(400, {"status": "error", "error": "Invalid job_id"})
                return
            jobs = cfg("VIDEO36_JOBS") or {}
            jobs_lock = cfg("VIDEO36_JOBS_LOCK")
            with jobs_lock:
                job = jobs.get(job_id)
                serialized = video36.serialize_video36_job(job) if job is not None else None
            if serialized is None:
                self._send_json(404, {"status": "error", "error": "Job not found"})
            else:
                self._send_json(200, serialized)

        elif unquoted_path.startswith("/api/video36/file/"):
            rel = unquoted_path[len("/api/video36/file/") :]
            parts = rel.split("/")
            allowlist = cfg("VIDEO36_FILE_ALLOWLIST") or set()
            if (
                len(parts) != 2
                or not is_safe_path_segment(parts[0])
                or not is_safe_path_segment(parts[1])
                or parts[1] not in allowlist
            ):
                self._send_json(400, {"status": "error", "error": "Invalid video36 file path"})
                return
            file_path = video36.resolve_video36_file_path(parts[0], parts[1])
            if file_path is None:
                self._send_json(404, {"status": "error", "error": "File not found"})
                return
            self._serve_file(file_path)

        elif parsed_path == "/api/assets":
            self._send_json(200, assets_2d.list_assets())

        elif parsed_path.startswith("/tools/candidates/"):
            filename = urllib.parse.unquote(parsed_path.split("/")[-1])
            self._serve_file(os.path.join(get_path("CANDIDATES_DIR"), filename))

        elif parsed_path.startswith("/tools/trash/"):
            filename = urllib.parse.unquote(parsed_path.split("/")[-1])
            self._serve_file(os.path.join(get_path("TRASH_DIR"), filename))

        elif parsed_path.startswith("/assets/"):
            file_path = os.path.join(get_path("PROJECT_ROOT"), "src", parsed_path.lstrip("/"))
            self._serve_file(file_path)

        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:
        with use_studio_module(self._resolve_studio_module()):
            self._handle_post()

    def _handle_post(self) -> None:
        parsed_path = urllib.parse.urlparse(self.path).path

        if parsed_path == "/api/video36/run":
            try:
                data = self._read_json_body()
                job = video36.start_video36_job(
                    plant_id=str(data.get("plant_id", "")),
                    stages=str(data.get("stages", "all")),
                    mode=str(data.get("mode", "2half")),
                    key_mode=str(data.get("key_mode", "auto")),
                    force=bool(data.get("force", False)),
                    mirror_q0_for_270=bool(data.get("mirror_q0_for_270", False)),
                )
                self._send_json(202, {"status": "accepted", **job})
            except ValueError as ve:
                self._send_json(400, {"status": "error", "error": str(ve)})
            except RuntimeError as re_err:
                self._send_json(409, {"status": "error", "error": str(re_err)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/surface/run":
            try:
                data = self._read_json_body()
                res = surface_map.start_surface_map_job(
                    plant_ids=data.get("plant_ids"),
                    plant_id=data.get("plant_id"),
                    backend=str(data.get("backend") or "gemini_flow"),
                    profile=str(data.get("profile") or "botanical"),
                    force_refresh=bool(data.get("force_refresh", False)),
                )
                self._send_json(202, res)
            except ValueError as ve:
                self._send_json(400, {"ok": False, "status": "error", "error": str(ve)})
            except RuntimeError as re_err:
                self._send_json(409, {"ok": False, "status": "error", "error": str(re_err)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/queue":
            try:
                data = self._read_json_body()
                action = str(data.get("action") or "add").strip().lower()
                raw_pids = data.get("plant_ids")
                if raw_pids is None and data.get("plant_id") is not None:
                    raw_pids = [str(data.get("plant_id"))]
                if action == "add":
                    res = video36_queue.add_to_queue(
                        raw_pids or [],
                        source=str(data.get("source") or "manual"),
                        note=str(data.get("note") or ""),
                    )
                elif action == "remove":
                    res = video36_queue.remove_from_queue(raw_pids or [])
                else:
                    raise ValueError(f"Invalid queue action: {action!r}")
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"ok": False, "status": "error", "error": str(ve)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/queue/prep_batch":
            try:
                data = self._read_json_body(default_empty=True)
                raw_pids = data.get("plant_ids")
                res = video36_queue.prep_batch_queue(
                    plant_ids=[str(x) for x in raw_pids] if raw_pids is not None else None,
                    mode=str(data.get("mode") or "2half"),
                    key_mode=str(data.get("key_mode") or "auto"),
                )
                code = 202 if res.get("started_count", 0) > 0 else 200
                self._send_json(code, res)
            except ValueError as ve:
                self._send_json(400, {"ok": False, "status": "error", "error": str(ve)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/qa_audit":
            try:
                data = self._read_json_body(default_empty=True)
                plant_ids = None
                if data.get("plant_id") is not None:
                    pid = str(data.get("plant_id", ""))
                    if not is_safe_path_segment(pid):
                        raise ValueError("Invalid plant_id")
                    plant_ids = [pid]
                elif data.get("plant_ids") is not None:
                    if not isinstance(data.get("plant_ids"), list):
                        raise ValueError("plant_ids must be a list")
                    plant_ids = [str(x) for x in data.get("plant_ids")]
                self._send_json(200, video36.run_video36_qa_audit(plant_ids=plant_ids))
            except ValueError as ve:
                self._send_json(400, {"ok": False, "status": "error", "error": str(ve)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/reslice":
            try:
                data = self._read_json_body(default_empty=True)
                job = video36.start_video36_reslice_job(
                    plant_id=str(data.get("plant_id", "")),
                    key_mode=data.get("key_mode"),
                    reverse_spin=data.get("reverse_spin") if "reverse_spin" in data else None,
                    toggle_reverse=bool(data.get("toggle_reverse", False)),
                    sampling=str(data.get("sampling") or "linear"),
                    auto_key_mode=bool(data.get("auto_key_mode", False)),
                    preserve_published=bool(data.get("preserve_published", True)),
                    mode=str(data.get("mode")) if data.get("mode") else None,
                )
                self._send_json(202, {"ok": True, "status": "accepted", **job})
            except ValueError as ve:
                self._send_json(400, {"ok": False, "status": "error", "error": str(ve)})
            except RuntimeError as re_err:
                self._send_json(409, {"ok": False, "status": "error", "error": str(re_err)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/publish_batch":
            try:
                data = self._read_json_body(default_empty=True)
                raw_pids = data.get("plant_ids")
                if raw_pids is not None and not isinstance(raw_pids, list):
                    raise ValueError("plant_ids must be a list")
                res = video36.publish_video36_batch(
                    plant_ids=[str(x) for x in raw_pids] if raw_pids is not None else None,
                    only_pass_drafts=bool(data.get("only_pass_drafts", True)),
                    force=bool(data.get("force", False)),
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"ok": False, "status": "error", "error": str(ve)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"ok": False, "status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/publish":
            try:
                data = self._read_json_body()
                if "published" not in data:
                    raise ValueError("Invalid publish payload")
                res = video36.publish_video36_asset(
                    plant_id=str(data.get("plant_id", "")),
                    published=bool(data.get("published")),
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"status": "error", "error": str(ve)})
            except FileNotFoundError as fnf:
                self._send_json(404, {"status": "error", "error": str(fnf)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/video36/upload_mp4":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            content_length = int(self.headers.get("Content-Length", 0))
            max_bytes = int(cfg("MAX_VIDEO36_MP4_BYTES") or 120 * 1024 * 1024)
            if content_length <= 0:
                self._send_json(400, {"status": "error", "error": "Empty upload body"})
                return
            if content_length > max_bytes:
                self._send_json(413, {"status": "error", "error": "File exceeds 120 MB limit"})
                return
            raw_bytes = self.rfile.read(content_length)
            try:
                res = video36.save_uploaded_video36_mp4(
                    plant_id=str((qs.get("plant_id") or [""])[0]),
                    slot=str((qs.get("slot") or [""])[0]),
                    raw_bytes=raw_bytes,
                    auto_atlas=str((qs.get("auto_atlas") or ["0"])[0]).lower() in ("1", "true", "yes"),
                    key_mode=str((qs.get("key_mode") or ["auto"])[0]),
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"status": "error", "error": str(ve)})
            except RuntimeError as re_err:
                self._send_json(409, {"status": "error", "error": str(re_err)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/delete_candidate":
            try:
                data = self._read_json_body()
                self._send_json(200, assets_2d.delete_candidate(str(data.get("filename") or "")))
            except Exception as exc:
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/restore_trash":
            try:
                data = self._read_json_body()
                self._send_json(200, assets_2d.restore_trash(str(data.get("filename") or "")))
            except Exception as exc:
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/purge_trash":
            try:
                data = self._read_json_body()
                self._send_json(
                    200,
                    assets_2d.purge_trash(
                        filename=data.get("filename"),
                        purge_all=bool(data.get("all", False)),
                    ),
                )
            except Exception as exc:
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path in ("/api/toggle_confirm_candidate", "/api/toggle_confirm_plant"):
            try:
                data = self._read_json_body()
                filename = str(data.get("filename") or data.get("key") or "")
                self._send_json(200, assets_2d.toggle_confirm_candidate(filename))
            except Exception as exc:
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/set_assets_enabled":
            try:
                data = self._read_json_body()
                self._send_json(200, assets_2d.set_assets_enabled(data))
            except ValueError as ve:
                self._send_json(400, {"status": "error", "error": str(ve)})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/remove_asset":
            try:
                data = self._read_json_body()
                self._send_json(
                    200,
                    assets_2d.remove_asset(
                        str(data.get("plant_name") or ""),
                        str(data.get("variant_id") or ""),
                    ),
                )
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/reslice_asset":
            try:
                data = self._read_json_body()
                self._send_json(
                    200,
                    assets_2d.reslice_asset(
                        str(data.get("plant_name") or ""),
                        str(data.get("variant_id") or ""),
                    ),
                )
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/reslice_batch":
            try:
                data = self._read_json_body()
                self._send_json(200, assets_2d.reslice_batch(list(data.get("items") or [])))
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        if parsed_path == "/api/process":
            try:
                data = self._read_json_body()
                res = assets_2d.process_candidate(
                    plant_name=str(data.get("name") or ""),
                    display_name=str(data.get("display_name") or "").strip(),
                    filename=str(data.get("filename") or ""),
                    queue_video36=bool(data.get("queue_video36", False)),
                    auto_prep_video36=bool(data.get("auto_prep_video36", False)),
                )
                self._send_json(200, res)
            except Exception as exc:
                traceback.print_exc()
                self._send_json(500, {"status": "error", "error": str(exc)})
            return

        self._send_json(404, {"status": "error", "error": "Not found"})


class ThreadingStudioServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
