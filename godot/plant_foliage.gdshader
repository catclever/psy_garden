shader_type canvas_item;

uniform vec4 tint_color : source_color = vec4(1.0);
uniform float root_uv_y = 1.0;
uniform float occlusion_height = 0.0;
uniform float occlusion_darken = 0.0;
uniform vec3 shadow_ambient_color : source_color = vec3(0.28, 0.34, 0.42);
uniform float xray_alpha : hint_range(0.15, 1.0) = 1.0;
uniform float crossfade_alpha : hint_range(0.0, 1.0) = 1.0;
uniform vec2 uv_y_range = vec2(0.0, 1.0);
uniform vec2 uv_x_range = vec2(0.0, 1.0);

uniform bool has_surface_map = false;
uniform sampler2D surface_tex : filter_nearest, repeat_disable;
uniform sampler2D material_lut : filter_nearest, repeat_disable;
uniform vec2 surface_tex_size = vec2(1320.0, 1320.0);
uniform vec4 slot_colors[8];
uniform int slot_modes[8];
uniform float soul_glow_intensity : hint_range(0.0, 2.0) = 0.0;
uniform vec3 soul_glow_color : source_color = vec3(1.0, 0.88, 0.58);
uniform float lantern_optical_strength : hint_range(0.0, 2.0) = 1.0;

varying vec4 v_mat_props;

vec3 srgb_to_linear(vec3 c) {
	vec3 cs = clamp(c, vec3(0.0), vec3(1.0));
	vec3 lo = cs / 12.92;
	vec3 hi = pow(max((cs + vec3(0.055)) / 1.055, vec3(0.0)), vec3(2.4));
	return mix(lo, hi, step(vec3(0.04045), cs));
}

vec3 linear_to_srgb(vec3 c) {
	vec3 cl = clamp(c, vec3(0.0), vec3(1.0));
	vec3 lo = cl * 12.92;
	vec3 hi = 1.055 * pow(max(cl, vec3(0.0)), vec3(1.0 / 2.4)) - vec3(0.055);
	return mix(lo, hi, step(vec3(0.0031308), cl));
}

vec3 cbrt_safe(vec3 v) {
	return sign(v) * pow(max(abs(v), vec3(1e-7)), vec3(1.0 / 3.0));
}

vec3 linear_srgb_to_oklab(vec3 c) {
	float l = 0.4122214708 * c.r + 0.5363325363 * c.g + 0.0514459929 * c.b;
	float m = 0.2119034982 * c.r + 0.6806995451 * c.g + 0.1073969566 * c.b;
	float s = 0.0883024619 * c.r + 0.2817188376 * c.g + 0.6299787005 * c.b;
	vec3 lms_c = cbrt_safe(vec3(l, m, s));
	float L = 0.2104542553 * lms_c.x + 0.7936177850 * lms_c.y - 0.0040720468 * lms_c.z;
	float a = 1.9779984951 * lms_c.x - 2.4285922050 * lms_c.y + 0.4505937099 * lms_c.z;
	float b = 0.0259040371 * lms_c.x + 0.7827717662 * lms_c.y - 0.8086757660 * lms_c.z;
	return vec3(L, a, b);
}

vec3 oklab_to_linear_srgb(vec3 lab) {
	float l_ = lab.x + 0.3963377774 * lab.y + 0.2158037573 * lab.z;
	float m_ = lab.x - 0.1055613458 * lab.y - 0.0638541728 * lab.z;
	float s_ = lab.x - 0.0894841775 * lab.y - 1.2914855480 * lab.z;
	float l = l_ * l_ * l_;
	float m = m_ * m_ * m_;
	float s = s_ * s_ * s_;
	return vec3(
		4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
		-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
		-0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
	);
}

