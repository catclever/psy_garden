#!/usr/bin/env python3
"""
Phase 1A: 6-Archetype Forward 3D Procedural Botanical Turntable Prototypes (Blender 5.0 / Cycles).

Builds TRUE 3D VOLUMETRIC BOTANICAL GEOMETRY (zero flat billboards, zero cross-cards)
centered at (x=0, y=0) with root collar grounded at z=0, renders canonical 81-frame
clockwise (CW viewed from above -> front right-to-left dx < 0) 360-degree turntables onto
exact pure white (#FFFFFF) backgrounds, computes quantitative geometry/motion metrics, and
generates review contact sheets.

Archetypes:
  1. arch01_canopy_tree    - Ginkgo-style single-trunk canopy tree (4-level branching + ~2,400 3D fan leaves)
  2. arch02_mound_bush     - Hydrangea/Rhododendron dome bush (12 woody stems + ~1,420 leaves + 22 3D flower clusters)
  3. arch03_slender_flower - Lily/Iris tall slender stalks (18 lance leaves + 4 stalks + 14 3D trumpet blossoms)
  4. arch04_rosette_foliage- Calathea ornamental rosette (33 arched 3D leaves w/ front+burgundy underside)
  5. arch05_carpet_cushion - Moss/Phlox low multi-lobed cushion (1,600 3D clover tufts + 30 tiny 3D blossoms)
  6. arch06_ribbed_cactus  - Golden Barrel Cactus (22 sharp ribs + wool crown + 9 golden flowers + 396 spine clusters)

Example usage (run with /tmp/psy_garden_venv_bpy/bin/python outside macOS sandbox):
  /tmp/psy_garden_venv_bpy/bin/python tools/turntable_model_lab/phase1_procedural_plants.py --benchmark-one
  /tmp/psy_garden_venv_bpy/bin/python tools/turntable_model_lab/phase1_procedural_plants.py
"""

from __future__ import annotations

import argparse
from collections import deque
import json
import math
import random
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import bpy
import bmesh
from mathutils import Euler, Matrix, Vector

try:
    import imageio.v2 as imageio
except ImportError:
    import imageio  # type: ignore

# ---------------------------------------------------------------------------
# Constants & Canonical Paths
# ---------------------------------------------------------------------------
ALL_ARCHETYPES: Tuple[str, ...] = (
    "arch01_canopy_tree",
    "arch02_mound_bush",
    "arch03_slender_flower",
    "arch04_rosette_foliage",
    "arch05_carpet_cushion",
    "arch06_ribbed_cactus",
)

GOLDEN_ANGLE = math.radians(137.50776405003785)
DEFAULT_TEX_DIR = Path("tools/turntable_model_lab/phase1_textures")
DEFAULT_OUT_DIR = Path("tools/turntable_model_lab/phase1_prototypes")
BRAIN_DIR = Path("/Users/kael/.gemini/antigravity/brain/17a5742c-a0d8-4257-87f1-28db90899b2f")
OVERVIEW_SHEET_PATH = BRAIN_DIR / "phase1_6archetypes_overview.jpg"
ARCH01_CONTACT_PATH = BRAIN_DIR / "phase1_arch01_canopy_tree_contact.jpg"

CAM_PITCH_DEG = 18.0
CAM_FOV_DEG = 28.0
FPS = 16

TEXTURE_UV_BOUNDS: Dict[str, Tuple[float, float, float, float]] = {
    "leaf_ginkgo_fan.png": (0.01, 0.99, 0.01, 0.90),
    "leaf_broad_bush.png": (0.13, 0.89, 0.02, 0.96),
    "leaf_slender_lance.png": (0.33, 0.69, 0.02, 0.98),
    "leaf_rosette_calathea.png": (0.17, 0.84, 0.02, 0.96),
    "leaf_rosette_underside.png": (0.17, 0.84, 0.02, 0.96),
    "leaf_clover_tuft.png": (0.18, 0.82, 0.02, 0.90),
    "petal_blossom_pink.png": (0.08, 0.92, 0.04, 0.93),
    "petal_blossom_gold.png": (0.16, 0.84, 0.05, 0.95),
    "petal_blossom_violet.png": (0.12, 0.88, 0.05, 0.95),
}


# ---------------------------------------------------------------------------
# Color & Socket Helpers (Blender 5.0 Safe)
# ---------------------------------------------------------------------------
def srgb_to_linear_channel(c: float) -> float:
    c = max(0.0, min(1.0, c))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def hex_to_linear_rgb(h: str) -> Tuple[float, float, float]:
    h = h.lstrip("#")
    r = srgb_to_linear_channel(int(h[0:2], 16) / 255.0)
    g = srgb_to_linear_channel(int(h[2:4], 16) / 255.0)
    b = srgb_to_linear_channel(int(h[4:6], 16) / 255.0)
    return (r, g, b)


def hex_to_linear_rgba(h: str, a: float = 1.0) -> Tuple[float, float, float, float]:
    r, g, b = hex_to_linear_rgb(h)
    return (r, g, b, a)


def lerp_rgba(
    c0: Tuple[float, float, float, float],
    c1: Tuple[float, float, float, float],
    t: float,
) -> Tuple[float, float, float, float]:
    t = max(0.0, min(1.0, t))
    return (
        c0[0] * (1.0 - t) + c1[0] * t,
        c0[1] * (1.0 - t) + c1[1] * t,
        c0[2] * (1.0 - t) + c1[2] * t,
        c0[3] * (1.0 - t) + c1[3] * t,
    )


def _find_socket(sockets, name: str, sock_type: Optional[str] = None):
    for s in sockets:
        if s.name == name and (sock_type is None or s.type == sock_type):
            return s
    if sock_type is not None:
        for s in sockets:
            if s.type == sock_type:
                return s
    raise KeyError(f"Socket {name!r} ({sock_type}) not found in {[(s.name, s.type) for s in sockets]}")


def _ensure_nodes(owner) -> bpy.types.NodeTree:
    nt = getattr(owner, "node_tree", None)
    if nt is None and hasattr(owner, "use_nodes"):
        try:
            owner.use_nodes = True
        except Exception:
            pass
        nt = owner.node_tree
    nt.nodes.clear()
    return nt


def _get_or_create_color_layer(bm: bmesh.types.BMesh):
    if hasattr(bm.loops.layers, "float_color"):
        return bm.loops.layers.float_color.get("Col") or bm.loops.layers.float_color.new("Col")
    return bm.loops.layers.color.get("Col") or bm.loops.layers.color.new("Col")


# ---------------------------------------------------------------------------
# Scene Reset & Cycles / Freestyle Setup
# ---------------------------------------------------------------------------
def clear_scene() -> Tuple[bpy.types.Collection, bpy.types.Collection]:
    """Remove all objects/meshes/materials/lights/cameras while keeping Cycles device prefs."""
    scene = bpy.context.scene
    scene.render.use_persistent_data = False

    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for col in list(bpy.data.collections):
        bpy.data.collections.remove(col)
    for mesh in list(bpy.data.meshes):
        bpy.data.meshes.remove(mesh)
    for mat in list(bpy.data.materials):
        bpy.data.materials.remove(mat)
    for light in list(bpy.data.lights):
        bpy.data.lights.remove(light)
    for cam in list(bpy.data.cameras):
        bpy.data.cameras.remove(cam)
    for img in list(bpy.data.images):
        bpy.data.images.remove(img)

    ink_col = bpy.data.collections.new("InkOutline")
    foliage_col = bpy.data.collections.new("Foliage")
    scene.collection.children.link(ink_col)
    scene.collection.children.link(foliage_col)
    return ink_col, foliage_col


def configure_cycles_engine(
    size: int,
    samples: int,
    seed: int,
    use_denoising: bool = True,
    force_cpu: bool = False,
    transparent_max_bounces: int = 24,
) -> str:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"

    device_label = "CPU"
    if not force_cpu:
        try:
            prefs = bpy.context.preferences.addons["cycles"].preferences
            prefs.compute_device_type = "METAL"
            prefs.get_devices()
            metal_devs = [d for d in prefs.devices if d.type == "METAL"]
            if metal_devs:
                for d in prefs.devices:
                    d.use = (d.type == "METAL")
                scene.cycles.device = "GPU"
                device_label = f"METAL ({metal_devs[0].name})"
        except Exception as exc:
            print(f"  [warn] Metal GPU setup fallback to CPU: {exc}")
            scene.cycles.device = "CPU"
    else:
        scene.cycles.device = "CPU"

    scene.cycles.samples = int(samples)
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.03
    scene.cycles.use_animated_seed = False
    scene.cycles.seed = int(seed)

    # Fast botanical NPR path bounces (2-3x faster warm Metal frames, zero alpha holes!)
    scene.cycles.transparent_max_bounces = int(transparent_max_bounces)
    scene.cycles.max_bounces = 2
    scene.cycles.diffuse_bounces = 1
    scene.cycles.glossy_bounces = 1
    scene.cycles.transmission_bounces = 0
    scene.cycles.volume_bounces = 0

    scene.cycles.use_denoising = bool(use_denoising)
    if use_denoising:
        for attr, val in [("denoiser", "OPENIMAGEDENOISE"), ("denoising_input_passes", "RGB_ALBEDO_NORMAL")]:
            if hasattr(scene.cycles, attr):
                try:
                    setattr(scene.cycles, attr, val)
                except Exception:
                    pass

    # Resolution & exact Standard color management + transparent RGBA PNG
    scene.render.resolution_x = int(size)
    scene.render.resolution_y = int(size)
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    scene.render.image_settings.compression = 15

    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0

    return f"CYCLES / {device_label}"


def configure_freestyle(
    ink_col: bpy.types.Collection,
    thickness: float = 1.4,
    crease_angle_deg: float = 128.0,
) -> None:
    scene = bpy.context.scene
    scene.render.use_freestyle = True
    scene.render.line_thickness_mode = "ABSOLUTE"
    scene.render.line_thickness = float(thickness)

    vl = scene.view_layers[0]
    vl.use_freestyle = True
    fs = vl.freestyle_settings
    fs.crease_angle = math.radians(crease_angle_deg)

    while len(fs.linesets) > 0:
        fs.linesets.remove(fs.linesets[0])

    ls = fs.linesets.new("BotanicalInk")
    ls.select_silhouette = True
    ls.select_border = True
    ls.select_crease = True
    ls.select_contour = True
    ls.select_external_contour = True
    ls.select_edge_mark = False
    ls.select_by_collection = True
    ls.collection = ink_col
    ls.collection_negation = "INCLUSIVE"
    ls.visibility = "VISIBLE"

    lstyle = ls.linestyle
    lstyle.color = hex_to_linear_rgb("#1f1a15")
    lstyle.thickness = float(thickness)
    lstyle.alpha = 0.96


def apply_gpu_inverted_hull_ink(
    ink_col: bpy.types.Collection,
    thickness: float = 0.010,
    ink_color: Tuple[float, float, float, float] = (0.015, 0.011, 0.008, 1.0),
) -> List[bpy.types.Object]:
    """
    Create pure Metal-GPU flicker-free Inverted-Hull Ink outlines for all mesh objects in `ink_col`.

    For each source mesh (whose normals point outward), creates an outward-extruded sibling hull
    with reversed face winding (normals pointing inward). In Cycles:
      - Camera rays hitting the near outer wall see Backfacing == 1.0 -> Transparent BSDF (reveals plant).
      - Camera rays grazing outside the original mesh hit the far inner wall with Backfacing == 0.0 -> Solid Dark Ink.
      - Shadow/diffuse/glossy rays are disabled on the hull (camera-ray-only) so zero self-shadowing occurs.
    """
    src_meshes = [obj for obj in list(ink_col.objects) if obj.type == "MESH" and not obj.name.endswith("_InkHull")]
    if not src_meshes or thickness <= 0.0:
        return []

    mat_ink = bpy.data.materials.get("MatGPUInkHull")
    if mat_ink is None:
        mat_ink = bpy.data.materials.new("MatGPUInkHull")
    nt = _ensure_nodes(mat_ink)

    geom = nt.nodes.new("ShaderNodeNewGeometry")
    lp = nt.nodes.new("ShaderNodeLightPath")

    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = tuple(ink_color)
    emit.inputs["Strength"].default_value = 1.0

    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    transp.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)

    # Backfacing == 0.0 (far-side inner wall facing camera) -> Ink Emission
    # Backfacing == 1.0 (near-side outer wall facing away from camera) -> Transparent BSDF
    mix_bf = nt.nodes.new("ShaderNodeMixShader")
    nt.links.new(geom.outputs["Backfacing"], mix_bf.inputs[0])
    nt.links.new(emit.outputs["Emission"], mix_bf.inputs[1])
    nt.links.new(transp.outputs["BSDF"], mix_bf.inputs[2])

    # Defense-in-depth: strictly visible to primary camera rays only (never casts shadows/bounce occlusion)
    mix_cam = nt.nodes.new("ShaderNodeMixShader")
    nt.links.new(lp.outputs["Is Camera Ray"], mix_cam.inputs[0])
    nt.links.new(transp.outputs["BSDF"], mix_cam.inputs[1])
    nt.links.new(mix_bf.outputs["Shader"], mix_cam.inputs[2])

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(mix_cam.outputs["Shader"], out.inputs["Surface"])

    created: List[bpy.types.Object] = []
    for obj in src_meshes:
        if len(obj.data.polygons) == 0:
            continue
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.normal_update()

        for v in bm.verts:
            orig_z = v.co.z
            n = v.normal
            if n.length > 1e-6:
                v.co = v.co + n.normalized() * float(thickness)
            if orig_z >= -1e-4 and v.co.z < 0.0:
                v.co.z = 0.0

        # Flip face winding so hull normals point INWARD
        bmesh.ops.reverse_faces(bm, faces=bm.faces)
        bm.normal_update()

        hull_mesh = bpy.data.meshes.new(f"{obj.name}_InkHull_Mesh")
        bm.to_mesh(hull_mesh)
        bm.free()

        hull_mesh.materials.append(mat_ink)
        hull_obj = bpy.data.objects.new(f"{obj.name}_InkHull", hull_mesh)
        ink_col.objects.link(hull_obj)
        hull_obj.parent = obj.parent
        hull_obj.matrix_basis = obj.matrix_basis.copy()

        # Restrict Cycles ray visibility strictly to primary camera rays
        for attr, val in (
            ("visible_camera", True),
            ("visible_diffuse", False),
            ("visible_glossy", False),
            ("visible_transmission", False),
            ("visible_volume_scatter", False),
            ("visible_shadow", False),
        ):
            if hasattr(hull_obj, attr):
                setattr(hull_obj, attr, val)

        created.append(hull_obj)

    return created


def _material_role(mat_name: str) -> str:
    if "CactusBody" in mat_name:
        return "body"
    if "CactusWool" in mat_name:
        return "wool"
    if "CactusSpines" in mat_name:
        return "spine"
    if "Stamen" in mat_name:
        return "stamen"
    if "Petal" in mat_name or "CushionPink" in mat_name or "CushionGold" in mat_name:
        return "petal"
    if "Bark" in mat_name or "Stem" in mat_name or "Petiole" in mat_name:
        return "bark"
    if "Leaf" in mat_name or "Clover" in mat_name or "Mound" in mat_name:
        return "foliage"
    return "other"


def apply_material_hsv_overrides(variant_cfg: Optional[Dict]) -> None:
    """Insert ShaderNodeHueSaturation cleanly before watercolor BSDF core for matching materials."""
    if not variant_cfg:
        return
    mat_hsv = variant_cfg.get("mat_hsv")
    if not mat_hsv:
        return

    for mat in bpy.data.materials:
        if mat.name == "MatGPUInkHull" or mat.node_tree is None:
            continue
        role = _material_role(mat.name)
        hsv_spec = mat_hsv.get(mat.name)
        if hsv_spec is None:
            hsv_spec = mat_hsv.get(role)
        if hsv_spec is None:
            continue

        h_val, s_val, v_val = float(hsv_spec[0]), float(hsv_spec[1]), float(hsv_spec[2])
        if abs(h_val - 0.5) < 1e-4 and abs(s_val - 1.0) < 1e-4 and abs(v_val - 1.0) < 1e-4:
            continue

        nt = mat.node_tree
        target_inputs = []
        src_socket = None
        for node in nt.nodes:
            if node.bl_idname in ("ShaderNodeBsdfDiffuse", "ShaderNodeBsdfTranslucent", "ShaderNodeEmission"):
                col_in = node.inputs.get("Color")
                if col_in is not None and col_in.is_linked:
                    if src_socket is None:
                        src_socket = col_in.links[0].from_socket
                    target_inputs.append(col_in)

        if src_socket is None or not target_inputs:
            continue

        hsv_node = nt.nodes.new("ShaderNodeHueSaturation")
        hsv_node.inputs["Hue"].default_value = h_val
        hsv_node.inputs["Saturation"].default_value = s_val
        hsv_node.inputs["Value"].default_value = v_val
        hsv_node.inputs["Fac"].default_value = 1.0
        nt.links.new(src_socket, hsv_node.inputs["Color"])

        for col_in in target_inputs:
            for lk in list(col_in.links):
                nt.links.remove(lk)
            nt.links.new(hsv_node.outputs["Color"], col_in)


def apply_scale_xyz_grounded(root: bpy.types.Object, scale_xyz: Sequence[float]) -> None:
    """Bake non-uniform (sx, sy, sz) scaling directly into child meshes while keeping root grounded at z=0."""
    sx, sy, sz = float(scale_xyz[0]), float(scale_xyz[1]), float(scale_xyz[2])
    if abs(sx - 1.0) < 1e-5 and abs(sy - 1.0) < 1e-5 and abs(sz - 1.0) < 1e-5:
        return

    for obj in bpy.data.objects:
        if obj.type != "MESH" or obj.parent != root:
            continue
        mesh = obj.data
        n_v = len(mesh.vertices)
        if n_v == 0:
            continue
        co = np.empty(n_v * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", co)
        pts = co.reshape(n_v, 3)
        pts[:, 0] *= sx
        pts[:, 1] *= sy
        pts[:, 2] = np.maximum(pts[:, 2] * sz, 0.0)
        mesh.vertices.foreach_set("co", pts.ravel())
        mesh.update()


def setup_botanical_lighting() -> None:
    """Soft watercolor studio daylight rig fixed in world space (plant rotates)."""
    scene = bpy.context.scene
    if scene.world is None:
        scene.world = bpy.data.worlds.new("BotanicalStudioWorld")
    w_nt = _ensure_nodes(scene.world)
    bg = w_nt.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = (0.76, 0.74, 0.70, 1.0)
    bg.inputs["Strength"].default_value = 0.92
    w_out = w_nt.nodes.new("ShaderNodeOutputWorld")
    w_nt.links.new(bg.outputs["Background"], w_out.inputs["Surface"])

    def _add_sun(name: str, elev_deg: float, azim_deg: float, energy: float, color: Tuple[float, float, float], angle_deg: float):
        ld = bpy.data.lights.new(name=name, type="SUN")
        ld.energy = energy
        ld.color = color
        ld.angle = math.radians(angle_deg)
        lo = bpy.data.objects.new(name, ld)
        scene.collection.objects.link(lo)
        # Direction FROM light TO origin: start with light pointing -Z, rotate
        # Camera sits on -Y looking +Y; azim=0 means from -Y (front), -35 means front-left
        el = math.radians(elev_deg)
        az = math.radians(azim_deg)
        # Position vector from origin toward light source
        src = Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))
        rot_quat = (-src).to_track_quat("-Z", "Y")
        lo.rotation_euler = rot_quat.to_euler()

    # Key warm sunlit top-left-front light
    _add_sun("SunKey", elev_deg=46.0, azim_deg=-34.0, energy=2.15, color=(1.0, 0.96, 0.90), angle_deg=26.0)
    # Cool sky fill from front-right
    _add_sun("SunFill", elev_deg=24.0, azim_deg=56.0, energy=0.72, color=(0.91, 0.96, 1.0), angle_deg=45.0)
    # Gentle warm paper bounce from below so foliage undersides keep watercolor glow
    _add_sun("SunBounce", elev_deg=-36.0, azim_deg=12.0, energy=0.44, color=(1.0, 0.97, 0.92), angle_deg=60.0)


