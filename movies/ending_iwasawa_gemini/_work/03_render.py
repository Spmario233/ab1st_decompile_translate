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
    local = os.path.join(FOLDER, "staffroll-translated-4x.png")
    if os.path.exists(local):
        return local
    orig = os.path.join(ORIG_DIR, "staffroll-translated-4x.png")
    if os.path.exists(orig):
        return orig
    return local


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

    # 3. Verify output path is writable before starting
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

    # 4. Launch FFmpeg FFV1 lossless encoder
    enc_log = os.path.join(HERE, "last_render_encode.log")
    fenc = open(enc_log, "wb")
    cmd = [
        FFMPEG, "-v", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "yuv444p", "-s", f"{W0}x{H0}", "-r", str(fps), "-i", "-",
        "-c:v", "ffv1", "-level", "3", "-g", "1", "-slices", "16", "-slicecrc", "1",
        "-pix_fmt", "yuv444p", out_abs,
    ]
    print(f"output   : {out_abs}")
    print(f"encoder  : FFV1 level 3 (-g 1, -slices 16, yuv444p, {fps} fps, {n_total} frames, dither={a.dither})")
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

    total_frames = a.limit if a.limit > 0 else n_total
    frozen_tail_bytes: bytes | None = None
    out_buf = np.empty((3, H0, W0), dtype=np.float32)
    t_render = time.time()

    for n in range(total_frames):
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

        # Pure black frame with no staffroll
        if n >= n_black and not has_roll:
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
            out_buf[:] = bg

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
