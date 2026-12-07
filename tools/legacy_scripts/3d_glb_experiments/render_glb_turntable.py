#!/usr/bin/env python3
"""
Zero-dependency Unlit RGBA 36-frame (6x6) 360-degree turntable renderer for GLB 3D meshes
(e.g., Microsoft TRELLIS.2, Tencent Hunyuan3D, Tripo).

Compiles an inline C99 perspective-correct z-buffered bilinear-textured rasterizer once via
local clang/cc and renders mathematically exact 10-deg CW steps with native alpha=0
transparency and zero PBR lighting flicker (Unlit).
"""

import argparse
import ctypes
import hashlib
import io
import json
import math
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
LAB_ROOT = REPO_ROOT / "src" / "assets" / "turntable_lab"

_RASTERIZER_C = r"""
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static inline float clampf(float v, float lo, float hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

static inline float srgb_to_lin(float c) {
    float x = clampf(c * (1.0f / 255.0f), 0.0f, 1.0f);
    return powf(x, 2.2f);
}

static inline uint8_t lin_to_srgb_u8(float v) {
    if (v > 0.85f) {
        v = 0.85f + 0.15f * tanhf((v - 0.85f) / 0.15f);
    }
    float s = powf(clampf(v, 0.0f, 1.0f), 1.0f / 2.2f);
    return (uint8_t)(s * 255.0f + 0.5f);
}

static inline void sample_bilinear(
    const uint8_t* tex, int tw, int th, float u, float v,
    float* r, float* g, float* b, float* a
) {
    u = u - floorf(u);
    v = v - floorf(v);
    float fx = u * (float)(tw - 1);
    float fy = v * (float)(th - 1);
    int x0 = (int)floorf(fx);
    int y0 = (int)floorf(fy);
    int x1 = x0 + 1 < tw ? x0 + 1 : tw - 1;
    int y1 = y0 + 1 < th ? y0 + 1 : th - 1;
    float tx = fx - (float)x0;
    float ty = fy - (float)y0;
    float w00 = (1.0f - tx) * (1.0f - ty);
    float w10 = tx * (1.0f - ty);
    float w01 = (1.0f - tx) * ty;
    float w11 = tx * ty;

    const uint8_t* p00 = tex + ((size_t)y0 * tw + x0) * 4;
    const uint8_t* p10 = tex + ((size_t)y0 * tw + x1) * 4;
    const uint8_t* p01 = tex + ((size_t)y1 * tw + x0) * 4;
    const uint8_t* p11 = tex + ((size_t)y1 * tw + x1) * 4;

    *r = p00[0] * w00 + p10[0] * w10 + p01[0] * w01 + p11[0] * w11;
    *g = p00[1] * w00 + p10[1] * w10 + p01[1] * w01 + p11[1] * w11;
    *b = p00[2] * w00 + p10[2] * w10 + p01[2] * w01 + p11[2] * w11;
    *a = p00[3] * w00 + p10[3] * w10 + p01[3] * w01 + p11[3] * w11;
}

static inline uint8_t sample_bilinear_gray(
    const uint8_t* tex, int tw, int th, float u, float v
) {
    u = u - floorf(u);
    v = v - floorf(v);
    float fx = u * (float)(tw - 1);
    float fy = v * (float)(th - 1);
    int x0 = (int)floorf(fx);
    int y0 = (int)floorf(fy);
    int x1 = x0 + 1 < tw ? x0 + 1 : tw - 1;
    int y1 = y0 + 1 < th ? y0 + 1 : th - 1;
    float tx = fx - (float)x0;
    float ty = fy - (float)y0;
    float val =
        (float)tex[(size_t)y0 * tw + x0] * (1.0f - tx) * (1.0f - ty) +
        (float)tex[(size_t)y0 * tw + x1] * tx * (1.0f - ty) +
        (float)tex[(size_t)y1 * tw + x0] * (1.0f - tx) * ty +
        (float)tex[(size_t)y1 * tw + x1] * tx * ty;
    return (uint8_t)clampf(val + 0.5f, 0.0f, 255.0f);
}

void render_studio_rgba(
    const float* pos,       // [n_verts * 3]
    const float* uv,        // [n_verts * 2]
    const float* nrm,       // [n_verts * 3] or NULL
    const uint32_t* idx,    // [n_tris * 3]
    int n_verts,
    int n_tris,
    const uint8_t* tex,     // [th * tw * 4] RGBA
    int tw,
    int th,
    const uint8_t* rough_tex, // [rh * rw] uint8
    int rw,
    int rh,
    int W,
    int H,
    float yaw_rad,
    float pitch_rad,
    float cam_dist,
    float focal_px,
    float cx_world,
    float cy_world,
    float cz_world,
    float mesh_radius,
    float light_strength,   // 0.0 = pure unlit/AO
    float ao_strength,      // 0.0 = no SSAO
    int backface_cull,
    int force_opaque,       // 1 when glTF alphaMode == OPAQUE
    uint8_t* out_rgba,      // [H * W * 4] zero-initialized
    float* zbuf             // [H * W] initialized to +1e30f
) {
    float cy = cosf(yaw_rad), sy = sinf(yaw_rad);
    float cp = cosf(pitch_rad), sp = sinf(pitch_rad);
    size_t n_px = (size_t)W * (size_t)H;

    float* sx = (float*)malloc((size_t)n_verts * sizeof(float));
    float* sy_arr = (float*)malloc((size_t)n_verts * sizeof(float));
    float* inv_z = (float*)malloc((size_t)n_verts * sizeof(float));
    float* x_cam = (float*)malloc((size_t)n_verts * sizeof(float));
    float* y_cam = (float*)malloc((size_t)n_verts * sizeof(float));
    float* z_cam = (float*)malloc((size_t)n_verts * sizeof(float));
    float* nx_cam = nrm ? (float*)malloc((size_t)n_verts * sizeof(float)) : NULL;
    float* ny_cam = nrm ? (float*)malloc((size_t)n_verts * sizeof(float)) : NULL;
    float* nz_cam = nrm ? (float*)malloc((size_t)n_verts * sizeof(float)) : NULL;

    int need_lighting = (light_strength > 1e-4f || ao_strength > 1e-4f) ? 1 : 0;
    uint8_t* g_albedo = need_lighting ? (uint8_t*)calloc(n_px * 4, sizeof(uint8_t)) : out_rgba;
    float* g_norm = need_lighting ? (float*)calloc(n_px * 3, sizeof(float)) : NULL;
    uint8_t* g_rough = need_lighting ? (uint8_t*)malloc(n_px * sizeof(uint8_t)) : NULL;
    if (g_rough) memset(g_rough, 224, n_px);

    if (!sx || !sy_arr || !inv_z || !x_cam || !y_cam || !z_cam ||
        (nrm && (!nx_cam || !ny_cam || !nz_cam)) ||
        (need_lighting && (!g_albedo || !g_norm || !g_rough))) {
        free(sx); free(sy_arr); free(inv_z);
        free(x_cam); free(y_cam); free(z_cam);
        free(nx_cam); free(ny_cam); free(nz_cam);
        if (need_lighting) { free(g_albedo); free(g_norm); free(g_rough); }
        return;
    }

    float half_w = 0.5f * (float)W;
    float half_h = 0.5f * (float)H;

    for (int i = 0; i < n_verts; ++i) {
        float x = pos[3 * i + 0] - cx_world;
        float y = pos[3 * i + 1] - cy_world;
        float z = pos[3 * i + 2] - cz_world;
        // CW rotation around +Y when viewed from above
        float xr = x * cy - z * sy;
        float zr = x * sy + z * cy;
        float yc = y * cp - zr * sp;
        float zc = y * sp + zr * cp;
        float depth = cam_dist - zc;
        if (depth < 0.05f) depth = 0.05f;
        float iz = 1.0f / depth;
        x_cam[i] = xr;
        y_cam[i] = yc;
        z_cam[i] = zc;
        inv_z[i] = iz;
        sx[i] = half_w + xr * focal_px * iz;
        sy_arr[i] = half_h - yc * focal_px * iz;
        if (nrm) {
            float nx = nrm[3 * i + 0];
            float ny = nrm[3 * i + 1];
            float nz = nrm[3 * i + 2];
            float nxr = nx * cy - nz * sy;
            float nzr = nx * sy + nz * cy;
            nx_cam[i] = nxr;
            ny_cam[i] = ny * cp - nzr * sp;
            nz_cam[i] = ny * sp + nzr * cp;
        }
    }

    for (int t = 0; t < n_tris; ++t) {
        uint32_t i0 = idx[3 * t + 0];
        uint32_t i1 = idx[3 * t + 1];
        uint32_t i2 = idx[3 * t + 2];

        float x0 = sx[i0], y0 = sy_arr[i0], iz0 = inv_z[i0];
        float x1 = sx[i1], y1 = sy_arr[i1], iz1 = inv_z[i1];
        float x2 = sx[i2], y2 = sy_arr[i2], iz2 = inv_z[i2];

        float area = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0);
        if (backface_cull && area >= 0.0f) continue;
        if (fabsf(area) < 1e-6f) continue;
        float inv_area = 1.0f / area;

        int min_x = (int)floorf(fminf(x0, fminf(x1, x2)));
        int max_x = (int)ceilf(fmaxf(x0, fmaxf(x1, x2)));
        int min_y = (int)floorf(fminf(y0, fminf(y1, y2)));
        int max_y = (int)ceilf(fmaxf(y0, fmaxf(y1, y2)));

        if (max_x < 0 || min_x >= W || max_y < 0 || min_y >= H) continue;
        if (min_x < 0) min_x = 0;
        if (max_x >= W) max_x = W - 1;
        if (min_y < 0) min_y = 0;
        if (max_y >= H) max_y = H - 1;

        float u0 = uv[2 * i0 + 0] * iz0, v0 = uv[2 * i0 + 1] * iz0;
        float u1 = uv[2 * i1 + 0] * iz1, v1 = uv[2 * i1 + 1] * iz1;
        float u2 = uv[2 * i2 + 0] * iz2, v2 = uv[2 * i2 + 1] * iz2;

        // Geometric camera-space face normal fallback
        float e1x = x_cam[i1] - x_cam[i0], e1y = y_cam[i1] - y_cam[i0], e1z = z_cam[i1] - z_cam[i0];
        float e2x = x_cam[i2] - x_cam[i0], e2y = y_cam[i2] - y_cam[i0], e2z = z_cam[i2] - z_cam[i0];
        float fnx = e1y * e2z - e1z * e2y;
        float fny = e1z * e2x - e1x * e2z;
        float fnz = e1x * e2y - e1y * e2x;
        float fn_len = sqrtf(fnx * fnx + fny * fny + fnz * fnz);
        if (fn_len > 1e-8f) {
            float inv_fn = 1.0f / fn_len;
            fnx *= inv_fn; fny *= inv_fn; fnz *= inv_fn;
        } else {
            fnx = 0.0f; fny = 0.0f; fnz = 1.0f;
        }
        float flip_sign = (area > 0.0f) ? -1.0f : 1.0f;

        float nx0 = 0.0f, ny0 = 0.0f, nz0 = 0.0f;
        float nx1 = 0.0f, ny1 = 0.0f, nz1 = 0.0f;
        float nx2 = 0.0f, ny2 = 0.0f, nz2 = 0.0f;
        if (need_lighting && nrm) {
            float l0 = nx_cam[i0]*nx_cam[i0] + ny_cam[i0]*ny_cam[i0] + nz_cam[i0]*nz_cam[i0];
            float l1 = nx_cam[i1]*nx_cam[i1] + ny_cam[i1]*ny_cam[i1] + nz_cam[i1]*nz_cam[i1];
            float l2 = nx_cam[i2]*nx_cam[i2] + ny_cam[i2]*ny_cam[i2] + nz_cam[i2]*nz_cam[i2];
            if (l0 > 1e-6f && l1 > 1e-6f && l2 > 1e-6f) {
                nx0 = nx_cam[i0] * iz0 * flip_sign; ny0 = ny_cam[i0] * iz0 * flip_sign; nz0 = nz_cam[i0] * iz0 * flip_sign;
                nx1 = nx_cam[i1] * iz1 * flip_sign; ny1 = ny_cam[i1] * iz1 * flip_sign; nz1 = nz_cam[i1] * iz1 * flip_sign;
                nx2 = nx_cam[i2] * iz2 * flip_sign; ny2 = ny_cam[i2] * iz2 * flip_sign; nz2 = nz_cam[i2] * iz2 * flip_sign;
            } else {
                nx0 = nx1 = nx2 = fnx * flip_sign * iz0;
                ny0 = ny1 = ny2 = fny * flip_sign * iz0;
                nz0 = nz1 = nz2 = fnz * flip_sign * iz0;
            }
        }

        for (int py = min_y; py <= max_y; ++py) {
            float fy = (float)py + 0.5f;
            for (int px = min_x; px <= max_x; ++px) {
                float fx = (float)px + 0.5f;
                float w0 = ((x1 - fx) * (y2 - fy) - (y1 - fy) * (x2 - fx)) * inv_area;
                float w1 = ((x2 - fx) * (y0 - fy) - (y2 - fy) * (x0 - fx)) * inv_area;
                float w2 = 1.0f - w0 - w1;
                if (w0 < -1e-4f || w1 < -1e-4f || w2 < -1e-4f) continue;

                float iz = w0 * iz0 + w1 * iz1 + w2 * iz2;
                float depth = 1.0f / iz;
                size_t p_off = (size_t)py * W + px;
                if (depth >= zbuf[p_off]) continue;

                float u = (w0 * u0 + w1 * u1 + w2 * u2) * depth;
                float v = (w0 * v0 + w1 * v1 + w2 * v2) * depth;
                float r, g, b, a;
                sample_bilinear(tex, tw, th, u, v, &r, &g, &b, &a);
                if (force_opaque) {
                    a = 255.0f;
                } else if (a < 16.0f) {
                    continue;
                }

                zbuf[p_off] = depth;
                uint8_t* dst = g_albedo + p_off * 4;
                dst[0] = (uint8_t)(r + 0.5f);
                dst[1] = (uint8_t)(g + 0.5f);
                dst[2] = (uint8_t)(b + 0.5f);
                dst[3] = (uint8_t)(a + 0.5f);

                if (need_lighting) {
                    float nx_p, ny_p, nz_p;
                    if (nrm) {
                        nx_p = (w0 * nx0 + w1 * nx1 + w2 * nx2) * depth;
                        ny_p = (w0 * ny0 + w1 * ny1 + w2 * ny2) * depth;
                        nz_p = (w0 * nz0 + w1 * nz1 + w2 * nz2) * depth;
                        float nlen = sqrtf(nx_p * nx_p + ny_p * ny_p + nz_p * nz_p);
                        if (nlen > 1e-6f) {
                            float inv_n = 1.0f / nlen;
                            nx_p *= inv_n; ny_p *= inv_n; nz_p *= inv_n;
                        } else {
                            nx_p = fnx * flip_sign; ny_p = fny * flip_sign; nz_p = fnz * flip_sign;
                        }
                    } else {
                        nx_p = fnx * flip_sign; ny_p = fny * flip_sign; nz_p = fnz * flip_sign;
                    }
                    g_norm[p_off * 3 + 0] = nx_p;
                    g_norm[p_off * 3 + 1] = ny_p;
                    g_norm[p_off * 3 + 2] = nz_p;
                    g_rough[p_off] = sample_bilinear_gray(rough_tex, rw, rh, u, v);
                }
            }
        }
    }

    if (need_lighting) {
        // Camera-space 3-point rig (constant relative to camera -> zero rotation flicker)
        // L_key = normalize(-0.48, 0.56, 0.67)
        const float lkx = -0.48320f, lky = 0.56373f, lkz = 0.67446f;
        // L_fill = normalize(0.62, 0.18, 0.76)
        const float lfx = 0.62171f, lfy = 0.18050f, lfz = 0.76210f;
        // H = normalize(L_key + (0, 0, 1))
        const float h_len = sqrtf(lkx * lkx + lky * lky + (lkz + 1.0f) * (lkz + 1.0f));
        const float hx = lkx / h_len, hy = lky / h_len, hz = (lkz + 1.0f) / h_len;

        const float radii_px[4] = {
            fmaxf(1.5f, 0.0038f * (float)W),
            fmaxf(3.0f, 0.0090f * (float)W),
            fmaxf(6.0f, 0.0180f * (float)W),
            fmaxf(10.0f, 0.0320f * (float)W)
        };
        const float max_r = 0.24f * fmaxf(mesh_radius, 0.05f);
        const float inv_focal = 1.0f / focal_px;
        const float step_ang = 0.78539816339f; // 2*PI / 8

        for (int py = 0; py < H; ++py) {
            for (int px = 0; px < W; ++px) {
                size_t p_off = (size_t)py * W + px;
                uint8_t alpha_u8 = g_albedo[p_off * 4 + 3];
                if (alpha_u8 == 0) continue;

                float nx = g_norm[p_off * 3 + 0];
                float ny = g_norm[p_off * 3 + 1];
                float nz = g_norm[p_off * 3 + 2];
                float z0 = zbuf[p_off];

                float ao = 1.0f;
                if (ao_strength > 1e-4f) {
                    float x0_cam = ((float)px + 0.5f - half_w) * (z0 * inv_focal);
                    float y0_cam = -((float)py + 0.5f - half_h) * (z0 * inv_focal);

                    uint32_t hash = ((uint32_t)px * 73856093u) ^ ((uint32_t)py * 19349663u);
                    hash ^= hash >> 13;
                    hash *= 1274126177u;
                    hash ^= hash >> 16;
                    float base_ang = (float)(hash & 1023u) * (step_ang / 1024.0f);

                    // 8-direction Horizon-Based Ambient Occlusion (HBAO)
                    float occ_sum = 0.0f;
                    for (int ai = 0; ai < 8; ++ai) {
                        float ang = base_ang + (float)ai * step_ang;
                        float ca = cosf(ang), sa = sinf(ang);
                        float ray_h = 0.0f;
                        for (int ri = 0; ri < 4; ++ri) {
                            int qx = px + (int)lroundf(ca * radii_px[ri]);
                            int qy = py + (int)lroundf(sa * radii_px[ri]);
                            if (qx < 0 || qx >= W || qy < 0 || qy >= H) continue;
                            float zq = zbuf[(size_t)qy * W + qx];
                            if (zq >= 1e20f) continue;

                            float xq_cam = ((float)qx + 0.5f - half_w) * (zq * inv_focal);
                            float yq_cam = -((float)qy + 0.5f - half_h) * (zq * inv_focal);
                            float vx = xq_cam - x0_cam;
                            float vy = yq_cam - y0_cam;
                            float vz = z0 - zq;
                            float dist2 = vx * vx + vy * vy + vz * vz;
                            if (dist2 <= 1e-10f) continue;
                            float dist = sqrtf(dist2);
                            if (dist >= max_r) continue;
                            float sin_h = (vx * nx + vy * ny + vz * nz) / dist;
                            if (sin_h > 0.18f) {
                                float u_r = dist / max_r;
                                float att = 1.0f - u_r * u_r;
                                float h = ((sin_h - 0.18f) / 0.82f) * att;
                                if (h > ray_h) ray_h = h;
                            }
                        }
                        occ_sum += ray_h;
                    }
                    float raw_occ = clampf(occ_sum * 0.125f * 1.45f, 0.0f, 1.0f);
                    ao = clampf(1.0f - ao_strength * powf(raw_occ, 0.90f), 0.18f, 1.0f);
                }

                float ar = srgb_to_lin((float)g_albedo[p_off * 4 + 0]);
                float ag = srgb_to_lin((float)g_albedo[p_off * 4 + 1]);
                float ab = srgb_to_lin((float)g_albedo[p_off * 4 + 2]);

                // Multi-bounce colored AO keeps emerald/gold crevices saturated instead of muddy grey
                float ao_r = ao / (1.0f - (1.0f - ao) * ar * 0.55f);
                float ao_g = ao / (1.0f - (1.0f - ao) * ag * 0.55f);
                float ao_b = ao / (1.0f - (1.0f - ao) * ab * 0.55f);

                float out_r = ar * ao_r;
                float out_g = ag * ao_g;
                float out_b = ab * ao_b;

                if (light_strength > 1e-4f) {
                    float hemi_t = clampf(0.5f * ny + 0.5f, 0.0f, 1.0f);
                    float hemi_r = 0.72f + 0.30f * hemi_t;
                    float hemi_g = 0.76f + 0.28f * hemi_t;
                    float hemi_b = 0.70f + 0.32f * hemi_t;

                    float ndotl_k = nx * lkx + ny * lky + nz * lkz;
                    float wrap_k = clampf((ndotl_k + 0.22f) / 1.22f, 0.0f, 1.0f);
                    float ndotl_f = nx * lfx + ny * lfy + nz * lfz;
                    float wrap_f = clampf((ndotl_f + 0.30f) / 1.30f, 0.0f, 1.0f);

                    float rough = clampf((float)g_rough[p_off] * (1.0f / 255.0f), 0.20f, 1.0f);
                    float r2 = rough * rough;
                    float shininess = clampf(2.0f / (r2 * r2 + 1e-4f), 6.0f, 96.0f);
                    float ndoth = clampf(nx * hx + ny * hy + nz * hz, 0.0f, 1.0f);
                    float spec = 0.095f * powf(ndoth, shininess) * (1.0f - 0.45f * rough) * ao * wrap_k;

                    float fres = 1.0f - clampf(nz, 0.0f, 1.0f);
                    float rim = 0.09f * powf(fres, 2.5f) * (0.50f + 0.50f * clampf(ny, 0.0f, 1.0f)) * ao;

                    float dir_k = 1.12f * wrap_k;
                    float dir_f = 0.18f * wrap_f;
                    float direct_ao_r = 0.18f + 0.82f * ao_r;
                    float direct_ao_g = 0.18f + 0.82f * ao_g;
                    float direct_ao_b = 0.18f + 0.82f * ao_b;
                    float lit_r = ar * (0.24f * hemi_r * ao_r + (dir_k * 1.02f + dir_f * 0.96f) * direct_ao_r) + (spec + rim) * 1.02f;
                    float lit_g = ag * (0.24f * hemi_g * ao_g + (dir_k * 1.01f + dir_f * 0.99f) * direct_ao_g) + (spec + rim) * 1.01f;
                    float lit_b = ab * (0.24f * hemi_b * ao_b + (dir_k * 0.96f + dir_f * 1.03f) * direct_ao_b) + (spec + rim) * 0.98f;

                    float ls = clampf(light_strength, 0.0f, 1.0f);
                    out_r = (1.0f - ls) * out_r + ls * lit_r;
                    out_g = (1.0f - ls) * out_g + ls * lit_g;
                    out_b = (1.0f - ls) * out_b + ls * lit_b;
                }

                uint8_t* dst = out_rgba + p_off * 4;
                dst[0] = lin_to_srgb_u8(out_r);
                dst[1] = lin_to_srgb_u8(out_g);
                dst[2] = lin_to_srgb_u8(out_b);
                dst[3] = alpha_u8;
            }
        }
    }

    free(sx);
    free(sy_arr);
    free(inv_z);
    free(x_cam);
    free(y_cam);
    free(z_cam);
    free(nx_cam);
    free(ny_cam);
    free(nz_cam);
    if (need_lighting) {
        free(g_albedo);
        free(g_norm);
        free(g_rough);
    }
}
"""