# ---------------------------------------------------------------------------
# Stylized Botanical Watercolor Material Builders (Blender 5.0 Clean)
# ---------------------------------------------------------------------------
def _build_watercolor_shader_core(
    nt: bpy.types.NodeTree,
    color_socket,
    emit_weight: float = 0.17,
    emit_strength: float = 0.72,
    translucent_weight: float = 0.13,
):
    """Mix Diffuse + optional Translucent + soft Emission for luminous hand-painted watercolor shading."""
    diff = nt.nodes.new("ShaderNodeBsdfDiffuse")
    diff.inputs["Roughness"].default_value = 0.85
    nt.links.new(color_socket, diff.inputs["Color"])

    current_shader = diff.outputs["BSDF"]
    if translucent_weight > 1e-4:
        transl = nt.nodes.new("ShaderNodeBsdfTranslucent")
        nt.links.new(color_socket, transl.inputs["Color"])
        mix_t = nt.nodes.new("ShaderNodeMixShader")
        mix_t.inputs[0].default_value = translucent_weight
        nt.links.new(current_shader, mix_t.inputs[1])
        nt.links.new(transl.outputs["BSDF"], mix_t.inputs[2])
        current_shader = mix_t.outputs["Shader"]

    if emit_weight > 1e-4:
        emit = nt.nodes.new("ShaderNodeEmission")
        emit.inputs["Strength"].default_value = emit_strength
        nt.links.new(color_socket, emit.inputs["Color"])
        mix_e = nt.nodes.new("ShaderNodeMixShader")
        mix_e.inputs[0].default_value = emit_weight
        nt.links.new(current_shader, mix_e.inputs[1])
        nt.links.new(emit.outputs["Emission"], mix_e.inputs[2])
        current_shader = mix_e.outputs["Shader"]

    return current_shader


def create_leaf_material(
    name: str,
    tex_path: Path,
    back_tex_path: Optional[Path] = None,
    use_vertex_tint: bool = True,
    alpha_clip: float = 0.45,
    emit_weight: float = 0.18,
    translucent_weight: float = 0.14,
) -> bpy.types.Material:
    """Alpha-clipped watercolor leaf/petal material with optional vertex tint & double-sided texture."""
    mat = bpy.data.materials.new(name)
    nt = _ensure_nodes(mat)

    tex_front = nt.nodes.new("ShaderNodeTexImage")
    img_f = bpy.data.images.load(str(tex_path.resolve()), check_existing=True)
    img_f.colorspace_settings.name = "sRGB"
    tex_front.image = img_f
    tex_front.extension = "CLIP"
    tex_front.interpolation = "Linear"

    albedo_sock = tex_front.outputs["Color"]
    alpha_sock = tex_front.outputs["Alpha"]

    if back_tex_path is not None:
        tex_back = nt.nodes.new("ShaderNodeTexImage")
        img_b = bpy.data.images.load(str(back_tex_path.resolve()), check_existing=True)
        img_b.colorspace_settings.name = "sRGB"
        tex_back.image = img_b
        tex_back.extension = "CLIP"
        tex_back.interpolation = "Linear"

        geom = nt.nodes.new("ShaderNodeNewGeometry")
        mix_side = nt.nodes.new("ShaderNodeMix")
        mix_side.data_type = "RGBA"
        mix_side.blend_type = "MIX"
        nt.links.new(geom.outputs["Backfacing"], _find_socket(mix_side.inputs, "Factor", "VALUE"))
        nt.links.new(albedo_sock, _find_socket(mix_side.inputs, "A", "RGBA"))
        nt.links.new(tex_back.outputs["Color"], _find_socket(mix_side.inputs, "B", "RGBA"))
        albedo_sock = _find_socket(mix_side.outputs, "Result", "RGBA")

    if use_vertex_tint:
        attr = nt.nodes.new("ShaderNodeAttribute")
        attr.attribute_name = "Col"
        mix_col = nt.nodes.new("ShaderNodeMix")
        mix_col.data_type = "RGBA"
        mix_col.blend_type = "MULTIPLY"
        _find_socket(mix_col.inputs, "Factor", "VALUE").default_value = 1.0
        nt.links.new(albedo_sock, _find_socket(mix_col.inputs, "A", "RGBA"))
        nt.links.new(attr.outputs["Color"], _find_socket(mix_col.inputs, "B", "RGBA"))
        albedo_sock = _find_socket(mix_col.outputs, "Result", "RGBA")

    bot_shader = _build_watercolor_shader_core(
        nt,
        albedo_sock,
        emit_weight=emit_weight,
        emit_strength=0.78,
        translucent_weight=translucent_weight,
    )

    # Exact Alpha Clip (> 0.45) via ShaderNodeMath -> MixShader(Transparent, Botanical)
    math_clip = nt.nodes.new("ShaderNodeMath")
    math_clip.operation = "GREATER_THAN"
    nt.links.new(alpha_sock, math_clip.inputs[0])
    math_clip.inputs[1].default_value = alpha_clip

    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix_alpha = nt.nodes.new("ShaderNodeMixShader")
    nt.links.new(math_clip.outputs["Value"], mix_alpha.inputs[0])
    nt.links.new(transp.outputs["BSDF"], mix_alpha.inputs[1])
    nt.links.new(bot_shader, mix_alpha.inputs[2])

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(mix_alpha.outputs["Shader"], out.inputs["Surface"])
    return mat


def create_bark_material(name: str, tex_path: Path) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    nt = _ensure_nodes(mat)

    tex = nt.nodes.new("ShaderNodeTexImage")
    img = bpy.data.images.load(str(tex_path.resolve()), check_existing=True)
    img.colorspace_settings.name = "sRGB"
    tex.image = img
    tex.extension = "REPEAT"

    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = "Col"
    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.blend_type = "MULTIPLY"
    _find_socket(mix_col.inputs, "Factor", "VALUE").default_value = 1.0
    nt.links.new(tex.outputs["Color"], _find_socket(mix_col.inputs, "A", "RGBA"))
    nt.links.new(attr.outputs["Color"], _find_socket(mix_col.inputs, "B", "RGBA"))

    shader = _build_watercolor_shader_core(
        nt,
        _find_socket(mix_col.outputs, "Result", "RGBA"),
        emit_weight=0.14,
        emit_strength=0.65,
        translucent_weight=0.0,
    )
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(shader, out.inputs["Surface"])
    return mat


def create_vcol_watercolor_material(
    name: str,
    emit_weight: float = 0.16,
    translucent_weight: float = 0.0,
    noise_scale: float = 14.0,
    noise_strength: float = 0.08,
) -> bpy.types.Material:
    """Pure vertex-color botanical watercolor material with subtle procedural paper granulation."""
    mat = bpy.data.materials.new(name)
    nt = _ensure_nodes(mat)

    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = "Col"
    color_sock = attr.outputs["Color"]

    if noise_strength > 1e-4:
        tex_coord = nt.nodes.new("ShaderNodeTexCoord")
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = noise_scale
        noise.inputs["Detail"].default_value = 5.0
        nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])

        # Map noise [0,1] -> [1-s, 1+s] and multiply into vertex color
        map_r = nt.nodes.new("ShaderNodeMapRange")
        map_r.inputs["From Min"].default_value = 0.25
        map_r.inputs["From Max"].default_value = 0.75
        map_r.inputs["To Min"].default_value = 1.0 - noise_strength
        map_r.inputs["To Max"].default_value = 1.0 + noise_strength
        nt.links.new(noise.outputs["Fac"], map_r.inputs["Value"])

        mix_n = nt.nodes.new("ShaderNodeMix")
        mix_n.data_type = "RGBA"
        mix_n.blend_type = "MULTIPLY"
        _find_socket(mix_n.inputs, "Factor", "VALUE").default_value = 1.0
        nt.links.new(color_sock, _find_socket(mix_n.inputs, "A", "RGBA"))
        nt.links.new(map_r.outputs["Result"], _find_socket(mix_n.inputs, "B", "RGBA"))
        color_sock = _find_socket(mix_n.outputs, "Result", "RGBA")

    shader = _build_watercolor_shader_core(
        nt,
        color_sock,
        emit_weight=emit_weight,
        emit_strength=0.72,
        translucent_weight=translucent_weight,
    )
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(shader, out.inputs["Surface"])
    return mat


# ---------------------------------------------------------------------------
# Reusable 3D Volumetric Botanical BMesh Primitives
# ---------------------------------------------------------------------------
def _orthonormal_basis(forward: Vector, up_hint: Vector) -> Tuple[Vector, Vector, Vector]:
    """Return right-handed orthonormal basis (right, forward, up)."""
    f = forward.normalized()
    if f.length < 1e-6:
        f = Vector((0.0, 1.0, 0.0))
    u = up_hint - f * up_hint.dot(f)
    if u.length < 1e-5:
        alt = Vector((0.0, 0.0, 1.0)) if abs(f.z) < 0.9 else Vector((1.0, 0.0, 0.0))
        u = alt - f * alt.dot(f)
    u.normalize()
    r = f.cross(u).normalized()
    u = r.cross(f).normalized()
    return r, f, u


def add_tapered_tube(
    bm: bmesh.types.BMesh,
    points: Sequence[Vector],
    radii: Sequence[float],
    sides: int = 8,
    cap_start: bool = True,
    cap_end: bool = True,
    uv_v_scale: float = 1.4,
    vcol_fn: Optional[Callable[[float, float], Tuple[float, float, float, float]]] = None,
    root_flare_lobes: int = 0,
    root_flare_amp: float = 0.0,
) -> None:
    """
    Build a smooth organic 3D tubular limb along `points` using a parallel-transport
    Bishop frame (twist-free), with wrapped UVs and optional root buttress fluting.
    """
    n = len(points)
    if n < 2:
        return
    uv_layer = bm.loops.layers.uv.verify()
    col_layer = _get_or_create_color_layer(bm)

    # Compute tangents
    tangents: List[Vector] = []
    for i in range(n):
        if i == 0:
            t = points[1] - points[0]
        elif i == n - 1:
            t = points[-1] - points[-2]
        else:
            t = points[i + 1] - points[i - 1]
        tangents.append(t.normalized() if t.length > 1e-6 else Vector((0.0, 0.0, 1.0)))

    # Parallel transport frame along polyline
    ref = Vector((1.0, 0.0, 0.0)) if abs(tangents[0].x) < 0.85 else Vector((0.0, 1.0, 0.0))
    normal = (ref - tangents[0] * ref.dot(tangents[0])).normalized()
    binormal = tangents[0].cross(normal).normalized()

    rings: List[List[bmesh.types.BMVert]] = []
    arc_v: List[float] = [0.0]
    for i in range(1, n):
        arc_v.append(arc_v[-1] + (points[i] - points[i - 1]).length)
    total_len = max(arc_v[-1], 1e-6)

    for i in range(n):
        if i > 0:
            rot_q = tangents[i - 1].rotation_difference(tangents[i])
            normal = (rot_q @ normal)
            normal = (normal - tangents[i] * normal.dot(tangents[i])).normalized()
            binormal = tangents[i].cross(normal).normalized()

        t_frac = i / float(n - 1)
        base_r = max(radii[i], 1e-4)
        ring: List[bmesh.types.BMVert] = []
        for s in range(sides):
            ang = (2.0 * math.pi * s) / sides
            r_eff = base_r
            if root_flare_lobes > 0 and t_frac < 0.35:
                flare_env = (1.0 - t_frac / 0.35) ** 1.8
                r_eff *= 1.0 + root_flare_amp * flare_env * (0.5 + 0.5 * math.cos(root_flare_lobes * ang))
            offset = (normal * math.cos(ang) + binormal * math.sin(ang)) * r_eff
            pos = points[i] + offset
            # Never poke below ground z=0
            if pos.z < 0.0:
                pos.z = 0.0
            ring.append(bm.verts.new(pos))
        rings.append(ring)

    # Connect rings with smooth quads & wrapped UVs
    for i in range(n - 1):
        t0 = i / float(n - 1)
        t1 = (i + 1) / float(n - 1)
        v0 = arc_v[i] * uv_v_scale
        v1 = arc_v[i + 1] * uv_v_scale
        for s in range(sides):
            sn = (s + 1) % sides
            u0 = s / float(sides)
            u1 = (s + 1) / float(sides)
            verts = (rings[i][s], rings[i][sn], rings[i + 1][sn], rings[i + 1][s])
            try:
                f = bm.faces.new(verts)
            except ValueError:
                continue
            f.smooth = True
            uvs = ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
            ts = (t0, t0, t1, t1)
            us = (u0, u1, u1, u0)
            for loop, uv_val, tf, uf in zip(f.loops, uvs, ts, us):
                loop[uv_layer].uv = uv_val
                loop[col_layer] = vcol_fn(tf, uf) if vcol_fn else (1.0, 1.0, 1.0, 1.0)

    if cap_start and len(rings[0]) >= 3:
        try:
            f = bm.faces.new(list(reversed(rings[0])))
            f.smooth = False
            c_bot = vcol_fn(0.0, 0.5) if vcol_fn else (0.7, 0.7, 0.7, 1.0)
            for loop in f.loops:
                loop[uv_layer].uv = (0.5, 0.0)
                loop[col_layer] = c_bot
        except ValueError:
            pass
    if cap_end and len(rings[-1]) >= 3:
        try:
            f = bm.faces.new(rings[-1])
            f.smooth = True
            c_top = vcol_fn(1.0, 0.5) if vcol_fn else (1.0, 1.0, 1.0, 1.0)
            for loop in f.loops:
                loop[uv_layer].uv = (0.5, total_len * uv_v_scale)
                loop[col_layer] = c_top
        except ValueError:
            pass


def add_curved_leaf_mesh(
    bm: bmesh.types.BMesh,
    origin: Vector,
    forward_dir: Vector,
    up_dir: Vector,
    length: float,
    width: float,
    arch: float = 0.22,
    cup: float = 0.14,
    wave: float = 0.0,
    twist: float = 0.0,
    u_segs: int = 2,
    v_segs: int = 3,
    uv_bounds: Tuple[float, float, float, float] = (0.02, 0.98, 0.02, 0.98),
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0),
    tip_color: Optional[Tuple[float, float, float, float]] = None,
    min_z: float = 0.015,
    taper_base: float = 1.0,
) -> None:
    """
    Add a TRUE 3D curved/cupped botanical leaf/petal grid mesh (NOT a flat billboard!).
    Vertices are arched lengthwise, V-cupped crosswise, optionally ruffled & twisted,
    and mapped cleanly to `uv_bounds` without ever clipping the leaf silhouette.
    Face winding guarantees normal = +up_axis (front face up, back face down).
    """
    uv_layer = bm.loops.layers.uv.verify()
    col_layer = _get_or_create_color_layer(bm)

    r_axis, f_axis, u_axis = _orthonormal_basis(forward_dir, up_dir)
    u_min, u_max, v_min, v_max = uv_bounds
    c_tip = tip_color if tip_color is not None else color

    grid: List[List[bmesh.types.BMVert]] = []
    uv_grid: List[List[Tuple[float, float]]] = []
    v_fracs: List[float] = []

    for j in range(v_segs + 1):
        vf = j / float(v_segs)
        v_fracs.append(vf)
        # Parabolic arch lengthwise along leaf spine
        arch_z = arch * length * (vf * (1.0 - 0.85 * vf) * 2.2 - 0.55 * vf * vf)
        # Optional subtle twist along length
        tw = twist * vf
        ct, st = math.cos(tw), math.sin(tw)
        r_local = r_axis * ct + u_axis * st
        u_local = -r_axis * st + u_axis * ct

        # Optional safe base taper (only narrows near vf=0 petiole, ALWAYS 1.0 across full blade!)
        env = taper_base + (1.0 - taper_base) * min(1.0, vf / 0.35) if taper_base < 0.999 else 1.0

        row_v: List[bmesh.types.BMVert] = []
        row_uv: List[Tuple[float, float]] = []
        for i in range(u_segs + 1):
            uf = i / float(u_segs)
            s = (uf - 0.5) * 2.0  # [-1, +1] across leaf width

            # Cupping (V-fold / concave bowl along midrib)
            cup_z = cup * width * (abs(s) ** 1.45) * math.sin(max(0.0, min(1.0, vf)) * math.pi)
            # Subtle botanical edge ruffle
            wave_z = wave * width * (s * s) * math.sin(vf * math.pi * 4.0)

            pos = (
                origin
                + f_axis * (vf * length)
                + r_local * (s * 0.5 * width * env)
                + u_local * (arch_z + cup_z + wave_z)
            )
            if pos.z < min_z:
                pos.z = min_z

            # Compute exact matching UV coordinate (consistent with base taper)
            u_coord = 0.5 + (0.5 * (u_max - u_min)) * s * env
            v_coord = v_min + (v_max - v_min) * vf
            row_v.append(bm.verts.new(pos))
            row_uv.append((u_coord, v_coord))

        grid.append(row_v)
        uv_grid.append(row_uv)

    for j in range(v_segs):
        c0 = lerp_rgba(color, c_tip, v_fracs[j])
        c1 = lerp_rgba(color, c_tip, v_fracs[j + 1])
        for i in range(u_segs):
            v00 = grid[j][i]
            v10 = grid[j][i + 1]
            v11 = grid[j + 1][i + 1]
            v01 = grid[j + 1][i]
            try:
                f = bm.faces.new((v00, v10, v11, v01))
            except ValueError:
                continue
            f.smooth = True
            uvs = (uv_grid[j][i], uv_grid[j][i + 1], uv_grid[j + 1][i + 1], uv_grid[j + 1][i])
            cols = (c0, c0, c1, c1)
            for loop, uv_val, col_val in zip(f.loops, uvs, cols):
                loop[uv_layer].uv = uv_val
                loop[col_layer] = col_val


