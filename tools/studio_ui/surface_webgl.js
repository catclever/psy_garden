/**
 * Lossless WebGL2 (with WebGL1 fallback) 4-tap Oklab & Surface Map Renderer.
 *
 * Strictly avoids Canvas 2D getImageData() premultiplied-alpha corruption by
 * decoding images via createImageBitmap(blob, { premultiplyAlpha: 'none', colorSpaceConversion: 'none' })
 * and uploading with UNPACK_PREMULTIPLY_ALPHA_WEBGL = false + NEAREST filtering.
 * Mirrors godot/plant_foliage.gdshader 1:1.
 */
(function (global) {
    'use strict';

    const VERT_SRC_GL2 = `#version 300 es
precision highp float;
in vec2 a_pos;
in vec2 a_uv;
out vec2 v_local_uv;
void main() {
    v_local_uv = a_uv;
    gl_Position = vec4(a_pos, 0.0, 1.0);
}`;

    const FRAG_SRC_GL2 = `#version 300 es
precision highp float;
in vec2 v_local_uv;
out vec4 outColor;

uniform sampler2D u_albedo_tex;
uniform sampler2D u_surface_tex;
uniform sampler2D u_material_lut;
uniform sampler2D u_mat_preview_tex;
uniform sampler2D u_slot_preview_tex;

uniform vec2 u_uv_x_range;
uniform vec2 u_uv_y_range;
uniform vec2 u_surface_tex_size;
uniform int u_has_surface_map;
uniform int u_channel_mode; // 0=albedo, 1=oklab, 2=mat, 3=slot, 4=trans, 5=glow
uniform vec4 u_slot_colors[8];
uniform int u_slot_modes[8];
uniform float u_soul_glow_intensity;
uniform vec3 u_soul_glow_color;
uniform float u_time;
uniform vec3 u_bg_color;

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
    out float out_glow
) {
    vec4 surf = texelFetch(u_surface_tex, tc, 0);
    int mat_id = clamp(int(surf.r * 255.0 + 0.5), 0, 255);
    int slot_id = clamp(int(surf.g * 255.0 + 0.5), 0, 255);
    float b_trans = surf.b;
    float a_glow = surf.a;

    vec4 lut0 = texelFetch(u_material_lut, ivec2(mat_id, 0), 0);
    vec4 lut1 = texelFetch(u_material_lut, ivec2(mat_id, 1), 0);

    float tint_resist = lut0.b;
    float glow_mult = lut0.a * 2.0;
    float ink_protect = lut1.b;

    float b_ink = 1.0 - smoothstep(0.05, 0.25, b_trans);
    float dark_ink = 1.0 - smoothstep(0.10, 0.28, base_lab.x);
    float ink_mask = clamp(max(b_ink * 0.90, dark_ink * 0.78) * ink_protect, 0.0, 1.0);

    out_glow = a_glow * glow_mult;
    out_col = base_srgb;

    if (slot_id > 0 && slot_id < 8) {
        vec4 sc = u_slot_colors[slot_id];
        float strength = clamp(sc.a, 0.0, 1.0);
        float dye_weight = strength * (1.0 - tint_resist) * (1.0 - ink_mask);
        if (dye_weight > 0.001) {
            vec3 target_lab = linear_srgb_to_oklab(srgb_to_linear(sc.rgb));
            int smode = u_slot_modes[slot_id];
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

void main() {
    vec2 atlas_uv = vec2(
        mix(u_uv_x_range.x, u_uv_x_range.y, v_local_uv.x),
        mix(u_uv_y_range.x, u_uv_y_range.y, v_local_uv.y)
    );
    vec4 tex_color = texture(u_albedo_tex, atlas_uv);
    float alpha = tex_color.a;
    vec3 fg_rgb = tex_color.rgb;

    if (u_has_surface_map == 1 && u_channel_mode != 0 && alpha > 0.001) {
        vec2 tex_dim = max(u_surface_tex_size, vec2(1.0));
        int tex_w_max = max(0, int(tex_dim.x) - 1);
        int tex_h_max = max(0, int(tex_dim.y) - 1);
        int min_tx = clamp(int(floor(u_uv_x_range.x * tex_dim.x + 0.001)), 0, tex_w_max);
        int max_tx = clamp(int(ceil(u_uv_x_range.y * tex_dim.x - 0.001)) - 1, min_tx, tex_w_max);
        int min_ty = clamp(int(floor(u_uv_y_range.x * tex_dim.y + 0.001)), 0, tex_h_max);
        int max_ty = clamp(int(ceil(u_uv_y_range.y * tex_dim.y - 0.001)) - 1, min_ty, tex_h_max);

        vec2 clamped_uv = clamp(atlas_uv, vec2(u_uv_x_range.x, u_uv_y_range.x), vec2(u_uv_x_range.y, u_uv_y_range.y));

        if (u_channel_mode == 1) {
            vec3 base_srgb = tex_color.rgb;
            vec3 base_lab = linear_srgb_to_oklab(srgb_to_linear(base_srgb));
            vec2 f_coord = clamped_uv * tex_dim - vec2(0.5);
            vec2 f_floor = floor(f_coord);
            vec2 frac = clamp(f_coord - f_floor, vec2(0.0), vec2(1.0));

            int ix0 = clamp(int(f_floor.x), min_tx, max_tx);
            int ix1 = clamp(int(f_floor.x) + 1, min_tx, max_tx);
            int iy0 = clamp(int(f_floor.y), min_ty, max_ty);
            int iy1 = clamp(int(f_floor.y) + 1, min_ty, max_ty);

            vec3 c00; float g00;
            vec3 c10; float g10;
            vec3 c01; float g01;
            vec3 c11; float g11;

            eval_surface_tap(ivec2(ix0, iy0), base_srgb, base_lab, c00, g00);
            eval_surface_tap(ivec2(ix1, iy0), base_srgb, base_lab, c10, g10);
            eval_surface_tap(ivec2(ix0, iy1), base_srgb, base_lab, c01, g01);
            eval_surface_tap(ivec2(ix1, iy1), base_srgb, base_lab, c11, g11);

            fg_rgb = mix(mix(c00, c10, frac.x), mix(c01, c11, frac.x), frac.y);
            float soul_mask = mix(mix(g00, g10, frac.x), mix(g01, g11, frac.x), frac.y);
            float breath = 0.82 + 0.18 * sin(u_time * 2.6);
            fg_rgb += u_soul_glow_color * (soul_mask * u_soul_glow_intensity * breath);
        } else {
            int ntx = clamp(int(floor(clamped_uv.x * tex_dim.x)), min_tx, max_tx);
            int nty = clamp(int(floor(clamped_uv.y * tex_dim.y)), min_ty, max_ty);
            vec4 surf_near = texelFetch(u_surface_tex, ivec2(ntx, nty), 0);
            if (u_channel_mode == 2) {
                int mat_id = clamp(int(surf_near.r * 255.0 + 0.5), 0, 255);
                fg_rgb = texelFetch(u_mat_preview_tex, ivec2(mat_id, 0), 0).rgb;
            } else if (u_channel_mode == 3) {
                int slot_id = clamp(int(surf_near.g * 255.0 + 0.5), 0, 255);
                fg_rgb = texelFetch(u_slot_preview_tex, ivec2(slot_id, 0), 0).rgb;
            } else if (u_channel_mode == 4) {
                fg_rgb = vec3(surf_near.b);
            } else if (u_channel_mode == 5) {
                fg_rgb = mix(vec3(0.08, 0.09, 0.12), vec3(1.0, 0.85, 0.35), surf_near.a);
            }
        }
    }

    vec3 comp_rgb = mix(u_bg_color, clamp(fg_rgb, 0.0, 1.0), alpha);
    outColor = vec4(comp_rgb, 1.0);
}`;

    const VERT_SRC_GL1 = `
attribute vec2 a_pos;
attribute vec2 a_uv;
varying vec2 v_local_uv;
void main() {
    v_local_uv = a_uv;
    gl_Position = vec4(a_pos, 0.0, 1.0);
}`;

    const FRAG_SRC_GL1 = `
precision highp float;
varying vec2 v_local_uv;

uniform sampler2D u_albedo_tex;
uniform sampler2D u_surface_tex;
uniform sampler2D u_material_lut;
uniform sampler2D u_mat_preview_tex;
uniform sampler2D u_slot_preview_tex;

uniform vec2 u_uv_x_range;
uniform vec2 u_uv_y_range;
uniform vec2 u_surface_tex_size;
uniform int u_has_surface_map;
uniform int u_channel_mode;
uniform vec4 u_slot_colors[8];
uniform int u_slot_modes[8];
uniform float u_soul_glow_intensity;
uniform vec3 u_soul_glow_color;
uniform float u_time;
uniform vec3 u_bg_color;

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
    return vec3(
        0.2104542553 * lms_c.x + 0.7936177850 * lms_c.y - 0.0040720468 * lms_c.z,
        1.9779984951 * lms_c.x - 2.4285922050 * lms_c.y + 0.4505937099 * lms_c.z,
        0.0259040371 * lms_c.x + 0.7827717662 * lms_c.y - 0.8086757660 * lms_c.z
    );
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

vec4 get_slot_color(int sid) {
    if (sid == 1) return u_slot_colors[1];
    if (sid == 2) return u_slot_colors[2];
    if (sid == 3) return u_slot_colors[3];
    if (sid == 4) return u_slot_colors[4];
    if (sid == 5) return u_slot_colors[5];
    if (sid == 6) return u_slot_colors[6];
    if (sid == 7) return u_slot_colors[7];
    return vec4(1.0, 1.0, 1.0, 0.0);
}

int get_slot_mode(int sid) {
    if (sid == 1) return u_slot_modes[1];
    if (sid == 2) return u_slot_modes[2];
    if (sid == 3) return u_slot_modes[3];
    if (sid == 4) return u_slot_modes[4];
    if (sid == 5) return u_slot_modes[5];
    if (sid == 6) return u_slot_modes[6];
    if (sid == 7) return u_slot_modes[7];
    return 0;
}

void eval_surface_tap(
    vec2 tc,
    vec2 tex_dim,
    vec3 base_srgb,
    vec3 base_lab,
    out vec3 out_col,
    out float out_glow
) {
    vec4 surf = texture2D(u_surface_tex, (tc + 0.5) / tex_dim);
    float mat_f = floor(clamp(surf.r * 255.0 + 0.5, 0.0, 255.0));
    int slot_id = int(floor(clamp(surf.g * 255.0 + 0.5, 0.0, 255.0)));
    float b_trans = surf.b;
    float a_glow = surf.a;

    vec4 lut0 = texture2D(u_material_lut, vec2((mat_f + 0.5) / 256.0, 0.25));
    vec4 lut1 = texture2D(u_material_lut, vec2((mat_f + 0.5) / 256.0, 0.75));
    float tint_resist = lut0.b;
    float glow_mult = lut0.a * 2.0;
    float ink_protect = lut1.b;

    float b_ink = 1.0 - smoothstep(0.05, 0.25, b_trans);
    float dark_ink = 1.0 - smoothstep(0.10, 0.28, base_lab.x);
    float ink_mask = clamp(max(b_ink * 0.90, dark_ink * 0.78) * ink_protect, 0.0, 1.0);

    out_glow = a_glow * glow_mult;
    out_col = base_srgb;

    if (slot_id > 0 && slot_id < 8) {
        vec4 sc = get_slot_color(slot_id);
        float strength = clamp(sc.a, 0.0, 1.0);
        float dye_weight = strength * (1.0 - tint_resist) * (1.0 - ink_mask);
        if (dye_weight > 0.001) {
            vec3 target_lab = linear_srgb_to_oklab(srgb_to_linear(sc.rgb));
            int smode = get_slot_mode(slot_id);
            vec3 recolored_lab;
            if (smode == 1) {
                float dyed_L = mix(base_lab.x, clamp(base_lab.x * mix(0.68, 1.32, target_lab.x), 0.04, 0.98), 0.42);
                float shade_scale = clamp(0.55 + 0.65 * base_lab.x, 0.30, 1.15);
                recolored_lab = mix(base_lab, vec3(dyed_L, target_lab.yz * shade_scale), dye_weight);
            } else {
                float mood_L = mix(base_lab.x, clamp(base_lab.x * (0.78 + 0.40 * target_lab.x), 0.05, 0.98), dye_weight * 0.30);
                recolored_lab = vec3(mood_L, mix(base_lab.yz, target_lab.yz, dye_weight * 0.75));
            }
            out_col = linear_to_srgb(oklab_to_linear_srgb(recolored_lab));
        }
    }
}

void main() {
    vec2 atlas_uv = vec2(
        mix(u_uv_x_range.x, u_uv_x_range.y, v_local_uv.x),
        mix(u_uv_y_range.x, u_uv_y_range.y, v_local_uv.y)
    );
    vec4 tex_color = texture2D(u_albedo_tex, atlas_uv);
    float alpha = tex_color.a;
    vec3 fg_rgb = tex_color.rgb;

    if (u_has_surface_map == 1 && u_channel_mode != 0 && alpha > 0.001) {
        vec2 tex_dim = max(u_surface_tex_size, vec2(1.0));
        float min_tx = clamp(floor(u_uv_x_range.x * tex_dim.x + 0.001), 0.0, tex_dim.x - 1.0);
        float max_tx = clamp(ceil(u_uv_x_range.y * tex_dim.x - 0.001) - 1.0, min_tx, tex_dim.x - 1.0);
        float min_ty = clamp(floor(u_uv_y_range.x * tex_dim.y + 0.001), 0.0, tex_dim.y - 1.0);
        float max_ty = clamp(ceil(u_uv_y_range.y * tex_dim.y - 0.001) - 1.0, min_ty, tex_dim.y - 1.0);
        vec2 clamped_uv = clamp(atlas_uv, vec2(u_uv_x_range.x, u_uv_y_range.x), vec2(u_uv_x_range.y, u_uv_y_range.y));

        if (u_channel_mode == 1) {
            vec3 base_srgb = tex_color.rgb;
            vec3 base_lab = linear_srgb_to_oklab(srgb_to_linear(base_srgb));
            vec2 f_coord = clamped_uv * tex_dim - vec2(0.5);
            vec2 f_floor = floor(f_coord);
            vec2 frac = clamp(f_coord - f_floor, vec2(0.0), vec2(1.0));

            float ix0 = clamp(f_floor.x, min_tx, max_tx);
            float ix1 = clamp(f_floor.x + 1.0, min_tx, max_tx);
            float iy0 = clamp(f_floor.y, min_ty, max_ty);
            float iy1 = clamp(f_floor.y + 1.0, min_ty, max_ty);

            vec3 c00; float g00;
            vec3 c10; float g10;
            vec3 c01; float g01;
            vec3 c11; float g11;
            eval_surface_tap(vec2(ix0, iy0), tex_dim, base_srgb, base_lab, c00, g00);
            eval_surface_tap(vec2(ix1, iy0), tex_dim, base_srgb, base_lab, c10, g10);
            eval_surface_tap(vec2(ix0, iy1), tex_dim, base_srgb, base_lab, c01, g01);
            eval_surface_tap(vec2(ix1, iy1), tex_dim, base_srgb, base_lab, c11, g11);

            fg_rgb = mix(mix(c00, c10, frac.x), mix(c01, c11, frac.x), frac.y);
            float soul_mask = mix(mix(g00, g10, frac.x), mix(g01, g11, frac.x), frac.y);
            float breath = 0.82 + 0.18 * sin(u_time * 2.6);
            fg_rgb += u_soul_glow_color * (soul_mask * u_soul_glow_intensity * breath);
        } else {
            float ntx = clamp(floor(clamped_uv.x * tex_dim.x), min_tx, max_tx);
            float nty = clamp(floor(clamped_uv.y * tex_dim.y), min_ty, max_ty);
            vec4 surf_near = texture2D(u_surface_tex, (vec2(ntx, nty) + 0.5) / tex_dim);
            if (u_channel_mode == 2) {
                float mat_f = floor(clamp(surf_near.r * 255.0 + 0.5, 0.0, 255.0));
                fg_rgb = texture2D(u_mat_preview_tex, vec2((mat_f + 0.5) / 256.0, 0.5)).rgb;
            } else if (u_channel_mode == 3) {
                float slot_f = floor(clamp(surf_near.g * 255.0 + 0.5, 0.0, 255.0));
                fg_rgb = texture2D(u_slot_preview_tex, vec2((slot_f + 0.5) / 256.0, 0.5)).rgb;
            } else if (u_channel_mode == 4) {
                fg_rgb = vec3(surf_near.b);
            } else if (u_channel_mode == 5) {
                fg_rgb = mix(vec3(0.08, 0.09, 0.12), vec3(1.0, 0.85, 0.35), surf_near.a);
            }
        }
    }

    vec3 comp_rgb = mix(u_bg_color, clamp(fg_rgb, 0.0, 1.0), alpha);
    gl_FragColor = vec4(comp_rgb, 1.0);
}`;

    function hexToRgb01(hex) {
        if (typeof hex !== 'string') return [1, 1, 1];
        const m = hex.trim().match(/^#?([0-9a-fA-F]{6})$/);
        if (!m) return [1, 1, 1];
        const n = parseInt(m[1], 16);
        return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
    }

    async function fetchBitmapLossless(url) {
        const res = await fetch(url, { cache: 'no-store' });
        if (!res.ok) throw new Error(`HTTP ${res.status} loading ${url}`);
        const blob = await res.blob();
        if (typeof createImageBitmap === 'function') {
            return await createImageBitmap(blob, {
                premultiplyAlpha: 'none',
                colorSpaceConversion: 'none',
            });
        }
        // Fallback when createImageBitmap is unavailable
        return await new Promise((resolve, reject) => {
            const objUrl = URL.createObjectURL(blob);
            const img = new Image();
            img.onload = () => {
                URL.revokeObjectURL(objUrl);
                resolve(img);
            };
            img.onerror = (err) => {
                URL.revokeObjectURL(objUrl);
                reject(err);
            };
            img.src = objUrl;
        });
    }

    function compileShader(gl, type, src) {
        const shader = gl.createShader(type);
        gl.shaderSource(shader, src);
        gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
            const log = gl.getShaderInfoLog(shader);
            gl.deleteShader(shader);
            throw new Error(`Shader compile error: ${log}`);
        }
        return shader;
    }

    function createProgram(gl, vertSrc, fragSrc) {
        const vs = compileShader(gl, gl.VERTEX_SHADER, vertSrc);
        const fs = compileShader(gl, gl.FRAGMENT_SHADER, fragSrc);
        const prog = gl.createProgram();
        gl.attachShader(prog, vs);
        gl.attachShader(prog, fs);
        gl.linkProgram(prog);
        gl.deleteShader(vs);
        gl.deleteShader(fs);
        if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
            const log = gl.getProgramInfoLog(prog);
            gl.deleteProgram(prog);
            throw new Error(`Program link error: ${log}`);
        }
        return prog;
    }

    class SurfaceWebGLRenderer {
        constructor(canvas) {
            this.canvas = canvas;
            this.gl = null;
            this.isWebGL2 = false;
            this.program = null;
            this.uniforms = {};
            this.textures = {};
            this.hasAlbedo = false;
            this.hasSurfaceMap = false;
            this.surfaceSize = [1320, 1320];
            this.loadToken = 0;
            this.state = {
                frameIdx: 0,
                hframes: 6,
                vframes: 6,
                channelMode: 0, // 0=albedo,1=oklab,2=mat,3=slot,4=trans,5=glow
                slotColors: Array.from({ length: 8 }, () => [1, 1, 1, 0]),
                slotModes: Array.from({ length: 8 }, () => 0),
                soulGlowIntensity: 0.0,
                soulGlowColor: [1.0, 0.88, 0.58],
                bgColor: [0x6d / 255, 0x67 / 255, 0x4e / 255],
            };
            this._initGL();
        }

        _initGL() {
            if (!this.canvas) return;
            const opts = { alpha: false, premultipliedAlpha: false, antialias: true };
            let gl = this.canvas.getContext('webgl2', opts);
            let isGl2 = Boolean(gl);
            if (!gl) {
                gl = this.canvas.getContext('webgl', opts) || this.canvas.getContext('experimental-webgl', opts);
                isGl2 = false;
            }
            if (!gl) return;
            this.gl = gl;
            this.isWebGL2 = isGl2;

            try {
                this.program = createProgram(
                    gl,
                    isGl2 ? VERT_SRC_GL2 : VERT_SRC_GL1,
                    isGl2 ? FRAG_SRC_GL2 : FRAG_SRC_GL1
                );
            } catch (err) {
                console.error('SurfaceWebGLRenderer init failed:', err);
                this.gl = null;
                return;
            }

            gl.useProgram(this.program);
            const verts = new Float32Array([
                -1,  1, 0, 0,
                -1, -1, 0, 1,
                 1,  1, 1, 0,
                 1, -1, 1, 1,
            ]);
            const buf = gl.createBuffer();
            gl.bindBuffer(gl.ARRAY_BUFFER, buf);
            gl.bufferData(gl.ARRAY_BUFFER, verts, gl.STATIC_DRAW);

            const posLoc = gl.getAttribLocation(this.program, 'a_pos');
            const uvLoc = gl.getAttribLocation(this.program, 'a_uv');
            gl.enableVertexAttribArray(posLoc);
            gl.vertexAttribPointer(posLoc, 2, gl.FLOAT, false, 16, 0);
            gl.enableVertexAttribArray(uvLoc);
            gl.vertexAttribPointer(uvLoc, 2, gl.FLOAT, false, 16, 8);

            const names = [
                'u_albedo_tex',
                'u_surface_tex',
                'u_material_lut',
                'u_mat_preview_tex',
                'u_slot_preview_tex',
                'u_uv_x_range',
                'u_uv_y_range',
                'u_surface_tex_size',
                'u_has_surface_map',
                'u_channel_mode',
                'u_soul_glow_intensity',
                'u_soul_glow_color',
                'u_time',
                'u_bg_color',
            ];
            names.forEach((n) => {
                this.uniforms[n] = gl.getUniformLocation(this.program, n);
            });
            for (let i = 0; i < 8; i++) {
                this.uniforms[`u_slot_colors[${i}]`] = gl.getUniformLocation(this.program, `u_slot_colors[${i}]`);
                this.uniforms[`u_slot_modes[${i}]`] = gl.getUniformLocation(this.program, `u_slot_modes[${i}]`);
            }

            this.textures.albedo = this._makeEmptyTex(gl.LINEAR);
            this.textures.surface = this._makeEmptyTex(gl.NEAREST);
            this.textures.lut = this._makeEmptyTex(gl.NEAREST);
            this.textures.matPreview = this._makeEmptyTex(gl.NEAREST);
            this.textures.slotPreview = this._makeEmptyTex(gl.NEAREST);

            this._uploadBytesTex(this.textures.lut, 256, 2, new Uint8Array(256 * 2 * 4), gl.NEAREST);
            this._uploadBytesTex(this.textures.matPreview, 256, 1, new Uint8Array(256 * 4), gl.NEAREST);
            this._uploadBytesTex(this.textures.slotPreview, 256, 1, new Uint8Array(256 * 4), gl.NEAREST);
        }

        _makeEmptyTex(filterMode) {
            const gl = this.gl;
            const tex = gl.createTexture();
            gl.bindTexture(gl.TEXTURE_2D, tex);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filterMode);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filterMode);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
            return tex;
        }

        _uploadBytesTex(tex, w, h, bytes, filterMode) {
            const gl = this.gl;
            if (!gl || !tex) return;
            gl.bindTexture(gl.TEXTURE_2D, tex);
            gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
            gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filterMode);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filterMode);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, bytes);
        }

        _uploadBitmapTex(tex, bitmap, filterMode) {
            const gl = this.gl;
            if (!gl || !tex || !bitmap) return;
            gl.bindTexture(gl.TEXTURE_2D, tex);
            gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
            gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filterMode);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filterMode);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bitmap);
        }

        isSupported() {
            return Boolean(this.gl && this.program);
        }

        setProfilesMetadata(profilesPayload) {
            if (!this.gl || !profilesPayload) return;
            const lut = profilesPayload.material_lut;
            if (lut && Array.isArray(lut.row0) && Array.isArray(lut.row1)) {
                const bytes = new Uint8Array(256 * 2 * 4);
                for (let x = 0; x < 256; x++) {
                    const p0 = lut.row0[x] || [0, 0, 255, 0];
                    const p1 = lut.row1[x] || [0, 230, 255, 0];
                    const o0 = x * 4;
                    const o1 = (256 + x) * 4;
                    bytes[o0] = p0[0]; bytes[o0 + 1] = p0[1]; bytes[o0 + 2] = p0[2]; bytes[o0 + 3] = p0[3];
                    bytes[o1] = p1[0]; bytes[o1 + 1] = p1[1]; bytes[o1 + 2] = p1[2]; bytes[o1 + 3] = p1[3];
                }
                this._uploadBytesTex(this.textures.lut, 256, 2, bytes, this.gl.NEAREST);
            }

            const matPrev = profilesPayload.material_preview_rgb || {};
            const matBytes = new Uint8Array(256 * 4);
            for (let i = 0; i < 256; i++) {
                const rgb = matPrev[String(i)] || [180, 180, 180];
                matBytes[i * 4] = rgb[0];
                matBytes[i * 4 + 1] = rgb[1];
                matBytes[i * 4 + 2] = rgb[2];
                matBytes[i * 4 + 3] = 255;
            }
            this._uploadBytesTex(this.textures.matPreview, 256, 1, matBytes, this.gl.NEAREST);

            const slotPrev = profilesPayload.slot_preview_rgb || {};
            const slotBytes = new Uint8Array(256 * 4);
            for (let i = 0; i < 256; i++) {
                const rgb = slotPrev[String(i)] || [180, 180, 180];
                slotBytes[i * 4] = rgb[0];
                slotBytes[i * 4 + 1] = rgb[1];
                slotBytes[i * 4 + 2] = rgb[2];
                slotBytes[i * 4 + 3] = 255;
            }
            this._uploadBytesTex(this.textures.slotPreview, 256, 1, slotBytes, this.gl.NEAREST);
        }

        async loadTextures(albedoUrl, surfaceUrl, hframes = 6, vframes = 6) {
            if (!this.gl) return { hasAlbedo: false, hasSurfaceMap: false };
            const token = ++this.loadToken;
            this.state.hframes = Math.max(1, Number(hframes) || 6);
            this.state.vframes = Math.max(1, Number(vframes) || 6);
            this.hasAlbedo = false;
            this.hasSurfaceMap = false;

            if (!albedoUrl) {
                return { hasAlbedo: false, hasSurfaceMap: false };
            }

            try {
                const albedoBmp = await fetchBitmapLossless(albedoUrl);
                if (token !== this.loadToken) {
                    if (albedoBmp.close) albedoBmp.close();
                    return null;
                }
                this._uploadBitmapTex(this.textures.albedo, albedoBmp, this.gl.LINEAR);
                if (albedoBmp.close) albedoBmp.close();
                this.hasAlbedo = true;

                if (surfaceUrl) {
                    const surfBmp = await fetchBitmapLossless(surfaceUrl);
                    if (token !== this.loadToken) {
                        if (surfBmp.close) surfBmp.close();
                        return null;
                    }
                    this.surfaceSize = [surfBmp.width || 1320, surfBmp.height || 1320];
                    this._uploadBitmapTex(this.textures.surface, surfBmp, this.gl.NEAREST);
                    if (surfBmp.close) surfBmp.close();
                    this.hasSurfaceMap = true;
                }
            } catch (err) {
                console.warn('WebGL texture load warning:', err);
            }
            return { hasAlbedo: this.hasAlbedo, hasSurfaceMap: this.hasSurfaceMap };
        }

        setState(partial) {
            if (!partial) return;
            if (partial.frameIdx !== undefined) this.state.frameIdx = Number(partial.frameIdx) || 0;
            if (partial.channelMode !== undefined) this.state.channelMode = Number(partial.channelMode) || 0;
            if (partial.slotColors) this.state.slotColors = partial.slotColors;
            if (partial.slotModes) this.state.slotModes = partial.slotModes;
            if (partial.soulGlowIntensity !== undefined) this.state.soulGlowIntensity = Number(partial.soulGlowIntensity) || 0;
            if (partial.soulGlowColor) this.state.soulGlowColor = partial.soulGlowColor;
            if (partial.bgColor) this.state.bgColor = partial.bgColor;
        }

        render(timeSec = 0) {
            const gl = this.gl;
            if (!gl || !this.program || !this.hasAlbedo) return false;

            const cssW = 260;
            const cssH = 260;
            const dpr = Math.min(window.devicePixelRatio || 1, 3);
            const targetW = Math.round(cssW * dpr);
            const targetH = Math.round(cssH * dpr);
            if (this.canvas.width !== targetW || this.canvas.height !== targetH) {
                this.canvas.width = targetW;
                this.canvas.height = targetH;
            }
            gl.viewport(0, 0, targetW, targetH);
            gl.useProgram(this.program);

            const hf = this.state.hframes;
            const vf = this.state.vframes;
            const idx = ((this.state.frameIdx % (hf * vf)) + hf * vf) % (hf * vf);
            const col = idx % hf;
            const row = Math.floor(idx / hf);

            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, this.textures.albedo);
            gl.uniform1i(this.uniforms.u_albedo_tex, 0);

            gl.activeTexture(gl.TEXTURE1);
            gl.bindTexture(gl.TEXTURE_2D, this.textures.surface);
            gl.uniform1i(this.uniforms.u_surface_tex, 1);

            gl.activeTexture(gl.TEXTURE2);
            gl.bindTexture(gl.TEXTURE_2D, this.textures.lut);
            gl.uniform1i(this.uniforms.u_material_lut, 2);

            gl.activeTexture(gl.TEXTURE3);
            gl.bindTexture(gl.TEXTURE_2D, this.textures.matPreview);
            gl.uniform1i(this.uniforms.u_mat_preview_tex, 3);

            gl.activeTexture(gl.TEXTURE4);
            gl.bindTexture(gl.TEXTURE_2D, this.textures.slotPreview);
            gl.uniform1i(this.uniforms.u_slot_preview_tex, 4);

            gl.uniform2f(this.uniforms.u_uv_x_range, col / hf, (col + 1) / hf);
            gl.uniform2f(this.uniforms.u_uv_y_range, row / vf, (row + 1) / vf);
            gl.uniform2f(this.uniforms.u_surface_tex_size, this.surfaceSize[0], this.surfaceSize[1]);
            gl.uniform1i(this.uniforms.u_has_surface_map, this.hasSurfaceMap ? 1 : 0);
            gl.uniform1i(this.uniforms.u_channel_mode, this.state.channelMode);
            gl.uniform1f(this.uniforms.u_soul_glow_intensity, this.state.soulGlowIntensity);
            gl.uniform3f(
                this.uniforms.u_soul_glow_color,
                this.state.soulGlowColor[0],
                this.state.soulGlowColor[1],
                this.state.soulGlowColor[2]
            );
            gl.uniform1f(this.uniforms.u_time, timeSec);
            gl.uniform3f(
                this.uniforms.u_bg_color,
                this.state.bgColor[0],
                this.state.bgColor[1],
                this.state.bgColor[2]
            );

            for (let i = 0; i < 8; i++) {
                const sc = this.state.slotColors[i] || [1, 1, 1, 0];
                gl.uniform4f(this.uniforms[`u_slot_colors[${i}]`], sc[0], sc[1], sc[2], sc[3]);
                gl.uniform1i(this.uniforms[`u_slot_modes[${i}]`], this.state.slotModes[i] || 0);
            }

            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            return true;
        }
    }

    global.SurfaceWebGLRenderer = SurfaceWebGLRenderer;
    global.surfaceHexToRgb01 = hexToRgb01;
})(window);