_LIB_CACHE = None


def _get_rasterizer_lib() -> ctypes.CDLL:
    global _LIB_CACHE
    if _LIB_CACHE is not None:
        return _LIB_CACHE
    digest = hashlib.sha1(_RASTERIZER_C.encode("utf-8")).hexdigest()[:12]
    ext = "dylib" if sys.platform == "darwin" else "so"
    so_path = Path(f"/tmp/psy_glb_rasterizer_{digest}.{ext}")
    if not so_path.exists():
        c_path = Path(f"/tmp/psy_glb_rasterizer_{digest}.c")
        c_path.write_text(_RASTERIZER_C, encoding="utf-8")
        compiler = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
        if not compiler:
            raise RuntimeError("No C compiler (clang/cc/gcc) found to compile GLB rasterizer")
        tmp_so = Path(f"/tmp/psy_glb_rasterizer_{digest}.{time.time_ns()}.{ext}")
        cmd = [compiler, "-O3", "-shared", "-fPIC", str(c_path), "-o", str(tmp_so), "-lm"]
        subprocess.run(cmd, check=True)
        tmp_so.replace(so_path)
    lib = ctypes.CDLL(str(so_path))
    lib.render_studio_rgba.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int,
        ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float,
        ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float,
        ctypes.c_float, ctypes.c_float, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p,
    ]
    lib.render_studio_rgba.restype = None
    _LIB_CACHE = lib
    return lib