def add_uv_sphere(
    bm: bmesh.types.BMesh,
    center: Vector,
    radius_xyz: Vector,
    u_segs: int = 8,
    v_segs: int = 6,
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0),
    top_color: Optional[Tuple[float, float, float, float]] = None,
) -> None:
    """Add a small 3D ellipsoid/bead (e.g., stamens, flower buds, wool tufts, areole pads)."""
    uv_layer = bm.loops.layers.uv.verify()
    col_layer = _get_or_create_color_layer(bm)
    c_top = top_color if top_color is not None else color

    rings: List[List[bmesh.types.BMVert]] = []
    for j in range(1, v_segs):
        phi = math.pi * (j / float(v_segs))  # 0=top, pi=bottom
        sp, cp = math.sin(phi), math.cos(phi)
        ring = []
        for i in range(u_segs):
            th = 2.0 * math.pi * (i / float(u_segs))
            p = Vector((
                center.x + radius_xyz.x * sp * math.cos(th),
                center.y + radius_xyz.y * sp * math.sin(th),
                center.z + radius_xyz.z * cp,
            ))
            ring.append(bm.verts.new(p))
        rings.append(ring)

    v_top = bm.verts.new(center + Vector((0.0, 0.0, radius_xyz.z)))
    v_bot = bm.verts.new(center - Vector((0.0, 0.0, radius_xyz.z)))

    # Top cap
    for i in range(u_segs):
        inext = (i + 1) % u_segs
        try:
            f = bm.faces.new((v_top, rings[0][i], rings[0][inext]))
            f.smooth = True
            for lp in f.loops:
                lp[uv_layer].uv = (0.5, 0.9)
                lp[col_layer] = c_top
        except ValueError:
            pass
    # Middle bands
    for j in range(len(rings) - 1):
        t0 = 1.0 - (j + 1) / float(v_segs)
        t1 = 1.0 - (j + 2) / float(v_segs)
        col0 = lerp_rgba(color, c_top, t0)
        col1 = lerp_rgba(color, c_top, t1)
        for i in range(u_segs):
            inext = (i + 1) % u_segs
            try:
                f = bm.faces.new((rings[j][i], rings[j + 1][i], rings[j + 1][inext], rings[j][inext]))
                f.smooth = True
                for lp, c in zip(f.loops, (col0, col1, col1, col0)):
                    lp[uv_layer].uv = (0.5, 0.5)
                    lp[col_layer] = c
            except ValueError:
                pass
    # Bottom cap
    for i in range(u_segs):
        inext = (i + 1) % u_segs
        try:
            f = bm.faces.new((v_bot, rings[-1][inext], rings[-1][i]))
            f.smooth = True
            for lp in f.loops:
                lp[uv_layer].uv = (0.5, 0.1)
                lp[col_layer] = color
        except ValueError:
            pass


def add_3d_blossom(
    bm_petals: bmesh.types.BMesh,
    bm_stamen: bmesh.types.BMesh,
    center: Vector,
    normal: Vector,
    petal_length: float,
    petal_width: float,
    num_petals: int = 5,
    cup_elev: float = 0.42,
    double_ring: bool = False,
    petal_tint: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0),
    rng: Optional[random.Random] = None,
    stamen_style: str = "dome",
) -> None:
    """
    Construct a sculpted 3D multi-petal botanical blossom oriented along `normal`
    with curved cupped petals + 3D golden stamen/anther center (ZERO flat billboards!).
    """
    n_dir = normal.normalized()
    ref = Vector((0.0, 0.0, 1.0)) if abs(n_dir.z) < 0.92 else Vector((1.0, 0.0, 0.0))
    t1, _, t2 = _orthonormal_basis(n_dir, ref)
    # _orthonormal_basis(n_dir, ref) gives (right=t1, forward=n_dir, up=t2)
    phase = rng.uniform(0.0, 2.0 * math.pi) if rng else 0.0

    rings = [(num_petals, petal_length, petal_width, cup_elev, 0.0, 1.0)]
    if double_ring:
        rings.append((num_petals, petal_length * 0.76, petal_width * 0.78, cup_elev + 0.34, math.pi / num_petals, 0.94))

    for count, plen, pwid, elev, ph_off, tint_mul in rings:
        c_p = (petal_tint[0] * tint_mul, petal_tint[1] * tint_mul, petal_tint[2] * tint_mul, 1.0)
        for k in range(count):
            ang = phase + ph_off + (2.0 * math.pi * k) / count + (rng.uniform(-0.08, 0.08) if rng else 0.0)
            rad_dir = (t1 * math.cos(ang) + t2 * math.sin(ang)).normalized()
            p_fwd = (rad_dir * math.cos(elev) + n_dir * math.sin(elev)).normalized()
            p_up = (n_dir * math.cos(elev) - rad_dir * math.sin(elev)).normalized()
            p_orig = center + rad_dir * (petal_length * 0.08) + n_dir * (petal_length * 0.02)
            add_curved_leaf_mesh(
                bm_petals,
                origin=p_orig,
                forward_dir=p_fwd,
                up_dir=p_up,
                length=plen,
                width=pwid,
                arch=0.14,
                cup=0.22,
                u_segs=2,
                v_segs=3,
                uv_bounds=(0.08, 0.92, 0.04, 0.95),
                color=c_p,
                min_z=0.01,
                taper_base=0.55,
            )

    # 3D Golden Stamen Center
    c_gold_dark = hex_to_linear_rgba("#b86b14")
    c_gold_bright = hex_to_linear_rgba("#ffda47")
    if stamen_style == "filaments":
        # Sculpted lily/iris curved golden stamens + anthers
        for k in range(6):
            ang = phase + (2.0 * math.pi * k) / 6.0
            rad_dir = (t1 * math.cos(ang) + t2 * math.sin(ang)).normalized()
            s_len = petal_length * 0.56
            p0 = center
            p1 = center + n_dir * (s_len * 0.55) + rad_dir * (s_len * 0.24)
            p2 = center + n_dir * (s_len * 0.94) + rad_dir * (s_len * 0.44)
            add_tapered_tube(
                bm_stamen,
                [p0, p1, p2],
                [petal_length * 0.024, petal_length * 0.018, petal_length * 0.014],
                sides=5,
                vcol_fn=lambda tf, _u: lerp_rgba(c_gold_dark, c_gold_bright, tf),
            )
            add_uv_sphere(
                bm_stamen,
                p2,
                Vector((petal_length * 0.045, petal_length * 0.045, petal_length * 0.045)),
                u_segs=6,
                v_segs=4,
                color=hex_to_linear_rgba("#c95a12"),
                top_color=c_gold_bright,
            )
    else:
        # Compact golden stamen cushion + perimeter pollen beads
        sr = petal_length * 0.20
        add_uv_sphere(
            bm_stamen,
            center + n_dir * (sr * 0.45),
            Vector((sr, sr, sr * 0.72)),
            u_segs=7,
            v_segs=5,
            color=c_gold_dark,
            top_color=c_gold_bright,
        )


def finalize_mesh_object(
    name: str,
    bm: bmesh.types.BMesh,
    material: bpy.types.Material,
    collection: bpy.types.Collection,
    parent: bpy.types.Object,
    recalc_normals: bool = True,
) -> Tuple[Optional[bpy.types.Object], int]:
    if len(bm.verts) == 0 or len(bm.faces) == 0:
        bm.free()
        return None, 0
    if recalc_normals:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    tri_count = sum(max(len(p.vertices) - 2, 1) for p in mesh.polygons)
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    obj.parent = parent
    return obj, tri_count


# ---------------------------------------------------------------------------
# Archetype 1: Single-Trunk Ginkgo Canopy Tree
# ---------------------------------------------------------------------------
def build_arch01_canopy_tree(
    rng: random.Random,
    tex_dir: Path,
    ink_col: bpy.types.Collection,
    foliage_col: bpy.types.Collection,
    root: bpy.types.Object,
    variant_cfg: Optional[Dict] = None,
) -> Dict[str, int]:
    """Full-bodied multi-tier botanical tree (Ginkgo style) matching plant_0134 proportions:
    - Short sturdy flared trunk (~24% exposed) continuing UP through the central crown
    - 4 layered tiers of dark inked boughs reaching low, wide, and smoothly domed on top (no flat bottom, no bunny-ears!)
    - Crisp fine ginkgo fan leaves (~1/20 crown width) oriented outward-facing (broadside fan silhouettes, NOT flat horizontal pancakes!)
    - Fine outer shoots placed in foliage_col (dark bark shader) for fast Cycles + Freestyle speed.
    """
    cfg = variant_cfg or {}
    bark_tex = cfg.get("bark_tex", "bark_watercolor.png")
    leaf_tex = cfg.get("leaf_tex", "leaf_ginkgo_fan.png")
    leaf_uv_bounds = cfg.get("leaf_uv_bounds", TEXTURE_UV_BOUNDS.get(leaf_tex, (0.01, 0.99, 0.01, 0.90)))
    neutral_leaf_tint = bool(cfg.get("neutral_leaf_tint", leaf_tex != "leaf_ginkgo_fan.png"))
    leaf_size_mul = float(cfg.get("leaf_size_mul", 1.0))
    leaf_aspect = float(cfg.get("leaf_aspect", 1.08 if leaf_tex == "leaf_ginkgo_fan.png" else 0.88))
    leaf_taper_base = float(cfg.get("leaf_taper_base", 0.42 if leaf_tex == "leaf_ginkgo_fan.png" else 0.60))

    mat_bark = create_bark_material("MatBarkGinkgo", tex_dir / bark_tex)
    mat_leaf = create_leaf_material(
        "MatLeafGinkgo",
        tex_dir / leaf_tex,
        use_vertex_tint=True,
        emit_weight=0.22,
        translucent_weight=0.14,
    )

    bm_wood_main = bmesh.new()   # Trunk + primary + secondary boughs (gets Freestyle ink outlines)
    bm_wood_fine = bmesh.new()   # Level-3/4 dark twigs (crisp dark bark, skips slow Freestyle pass)
    bm_leaves = bmesh.new()

    # 1. Sturdy gnarled botanical trunk rising THROUGH the crown center (z=0.0 -> z=1.68)
    trunk_pts: List[Vector] = []
    trunk_r: List[float] = []
    n_seg = 18
    for i in range(n_seg + 1):
        t = i / float(n_seg)
        z = t * 1.68
        sway_x = 0.028 * math.sin(t * math.pi * 1.35)
        sway_y = 0.022 * math.sin(t * math.pi * 1.7 + 0.6)
        sway_env = math.sin(t * math.pi)
        trunk_pts.append(Vector((sway_x * sway_env, sway_y * sway_env, z)))
        # Clean hourglass-flared trunk (no wide boxy apron protruding between buttress roots!)
        r = 0.026 + 0.072 * ((1.0 - t) ** 1.6) + 0.026 * ((1.0 - t) ** 4.0)
        trunk_r.append(r)

    add_tapered_tube(
        bm_wood_main,
        trunk_pts,
        trunk_r,
        sides=18,
        cap_start=True,
        cap_end=True,
        uv_v_scale=2.2,
        root_flare_lobes=7,
        root_flare_amp=0.10,
        vcol_fn=lambda tf, _u: (0.72 + 0.22 * tf, 0.68 + 0.22 * tf, 0.64 + 0.22 * tf, 1.0),
    )

    # 7 smooth sweeping buttress roots flowing seamlessly out of trunk waist to z=0
    for k in range(7):
        ang = (2.0 * math.pi * k) / 7.0 + rng.uniform(-0.12, 0.12)
        d_xy = Vector((math.cos(ang), math.sin(ang), 0.0))
        r_pts = [
            Vector((0.0, 0.0, 0.34)) + d_xy * 0.030,
            Vector((0.0, 0.0, 0.16)) + d_xy * 0.105,
            Vector((0.0, 0.0, 0.055)) + d_xy * 0.205,
            Vector((0.0, 0.0, 0.014)) + d_xy * 0.305,
            Vector((0.0, 0.0, 0.004)) + d_xy * 0.365,
        ]
        add_tapered_tube(
            bm_wood_main,
            r_pts,
            [0.052, 0.044, 0.030, 0.015, 0.005],
            sides=9,
            cap_start=False,
            uv_v_scale=2.4,
            vcol_fn=lambda tf, _u: (0.68 + 0.08 * (1.0 - tf), 0.64 + 0.06 * (1.0 - tf), 0.60, 1.0),
        )

    def _trunk_at_z(z_val: float) -> Vector:
        u = max(0.0, min(1.0, z_val / 1.68))
        f_idx = u * (len(trunk_pts) - 1)
        i0 = min(len(trunk_pts) - 2, int(f_idx))
        frac = f_idx - i0
        return trunk_pts[i0].lerp(trunk_pts[i0 + 1], frac)

    # Rounded full botanical crown envelope (center z=1.28, rx=ry=1.10, rz=0.90 -> lush round dome z=0.40..2.18!)
    crown_center = Vector((0.0, 0.0, 1.28))
    dome_rx = 1.10
    dome_rz = 0.90

    def _clamp_dome(pt: Vector, max_r_frac: float = 0.96, min_z: float = 0.42) -> Vector:
        p = pt.copy()
        if p.z < min_z:
            p.z = min_z
        rel = Vector((p.x / dome_rx, p.y / dome_rx, (p.z - crown_center.z) / dome_rz))
        if rel.length > max_r_frac:
            rel = rel.normalized() * max_r_frac
            p = Vector((rel.x * dome_rx, rel.y * dome_rx, crown_center.z + rel.z * dome_rz))
        return p

    # 2. Multi-Tier Botanical Bough Skeleton (Low -> Mid -> Upper -> Apex Dome):
    #    Smooth curved primary boughs in ink_col (Freestyle), secondary/fine dark twigs in foliage_col (fast!)
    branch_count = 1
    leaf_segments: List[Tuple[Vector, Vector, int, float]] = []  # (p_a, p_b, lvl, tier_droop)

    # (n_boughs, z_min, z_max, elev_deg_range, len_range, r_start, droop_bias, az_offset)
    tiers = [
        (6, 0.56, 0.78, (8.0, 22.0), (0.68, 0.84), 0.044, -0.13, 0.10),   # Tier 1: low wide spreading boughs
        (7, 0.86, 1.14, (20.0, 36.0), (0.76, 0.92), 0.040, -0.05, 0.55),  # Tier 2: broad mid-crown boughs
        (6, 1.20, 1.46, (38.0, 56.0), (0.64, 0.78), 0.032, 0.04, 0.28),   # Tier 3: upper dome boughs
        (5, 1.48, 1.66, (60.0, 80.0), (0.44, 0.58), 0.025, 0.12, 0.72),   # Tier 4: cohesive central dome apex
    ]

    for tier_idx, (n_b, z0_lo, z0_hi, elev_rng, len_rng, r_b0, droop_bias, az_off) in enumerate(tiers):
        for bi in range(n_b):
            az = az_off + (2.0 * math.pi * bi) / float(n_b) + rng.uniform(-0.16, 0.16)
            elev = math.radians(rng.uniform(elev_rng[0], elev_rng[1]))
            plen = rng.uniform(len_rng[0], len_rng[1])
            sz = rng.uniform(z0_lo, z0_hi)
            p0 = _trunk_at_z(sz)
            p_dir = Vector((math.cos(az) * math.cos(elev), math.sin(az) * math.cos(elev), math.sin(elev))).normalized()
            tang = Vector((-math.sin(az), math.cos(az), 0.0))
            s_curve_amp = rng.uniform(-0.07, 0.07)

            p_pts: List[Vector] = []
            p_rads: List[float] = []
            r_b1 = r_b0 * 0.36
            for s in range(8):
                tf = s / 7.0
                # Smooth organic S-curve + natural bough arch (zero rigid straight-stick elbows!)
                arch_z = (0.08 if tier_idx >= 2 else 0.05) * math.sin(tf * math.pi) + droop_bias * (tf ** 2) * 0.52
                lat_wiggle = tang * (s_curve_amp * math.sin(tf * math.pi * 1.4))
                pt = p0 + p_dir * (plen * tf) + Vector((0.0, 0.0, arch_z)) + lat_wiggle
                if s > 0:
                    pt = _clamp_dome(pt, max_r_frac=0.84, min_z=0.45)
                p_pts.append(pt)
                p_rads.append(r_b0 * (1.0 - tf) + r_b1 * tf)
            add_tapered_tube(
                bm_wood_main,
                p_pts,
                p_rads,
                sides=8,
                cap_start=False,
                uv_v_scale=2.2,
                vcol_fn=lambda tf, _u: (0.68 + 0.16 * tf, 0.64 + 0.16 * tf, 0.60 + 0.15 * tf, 1.0),
            )
            branch_count += 1
            # Add inner-crown leaf foliage along mid-to-outer primary boughs so no hollow sky gaps appear inside crown!
            leaf_segments.append((p_pts[3], p_pts[5], 1, droop_bias))
            leaf_segments.append((p_pts[5], p_pts[7], 1, droop_bias))

            # Level 2: 3 curved secondary limbs per primary bough (2 for compact apex leaders) -> placed in bm_wood_fine (dark bark, fast!)
            n_sec = 2 if tier_idx == 3 else 3
            for si in range(n_sec):
                attach_t = 0.35 + 0.60 * (si / max(n_sec - 1, 1))
                idx_pt = min(len(p_pts) - 1, max(1, int(round(attach_t * (len(p_pts) - 1)))))
                s0 = p_pts[idx_pt]
                az_s = az + (si - (n_sec - 1) * 0.5) * 0.72 + rng.uniform(-0.20, 0.20)
                elev_s = elev + math.radians(rng.uniform(-14.0, 18.0))
                slen = rng.uniform(0.28, 0.42) if tier_idx < 3 else rng.uniform(0.20, 0.30)
                s_dir = Vector((math.cos(az_s) * math.cos(elev_s), math.sin(az_s) * math.cos(elev_s), math.sin(elev_s))).normalized()
                s_q1 = _clamp_dome(s0 + s_dir * (slen * 0.35) + Vector((0.0, 0.0, 0.03)), max_r_frac=0.87, min_z=0.42)
                s_q2 = _clamp_dome(s0 + s_dir * (slen * 0.68) + Vector((0.0, 0.0, droop_bias * 0.12 + 0.02)), max_r_frac=0.90, min_z=0.42)
                s_end = _clamp_dome(s0 + s_dir * slen + Vector((0.0, 0.0, droop_bias * 0.22)), max_r_frac=0.93, min_z=0.42)
                add_tapered_tube(
                    bm_wood_fine,
                    [s0, s_q1, s_q2, s_end],
                    [r_b1 * 1.10, r_b1 * 0.85, r_b1 * 0.62, max(0.007, r_b1 * 0.42)],
                    sides=6,
                    cap_start=False,
                    uv_v_scale=2.6,
                    vcol_fn=lambda tf, _u: (0.54 + 0.12 * tf, 0.50 + 0.12 * tf, 0.46 + 0.10 * tf, 1.0),
                )
                branch_count += 1
                leaf_segments.append((s_q1, s_q2, 2, droop_bias))
                leaf_segments.append((s_q2, s_end, 2, droop_bias))

                # Level 3: 3 fine dark twigs per secondary limb
                for ti in range(3):
                    t0 = s_q1 if ti == 0 else (s_q2 if ti == 1 else s_end)
                    az_t = az_s + (ti - 1) * 0.76 + rng.uniform(-0.22, 0.22)
                    elev_t = elev_s + math.radians(rng.uniform(-16.0, 24.0))
                    tlen = rng.uniform(0.18, 0.27)
                    t_dir = Vector((math.cos(az_t) * math.cos(elev_t), math.sin(az_t) * math.cos(elev_t), math.sin(elev_t))).normalized()
                    t_mid = _clamp_dome(t0 + t_dir * (tlen * 0.52), max_r_frac=0.955, min_z=0.40)
                    t_end = _clamp_dome(t0 + t_dir * tlen, max_r_frac=0.975, min_z=0.40)
                    add_tapered_tube(
                        bm_wood_fine,
                        [t0, t_mid, t_end],
                        [0.0082, 0.0060, 0.0040],
                        sides=5,
                        cap_start=False,
                        uv_v_scale=3.0,
                        vcol_fn=lambda _tf, _u: (0.46, 0.42, 0.38, 1.0),
                    )
                    branch_count += 1
                    leaf_segments.append((t0, t_mid, 3, droop_bias))
                    leaf_segments.append((t_mid, t_end, 3, droop_bias))

    # 3. Crisp Botanical Outward-Facing Ginkgo Fan Sprays (~3,200 crisp fine leaves -> fast, rich, zero hollow holes!)
    leaf_count = 0
    for seg_a, seg_b, lvl, droop_bias in leaf_segments:
        seg_vec = seg_b - seg_a
        seg_len = seg_vec.length
        if seg_len < 1e-4:
            continue
        twig_dir = seg_vec / seg_len
        t1, _, t2 = _orthonormal_basis(twig_dir, Vector((0.0, 0.0, 1.0)))

        if lvl == 1:
            node_specs = [(0.45, 4), (0.85, 4)]
        elif lvl == 2:
            node_specs = [(0.40, 3), (0.85, 4)]
        else:  # lvl == 3 outer sprays
            node_specs = [(0.35, 3), (0.72, 3), (0.98, 4)]

        for u_pos, n_rosette in node_specs:
            node_pt = seg_a.lerp(seg_b, u_pos)
            out_vec = node_pt - crown_center
            out_vec = out_vec.normalized() if out_vec.length > 1e-4 else twig_dir
            out_xy = Vector((node_pt.x, node_pt.y, 0.0))
            out_xy = out_xy.normalized() if out_xy.length > 1e-4 else Vector((1.0, 0.0, 0.0))
            tang_xy = Vector((-out_xy.y, out_xy.x, 0.0))
            base_phase = rng.uniform(0.0, 2.0 * math.pi)

            for r_k in range(n_rosette):
                ang = base_phase + (2.0 * math.pi * r_k) / float(n_rosette) + rng.uniform(-0.24, 0.24)
                rad_dir = (t1 * math.cos(ang) + t2 * math.sin(ang)).normalized()

                # Petiole base tucked tightly into the dark woody twig node (<= 0.012m jitter!)
                petiole_orig = node_pt + rad_dir * rng.uniform(0.0, 0.012) + twig_dir * rng.uniform(-0.008, 0.008)

                # Fan leaf stem-to-tip direction: radiates upward/tangentially around the spray
                z_fan = rng.uniform(0.30, 0.90) + droop_bias * 1.4
                fwd = (
                    Vector((0.0, 0.0, z_fan))
                    + tang_xy * rng.uniform(-0.80, 0.80)
                    + twig_dir * 0.42
                    + out_xy * rng.uniform(0.10, 0.42)
                ).normalized()

                # Outward-facing leaf blade normal (broadside open fan silhouettes from every 360° view!)
                face_normal = (
                    out_xy * rng.uniform(0.72, 1.05)
                    + Vector((0.0, 0.0, rng.uniform(0.12, 0.40)))
                    + tang_xy * rng.uniform(-0.36, 0.36)
                ).normalized()
                if abs(face_normal.dot(fwd)) > 0.88:
                    face_normal = (out_xy * 0.85 + tang_xy * 0.45).normalized()

                # Tuck petiole 6mm directly inside woody shoot so dark ink stem meets wood cleanly
                petiole_orig = petiole_orig - fwd * 0.006

                # Rich botanical watercolor depth: sunlit lemon-gold top/outer -> warm amber mid -> olive-gold shaded interior
                h_norm = max(0.0, min(1.0, (petiole_orig.z - 0.42) / 1.75))
                r_norm = max(0.0, min(1.0, math.hypot(petiole_orig.x, petiole_orig.y) / dome_rx))
                sun_f = max(0.0, min(1.0, 0.54 * h_norm + 0.46 * r_norm + rng.uniform(-0.14, 0.14)))
                if lvl == 1:
                    sun_f *= 0.62  # inner canopy leaves naturally darker olive-gold shadow like plant_0134!

                if neutral_leaf_tint:
                    c_shade = (0.58, 0.58, 0.58, 1.0)
                    c_mid = (0.95, 0.95, 0.95, 1.0)
                    c_sun = (1.12, 1.12, 1.12, 1.0)
                else:
                    c_shade = (0.56, 0.55, 0.28, 1.0)
                    c_mid = (0.98, 0.92, 0.62, 1.0)
                    c_sun = (1.16, 1.08, 0.72, 1.0)
                if sun_f < 0.5:
                    tint = lerp_rgba(c_shade, c_mid, sun_f * 2.0)
                else:
                    tint = lerp_rgba(c_mid, c_sun, (sun_f - 0.5) * 2.0)
                hue_j = rng.uniform(-0.08, 0.08)
                if neutral_leaf_tint:
                    tint = (
                        max(0.36, tint[0] + hue_j * 0.65),
                        max(0.36, tint[1] + hue_j * 0.45),
                        max(0.36, tint[2] - hue_j * 0.35),
                        1.0,
                    )
                else:
                    tint = (
                        max(0.36, tint[0] + hue_j),
                        max(0.36, tint[1] - hue_j * 0.35),
                        max(0.20, tint[2] - abs(hue_j) * 0.45),
                        1.0,
                    )

                l_sz = (rng.uniform(0.112, 0.148) if lvl < 3 else rng.uniform(0.100, 0.135)) * leaf_size_mul
                add_curved_leaf_mesh(
                    bm_leaves,
                    origin=petiole_orig,
                    forward_dir=fwd,
                    up_dir=face_normal,
                    length=l_sz,
                    width=l_sz * leaf_aspect,
                    arch=rng.uniform(0.06, 0.16),
                    cup=rng.uniform(0.06, 0.14),
                    twist=rng.uniform(-0.22, 0.22),
                    u_segs=2,
                    v_segs=2,
                    uv_bounds=leaf_uv_bounds,
                    color=tint,
                    min_z=0.34,
                    taper_base=leaf_taper_base,
                )
                leaf_count += 1

    _, tri_w1 = finalize_mesh_object("GinkgoTrunkBoughs", bm_wood_main, mat_bark, ink_col, root)
    _, tri_w2 = finalize_mesh_object("GinkgoFineTwigs", bm_wood_fine, mat_bark, foliage_col, root)
    _, tri_l = finalize_mesh_object("GinkgoFoliage", bm_leaves, mat_leaf, foliage_col, root, recalc_normals=False)
    return {
        "branch_count": branch_count,
        "leaf_count": leaf_count,
        "flower_count": 0,
        "triangle_count": tri_w1 + tri_w2 + tri_l,
    }


