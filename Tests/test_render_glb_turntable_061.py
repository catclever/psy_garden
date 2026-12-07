import json
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import render_glb_turntable as rgt  # noqa: E402


def _make_textured_cube_glb(path: Path) -> None:
    # 8 cube vertices (scaled nicely), simple UV + normal, 12 triangles
    verts = np.array(
        [
            [-0.5, -0.5, 0.5],
            [0.5, -0.5, 0.5],
            [0.5, 0.5, 0.5],
            [-0.5, 0.5, 0.5],
            [-0.5, -0.5, -0.5],
            [0.5, -0.5, -0.5],
            [0.5, 0.5, -0.5],
            [-0.5, 0.5, -0.5],
        ],
        dtype=np.float32,
    )
    uvs = np.array(
        [
            [0.0, 1.0],
            [1.0, 1.0],
            [1.0, 0.0],
            [0.0, 0.0],
            [1.0, 1.0],
            [0.0, 1.0],
            [0.0, 0.0],
            [1.0, 0.0],
        ],
        dtype=np.float32,
    )
    nrms = verts / np.linalg.norm(verts, axis=1, keepdims=True)
    tris = np.array(
        [
            0, 1, 2, 0, 2, 3,
            5, 4, 7, 5, 7, 6,
            4, 0, 3, 4, 3, 7,
            1, 5, 6, 1, 6, 2,
            3, 2, 6, 3, 6, 7,
            4, 5, 1, 4, 1, 0,
        ],
        dtype=np.uint32,
    )
    tex = Image.new("RGBA", (32, 32), (64, 150, 72, 255))
    import io

    tex_buf = io.BytesIO()
    tex.save(tex_buf, format="PNG")
    tex_bytes = tex_buf.getvalue()

    def pad4(b: bytes) -> bytes:
        rem = len(b) % 4
        return b + (b"\x00" * (4 - rem) if rem else b"")

    pos_b = verts.tobytes()
    uv_b = uvs.tobytes()
    nrm_b = nrms.astype(np.float32).tobytes()
    idx_b = tris.tobytes()

    off0 = 0
    off1 = off0 + len(pos_b)
    off2 = off1 + len(uv_b)
    off3 = off2 + len(nrm_b)
    off4 = off3 + len(idx_b)
    bin_raw = pad4(pos_b + uv_b + nrm_b + idx_b + tex_bytes)

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "TEXCOORD_0": 1, "NORMAL": 2},
                        "indices": 3,
                        "material": 0,
                    }
                ]
            }
        ],
        "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}],
        "textures": [{"source": 0}],
        "images": [{"bufferView": 4, "mimeType": "image/png"}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": off0, "byteLength": len(pos_b)},
            {"buffer": 0, "byteOffset": off1, "byteLength": len(uv_b)},
            {"buffer": 0, "byteOffset": off2, "byteLength": len(nrm_b)},
            {"buffer": 0, "byteOffset": off3, "byteLength": len(idx_b)},
            {"buffer": 0, "byteOffset": off4, "byteLength": len(tex_bytes)},
        ],
        "buffers": [{"byteLength": len(bin_raw)}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5126, "count": 8, "type": "VEC2"},
            {"bufferView": 2, "componentType": 5126, "count": 8, "type": "VEC3"},
            {"bufferView": 3, "componentType": 5125, "count": 36, "type": "SCALAR"},
        ],
    }
    json_b = json.dumps(gltf).encode("utf-8")
    rem_j = len(json_b) % 4
    if rem_j:
        json_b += b" " * (4 - rem_j)

    total_len = 12 + 8 + len(json_b) + 8 + len(bin_raw)
    glb = (
        struct.pack("<III", 0x46546C67, 2, total_len)
        + struct.pack("<II", len(json_b), 0x4E4F534A)
        + json_b
        + struct.pack("<II", len(bin_raw), 0x004E4942)
        + bin_raw
    )
    path.write_bytes(glb)