_COMP_DTYPE = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}
_TYPE_NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def _read_accessor(gltf: dict, bin_buf: bytes, acc_idx: int) -> np.ndarray:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    dtype = np.dtype(_COMP_DTYPE[acc["componentType"]])
    ncomp = _TYPE_NCOMP[acc["type"]]
    count = int(acc["count"])
    offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = bv.get("byteStride")
    elem_bytes = dtype.itemsize * ncomp
    if stride is None or stride == elem_bytes:
        arr = np.frombuffer(bin_buf, dtype=dtype, count=count * ncomp, offset=offset)
        return arr.reshape((count, ncomp)) if ncomp > 1 else arr.copy()
    out = np.empty((count, ncomp), dtype=dtype)
    for i in range(count):
        out[i] = np.frombuffer(bin_buf, dtype=dtype, count=ncomp, offset=offset + i * stride)
    return out if ncomp > 1 else out[:, 0]


def _quat_to_mat4(q: list[float]) -> np.ndarray:
    x, y, z, w = [float(v) for v in q]
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0.0],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0.0],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def _node_local_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape((4, 4)).T
    t = np.eye(4, dtype=np.float64)
    if "translation" in node:
        t[:3, 3] = node["translation"]
    r = _quat_to_mat4(node["rotation"]) if "rotation" in node else np.eye(4, dtype=np.float64)
    s = np.eye(4, dtype=np.float64)
    if "scale" in node:
        s[0, 0], s[1, 1], s[2, 2] = [float(v) for v in node["scale"]]
    return t @ r @ s