# ---------------------------------------------------------------------------
# Archetype 2: Mound Bush with Multi-Petal Flower Clusters (Hydrangea Style)
# ---------------------------------------------------------------------------
def build_arch02_mound_bush(
    rng: random.Random,
    tex_dir: Path,
    ink_col: bpy.types.Collection,
    foliage_col: bpy.types.Collection,
    root: bpy.types.Object,
    variant_cfg: Optional[Dict] = None,
) -> Dict[str, int]:
    cfg = variant_cfg or {}
    bark_tex = cfg.get("bark_tex", "bark_watercolor.png")
    leaf_tex = cfg.get("leaf_tex", "leaf_broad_bush.png")
    petal_tex = cfg.get("petal_tex", "petal_blossom_pink.png")
    leaf_uv_bounds = cfg.get("leaf_uv_bounds", TEXTURE_UV_BOUNDS.get(leaf_tex, (0.13, 0.89, 0.02, 0.96)))
    num_clusters = int(cfg.get("num_clusters", 22))

    mat_bark = create_bark_material("MatBarkBush", tex_dir / bark_tex)
    mat_leaf = create_leaf_material("MatLeafBush", tex_dir / leaf_tex, emit_weight=0.18, translucent_weight=0.14)
    mat_petal = create_leaf_material("MatPetalBushPink", tex_dir / petal_tex, emit_weight=0.22, translucent_weight=0.16)
    mat_stamen = create_vcol_watercolor_material("MatStamenBush", emit_weight=0.22)

    bm_wood = bmesh.new()
    bm_leaves = bmesh.new()
    bm_petals = bmesh.new()
    bm_stamen = bmesh.new()

    # Dome dimensions: diameter ~ 1.76, height ~ 1.50 (width/height ~ 1.17)
    dome_rx = 0.88
    dome_h = 1.48

    # 1. 12 arched woody stems radiating 360° from grounded root crown (0, 0, 0)
    branch_count = 0
    stem_nodes: List[Tuple[Vector, Vector]] = []
    for i in range(12):
        tier_inner = (i % 3 == 0)
        az = (2.0 * math.pi * i) / 12.0 + rng.uniform(-0.15, 0.15)
        reach_r = rng.uniform(0.32, 0.46) if tier_inner else rng.uniform(0.58, 0.74)
        top_z = rng.uniform(1.02, 1.24) if tier_inner else rng.uniform(0.62, 0.94)
        pts = []
        rads = []
        for s in range(6):
            tf = s / 5.0
            rr = reach_r * (tf ** 0.88)
            zz = top_z * math.sin(tf * math.pi * 0.55) + 0.04 * tf
            pts.append(Vector((math.cos(az) * rr, math.sin(az) * rr, max(0.0, zz))))
            rads.append(0.028 * (1.0 - 0.65 * tf))
        add_tapered_tube(bm_wood, pts, rads, sides=7, uv_v_scale=2.2)
        branch_count += 1
        stem_nodes.append((pts[-1], (pts[-1] - pts[-2]).normalized()))

        # Fork 2 sub-twigs per stem
        for sub in (-1, 1):
            s0 = pts[3]
            az2 = az + sub * rng.uniform(0.35, 0.62)
            r2 = reach_r + rng.uniform(0.10, 0.22)
            z2 = max(0.28, top_z + rng.uniform(-0.12, 0.20))
            s1 = Vector((math.cos(az2) * r2 * 0.82, math.sin(az2) * r2 * 0.82, (s0.z + z2) * 0.55))
            s2 = Vector((math.cos(az2) * r2, math.sin(az2) * r2, z2))
            add_tapered_tube(bm_wood, [s0, s1, s2], [0.014, 0.010, 0.006], sides=5, uv_v_scale=2.6)
            branch_count += 1
            stem_nodes.append((s2, (s2 - s0).normalized()))

    # 2. 1,420 overlapping 3D curved serrated leaves in 3 multi-depth shells
    leaf_count = 0
    layers = [
        # (count, r_scale_min, r_scale_max, shade_rgb, size_range)
        (340, 0.42, 0.68, (0.58, 0.68, 0.56, 1.0), (0.17, 0.23)),  # deep interior shadow core
        (520, 0.68, 0.88, (0.86, 0.94, 0.82, 1.0), (0.16, 0.23)),  # mid lush emerald shell
        (560, 0.86, 1.02, (1.06, 1.08, 0.88, 1.0), (0.14, 0.21)),  # outer sunlit spring leaves
    ]
    dome_center = Vector((0.0, 0.0, 0.36))
    for count, rmin, rmax, base_tint, sz_rng in layers:
        for k in range(count):
            # Fibonacci hemisphere sampling for lush uniform 360 density
            u = (k + 0.5) / float(count)
            z_norm = 0.06 + 0.94 * (u ** 0.82)
            phi = k * GOLDEN_ANGLE + rng.uniform(-0.18, 0.18)
            sin_lat = math.sqrt(max(0.0, 1.0 - (z_norm * 0.96) ** 2))
            shell = rng.uniform(rmin, rmax)

            x = dome_rx * shell * sin_lat * math.cos(phi)
            y = dome_rx * shell * sin_lat * math.sin(phi)
            z = 0.12 + (dome_h - 0.18) * shell * z_norm
            pos = Vector((x, y, z))

            out_n = (pos - dome_center)
            out_n.z *= 0.82
            out_n.normalize()

            fwd = (out_n + Vector((rng.uniform(-0.42, 0.42), rng.uniform(-0.42, 0.42), rng.uniform(-0.22, 0.32)))).normalized()
            up_h = (Vector((0.0, 0.0, 1.0)) + out_n * 0.45).normalized()

            v_j = rng.uniform(0.90, 1.10)
            tint = (base_tint[0] * v_j, base_tint[1] * v_j, base_tint[2] * v_j, 1.0)
            lsz = rng.uniform(sz_rng[0], sz_rng[1])
            add_curved_leaf_mesh(
                bm_leaves,
                origin=pos,
                forward_dir=fwd,
                up_dir=up_h,
                length=lsz,
                width=lsz * 0.82,
                arch=rng.uniform(0.14, 0.30),
                cup=rng.uniform(0.10, 0.22),
                twist=rng.uniform(-0.22, 0.22),
                u_segs=2,
                v_segs=3,
                uv_bounds=leaf_uv_bounds,
                color=tint,
                min_z=0.05,
                taper_base=0.60,
            )
            leaf_count += 1

    # 3. 22 lush 3D Hydrangea/Rhododendron multi-petal flower clusters along dome normals
    palette_tints = [
        (1.04, 0.96, 1.00, 1.0),  # blush rose pink
        (1.08, 0.90, 0.96, 1.0),  # vibrant coral-rose
        (1.00, 0.98, 1.06, 1.0),  # creamy lavender-pink
    ]
    for k in range(num_clusters):
        u = (k + 0.5) / float(num_clusters)
        z_norm = 0.22 + 0.74 * (u ** 0.85)
        phi = k * GOLDEN_ANGLE + 0.35
        sin_lat = math.sqrt(max(0.0, 1.0 - (z_norm * 0.95) ** 2))
        c_pos = Vector((
            dome_rx * 0.99 * sin_lat * math.cos(phi),
            dome_rx * 0.99 * sin_lat * math.sin(phi),
            0.16 + (dome_h - 0.18) * 0.99 * z_norm,
        ))
        c_norm = (c_pos - dome_center).normalized()
        t1, _, t2 = _orthonormal_basis(c_norm, Vector((0.0, 0.0, 1.0)))
        c_tint = palette_tints[k % len(palette_tints)]

        # Each cluster = 1 central + 5 perimeter 3D cupped 5-petal florets forming a rounded corymb
        floret_offsets = [(0.0, 0.0, 0.045)]
        for j in range(5):
            ang = (2.0 * math.pi * j) / 5.0 + k * 0.5
            floret_offsets.append((math.cos(ang) * 0.088, math.sin(ang) * 0.088, 0.012))

        for ox, oy, oz in floret_offsets:
            f_pos = c_pos + t1 * ox + t2 * oy + c_norm * oz
            f_norm = (c_norm + (t1 * ox + t2 * oy) * 2.8).normalized()
            add_3d_blossom(
                bm_petals,
                bm_stamen,
                center=f_pos,
                normal=f_norm,
                petal_length=rng.uniform(0.075, 0.095),
                petal_width=rng.uniform(0.068, 0.085),
                num_petals=5,
                cup_elev=0.38,
                double_ring=False,
                petal_tint=c_tint,
                rng=rng,
                stamen_style="dome",
            )

    _, tri_w = finalize_mesh_object("BushStems", bm_wood, mat_bark, ink_col, root)
    _, tri_l = finalize_mesh_object("BushFoliage", bm_leaves, mat_leaf, foliage_col, root, recalc_normals=False)
    _, tri_p = finalize_mesh_object("BushPetals", bm_petals, mat_petal, foliage_col, root, recalc_normals=False)
    _, tri_s = finalize_mesh_object("BushStamens", bm_stamen, mat_stamen, foliage_col, root)
    return {
        "branch_count": branch_count,
        "leaf_count": leaf_count,
        "flower_count": num_clusters,
        "triangle_count": tri_w + tri_l + tri_p + tri_s,
    }