void eval_surface_tap(
	ivec2 tc,
	vec3 base_srgb,
	vec3 base_lab,
	out vec3 out_col,
	out vec4 out_props,
	out float out_glow
) {
	vec4 surf = texelFetch(surface_tex, tc, 0);
	int mat_id = clamp(int(round(surf.r * 255.0)), 0, 255);
	int slot_id = clamp(int(round(surf.g * 255.0)), 0, 255);
	float b_trans = surf.b;
	float a_glow = surf.a;

	vec4 lut0 = texelFetch(material_lut, ivec2(mat_id, 0), 0);
	vec4 lut1 = texelFetch(material_lut, ivec2(mat_id, 1), 0);

	float sss = lut0.r;
	float spec = lut0.g;
	float tint_resist = lut0.b;
	float glow_mult = lut0.a * 2.0;
	float metallic = lut1.r;
	float ink_protect = lut1.b;

	float b_ink = 1.0 - smoothstep(0.05, 0.25, b_trans);
	float dark_ink = 1.0 - smoothstep(0.10, 0.28, base_lab.x);
	float ink_mask = clamp(max(b_ink * 0.90, dark_ink * 0.78) * ink_protect, 0.0, 1.0);

	out_props = vec4(sss * b_trans, spec * (0.35 + 0.65 * b_trans), ink_mask, metallic);
	out_glow = a_glow * glow_mult;
	out_col = base_srgb;

	if (slot_id > 0 && slot_id < 8) {
		vec4 sc = slot_colors[slot_id];
		float strength = clamp(sc.a, 0.0, 1.0);
		float dye_weight = strength * (1.0 - tint_resist) * (1.0 - ink_mask);
		if (dye_weight > 0.001) {
			vec3 target_lab = linear_srgb_to_oklab(srgb_to_linear(sc.rgb));
			int smode = slot_modes[slot_id];
			vec3 recolored_lab;
			if (smode == 1) {
				float dyed_L = mix(base_lab.x, clamp(base_lab.x * mix(0.68, 1.32, target_lab.x), 0.04, 0.98), 0.42);
				float shade_scale = clamp(0.55 + 0.65 * base_lab.x, 0.30, 1.15);
				vec2 dyed_ab = target_lab.yz * shade_scale;
				recolored_lab = mix(base_lab, vec3(dyed_L, dyed_ab), dye_weight);
			} else {
				float mood_L = mix(base_lab.x, clamp(base_lab.x * (0.78 + 0.40 * target_lab.x), 0.05, 0.98), dye_weight * 0.30);
				vec2 mood_ab = mix(base_lab.yz, target_lab.yz, dye_weight * 0.75);
				recolored_lab = vec3(mood_L, mood_ab);
			}
			out_col = linear_to_srgb(oklab_to_linear_srgb(recolored_lab));
		}
	}
}

void fragment() {
	vec4 tex_color = texture(TEXTURE, UV);
	float alpha = tex_color.a;
	vec3 base_color = tex_color.rgb * tint_color.rgb;
	vec3 soul_add = vec3(0.0);
	v_mat_props = vec4(0.0);

	if (has_surface_map && alpha > 0.001) {
		vec3 base_srgb = tex_color.rgb;
		vec3 base_lab = linear_srgb_to_oklab(srgb_to_linear(base_srgb));

		vec2 tex_dim = max(surface_tex_size, vec2(1.0));
		int tex_w_max = max(0, int(tex_dim.x) - 1);
		int tex_h_max = max(0, int(tex_dim.y) - 1);
		int min_tx = clamp(int(floor(uv_x_range.x * tex_dim.x + 0.001)), 0, tex_w_max);
		int max_tx = clamp(int(ceil(uv_x_range.y * tex_dim.x - 0.001)) - 1, min_tx, tex_w_max);
		int min_ty = clamp(int(floor(uv_y_range.x * tex_dim.y + 0.001)), 0, tex_h_max);
		int max_ty = clamp(int(ceil(uv_y_range.y * tex_dim.y - 0.001)) - 1, min_ty, tex_h_max);

		vec2 clamped_uv = clamp(UV, vec2(uv_x_range.x, uv_y_range.x), vec2(uv_x_range.y, uv_y_range.y));
		vec2 f_coord = clamped_uv * tex_dim - vec2(0.5);
		vec2 f_floor = floor(f_coord);
		vec2 frac = clamp(f_coord - f_floor, vec2(0.0), vec2(1.0));

		int ix0 = clamp(int(f_floor.x), min_tx, max_tx);
		int ix1 = clamp(int(f_floor.x) + 1, min_tx, max_tx);
		int iy0 = clamp(int(f_floor.y), min_ty, max_ty);
		int iy1 = clamp(int(f_floor.y) + 1, min_ty, max_ty);

		vec3 c00; vec4 p00; float g00;
		vec3 c10; vec4 p10; float g10;
		vec3 c01; vec4 p01; float g01;
		vec3 c11; vec4 p11; float g11;

		eval_surface_tap(ivec2(ix0, iy0), base_srgb, base_lab, c00, p00, g00);
		eval_surface_tap(ivec2(ix1, iy0), base_srgb, base_lab, c10, p10, g10);
		eval_surface_tap(ivec2(ix0, iy1), base_srgb, base_lab, c01, p01, g01);
		eval_surface_tap(ivec2(ix1, iy1), base_srgb, base_lab, c11, p11, g11);

		base_color = mix(mix(c00, c10, frac.x), mix(c01, c11, frac.x), frac.y);
		v_mat_props = mix(mix(p00, p10, frac.x), mix(p01, p11, frac.x), frac.y);
		float soul_mask = mix(mix(g00, g10, frac.x), mix(g01, g11, frac.x), frac.y);

		float breath = 0.82 + 0.18 * sin(TIME * 2.6);
		soul_add = soul_glow_color * (soul_mask * soul_glow_intensity * breath);
	}

	// Canopy shadow reception
	float local_uv_y = clamp((UV.y - uv_y_range.x) / max(uv_y_range.y - uv_y_range.x, 0.0001), 0.0, 1.0);
	float h_norm = clamp((root_uv_y - local_uv_y) / max(root_uv_y, 0.01), 0.0, 1.0);
	float in_shadow = 0.0;
	if (occlusion_darken > 0.01) {
		in_shadow = 1.0 - smoothstep(occlusion_height - 0.15, occlusion_height + 0.10, h_norm);
	}

	vec3 darkened_color = mix(base_color, base_color * shadow_ambient_color, in_shadow * occlusion_darken);
	darkened_color += soul_add;

	float xray_weight = smoothstep(0.08, 0.36, h_norm);
	float eff_alpha = alpha * mix(1.0, xray_alpha, xray_weight) * crossfade_alpha;
	COLOR = vec4(darkened_color, eff_alpha);
}