def _load_gltf_texture_image(gltf: dict, bin_buf: bytes, tex_idx: int, mode: str = "RGBA") -> np.ndarray:
    """Resolve and decode a glTF 2.0 texture buffer (including EXT_texture_webp)."""
    tex_entry = gltf["textures"][tex_idx]
    src_idx = tex_entry.get("source")
    if src_idx is None:
        ext_map = tex_entry.get("extensions") or {}
        for ext_val in ext_map.values():
            if isinstance(ext_val, dict) and "source" in ext_val:
                src_idx = ext_val["source"]
                break
    if src_idx is None:
        src_idx = tex_idx
    im_meta = gltf["images"][int(src_idx)]
    bv = gltf["bufferViews"][im_meta["bufferView"]]
    raw = bin_buf[bv.get("byteOffset", 0) : bv.get("byteOffset", 0) + bv["byteLength"]]
    return np.ascontiguousarray(np.array(Image.open(io.BytesIO(raw)).convert(mode), dtype=np.uint8))


def load_glb_mesh(glb_path: Path) -> dict:
    data = glb_path.read_bytes()
    magic, ver, _ = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67 or ver != 2:
        raise ValueError(f"Unsupported GLB file: {glb_path}")
    off = 12
    json_bytes, bin_buf = b"", b""
    while off < len(data):
        clen, ctype = struct.unpack_from("<II", data, off)
        payload = data[off + 8 : off + 8 + clen]
        if ctype == 0x4E4F534A:
            json_bytes = payload
        elif ctype == 0x004E4942:
            bin_buf = payload
        off += 8 + clen
    gltf = json.loads(json_bytes.decode("utf-8"))

    nodes = gltf.get("nodes", [])
    parent_map = {}
    for ni, nd in enumerate(nodes):
        for ch in nd.get("children", []):
            parent_map[ch] = ni

    def world_mat(ni: int) -> np.ndarray:
        m = _node_local_matrix(nodes[ni])
        while ni in parent_map:
            ni = parent_map[ni]
            m = _node_local_matrix(nodes[ni]) @ m
        return m

    pos_list, uv_list, nrm_list, idx_list = [], [], [], []
    vert_offset = 0
    tex_rgba = None
    rough_tex = None
    rough_factor = 1.0
    alpha_mode = "OPAQUE"

    mesh_nodes = [(ni, nd["mesh"]) for ni, nd in enumerate(nodes) if "mesh" in nd]
    if not mesh_nodes:
        mesh_nodes = [(None, mi) for mi in range(len(gltf.get("meshes", [])))]

    for ni, mi in mesh_nodes:
        m_world = world_mat(ni) if ni is not None else np.eye(4, dtype=np.float64)
        rot3 = m_world[:3, :3]
        nrm_mat = np.linalg.inv(rot3).T if abs(np.linalg.det(rot3)) > 1e-9 else np.eye(3)
        mesh = gltf["meshes"][mi]
        for prim in mesh.get("primitives", []):
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                continue
            p = _read_accessor(gltf, bin_buf, attrs["POSITION"]).astype(np.float64)
            p_h = np.concatenate([p, np.ones((len(p), 1), dtype=np.float64)], axis=1)
            p_w = (p_h @ m_world.T)[:, :3].astype(np.float32)

            if "TEXCOORD_0" in attrs:
                uv = _read_accessor(gltf, bin_buf, attrs["TEXCOORD_0"]).astype(np.float32)
            else:
                uv = np.zeros((len(p_w), 2), dtype=np.float32)

            if "NORMAL" in attrs:
                n = _read_accessor(gltf, bin_buf, attrs["NORMAL"]).astype(np.float64)
                n_w = n @ nrm_mat.T
                norms = np.linalg.norm(n_w, axis=1, keepdims=True)
                n_w = (n_w / np.maximum(norms, 1e-8)).astype(np.float32)
            else:
                n_w = np.zeros_like(p_w)

            if "indices" in prim:
                ind = _read_accessor(gltf, bin_buf, prim["indices"]).astype(np.uint32)
            else:
                ind = np.arange(len(p_w), dtype=np.uint32)

            pos_list.append(p_w)
            uv_list.append(uv)
            nrm_list.append(n_w)
            idx_list.append(ind + np.uint32(vert_offset))
            vert_offset += len(p_w)

            if tex_rgba is None and "material" in prim:
                mat = gltf["materials"][prim["material"]]
                alpha_mode = str(mat.get("alphaMode", "OPAQUE") or "OPAQUE").upper()
                pbr = mat.get("pbrMetallicRoughness") or {}
                rough_factor = max(0.0, min(1.0, float(pbr.get("roughnessFactor", 1.0))))
                bct = pbr.get("baseColorTexture")
                if bct is not None:
                    tex_rgba = _load_gltf_texture_image(gltf, bin_buf, int(bct["index"]), mode="RGBA")
                mrt = pbr.get("metallicRoughnessTexture")
                if mrt is not None:
                    mr_rgb = _load_gltf_texture_image(gltf, bin_buf, int(mrt["index"]), mode="RGB")
                    rough_scaled = np.clip(mr_rgb[:, :, 1].astype(np.float32) * rough_factor, 0.0, 255.0)
                    rough_tex = np.ascontiguousarray(np.round(rough_scaled).astype(np.uint8))

    if not pos_list:
        raise RuntimeError(f"No mesh geometry found in {glb_path}")
    if tex_rgba is None:
        tex_rgba = np.full((64, 64, 4), (200, 200, 200, 255), dtype=np.uint8)
    if rough_tex is None:
        rough_val = int(round(rough_factor * 255.0))
        rough_tex = np.full((16, 16), rough_val, dtype=np.uint8)

    pos_all = np.ascontiguousarray(np.concatenate(pos_list, axis=0), dtype=np.float32)
    uv_all = np.ascontiguousarray(np.concatenate(uv_list, axis=0), dtype=np.float32)
    nrm_all = np.ascontiguousarray(np.concatenate(nrm_list, axis=0), dtype=np.float32)
    idx_all = np.ascontiguousarray(np.concatenate(idx_list, axis=0), dtype=np.uint32)
    bmin = pos_all.min(axis=0)
    bmax = pos_all.max(axis=0)
    center = 0.5 * (bmin + bmax)
    diffs = pos_all - center[None, :]
    radius = float(np.sqrt((diffs * diffs).sum(axis=1).max()))
    return {
        "pos": pos_all,
        "uv": uv_all,
        "nrm": nrm_all,
        "idx": idx_all,
        "tex": tex_rgba,
        "rough_tex": rough_tex,
        "alpha_mode": alpha_mode,
        "bbox_min": bmin,
        "bbox_max": bmax,
        "center": center,
        "radius": radius,
    }