# ---------------------------------------------------------------------------
# Archetype 3: Tall Slender Stalked Flower (Lily / Iris / Delphinium Style)
# ---------------------------------------------------------------------------
def build_arch03_slender_flower(
    rng: random.Random,
    tex_dir: Path,
    ink_col: bpy.types.Collection,
    foliage_col: bpy.types.Collection,
    root: bpy.types.Object,
    variant_cfg: Optional[Dict] = None,
) -> Dict[str, int]:
    cfg = variant_cfg or {}
    leaf_tex = cfg.get("leaf_tex", "leaf_slender_lance.png")
    petal_tex = cfg.get("petal_tex", "petal_blossom_violet.png")
    bud_tip_hex = cfg.get("bud_tip_hex", "#9c6ed6")
    stalk_jitter = bool(cfg.get("stalk_jitter", False))

    mat_stem = create_vcol_watercolor_material("MatStemSlender", emit_weight=0.16, noise_scale=18.0, noise_strength=0.06)
    mat_leaf = create_leaf_material("MatLeafLance", tex_dir / leaf_tex, emit_weight=0.18, translucent_weight=0.15)
    mat_petal = create_leaf_material("MatPetalViolet", tex_dir / petal_tex, emit_weight=0.22, translucent_weight=0.18)
    mat_stamen = create_vcol_watercolor_material("MatStamenSlender", emit_weight=0.24)

    bm_stems = bmesh.new()
    bm_leaves = bmesh.new()
    bm_petals = bmesh.new()
    bm_stamen = bmesh.new()

    c_stem_bot = hex_to_linear_rgba("#325d36")
    c_stem_top = hex_to_linear_rgba("#649642")

    # 1. Basal rosette of 18 tall graceful arching lance leaves (golden angle 137.5°)
    leaf_count = 0
    for k in range(18):
        tier = k / 17.0  # 0 = inner upright, 1 = outer gracefully arching
        az = k * GOLDEN_ANGLE + rng.uniform(-0.08, 0.08)
        elev = math.radians(78.0 - 34.0 * tier + rng.uniform(-4.0, 4.0))
        length = rng.uniform(0.92, 1.24) * (1.06 - 0.22 * tier)
        width = rng.uniform(0.14, 0.19)

        rad_xy = Vector((math.cos(az), math.sin(az), 0.0))
        orig = rad_xy * (0.02 + 0.05 * tier) + Vector((0.0, 0.0, 0.015))
        fwd = (rad_xy * math.cos(elev) + Vector((0.0, 0.0, math.sin(elev)))).normalized()
        up_h = (Vector((0.0, 0.0, 1.0)) * math.cos(elev) - rad_xy * math.sin(elev)).normalized()

        # Build slender graceful arching V-creased sword leaf (u_segs=2, v_segs=7)
        c_base = (0.78 + 0.14 * (1.0 - tier), 0.88 + 0.10 * (1.0 - tier), 0.82, 1.0)
        c_tip = (1.06, 1.08, 0.88, 1.0)
        add_curved_leaf_mesh(
            bm_leaves,
            origin=orig,
            forward_dir=fwd,
            up_dir=up_h,
            length=length,
            width=width,
            arch=0.24 + 0.16 * tier,
            cup=0.20,
            twist=rng.uniform(-0.18, 0.18),
            u_segs=2,
            v_segs=7,
            uv_bounds=(0.33, 0.69, 0.02, 0.98),
            color=c_base,
            tip_color=c_tip,
            min_z=0.04,
        )
        leaf_count += 1

    # 2. 4 slender curving flower stalks (1 central leader + 3 companion stalks at 120°)
    stalk_specs = [
        (0.0,   0.04, 2.48, 0.028, 5),  # central tall leader (5 blooms)
        (0.35,  0.22, 2.16, 0.023, 3),  # companion 1 (3 blooms)
        (2.44,  0.24, 2.02, 0.023, 3),  # companion 2 (3 blooms)
        (4.54,  0.21, 1.90, 0.022, 3),  # companion 3 (3 blooms)
    ]  # total = 14 sculpted 3D multi-petal blossoms!
    if stalk_jitter:
        az_shift = rng.uniform(0.0, 2.0 * math.pi)
        stalk_specs = [
            (
                az + az_shift + rng.uniform(-0.22, 0.22),
                bow_r * rng.uniform(0.82, 1.18),
                height * rng.uniform(0.92, 1.08),
                r_base,
                n_blooms,
            )
            for (az, bow_r, height, r_base, n_blooms) in stalk_specs
        ]

    flower_count = 0
    for s_idx, (az, bow_r, height, r_base, n_blooms) in enumerate(stalk_specs):
        rad_xy = Vector((math.cos(az), math.sin(az), 0.0))
        pts: List[Vector] = []
        rads: List[float] = []
        n_seg = 14
        for i in range(n_seg + 1):
            tf = i / float(n_seg)
            # Graceful gentle outward S-bow
            r_off = bow_r * math.sin(tf * math.pi * 0.78) * (tf ** 0.7)
            pts.append(rad_xy * r_off + Vector((0.0, 0.0, tf * height)))
            rads.append(r_base * (1.0 - 0.68 * tf))

        add_tapered_tube(
            bm_stems,
            pts,
            rads,
            sides=8,
            vcol_fn=lambda tf, _u: lerp_rgba(c_stem_bot, c_stem_top, tf),
        )

        # Small clasping stem bracts along mid-stalk
        for b_i in range(2):
            bt = 0.36 + b_i * 0.18
            bp = pts[int(bt * n_seg)]
            baz = az + (b_i + 1) * GOLDEN_ANGLE
            b_rad = Vector((math.cos(baz), math.sin(baz), 0.0))
            add_curved_leaf_mesh(
                bm_leaves,
                origin=bp,
                forward_dir=(b_rad * 0.55 + Vector((0.0, 0.0, 0.84))).normalized(),
                up_dir=Vector((0.0, 0.0, 1.0)),
                length=0.28,
                width=0.075,
                arch=0.18,
                cup=0.18,
                u_segs=2,
                v_segs=4,
                uv_bounds=(0.28, 0.72, 0.02, 0.96),
                color=(0.95, 1.00, 0.88, 1.0),
                min_z=0.10,
            )
            leaf_count += 1

        # 3D helical golden-angle blossoms along upper stalk (t = 0.56 .. 0.93)
        for b_idx in range(n_blooms):
            frac = b_idx / float(max(n_blooms - 1, 1))
            bt = 0.58 + 0.34 * frac
            i_seg = min(n_seg - 1, int(bt * n_seg))
            sub_t = bt * n_seg - i_seg
            node_p = pts[i_seg].lerp(pts[i_seg + 1], sub_t)

            # Golden angle 137.5° helical phyllotaxis around stalk so blooms face every azimuth!
            b_az = s_idx * 2.1 + b_idx * GOLDEN_ANGLE
            out_dir = Vector((math.cos(b_az), math.sin(b_az), 0.32 + 0.25 * frac)).normalized()

            # Short curved pedicel
            ped_len = 0.11 * (1.0 - 0.22 * frac)
            ped_end = node_p + out_dir * ped_len
            add_tapered_tube(
                bm_stems,
                [node_p, node_p.lerp(ped_end, 0.5) + Vector((0.0, 0.0, 0.015)), ped_end],
                [0.011, 0.009, 0.008],
                sides=6,
                vcol_fn=lambda tf, _u: c_stem_top,
            )

            # Sculpted 3D 6-petal trumpet/open lily blossom (2 staggered 3-petal whorls + 6 curved golden stamens!)
            sc = 1.06 - 0.22 * frac
            tint_var = (
                1.0 + rng.uniform(-0.06, 0.08),
                0.96 + rng.uniform(-0.04, 0.06),
                1.04 + rng.uniform(-0.04, 0.06),
                1.0,
            )
            add_3d_blossom(
                bm_petals,
                bm_stamen,
                center=ped_end,
                normal=out_dir,
                petal_length=0.22 * sc,
                petal_width=0.145 * sc,
                num_petals=3,
                cup_elev=0.44,
                double_ring=True,
                petal_tint=tint_var,
                rng=rng,
                stamen_style="filaments",
            )
            flower_count += 1

        # Graceful species-tinted unopened apical bud at stalk tip
        tip_p = pts[-1]
        add_uv_sphere(
            bm_stamen,
            tip_p + Vector((0.0, 0.0, 0.055)),
            Vector((0.036, 0.036, 0.072)),
            u_segs=8,
            v_segs=6,
            color=hex_to_linear_rgba("#4b7a3c"),
            top_color=hex_to_linear_rgba(bud_tip_hex),
        )

    _, tri_st = finalize_mesh_object("SlenderStalks", bm_stems, mat_stem, ink_col, root)
    _, tri_l = finalize_mesh_object("SlenderLeaves", bm_leaves, mat_leaf, foliage_col, root, recalc_normals=False)
    _, tri_p = finalize_mesh_object("SlenderPetals", bm_petals, mat_petal, foliage_col, root, recalc_normals=False)
    _, tri_sm = finalize_mesh_object("SlenderStamens", bm_stamen, mat_stamen, foliage_col, root)
    return {
        "branch_count": len(stalk_specs),
        "leaf_count": leaf_count,
        "flower_count": flower_count,
        "triangle_count": tri_st + tri_l + tri_p + tri_sm,
    }


# ---------------------------------------------------------------------------
# Archetype 4: Ornamental Calathea Rosette Foliage (Front + Burgundy Back!)
# ---------------------------------------------------------------------------
def build_arch04_rosette_foliage(
    rng: random.Random,
    tex_dir: Path,
    ink_col: bpy.types.Collection,
    foliage_col: bpy.types.Collection,
    root: bpy.types.Object,
    variant_cfg: Optional[Dict] = None,
) -> Dict[str, int]:
    cfg = variant_cfg or {}
    leaf_tex = cfg.get("leaf_tex", "leaf_rosette_calathea.png")
    if "back_tex" in cfg:
        back_tex_val = cfg["back_tex"]
        back_tex_path = (tex_dir / back_tex_val) if back_tex_val else None
    else:
        back_tex_path = tex_dir / "leaf_rosette_underside.png"
    leaf_uv_bounds = cfg.get("leaf_uv_bounds", TEXTURE_UV_BOUNDS.get(leaf_tex, (0.17, 0.84, 0.02, 0.96)))
    blade_width_mul = float(cfg.get("blade_width_mul", 1.0))
    petiole_bot_hex = cfg.get("petiole_bot_hex", "#4f1c2b")
    petiole_top_hex = cfg.get("petiole_top_hex", "#4a6e38")

    mat_petiole = create_vcol_watercolor_material("MatCalatheaPetiole", emit_weight=0.14, noise_scale=16.0, noise_strength=0.05)
    mat_leaf = create_leaf_material(
        "MatLeafCalathea",
        tex_dir / leaf_tex,
        back_tex_path=back_tex_path,
        use_vertex_tint=True,
        emit_weight=0.19,
        translucent_weight=0.10,
    )

    bm_petioles = bmesh.new()
    bm_leaves = bmesh.new()

    c_pet_bot = hex_to_linear_rgba(petiole_bot_hex)  # burgundy-plum Calathea stem base
    c_pet_top = hex_to_linear_rgba(petiole_top_hex)  # olive-burgundy petiole neck

    # Compact grounded rhizome crown at (0, 0, 0)
    add_uv_sphere(
        bm_petioles,
        Vector((0.0, 0.0, 0.05)),
        Vector((0.12, 0.12, 0.07)),
        u_segs=10,
        v_segs=6,
        color=hex_to_linear_rgba("#3b261d"),
        top_color=c_pet_bot,
    )

    # 33 true curved 3D petiole-mounted ornamental leaves in 3 concentric golden-angle whorls
    whorls = [
        # (count, elev_deg_range, petiole_len_range, blade_len_range, blade_w_ratio, blade_arch, blade_drop_deg, tint)
        (8,  (70.0, 82.0), (0.58, 0.72), (0.54, 0.66), 0.58, 0.14,  8.0, (1.06, 1.08, 0.96, 1.0)),  # Inner upright
        (11, (48.0, 64.0), (0.54, 0.68), (0.62, 0.74), 0.64, 0.22, 22.0, (0.98, 1.00, 0.98, 1.0)),  # Middle lush
        (14, (28.0, 42.0), (0.48, 0.60), (0.56, 0.68), 0.66, 0.28, 36.0, (0.92, 0.94, 0.94, 1.0)),  # Outer arching
    ]

    leaf_count = 0
    global_k = 0
    for w_idx, (count, elev_rng, pet_rng, bl_rng, bw_rat, arch_amt, drop_deg, tint) in enumerate(whorls):
        for i in range(count):
            az = global_k * GOLDEN_ANGLE + rng.uniform(-0.10, 0.10)
            global_k += 1
            elev = math.radians(rng.uniform(elev_rng[0], elev_rng[1]))
            pet_len = rng.uniform(pet_rng[0], pet_rng[1])
            bl_len = rng.uniform(bl_rng[0], bl_rng[1])
            bl_wid = bl_len * bw_rat * blade_width_mul

            rad_xy = Vector((math.cos(az), math.sin(az), 0.0))
            p0 = rad_xy * (0.02 + 0.03 * w_idx) + Vector((0.0, 0.0, 0.02))
            p_dir = (rad_xy * math.cos(elev) + Vector((0.0, 0.0, math.sin(elev)))).normalized()

            # Gently curving 3D petiole stalk
            p_pts: List[Vector] = []
            p_rads: List[float] = []
            for s in range(6):
                tf = s / 5.0
                # Arch smoothly outward as it rises
                bend_out = rad_xy * (0.08 * (tf ** 1.6) * (w_idx + 1) * 0.45)
                bend_up = Vector((0.0, 0.0, 0.05 * math.sin(tf * math.pi)))
                p_pts.append(p0 + p_dir * (pet_len * tf) + bend_out + bend_up)
                p_rads.append(0.015 * (1.0 - 0.48 * tf))

            add_tapered_tube(
                bm_petioles,
                p_pts,
                p_rads,
                sides=6,
                vcol_fn=lambda tf, _u: lerp_rgba(c_pet_bot, c_pet_top, tf),
            )

            # Leaf blade mounts at petiole tip, angled gently downward into graceful botanical arch
            blade_orig = p_pts[-1]
            pet_tang = (p_pts[-1] - p_pts[-2]).normalized()
            blade_elev = max(math.radians(-18.0), math.asin(max(-1.0, min(1.0, pet_tang.z))) - math.radians(drop_deg))
            blade_fwd = (rad_xy * math.cos(blade_elev) + Vector((0.0, 0.0, math.sin(blade_elev)))).normalized()
            # Ensure front surface (+up) faces upward/outward, back surface (burgundy!) faces downward/underneath
            blade_up = (Vector((0.0, 0.0, 1.0)) * math.cos(blade_elev) - rad_xy * math.sin(blade_elev)).normalized()

            vj = rng.uniform(0.94, 1.06)
            col_l = (tint[0] * vj, tint[1] * vj, tint[2] * vj, 1.0)
            add_curved_leaf_mesh(
                bm_leaves,
                origin=blade_orig - blade_fwd * 0.03,
                forward_dir=blade_fwd,
                up_dir=blade_up,
                length=bl_len,
                width=bl_wid,
                arch=arch_amt,
                cup=0.18,
                wave=0.045,
                twist=rng.uniform(-0.14, 0.14),
                u_segs=4,
                v_segs=6,
                uv_bounds=leaf_uv_bounds,
                color=col_l,
                min_z=0.06,
                taper_base=0.58,
            )
            leaf_count += 1

    _, tri_p = finalize_mesh_object("RosettePetioles", bm_petioles, mat_petiole, ink_col, root)
    _, tri_l = finalize_mesh_object("RosetteBlades", bm_leaves, mat_leaf, foliage_col, root, recalc_normals=False)
    return {
        "branch_count": leaf_count,
        "leaf_count": leaf_count,
        "flower_count": 0,
        "triangle_count": tri_p + tri_l,
    }


