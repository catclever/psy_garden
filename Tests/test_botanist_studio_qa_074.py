import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

_STUDIO_MOD_NAME = os.environ.get("BOTANIST_STUDIO_MODULE", "botanist_studio")
botanist_studio = importlib.import_module(_STUDIO_MOD_NAME)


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


def _dispatch_request(method: str, path: str, payload: dict | None = None):
    """Invoke RequestHandler.do_GET / do_POST in-process (sandbox-friendly, no TCP socket)."""
    handler = botanist_studio.RequestHandler.__new__(botanist_studio.RequestHandler)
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
    return captured["status"], raw_out.decode("utf-8")


class TestBotanistStudioQa074(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="psy_garden_studio_qa_074_")
        self.tools_dir = os.path.join(self.tmpdir, "tools")
        self.candidates_dir = os.path.join(self.tools_dir, "candidates")
        self.runs_dir = os.path.join(self.candidates_dir, "video36_runs")
        self.plants_dir = os.path.join(self.tmpdir, "src", "assets", "plants")
        self.lab_dir = os.path.join(self.tmpdir, "src", "assets", "turntable_lab")
        os.makedirs(self.candidates_dir, exist_ok=True)
        os.makedirs(self.runs_dir, exist_ok=True)
        os.makedirs(self.plants_dir, exist_ok=True)
        os.makedirs(self.lab_dir, exist_ok=True)

        self.manifest_path = os.path.join(self.plants_dir, "manifest.json")
        with open(self.manifest_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "total_species": 5,
                    "plants": [
                        {
                            "name": f"plant_000{i}",
                            "display_name": f"测试植物{i}",
                            "enabled": True,
                            "true_color": True,
                            "path_prefix": f"assets/plants/plant_000{i}/01",
                            "layer_files": [{"slot": "green", "file": "layer_green.png"}],
                            "ai_analysis": {
                                "plant_type": "flower",
                                "suggested_game_height_px": [90, 130],
                            },
                        }
                        for i in range(1, 6)
                    ],
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

        self.index_path = os.path.join(self.lab_dir, "video36_index.json")
        with open(self.index_path, "w", encoding="utf-8") as f:
            json.dump({"updated_at": 1700000000, "species": []}, f)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _create_v36_asset(
        self,
        plant_id: str,
        *,
        cell_w: int = 440,
        published: bool = False,
        key_mode: str = "pockets",
        reverse_spin: bool = False,
        qa_gate: dict | None = None,
    ):
        vdir = os.path.join(self.lab_dir, f"{plant_id}_video36")
        os.makedirs(vdir, exist_ok=True)
        atlas_path = os.path.join(vdir, "atlas_36.webp")
        Image.new("RGBA", (60, 60), (40, 160, 80, 255)).save(atlas_path, "WEBP")
        meta = {
            "plant_id": plant_id,
            "display_name": f"测试_{plant_id}",
            "label_ascii": f"Label_{plant_id}",
            "plant_type": "flower",
            "path_prefix": f"assets/turntable_lab/{plant_id}_video36",
            "atlas_file": "atlas_36.webp",
            "hframes": 6,
            "vframes": 6,
            "frame_count": 36,
            "cell_w": cell_w,
            "cell_h": cell_w,
            "key_mode": key_mode,
            "reverse_spin": reverse_spin,
            "root_anchor_px": [cell_w / 2.0, cell_w - 20.0],
            "crown_h": 188.0,
            "root_width": 24.0,
            "webp_bytes": os.path.getsize(atlas_path),
            "published": published,
        }
        if qa_gate is not None:
            meta["qa_gate"] = qa_gate
        meta_path = os.path.join(vdir, "metadata.json")
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return meta_path

    def _studio_patches(self, fake_jobs=None, popen_side_effect=None):
        patches = [
            mock.patch.object(botanist_studio, "PROJECT_ROOT", self.tmpdir),
            mock.patch.object(botanist_studio, "CANDIDATES_DIR", self.candidates_dir),
            mock.patch.object(botanist_studio, "PLANTS_DIR", self.plants_dir),
            mock.patch.object(botanist_studio, "MANIFEST_JSON_PATH", self.manifest_path),
            mock.patch.object(botanist_studio, "VIDEO36_RUNS_DIR", self.runs_dir),
            mock.patch.object(botanist_studio, "TURNTABLE_LAB_DIR", self.lab_dir),
            mock.patch.object(botanist_studio, "VIDEO36_INDEX_PATH", self.index_path),
            mock.patch.object(botanist_studio, "VIDEO36_JOBS", {} if fake_jobs is None else fake_jobs),
        ]
        if popen_side_effect is not None:
            patches.append(mock.patch.object(botanist_studio.subprocess, "Popen", side_effect=popen_side_effect))
        for p in patches:
            p.start()
        return patches

    def _stop_patches(self, patches):
        for p in reversed(patches):
            p.stop()

    def test_collect_video36_list_enriches_qa_fields_and_counts(self):
        self._create_v36_asset(
            "plant_0001",
            cell_w=440,
            published=False,
            key_mode="pockets",
            reverse_spin=False,
            qa_gate={
                "version": 1,
                "checked_at": 1796535000,
                "status": "PASS",
                "reasons": [],
                "failures": [],
                "warnings": [],
                "recommended_key_mode": "pockets",
                "metrics": {"cell_w": 440, "cell_h": 440},
            },
        )
        self._create_v36_asset(
            "plant_0002",
            cell_w=440,
            published=False,
            key_mode="pockets",
            reverse_spin=True,
            qa_gate={
                "version": 1,
                "checked_at": 1796535000,
                "status": "WARN",
                "reasons": ["mild_white_halo"],
                "failures": [],
                "warnings": ["mild_white_halo"],
                "recommended_key_mode": "strict_pockets",
                "metrics": {"cell_w": 440, "cell_h": 440},
            },
        )
        self._create_v36_asset(
            "plant_0003",
            cell_w=220,
            published=False,
            key_mode="border_only",
            reverse_spin=False,
            qa_gate={
                "version": 1,
                "checked_at": 1796535000,
                "status": "FAIL",
                "reasons": ["low_res_220px", "petal_puncture"],
                "failures": ["low_res_220px", "petal_puncture"],
                "warnings": [],
                "recommended_key_mode": "strict_pockets",
                "metrics": {"cell_w": 220, "cell_h": 220},
            },
        )
        self._create_v36_asset(
            "plant_0004",
            cell_w=440,
            published=True,
            key_mode="pockets",
            reverse_spin=False,
            qa_gate=None,
        )
        with open(self.index_path, "w", encoding="utf-8") as f:
            json.dump({"updated_at": 1700000001, "species": [{"plant_id": "plant_0004"}]}, f)

        patches = self._studio_patches()
        try:
            status, data = _dispatch_request("GET", "/api/video36/list")
            self.assertEqual(status, 200)
            self.assertEqual(data["qa_counts"], {"PASS": 1, "WARN": 1, "FAIL": 1, "UNCHECKED": 1})
            items = {it["plant_id"]: it for it in data["items"]}

            self.assertEqual(items["plant_0001"]["qa_status"], "PASS")
            self.assertEqual(items["plant_0001"]["qa_reasons"], [])
            self.assertEqual(items["plant_0001"]["qa_recommended_key_mode"], "pockets")
            self.assertEqual(items["plant_0001"]["cell_w"], 440)
            self.assertFalse(items["plant_0001"]["reverse_spin"])
            self.assertEqual(items["plant_0001"]["key_mode"], "pockets")

            self.assertEqual(items["plant_0002"]["qa_status"], "WARN")
            self.assertEqual(items["plant_0002"]["qa_reasons"], ["mild_white_halo"])
            self.assertEqual(items["plant_0002"]["qa_recommended_key_mode"], "strict_pockets")
            self.assertTrue(items["plant_0002"]["reverse_spin"])

            self.assertEqual(items["plant_0003"]["qa_status"], "FAIL")
            self.assertEqual(items["plant_0003"]["qa_reasons"], ["low_res_220px", "petal_puncture"])
            self.assertEqual(items["plant_0003"]["cell_w"], 220)
            self.assertEqual(items["plant_0003"]["key_mode"], "border_only")

            self.assertEqual(items["plant_0004"]["qa_status"], "UNCHECKED")
            self.assertTrue(items["plant_0004"]["published"])

            self.assertEqual(items["plant_0005"]["qa_status"], "NONE")
            self.assertEqual(items["plant_0005"]["cell_w"], 0)
        finally:
            self._stop_patches(patches)

    def test_publish_batch_publishes_only_440px_pass_drafts_and_rebuilds_index(self):
        m1 = self._create_v36_asset(
            "plant_0001",
            cell_w=440,
            published=False,
            qa_gate={"status": "PASS", "reasons": []},
        )
        m2 = self._create_v36_asset(
            "plant_0002",
            cell_w=440,
            published=False,
            qa_gate={"status": "WARN", "reasons": ["halo"]},
        )
        m3 = self._create_v36_asset(
            "plant_0003",
            cell_w=440,
            published=False,
            qa_gate={"status": "FAIL", "reasons": ["jitter"]},
        )
        m4 = self._create_v36_asset(
            "plant_0004",
            cell_w=220,
            published=False,
            qa_gate={"status": "PASS", "reasons": []},
        )
        self._create_v36_asset(
            "plant_0005",
            cell_w=440,
            published=True,
            qa_gate={"status": "PASS", "reasons": []},
        )

        patches = self._studio_patches()
        try:
            status, body = _dispatch_request("POST", "/api/video36/publish_batch", {"only_pass_drafts": True})
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(body["published"], ["plant_0001"])
            self.assertEqual(body["published_count"], 1)

            skipped_map = {s["plant_id"]: s["reason"] for s in body["skipped"]}
            self.assertEqual(skipped_map["plant_0002"], "qa_not_pass:WARN")
            self.assertEqual(skipped_map["plant_0003"], "qa_not_pass:FAIL")
            self.assertEqual(skipped_map["plant_0004"], "low_res_220px")
            self.assertEqual(skipped_map["plant_0005"], "already_published")

            with open(m1, "r", encoding="utf-8") as f:
                self.assertTrue(json.load(f)["published"])
            with open(m2, "r", encoding="utf-8") as f:
                self.assertFalse(json.load(f)["published"])
            with open(m3, "r", encoding="utf-8") as f:
                self.assertFalse(json.load(f)["published"])
            with open(m4, "r", encoding="utf-8") as f:
                self.assertFalse(json.load(f)["published"])

            with open(self.index_path, "r", encoding="utf-8") as f:
                idx = json.load(f)
            self.assertEqual([s["plant_id"] for s in idx["species"]], ["plant_0001", "plant_0005"])

            # Legacy single publish remains non-breaking and exposes qa_status & qa_warnings
            st_single, single_res = _dispatch_request(
                "POST", "/api/video36/publish", {"plant_id": "plant_0003", "published": True}
            )
            self.assertEqual(st_single, 200)
            self.assertEqual(single_res["status"], "success")
            self.assertEqual(single_res["qa_status"], "FAIL")
            self.assertIn("jitter", single_res["qa_warnings"])
        finally:
            self._stop_patches(patches)

    def test_reslice_endpoint_validates_and_builds_pipeline_args(self):
        self._create_v36_asset(
            "plant_0001",
            cell_w=440,
            published=False,
            key_mode="pockets",
            reverse_spin=False,
        )
        self._create_v36_asset(
            "plant_0002",
            cell_w=440,
            published=True,
            key_mode="strict_pockets",
            reverse_spin=True,
        )

        captured_cmds = []

        def fake_popen(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            return _FakePopen(["[ATLAS] resliced ok"], returncode=0, delay=0.12)

        patches = self._studio_patches(popen_side_effect=fake_popen)
        try:
            # Invalid plant_id -> 400
            st_bad, _ = _dispatch_request("POST", "/api/video36/reslice", {"plant_id": "../escape"})
            self.assertEqual(st_bad, 400)

            # Invalid key_mode -> 400
            st_bad_km, _ = _dispatch_request(
                "POST",
                "/api/video36/reslice",
                {"plant_id": "plant_0001", "key_mode": "invalid_mode"},
            )
            self.assertEqual(st_bad_km, 400)

            # Draft plant: toggle_reverse (False -> True), strict_pockets, linear, auto_key_mode=True -> keeps --draft
            st1, res1 = _dispatch_request(
                "POST",
                "/api/video36/reslice",
                {
                    "plant_id": "plant_0001",
                    "toggle_reverse": True,
                    "key_mode": "strict_pockets",
                    "sampling": "linear",
                    "auto_key_mode": True,
                    "preserve_published": True,
                },
            )
            self.assertEqual(st1, 202)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["plant_id"], "plant_0001")
            self.assertIn("--reverse-first-half", res1["cmd_summary"])

            # Duplicate concurrent reslice on same plant_id -> 409
            st_dup, _ = _dispatch_request(
                "POST",
                "/api/video36/reslice",
                {"plant_id": "plant_0001", "toggle_reverse": True},
            )
            self.assertEqual(st_dup, 409)

            # Published plant: toggle_reverse (True -> False), preserve_published=True -> omits --reverse-first-half & --draft
            st2, res2 = _dispatch_request(
                "POST",
                "/api/video36/reslice",
                {
                    "plant_id": "plant_0002",
                    "toggle_reverse": True,
                    "sampling": "arclength",
                    "preserve_published": True,
                },
            )
            self.assertEqual(st2, 202)
            self.assertTrue(res2["ok"])

            # Wait for both jobs to finish cleanly
            for jid in (res1["job_id"], res2["job_id"]):
                deadline = time.time() + 4.0
                while time.time() < deadline:
                    st_j, jdata = _dispatch_request("GET", f"/api/video36/jobs/{jid}")
                    self.assertEqual(st_j, 200)
                    if jdata["status"] != "running":
                        self.assertEqual(jdata["status"], "succeeded")
                        break
                    time.sleep(0.03)

            self.assertEqual(len(captured_cmds), 2)
            cmd1, cmd2 = captured_cmds[0], captured_cmds[1]
            self.assertEqual(cmd1[0], sys.executable)
            self.assertTrue(cmd1[1].endswith("plant_video36_pipeline.py"))
            self.assertIn("--plant-id", cmd1)
            self.assertIn("plant_0001", cmd1)
            self.assertIn("--mode", cmd1)
            self.assertIn("single360", cmd1)
            self.assertIn("--stages", cmd1)
            self.assertIn("atlas", cmd1)
            self.assertIn("--key-mode", cmd1)
            self.assertIn("strict_pockets", cmd1)
            self.assertIn("--sampling", cmd1)
            self.assertIn("linear", cmd1)
            self.assertIn("--reverse-first-half", cmd1)
            self.assertIn("--auto-key-mode", cmd1)
            self.assertIn("--draft", cmd1)

            self.assertEqual(cmd2[0], sys.executable)
            self.assertIn("plant_0002", cmd2)
            self.assertIn("strict_pockets", cmd2)
            self.assertIn("arclength", cmd2)
            self.assertNotIn("--reverse-first-half", cmd2)
            self.assertNotIn("--draft", cmd2)
        finally:
            self._stop_patches(patches)

    def test_qa_audit_endpoint_invokes_video36_qa_gate(self):
        calls = []
        fake_mod = types.ModuleType("video36_qa_gate")

        def fake_audit_all_video36_assets(lab_root, runs_root=None, write_metadata=True, plant_ids=None):
            calls.append(
                {
                    "lab_root": Path(lab_root),
                    "runs_root": Path(runs_root) if runs_root is not None else None,
                    "write_metadata": write_metadata,
                    "plant_ids": plant_ids,
                }
            )
            return {
                "total": 2,
                "counts": {"PASS": 1, "WARN": 1, "FAIL": 0},
                "results": {
                    "plant_0001": {"status": "PASS", "reasons": []},
                    "plant_0002": {"status": "WARN", "reasons": ["halo"]},
                },
            }

        fake_mod.audit_all_video36_assets = fake_audit_all_video36_assets

        patches = self._studio_patches()
        try:
            with mock.patch.dict(sys.modules, {"video36_qa_gate": fake_mod}):
                st_all, res_all = _dispatch_request("POST", "/api/video36/qa_audit", {})
                self.assertEqual(st_all, 200)
                self.assertTrue(res_all["ok"])
                self.assertEqual(res_all["total"], 2)
                self.assertEqual(res_all["counts"], {"PASS": 1, "WARN": 1, "FAIL": 0})
                self.assertIsNone(calls[-1]["plant_ids"])
                self.assertEqual(calls[-1]["lab_root"], Path(self.lab_dir))
                self.assertEqual(calls[-1]["runs_root"], Path(self.runs_dir))
                self.assertTrue(calls[-1]["write_metadata"])

                st_one, res_one = _dispatch_request("POST", "/api/video36/qa_audit", {"plant_id": "plant_0001"})
                self.assertEqual(st_one, 200)
                self.assertTrue(res_one["ok"])
                self.assertEqual(calls[-1]["plant_ids"], ["plant_0001"])

                st_bad, _ = _dispatch_request("POST", "/api/video36/qa_audit", {"plant_id": "../bad"})
                self.assertEqual(st_bad, 400)
        finally:
            self._stop_patches(patches)

    def test_html_contains_qa_triage_repair_and_dark_olive_markers(self):
        patches = self._studio_patches()
        try:
            status, html = _dispatch_request("GET", "/")
            self.assertEqual(status, 200)

            for marker in (
                # Legacy markers (must remain intact)
                '<dialog id="video36Dialog" closedby="any"',
                "🔄 360° 转盘",
                "overscroll-behavior: contain",
                "@starting-style",
                "transition-behavior: allow-discrete",
                "modalOpenVideo36Btn",
                # New QA triage bar markers
                'id="v36QaTriageBar"',
                "全部 36F",
                "🟢 通过",
                "🟡 待复核",
                "🔴 失败",
                "📝 草稿",
                "🌐 已发布",
                "🔍 全量 QA 体检",
                "🚀 批量发布 🟢 达标草稿",
                # New Workshop QA banner, canvas dark olive toggle & local repair markers
                'id="v36QaBanner"',
                'id="v36CanvasBgToggle"',
                "默认浅底",
                "🌿 暗橄榄底 (#6D674E)",
                "#6D674E",
                'id="v36RepairBar"',
                "⇄ 翻转顺逆时针重切",
                "✂️ 按所选抠图重切",
                "/api/video36/qa_audit",
                "/api/video36/reslice",
                "/api/video36/publish_batch",
            ):
                self.assertIn(marker, html, f"Missing Studio UI marker: {marker}")

            self.assertEqual(html.count("let activeVideo36PlantId = null;"), 1)
        finally:
            self._stop_patches(patches)


if __name__ == "__main__":
    unittest.main(verbosity=2)
