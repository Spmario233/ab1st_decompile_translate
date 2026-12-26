#!/usr/bin/env python3
"""
Step 3: Unified single-pass renderer for ending_iwasawa -> cn_ef_sr_iw00.mkv

Renders the entire 7830-frame (261.000 s, 1280x720, yuv444p, 30 fps) ending in
ONE SINGLE FLOAT32 PASS with zero intermediate 8-bit quantization loss:

  1. Sky background (frames 0 .. 2162):
     Sampled directly from the high-precision float32 sky master (`_work/sky_master_yuv.npy`,
     or a user-supplied custom PNG via `--sky-png`) along the calibrated constant-velocity
     smooth trajectory using 6-tap Lanczos3 vertical resampling + smooth linear fade-out.
     Eliminates all original 16-frame Theora stutter/jitter from frame 0 to 72.1 s.

  2. High-resolution translated staffroll overlay (frames 733 .. 7829):
     Reads `staffroll-translated-4x.png` (any integer scale: 1x, 2x, 4x, 8x, 10x... auto-
     detected from width/1280) in memory-safe strips using PREMULTIPLIED ALPHA horizontal +
     vertical exact sub-pixel box filtering (eliminates dark/bright edge halos from straight-
     alpha averaging) and composites directly onto the float32 YUV background.
     Automatically recalculates scroll speed whenever the staffroll PNG height changes so
     it always starts at frame 733 and lands cleanly at frame 7454 on row 360.

  3. Spatio-temporal TPDF dithering (sky region only) right before the single final
     float32 -> uint8 conversion -> FFV1 lossless MKV (`-level 3 -g 1 -slices 4`).
     Pure black background frames (n >= 2163) remain exact Y=0, U=128, V=128.

Usage:
    python 03_render.py --image staffroll-translated-4x.png --out cn_ef_sr_iw00.mkv
    python 03_render.py --no-staffroll --out ef_sr_iw00_notext_lossless.mkv
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.dirname(HERE)
ORIG_DIR = os.path.join(os.path.dirname(FOLDER), "ending_iwasawa")

FFMPEG = r"E:\Videos\ffmpeg\ffmpeg71\ffmpeg.exe"
W0, H0 = 1280, 720
BASE_FPS = 30
BASE_N_TOTAL = 7830  # exact 261.000 s at 30 fps

KR, KG, KB = 0.299, 0.587, 0.114
# Fixed-point scales for compact int16 premultiplied staffroll table (1.26 GB for 10x!)
YUV_Q = 64.0       # 1/64 LSB precision for Y_p in [0..255] and dU_p, dV_p in [-128..128]
ALPHA_Q = 16384.0  # 14-bit precision for alpha in [0..1]


def rgb_to_yuv_bt601_full(rgb: np.ndarray) -> np.ndarray:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = KR * r + KG * g + KB * b
    u = 128.0 + (b - y) / 1.772
    v = 128.0 + (r - y) / 1.402
    return np.stack([y, u, v], axis=0)


def lanczos3_weights(frac: float) -> np.ndarray:
    d = np.arange(-2, 4, dtype=np.float64) - frac
    w = np.sinc(d) * np.sinc(d / 3.0)
    w[np.abs(d) >= 3.0] = 0.0
    w /= w.sum()
    return w.astype(np.float32)


def sample_sky_lanczos3(M: np.ndarray, start_row: float) -> np.ndarray:
    """Sample float32 sky master M (3, H_M, W0) at [start_row .. start_row + H0 - 1]."""
    H_M = M.shape[1]
    i0 = int(np.floor(start_row))
    frac = float(start_row - i0)
    w = lanczos3_weights(frac)
    out = np.zeros((3, H0, W0), dtype=np.float32)
    rows_base = np.arange(H0, dtype=np.int64)
    for k, tap in enumerate(range(-2, 4)):
        wk = float(w[k])
        if abs(wk) < 1e-7:
            continue
        idx = np.clip(i0 + tap + rows_base, 0, H_M - 1)
        out += wk * M[:, idx, :]
    return out


def load_staffroll_premul_h(image_path: str) -> tuple[np.ndarray, int, int, int, int, int]:
    """
    Stream-load an RGBA staffroll PNG of width `scale * 1280` in memory-safe strips,
    convert to PREMULTIPLIED full-range BT.601 (Y_p, dU_p, dV_p, a), and apply the
    exact horizontal box filter (scale -> 1) once.

    Also crops horizontally to the exact active bounding box [x_lo, x_hi) and pads
    top/bottom with `pad` zero rows so per-frame vertical box filtering is a zero-copy
    reshape+sum with O(1) allocations (~30-40x faster than full-frame cumsum!).

    Returns (table_padded, scale, IH, pad, x_lo, x_hi).
    """
    t0 = time.time()
    im = Image.open(image_path)
    IW, IH = im.size
    if IW % W0 != 0:
        sys.exit(f"[ERROR] Staffroll image width {IW} is not a multiple of video width {W0}")
    scale = IW // W0
    IH1 = IH / scale
    print(f"staffroll: {image_path}")
    print(f"           {IW}x{IH} ({im.mode})  scale={scale}x  -> {W0}x{IH1:.1f} at 1x")
    m = re.search(r"(\d+)x", os.path.basename(image_path))
    if m and int(m.group(1)) != scale:
        print(f"  [note] filename says {m.group(1)}x, actual pixels are {scale}x ({IW} px wide) -- using {scale}x.")

    # Allocate compact int16 horizontally-downsampled premultiplied table
    table_full = np.empty((IH, W0, 4), dtype=np.int16)
    col_any = np.zeros(W0, dtype=bool)
    strip_h = 2048
    inv_255 = np.float32(1.0 / 255.0)
    inv_scale = np.float32(1.0 / scale)

    for y0 in range(0, IH, strip_h):
        y1 = min(IH, y0 + strip_h)
        arr = np.asarray(im.crop((0, y0, IW, y1)).convert("RGBA"), dtype=np.uint8)
        sh = y1 - y0
        a_u16 = arr[..., 3].astype(np.uint16)
        a_sum = a_u16.reshape(sh, W0, scale).sum(axis=2, dtype=np.uint32)
        row_has_alpha = a_sum.any(axis=1)
        out_strip = np.zeros((sh, W0, 4), dtype=np.int16)
        if row_has_alpha.any():
            col_any |= a_sum.any(axis=0)
            nz_rows = np.nonzero(row_has_alpha)[0]
            sub_arr = arr[nz_rows]
            sub_a = sub_arr[..., 3].astype(np.float32) * inv_255
            r_p = (sub_arr[..., 0].astype(np.float32) * sub_a).reshape(len(nz_rows), W0, scale).sum(axis=2) * inv_scale
            g_p = (sub_arr[..., 1].astype(np.float32) * sub_a).reshape(len(nz_rows), W0, scale).sum(axis=2) * inv_scale
            b_p = (sub_arr[..., 2].astype(np.float32) * sub_a).reshape(len(nz_rows), W0, scale).sum(axis=2) * inv_scale
            a_avg = a_sum[nz_rows].astype(np.float32) * (inv_255 * inv_scale)

            y_p = KR * r_p + KG * g_p + KB * b_p
            du_p = (b_p - y_p) * np.float32(1.0 / 1.772)
            dv_p = (r_p - y_p) * np.float32(1.0 / 1.402)

            out_strip[nz_rows, :, 0] = np.clip(np.rint(y_p * YUV_Q), -32767, 32767).astype(np.int16)
            out_strip[nz_rows, :, 1] = np.clip(np.rint(du_p * YUV_Q), -32767, 32767).astype(np.int16)
            out_strip[nz_rows, :, 2] = np.clip(np.rint(dv_p * YUV_Q), -32767, 32767).astype(np.int16)
            out_strip[nz_rows, :, 3] = np.clip(np.rint(a_avg * ALPHA_Q), 0, 32767).astype(np.int16)

        table_full[y0:y1] = out_strip
        if y1 < IH and (y0 // strip_h) % 15 == 0 and y0 > 0:
            print(f"  loading staffroll: {y1}/{IH} rows ({y1/IH*100:.0f}%)...", flush=True)

    im.close()

    nz_cols = np.nonzero(col_any)[0]
    if len(nz_cols):
        x_lo = int(nz_cols[0])
        x_hi = int(nz_cols[-1]) + 1
    else:
        x_lo, x_hi = 0, W0

    # Pad top and bottom with (H0 + 2) * scale zero rows so any screen slice is in-bounds
    pad = (H0 + 2) * scale
    w_act = x_hi - x_lo
    table = np.zeros((IH + 2 * pad, w_act, 4), dtype=np.int16)
    table[pad:pad + IH] = table_full[:, x_lo:x_hi, :]
    del table_full

    print(f"  staffroll ready in {time.time() - t0:.1f}s "
          f"(active cols x=[{x_lo}..{x_hi}), table={table.nbytes / 1e6:.0f} MB)")
    return table, scale, IH, pad, x_lo, x_hi


def sample_staffroll_frame(table: np.ndarray, scale: int, pad: int, d_1x: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Exact zero-copy fractional vertical box filter of width `scale` over active columns.
    Algebraically identical to integrating [src0 + r*scale, src0 + (r+1)*scale] / scale:
      block_sum[r] + f * (T[p0 + (r+1)*scale] - T[p0 + r*scale])
    Returns float32 (Y_p, dU_p, dV_p, alpha) each of shape (H0, w_act).
    """
    src0 = (d_1x - H0) * scale
    i0 = int(np.floor(src0))
    f = np.float32(src0 - i0)
    p0 = i0 + pad
    w_act = table.shape[1]

    if scale == 1:
        top = table[p0:p0 + H0].astype(np.float32)
        bot = table[p0 + 1:p0 + H0 + 1].astype(np.float32)
        acc = top + f * (bot - top)
    else:
        blk = table[p0:p0 + H0 * scale].reshape(H0, scale, w_act, 4)
        bsum = blk.sum(axis=1, dtype=np.int32).astype(np.float32)
        if f > 0.0:
            top = table[p0:p0 + H0 * scale:scale].astype(np.float32)
            bot = table[p0 + scale:p0 + (H0 + 1) * scale:scale].astype(np.float32)
            bsum += f * (bot - top)
        acc = bsum * np.float32(1.0 / scale)

    inv_yq = np.float32(1.0 / YUV_Q)
    inv_aq = np.float32(1.0 / ALPHA_Q)
    y_p = acc[..., 0] * inv_yq
    du_p = acc[..., 1] * inv_yq
    dv_p = acc[..., 2] * inv_yq
    alpha = np.clip(acc[..., 3] * inv_aq, 0.0, 1.0)
    return y_p, du_p, dv_p, alpha