def _make_ribbed_sphere_glb(path: Path, n_lat: int = 16, n_lon: int = 32, uniform_rgb=(70, 145, 76, 255)) -> None:
    """Create a closed grooved sphere GLB with uniform albedo to test Studio + HBAO shading."""
    verts = []
    uvs = []
    tris = []
    for i in range(n_lat + 1):
        v = i / n_lat
        phi = np.pi * v
        sin_p = np.sin(phi)
        cos_p = np.cos(phi)
        for j in range(n_lon + 1):
            u = j / n_lon
            theta = 2.0 * np.pi * u
            rib = 1.0 + 0.16 * np.cos(10.0 * theta) * (sin_p ** 1.5)
            r = 0.45 * rib
            x = r * sin_p * np.cos(theta)
            y = 0.45 * cos_p
            z = r * sin_p * np.sin(theta)
            verts.append([x, y, z])
            uvs.append([u, v])
    verts = np.array(verts, dtype=np.float32)
    uvs = np.array(uvs, dtype=np.float32)

    stride = n_lon + 1
    for i in range(n_lat):
        for j in range(n_lon):
            a = i * stride + j
            b = a + 1
            c = a + stride
            d = c + 1
            # CCW outward-facing winding (match +Y up, right-handed)
            tris.extend([a, b, d, a, d, c])
    tris = np.array(tris, dtype=np.uint32)

    # Smooth vertex normals via accumulated face cross products
    nrms = np.zeros_like(verts, dtype=np.float64)
    p0 = verts[tris[0::3]]
    p1 = verts[tris[1::3]]
    p2 = verts[tris[2::3]]
    fn = np.cross(p1 - p0, p2 - p0)
    for k in range(3):
        np.add.at(nrms, tris[k::3], fn)
    norms = np.linalg.norm(nrms, axis=1, keepdims=True)
    nrms = (nrms / np.maximum(norms, 1e-8)).astype(np.float32)

    tex = Image.new("RGBA", (32, 32), uniform_rgb)
    import io

    tex_buf = io.BytesIO()
    tex.save(tex_buf, format="PNG")
    tex_bytes = tex_buf.getvalue()

    def pad4(b: bytes) -> bytes:
        rem = len(b) % 4
        return b + (b"\x00" * (4 - rem) if rem else b"")

    pos_b = verts.tobytes()
    uv_b = uvs.tobytes()
    nrm_b = nrms.tobytes()
    idx_b = tris.tobytes()
    off0 = 0
    off1 = off0 + len(pos_b)
    off2 = off1 + len(uv_b)
    off3 = off2 + len(nrm_b)
    off4 = off3 + len(idx_b)
    bin_raw = pad4(pos_b + uv_b + nrm_b + idx_b + tex_bytes)

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "TEXCOORD_0": 1, "NORMAL": 2},
                        "indices": 3,
                        "material": 0,
                    }
                ]
            }
        ],
        "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, "roughnessFactor": 0.75}}],
        "textures": [{"source": 0}],
        "images": [{"bufferView": 4, "mimeType": "image/png"}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": off0, "byteLength": len(pos_b)},
            {"buffer": 0, "byteOffset": off1, "byteLength": len(uv_b)},
            {"buffer": 0, "byteOffset": off2, "byteLength": len(nrm_b)},
            {"buffer": 0, "byteOffset": off3, "byteLength": len(idx_b)},
            {"buffer": 0, "byteOffset": off4, "byteLength": len(tex_bytes)},
        ],
        "buffers": [{"byteLength": len(bin_raw)}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(verts), "type": "VEC3"},
            {"bufferView": 1, "componentType": 5126, "count": len(verts), "type": "VEC2"},
            {"bufferView": 2, "componentType": 5126, "count": len(verts), "type": "VEC3"},
            {"bufferView": 3, "componentType": 5125, "count": len(tris), "type": "SCALAR"},
        ],
    }
    json_b = json.dumps(gltf).encode("utf-8")
    rem_j = len(json_b) % 4
    if rem_j:
        json_b += b" " * (4 - rem_j)

    total_len = 12 + 8 + len(json_b) + 8 + len(bin_raw)
    glb = (
        struct.pack("<III", 0x46546C67, 2, total_len)
        + struct.pack("<II", len(json_b), 0x4E4F534A)
        + json_b
        + struct.pack("<II", len(bin_raw), 0x004E4942)
        + bin_raw
    )
    path.write_bytes(glb)