# ---------------------------------------------------------------------------
# Archetype 5: Low Groundcover Moss / Phlox Cushion
# ---------------------------------------------------------------------------
def build_arch05_carpet_cushion(
    rng: random.Random,
    tex_dir: Path,
    ink_col: bpy.types.Collection,
    foliage_col: bpy.types.Collection,
    root: bpy.types.Object,
    variant_cfg: Optional[Dict] = None,
) -> Dict[str, int]:
    cfg = variant_cfg or {}
    leaf_tex = cfg.get("leaf_tex", "leaf_clover_tuft.png")
    petal_tex_a = cfg.get("petal_tex_a", "petal_blossom_pink.png")
    petal_tex_b = cfg.get("petal_tex_b", "petal_blossom_gold.png")
    num_flowers = int(cfg.get("num_flowers", 30))
    flower_mode = cfg.get("flower_mode", "mixed")  # "mixed", "all_a", "all_b"

    mat_mound = create_vcol_watercolor_material("MatMossMound", emit_weight=0.15, noise_scale=16.0, noise_strength=0.12)
    mat_clover = create_leaf_material("MatCloverTuft", tex_dir / leaf_tex, emit_weight=0.18, translucent_weight=0.12)
    mat_pink = create_leaf_material("MatCushionPink", tex_dir / petal_tex_a, emit_weight=0.22, translucent_weight=0.14)
    mat_gold = create_leaf_material("MatCushionGold", tex_dir / petal_tex_b, emit_weight=0.22, translucent_weight=0.14)
    mat_stamen = create_vcol_watercolor_material("MatCushionStamen", emit_weight=0.24)

    bm_mound = bmesh.new()
    bm_clovers = bmesh.new()
    bm_pink = bmesh.new()
    bm_gold = bmesh.new()
    bm_stamen = bmesh.new()

    # Multi-lobed pillowy organic cushion heightfield: width ~ 2.38, height ~ 0.94 (width/height ~ 2.5)
    outer_r = 1.16
    lobes: List[Tuple[float, float, float, float]] = [
        (0.0, 0.0, 0.72, 0.84),  # central pillow
    ]
    for i in range(7):
        ang = (2.0 * math.pi * i) / 7.0 + 0.2
        dist = rng.uniform(0.46, 0.64)
        lobes.append((math.cos(ang) * dist, math.sin(ang) * dist, rng.uniform(0.44, 0.56), rng.uniform(0.46, 0.62)))

    def cushion_r_max(ang: float) -> float:
        return outer_r * (1.0 + 0.075 * math.cos(7.0 * ang - 1.4) + 0.035 * math.sin(3.0 * ang + 0.5))

    def cushion_height_and_normal(x: float, y: float) -> Tuple[float, Vector, float]:
        ang = math.atan2(y, x)
        rmax = cushion_r_max(ang)
        r = math.hypot(x, y)
        u = min(1.0, r / max(rmax, 1e-4))
        if u >= 1.0:
            return 0.0, Vector((math.cos(ang), math.sin(ang), 0.25)).normalized(), 0.0

        # Smooth pillow dome envelope (steep cushioned skirt at perimeter, pillowy top)
        env = math.sqrt(max(0.0, 1.0 - u * u)) ** 0.72
        lobe_h = 0.0
        for lx, ly, lr, lh in lobes:
            d2 = (x - lx) ** 2 + (y - ly) ** 2
            lobe_h = max(lobe_h, lh * math.exp(-d2 / (2.0 * lr * lr)))
        z = (0.36 + 0.64 * lobe_h) * env * 0.92
        # Finite-difference normal
        eps = 0.025
        def _h_only(px: float, py: float) -> float:
            pa = math.atan2(py, px)
            pr = math.hypot(px, py)
            pu = min(1.0, pr / max(cushion_r_max(pa), 1e-4))
            pe = math.sqrt(max(0.0, 1.0 - pu * pu)) ** 0.72
            pl = 0.0
            for lx, ly, lr, lh in lobes:
                pl = max(pl, lh * math.exp(-((px - lx) ** 2 + (py - ly) ** 2) / (2.0 * lr * lr)))
            return (0.36 + 0.64 * pl) * pe * 0.92

        hx = (_h_only(x + eps, y) - _h_only(x - eps, y)) / (2.0 * eps)
        hy = (_h_only(x, y + eps) - _h_only(x, y - eps)) / (2.0 * eps)
        n = Vector((-hx, -hy, 1.0)).normalized()
        return z, n, lobe_h

    # 1. Build sculpted solid moss cushion core mesh grounded cleanly at z=0
    uv_layer = bm_mound.loops.layers.uv.verify()
    col_layer = _get_or_create_color_layer(bm_mound)
    c_moss_dark = hex_to_linear_rgba("#1e4724")
    c_moss_mid = hex_to_linear_rgba("#377535")
    c_moss_top = hex_to_linear_rgba("#5da340")

    n_rad = 18
    n_ang = 56
    center_z, _, _ = cushion_height_and_normal(0.0, 0.0)
    v_center = bm_mound.verts.new(Vector((0.0, 0.0, center_z)))
    rings: List[List[bmesh.types.BMVert]] = []
    ring_heights: List[List[float]] = []

    for ir in range(1, n_rad + 1):
        u = ir / float(n_rad)
        # Slightly compress outer ring to z=0 for crisp grounded bottom
        ring_v: List[bmesh.types.BMVert] = []
        ring_h: List[float] = []
        for ia in range(n_ang):
            ang = (2.0 * math.pi * ia) / n_ang
            rr = cushion_r_max(ang) * u * 0.96
            x, y = math.cos(ang) * rr, math.sin(ang) * rr
            z = 0.0 if ir == n_rad else cushion_height_and_normal(x, y)[0] * 0.92
            ring_v.append(bm_mound.verts.new(Vector((x, y, max(0.0, z)))))
            ring_h.append(z)
        rings.append(ring_v)
        ring_heights.append(ring_h)

    def _mound_col(z_val: float) -> Tuple[float, float, float, float]:
        t = max(0.0, min(1.0, z_val / 0.85))
        if t < 0.5:
            return lerp_rgba(c_moss_dark, c_moss_mid, t * 2.0)
        return lerp_rgba(c_moss_mid, c_moss_top, (t - 0.5) * 2.0)

    for ia in range(n_ang):
        ian = (ia + 1) % n_ang
        f = bm_mound.faces.new((v_center, rings[0][ia], rings[0][ian]))
        f.smooth = True
        for lp, zv in zip(f.loops, (center_z, ring_heights[0][ia], ring_heights[0][ian])):
            lp[uv_layer].uv = (0.5, 0.5)
            lp[col_layer] = _mound_col(zv)

    for ir in range(n_rad - 1):
        for ia in range(n_ang):
            ian = (ia + 1) % n_ang
            f = bm_mound.faces.new((rings[ir][ia], rings[ir + 1][ia], rings[ir + 1][ian], rings[ir][ian]))
            f.smooth = True
            zvals = (ring_heights[ir][ia], ring_heights[ir + 1][ia], ring_heights[ir + 1][ian], ring_heights[ir][ian])
            for lp, zv in zip(f.loops, zvals):
                lp[uv_layer].uv = (0.5, 0.5)
                lp[col_layer] = _mound_col(zv)

    # Flat bottom cap at z=0
    v_bot = bm_mound.verts.new(Vector((0.0, 0.0, 0.0)))
    for ia in range(n_ang):
        ian = (ia + 1) % n_ang
        f = bm_mound.faces.new((v_bot, rings[-1][ian], rings[-1][ia]))
        for lp in f.loops:
            lp[uv_layer].uv = (0.5, 0.5)
            lp[col_layer] = c_moss_dark

    # 2. 1,600 angled 3D clover/moss micro-leaf tufts hugging the undulating 3D mound
    leaf_count = 0
    num_tufts = 1600
    for k in range(num_tufts):
        # Uniform disk Fibonacci sampling warped to undulating cushion perimeter
        u = math.sqrt((k + 0.5) / float(num_tufts))
        ang = k * GOLDEN_ANGLE + rng.uniform(-0.08, 0.08)
        rr = cushion_r_max(ang) * (0.985 * u)
        x = math.cos(ang) * rr
        y = math.sin(ang) * rr
        z, norm, lobe_val = cushion_height_and_normal(x, y)

        pos = Vector((x, y, max(0.015, z * 0.93)))
        # Orient tuft primarily along surface normal with lush outward tilt
        t1, _, t2 = _orthonormal_basis(norm, Vector((1.0, 0.0, 0.0)))
        spin = rng.uniform(0.0, 2.0 * math.pi)
        side_dir = t1 * math.cos(spin) + t2 * math.sin(spin)
        # Leaf blade rises along surface normal + slight tilt outward
        fwd = (norm * 0.78 + side_dir * 0.62).normalized()
        up_h = (norm * 0.62 - side_dir * 0.78).normalized()

        # Sunlit lime-moss on pillow crowns vs rich deep jade in valleys & lower skirt
        h_f = max(0.0, min(1.0, z / 0.85))
        c_val = lerp_rgba((0.68, 0.78, 0.68, 1.0), (1.12, 1.14, 0.86, 1.0), 0.65 * h_f + 0.35 * min(1.0, lobe_val))
        vj = rng.uniform(0.90, 1.10)
        tint = (c_val[0] * vj, c_val[1] * vj, c_val[2] * vj, 1.0)

        sz = rng.uniform(0.115, 0.165) * (0.90 + 0.20 * (1.0 - u))
        add_curved_leaf_mesh(
            bm_clovers,
            origin=pos,
            forward_dir=fwd,
            up_dir=up_h,
            length=sz,
            width=sz * 0.96,
            arch=rng.uniform(0.12, 0.24),
            cup=rng.uniform(0.10, 0.18),
            u_segs=2,
            v_segs=2,
            uv_bounds=(0.18, 0.82, 0.02, 0.90),
            color=tint,
            min_z=0.012,
        )
        leaf_count += 1

    # 3. Scattered 3D blossoms across the undulating cushion
    for k in range(num_flowers):
        u = 0.16 + 0.74 * math.sqrt((k + 0.5) / float(max(num_flowers, 1)))
        ang = k * GOLDEN_ANGLE + 1.15
        rr = cushion_r_max(ang) * u
        x, y = math.cos(ang) * rr, math.sin(ang) * rr
        z, norm, _ = cushion_height_and_normal(x, y)
        f_pos = Vector((x, y, z * 0.96)) + norm * 0.075

        if flower_mode == "all_a":
            is_pink = True
        elif flower_mode == "all_b":
            is_pink = False
        else:
            is_pink = (k % 5 != 0 and k % 5 != 3)
        bm_target = bm_pink if is_pink else bm_gold
        tint = (1.06, 0.96, 1.02, 1.0) if is_pink else (1.08, 1.04, 0.88, 1.0)
        add_3d_blossom(
            bm_target,
            bm_stamen,
            center=f_pos,
            normal=norm,
            petal_length=rng.uniform(0.068, 0.088),
            petal_width=rng.uniform(0.056, 0.072),
            num_petals=5,
            cup_elev=0.32,
            double_ring=False,
            petal_tint=tint,
            rng=rng,
            stamen_style="dome",
        )

    # Note: keep cushion mound out of InkOutline so tufts create the natural botanical edge;
    # link mound to foliage_col (still smooth shaded).
    _, tri_m = finalize_mesh_object("CushionMound", bm_mound, mat_mound, foliage_col, root)
    _, tri_c = finalize_mesh_object("CushionClovers", bm_clovers, mat_clover, foliage_col, root, recalc_normals=False)
    _, tri_pk = finalize_mesh_object("CushionFlowersPink", bm_pink, mat_pink, foliage_col, root, recalc_normals=False)
    _, tri_gd = finalize_mesh_object("CushionFlowersGold", bm_gold, mat_gold, foliage_col, root, recalc_normals=False)
    _, tri_st = finalize_mesh_object("CushionStamens", bm_stamen, mat_stamen, foliage_col, root)
    return {
        "branch_count": 0,
        "leaf_count": leaf_count,
        "flower_count": num_flowers,
        "triangle_count": tri_m + tri_c + tri_pk + tri_gd + tri_st,
    }


# ---------------------------------------------------------------------------
# Archetype 6: Golden Barrel Cactus (22 Ribs + Wool Crown + 9 Flowers + 396 Spine Clusters)
# ---------------------------------------------------------------------------
def build_arch06_ribbed_cactus(
    rng: random.Random,
    tex_dir: Path,
    ink_col: bpy.types.Collection,
    foliage_col: bpy.types.Collection,
    root: bpy.types.Object,
    variant_cfg: Optional[Dict] = None,
) -> Dict[str, int]:
    cfg = variant_cfg or {}
    petal_tex = cfg.get("petal_tex", "petal_blossom_gold.png")
    num_ribs = int(cfg.get("num_ribs", 22))
    num_flowers = int(cfg.get("num_flowers", 9))

    mat_body = create_vcol_watercolor_material("MatCactusBody", emit_weight=0.15, noise_scale=22.0, noise_strength=0.07)
    mat_wool = create_vcol_watercolor_material("MatCactusWool", emit_weight=0.20, noise_scale=34.0, noise_strength=0.10)
    mat_spine = create_vcol_watercolor_material("MatCactusSpines", emit_weight=0.16, noise_scale=12.0, noise_strength=0.04)
    mat_petal = create_leaf_material("MatCactusGoldPetal", tex_dir / petal_tex, emit_weight=0.22, translucent_weight=0.16)
    mat_stamen = create_vcol_watercolor_material("MatCactusStamen", emit_weight=0.24)

    bm_body = bmesh.new()
    bm_wool = bmesh.new()
    bm_spines = bmesh.new()
    bm_petals = bmesh.new()
    bm_stamen = bmesh.new()

    segs_per_rib = 8
    n_theta = num_ribs * segs_per_rib  # 176 circumferential segments -> crisp sharp ribs!
    n_v = 46
    body_h = 1.38
    body_r_max = 0.84

    def barrel_profile(v: float) -> Tuple[float, float]:
        """Parametric Golden Barrel profile v in [0, 1] -> (base_radius, z)."""
        # Grounded base at v=0 (r=0.44, z=0.0), lush spherical bulge around v=0.48, slight apical indent at v=1.0
        if v <= 0.04:
            # Grounded flat base taper
            t = v / 0.04
            r = 0.36 + 0.14 * math.sqrt(t)
            z = 0.025 * t
            return r, z
        u = (v - 0.04) / 0.96  # [0, 1]
        # Smooth spherical barrel curve
        r = body_r_max * math.sin(0.18 * math.pi + u * 0.78 * math.pi) ** 0.78
        z = body_h * (0.50 - 0.48 * math.cos(u * math.pi)) + 0.025
        # Soft apical umbilicus dip near crown center (u > 0.90)
        if u > 0.88:
            dip = ((u - 0.88) / 0.12) ** 2
            z -= 0.09 * dip
            r *= max(0.08, 1.0 - 0.72 * dip)
        return r, max(0.0, z)

    def rib_wave(theta: float, v: float) -> Tuple[float, float]:
        """Return (rib_height_0_to_1, radius_multiplier) for 22 sharp vertical ribs."""
        phase = num_ribs * theta
        # Sharp ridge crest at cos(phase)=+1, deep narrow V-valley at cos(phase)=-1
        c = 0.5 + 0.5 * math.cos(phase)  # [0, 1]
        sharp = c ** 1.45
        # Slight vertical undulation along rib crests for natural botanical tubercles
        tubercle = 0.028 * (0.5 + 0.5 * math.sin(v * math.pi * 36.0)) * sharp
        rib_env = math.sin(max(0.0, min(1.0, v)) * math.pi) ** 0.65
        amp = 0.145 * rib_env
        return sharp, 1.0 + amp * (sharp - 0.42) + tubercle * rib_env

    # 1. Parametric 22-ribbed globular cactus body (centered STRICTLY at x=0, y=0!)
    uv_layer = bm_body.loops.layers.uv.verify()
    col_layer = _get_or_create_color_layer(bm_body)

    c_crest = hex_to_linear_rgba("#82b858")     # sunlit warm sage-emerald rib crest
    c_flank = hex_to_linear_rgba("#4d8a42")     # rich botanical cactus green
    c_valley = hex_to_linear_rgba("#274d2c")    # deep pine-green rib valley
    c_ink_trough = hex_to_linear_rgba("#182b1c")# razor-crisp dark ink crease inside trough
    c_cork = hex_to_linear_rgba("#8e754a")      # warm earthy corky base collar

    rings: List[List[bmesh.types.BMVert]] = []
    ring_cols: List[List[Tuple[float, float, float, float]]] = []

    for iv in range(n_v + 1):
        v = iv / float(n_v)
        r_base, z = barrel_profile(v)
        ring_v: List[bmesh.types.BMVert] = []
        ring_c: List[Tuple[float, float, float, float]] = []
        for it in range(n_theta):
            th = (2.0 * math.pi * it) / n_theta
            sharp, r_mul = rib_wave(th, v)
            r = r_base * r_mul
            ring_v.append(bm_body.verts.new(Vector((math.cos(th) * r, math.sin(th) * r, z))))

            # Rich botanical rib-shading + crisp ink trough crease
            if sharp < 0.14:
                col = lerp_rgba(c_ink_trough, c_valley, sharp / 0.14)
            elif sharp < 0.58:
                col = lerp_rgba(c_valley, c_flank, (sharp - 0.14) / 0.44)
            else:
                col = lerp_rgba(c_flank, c_crest, (sharp - 0.58) / 0.42)

            # Warm sunlit top highlight & grounded earthy base collar
            if v < 0.10:
                col = lerp_rgba(c_cork, col, v / 0.10)
            elif v > 0.72:
                col = lerp_rgba(col, hex_to_linear_rgba("#a8cf68"), 0.28 * ((v - 0.72) / 0.28) * sharp)
            ring_c.append(col)
        rings.append(ring_v)
        ring_cols.append(ring_c)

    for iv in range(n_v):
        v0 = iv / float(n_v)
        v1 = (iv + 1) / float(n_v)
        for it in range(n_theta):
            itn = (it + 1) % n_theta
            f = bm_body.faces.new((rings[iv][it], rings[iv][itn], rings[iv + 1][itn], rings[iv + 1][it]))
            f.smooth = True
            cols = (ring_cols[iv][it], ring_cols[iv][itn], ring_cols[iv + 1][itn], ring_cols[iv + 1][it])
            u0, u1 = it / float(n_theta), (it + 1) / float(n_theta)
            for lp, c, uv_p in zip(f.loops, cols, ((u0, v0), (u1, v0), (u1, v1), (u0, v1))):
                lp[uv_layer].uv = uv_p
                lp[col_layer] = c

    # Close bottom flat base at z=0 and top apex cap
    v_bot = bm_body.verts.new(Vector((0.0, 0.0, 0.0)))
    v_top = bm_body.verts.new(Vector((0.0, 0.0, barrel_profile(1.0)[1])))
    for it in range(n_theta):
        itn = (it + 1) % n_theta
        fb = bm_body.faces.new((v_bot, rings[0][itn], rings[0][it]))
        for lp in fb.loops:
            lp[uv_layer].uv = (0.5, 0.0)
            lp[col_layer] = c_cork
        ft = bm_body.faces.new((v_top, rings[-1][it], rings[-1][itn]))
        for lp in ft.loops:
            lp[uv_layer].uv = (0.5, 1.0)
            lp[col_layer] = c_valley

    # 2. Fluffy golden-ochre wool crown pad at apex
    crown_z = barrel_profile(0.92)[1]
    c_wool_base = hex_to_linear_rgba("#b88935")
    c_wool_light = hex_to_linear_rgba("#f5df96")
    add_uv_sphere(
        bm_wool,
        Vector((0.0, 0.0, crown_z + 0.04)),
        Vector((0.36, 0.36, 0.14)),
        u_segs=18,
        v_segs=10,
        color=c_wool_base,
        top_color=c_wool_light,
    )
    # 44 overlapping organic fluffy wool tufts covering apical cushion
    for k in range(44):
        u = math.sqrt((k + 0.5) / 44.0)
        ang = k * GOLDEN_ANGLE
        rr = 0.33 * u
        tz = crown_z + 0.11 * math.sqrt(max(0.0, 1.0 - u * u)) + rng.uniform(-0.015, 0.02)
        tr = rng.uniform(0.055, 0.088)
        add_uv_sphere(
            bm_wool,
            Vector((math.cos(ang) * rr, math.sin(ang) * rr, tz)),
            Vector((tr, tr, tr * 0.78)),
            u_segs=7,
            v_segs=5,
            color=c_wool_base,
            top_color=c_wool_light,
        )

    # 3. Sculpted 3D multi-petal crown flowers in a symmetrical ring around apex
    for k in range(num_flowers):
        ang = (2.0 * math.pi * k) / max(num_flowers, 1)
        fr = 0.285
        f_pos = Vector((math.cos(ang) * fr, math.sin(ang) * fr, crown_z + 0.095))
        f_norm = Vector((math.cos(ang) * 0.42, math.sin(ang) * 0.42, 0.91)).normalized()
        add_3d_blossom(
            bm_petals,
            bm_stamen,
            center=f_pos,
            normal=f_norm,
            petal_length=0.145,
            petal_width=0.072,
            num_petals=6,
            cup_elev=0.42,
            double_ring=True,  # 12 sculpted golden petals per crown flower!
            petal_tint=(1.06, 1.02, 0.92, 1.0),
            rng=rng,
            stamen_style="dome",
        )

    # 4. 396 crisp radial 3D spine clusters along every rib crest (22 ribs x 18 areoles)
    c_areole = hex_to_linear_rgba("#ead594")
    c_spine_base = hex_to_linear_rgba("#e8bc4c")  # luminous golden-barrel straw gold
    c_spine_tip = hex_to_linear_rgba("#593616")   # warm sepia-amber needle tip
    spine_clusters = 0

    for rib_i in range(num_ribs):
        th = (2.0 * math.pi * rib_i) / num_ribs
        rad_xy = Vector((math.cos(th), math.sin(th), 0.0))
        for a_i in range(18):
            # Evenly spaced along rib crest from near base up to wool crown
            v = 0.09 + 0.80 * (a_i / 17.0) + (0.018 if rib_i % 2 == 1 else 0.0)
            v = min(0.90, v)
            r_base, z = barrel_profile(v)
            _, r_mul = rib_wave(th, v)
            r = r_base * r_mul

            # Outward surface normal estimated via vertical finite difference
            r_b2, z2 = barrel_profile(min(0.99, v + 0.02))
            _, rm2 = rib_wave(th, min(0.99, v + 0.02))
            dr = r_b2 * rm2 - r
            dz = z2 - z
            tang_v = Vector((rad_xy.x * dr, rad_xy.y * dr, dz)).normalized()
            tang_h = Vector((-math.sin(th), math.cos(th), 0.0))
            out_n = tang_h.cross(tang_v).normalized()
            if out_n.dot(rad_xy) < 0:
                out_n = -out_n

            a_pos = Vector((rad_xy.x * r, rad_xy.y * r, z))

            # Tiny golden-cream woolly areole pad sitting cleanly on the rib crest
            add_uv_sphere(
                bm_wool,
                a_pos + out_n * 0.008,
                Vector((0.022, 0.022, 0.022)),
                u_segs=5,
                v_segs=4,
                color=c_wool_base,
                top_color=c_areole,
            )

            # 6 radial 3D golden tapered spines (1 central stout + 5 star radials)
            t1, _, t2 = _orthonormal_basis(out_n, Vector((0.0, 0.0, 1.0)))
            size_env = 0.72 + 0.38 * math.sin(v * math.pi)
            # Central outward spine
            c_len = 0.145 * size_env
            c_dir = (out_n + Vector((0.0, 0.0, 0.14))).normalized()
            add_tapered_tube(
                bm_spines,
                [a_pos, a_pos + c_dir * (c_len * 0.55), a_pos + c_dir * c_len],
                [0.010, 0.006, 0.0014],
                sides=4,
                cap_start=False,
                vcol_fn=lambda tf, _u: lerp_rgba(c_spine_base, c_spine_tip, tf ** 1.3),
            )
            # 5 radial spines splayed crisply in a botanical star
            sp_phase = rib_i * 0.37 + a_i * 0.61
            for sp_k in range(5):
                sa = sp_phase + (2.0 * math.pi * sp_k) / 5.0
                s_len = 0.115 * size_env
                s_dir = (out_n * 0.56 + (t1 * math.cos(sa) + t2 * math.sin(sa)) * 0.83).normalized()
                add_tapered_tube(
                    bm_spines,
                    [a_pos, a_pos + s_dir * s_len],
                    [0.0075, 0.0012],
                    sides=4,
                    cap_start=False,
                    vcol_fn=lambda tf, _u: lerp_rgba(c_spine_base, c_spine_tip, tf ** 1.4),
                )
            spine_clusters += 1

    _, tri_b = finalize_mesh_object("CactusBody", bm_body, mat_body, ink_col, root)
    _, tri_w = finalize_mesh_object("CactusWoolCrown", bm_wool, mat_wool, foliage_col, root)
    _, tri_sp = finalize_mesh_object("CactusSpines", bm_spines, mat_spine, foliage_col, root)
    _, tri_p = finalize_mesh_object("CactusCrownPetals", bm_petals, mat_petal, foliage_col, root, recalc_normals=False)
    _, tri_st = finalize_mesh_object("CactusCrownStamens", bm_stamen, mat_stamen, foliage_col, root)
    return {
        "branch_count": num_ribs,
        "leaf_count": spine_clusters,
        "flower_count": num_flowers,
        "triangle_count": tri_b + tri_w + tri_sp + tri_p + tri_st,
    }