def resolve_default_staffroll() -> str:
    for name in ("staffroll-translated-6x.png", "staffroll-translated-4x.png"):
        local = os.path.join(FOLDER, name)
        if os.path.exists(local):
            return local
    for name in ("staffroll-translated-6x.png", "staffroll-translated-4x.png"):
        orig = os.path.join(ORIG_DIR, name)
        if os.path.exists(orig):
            return orig
    return os.path.join(FOLDER, "staffroll-translated-4x.png")


class MaedaDissolveEffect:
    """
    Tribute particle-dissolve effect for the '游戏设计 / 麻枝 准' credit block.

    When the target 1x Y-band [y0_1x, y1_1x) scrolls up to `trigger_y` (near the
    top 1/4 = 3/4-up mark of the 720p screen), an organic noisy erosion wave sweeps
    across the text from upper-left to lower-right, turning every pixel into luminous
    blue-white stardust particles that drift gently upward-left within a compact range
    and fade into the starry night sky.
    """

    def __init__(
        self,
        table: np.ndarray,
        scale: int,
        pad: int,
        x_lo: int,
        x_hi: int,
        y0_1x: int,
        y1_1x: int,
        trigger_y: float,
        fps: float,
        speed_px_per_frame: float,
        start_f: float,
        seed: int = 20100625,
    ):
        self.y0_1x = int(y0_1x)
        self.y1_1x = int(y1_1x)
        self.x_lo = int(x_lo)
        self.x_hi = int(x_hi)
        self.w_act = x_hi - x_lo
        self.bh = self.y1_1x - self.y0_1x
        self.fps = float(fps)
        self.speed = float(speed_px_per_frame)
        self.start_f = float(start_f)
        self.y_center_1x = 0.5 * (self.y0_1x + self.y1_1x)

        # Frame when the block center reaches `trigger_y` on screen:
        # y_screen = H0 - d_1x + y_center_1x == trigger_y  =>  d_1x = H0 - trigger_y + y_center_1x
        d_trigger = (H0 - float(trigger_y)) + self.y_center_1x
        self.n_trigger = self.start_f + d_trigger / max(self.speed, 1e-9)

        # Extract exact 1x box-filtered premultiplied YUVA patch for [y0_1x, y1_1x)
        p0 = pad + self.y0_1x * scale
        p1 = pad + self.y1_1x * scale
        blk = table[p0:p1].reshape(self.bh, scale, self.w_act, 4)
        avg = blk.sum(axis=1, dtype=np.int32).astype(np.float32) * np.float32(1.0 / scale)
        inv_yq = np.float32(1.0 / YUV_Q)
        inv_aq = np.float32(1.0 / ALPHA_Q)
        yp = avg[..., 0] * inv_yq
        dup = avg[..., 1] * inv_yq
        dvp = avg[..., 2] * inv_yq
        al = np.clip(avg[..., 3] * inv_aq, 0.0, 1.0)

        # Build smooth multi-scale organic noise field over (bh, w_act)
        rng = np.random.default_rng(seed)
        yy, xx = np.mgrid[0:self.bh, 0:self.w_act].astype(np.float32)

        # Active bounding box inside the band (for normalized diagonal sweep)
        nz = al > 0.015
        if nz.any():
            ys_nz, xs_nz = np.nonzero(nz)
            x_min, x_max = float(xs_nz.min()), float(xs_nz.max())
            y_min, y_max = float(ys_nz.min()), float(ys_nz.max())
        else:
            x_min, x_max, y_min, y_max = 0.0, float(self.w_act - 1), 0.0, float(self.bh - 1)

        nx = np.clip((xx - x_min) / max(x_max - x_min, 1.0), 0.0, 1.0)
        ny = np.clip((yy - y_min) / max(y_max - y_min, 1.0), 0.0, 1.0)

        # Low-frequency + medium-frequency trigonometric noise + fine grain
        noise = (
            0.22 * np.sin(xx * 0.11 + yy * 0.09 + 0.7) * np.cos(xx * 0.07 - yy * 0.13 + 1.4)
            + 0.14 * np.sin(xx * 0.27 - yy * 0.21 + 2.3)
            + 0.18 * rng.uniform(0.0, 1.0, size=(self.bh, self.w_act)).astype(np.float32)
        )
        # Normalize release time t_emit into [0.0, 1.35] seconds (upper-left dissolves first)
        raw_t = 0.65 * nx + 0.35 * ny + noise
        r_lo = float(raw_t[nz].min()) if nz.any() else 0.0
        r_hi = float(raw_t[nz].max()) if nz.any() else 1.0
        self.sweep_dur = 1.35
        self.t_emit_map = np.clip((raw_t - r_lo) / max(r_hi - r_lo, 1e-6), 0.0, 1.0) * self.sweep_dur
        self.fade_edge = 0.14  # smooth erosion transition width (seconds)

        # Build particle arrays from all visible pixels in the band
        py_idx, px_idx = np.nonzero(al > 0.018)
        n_p = len(py_idx)
        self.n_particles = n_p
        self.p_x0 = (px_idx.astype(np.float32) + float(self.x_lo))
        self.p_ysrc = (py_idx.astype(np.float32) + float(self.y0_1x))
        self.p_yp = yp[py_idx, px_idx].astype(np.float32)
        self.p_dup = dup[py_idx, px_idx].astype(np.float32)
        self.p_dvp = dvp[py_idx, px_idx].astype(np.float32)
        self.p_al = al[py_idx, px_idx].astype(np.float32)
        self.p_temit = self.t_emit_map[py_idx, px_idx].astype(np.float32)

        # Compact upper-left drift velocities (px/sec) + gentle organic sway
        # Total drift over ~1.8s: ~35..85 px left, ~30..75 px up (compact, poetic scatter)
        self.p_vx = -rng.uniform(14.0, 42.0, size=n_p).astype(np.float32)
        self.p_vy = -rng.uniform(16.0, 46.0, size=n_p).astype(np.float32)
        self.p_ax = -rng.uniform(3.0, 12.0, size=n_p).astype(np.float32)
        self.p_ay = -rng.uniform(2.0, 10.0, size=n_p).astype(np.float32)
        self.p_life = rng.uniform(1.35, 2.35, size=n_p).astype(np.float32)
        self.p_sway_amp = rng.uniform(2.0, 7.5, size=n_p).astype(np.float32)
        self.p_sway_freq = rng.uniform(1.8, 3.8, size=n_p).astype(np.float32)
        self.p_phase = rng.uniform(0.0, 2.0 * np.pi, size=n_p).astype(np.float32)
        self.p_twinkle_freq = rng.uniform(7.0, 14.0, size=n_p).astype(np.float32)

        # Select ~180 bright core pixels to also emit soft glowing starlight sparks
        bright_mask = (self.p_yp > 140.0) & (self.p_al > 0.65)
        bright_ids = np.nonzero(bright_mask)[0]
        if len(bright_ids) > 180:
            self.spark_ids = rng.choice(bright_ids, size=180, replace=False)
        else:
            self.spark_ids = bright_ids

        self.max_dur = self.sweep_dur + float(self.p_life.max() if n_p else 2.5) + 0.1
        self.n_end = self.n_trigger + self.max_dur * self.fps
        print(f"dissolve : Maeda Jun tribute active on 1x y=[{self.y0_1x}..{self.y1_1x}) "
              f"({n_p} particles, {len(self.spark_ids)} star-sparks)")
        print(f"           triggers at frame {self.n_trigger:.1f} (t={self.n_trigger/self.fps:.2f}s, "
              f"screen y={trigger_y:.0f}) -> finishes at t={self.n_end/self.fps:.2f}s")

    def is_active(self, n: int) -> bool:
        return n >= self.n_trigger

    def is_particles_alive(self, n: int) -> bool:
        return self.n_trigger <= n <= self.n_end

    def mask_intact_staffroll(
        self,
        n: int,
        d_1x: float,
        y_p: np.ndarray,
        du_p: np.ndarray,
        dv_p: np.ndarray,
        alpha: np.ndarray,
    ) -> None:
        """In-place mask out eroded pixels of the target band from the scrolled staffroll."""
        if n < self.n_trigger:
            return
        t_rel = (n - self.n_trigger) / self.fps
        # Screen row range corresponding to [y0_1x, y1_1x)
        r0_f = H0 - d_1x + self.y0_1x
        r0 = int(np.floor(r0_f))
        r1 = int(np.ceil(r0_f + self.bh))
        sr0 = max(0, r0)
        sr1 = min(H0, r1)
        if sr0 >= sr1:
            return

        if t_rel >= self.sweep_dur + self.fade_edge:
            y_p[sr0:sr1] = 0.0
            du_p[sr0:sr1] = 0.0
            dv_p[sr0:sr1] = 0.0
            alpha[sr0:sr1] = 0.0
            return

        # Map each screen row in [sr0, sr1) back to its band row
        src_rows = np.clip(np.rint(np.arange(sr0, sr1, dtype=np.float32) - r0_f).astype(np.int32), 0, self.bh - 1)
        t_em = self.t_emit_map[src_rows]
        # Intact weight = 1 before t_em, smoothly drops to 0 over fade_edge
        keep = np.clip(1.0 - (t_rel - t_em) / self.fade_edge, 0.0, 1.0)
        y_p[sr0:sr1] *= keep
        du_p[sr0:sr1] *= keep
        dv_p[sr0:sr1] *= keep
        alpha[sr0:sr1] *= keep

    def composite_particles(self, n: int, out_buf: np.ndarray) -> None:
        """Render and composite released stardust particles onto float32 YUV `out_buf`."""
        if not self.is_particles_alive(n) or self.n_particles == 0:
            return
        t_rel = (n - self.n_trigger) / self.fps
        dt = t_rel - self.p_temit
        alive = (dt > 0.0) & (dt < self.p_life)
        if not alive.any():
            return

        idx = np.nonzero(alive)[0]
        dt_a = dt[idx]
        u = dt_a / self.p_life[idx]

        # Exact screen Y at the moment each particle detached
        n_emit = self.n_trigger + self.p_temit[idx] * self.fps
        d_emit = (n_emit - self.start_f) * self.speed
        y0_scr = H0 - d_emit + self.p_ysrc[idx]

        # Compact upper-left drift + gentle curl sway
        sway = self.p_sway_amp[idx] * np.sin(dt_a * self.p_sway_freq[idx] + self.p_phase[idx])
        px = self.p_x0[idx] + self.p_vx[idx] * dt_a + 0.5 * self.p_ax[idx] * dt_a * dt_a + sway * 0.65
        py = y0_scr + self.p_vy[idx] * dt_a + 0.5 * self.p_ay[idx] * dt_a * dt_a - sway * 0.35

        # Smooth fade-in matching erosion edge + gentle starlight twinkle + smooth fade-out
        fade_in = np.clip(dt_a / self.fade_edge, 0.0, 1.0)
        fade_out = np.power(np.clip(1.0 - u, 0.0, 1.0), 1.65)
        twinkle = 0.84 + 0.16 * np.sin(dt_a * self.p_twinkle_freq[idx] + self.p_phase[idx])
        w_vis = (fade_in * fade_out * twinkle).astype(np.float32)

        # Keep in-bounds particles (need 1px border for bilinear splat)
        inb = (px >= 1.0) & (px < W0 - 2.0) & (py >= 1.0) & (py < H0 - 2.0) & (w_vis > 1e-4)
        if not inb.any():
            return

        px = px[inb]
        py = py[inb]
        w_vis = w_vis[inb]
        sel = idx[inb]

        # Slight luminance boost on freshly detached motes for a luminous stardust feel
        boost = 1.0 + 0.28 * np.sin(np.clip(u[inb], 0.0, 1.0) * np.pi)
        p_y = self.p_yp[sel] * w_vis * boost
        p_du = self.p_dup[sel] * w_vis * boost
        p_dv = self.p_dvp[sel] * w_vis * boost
        p_a = self.p_al[sel] * w_vis

        # Accumulate into a small active bounding box for speed
        x0_i = np.floor(px).astype(np.int32)
        y0_i = np.floor(py).astype(np.int32)
        fx = (px - x0_i).astype(np.float32)
        fy = (py - y0_i).astype(np.float32)

        bx0 = max(0, int(x0_i.min()) - 2)
        bx1 = min(W0, int(x0_i.max()) + 4)
        by0 = max(0, int(y0_i.min()) - 2)
        by1 = min(H0, int(y0_i.max()) + 4)
        bw = bx1 - bx0
        bh = by1 - by0

        lx = x0_i - bx0
        ly = y0_i - by0

        acc = np.zeros((4, bh, bw), dtype=np.float32)
        for dy_o, wy in ((0, 1.0 - fy), (1, fy)):
            for dx_o, wx in ((0, 1.0 - fx), (1, fx)):
                wt = wx * wy
                ry = ly + dy_o
                rx = lx + dx_o
                np.add.at(acc[0], (ry, rx), p_y * wt)
                np.add.at(acc[1], (ry, rx), p_du * wt)
                np.add.at(acc[2], (ry, rx), p_dv * wt)
                np.add.at(acc[3], (ry, rx), p_a * wt)

        # Soft 3x3 starlight halo for selected bright sparks
        if len(self.spark_ids):
            dt_s = t_rel - self.p_temit[self.spark_ids]
            s_alive = (dt_s > 0.0) & (dt_s < self.p_life[self.spark_ids])
            if s_alive.any():
                s_idx = self.spark_ids[s_alive]
                dt_sa = dt_s[s_alive]
                u_s = dt_sa / self.p_life[s_idx]
                n_em_s = self.n_trigger + self.p_temit[s_idx] * self.fps
                y0_s = H0 - (n_em_s - self.start_f) * self.speed + self.p_ysrc[s_idx]
                sway_s = self.p_sway_amp[s_idx] * np.sin(dt_sa * self.p_sway_freq[s_idx] + self.p_phase[s_idx])
                sx = np.rint(self.p_x0[s_idx] + self.p_vx[s_idx] * dt_sa + 0.5 * self.p_ax[s_idx] * dt_sa * dt_sa + sway_s * 0.65).astype(np.int32)
                sy = np.rint(y0_s + self.p_vy[s_idx] * dt_sa + 0.5 * self.p_ay[s_idx] * dt_sa * dt_sa - sway_s * 0.35).astype(np.int32)
                s_vis = (np.clip(dt_sa / self.fade_edge, 0.0, 1.0)
                         * np.power(np.clip(1.0 - u_s, 0.0, 1.0), 1.4)
                         * (0.75 + 0.25 * np.sin(dt_sa * 16.0 + self.p_phase[s_idx]))).astype(np.float32)
                s_in = (sx >= bx0 + 1) & (sx < bx1 - 1) & (sy >= by0 + 1) & (sy < by1 - 1) & (s_vis > 0.02)
                if s_in.any():
                    lsx = sx[s_in] - bx0
                    lsy = sy[s_in] - by0
                    sv = s_vis[s_in]
                    # Soft luminous blue-white star halo
                    for oy, ox, k in (
                        (0, 0, 0.45),
                        (-1, 0, 0.22), (1, 0, 0.22), (0, -1, 0.22), (0, 1, 0.22),
                        (-1, -1, 0.10), (-1, 1, 0.10), (1, -1, 0.10), (1, 1, 0.10),
                    ):
                        np.add.at(acc[0], (lsy + oy, lsx + ox), 210.0 * sv * k)
                        np.add.at(acc[1], (lsy + oy, lsx + ox), 36.0 * sv * k)
                        np.add.at(acc[2], (lsy + oy, lsx + ox), -18.0 * sv * k)
                        np.add.at(acc[3], (lsy + oy, lsx + ox), 0.75 * sv * k)

        # Normalize over-accumulated overlapping particles gracefully
        a_eff = np.clip(acc[3], 0.0, 1.0)
        scale_norm = np.where(acc[3] > 1.0, 1.0 / np.maximum(acc[3], 1e-6), 1.0)
        py_c = acc[0] * scale_norm
        pdu_c = acc[1] * scale_norm
        pdv_c = acc[2] * scale_norm

        ia = 1.0 - a_eff
        sub = out_buf[:, by0:by1, bx0:bx1]
        sub[0] = sub[0] * ia + py_c
        sub[1] = 128.0 + (sub[1] - 128.0) * ia + pdu_c
        sub[2] = 128.0 + (sub[2] - 128.0) * ia + pdv_c


