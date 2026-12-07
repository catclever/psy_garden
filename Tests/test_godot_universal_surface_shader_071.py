import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GODOT_BIN = "/usr/local/bin/godot4"

GARDEN_PATH = REPO_ROOT / "godot" / "Garden.gd"
PLANT_PATH = REPO_ROOT / "godot" / "Plant.gd"
SHADER_PATH = REPO_ROOT / "godot" / "plant_foliage.gdshader"
LIGHT_DEMO_HTML = REPO_ROOT / "src" / "light_demo.html"
WEB_PCK_PATH = REPO_ROOT / "src" / "godot_web" / "index.pck"


VERIFY_GDSCRIPT = r"""extends SceneTree

func _init():
	var shader = load("res://plant_foliage.gdshader")
	if shader == null:
		push_error("VERIFY_FAIL: Could not load plant_foliage.gdshader")
		quit(1)
		return

	var PlantScript = load("res://Plant.gd")
	var lut: ImageTexture = PlantScript.get_shared_material_lut()
	if lut == null or lut.get_width() != 256 or lut.get_height() != 2:
		push_error("VERIFY_FAIL: Material LUT must be 256x2 ImageTexture")
		quit(1)
		return

	var lut_img: Image = lut.get_image()
	# Verify Botanical (1=WOOD_BARK, 3=FOLIAGE_LEAF, 4=PETAL_VELVET, 5=FRUIT_WAX, 6=SPORE_BIOLUM)
	var wood0: Color = lut_img.get_pixel(1, 0)
	if wood0.r > 0.02 or wood0.b < 0.85:
		push_error("VERIFY_FAIL: WOOD_BARK LUT row 0 mismatch: %s" % str(wood0))
		quit(1)
		return
	var leaf0: Color = lut_img.get_pixel(3, 0)
	if abs(leaf0.r - 0.72) > 0.02 or abs(leaf0.b - 0.10) > 0.02:
		push_error("VERIFY_FAIL: FOLIAGE_LEAF LUT row 0 mismatch: %s" % str(leaf0))
		quit(1)
		return
	var petal0: Color = lut_img.get_pixel(4, 0)
	if abs(petal0.r - 0.85) > 0.02 or abs(petal0.a - 0.50) > 0.02:
		push_error("VERIFY_FAIL: PETAL_VELVET LUT row 0 mismatch: %s" % str(petal0))
		quit(1)
		return
	var spore0: Color = lut_img.get_pixel(6, 0)
	if abs(spore0.a - 0.70) > 0.02:
		push_error("VERIFY_FAIL: SPORE_BIOLUM glow_mult*0.5 mismatch: %s" % str(spore0))
		quit(1)
		return
	# Verify Character (16=HUMAN_SKIN, 19=EYE_SCLERA)
	var skin0: Color = lut_img.get_pixel(16, 0)
	var sclera0: Color = lut_img.get_pixel(19, 0)
	if skin0.b < 0.90 or sclera0.b < 0.95:
		push_error("VERIFY_FAIL: Character tint_resist mismatch")
		quit(1)
		return
	# Verify Garment/Accessory (52=METAL_GOLD_SILVER, 53=JADE_GEM) & Props (98=PAPER_LANTERN)
	var metal1: Color = lut_img.get_pixel(52, 1)
	var jade0: Color = lut_img.get_pixel(53, 0)
	var lantern0: Color = lut_img.get_pixel(98, 0)
	if metal1.r < 0.95 or abs(jade0.r - 0.78) > 0.02 or abs(lantern0.a - 0.75) > 0.02:
		push_error("VERIFY_FAIL: Metal/Jade/Lantern LUT mismatch")
		quit(1)
		return

	var main_scene = load("res://Main.tscn")
	if not main_scene:
		push_error("VERIFY_FAIL: Could not load res://Main.tscn")
		quit(1)
		return
	var garden = main_scene.instantiate()
	get_root().add_child(garden)

	await process_frame
	await process_frame
	await process_frame

	if garden.active_plants.size() != 36:
		push_error("VERIFY_FAIL: Expected 36 active_plants, got %d" % garden.active_plants.size())
		quit(1)
		return

	# Check HUD controls added in 071
	var vbox = garden.get_node_or_null("HUD/MarginContainer/VBoxContainer")
	for node_name in ["MoodPresetRow", "BtnDyeMode", "SoulGlowLabel", "SoulGlowSlider"]:
		if vbox == null or vbox.get_node_or_null(node_name) == null:
			push_error("VERIFY_FAIL: Missing HUD node %s" % node_name)
			quit(1)
			return

	# Check backward compatibility on legacy 3-layer & legacy 36F plants
	var legacy_36f = null
	var legacy_static = null
	for p in garden.active_plants:
		var has_surf_cfg: bool = p.is_video_atlas and str(garden.video36_by_id.get(p.plant_id, {}).get("surface_atlas_file", "")) != ""
		if not has_surf_cfg and p.has_surface_map:
			push_error("VERIFY_FAIL: Existing plants without surface_atlas_file must keep has_surface_map=false")
			quit(1)
			return
		if p.is_video_atlas and not has_surf_cfg and legacy_36f == null:
			legacy_36f = p
		elif not p.is_video_atlas and legacy_static == null:
			legacy_static = p

	if legacy_36f == null:
		for p in garden.active_plants:
			if p.is_video_atlas:
				legacy_36f = p
				break

	if legacy_36f == null or legacy_static == null:
		push_error("VERIFY_FAIL: Expected both 36F and static plants in regular garden")
		quit(1)
		return

	# Verify uv_x_range and uv_y_range update on 36F orbit
	garden._set_orbit_target(90.0, true)
	garden._process(0.05)
	var gmat_legacy = legacy_36f.sprite_green.material as ShaderMaterial
	var uxr_90: Vector2 = gmat_legacy.get_shader_parameter("uv_x_range")
	var uyr_90: Vector2 = gmat_legacy.get_shader_parameter("uv_y_range")
	if uxr_90.y <= uxr_90.x or uyr_90.y <= uyr_90.x:
		push_error("VERIFY_FAIL: Invalid uv_x_range/uv_y_range on 36F plant")
		quit(1)
		return

	# Test surface-mapped plant behavior with synthetic 1320x1320 surface map
	var surf_img := Image.create(1320, 1320, false, Image.FORMAT_RGBA8)
	surf_img.fill(Color(3.0 / 255.0, 1.0 / 255.0, 0.80, 0.50))
	var surf_tex := ImageTexture.create_from_image(surf_img)

	legacy_36f.set_surface_map(surf_tex)
	if not legacy_36f.has_surface_map:
		push_error("VERIFY_FAIL: set_surface_map did not enable has_surface_map")
		quit(1)
		return
	if gmat_legacy.get_shader_parameter("has_surface_map") != true:
		push_error("VERIFY_FAIL: Shader uniform has_surface_map not true")
		quit(1)
		return
	if gmat_legacy.get_shader_parameter("surface_tex_size") != Vector2(1320.0, 1320.0):
		push_error("VERIFY_FAIL: Shader surface_tex_size mismatch")
		quit(1)
		return

	# Verify Slot 0 stays locked even if caller passes non-zero strength at index 0
	var cols := [Color.RED, Color(0.2, 0.8, 0.3), Color(0.9, 0.3, 0.6), Color(0.95, 0.8, 0.2)]
	var strs := [0.99, 0.85, 0.90, 0.70]
	var mods := [1, 1, 0, 1]
	legacy_36f.set_slot_palette(cols, strs, mods)
	var shader_cols: PackedColorArray = gmat_legacy.get_shader_parameter("slot_colors")
	var shader_modes: PackedInt32Array = gmat_legacy.get_shader_parameter("slot_modes")
	if shader_cols.size() != 8 or shader_modes.size() != 8:
		push_error("VERIFY_FAIL: slot_colors / slot_modes size must be 8")
		quit(1)
		return
	if shader_cols[0].a > 0.001:
		push_error("VERIFY_FAIL: Slot 0 (SLOT_LOCKED) must remain locked with strength 0")
		quit(1)
		return
	if abs(shader_cols[1].a - 0.85) > 0.01 or shader_modes[1] != 1 or shader_modes[2] != 0:
		push_error("VERIFY_FAIL: Slot 1/2 palette parameters mismatch")
		quit(1)
		return

	# Verify Soul Glow + automatic selection boost
	legacy_36f.set_soul_glow(0.60, Color(0.7, 0.9, 1.0))
	var glow_base: float = float(gmat_legacy.get_shader_parameter("soul_glow_intensity"))
	if abs(glow_base - 0.60) > 0.01:
		push_error("VERIFY_FAIL: Base soul_glow_intensity mismatch: %f" % glow_base)
		quit(1)
		return
	legacy_36f.is_selected = true
	var glow_sel: float = float(gmat_legacy.get_shader_parameter("soul_glow_intensity"))
	if glow_sel <= glow_base + 0.1:
		push_error("VERIFY_FAIL: Expected selection boost on soul_glow_intensity (%f -> %f)" % [glow_base, glow_sel])
		quit(1)
		return
	legacy_36f.is_selected = false
	var glow_unsel: float = float(gmat_legacy.get_shader_parameter("soul_glow_intensity"))
	if abs(glow_unsel - 0.60) > 0.01:
		push_error("VERIFY_FAIL: Deselection did not restore soul_glow_intensity")
		quit(1)
		return

	# Verify HUD mood presets & dye mode toggle
	garden.apply_mood_preset("autumn")
	if garden.hud_mood_preset != "autumn":
		push_error("VERIFY_FAIL: apply_mood_preset autumn failed")
		quit(1)
		return
	garden._on_dye_mode_pressed()
	if garden.hud_dye_mode != 1 or garden.btn_dye_mode.text != "Dye Mode: Full Dye":
		push_error("VERIFY_FAIL: _on_dye_mode_pressed failed")
		quit(1)
		return
	garden.apply_mood_preset("natural")
	if garden.hud_dye_mode != 0 or garden.hud_soul_glow > 0.01:
		push_error("VERIFY_FAIL: Natural preset reset failed")
		quit(1)
		return

	# Verify PsyGardenBridge spawn_plant with slot_palette/soul_glow and set_material_palette
	garden.handle_bridge_command(JSON.stringify({"type": "clear_garden", "payload": {}}))
	await process_frame

	var res_spawn: Dictionary = garden.handle_bridge_command(JSON.stringify({
		"type": "spawn_plant",
		"payload": {
			"plant_id": "plant_0005",
			"courtyard_x": -100.0,
			"courtyard_y": 80.0,
			"slot_palette": {
				"slots": {
					"1": {"color": "#3d8b55", "strength": 0.9, "mode": 1},
					"2": {"color": "#e85d75", "strength": 0.8, "mode": 0}
				}
			},
			"soul_glow": {"intensity": 0.75, "color": "#ffd27f"}
		}
	}))
	if not res_spawn.get("ok", false) or garden.active_plants.size() != 1:
		push_error("VERIFY_FAIL: spawn_plant with slot_palette/soul_glow failed: %s" % str(res_spawn))
		quit(1)
		return
	var sp_p = garden.active_plants[0]
	sp_p.set_surface_map(surf_tex)
	var sp_mat = sp_p.sprite_green.material as ShaderMaterial
	var sp_cols: PackedColorArray = sp_mat.get_shader_parameter("slot_colors")
	if abs(sp_cols[1].a - 0.9) > 0.01 or abs(float(sp_mat.get_shader_parameter("soul_glow_intensity")) - 0.75) > 0.01:
		push_error("VERIFY_FAIL: spawn_plant slot_palette / soul_glow did not persist across set_surface_map")
		quit(1)
		return

	var res_pal: Dictionary = garden.handle_bridge_command(JSON.stringify({
		"type": "set_material_palette",
		"payload": {
			"plant_id": "plant_0005",
			"slots": {"1": {"color": "#8844aa", "strength": 0.95, "mode": 1}},
			"soul_glow_intensity": 1.1,
			"lantern_optical_strength": 1.4
		}
	}))
	if not res_pal.get("ok", false) or int(res_pal.get("updated_count", 0)) != 1:
		push_error("VERIFY_FAIL: set_material_palette failed: %s" % str(res_pal))
		quit(1)
		return
	if abs(float(sp_mat.get_shader_parameter("lantern_optical_strength")) - 1.4) > 0.01:
		push_error("VERIFY_FAIL: lantern_optical_strength not updated")
		quit(1)
		return

	var res_state: Dictionary = garden.handle_bridge_command(JSON.stringify({"type": "get_state", "payload": {}}))
	var plants_state: Array = res_state.get("plants", [])
	if plants_state.size() != 1 or not plants_state[0].get("has_surface_map", false):
		push_error("VERIFY_FAIL: get_state missing has_surface_map=true: %s" % str(res_state))
		quit(1)
		return

	print("VERIFY_OK: Universal multi-material dual-layer shader, LUT, HUD, and bridge verified!")
	quit(0)
"""