def render_glb_view(
    mesh: dict,
    yaw_deg: float,
    pitch_deg: float = 10.0,
    size: int = 660,
    fov_deg: float = 28.0,
    light_strength: float = 0.0,
    ao_strength: float = 0.0,
    backface_cull: bool = False,
) -> np.ndarray:
    lib = _get_rasterizer_lib()
    center = mesh.get("center")
    if center is None:
        center = 0.5 * (mesh["bbox_min"] + mesh["bbox_max"])
    radius = mesh.get("radius")
    if radius is None:
        diffs = mesh["pos"] - center[None, :]
        radius = float(np.sqrt((diffs * diffs).sum(axis=1).max()))
    fov_rad = math.radians(fov_deg)
    focal_px = 0.5 * float(size) / math.tan(0.5 * fov_rad)
    cam_dist = max(radius * 1.18 / math.sin(0.5 * fov_rad), radius * 2.2)

    out_rgba = np.zeros((size, size, 4), dtype=np.uint8)
    zbuf = np.full((size, size), 1e30, dtype=np.float32)
    tex = mesh["tex"]
    th, tw, _ = tex.shape
    rough_tex = mesh.get("rough_tex")
    if rough_tex is None:
        rough_tex = np.full((16, 16), 224, dtype=np.uint8)
    rh, rw = rough_tex.shape[:2]
    force_opaque = 1 if mesh.get("alpha_mode", "OPAQUE") == "OPAQUE" else 0
    lib.render_studio_rgba(
        mesh["pos"].ctypes.data,
        mesh["uv"].ctypes.data,
        mesh["nrm"].ctypes.data,
        mesh["idx"].ctypes.data,
        len(mesh["pos"]),
        len(mesh["idx"]) // 3,
        tex.ctypes.data,
        tw,
        th,
        rough_tex.ctypes.data,
        rw,
        rh,
        size,
        size,
        math.radians(yaw_deg),
        math.radians(pitch_deg),
        cam_dist,
        focal_px,
        float(center[0]),
        float(center[1]),
        float(center[2]),
        float(radius),
        float(light_strength),
        float(ao_strength),
        1 if backface_cull else 0,
        force_opaque,
        out_rgba.ctypes.data,
        zbuf.ctypes.data,
    )
    return out_rgba