class LyricsDissolveOverlay:
    """
    Renders ASS lyrics directly in float32 YUV inside 03_render.py with:
      - Exact libass RGBA rasterization (matching 华文中宋 bold + blue outline)
      - Original 300ms fade-in unchanged
      - Pixel-level stardust dissolve (default 1500ms) matching MaedaDissolveEffect,
        automatically extending each line's end time into trailing silence (up to +1.2s)
        without ever colliding with the next lyric line.
    """

    def __init__(
        self,
        ass_path: str,
        fps: float,
        fade_in_ms: float = 300.0,
        fade_in_mode: str = "ease-out",
        lead_in_ms: float = 550.0,
        dissolve_ms: float = 1500.0,
        extend_ms: float = 1200.0,
        seed: int = 20261224,
    ):
        self.fps = float(fps)
        self.fade_in_s = float(fade_in_ms) / 1000.0
        self.fade_in_mode = fade_in_mode
        self.lead_in_s = max(0.0, float(lead_in_ms) / 1000.0)
        self.dissolve_s = float(dissolve_ms) / 1000.0
        self.extend_s = max(0.0, float(extend_ms) / 1000.0)
        self.lines: list[dict] = []

        header_lines: list[str] = []
        raw_events: list[tuple[float, float, str, str]] = []

        def _parse_ts(ts: str) -> float:
            h, m, s = ts.strip().split(":")
            sec, cs = s.split(".")
            return int(h) * 3600.0 + int(m) * 60.0 + int(sec) + int(cs) / 100.0

        with open(ass_path, "r", encoding="utf-8-sig") as f:
            in_events = False
            for raw in f.read().splitlines():
                if raw.startswith("Dialogue:"):
                    body = raw[len("Dialogue:"):].lstrip()
                    parts = body.split(",", 9)
                    if len(parts) == 10 and parts[3] == "Default":
                        clean_txt = re.sub(r"\{[^}]*\}", "", parts[9])
                        raw_events.append((_parse_ts(parts[1]), _parse_ts(parts[2]), parts[3], clean_txt))
                    continue
                if raw.strip().lower() == "[events]":
                    in_events = True
                if not in_events or raw.startswith("Format:") or raw.strip().lower() == "[events]":
                    header_lines.append(raw)

        if not raw_events:
            print(f"lyrics   : no Default Dialogue lines found in {ass_path}")
            return

        # Rasterize crisp white lyric cores at 2x supersampling onto pure black via libass,
        # then generate an exact float32 Gaussian sapphire-blue (#0038FF) outer glow matching
        # staffroll_editor.html (zero double-premultiplication, zero muddy/dark halo!).
        ss = 2
        crop_w, crop_h = 960, 128
        tmp_name = "_tmp_lyrics_raster.ass"
        tmp_ass = os.path.join(HERE, tmp_name)
        # Regular weight (\b0) + 0.4px white stroke bolding (matching HTML boldWidth=0.4)
        core_tag = r"{\b0\bord0.4\blur0.15\shad0\1c&H00FFFFFF&\3c&H00FFFFFF&}"
        with open(tmp_ass, "w", encoding="utf-8-sig", newline="\r\n") as f:
            for hl in header_lines:
                # Force full-range PC.601 so libass renders pure 255 white
                if hl.strip().startswith("YCbCr Matrix:"):
                    f.write("YCbCr Matrix: PC.601\n")
                else:
                    f.write(hl + "\n")
            for idx, (_s, _e, style, txt) in enumerate(raw_events):
                t0_s = f"0:00:{idx:02d}.00"
                t1_s = f"0:00:{idx + 1:02d}.00"
                f.write(f"Dialogue: 0,{t0_s},{t1_s},{style},,0,0,0,,{core_tag}{txt}\n")

        cmd = [
            FFMPEG, "-v", "error",
            "-f", "lavfi", "-i", f"color=c=black:s={W0 * ss}x{H0 * ss}:r=1:d={len(raw_events)},format=rgb24",
            "-vf", f"ass={tmp_name},crop={crop_w * ss}:{crop_h * ss}:0:0",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        raw_bytes = subprocess.check_output(cmd, cwd=HERE)
        try:
            os.remove(tmp_ass)
        except OSError:
            pass

        frames_rgb_ss = np.frombuffer(raw_bytes, dtype=np.uint8).reshape(len(raw_events), crop_h * ss, crop_w * ss, 3)

        # Separable 1D Gaussian blur helper (sigma ~ 2.0 px at 1x -> matches HTML shadowBlur=4)
        def _gauss_blur_2d(img: np.ndarray, sigma: float = 2.0) -> np.ndarray:
            rad = int(np.ceil(sigma * 3.0))
            kx = np.arange(-rad, rad + 1, dtype=np.float32)
            ker = np.exp(-0.5 * (kx / sigma) ** 2)
            ker /= ker.sum()
            # Pad & convolve horizontally then vertically
            p = np.pad(img, ((0, 0), (rad, rad)), mode="constant")
            h_out = np.zeros_like(img, dtype=np.float32)
            for k_i, w_k in enumerate(ker):
                h_out += w_k * p[:, k_i:k_i + img.shape[1]]
            pv = np.pad(h_out, ((rad, rad), (0, 0)), mode="constant")
            v_out = np.zeros_like(img, dtype=np.float32)
            for k_i, w_k in enumerate(ker):
                v_out += w_k * pv[k_i:k_i + img.shape[0], :]
            return v_out

        inv_255 = np.float32(1.0 / 255.0)
        rng = np.random.default_rng(seed)

        for idx, (orig_s, orig_e, _style, _txt) in enumerate(raw_events):
            prev_e = raw_events[idx - 1][1] if idx > 0 else 0.0
            nxt_s = raw_events[idx + 1][0] if idx + 1 < len(raw_events) else 9999.0

            # Symmetric timing algorithm with zero dead invisible padding:
            # 1) Lead-in extension (forward): in particle mode, start gathering up to `lead_in_s`
            #    earlier so solid text finishes coalescing right around `orig_s` without colliding
            #    with the previous line's solid text.
            if self.fade_in_mode == "particle":
                gap_prev = max(0.0, orig_s - prev_e)
                max_lead = min(self.lead_in_s, gap_prev * 0.55 + 0.35) if idx > 0 else self.lead_in_s
                t_start = max(0.0, orig_s - max_lead)
                gather_dur = max(0.35, self.fade_in_s)
                t_hold_start = t_start + gather_dur
            else:
                t_start = orig_s
                gather_dur = self.fade_in_s
                t_hold_start = orig_s + self.fade_in_s

            # 2) Trailing extension (backward): extend into silence up to `extend_s`, allowing
            #    only the fading stardust tail to overlap smoothly into next line's incoming particles.
            gap_next = max(0.0, nxt_s - orig_e)
            if self.fade_in_mode == "particle":
                max_ext = min(self.extend_s, gap_next * 0.55 + 0.35) if idx + 1 < len(raw_events) else self.extend_s
            else:
                max_ext = min(self.extend_s, gap_next + 0.9) if idx + 1 < len(raw_events) else self.extend_s
            t_end = orig_e + max_ext
            t_dis_start = max(t_hold_start + 0.15, t_end - self.dissolve_s)
            dis_dur = max(0.30, t_end - t_dis_start)

            # Downsample 2x -> 1x exact box filter for ultra-clean anti-aliased white core alpha
            core_ss = frames_rgb_ss[idx].mean(axis=2, dtype=np.float32) * inv_255
            core_1x = core_ss.reshape(crop_h, ss, crop_w, ss).mean(axis=(1, 3))
            # Normalize peak white cleanly to 1.0 in case libass clamped slightly below 255
            peak = float(core_1x.max())
            if peak < 0.05:
                continue
            if peak < 0.995:
                core_1x = np.clip(core_1x / peak, 0.0, 1.0)

            # Generate pure luminous sapphire-blue (#0038FF) outer glow matching HTML 3-pass shadowBlur=4
            blur1 = _gauss_blur_2d(core_1x, sigma=2.1)
            glow_a = np.clip(1.0 - np.power(1.0 - np.clip(blur1, 0.0, 1.0), 3.0), 0.0, 1.0)

            # Premultiplied Over: crisp pure white (255,255,255) over luminous blue (0,56,255)
            ia_core = 1.0 - core_1x
            glow_vis = glow_a * ia_core
            al_full = np.clip(core_1x + glow_vis, 0.0, 1.0)

            nz_y, nz_x = np.nonzero(al_full > 0.006)
            if len(nz_x) == 0:
                continue
            x0 = max(0, int(nz_x.min()) - 2)
            x1 = min(crop_w, int(nz_x.max()) + 3)
            y0 = max(0, int(nz_y.min()) - 2)
            y1 = min(crop_h, int(nz_y.max()) + 3)

            c_sub = core_1x[y0:y1, x0:x1]
            g_sub = glow_vis[y0:y1, x0:x1]
            al = al_full[y0:y1, x0:x1].astype(np.float32)

            # Exact premultiplied RGB: pure white core + pure #0038FF glow (ZERO black/muddy fringe!)
            rp = (255.0 * c_sub + 0.0 * g_sub).astype(np.float32)
            gp = (255.0 * c_sub + 56.0 * g_sub).astype(np.float32)
            bp = (255.0 * c_sub + 255.0 * g_sub).astype(np.float32)

            yp = KR * rp + KG * gp + KB * bp
            dup = (bp - yp) * np.float32(1.0 / 1.772)
            dvp = (rp - yp) * np.float32(1.0 / 1.402)

            bh, bw = al.shape
            yy, xx = np.mgrid[0:bh, 0:bw].astype(np.float32)
            nx = xx / max(bw - 1, 1)
            ny = yy / max(bh - 1, 1)

            # Organic multi-frequency 2D noise wave (upper-left -> lower-right)
            noise = (
                0.18 * np.sin(xx * 0.10 + yy * 0.09 + idx * 0.7) * np.cos(xx * 0.06 - yy * 0.14 + 1.3)
                + 0.12 * np.sin(xx * 0.25 - yy * 0.19 + 2.1)
                + 0.16 * rng.uniform(0.0, 1.0, size=(bh, bw)).astype(np.float32)
            )
            nz = al > 0.02
            raw_t = 0.72 * nx + 0.28 * ny + noise
            r_lo = float(raw_t[nz].min())
            r_hi = float(raw_t[nz].max())
            norm_wave = np.clip((raw_t - r_lo) / max(r_hi - r_lo, 1e-6), 0.0, 1.0)

            # Tightened dissolve timings so particles stay visibly luminous right up to t_end (zero dead tail)
            sweep_dur = dis_dur * 0.54
            fade_edge = min(0.10, dis_dur * 0.08)
            t_emit_map = norm_wave * sweep_dur

            # Symmetric gather (fade-in from bottom-right): lower-right arrives first -> sweeps toward upper-left
            in_sweep_dur = gather_dur * 0.54
            in_fade_edge = min(0.10, gather_dur * 0.08)
            t_arrive_map = (1.0 - norm_wave) * in_sweep_dur

            py_idx, px_idx = np.nonzero(nz)
            n_p = len(py_idx)
            p_x0 = px_idx.astype(np.float32) + float(x0)
            p_y0 = py_idx.astype(np.float32) + float(y0)
            p_yp = yp[py_idx, px_idx].astype(np.float32)
            p_dup = dup[py_idx, px_idx].astype(np.float32)
            p_dvp = dvp[py_idx, px_idx].astype(np.float32)
            p_al = al[py_idx, px_idx].astype(np.float32)
            p_temit = t_emit_map[py_idx, px_idx].astype(np.float32)
            p_tarrive = t_arrive_map[py_idx, px_idx].astype(np.float32)

            # Compact gentle stardust drift (tightened life range -> no dead gap!)
            rem_life_hi = max(0.28, dis_dur - sweep_dur)
            rem_life_lo = max(0.22, rem_life_hi * 0.76)
            p_life = rng.uniform(rem_life_lo, rem_life_hi, size=n_p).astype(np.float32)

            in_life_hi = max(0.22, gather_dur - in_sweep_dur)
            in_life_lo = max(0.18, in_life_hi * 0.76)
            p_in_life = rng.uniform(in_life_lo, in_life_hi, size=n_p).astype(np.float32)

            p_vx = -rng.uniform(10.0, 32.0, size=n_p).astype(np.float32)
            p_vy = -rng.uniform(3.0, 13.0, size=n_p).astype(np.float32)
            p_ax = -rng.uniform(2.0, 9.0, size=n_p).astype(np.float32)
            p_ay = -rng.uniform(1.0, 5.0, size=n_p).astype(np.float32)
            p_sway_amp = rng.uniform(1.2, 4.5, size=n_p).astype(np.float32)
            p_sway_freq = rng.uniform(2.2, 4.4, size=n_p).astype(np.float32)
            p_phase = rng.uniform(0.0, 2.0 * np.pi, size=n_p).astype(np.float32)
            p_twinkle_freq = rng.uniform(8.0, 15.0, size=n_p).astype(np.float32)

            bright_ids = np.nonzero((p_yp > 140.0) & (p_al > 0.65))[0]
            if len(bright_ids) > 120:
                spark_ids = rng.choice(bright_ids, size=120, replace=False)
            else:
                spark_ids = bright_ids

            self.lines.append({
                "t_start": t_start,
                "t_hold_start": t_hold_start,
                "t_dis_start": t_dis_start,
                "t_end": t_end,
                "gather_dur": gather_dur,
                "in_sweep_dur": in_sweep_dur,
                "in_fade_edge": in_fade_edge,
                "dis_dur": dis_dur,
                "sweep_dur": sweep_dur,
                "fade_edge": fade_edge,
                "x0": x0, "x1": x1, "y0": y0, "y1": y1,
                "yp": yp, "dup": dup, "dvp": dvp, "al": al,
                "nx_row": (np.arange(bw, dtype=np.float32) / max(bw - 1, 1))[None, :],
                "t_emit_map": t_emit_map,
                "t_arrive_map": t_arrive_map,
                "p_x0": p_x0, "p_y0": p_y0,
                "p_yp": p_yp, "p_dup": p_dup, "p_dvp": p_dvp, "p_al": p_al,
                "p_temit": p_temit, "p_life": p_life,
                "p_tarrive": p_tarrive, "p_in_life": p_in_life,
                "p_vx": p_vx, "p_vy": p_vy, "p_ax": p_ax, "p_ay": p_ay,
                "p_sway_amp": p_sway_amp, "p_sway_freq": p_sway_freq,
                "p_phase": p_phase, "p_twinkle_freq": p_twinkle_freq,
                "spark_ids": spark_ids,
            })

        print(f"lyrics   : {len(self.lines)} lines loaded from {ass_path} "
              f"(fade_in={fade_in_ms:.0f}ms [{fade_in_mode}], lead_in={lead_in_ms:.0f}ms, "
              f"extend={extend_ms:.0f}ms, dissolve={dissolve_ms:.0f}ms, outer-glow)")

    def _splat_particles(
        self,
        ln: dict,
        out_buf: np.ndarray,
        t_eval: float,
        p_t0: np.ndarray,
        p_life_arr: np.ndarray,
        fade_edge: float,
        dir_sign: float,
    ) -> None:
        """
        Vectorized sub-pixel stardust splatting.
        dir_sign = +1.0 -> dissolve (particles drift upper-left: vx<0, vy<0)
        dir_sign = -1.0 -> gather   (time-reversed: particles arrive from bottom-right: -vx>0, -vy>0)
        """
        dt = t_eval - p_t0
        alive = (dt > 0.0) & (dt < p_life_arr)
        if not alive.any():
            return

        idx = np.nonzero(alive)[0]
        dt_a = dt[idx]
        u = dt_a / p_life_arr[idx]

        sway = ln["p_sway_amp"][idx] * np.sin(dt_a * ln["p_sway_freq"][idx] + ln["p_phase"][idx])
        px = ln["p_x0"][idx] + dir_sign * (ln["p_vx"][idx] * dt_a + 0.5 * ln["p_ax"][idx] * dt_a * dt_a) + sway * 0.65
        py = ln["p_y0"][idx] + dir_sign * (ln["p_vy"][idx] * dt_a + 0.5 * ln["p_ay"][idx] * dt_a * dt_a) - sway * 0.35

        fade_in = np.clip(dt_a / fade_edge, 0.0, 1.0)
        fade_out = np.power(np.clip(1.0 - u, 0.0, 1.0), 1.20)
        twinkle = 0.84 + 0.16 * np.sin(dt_a * ln["p_twinkle_freq"][idx] + ln["p_phase"][idx])
        w_vis = (fade_in * fade_out * twinkle).astype(np.float32)

        inb = (px >= 1.0) & (px < W0 - 2.0) & (py >= 1.0) & (py < H0 - 2.0) & (w_vis > 1e-4)
        if not inb.any():
            return

        px = px[inb]
        py = py[inb]
        w_vis = w_vis[inb]
        sel = idx[inb]

        boost = 1.0 + 0.25 * np.sin(np.clip(u[inb], 0.0, 1.0) * np.pi)
        p_y = ln["p_yp"][sel] * w_vis * boost
        p_du = ln["p_dup"][sel] * w_vis * boost
        p_dv = ln["p_dvp"][sel] * w_vis * boost
        p_a = ln["p_al"][sel] * w_vis

        x0_i = np.floor(px).astype(np.int32)
        y0_i = np.floor(py).astype(np.int32)
        fx = (px - x0_i).astype(np.float32)
        fy = (py - y0_i).astype(np.float32)

        bx0 = max(0, int(x0_i.min()) - 2)
        bx1 = min(W0, int(x0_i.max()) + 4)
        by0 = max(0, int(y0_i.min()) - 2)
        by1 = min(H0, int(y0_i.max()) + 4)
        bw = bx1 - bx0
        bh = by1 - by0
        lx = x0_i - bx0
        ly = y0_i - by0

        acc = np.zeros((4, bh, bw), dtype=np.float32)
        for dy_o, wy in ((0, 1.0 - fy), (1, fy)):
            for dx_o, wx in ((0, 1.0 - fx), (1, fx)):
                wt = wx * wy
                np.add.at(acc[0], (ly + dy_o, lx + dx_o), p_y * wt)
                np.add.at(acc[1], (ly + dy_o, lx + dx_o), p_du * wt)
                np.add.at(acc[2], (ly + dy_o, lx + dx_o), p_dv * wt)
                np.add.at(acc[3], (ly + dy_o, lx + dx_o), p_a * wt)

        spark_ids = ln["spark_ids"]
        if len(spark_ids):
            dt_s = t_eval - p_t0[spark_ids]
            s_alive = (dt_s > 0.0) & (dt_s < p_life_arr[spark_ids])
            if s_alive.any():
                s_idx = spark_ids[s_alive]
                dt_sa = dt_s[s_alive]
                u_s = dt_sa / p_life_arr[s_idx]
                sway_s = ln["p_sway_amp"][s_idx] * np.sin(dt_sa * ln["p_sway_freq"][s_idx] + ln["p_phase"][s_idx])
                sx = np.rint(ln["p_x0"][s_idx] + dir_sign * (ln["p_vx"][s_idx] * dt_sa + 0.5 * ln["p_ax"][s_idx] * dt_sa * dt_sa) + sway_s * 0.65).astype(np.int32)
                sy = np.rint(ln["p_y0"][s_idx] + dir_sign * (ln["p_vy"][s_idx] * dt_sa + 0.5 * ln["p_ay"][s_idx] * dt_sa * dt_sa) - sway_s * 0.35).astype(np.int32)
                s_vis = (np.clip(dt_sa / fade_edge, 0.0, 1.0)
                         * np.power(np.clip(1.0 - u_s, 0.0, 1.0), 1.15)
                         * (0.75 + 0.25 * np.sin(dt_sa * 16.0 + ln["p_phase"][s_idx]))).astype(np.float32)
                s_in = (sx >= bx0 + 1) & (sx < bx1 - 1) & (sy >= by0 + 1) & (sy < by1 - 1) & (s_vis > 0.02)
                if s_in.any():
                    lsx = sx[s_in] - bx0
                    lsy = sy[s_in] - by0
                    sv = s_vis[s_in]
                    for oy, ox, k in (
                        (0, 0, 0.42),
                        (-1, 0, 0.20), (1, 0, 0.20), (0, -1, 0.20), (0, 1, 0.20),
                        (-1, -1, 0.09), (-1, 1, 0.09), (1, -1, 0.09), (1, 1, 0.09),
                    ):
                        np.add.at(acc[0], (lsy + oy, lsx + ox), 205.0 * sv * k)
                        np.add.at(acc[1], (lsy + oy, lsx + ox), 34.0 * sv * k)
                        np.add.at(acc[2], (lsy + oy, lsx + ox), -16.0 * sv * k)
                        np.add.at(acc[3], (lsy + oy, lsx + ox), 0.72 * sv * k)

        a_eff = np.clip(acc[3], 0.0, 1.0)
        scale_norm = np.where(acc[3] > 1.0, 1.0 / np.maximum(acc[3], 1e-6), 1.0)
        ia = 1.0 - a_eff
        sub = out_buf[:, by0:by1, bx0:bx1]
        sub[0] = sub[0] * ia + acc[0] * scale_norm
        sub[1] = 128.0 + (sub[1] - 128.0) * ia + acc[1] * scale_norm
        sub[2] = 128.0 + (sub[2] - 128.0) * ia + acc[2] * scale_norm

    def composite_frame(self, n: int, out_buf: np.ndarray) -> None:
        t = n / self.fps
        for ln in self.lines:
            if t < ln["t_start"] or t >= ln["t_end"]:
                continue

            x0, x1, y0, y1 = ln["x0"], ln["x1"], ln["y0"], ln["y1"]

            # Phase 1: Particle gather fade-in (symmetric mirror from bottom-right -> upper-left)
            if self.fade_in_mode == "particle" and t < ln["t_hold_start"]:
                t_rem = ln["t_hold_start"] - t
                in_edge = ln["in_fade_edge"]
                if t_rem < ln["in_sweep_dur"] + in_edge:
                    keep = np.clip(1.0 - (t_rem - ln["t_arrive_map"]) / in_edge, 0.0, 1.0).astype(np.float32)
                    if keep.max() > 1e-4:
                        sub = out_buf[:, y0:y1, x0:x1]
                        a = ln["al"] * keep
                        ia = 1.0 - a
                        sub[0] = sub[0] * ia + ln["yp"] * keep
                        sub[1] = 128.0 + (sub[1] - 128.0) * ia + ln["dup"] * keep
                        sub[2] = 128.0 + (sub[2] - 128.0) * ia + ln["dvp"] * keep
                self._splat_particles(
                    ln, out_buf, t_rem, ln["p_tarrive"], ln["p_in_life"], in_edge, dir_sign=-1.0
                )
                continue

            # Phase 1 (non-particle) & Phase 2 (intact hold)
            if t < ln["t_dis_start"]:
                u = min(1.0, (t - ln["t_start"]) / max(self.fade_in_s, 1e-6))
                if u <= 1e-4:
                    continue
                sub = out_buf[:, y0:y1, x0:x1]
                if u >= 1.0 or self.fade_in_mode == "particle":
                    a = ln["al"]
                    ia = 1.0 - a
                    sub[0] = sub[0] * ia + ln["yp"]
                    sub[1] = 128.0 + (sub[1] - 128.0) * ia + ln["dup"]
                    sub[2] = 128.0 + (sub[2] - 128.0) * ia + ln["dvp"]
                elif self.fade_in_mode == "ltr":
                    feather = np.float32(0.28)
                    front = np.float32(u * (1.0 + feather))
                    m = np.clip((front - ln["nx_row"]) / feather, 0.0, 1.0)
                    w_map = m * m * (3.0 - 2.0 * m)
                    a = ln["al"] * w_map
                    ia = 1.0 - a
                    sub[0] = sub[0] * ia + ln["yp"] * w_map
                    sub[1] = 128.0 + (sub[1] - 128.0) * ia + ln["dup"] * w_map
                    sub[2] = 128.0 + (sub[2] - 128.0) * ia + ln["dvp"] * w_map
                else:
                    w = np.float32(1.0 - (1.0 - u) ** 3) if self.fade_in_mode == "ease-out" else np.float32(u)
                    a = ln["al"] * w
                    ia = 1.0 - a
                    sub[0] = sub[0] * ia + ln["yp"] * w
                    sub[1] = 128.0 + (sub[1] - 128.0) * ia + ln["dup"] * w
                    sub[2] = 128.0 + (sub[2] - 128.0) * ia + ln["dvp"] * w
                continue

            # Phase 3: pixel-level stardust dissolve (toward upper-left)
            t_rel = t - ln["t_dis_start"]
            fade_edge = ln["fade_edge"]
            if t_rel < ln["sweep_dur"] + fade_edge:
                keep = np.clip(1.0 - (t_rel - ln["t_emit_map"]) / fade_edge, 0.0, 1.0).astype(np.float32)
                if keep.max() > 1e-4:
                    sub = out_buf[:, y0:y1, x0:x1]
                    a = ln["al"] * keep
                    ia = 1.0 - a
                    sub[0] = sub[0] * ia + ln["yp"] * keep
                    sub[1] = 128.0 + (sub[1] - 128.0) * ia + ln["dup"] * keep
                    sub[2] = 128.0 + (sub[2] - 128.0) * ia + ln["dvp"] * keep

            self._splat_particles(
                ln, out_buf, t_rel, ln["p_temit"], ln["p_life"], fade_edge, dir_sign=+1.0
            )


def main():
    ap = argparse.ArgumentParser(description="Single-pass float32 renderer for ending_iwasawa")
    ap.add_argument("--image", default=resolve_default_staffroll(),
                    help="Path to translated staffroll PNG (any integer scale: 2x/4x/8x/10x)")
    ap.add_argument("--no-staffroll", action="store_true",
                    help="Render text-free smooth sky video only (no staffroll overlay)")
    ap.add_argument("--sky-png", default=None,
                    help="Optional custom 1280x2496 sky PNG to override float32 sky_master_yuv.npy")
    ap.add_argument("--out", default=os.path.join(FOLDER, "cn_ef_sr_iw00.mkv"),
                    help="Output FFV1 lossless MKV path")
    ap.add_argument("--fps", type=int, default=60,
                    help="Output frame rate (default: 60 fps for silky-smooth scrolling; 30 for original)")
    ap.add_argument("--start", type=int, default=733,
                    help="First 30fps-equivalent frame where staffroll enters bottom of screen (default: 733 -> t=24.433s)")
    ap.add_argument("--end", type=int, default=7454,
                    help="30fps-equivalent frame where staffroll stops and freezes (default: 7454 -> t=248.467s)")
    ap.add_argument("--travel", choices=("original", "full", "fixed"), default="original",
                    help="original = end like source (default); full = scroll all the way off; fixed = fixed speed")
    ap.add_argument("--end-row", type=float, default=360.0,
                    help="--travel original: screen row where last content row stops at --end")
    ap.add_argument("--tail-1x", type=float, default=360.0,
                    help="--travel original: blank margin below last credit line in 1x screen px")
    ap.add_argument("--fixed-speed", type=float, default=1.69725)
    ap.add_argument("--dither", choices=("none", "bayer-y", "tpdf"), default="none",
                    help="Sky dithering mode: none (default, clean float32->uint8, ~22Mbps FFV1, 5x smaller "
                         "jitter-free -g 1 OGV with +6 dB higher PSNR), bayer-y (~41Mbps FFV1), tpdf (~120Mbps)")
    ap.add_argument("--no-dither", action="store_true",
                    help="Alias for --dither none")
    ap.add_argument("--limit", type=int, default=0,
                    help="Render only first N frames (smoke test)")
    ap.add_argument("--start-frame", type=int, default=0,
                    help="Optional first output frame index to render (for quick segment previews)")
    ap.add_argument("--end-frame", type=int, default=0,
                    help="Optional exclusive last output frame index (0 = full length)")
    ap.add_argument("--maeda-dissolve", dest="maeda_dissolve", action="store_true", default=True,
                    help="Enable Maeda Jun tribute particle-dissolve effect (default: enabled)")
    ap.add_argument("--no-maeda-dissolve", dest="maeda_dissolve", action="store_false",
                    help="Disable Maeda Jun tribute particle-dissolve effect")
    ap.add_argument("--maeda-y-band", default="1270,1410",
                    help="Hardcoded 1x Y-range (y0,y1) of '游戏设计 / 麻枝 准' in staffroll PNG")
    ap.add_argument("--maeda-trigger-y", type=float, default=140.0,
                    help="Screen Y row (px from top) where Maeda Jun dissolve begins (default: 140 -> sweeps across top 5/6 mark y=120)")
    ap.add_argument("--lyrics-ass", default=os.path.join(HERE, "cn_ef_sr_iw00_orig.ass"),
                    help="Optional clean ASS file to render lyrics with pixel-level stardust dissolve directly in float32 YUV")
    ap.add_argument("--no-lyrics", action="store_true",
                    help="Disable built-in pixel-dissolve lyrics rendering")
    ap.add_argument("--lyrics-fade-in-ms", type=float, default=1200.0,
                    help="Duration of lyric fade-in in ms (default: 1200 for particle mode)")
    ap.add_argument("--lyrics-fade-in-mode", choices=("linear", "ease-out", "ltr", "particle"), default="particle",
                    help="Lyric fade-in mode: particle (default, symmetric bottom-right gather), ease-out, linear, or ltr")
    ap.add_argument("--lyrics-lead-in-ms", type=float, default=750.0,
                    help="Max start-time lead-in extension (ms) before orig_start in particle fade-in mode (default: 750)")
    ap.add_argument("--lyrics-extend-ms", type=float, default=1200.0,
                    help="Max end-time extension into trailing silence in ms without overlapping next line (default: 1200)")
    ap.add_argument("--lyrics-dissolve-ms", type=float, default=1500.0,
                    help="Duration of lyric pixel-dissolve fade-out in ms (default: 1500)")
    ap.add_argument("--codec", choices=("auto", "h264", "ffv1"), default="auto",
                    help="Output video codec: auto (h264 for .mp4, ffv1 for .mkv), h264, or ffv1")
    ap.add_argument("--bgm", default=None,
                    help="Optional BGM audio file (e.g. Hajimari.ogg) to mux as AAC-LC")
    ap.add_argument("--crf", type=float, default=13.0,
                    help="x264 CRF quality when outputting H.264 (default: 13.0)")
    ap.add_argument("--preset", default="slow",
                    help="x264 preset when outputting H.264 (default: slow)")
    ap.add_argument("--pix-fmt", default="yuv444p",
                    choices=("yuv444p", "yuv444p10le", "yuv420p10le", "yuv420p"),
                    help="H.264 output pixel format (default: yuv444p)")
    ap.add_argument("--gop", type=int, default=0,
                    help="H.264 max keyframe interval (0 = auto 2 seconds)")
    ap.add_argument("--audio-bitrate", default="256k",
                    help="AAC-LC audio bitrate when --bgm is provided (default: 256k)")
    a = ap.parse_args()
    if a.no_dither:
        a.dither = "none"

    t_start = time.time()

    # 1. Load sky master (float32 YUV) + smooth render trajectory & fade curve
    rp = np.load(os.path.join(HERE, "render_params.npz"))
    U_BASE = int(rp["U_BASE"])
    H_M = int(rp["H_M"])
    pos_render = rp["pos_render"]
    fade_smooth = rp["fade_smooth"]
    v_refined = float(rp["v_refined"])

    if a.sky_png:
        print(f"sky      : custom PNG {a.sky_png}")
        sky_rgb = np.asarray(Image.open(a.sky_png).convert("RGB"), dtype=np.float32)
        if sky_rgb.shape[1] != W0 or sky_rgb.shape[0] != H_M:
            sys.exit(f"[ERROR] Custom sky PNG must be {W0}x{H_M}, got {sky_rgb.shape[1]}x{sky_rgb.shape[0]}")
        M_sky = rgb_to_yuv_bt601_full(sky_rgb).astype(np.float32)
    else:
        sky_npy = os.path.join(HERE, "sky_master_yuv.npy")
        if not os.path.exists(sky_npy):
            sys.exit(f"[ERROR] Missing {sky_npy} -- run 02_reconstruct_sky.py first.")
        M_sky = np.load(sky_npy).astype(np.float32)
        print(f"sky      : float32 master {sky_npy}  shape={M_sky.shape}")

    fps = a.fps
    fps_mult = fps / float(BASE_FPS)
    n_total = int(round(BASE_N_TOTAL * fps_mult))  # 15660 at 60 fps -> exact 261.000 s

    # Determine exact sky trajectory & fade at target fps (analytical linear pan + linear fade!)
    fade_x30 = np.arange(len(fade_smooth), dtype=np.float64)
    # Last 30fps index where fade_smooth > 0
    n_black_30 = int(np.nonzero(fade_smooth <= 1e-6)[0][0]) if (fade_smooth <= 1e-6).any() else len(fade_smooth)
    n_black = int(np.ceil(n_black_30 * fps_mult))
    # Precompute pos_render_fps and fade_fps for frames 0..n_black
    t30_sky = np.arange(n_black + 1, dtype=np.float64) / fps_mult
    pos_render_fps = v_refined * t30_sky
    fade_fps = np.interp(t30_sky, fade_x30, fade_smooth)
    # Tighten exact n_black where interpolated fade hits <= 1e-6
    zero_idx = np.nonzero(fade_fps <= 1e-6)[0]
    if len(zero_idx):
        n_black = int(zero_idx[0])
    print(f"timing   : {fps} fps  ({n_total} frames, exact {n_total / fps:.3f} s)")
    print(f"motion   : smooth constant sky pan = {v_refined / fps_mult:.6f} px/frame ({v_refined * BASE_FPS:.3f} px/s)")
    print(f"           sky active frames 0..{n_black-1} (fade out -> black at frame {n_black}, t={n_black/fps:.3f}s)")

    # 2. Load staffroll (unless --no-staffroll)
    table, scale, IH, pad, x_lo, x_hi, IH1 = None, 1, 0, 0, 0, W0, 0.0
    start_f = a.start * fps_mult
    end_f = a.end * fps_mult
    span_f = end_f - start_f
    speed = 0.0
    if not a.no_staffroll:
        if not os.path.exists(a.image):
            sys.exit(f"[ERROR] Staffroll image not found: {a.image}")
        table, scale, IH, pad, x_lo, x_hi = load_staffroll_premul_h(a.image)
        IH1 = IH / scale
        if a.travel == "original":
            cb = IH1 - a.tail_1x
            d_end = cb + H0 - a.end_row
            speed = d_end / span_f
            print(f"roll     : source-style ending  last_content_1x = {IH1:.1f} - {a.tail_1x:.1f} = {cb:.1f}")
            print(f"           travel = {d_end:.1f} px over frames {start_f:g}..{end_f:g} -> speed = {speed:.6f} px/f ({speed*fps:.3f} px/s)")
        elif a.travel == "full":
            speed = (IH1 + H0) / span_f
            print(f"roll     : full traverse  speed = {speed:.6f} px/f ({speed*fps:.3f} px/s)")
        else:
            speed = a.fixed_speed / fps_mult
            print(f"roll     : fixed speed    speed = {speed:.6f} px/f ({speed*fps:.3f} px/s)")
    else:
        print("roll     : disabled (--no-staffroll)")

    # 2b. Optional Maeda Jun tribute particle dissolve effect
    maeda_fx: MaedaDissolveEffect | None = None
    if (not a.no_staffroll) and a.maeda_dissolve and table is not None:
        my0, my1 = [int(v.strip()) for v in a.maeda_y_band.split(",")]
        maeda_fx = MaedaDissolveEffect(
            table=table,
            scale=scale,
            pad=pad,
            x_lo=x_lo,
            x_hi=x_hi,
            y0_1x=my0,
            y1_1x=my1,
            trigger_y=a.maeda_trigger_y,
            fps=fps,
            speed_px_per_frame=speed,
            start_f=start_f,
        )

    # 2c. Optional pixel-dissolve lyrics overlay (renders directly in float32 YUV)
    lyrics_fx: LyricsDissolveOverlay | None = None
    if (not a.no_lyrics) and a.lyrics_ass and os.path.exists(a.lyrics_ass):
        lyrics_fx = LyricsDissolveOverlay(
            ass_path=a.lyrics_ass,
            fps=fps,
            fade_in_ms=a.lyrics_fade_in_ms,
            fade_in_mode=a.lyrics_fade_in_mode,
            lead_in_ms=a.lyrics_lead_in_ms,
            dissolve_ms=a.lyrics_dissolve_ms,
            extend_ms=a.lyrics_extend_ms,
        )
    out_abs = os.path.abspath(a.out)
    outdir = os.path.dirname(out_abs) or "."
    os.makedirs(outdir, exist_ok=True)
    try:
        if os.path.exists(out_abs):
            open(out_abs, "r+b").close()
        else:
            open(out_abs, "wb").close()
    except OSError as e:
        sys.exit(f"[ERROR] Cannot write output file:\n  {out_abs}\n  {e}\n"
                 f"  -> Close it in any media player / Aegisub, or pass --out <other.mkv>.")

    # 4. Launch FFmpeg encoder (direct HQ H.264 + AAC MP4 or lossless FFV1 MKV)
    frame_begin = max(0, a.start_frame)
    frame_end = a.end_frame if a.end_frame > 0 else (a.limit if a.limit > 0 else n_total)
    frame_end = min(frame_end, n_total)
    total_frames = frame_end - frame_begin
    vid_dur = total_frames / float(fps)
    start_sec = frame_begin / float(fps)

    use_h264 = (a.codec == "h264") or (a.codec == "auto" and out_abs.lower().endswith(".mp4"))
    bgm_abs = os.path.abspath(a.bgm) if a.bgm else None
    if bgm_abs and not os.path.exists(bgm_abs):
        sys.exit(f"[ERROR] BGM audio not found: {bgm_abs}")

    enc_log = os.path.join(HERE, "last_render_encode.log")
    fenc = open(enc_log, "wb")
    cmd = [
        FFMPEG, "-v", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "yuv444p", "-s", f"{W0}x{H0}", "-r", str(fps), "-i", "-",
    ]
    if bgm_abs:
        if start_sec > 0.0:
            cmd += ["-ss", f"{start_sec:.6f}"]
        cmd += ["-i", bgm_abs]

    cmd += ["-map", "0:v:0"]
    if bgm_abs:
        cmd += ["-map", "1:a:0"]

    if use_h264:
        gop = a.gop if a.gop > 0 else max(30, int(round(fps * 2.0)))
        vf_str = (
            "setparams=range=full:colorspace=bt470bg:color_primaries=bt709:color_trc=bt709,"
            "zscale=matrix=709:range=limited:dither=error_diffusion,"
            f"format={a.pix_fmt}"
        )
        x264_params = "aq-mode=3:aq-strength=0.9:deblock=-1,-1:chroma-qp-offset=-2:bframes=6:ref=5"
        cmd += [
            "-vf", vf_str,
            "-c:v", "libx264",
            "-crf", f"{a.crf:g}",
            "-preset", a.preset,
            "-g", str(gop),
            "-pix_fmt", a.pix_fmt,
            "-x264-params", x264_params,
            "-color_range", "tv",
            "-colorspace", "bt709",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
        ]
        if bgm_abs:
            af_str = f"apad=whole_dur={vid_dur:.6f},atrim=0:{vid_dur:.6f}"
            cmd += ["-af", af_str, "-c:a", "aac", "-b:a", a.audio_bitrate, "-ar", "44100", "-ac", "2"]
        else:
            cmd += ["-an"]
        if out_abs.lower().endswith(".mp4"):
            cmd += ["-movflags", "+faststart"]
        cmd.append(out_abs)
        print(f"output   : {out_abs}")
        print(f"encoder  : libx264 ({a.pix_fmt}, CRF={a.crf:g}, preset={a.preset}, g={gop}, BT.709 limited, {fps} fps, {total_frames} frames)")
        print(f"audio    : {f'AAC-LC {a.audio_bitrate} from {bgm_abs} (aligned to {vid_dur:.3f} s)' if bgm_abs else 'none'}")
    else:
        cmd += [
            "-c:v", "ffv1", "-level", "3", "-g", "1", "-slices", "16", "-slicecrc", "1",
            "-pix_fmt", "yuv444p",
        ]
        if bgm_abs:
            cmd += ["-c:a", "copy"]
        else:
            cmd += ["-an"]
        cmd.append(out_abs)
        print(f"output   : {out_abs}")
        print(f"encoder  : FFV1 level 3 (-g 1, -slices 16, yuv444p, {fps} fps, {total_frames} frames, dither={a.dither})")

    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=fenc, bufsize=10 ** 8)

    def fail_encoder(msg: str):
        fenc.close()
        try:
            err_txt = open(enc_log, "rb").read().decode("utf-8", "replace").strip()
        except OSError:
            err_txt = ""
        if err_txt:
            print(f"\n--- ffmpeg said ---\n{err_txt[-3000:]}")
        sys.exit(f"[ERROR] {msg} (exit={enc.poll()})")

    # Pre-built pure black frame bytes
    black_u8 = np.zeros((3, H0, W0), dtype=np.uint8)
    black_u8[1] = 128
    black_u8[2] = 128
    black_bytes = black_u8.tobytes()

    # Sky dithering setup:
    #   bayer-y (default): 4x4 ordered Bayer matrix in [-0.46875, +0.46875] applied to Y only,
    #     locked to sky vertical scroll phase so it moves smoothly with the clouds (no static
    #     screen-door, zero luma banding even during fade-out, ~40 Mbps FFV1, 75+ fps 1-thread decode!).
    #   tpdf: 3-channel uncorrelated random TPDF noise (~120 Mbps FFV1).
    #   none: pure float32 -> rint (~22 Mbps FFV1).
    bayer4_shifts = None
    dither_bank = None
    DITHER_PERIOD = 16
    if a.dither == "bayer-y":
        b4 = (np.array([
            [ 0,  8,  2, 10],
            [12,  4, 14,  6],
            [ 3, 11,  1,  9],
            [15,  7, 13,  5],
        ], dtype=np.float32) + 0.5) / 16.0 - 0.5
        b4_full = np.tile(b4, (H0 // 4, W0 // 4))
        bayer4_shifts = [np.roll(b4_full, sh, axis=0) for sh in range(4)]
    elif a.dither == "tpdf":
        rng = np.random.default_rng(20261129)
        dither_bank = (
            rng.uniform(-0.375, 0.375, (DITHER_PERIOD, 3, H0, W0)).astype(np.float32)
            + rng.uniform(-0.375, 0.375, (DITHER_PERIOD, 3, H0, W0)).astype(np.float32)
        )

    frozen_tail_bytes: bytes | None = None
    out_buf = np.empty((3, H0, W0), dtype=np.float32)
    t_render = time.time()

    for n in range(frame_begin, frame_end):
        # Fast path: frozen tail (n >= end_f and sky already black)
        if (not a.no_staffroll) and n >= end_f and n >= n_black and frozen_tail_bytes is not None:
            try:
                enc.stdin.write(frozen_tail_bytes)
            except (BrokenPipeError, OSError):
                fail_encoder(f"encoder died at frame {n}")
            if n % 1000 == 0 and n > 0:
                el = time.time() - t_render
                print(f"  frame {n:5d}/{total_frames}  ({n/max(el,1e-9):.1f} fps, {el:.0f}s)", flush=True)
            continue

        # Check whether staffroll is visible on frame n
        has_roll = False
        d_1x = 0.0
        if not a.no_staffroll and n > start_f:
            d_1x = min(n - start_f, span_f) * speed
            top_1x = H0 - d_1x
            has_roll = (d_1x > 0.0) and (top_1x + IH1 > 0.0)

        # Pure black frame with no staffroll and no lyrics
        if n >= n_black and not has_roll and lyrics_fx is None:
            try:
                enc.stdin.write(black_bytes)
            except (BrokenPipeError, OSError):
                fail_encoder(f"encoder died at frame {n}")
            if n % 1000 == 0 and n > 0:
                el = time.time() - t_render
                print(f"  frame {n:5d}/{total_frames}  ({n/max(el,1e-9):.1f} fps, {el:.0f}s)", flush=True)
            continue

        # 1. Background in float32 YUV
        if n < n_black:
            u0 = U_BASE - float(pos_render_fps[n])
            bg = sample_sky_lanczos3(M_sky, u0)
            f_fade = float(fade_fps[n])
            if f_fade < 0.99999:
                bg[0] *= f_fade
                bg[1] = 128.0 + (bg[1] - 128.0) * f_fade
                bg[2] = 128.0 + (bg[2] - 128.0) * f_fade
            is_sky = True
        else:
            bg = None
            f_fade = 0.0
            is_sky = False

        # 2. Composite premultiplied staffroll directly in float32 YUV (only on active cols [x_lo:x_hi])
        if has_roll:
            y_p, du_p, dv_p, alpha = sample_staffroll_frame(table, scale, pad, d_1x)
            if maeda_fx is not None and maeda_fx.is_active(n):
                maeda_fx.mask_intact_staffroll(n, d_1x, y_p, du_p, dv_p, alpha)
            if is_sky:
                out_buf[:] = bg
                ia = 1.0 - alpha
                out_buf[0, :, x_lo:x_hi] = bg[0, :, x_lo:x_hi] * ia + y_p
                out_buf[1, :, x_lo:x_hi] = 128.0 + (bg[1, :, x_lo:x_hi] - 128.0) * ia + du_p
                out_buf[2, :, x_lo:x_hi] = 128.0 + (bg[2, :, x_lo:x_hi] - 128.0) * ia + dv_p
            else:
                out_buf[0] = 0.0
                out_buf[1] = 128.0
                out_buf[2] = 128.0
                out_buf[0, :, x_lo:x_hi] = y_p
                out_buf[1, :, x_lo:x_hi] = 128.0 + du_p
                out_buf[2, :, x_lo:x_hi] = 128.0 + dv_p
        else:
            if is_sky:
                out_buf[:] = bg
            else:
                out_buf[0] = 0.0
                out_buf[1] = 128.0
                out_buf[2] = 128.0

        if maeda_fx is not None and maeda_fx.is_particles_alive(n):
            maeda_fx.composite_particles(n, out_buf)
        if lyrics_fx is not None:
            lyrics_fx.composite_frame(n, out_buf)

        # 3. Single final quantization to uint8 (with low-entropy sky dithering on active sky only)
        if is_sky and bayer4_shifts is not None:
            d_scale = np.float32(min(f_fade * 8.0, 1.0))
            by = bayer4_shifts[int(round(pos_render_fps[n])) % 4]
            if has_roll:
                if x_lo > 0:
                    out_buf[0, :, :x_lo] += by[:, :x_lo] * d_scale
                if x_hi < W0:
                    out_buf[0, :, x_hi:] += by[:, x_hi:] * d_scale
                out_buf[0, :, x_lo:x_hi] += by[:, x_lo:x_hi] * ((1.0 - alpha) * d_scale)
            else:
                out_buf[0] += by * d_scale
        elif is_sky and dither_bank is not None:
            d_scale = np.float32(min(f_fade * 8.0, 1.0))
            db = dither_bank[n % DITHER_PERIOD]
            if has_roll:
                if x_lo > 0:
                    out_buf[:, :, :x_lo] += db[:, :, :x_lo] * d_scale
                if x_hi < W0:
                    out_buf[:, :, x_hi:] += db[:, :, x_hi:] * d_scale
                sky_vis = (1.0 - alpha) * d_scale
                out_buf[:, :, x_lo:x_hi] += db[:, :, x_lo:x_hi] * sky_vis[None, :, :]
            else:
                out_buf += db * d_scale

        frame_bytes = np.clip(np.rint(out_buf), 0.0, 255.0).astype(np.uint8).tobytes()

        # Cache frozen tail frame once at n >= end_f
        if (not a.no_staffroll) and n >= end_f and n >= n_black:
            frozen_tail_bytes = frame_bytes

        try:
            enc.stdin.write(frame_bytes)
        except (BrokenPipeError, OSError):
            fail_encoder(f"encoder died at frame {n}")

        if n % 1000 == 0 and n > 0:
            el = time.time() - t_render
            print(f"  frame {n:5d}/{total_frames}  ({n/max(el,1e-9):.1f} fps, {el:.0f}s)", flush=True)

    try:
        enc.stdin.close()
    except OSError:
        pass
    enc.wait()
    fenc.close()
    if enc.returncode != 0:
        fail_encoder(f"encoder exited with code {enc.returncode}")

    sz = os.path.getsize(out_abs)
    print(f"[OK] Rendered {total_frames} frames in {time.time() - t_render:.1f}s (total {time.time() - t_start:.1f}s)")
    print(f"     wrote {out_abs}  ({sz / (1024*1024):.1f} MiB)")


if __name__ == "__main__":
    main()