class TestGodotUniversalSurfaceShader071(unittest.TestCase):
    def test_pure_ascii_and_shader_contracts(self):
        for path in (GARDEN_PATH, PLANT_PATH):
            content = path.read_text(encoding="utf-8")
            non_ascii = [(idx, ch) for idx, ch in enumerate(content) if ord(ch) >= 128]
            self.assertEqual(non_ascii, [], f"Non-ASCII found in {path.name}: {non_ascii[:10]}")

        garden_src = GARDEN_PATH.read_text(encoding="utf-8")
        self.assertIn('const LAB_ASSET_VER: String = "072"', garden_src)
        self.assertIn("surface_atlas_file", garden_src)
        self.assertIn("set_material_palette", garden_src)

        plant_src = PLANT_PATH.read_text(encoding="utf-8")
        for sym in (
            "get_shared_material_lut",
            "set_surface_map",
            "set_slot_palette",
            "set_soul_glow",
            "uv_x_range",
            "uv_y_range",
        ):
            self.assertIn(sym, plant_src, f"Missing symbol in Plant.gd: {sym}")

        shader_src = SHADER_PATH.read_text(encoding="utf-8")
        for sym in (
            "has_surface_map",
            "surface_tex",
            "material_lut",
            "uv_x_range",
            "uv_y_range",
            "surface_tex_size",
            "slot_colors[8]",
            "slot_modes[8]",
            "soul_glow_intensity",
            "soul_glow_color",
            "lantern_optical_strength",
            "varying vec4 v_mat_props;",
            "texelFetch(",
            "eval_surface_tap",
            "srgb_to_linear",
            "linear_to_srgb",
            "linear_srgb_to_oklab",
            "oklab_to_linear_srgb",
            "cbrt_safe",
        ):
            self.assertIn(sym, shader_src, f"Missing symbol in plant_foliage.gdshader: {sym}")

        demo_html = LIGHT_DEMO_HTML.read_text(encoding="utf-8")
        self.assertIn("v=072", demo_html)
        self.assertIn("setMaterialPalette", demo_html)

        self.assertTrue(WEB_PCK_PATH.exists(), "Exported Web PCK missing")
        self.assertGreater(WEB_PCK_PATH.stat().st_size, 100_000, "Exported Web PCK unexpectedly small")

    def test_godot_headless_surface_shader_and_bridge(self):
        self.assertTrue(os.path.exists(GODOT_BIN), f"Godot 4 binary not found at {GODOT_BIN}")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            tmp_godot = tmp_root / "godot"
            shutil.copytree(
                REPO_ROOT / "godot",
                tmp_godot,
                ignore=shutil.ignore_patterns("*_task_*"),
            )

            tmp_src = tmp_root / "src"
            tmp_src.mkdir(parents=True, exist_ok=True)
            os.symlink(REPO_ROOT / "src" / "assets", tmp_src / "assets")

            env = os.environ.copy()
            env["GODOT_SILENCE_ROOT_WARNING"] = "1"

            verify_path = tmp_godot / "test_verify_surface_shader_071.gd"
            verify_path.write_text(VERIFY_GDSCRIPT, encoding="utf-8")

            res_verify = subprocess.run(
                [
                    GODOT_BIN,
                    "--headless",
                    "--path",
                    str(tmp_godot),
                    "--script",
                    "res://test_verify_surface_shader_071.gd",
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )
            verify_output = res_verify.stdout + "\n" + res_verify.stderr
            self.assertEqual(res_verify.returncode, 0, f"Godot surface shader verify failed:\n{verify_output}")
            self.assertIn("VERIFY_OK:", verify_output, f"Missing VERIFY_OK in output:\n{verify_output}")
            for bad_token in ["SCRIPT ERROR", "Parse Error", "VERIFY_FAIL", "ERROR:", "SHADER ERROR"]:
                self.assertNotIn(
                    bad_token,
                    verify_output,
                    f"Unexpected Godot error ({bad_token}):\n{verify_output}",
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