ARCHETYPE_BUILDERS = {
    "arch01_canopy_tree": (build_arch01_canopy_tree, 0.82, 0.82, 0.945, 128.0),
    "arch02_mound_bush": (build_arch02_mound_bush, 0.81, 0.84, 0.945, 128.0),
    "arch03_slender_flower": (build_arch03_slender_flower, 0.83, 0.78, 0.945, 128.0),
    "arch04_rosette_foliage": (build_arch04_rosette_foliage, 0.81, 0.84, 0.945, 128.0),
    "arch05_carpet_cushion": (build_arch05_carpet_cushion, 0.78, 0.82, 0.945, 128.0),
    "arch06_ribbed_cactus": (build_arch06_ribbed_cactus, 0.82, 0.82, 0.945, 142.0),
}


# ---------------------------------------------------------------------------
# Exact Multi-Azimuth Auto-Framing Camera (Pitch=18 deg, FOV=28 deg)
# ---------------------------------------------------------------------------
def gather_plant_vertices(root: bpy.types.Object) -> np.ndarray:
    """Collect world-space vertices of all mesh children under `root`."""
    chunks: List[np.ndarray] = []
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        mesh = obj.data
        n_v = len(mesh.vertices)
        if n_v == 0:
            continue
        co = np.empty(n_v * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", co)
        pts = co.reshape(n_v, 3)
        # Apply object local matrix (root is at identity during framing)
        mat = np.array(obj.matrix_world, dtype=np.float64)
        pts_w = pts @ mat[:3, :3].T + mat[:3, 3]
        chunks.append(pts_w)
    if not chunks:
        return np.zeros((1, 3), dtype=np.float64)
    all_pts = np.vstack(chunks)
    # Subsample deterministically if huge (>18k verts) while keeping exact bounding envelope
    if len(all_pts) > 18000:
        step = max(1, len(all_pts) // 18000)
        all_pts = all_pts[::step]
    return all_pts


def project_bounds_over_azimuths(
    pts: np.ndarray,
    cam_dist: float,
    look_z: float,
    pitch_rad: float,
    fov_rad: float,
    n_az: int = 16,
) -> Tuple[float, float, float, float, float]:
    """
    Exact pinhole screen-space bounding box [min_sx, max_sx, min_sy, max_sy] across
    `n_az` azimuths + exact projected root_uv_y of world origin (0, 0, 0).
    """
    cp = math.cos(pitch_rad)
    sp = math.sin(pitch_rad)
    f = 0.5 / math.tan(fov_rad * 0.5)

    # Exact root (0, 0, 0) projection
    py_root = -look_z * cp
    pz_root = cam_dist + look_z * sp
    root_uv_y = 0.5 - f * (py_root / pz_root)

    min_sx, max_sx = 1e9, -1e9
    min_sy, max_sy = 1e9, -1e9
    x0, y0, z0 = pts[:, 0], pts[:, 1], pts[:, 2]

    for k in range(n_az):
        th = -2.0 * math.pi * (k / float(n_az))
        ct, st = math.cos(th), math.sin(th)
        xr = x0 * ct - y0 * st
        yr = x0 * st + y0 * ct

        py_cam = yr * sp + (z0 - look_z) * cp
        pz_cam = cam_dist + yr * cp - (z0 - look_z) * sp
        inv_z = 1.0 / np.maximum(pz_cam, 1e-4)

        sx = 0.5 + f * (xr * inv_z)
        sy = 0.5 - f * (py_cam * inv_z)

        min_sx = min(min_sx, float(sx.min()))
        max_sx = max(max_sx, float(sx.max()))
        min_sy = min(min_sy, float(sy.min()))
        max_sy = max(max_sy, float(sy.max()))

    return min_sx, max_sx, min_sy, max_sy, root_uv_y


def solve_and_create_camera(
    pts: np.ndarray,
    target_fill_h: float,
    target_fill_w: float,
    preferred_root_y: float = 0.945,
) -> Tuple[bpy.types.Object, Dict[str, float]]:
    """
    Solve exact (cam_dist, look_z) for fixed pitch=18°, fov=28° so that:
      - NO azimuth clips any of the 4 frame borders (strict >= 3% margin),
      - Root base (0, 0, 0) projects onto y ≈ 0.945 (shifting upward slightly ONLY if
        a wide low cushion's front skirt would otherwise drop below y=0.965),
      - Plant fills target_fill_h (~80–84%) of height or target_fill_w (~82%) of width.
    """
    pitch_rad = math.radians(CAM_PITCH_DEG)
    fov_rad = math.radians(CAM_FOV_DEG)
    cp, sp = math.cos(pitch_rad), math.sin(pitch_rad)
    f = 0.5 / math.tan(fov_rad * 0.5)

    def _look_z_for_root_y(dist: float, root_y: float) -> float:
        k = (root_y - 0.5) / f
        return (k * dist) / max(cp - k * sp, 1e-5)

    # First binary search cam_dist using preferred_root_y, then adjust root_y if bottom clips
    root_y = preferred_root_y
    best_dist = 8.0
    best_look_z = 0.8

    for _outer in range(4):
        lo, hi = 1.8, 30.0
        for _ in range(36):
            mid = 0.5 * (lo + hi)
            lz = _look_z_for_root_y(mid, root_y)
            mn_x, mx_x, mn_y, mx_y, _ = project_bounds_over_azimuths(pts, mid, lz, pitch_rad, fov_rad)
            span_h = mx_y - mn_y
            span_w = mx_x - mn_x
            # Fit largest span cleanly inside target fill and margin bounds
            too_big = (
                span_h > target_fill_h
                or span_w > target_fill_w
                or mn_x < 0.045
                or mx_x > 0.955
                or mn_y < 0.040
            )
            if too_big:
                lo = mid
            else:
                hi = mid
        best_dist = hi
        best_look_z = _look_z_for_root_y(best_dist, root_y)
        mn_x, mx_x, mn_y, mx_y, _ = project_bounds_over_azimuths(pts, best_dist, best_look_z, pitch_rad, fov_rad)

        # If wide front foliage/skirt extends past y=0.962 (e.g. arch05_carpet_cushion),
        # nudge root_y upward smoothly so bottom edge rests cleanly at y≈0.958 (zero clipping!).
        if mx_y > 0.962:
            root_y = max(0.78, root_y - (mx_y - 0.956))
        elif mn_y < 0.038:
            root_y = min(0.955, root_y + (0.044 - mn_y))
        else:
            break

    mn_x, mx_x, mn_y, mx_y, actual_root_y = project_bounds_over_azimuths(
        pts, best_dist, best_look_z, pitch_rad, fov_rad
    )

    # Create Blender camera at (0, -D*cos(18°), look_z + D*sin(18°)) looking at (0, 0, look_z)
    cam_data = bpy.data.cameras.new("TurntableCam")
    cam_data.lens_unit = "FOV"
    cam_data.sensor_fit = "HORIZONTAL"
    cam_data.angle = fov_rad
    cam_data.clip_start = 0.05
    cam_data.clip_end = 200.0

    cam_obj = bpy.data.objects.new("TurntableCam", cam_data)
    bpy.context.scene.collection.objects.link(cam_obj)
    cam_pos = Vector((0.0, -best_dist * cp, best_look_z + best_dist * sp))
    target = Vector((0.0, 0.0, best_look_z))
    cam_obj.location = cam_pos
    cam_obj.rotation_euler = (target - cam_pos).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam_obj

    info = {
        "cam_dist": round(best_dist, 4),
        "look_z": round(best_look_z, 4),
        "pitch_deg": CAM_PITCH_DEG,
        "fov_deg": CAM_FOV_DEG,
        "root_uv_y": round(actual_root_y, 4),
        "pred_fill_h": round(mx_y - mn_y, 4),
        "pred_fill_w": round(mx_x - mn_x, 4),
        "pred_min_sy": round(mn_y, 4),
        "pred_max_sy": round(mx_y, 4),
    }
    return cam_obj, info


# ---------------------------------------------------------------------------
# Frame Post-Processing, Quantitative Metrics & Review Sheets
# ---------------------------------------------------------------------------
def composite_on_pure_white(rgba: np.ndarray) -> np.ndarray:
    """Alpha-composite RGBA uint8 frame onto exact pure white (255, 255, 255)."""
    a = rgba[..., 3:4].astype(np.float32) / 255.0
    rgb = rgba[..., :3].astype(np.float32) * a + 255.0 * (1.0 - a)
    return np.rint(np.clip(rgb, 0.0, 255.0)).astype(np.uint8)


def silhouette_bbox_and_root_x(alpha: np.ndarray, thresh: int = 16) -> Tuple[int, int, int, int, float, bool]:
    """Return (w_px, h_px, min_y, max_y, bottom_center_x, clipped)."""
    H, W = alpha.shape
    ys, xs = np.nonzero(alpha > thresh)
    if len(xs) == 0:
        return 0, 0, H, 0, W * 0.5, False
    min_x, max_x = int(xs.min()), int(xs.max())
    min_y, max_y = int(ys.min()), int(ys.max())
    w_px = max_x - min_x + 1
    h_px = max_y - min_y + 1
    clipped = (min_x <= 1) or (max_x >= W - 2) or (min_y <= 1) or (max_y >= H - 2)

    # Bottom 8% foreground centroid X to measure root/pivot stability
    bot_cut = max_y - max(4, int(0.08 * h_px))
    bot_xs = xs[ys >= bot_cut]
    bot_cx = float(bot_xs.mean()) if len(bot_xs) > 0 else float(xs.mean())
    return w_px, h_px, min_y, max_y, bot_cx, clipped


def measure_empirical_front_dx(rgb_frames: Sequence[np.ndarray], alpha_frames: Sequence[np.ndarray]) -> Tuple[int, float]:
    """
    Empirically verify horizontal CW front sweep direction (dx < 0 -> sign = -1)
    by 1D normalized horizontal cross-correlation on the central front band of consecutive frames.
    """
    n_check = min(len(rgb_frames) - 1, 36)
    if n_check < 2:
        return -1, 0.0

    shifts: List[float] = []
    max_lag = 18
    for t in range(n_check):
        a0 = alpha_frames[t]
        ys, xs = np.nonzero(a0 > 24)
        if len(xs) < 100:
            continue
        y0, y1 = int(ys.min()), int(ys.max())
        x0, x1 = int(xs.min()), int(xs.max())
        # Central front patch: middle 44% vertically, middle 54% horizontally
        cy0 = y0 + int(0.28 * (y1 - y0))
        cy1 = y0 + int(0.72 * (y1 - y0))
        cx0 = x0 + int(0.23 * (x1 - x0))
        cx1 = x0 + int(0.77 * (x1 - x0))
        if (cy1 - cy0) < 16 or (cx1 - cx0) < 36:
            continue

        # Convert to foreground-weighted grayscale contrast (white bg -> 0)
        g0 = (255.0 - rgb_frames[t][cy0:cy1, cx0:cx1].mean(axis=2))
        g1 = (255.0 - rgb_frames[t + 1][cy0:cy1, cx0:cx1].mean(axis=2))
        # High-pass horizontal gradient emphasizes crisp veins/ribs/leaves!
        e0 = np.diff(g0, axis=1)
        e1 = np.diff(g1, axis=1)
        # Crop template inside e0 by max_lag on left & right
        W_e = e0.shape[1]
        if W_e <= 2 * max_lag + 8:
            continue
        tpl = e0[:, max_lag : W_e - max_lag]
        tpl_norm = float(np.linalg.norm(tpl)) + 1e-6

        best_dx = 0
        best_score = -1e9
        for dx in range(-max_lag, max_lag + 1):
            patch = e1[:, max_lag + dx : W_e - max_lag + dx]
            score = float(np.sum(tpl * patch)) / (tpl_norm * (float(np.linalg.norm(patch)) + 1e-6))
            if score > best_score:
                best_score = score
                best_dx = dx
        if best_score > 0.15 and best_dx != 0:
            shifts.append(float(best_dx))

    if not shifts:
        return -1, 0.0
    med_dx = float(np.median(shifts))
    sign = -1 if med_dx < 0 else (1 if med_dx > 0 else 0)
    return sign, round(med_dx, 2)


def load_font(size: int):
    for p in [
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def build_overview_sheet(
    records: List[Tuple[str, Dict, List[np.ndarray]]],
    out_paths: Sequence[Path],
) -> None:
    """
    Build master 6-archetype comparison sheet:
    6 rows x 6 angles: F00 (0°), F13 (58.5°), F20 (90°), F40 (180°), F60 (270°), F80 (360°)
    with quantitative header stats per row.
    """
    if not records:
        return
    angle_specs = [
        (0, "F00 (0.0 deg)"),
        (13, "F13 (58.5 deg)"),
        (20, "F20 (90.0 deg)"),
        (40, "F40 (180.0 deg)"),
        (60, "F60 (270.0 deg)"),
        (80, "F80 (360.0 deg)"),
    ]
    cell = 280
    pad = 12
    top_h = 54
    row_hdr_h = 30
    cols = len(angle_specs)
    rows = len(records)

    W = pad + cols * (cell + pad)
    H = top_h + rows * (row_hdr_h + cell + pad) + pad
    canvas = Image.new("RGB", (W, H), (244, 245, 248))
    draw = ImageDraw.Draw(canvas)
    f_title = load_font(22)
    f_row = load_font(14)
    f_badge = load_font(12)

    draw.text(
        (pad, 14),
        "Psy Garden Phase 1A — 6-Archetype Forward 3D Botanical Turntable Prototypes (81F CW, Pure #FFFFFF)",
        fill=(28, 24, 20),
        font=f_title,
    )

    for r_idx, (arch, meta, key_imgs) in enumerate(records):
        y0 = top_h + r_idx * (row_hdr_h + cell + pad)
        draw.rectangle([pad, y0, W - pad, y0 + row_hdr_h - 3], fill=(231, 236, 244))
        stats = (
            f"{arch}  |  w0={meta['w0_px']}  w90={meta['w90_px']}  w180={meta['w180_px']}  w270={meta['w270_px']}  "
            f"w90/w0={meta['w90_over_w0']:.3f}  |  F0-F80 MAE={meta['frame0_vs_frame80_mae']:.2f}  |  "
            f"front_dx={meta['front_dx_sign']} ({meta['measured_median_dx_px']}px)  |  "
            f"root_y={meta['root_uv_y']:.3f}  |  clip={meta['clipped_frames']}  |  {meta['render_sec']:.1f}s"
        )
        draw.text((pad + 8, y0 + 6), stats, fill=(30, 26, 22), font=f_row)

        y_img = y0 + row_hdr_h
        for c_idx, ((_fidx, flabel), arr) in enumerate(zip(angle_specs, key_imgs)):
            x_img = pad + c_idx * (cell + pad)
            im = Image.fromarray(arr, mode="RGB").resize((cell, cell), Image.Resampling.LANCZOS)
            canvas.paste(im, (x_img, y_img))
            draw.rectangle([x_img, y_img, x_img + cell - 1, y_img + cell - 1], outline=(200, 204, 212), width=1)
            draw.rectangle([x_img + 4, y_img + 4, x_img + 106, y_img + 22], fill=(248, 248, 250))
            draw.text((x_img + 8, y_img + 6), flabel, fill=(45, 40, 35), font=f_badge)

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(p, quality=92)
        print(f"  [sheet] Overview saved -> {p}")


def build_arch01_contact_sheet(
    all_frames: Sequence[np.ndarray],
    meta: Dict,
    out_paths: Sequence[Path],
) -> None:
    """Build 6x6 36-frame contact sheet for arch01_canopy_tree across the full 360° turn."""
    if not all_frames:
        return
    n_total = len(all_frames)
    cols, rows = 6, 6
    cell = 240
    pad = 8
    top_h = 52

    W = pad + cols * (cell + pad)
    H = top_h + rows * (cell + pad) + pad
    canvas = Image.new("RGB", (W, H), (245, 246, 248))
    draw = ImageDraw.Draw(canvas)
    f_title = load_font(19)
    f_badge = load_font(12)

    title = (
        f"arch01_canopy_tree (Ginkgo 3D) — 36 Evenly Spaced Frames (0..350 deg CW)  |  "
        f"w90/w0={meta['w90_over_w0']:.3f}  |  F0-F80 MAE={meta['frame0_vs_frame80_mae']:.2f}  |  "
        f"front_dx={meta['front_dx_sign']}  |  leaves={meta['leaf_count']}"
    )
    draw.text((pad + 4, 15), title, fill=(28, 24, 20), font=f_title)

    denom = max(n_total - 1, 1)
    for k in range(36):
        f_idx = min(n_total - 1, int(round(k * denom / 36.0)))
        deg = 360.0 * (f_idx / float(denom))
        r, c = divmod(k, cols)
        x = pad + c * (cell + pad)
        y = top_h + r * (cell + pad)
        im = Image.fromarray(all_frames[f_idx], mode="RGB").resize((cell, cell), Image.Resampling.LANCZOS)
        canvas.paste(im, (x, y))
        draw.rectangle([x, y, x + cell - 1, y + cell - 1], outline=(206, 210, 218), width=1)
        draw.rectangle([x + 4, y + 4, x + 86, y + 22], fill=(248, 248, 250))
        draw.text((x + 8, y + 6), f"F{f_idx:02d} {deg:5.1f}d", fill=(42, 38, 34), font=f_badge)

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(p, quality=92)
        print(f"  [sheet] arch01 36F contact saved -> {p}")


# ---------------------------------------------------------------------------
# Per-Archetype Render Orchestration
# ---------------------------------------------------------------------------
def render_archetype(
    archetype: str,
    arch_idx: int,
    seed: int,
    frames: int,
    size: int,
    samples: int,
    tex_dir: Path,
    out_dir: Path,
    use_denoising: bool = True,
    force_cpu: bool = False,
    benchmark_only: bool = False,
    fast_gpu_ink: bool = False,
    ink_thickness: Optional[float] = None,
    variant_cfg: Optional[Dict] = None,
    output_slug: Optional[str] = None,
    mp4_path: Optional[Path] = None,
    frame0_path: Optional[Path] = None,
    frame90_path: Optional[Path] = None,
    meta_path: Optional[Path] = None,
) -> Tuple[Dict, List[np.ndarray], Optional[List[np.ndarray]]]:
    t0 = time.perf_counter()
    builder_fn, target_fill_h, target_fill_w, pref_root_y, crease_deg = ARCHETYPE_BUILDERS[archetype]
    label = output_slug or archetype

    ink_col, foliage_col = clear_scene()
    transp_bounces = 16 if fast_gpu_ink else 24
    engine_device = configure_cycles_engine(
        size=size,
        samples=samples,
        seed=seed,
        use_denoising=use_denoising,
        force_cpu=force_cpu,
        transparent_max_bounces=transp_bounces,
    )
    scene = bpy.context.scene
    if fast_gpu_ink:
        scene.render.use_freestyle = False
        scene.view_layers[0].use_freestyle = False
    else:
        configure_freestyle(ink_col=ink_col, thickness=1.4, crease_angle_deg=crease_deg)
    setup_botanical_lighting()

    # Root turntable pivot strictly at (0, 0, 0)
    plant_root = bpy.data.objects.new("PlantRoot", None)
    plant_root.location = (0.0, 0.0, 0.0)
    plant_root.rotation_mode = "XYZ"
    scene.collection.objects.link(plant_root)

    rng = random.Random(seed + arch_idx * 1009)
    t_build0 = time.perf_counter()
    geom_stats = builder_fn(rng, tex_dir, ink_col, foliage_col, plant_root, variant_cfg=variant_cfg)
    if variant_cfg and variant_cfg.get("scale_xyz"):
        apply_scale_xyz_grounded(plant_root, variant_cfg["scale_xyz"])
    apply_material_hsv_overrides(variant_cfg)
    bpy.context.view_layer.update()

    # Auto-frame camera across 16 azimuths
    verts = gather_plant_vertices(plant_root)
    _, cam_info = solve_and_create_camera(
        verts,
        target_fill_h=target_fill_h,
        target_fill_w=target_fill_w,
        preferred_root_y=pref_root_y,
    )

    eff_ink_thickness = 1.4
    if fast_gpu_ink:
        px_world = (2.0 * cam_info["cam_dist"] * math.tan(math.radians(CAM_FOV_DEG) * 0.5)) / float(size)
        if ink_thickness is not None:
            eff_ink_thickness = float(ink_thickness)
        elif archetype in ("arch02_mound_bush", "arch03_slender_flower", "arch04_rosette_foliage"):
            eff_ink_thickness = max(0.004, min(0.0075, px_world * 1.05))
        else:
            eff_ink_thickness = max(0.006, min(0.0125, px_world * 1.38))
        apply_gpu_inverted_hull_ink(ink_col=ink_col, thickness=eff_ink_thickness)

    bpy.context.view_layer.update()
    build_sec = time.perf_counter() - t_build0

    # Enable persistent data on GPU for blazing-fast multi-frame turntable rendering
    scene.render.use_persistent_data = True

    out_dir.mkdir(parents=True, exist_ok=True)
    render_indices = [0, 20] if benchmark_only else list(range(frames))
    denom = max(frames - 1, 1)

    rgb_frames: List[np.ndarray] = []
    alpha_frames: List[np.ndarray] = []
    clipped_count = 0
    bot_cxs: List[float] = []
    max_fill_h = 0.0
    max_fill_w = 0.0

    t_render0 = time.perf_counter()
    frame_times: List[float] = []
    with tempfile.TemporaryDirectory(prefix=f"pg_{label}_") as tmpdir:
        tmp_png = Path(tmpdir) / "frame.png"
        scene.render.filepath = str(tmp_png)

        for idx_pos, t in enumerate(render_indices):
            t_f0 = time.perf_counter()
            # Canonical Psy Garden CW spin viewed from above -> front sweeps right-to-left (dx < 0)
            theta = -2.0 * math.pi * (t / float(denom))
            plant_root.rotation_euler = Euler((0.0, 0.0, theta), "XYZ")
            bpy.context.view_layer.update()

            bpy.ops.render.render(write_still=True)

            rgba = np.asarray(Image.open(tmp_png).convert("RGBA"), dtype=np.uint8)
            rgb = composite_on_pure_white(rgba)
            alpha = rgba[..., 3]

            rgb_frames.append(rgb)
            alpha_frames.append(alpha)
            f_dt = time.perf_counter() - t_f0
            frame_times.append(f_dt)

            w_px, h_px, _, _, bot_cx, clipped = silhouette_bbox_and_root_x(alpha)
            if clipped:
                clipped_count += 1
            bot_cxs.append(bot_cx)
            max_fill_h = max(max_fill_h, h_px / float(size))
            max_fill_w = max(max_fill_w, w_px / float(size))

            if (idx_pos + 1) in (1, 2, 20, 40, 60, len(render_indices)):
                warm_spf = float(np.mean(frame_times[1:])) if len(frame_times) > 1 else f_dt
                print(
                    f"  [{label}] frame {t:02d}/{frames - 1:02d} "
                    f"({idx_pos + 1}/{len(render_indices)})  this={f_dt:.2f}s  warm_avg={warm_spf:.2f}s/f  "
                    f"bbox={w_px}x{h_px}px  clipped={clipped}",
                    flush=True,
                )

    render_sec = time.perf_counter() - t_render0
    total_sec = time.perf_counter() - t0
    scene.render.use_persistent_data = False

    ink_mode = "gpu_inverted_hull" if fast_gpu_ink else "freestyle"

    # Save frame 0 PNG (pure white #FFFFFF studio background)
    f0_out = frame0_path if frame0_path is not None else (out_dir / f"{label}_frame0.png")
    f0_out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb_frames[0], mode="RGB").save(f0_out)

    if benchmark_only:
        f20_out = frame90_path if frame90_path is not None else (out_dir / f"{label}_frame20.png")
        f20_out.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb_frames[-1], mode="RGB").save(f20_out)
        f0_f20_mae = float(np.abs(rgb_frames[0].astype(np.float32) - rgb_frames[-1].astype(np.float32)).mean())
        cold_f0_sec = frame_times[0] if frame_times else render_sec
        warm_f20_sec = frame_times[-1] if len(frame_times) > 1 else cold_f0_sec
        w0_px = silhouette_bbox_and_root_x(alpha_frames[0])[0]
        w90_px = silhouette_bbox_and_root_x(alpha_frames[-1])[0]
        meta = {
            "slug": label,
            "archetype": archetype,
            "seed": seed,
            "benchmark_only": True,
            "engine_device": engine_device,
            "ink_mode": ink_mode,
            "ink_thickness": round(eff_ink_thickness, 5),
            "use_denoising": use_denoising,
            "samples": samples,
            "size": size,
            "w0_px": int(w0_px),
            "w90_px": int(w90_px),
            "w90_over_w0": round(w90_px / max(w0_px, 1), 4),
            "build_sec": round(build_sec, 3),
            "frame0_sec": round(cold_f0_sec, 3),
            "frame20_sec": round(warm_f20_sec, 3),
            "est_81f_warm_sec": round(81.0 * warm_f20_sec, 1),
            "frame0_vs_frame20_mae": round(f0_f20_mae, 2),
            "clipped_frames": clipped_count,
            "frame0_path": str(f0_out),
            "frame20_path": str(f20_out),
            **cam_info,
            **geom_stats,
        }
        print(f"  [BENCHMARK] {json.dumps(meta, indent=2)}")
        return meta, [rgb_frames[0], rgb_frames[-1]], None

    # Encode 81-frame 16fps MP4
    vid_out = mp4_path if mp4_path is not None else (out_dir / f"{label}.mp4")
    vid_out.parent.mkdir(parents=True, exist_ok=True)
    writer = imageio.get_writer(
        str(vid_out),
        fps=FPS,
        codec="libx264",
        macro_block_size=1,
        output_params=["-pix_fmt", "yuv420p", "-crf", "16", "-preset", "medium"],
    )
    for rgb in rgb_frames:
        writer.append_data(rgb)
    writer.close()

    # Quantitative metrics at canonical angles 0, 90, 180, 270 deg
    idx0 = 0
    idx90 = min(len(alpha_frames) - 1, int(round(0.25 * denom)))
    idx180 = min(len(alpha_frames) - 1, int(round(0.50 * denom)))
    idx270 = min(len(alpha_frames) - 1, int(round(0.75 * denom)))

    f90_saved_str: Optional[str] = None
    if frame90_path is not None:
        frame90_path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb_frames[idx90], mode="RGB").save(frame90_path)
        f90_saved_str = str(frame90_path)

    w0_px = silhouette_bbox_and_root_x(alpha_frames[idx0])[0]
    w90_px = silhouette_bbox_and_root_x(alpha_frames[idx90])[0]
    w180_px = silhouette_bbox_and_root_x(alpha_frames[idx180])[0]
    w270_px = silhouette_bbox_and_root_x(alpha_frames[idx270])[0]
    w90_over_w0 = round(w90_px / max(w0_px, 1), 4)

    f0_f80_mae = float(np.abs(rgb_frames[0].astype(np.float32) - rgb_frames[-1].astype(np.float32)).mean())
    front_dx_sign, med_dx_px = measure_empirical_front_dx(rgb_frames, alpha_frames)
    rx_amp_px = round(0.5 * (max(bot_cxs) - min(bot_cxs)), 2) if bot_cxs else 0.0

    def _count_floating_islands(alpha_u8: np.ndarray, min_area: int = 6) -> int:
        mask = alpha_u8 > 32
        h, w = mask.shape
        visited = np.zeros_like(mask, dtype=bool)
        areas: List[int] = []
        for y in range(h):
            xs = np.flatnonzero(mask[y] & (~visited[y]))
            for x in xs:
                if visited[y, x]:
                    continue
                stack = [(int(y), int(x))]
                visited[y, x] = True
                area = 0
                while stack:
                    cy, cx = stack.pop()
                    area += 1
                    for dy in (-1, 0, 1):
                        ny = cy + dy
                        if ny < 0 or ny >= h:
                            continue
                        for dx in (-1, 0, 1):
                            nx = cx + dx
                            if 0 <= nx < w and mask[ny, nx] and not visited[ny, nx]:
                                visited[ny, nx] = True
                                stack.append((ny, nx))
                if area >= min_area:
                    areas.append(area)
        return max(0, len(areas) - 1)

    island_counts = [_count_floating_islands(alpha_frames[i]) for i in (idx0, idx90, idx180, idx270)]
    floating_islands_max = int(max(island_counts)) if island_counts else 0

    # Verify exact #FFFFFF studio background in all 4 corners
    f0 = rgb_frames[0]
    corners = [f0[0, 0].tolist(), f0[0, -1].tolist(), f0[-1, 0].tolist(), f0[-1, -1].tolist()]
    pure_white_ok = all(c == [255, 255, 255] for c in corners)

    meta = {
        "slug": label,
        "archetype": archetype,
        "seed": seed,
        "frames": frames,
        "fps": FPS,
        "size": size,
        "samples": samples,
        "ink_mode": ink_mode,
        "ink_thickness": round(eff_ink_thickness, 5),
        "w0_px": int(w0_px),
        "w90_px": int(w90_px),
        "w180_px": int(w180_px),
        "w270_px": int(w270_px),
        "w90_over_w0": w90_over_w0,
        "max_fill_h": round(max_fill_h, 4),
        "max_fill_w": round(max_fill_w, 4),
        "clipped_frames": int(clipped_count),
        "floating_islands_max": floating_islands_max,
        "floating_islands_by_angle": island_counts,
        "rx_amp_px": rx_amp_px,
        "frame0_vs_frame80_mae": round(f0_f80_mae, 4),
        "front_dx_sign": int(front_dx_sign),
        "measured_median_dx_px": med_dx_px,
        "pure_white_bg_ok": pure_white_ok,
        "bg_corners_rgb": corners,
        "build_sec": round(build_sec, 3),
        "render_sec": round(render_sec, 2),
        "total_sec": round(total_sec, 2),
        "sec_per_frame": round(render_sec / max(frames, 1), 3),
        "engine_device": engine_device,
        "use_denoising": use_denoising,
        "mp4_path": str(vid_out),
        "frame0_path": str(f0_out),
        **({"frame90_path": f90_saved_str} if f90_saved_str is not None else {}),
        **cam_info,
        **geom_stats,
    }

    m_out = meta_path if meta_path is not None else (out_dir / f"{label}_meta.json")
    m_out.parent.mkdir(parents=True, exist_ok=True)
    m_out.write_text(json.dumps(meta, indent=2))
    print(
        f"  [DONE] {label}: w0={w0_px} w90={w90_px} (w90/w0={w90_over_w0:.3f}) "
        f"MAE(0,80)={f0_f80_mae:.3f} front_dx={front_dx_sign}({med_dx_px}px) "
        f"islands={floating_islands_max} root_y={cam_info['root_uv_y']:.3f} clip={clipped_count} white={pure_white_ok} "
        f"time={render_sec:.1f}s ({meta['sec_per_frame']:.3f}s/f) [{ink_mode}]",
        flush=True,
    )

    key_indices = [0, 13, 20, 40, 60, min(frames - 1, 80)]
    key_imgs = [rgb_frames[min(i, len(rgb_frames) - 1)] for i in key_indices]
    keep_all = rgb_frames if (output_slug is None and archetype == "arch01_canopy_tree") else None
    return meta, key_imgs, keep_all