def build_glb_turntable_atlas(
    glb_path: Path,
    out_dir: Path,
    plant_id: str,
    display_name: str,
    label_ascii: str,
    plant_type: str = "shrub",
    yaw_offset_deg: float = 0.0,
    pitch_deg: float = 10.0,
    fov_deg: float = 28.0,
    light_strength: float = 0.0,
    ao_strength: float = 0.0,
    frame_count: int = 36,
    cell_size: int = 220,
    ssaa: int = 3,
    target_crown_h: float = 186.0,
    root_width: float = 28.0,
    lab_height: float = 155.0,
    published: bool = False,
) -> dict:
    mesh = load_glb_mesh(glb_path)
    render_size = cell_size * ssaa
    raw_views = [
        render_glb_view(
            mesh,
            yaw_deg=yaw_offset_deg + i * (360.0 / frame_count),
            pitch_deg=pitch_deg,
            size=render_size,
            fov_deg=fov_deg,
            light_strength=light_strength,
            ao_strength=ao_strength,
            backface_cull=False,
        )
        for i in range(frame_count)
    ]

    xs_min, ys_min, xs_max, ys_max = render_size, render_size, 0, 0
    for rv in raw_views:
        ys, xs = np.where(rv[:, :, 3] > 8)
        if len(xs):
            xs_min = min(xs_min, int(xs.min()))
            ys_min = min(ys_min, int(ys.min()))
            xs_max = max(xs_max, int(xs.max()) + 1)
            ys_max = max(ys_max, int(ys.max()) + 1)

    union_w = max(1, xs_max - xs_min)
    union_h = max(1, ys_max - ys_min)
    cell_anchor_x = cell_size // 2
    cell_anchor_y = cell_size - max(4, int(round(8.0 * (cell_size / 220.0))))
    max_w_allow = cell_size - max(8, int(round(12.0 * (cell_size / 220.0))))
    max_h_allow = min(target_crown_h, float(cell_anchor_y - 6))
    scale = min(max_h_allow / float(union_h), max_w_allow / float(union_w))
    dst_w = max(1, int(round(union_w * scale)))
    dst_h = max(1, int(round(union_h * scale)))
    paste_x = int(round(cell_anchor_x - 0.5 * dst_w))
    paste_y = int(round(cell_anchor_y - dst_h))

    hframes, vframes = 6, 6
    atlas_w, atlas_h = hframes * cell_size, vframes * cell_size
    atlas_img = Image.new("RGBA", (atlas_w, atlas_h), (0, 0, 0, 0))
    contact_sheet = Image.new("RGB", (atlas_w, atlas_h), (111, 102, 75))
    cs_draw = ImageDraw.Draw(contact_sheet)

    for i, rv in enumerate(raw_views):
        crop = Image.fromarray(rv[ys_min:ys_max, xs_min:xs_max], mode="RGBA")
        resized = crop.resize((dst_w, dst_h), Image.Resampling.LANCZOS)
        row, col = divmod(i, hframes)
        cx0, cy0 = col * cell_size, row * cell_size
        atlas_img.paste(resized, (cx0 + paste_x, cy0 + paste_y))

        cs_draw.rectangle([cx0, cy0, cx0 + cell_size - 1, cy0 + cell_size - 1], outline=(95, 88, 66), width=1)
        cs_draw.line([cx0 + 10, cy0 + cell_anchor_y, cx0 + cell_size - 10, cy0 + cell_anchor_y], fill=(165, 185, 145), width=1)
        contact_sheet.paste(resized, (cx0 + paste_x, cy0 + paste_y), resized)
        cs_draw.ellipse(
            [cx0 + cell_anchor_x - 3, cy0 + cell_anchor_y - 3, cx0 + cell_anchor_x + 3, cy0 + cell_anchor_y + 3],
            fill=(235, 50, 50),
        )
        ang = int(round(i * (360.0 / frame_count)))
        cs_draw.text((cx0 + 6, cy0 + 4), f"F{i:02d} {ang:03d}d", fill=(245, 240, 220))

    out_dir.mkdir(parents=True, exist_ok=True)
    atlas_path = out_dir / "atlas_36.webp"
    atlas_img.save(atlas_path, format="WEBP", quality=90, method=6, lossless=False)
    cs_path = out_dir / "video_36_contact_sheet.jpg"
    contact_sheet.save(cs_path, quality=92)

    try:
        rel_prefix = out_dir.resolve().relative_to((REPO_ROOT / "src").resolve()).as_posix()
    except ValueError:
        rel_prefix = f"assets/turntable_lab/{plant_id}_video36"

    render_mode = "studio_ao_glb" if (light_strength > 0.0 or ao_strength > 0.0) else "unlit_glb"
    metadata = {
        "generated_at": int(time.time()),
        "plant_id": plant_id,
        "label_ascii": label_ascii,
        "display_name": display_name,
        "plant_type": plant_type,
        "atlas_file": "atlas_36.webp",
        "path_prefix": rel_prefix,
        "hframes": hframes,
        "vframes": vframes,
        "frame_count": frame_count,
        "cell_w": cell_size,
        "cell_h": cell_size,
        "atlas_w": atlas_w,
        "atlas_h": atlas_h,
        "root_anchor_px": [float(cell_anchor_x), float(cell_anchor_y)],
        "root_uv_y": round(float(cell_anchor_y) / float(cell_size), 4),
        "crown_h": float(dst_h),
        "root_width": float(root_width),
        "default_lab_height_px": float(lab_height),
        "key_mode": "glb_native_alpha",
        "render_source": str(glb_path),
        "render_mode": render_mode,
        "light_strength": float(light_strength),
        "ao_strength": float(ao_strength),
        "yaw_offset_deg": float(yaw_offset_deg),
        "pitch_deg": float(pitch_deg),
        "fov_deg": float(fov_deg),
        "tris": int(len(mesh["idx"]) // 3),
        "webp_bytes": int(atlas_path.stat().st_size),
        "published": bool(published),
        "pivot_tracking": {
            "modes": {"glb_exact": frame_count},
            "rx_amp_px": 0.0,
            "rx_med_err_px": 0.0,
            "ry_med_err_px": 0.0,
        },
    }
    (out_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata


def main() -> int:
    ap = argparse.ArgumentParser(description="Render GLB 3D mesh into a 36-frame Studio/Unlit RGBA WebP turntable atlas")
    ap.add_argument("--glb", type=Path, required=True)
    ap.add_argument("--plant-id", required=True)
    ap.add_argument("--display-name", default="")
    ap.add_argument("--label-ascii", default="")
    ap.add_argument("--plant-type", default="shrub")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--yaw-offset", type=float, default=0.0)
    ap.add_argument("--pitch", type=float, default=10.0)
    ap.add_argument("--fov", type=float, default=28.0)
    ap.add_argument("--shading", choices=("studio", "unlit"), default="studio")
    ap.add_argument("--light-strength", type=float, default=None)
    ap.add_argument("--ao-strength", type=float, default=None)
    ap.add_argument("--cell-size", type=int, default=220)
    ap.add_argument("--ssaa", type=int, default=3)
    ap.add_argument("--crown-h", type=float, default=None)
    ap.add_argument("--published", action="store_true")
    args = ap.parse_args()

    default_light = 0.88 if args.shading == "studio" else 0.0
    default_ao = 0.80 if args.shading == "studio" else 0.0
    light_strength = default_light if args.light_strength is None else args.light_strength
    ao_strength = default_ao if args.ao_strength is None else args.ao_strength
    crown_h = args.crown_h if args.crown_h is not None else round(186.0 * (args.cell_size / 220.0), 2)

    out_dir = args.out_dir or (LAB_ROOT / f"{args.plant_id}_video36")
    meta = build_glb_turntable_atlas(
        glb_path=args.glb,
        out_dir=out_dir,
        plant_id=args.plant_id,
        display_name=args.display_name or args.plant_id,
        label_ascii=args.label_ascii or args.plant_id,
        plant_type=args.plant_type,
        yaw_offset_deg=args.yaw_offset,
        pitch_deg=args.pitch,
        fov_deg=args.fov,
        light_strength=light_strength,
        ao_strength=ao_strength,
        cell_size=args.cell_size,
        ssaa=args.ssaa,
        target_crown_h=crown_h,
        published=args.published,
    )
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
