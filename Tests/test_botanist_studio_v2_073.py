import importlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import botanist_studio  # noqa: E402


class _FakeStdout:
    def __init__(self, lines):
        self._iter = iter(lines)

    def __iter__(self):
        return self._iter


class _FakePopen:
    def __init__(self, lines, returncode=0, delay=0.12):
        self.stdout = _FakeStdout(lines)
        self._returncode = returncode
        self._delay = delay

    def wait(self):
        time.sleep(self._delay)
        return self._returncode


def _dispatch_request(mod, method: str, path: str, payload: dict | None = None):
    handler = mod.RequestHandler.__new__(mod.RequestHandler)
    body_bytes = b"" if payload is None else json.dumps(payload).encode("utf-8")
    handler.path = path
    handler.command = method
    handler.request_version = "HTTP/1.1"
    handler.headers = {
        "Content-Length": str(len(body_bytes)),
        "Content-Type": "application/json",
    }
    handler.rfile = io.BytesIO(body_bytes)
    handler.wfile = io.BytesIO()

    captured = {"status": None, "headers": {}}

    def _send_response(code, message=None):
        captured["status"] = int(code)

    def _send_header(key, value):
        captured["headers"][key.lower()] = value

    def _end_headers():
        return None

    handler.send_response = _send_response
    handler.send_header = _send_header
    handler.end_headers = _end_headers

    if method == "GET":
        handler.do_GET()
    elif method == "POST":
        handler.do_POST()
    else:
        raise ValueError(f"Unsupported method: {method}")

    raw_out = handler.wfile.getvalue()
    ctype = captured["headers"].get("content-type", "")
    if "application/json" in ctype:
        return captured["status"], json.loads(raw_out.decode("utf-8"))
    if ctype.startswith("text/"):
        return captured["status"], raw_out.decode("utf-8")
    return captured["status"], raw_out