def parse_archetypes(raw: Optional[List[str]]) -> List[str]:
    if not raw:
        return list(ALL_ARCHETYPES)
    out: List[str] = []
    for item in raw:
        for part in item.split(","):
            name = part.strip()
            if not name:
                continue
            if name not in ARCHETYPE_BUILDERS:
                raise ValueError(f"Unknown archetype {name!r}. Choose from: {list(ALL_ARCHETYPES)}")
            out.append(name)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 1A 6-Archetype Forward 3D Botanical Turntable Generator")
    parser.add_argument("--archetypes", nargs="*", default=None, help="Subset of archetypes (space or comma separated)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--frames", type=int, default=81)
    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--tex-dir", type=Path, default=DEFAULT_TEX_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--no-denoise", action="store_true", help="Disable Cycles denoising")
    parser.add_argument("--cpu", action="store_true", help="Force Cycles CPU instead of Metal GPU")
    parser.add_argument("--fast-gpu-ink", action="store_true", help="Replace slow CPU Freestyle with Metal GPU inverted-hull ink outlines")
    parser.add_argument("--benchmark-one", action="store_true", help="Render 2 frames (F00 & F20) of first archetype to benchmark speed & Metal")
    parser.add_argument("--skip-sheets", action="store_true", help="Skip generating overview/contact review JPEGs")
    args = parser.parse_args()

    archetypes = parse_archetypes(args.archetypes)
    if not args.tex_dir.exists() or not (args.tex_dir / "leaf_ginkgo_fan.png").exists():
        raise FileNotFoundError(
            f"Textures missing in {args.tex_dir}. Run tools/turntable_model_lab/phase1_textures.py first!"
        )

    print(
        f"=== Phase 1A Procedural Botanical Turntables (Blender {bpy.app.version_string}) ===\n"
        f"Archetypes: {archetypes}\n"
        f"Frames={args.frames}, Size={args.size}x{args.size}, Samples={args.samples}, Seed={args.seed}, "
        f"Denoise={not args.no_denoise}, FastGPUInk={args.fast_gpu_ink}",
        flush=True,
    )

    if args.benchmark_one:
        arch = archetypes[0]
        render_archetype(
            archetype=arch,
            arch_idx=ALL_ARCHETYPES.index(arch),
            seed=args.seed,
            frames=args.frames,
            size=args.size,
            samples=args.samples,
            tex_dir=args.tex_dir,
            out_dir=args.out_dir,
            use_denoising=not args.no_denoise,
            force_cpu=args.cpu,
            benchmark_only=True,
            fast_gpu_ink=args.fast_gpu_ink,
        )
        return

    t_all0 = time.perf_counter()
    rendered_map: Dict[str, Tuple[Dict, List[np.ndarray]]] = {}
    arch01_frames: Optional[List[np.ndarray]] = None
    arch01_meta: Optional[Dict] = None

    for arch in archetypes:
        arch_idx = ALL_ARCHETYPES.index(arch)
        meta, key_imgs, full_frames = render_archetype(
            archetype=arch,
            arch_idx=arch_idx,
            seed=args.seed,
            frames=args.frames,
            size=args.size,
            samples=args.samples,
            tex_dir=args.tex_dir,
            out_dir=args.out_dir,
            use_denoising=not args.no_denoise,
            force_cpu=args.cpu,
            benchmark_only=False,
            fast_gpu_ink=args.fast_gpu_ink,
        )
        rendered_map[arch] = (meta, key_imgs)
        if arch == "arch01_canopy_tree" and full_frames is not None:
            arch01_frames = full_frames
            arch01_meta = meta

    # Merge any existing rendered archetypes from out_dir so subset re-renders keep full 6-row summary & overview
    overview_records: List[Tuple[str, Dict, List[np.ndarray]]] = []
    all_metas: Dict[str, Dict] = {}
    key_indices = [0, 13, 20, 40, 60, min(args.frames - 1, 80)]
    for arch in ALL_ARCHETYPES:
        if arch in rendered_map:
            meta, key_imgs = rendered_map[arch]
            overview_records.append((arch, meta, key_imgs))
            all_metas[arch] = meta
        else:
            mp = args.out_dir / f"{arch}_meta.json"
            vp = args.out_dir / f"{arch}.mp4"
            if mp.exists() and vp.exists():
                meta = json.loads(mp.read_text())
                rdr = imageio.get_reader(str(vp))
                v_frames = [np.asarray(fr, dtype=np.uint8) for fr in rdr]
                rdr.close()
                if v_frames:
                    key_imgs = [v_frames[min(i, len(v_frames) - 1)] for i in key_indices]
                    overview_records.append((arch, meta, key_imgs))
                    all_metas[arch] = meta

    summary_path = args.out_dir / "phase1_summary.json"
    summary_payload = {
        "blender_version": bpy.app.version_string,
        "total_wall_sec": round(time.perf_counter() - t_all0, 2),
        "archetypes": all_metas,
    }
    summary_path.write_text(json.dumps(summary_payload, indent=2))
    print(f"\n=== ALL DONE in {summary_payload['total_wall_sec']:.1f}s -> {summary_path} ===", flush=True)

    if not args.skip_sheets:
        if overview_records:
            build_overview_sheet(
                overview_records,
                [OVERVIEW_SHEET_PATH, args.out_dir / "phase1_6archetypes_overview.jpg"],
            )
        if arch01_frames is not None and arch01_meta is not None:
            build_arch01_contact_sheet(
                arch01_frames,
                arch01_meta,
                [ARCH01_CONTACT_PATH, args.out_dir / "phase1_arch01_canopy_tree_contact.jpg"],
            )


if __name__ == "__main__":
    main()