class TestRenderGlbTurntable061(unittest.TestCase):
    def test_load_and_render_unlit_36f_atlas(self):
        with tempfile.TemporaryDirectory(prefix="psy_glb_test_") as td:
            td_path = Path(td)
            glb_path = td_path / "cube.glb"
            out_dir = td_path / "plant_9001_video36"
            _make_textured_cube_glb(glb_path)

            mesh = rgt.load_glb_mesh(glb_path)
            self.assertEqual(len(mesh["pos"]), 8)
            self.assertEqual(len(mesh["idx"]), 36)

            meta = rgt.build_glb_turntable_atlas(
                glb_path=glb_path,
                out_dir=out_dir,
                plant_id="plant_9001",
                display_name="测试仙人掌",
                label_ascii="TestCactus",
                plant_type="shrub",
                ssaa=1,
                published=False,
            )
            self.assertEqual(meta["frame_count"], 36)
            self.assertFalse(meta["published"])
            self.assertEqual(meta["render_mode"], "unlit_glb")
            self.assertEqual(meta["pivot_tracking"]["rx_amp_px"], 0.0)

            atlas_path = out_dir / "atlas_36.webp"
            self.assertTrue(atlas_path.exists())
            with Image.open(atlas_path) as aim:
                self.assertEqual(aim.size, (1320, 1320))
                self.assertEqual(aim.mode, "RGBA")
                arr = np.asarray(aim)
                self.assertEqual(int(arr[0, 0, 3]), 0)
                self.assertGreater(int(arr[110, 110, 3]), 200)

    def test_studio_ao_lighting_enhances_contrast_without_rotation_flicker(self):
        with tempfile.TemporaryDirectory(prefix="psy_glb_studio_test_") as td:
            td_path = Path(td)
            glb_path = td_path / "ribbed.glb"
            _make_ribbed_sphere_glb(glb_path)
            mesh = rgt.load_glb_mesh(glb_path)

            unlit_rv = rgt.render_glb_view(mesh, yaw_deg=0.0, pitch_deg=14.0, size=220, light_strength=0.0, ao_strength=0.0)
            studio_rv = rgt.render_glb_view(mesh, yaw_deg=0.0, pitch_deg=14.0, size=220, light_strength=0.88, ao_strength=0.80)

            def fg_luma_std(rv: np.ndarray) -> float:
                m = rv[:, :, 3] > 200
                luma = 0.299 * rv[:, :, 0] + 0.587 * rv[:, :, 1] + 0.114 * rv[:, :, 2]
                return float(luma[m].std())

            # Uniform albedo has near-zero interior contrast unlit, while Studio + HBAO reveals ribs & grooves
            self.assertLess(fg_luma_std(unlit_rv), 1.0)
            self.assertGreater(fg_luma_std(studio_rv), 10.0)

            out_dir = td_path / "plant_9002_video36"
            meta = rgt.build_glb_turntable_atlas(
                glb_path=glb_path,
                out_dir=out_dir,
                plant_id="plant_9002",
                display_name="测试棱球",
                label_ascii="TestRibbed",
                pitch_deg=14.0,
                light_strength=0.88,
                ao_strength=0.80,
                ssaa=1,
                published=False,
            )
            self.assertEqual(meta["render_mode"], "studio_ao_glb")
            with Image.open(out_dir / "atlas_36.webp") as aim:
                arr = np.asarray(aim)
                self.assertEqual(int(arr[0, 0, 3]), 0)
                frame_means = []
                for i in range(36):
                    r, c = divmod(i, 6)
                    cell = arr[r * 220 : (r + 1) * 220, c * 220 : (c + 1) * 220]
                    m = cell[:, :, 3] > 200
                    luma = 0.299 * cell[:, :, 0] + 0.587 * cell[:, :, 1] + 0.114 * cell[:, :, 2]
                    frame_means.append(float(luma[m].mean()))
                self.assertLess(float(np.std(frame_means)), 2.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