class TestBotanistStudioV2073(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="psy_garden_studio_v2_073_")
        self.tools_dir = os.path.join(self.tmpdir, "tools")
        self.candidates_dir = os.path.join(self.tools_dir, "candidates")
        self.trash_dir = os.path.join(self.tools_dir, "trash")
        self.runs_dir = os.path.join(self.candidates_dir, "video36_runs")
        self.plants_dir = os.path.join(self.tmpdir, "src", "assets", "plants")
        self.lab_dir = os.path.join(self.tmpdir, "src", "assets", "turntable_lab")
        for d in (self.candidates_dir, self.trash_dir, self.runs_dir, self.plants_dir, self.lab_dir):
            os.makedirs(d, exist_ok=True)

        self.manifest_path = os.path.join(self.plants_dir, "manifest.json")
        with open(self.manifest_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "total_species": 2,
                    "plants": [
                        {
                            "name": "plant_0001",
                            "display_name": "测试银杏",
                            "enabled": True,
                            "true_color": True,
                            "path_prefix": "assets/plants/plant_0001/01",
                            "layer_files": [{"slot": "green", "file": "layer_green.png"}],
                            "ai_analysis": {"plant_type": "tree"},
                        },
                        {
                            "name": "plant_0002",
                            "display_name": "未建36F竹子",
                            "enabled": True,
                            "true_color": True,
                            "path_prefix": "assets/plants/plant_0002/01",
                            "layer_files": [{"slot": "green", "file": "layer_green.png"}],
                            "ai_analysis": {"plant_type": "shrub"},
                        },
                    ],
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

        self.index_path = os.path.join(self.lab_dir, "video36_index.json")
        with open(self.index_path, "w", encoding="utf-8") as f:
            json.dump({"updated_at": 1700000000, "species": []}, f)
        self.queue_file = os.path.join(self.tools_dir, "video36_queue.json")
        self.conf_cand_file = os.path.join(self.tools_dir, "confirmed_candidates.json")
        self.conf_plants_file = os.path.join(self.tools_dir, "confirmed_plants.json")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _create_v36_dir(
        self,
        asset_id: str,
        *,
        dir_name: str | None = None,
        cell_w: int = 440,
        published: bool = False,
        qa_status: str = "PASS",
        with_surface: bool = False,
        surface_profile: str | None = None,
        plant_type: str = "shrub",
    ):
        folder = dir_name or f"{asset_id}_video36"
        vdir = os.path.join(self.lab_dir, folder)
        os.makedirs(vdir, exist_ok=True)
        Image.new("RGBA", (60, 60), (40, 160, 80, 255)).save(os.path.join(vdir, "atlas_36.webp"), "WEBP")
        meta = {
            "plant_id": asset_id,
            "display_name": f"资产_{asset_id}",
            "label_ascii": f"Ascii_{asset_id}",
            "plant_type": plant_type,
            "path_prefix": f"assets/turntable_lab/{folder}",
            "atlas_file": "atlas_36.webp",
            "hframes": 6,
            "vframes": 6,
            "frame_count": 36,
            "cell_w": cell_w,
            "cell_h": cell_w,
            "key_mode": "pockets",
            "published": published,
            "qa_gate": {"status": qa_status, "reasons": []},
        }
        if with_surface:
            Image.new("RGBA", (30, 30), (3, 1, 200, 0)).save(
                os.path.join(vdir, "atlas_36_surf.webp"), "WEBP", lossless=True, exact=True
            )
            Image.new("RGB", (60, 60), (220, 210, 180)).save(
                os.path.join(vdir, "surface_preview_sheet.jpg"), "JPEG"
            )
            Image.new("RGB", (60, 60), (0, 255, 0)).save(
                os.path.join(vdir, "f0_semantic_map.png"), "PNG"
            )
            meta["surface_atlas_file"] = "atlas_36_surf.webp"
            meta["surface_cell_w"] = cell_w // 2
            meta["surface_cell_h"] = cell_w // 2
            meta["surface_backend"] = "gemini_flow"
            meta["surface_profile"] = surface_profile or "botanical"
            meta["surface_materials_present"] = [1, 3]
            meta["surface_slots_present"] = [0, 1]
        elif surface_profile:
            meta["surface_profile"] = surface_profile
        with open(os.path.join(vdir, "metadata.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return vdir

    def _patch_studio(self, mod=botanist_studio, popen_side_effect=None, run_side_effect=None):
        patches = [
            mock.patch.object(mod, "PROJECT_ROOT", self.tmpdir),
            mock.patch.object(mod, "CANDIDATES_DIR", self.candidates_dir),
            mock.patch.object(mod, "TRASH_DIR", self.trash_dir),
            mock.patch.object(mod, "PLANTS_DIR", self.plants_dir),
            mock.patch.object(mod, "MANIFEST_JSON_PATH", self.manifest_path),
            mock.patch.object(mod, "VIDEO36_RUNS_DIR", self.runs_dir),
            mock.patch.object(mod, "TURNTABLE_LAB_DIR", self.lab_dir),
            mock.patch.object(mod, "VIDEO36_INDEX_PATH", self.index_path),
            mock.patch.object(mod, "VIDEO36_QUEUE_FILE", self.queue_file),
            mock.patch.object(mod, "CONFIRMED_CANDIDATES_FILE", self.conf_cand_file),
            mock.patch.object(mod, "CONFIRMED_PLANTS_FILE", self.conf_plants_file),
            mock.patch.object(mod, "VIDEO36_JOBS", {}),
        ]
        if popen_side_effect is not None:
            patches.append(mock.patch.object(mod.subprocess, "Popen", side_effect=popen_side_effect))
        if run_side_effect is not None:
            patches.append(mock.patch.object(mod.subprocess, "run", side_effect=run_side_effect))
        for p in patches:
            p.start()
        return patches

    def _unpatch(self, patches):
        for p in reversed(patches):
            p.stop()

    def test_thin_entrypoint_and_alias_monkeypatch_isolation(self):
        lines = (TOOLS_DIR / "botanist_studio.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 220, f"botanist_studio.py should be <=220 lines, got {len(lines)}")

        spec = importlib.util.spec_from_file_location(
            "botanist_studio_alias_073", str(TOOLS_DIR / "botanist_studio.py")
        )
        alias_mod = importlib.util.module_from_spec(spec)
        sys.modules["botanist_studio_alias_073"] = alias_mod
        spec.loader.exec_module(alias_mod)

        self._create_v36_dir("prop_lantern_01", with_surface=True, surface_profile="prop", plant_type="prop")
        patches = self._patch_studio(mod=alias_mod)
        try:
            st, data = _dispatch_request(alias_mod, "GET", "/api/video36/list")
            self.assertEqual(st, 200)
            items = {it["plant_id"]: it for it in data["items"]}
            self.assertIn("prop_lantern_01", items)
            self.assertNotIn("plant_0134", items)
        finally:
            self._unpatch(patches)
            sys.modules.pop("botanist_studio_alias_073", None)

    def test_non_plant_pure_36f_visibility_and_batch_publish(self):
        self._create_v36_dir(
            "plant_0001", cell_w=440, published=False, qa_status="PASS", with_surface=True
        )
        self._create_v36_dir(
            "prop_lantern_01", cell_w=440, published=False, qa_status="PASS", with_surface=True, surface_profile="prop", plant_type="prop"
        )
        self._create_v36_dir(
            "char_monk_01", cell_w=220, published=False, qa_status="PASS", with_surface=False, surface_profile="character", plant_type="character"
        )
        # _opt dir must be ignored
        self._create_v36_dir(
            "prop_ignored", dir_name="prop_ignored_opt_video36", cell_w=440, published=False, qa_status="PASS"
        )

        patches = self._patch_studio()
        try:
            st, vlist = _dispatch_request(botanist_studio, "GET", "/api/video36/list")
            self.assertEqual(st, 200)
            self.assertEqual(vlist["surface_counts"], {"ready": 2, "missing": 1})
            self.assertEqual(vlist["unbuilt_2d_count"], 1)  # plant_0002

            items = {it["plant_id"]: it for it in vlist["items"]}
            self.assertNotIn("prop_ignored_opt", items)
            self.assertNotIn("prop_ignored", items)
            self.assertIn("prop_lantern_01", items)
            self.assertIn("char_monk_01", items)

            prop = items["prop_lantern_01"]
            self.assertFalse(prop["has_2d_asset"])
            self.assertEqual(prop["asset_domain"], "prop")
            self.assertTrue(prop["has_surface_map"])
            self.assertEqual(prop["surface_profile"], "prop")
            self.assertTrue(prop["has_surface_preview"])
            self.assertTrue(prop["has_f0_semantic_map"])
            self.assertIn("atlas_36_surf.webp", prop["files"])
            self.assertIn("surface_preview_sheet.jpg", prop["files"])
            self.assertIn("f0_semantic_map.png", prop["files"])

            ch = items["char_monk_01"]
            self.assertEqual(ch["asset_domain"], "character")
            self.assertFalse(ch["has_surface_map"])

            # _publish_video36_batch publishes non-plant 440px PASS draft too
            st_pub, pub_res = _dispatch_request(
                botanist_studio, "POST", "/api/video36/publish_batch", {"only_pass_drafts": True}
            )
            self.assertEqual(st_pub, 200)
            self.assertEqual(sorted(pub_res["published"]), ["plant_0001", "prop_lantern_01"])
            skipped_map = {s["plant_id"]: s["reason"] for s in pub_res["skipped"]}
            self.assertEqual(skipped_map["char_monk_01"], "low_res_220px")
        finally:
            self._unpatch(patches)

    def test_surface_allowlist_and_file_serving(self):
        self._create_v36_dir("prop_vase_01", with_surface=True, surface_profile="prop", plant_type="prop")
        patches = self._patch_studio()
        try:
            for fname in ("atlas_36_surf.webp", "surface_preview_sheet.jpg", "f0_semantic_map.png"):
                st, raw = _dispatch_request(
                    botanist_studio, "GET", f"/api/video36/file/prop_vase_01/{fname}"
                )
                self.assertEqual(st, 200, f"Expected 200 for {fname}")
                self.assertGreater(len(raw), 16)

            for bad in (
                "/api/video36/file/prop_vase_01/f0_semantic_meta.json",
                "/api/video36/file/..%2Fetc/atlas_36_surf.webp",
            ):
                st_bad, _ = _dispatch_request(botanist_studio, "GET", bad)
                self.assertEqual(st_bad, 400)
        finally:
            self._unpatch(patches)

    def test_surface_profiles_and_run_endpoint_and_conflict(self):
        self._create_v36_dir("plant_0001", cell_w=440)
        self._create_v36_dir("prop_lantern_01", cell_w=440, surface_profile="prop", plant_type="prop")

        captured_cmds = []

        def fake_popen(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            return _FakePopen(["[SURFACE] done"], returncode=0, delay=0.14)

        patches = self._patch_studio(popen_side_effect=fake_popen)
        try:
            # 1. GET /api/video36/surface/profiles
            st_prof, prof = _dispatch_request(botanist_studio, "GET", "/api/video36/surface/profiles")
            self.assertEqual(st_prof, 200)
            self.assertTrue(prof["ok"])
            pnames = {p["name"] for p in prof["profiles"]}
            self.assertEqual(pnames, {"botanical", "prop", "character"})
            self.assertEqual(len(prof["material_lut"]["row0"]), 256)
            self.assertEqual(len(prof["material_lut"]["row1"]), 256)
            self.assertEqual(set(prof["mood_presets"].keys()), {"natural", "moonlight", "autumn", "dream"})
            self.assertIn("WOOD_BARK", prof["material_id"])
            self.assertIn("PRIMARY_FOLIAGE", prof["color_slot"])

            # 2. Invalid requests -> 400
            st_bad_id, _ = _dispatch_request(
                botanist_studio, "POST", "/api/video36/surface/run", {"plant_id": "../bad"}
            )
            self.assertEqual(st_bad_id, 400)
            st_missing_atlas, _ = _dispatch_request(
                botanist_studio, "POST", "/api/video36/surface/run", {"plant_id": "plant_0002"}
            )
            self.assertEqual(st_missing_atlas, 400)
            st_bad_prof, _ = _dispatch_request(
                botanist_studio,
                "POST",
                "/api/video36/surface/run",
                {"plant_id": "plant_0001", "profile": "unknown_profile"},
            )
            self.assertEqual(st_bad_prof, 400)

            # 3. Batch run -> 202 + conflict -> 409
            st_run, run_res = _dispatch_request(
                botanist_studio,
                "POST",
                "/api/video36/surface/run",
                {
                    "plant_ids": ["plant_0001", "prop_lantern_01"],
                    "backend": "heuristic",
                    "profile": "prop",
                    "force_refresh": True,
                },
            )
            self.assertEqual(st_run, 202)
            self.assertTrue(run_res["ok"])
            self.assertEqual(run_res["status"], "running")
            self.assertEqual(run_res["plant_ids"], ["plant_0001", "prop_lantern_01"])
            self.assertEqual(run_res["backend"], "heuristic")
            self.assertEqual(run_res["profile"], "prop")
            self.assertIn("surface_material_pipeline.py", run_res["cmd_summary"])

            # Overlapping plant_id while running -> 409
            st_conf, _ = _dispatch_request(
                botanist_studio,
                "POST",
                "/api/video36/surface/run",
                {"plant_id": "prop_lantern_01", "backend": "heuristic"},
            )
            self.assertEqual(st_conf, 409)

            # Poll completion
            jid = run_res["job_id"]
            deadline = time.time() + 4.0
            jdata = None
            while time.time() < deadline:
                st_j, jdata = _dispatch_request(botanist_studio, "GET", f"/api/video36/jobs/{jid}")
                self.assertEqual(st_j, 200)
                if jdata["status"] != "running":
                    break
                time.sleep(0.03)
            self.assertIsNotNone(jdata)
            self.assertEqual(jdata["status"], "succeeded")
            self.assertEqual(len(captured_cmds), 1)
            cmd = captured_cmds[0]
            self.assertIn("--plants", cmd)
            self.assertIn("plant_0001", cmd)
            self.assertIn("prop_lantern_01", cmd)
            self.assertIn("--backend", cmd)
            self.assertIn("heuristic", cmd)
            self.assertIn("--profile", cmd)
            self.assertIn("prop", cmd)
            self.assertIn("--force-refresh", cmd)
        finally:
            self._unpatch(patches)

    def test_2d_ingest_pushes_36f_queue_and_queue_crud_prep_batch(self):
        cand_name = "candidate_bamboo_new.png"
        Image.new("RGB", (64, 64), (30, 150, 50)).save(os.path.join(self.candidates_dir, cand_name))

        # Pre-built plant_0001 has atlas; plant_0002 is unbuilt 2D; plant_new will be ingested
        self._create_v36_dir("plant_0001", cell_w=440)

        popen_cmds = []

        def fake_run(cmd, **kwargs):
            # Simulate build_plant_asset creating output dir
            p_name = cmd[cmd.index(os.path.join(self.candidates_dir, cand_name)) + 1]
            vdir = os.path.join(self.plants_dir, p_name, "01")
            os.makedirs(vdir, exist_ok=True)
            Image.new("RGBA", (32, 32), (30, 150, 50, 255)).save(os.path.join(vdir, "layer_green.png"))
            with open(os.path.join(vdir, "metadata.json"), "w", encoding="utf-8") as mf:
                json.dump({"name": p_name, "display_name": "翠竹", "true_color": True}, mf)
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        def fake_popen(cmd, **kwargs):
            popen_cmds.append(list(cmd))
            return _FakePopen(["[PREP] ok"], returncode=0, delay=0.1)

        patches = self._patch_studio(popen_side_effect=fake_popen, run_side_effect=fake_run)
        try:
            with mock.patch("ai_botanist.analyze_plant_botany", return_value={"status": "success"}):
                st_proc, proc_res = _dispatch_request(
                    botanist_studio,
                    "POST",
                    "/api/process",
                    {
                        "name": "plant_0090",
                        "display_name": "翠竹",
                        "filename": cand_name,
                        "queue_video36": True,
                        "auto_prep_video36": True,
                    },
                )
            self.assertEqual(st_proc, 200)
            self.assertEqual(proc_res["status"], "success")
            self.assertTrue(proc_res["queued_video36"])
            self.assertTrue(proc_res["prep_job_id"])

            # Wait briefly for auto_prep thread to invoke fake_popen
            time.sleep(0.18)

            # Queue CRUD: add plant_0002 & plant_0001, then prep_batch
            st_add, add_res = _dispatch_request(
                botanist_studio,
                "POST",
                "/api/video36/queue",
                {"action": "add", "plant_ids": ["plant_0002", "plant_0001"]},
            )
            self.assertEqual(st_add, 200)
            self.assertEqual(add_res["queue_ids"], ["plant_0090", "plant_0002", "plant_0001"])

            st_prep, prep_res = _dispatch_request(
                botanist_studio,
                "POST",
                "/api/video36/queue/prep_batch",
                {"plant_ids": ["plant_0002", "plant_0001"]},
            )
            self.assertEqual(st_prep, 202)
            self.assertEqual(prep_res["started_count"], 1)
            self.assertEqual(prep_res["started"][0]["plant_id"], "plant_0002")
            self.assertEqual(prep_res["skipped"][0]["plant_id"], "plant_0001")

            time.sleep(0.18)

            # Remove plant_0001 from queue
            st_rm, rm_res = _dispatch_request(
                botanist_studio,
                "POST",
                "/api/video36/queue",
                {"action": "remove", "plant_ids": ["plant_0001"]},
            )
            self.assertEqual(st_rm, 200)
            self.assertEqual(rm_res["queue_ids"], ["plant_0090", "plant_0002"])
        finally:
            self._unpatch(patches)

    def test_studio_v2_html_markers_and_js_syntax(self):
        patches = self._patch_studio()
        try:
            st, html = _dispatch_request(botanist_studio, "GET", "/")
            self.assertEqual(st, 200)
            for marker in (
                'id="candidatesDrawer"',
                'id="drawerToggleBtn"',
                'aria-controls="candidatesDrawer"',
                'id="v36ChannelBar"',
                'id="v36GlCanvas"',
                'id="v36OklabWorkbench"',
                'id="v36SurfacePanel"',
                'id="v36BatchSurfRunBtn"',
                'id="v36QueuePanel"',
                'id="queueVideo36Chk"',
                'id="autoPrepVideo36Chk"',
                "createImageBitmap",
                "premultiplyAlpha: 'none'",
                "UNPACK_PREMULTIPLY_ALPHA_WEBGL",
                "linear_srgb_to_oklab",
                "applySurfaceMoodPreset",
                "renderVideo36FactoryGallery",
                "surface_preview_sheet.jpg",
                "f0_semantic_map.png",
            ):
                self.assertIn(marker, html, f"Missing V2 HTML/JS marker: {marker}")

            self.assertEqual(html.count("let activeVideo36PlantId = null;"), 1)

            for fname in ("index.html", "studio.css", "surface_webgl.js", "app.js"):
                st_ui, body_ui = _dispatch_request(botanist_studio, "GET", f"/studio_ui/{fname}")
                self.assertEqual(st_ui, 200)
                self.assertGreater(len(body_ui), 100)
        finally:
            self._unpatch(patches)

        # Verify JS syntax with node --check if node is installed
        node_bin = shutil.which("node")
        if node_bin:
            for js_file in ("surface_webgl.js", "app.js"):
                res = subprocess.run(
                    [node_bin, "--check", str(TOOLS_DIR / "studio_ui" / js_file)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"node --check failed for {js_file}: {res.stderr}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