void light() {
	float local_uv_y = clamp((UV.y - uv_y_range.x) / max(uv_y_range.y - uv_y_range.x, 0.0001), 0.0, 1.0);
	float h_norm = clamp((root_uv_y - local_uv_y) / max(root_uv_y, 0.01), 0.0, 1.0);
	float in_shadow = 0.0;
	if (occlusion_darken > 0.01) {
		in_shadow = 1.0 - smoothstep(occlusion_height - 0.15, occlusion_height + 0.10, h_norm);
	}

	float shadow_atten = 1.0 - in_shadow * occlusion_darken * 0.5;
	vec3 base_light = COLOR.rgb * LIGHT_COLOR.rgb * LIGHT_ENERGY * shadow_atten;
	if (has_surface_map) {
		float sss_eff = v_mat_props.x;
		float spec_eff = v_mat_props.y;
		float ink_mask = v_mat_props.z;
		float metallic = v_mat_props.w;
		float ink_keep = 1.0 - ink_mask * 0.92;
		vec3 ldir = length(LIGHT_DIRECTION) > 0.0001 ? normalize(LIGHT_DIRECTION) : vec3(0.0, 0.0, 1.0);
		vec3 half_vec = normalize(ldir + vec3(0.0, 0.0, 1.0));
		float ndoth = clamp(half_vec.z, 0.0, 1.0);
		float spec_pow = mix(10.0, 32.0, clamp(spec_eff, 0.0, 1.0));
		float spec_lobe = pow(ndoth, spec_pow) * spec_eff * ink_keep * lantern_optical_strength;
		vec3 spec_tint = mix(vec3(1.0), COLOR.rgb, clamp(metallic, 0.0, 1.0));
		vec3 spec_glint = LIGHT_COLOR.rgb * LIGHT_ENERGY * spec_tint * spec_lobe * 0.65 * shadow_atten;
		vec3 sss_glow = COLOR.rgb * LIGHT_COLOR.rgb * LIGHT_ENERGY * (sss_eff * ink_keep * lantern_optical_strength * 0.55) * shadow_atten;
		vec3 diffuse_lit = base_light * mix(1.0, 0.85, clamp(metallic * 0.5 + ink_mask * 0.35, 0.0, 1.0));
		LIGHT = vec4(diffuse_lit + sss_glow + spec_glint, LIGHT_COLOR.a);
	} else {
		LIGHT = vec4(base_light, LIGHT_COLOR.a);
	}
}
