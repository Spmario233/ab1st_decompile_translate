#!/usr/bin/env python3
"""
Step 1: Calibrate exact smooth camera trajectory and fade curve from keyframes ONLY.

Why keyframes only?
  ef_sr_iw00.ogv is Theora with GOP=16. Between keyframes, inter-frame motion
  compensation lags behind by 0.4-0.85 px (up to 7.4 px in dark sky) and then
  snaps forward by 1.7-2.3 px on every 16th frame (keyframe), creating strong
  stuttering/jitter in both the original video and any per-frame registration.

  By calibrating strictly on intra-coded keyframes (n = 0, 16, 32, ..., 2144),
  anchored to the lossless game CG `eviw_0903.png` at frame 0, we recover the
  true underlying smooth camera pan and fade curve.
"""
from __future__ import annotations

import os
import time
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ORIG_DIR = r"E:\Projects\ab1st_decompile\video\ending_iwasawa"
RAW_YUV = os.path.join(HERE, "raw_0_73_cfr.yuv")
EVIW_PNG = os.path.join(ORIG_DIR, "eviw_0903.png")

NF, H0, W0 = 2190, 720, 1280
# Safe clean side bands (completely free of scrolling Japanese credits)
BAND_COLS = np.concatenate([np.arange(0, 360), np.arange(920, 1280)])


def rgb_to_yuv_bt601_full(rgb: np.ndarray) -> np.ndarray:
    """Convert (H, W, 3) float RGB -> (3, H, W) full-range BT.601 YUV."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u = 128.0 + (b - y) / 1.772
    v = 128.0 + (r - y) / 1.402
    return np.stack([y, u, v], axis=0)


def resample_y_catmull_rom(img: np.ndarray, coords: np.ndarray) -> np.ndarray:
    """1D vertical Catmull-Rom resampling of img (3, H, W) at float row positions coords."""
    H = img.shape[1]
    i0 = np.floor(coords).astype(np.int64)
    t = (coords - i0).astype(np.float32)[None, :, None]
    t2 = t * t
    t3 = t2 * t
    w0 = -0.5 * t3 + t2 - 0.5 * t
    w1 = 1.5 * t3 - 2.5 * t2 + 1.0
    w2 = -1.5 * t3 + 2.0 * t2 + 0.5 * t
    w3 = 0.5 * t3 - 0.5 * t2
    p0 = img[:, np.clip(i0 - 1, 0, H - 1)]
    p1 = img[:, np.clip(i0,     0, H - 1)]
    p2 = img[:, np.clip(i0 + 1, 0, H - 1)]
    p3 = img[:, np.clip(i0 + 2, 0, H - 1)]
    return w0 * p0 + w1 * p1 + w2 * p2 + w3 * p3


def match_pair_cubic(A: np.ndarray, B: np.ndarray, pred_dy: float,
                     search: float = 3.0, normalize_fade: bool = False):
    """
    Find dy > 0 such that B[:, y + dy] ~= A[:, y] (fixed overlap window).
    A, B have shape (3, H, Wband).
    """
    H = A.shape[1]
    margin = int(np.ceil(pred_dy + search)) + 3
    nrows = H - margin
    if nrows < 80:
        raise ValueError(f"Insufficient overlap nrows={nrows} for pred_dy={pred_dy}")
    y_base = np.arange(2, 2 + nrows, dtype=np.float64)
    A_sl = A[:, 2:2 + nrows].astype(np.float32)

    def eval_d(d: float):
        B_sl = resample_y_catmull_rom(B, y_base + d)
        if normalize_fade:
            # Solve fade scale on Y, U-128, V-128
            a0 = A_sl.copy(); a0[1:] -= 128.0
            b0 = B_sl.copy(); b0[1:] -= 128.0
            den = float(np.sum(b0 * b0))
            if den < 1e-6:
                return 1e18, 0.0
            inv_f = float(np.sum(a0 * b0) / den)
            diff = a0 - b0 * inv_f
            return float(np.mean(diff * diff)), (1.0 / inv_f if inv_f > 1e-6 else 0.0)
        diff = A_sl - B_sl
        return float(np.mean(diff * diff)), 1.0

    # Coarse grid (0.1 px)
    ds = np.arange(pred_dy - search, pred_dy + search + 1e-9, 0.1)
    vals = [eval_d(float(d))[0] for d in ds]
    best = float(ds[int(np.argmin(vals))])

    # Fine grid (0.01 px) + parabolic refinement
    ds2 = np.arange(best - 0.15, best + 0.15 + 1e-9, 0.01)
    vals2 = np.array([eval_d(float(d))[0] for d in ds2])
    i = int(np.argmin(vals2))
    sub = 0.0
    if 0 < i < len(vals2) - 1:
        y0, y1, y2 = vals2[i - 1], vals2[i], vals2[i + 1]
        den = y0 - 2.0 * y1 + y2
        if den > 0:
            sub = float(np.clip(0.5 * (y0 - y2) / den, -1.0, 1.0))
    d_opt = float(ds2[i] + sub * 0.01)
    mse, fade_ratio = eval_d(d_opt)
    return d_opt, float(np.sqrt(mse)), fade_ratio


def main():
    t0 = time.time()
    mm = np.memmap(RAW_YUV, dtype=np.uint8, mode="r", shape=(NF, 3, H0, W0))

    # 1. Load eviw_0903.png and measure exact C-truncation bias + frame 0 shift
    ev_rgb = np.asarray(Image.open(EVIW_PNG).convert("RGB"), dtype=np.float32)
    ev_yuv = rgb_to_yuv_bt601_full(ev_rgb)  # continuous float32 BT.601 full-range
    # Model the original video encoder's C-truncation to align eviw_0903 <-> frame 0
    ev_trunc = np.stack([
        np.floor(ev_yuv[0]),
        np.floor(ev_yuv[1]),
        128.0 + np.trunc(ev_yuv[2] - 128.0),
    ], axis=0).astype(np.float32)

    f0 = mm[0].astype(np.float32)
    # Search exact subpixel shift between eviw_0903 and frame 0: f0[y + s0] == ev_trunc[y]
    y_base = np.arange(4, H0 - 4, dtype=np.float64)
    ev_sl = ev_trunc[:, 4:H0 - 4]
    s_grid = np.linspace(-1.0, 1.0, 201)
    errs = [float(np.mean((resample_y_catmull_rom(f0, y_base + s) - ev_sl) ** 2)) for s in s_grid]
    bi = int(np.argmin(errs))
    s0 = float(s_grid[bi])
    f0_aligned = resample_y_catmull_rom(f0, y_base + s0)
    # Measure exact continuous offset (ev_yuv - f0_aligned) for bias correction of reconstructed upper sky
    bias = np.array([float((ev_yuv[c, 4:H0 - 4] - f0_aligned[c]).mean()) for c in range(3)], dtype=np.float64)
    print(f"[1] eviw_0903 -> frame 0: shift s0={s0:+.4f} px, rms={np.sqrt(errs[bi]):.4f}")
    print(f"    Continuous RGB->YUV bias (eviw - frame0): Y={bias[0]:+.4f}, U={bias[1]:+.4f}, V={bias[2]:+.4f}")

    # 2. Global least-squares keyframe trajectory using multi-baseline pairs (dt = 16, 64, 128, 256)
    # Using ONLY keyframes n = 0, 16, ..., 2128 (134 keyframes)
    kfs = np.arange(0, 2129, 16, dtype=int)
    nk = len(kfs)
    kf_idx_map = {int(n): i for i, n in enumerate(kfs)}

    # Preload band slices of all keyframes (float32)
    kf_bands = np.empty((nk, 3, H0, len(BAND_COLS)), dtype=np.float32)
    for i, n in enumerate(kfs):
        kf_bands[i] = mm[int(n)].astype(np.float32)[:, :, BAND_COLS]

    # Collect pairwise constraints: pos[j] - pos[i] = dy_ij (where pos[i] >= 0 is upward camera travel in px)
    rows_A = []
    rhs_b = []
    weights = []
    # Anchor pos[0] = 0
    r0 = np.zeros(nk, dtype=np.float64); r0[0] = 1.0
    rows_A.append(r0); rhs_b.append(0.0); weights.append(1000.0)

    v_init = 0.81385
    # Baselines: 16 (adjacent kfs), 64, 128, 256 (up to n=2048); and 16, 32, 64 into fade region (2048..2128)
    print("[2] Measuring multi-baseline keyframe shifts...")
    pair_list = []
    for dt in (16, 64, 128, 256):
        step = 16 if dt == 16 else (32 if dt == 64 else 64)
        for nA in range(0, 2048 - dt + 1, step):
            pair_list.append((nA, nA + dt, False))
    # Fade region keyframes: 2048 -> 2064, 2080, 2096, 2112, 2128 and adjacent fade pairs
    for nB in (2064, 2080, 2096, 2112, 2128):
        pair_list.append((2048, nB, True))
        pair_list.append((2032, nB, True))
    for nA in (2048, 2064, 2080, 2096, 2112):
        pair_list.append((nA, nA + 16, True))

    for nA, nB, norm_f in pair_list:
        iA, iB = kf_idx_map[nA], kf_idx_map[nB]
        pred = (nB - nA) * v_init
        dy, rms, _ = match_pair_cubic(kf_bands[iA], kf_bands[iB], pred,
                                      search=2.5 if not norm_f else 3.0,
                                      normalize_fade=norm_f)
        row = np.zeros(nk, dtype=np.float64)
        row[iB] = 1.0
        row[iA] = -1.0
        # Higher weight for clean longer baselines (less drift), lower for noisy fade
        w = 1.0 / max(rms, 0.15)
        if norm_f:
            w *= 0.35
        rows_A.append(row)
        rhs_b.append(dy)
        weights.append(w)

    A_mat = np.asarray(rows_A) * np.asarray(weights)[:, None]
    b_vec = np.asarray(rhs_b) * np.asarray(weights)
    pos_kf, _, _, _ = np.linalg.lstsq(A_mat, b_vec, rcond=None)
    pos_kf -= pos_kf[0]  # exact 0 at n=0

    # Compare linear, quadratic, cubic fits to pos_kf[0..2048] (pre-fade keyframes)
    pre = kfs <= 2048
    for deg in (1, 2, 3):
        p = np.polyfit(kfs[pre], pos_kf[pre], deg)
        res = pos_kf[pre] - np.polyval(p, kfs[pre])
        res_all = pos_kf - np.polyval(p, kfs)
        print(f"    Poly deg={deg}: pre-fade rms={np.sqrt(np.mean(res**2)):.4f} px, "
              f"max={np.abs(res).max():.4f} px | all rms={np.sqrt(np.mean(res_all**2)):.4f} px")
        if deg == 1:
            p1 = p
            print(f"      Linear: speed = {p[0]:.6f} px/frame ({p[0]*30:.4f} px/s), intercept = {p[1]:+.4f} px")

    # Print residuals of linear fit every 128 frames to see if there is ANY real non-linearity
    print("    Keyframe positions vs linear fit (every 128f):")
    res1 = pos_kf - np.polyval(p1, kfs)
    for i in range(0, nk, 8):
        print(f"      n={kfs[i]:4d}: pos={pos_kf[i]:8.3f}, lin={np.polyval(p1, kfs[i]):8.3f}, diff={res1[i]:+.3f}")
    # Also print fade keyframes
    print("    Fade keyframes vs linear fit:")
    for i in range(nk - 6, nk):
        print(f"      n={kfs[i]:4d}: pos={pos_kf[i]:8.3f}, lin={np.polyval(p1, kfs[i]):8.3f}, diff={res1[i]:+.3f}")

    # Direct check of eviw_0903 alignment across keyframes 0..640 against linear model!
    print("[3] Direct check of eviw_0903 vs keyframes 0..640:")
    ev_b = ev_trunc[:, :, BAND_COLS]
    ev_shifts = []
    for n in range(0, 641, 64):
        i = kf_idx_map[n]
        pred = n * p1[0] + s0
        # For n=0, pred ~ 0.0, use smaller overlap margin
        dy, rms, _ = match_pair_cubic(ev_b, kf_bands[i], max(pred, 0.0) if n > 0 else 0.0,
                                      search=1.5)
        ev_shifts.append((n, dy, rms))
        print(f"    eviw -> kf {n:3d}: dy={dy:7.3f}, pred_lin={n*p1[0]+s0:7.3f}, err={dy-(n*p1[0]+s0):+.3f}, rms={rms:.3f}")

    # Choose the purest smooth trajectory:
    # Let's check if linear fit residual is < 0.25 px rms! If yes, the original video pan is literally
    # constant velocity v_exact! Otherwise use a smooth low-degree polynomial (deg 3) anchored cleanly.
    res1_pre_rms = float(np.sqrt(np.mean(res1[pre] ** 2)))
    res1_pre_max = float(np.abs(res1[pre]).max())
    # Fit exact linear through origin or with intercept
    # Wait: anchor frame 0 strictly to eviw_0903 shift s0 (or 0.0 so frame 0 == exact eviw_0903!).
    # Wait: if we start at s0=0.0 at frame 0, then frame 0 is literally 100% pixel-aligned with eviw_0903.png
    # (no resampling blur on frame 0 and no 0.23px bottom border clamp!). And 0.23px shift is 0.28 frames (9 ms)
    # which is completely imperceptible! Let's save BOTH the measured pos_kf and the smooth curve.
    N_END = 2165
    frames = np.arange(N_END + 1, dtype=np.float64)
    if res1_pre_rms < 0.25:
        v_exact = float(p1[0])
        print(f"==> Camera motion is CONSTANT LINEAR VELOCITY: v = {v_exact:.6f} px/frame ({v_exact*30:.4f} px/s)")
        # For registering source frames to the sky master, use pos_src_kf (or linear with s0 offset).
        # For rendering smooth output, pos_render(n) = v_exact * n (starts cleanly at eviw_0903 row 0!).
        pos_smooth_src = np.polyval(p1, frames)  # relative to frame 0
        pos_smooth_render = v_exact * frames     # starts cleanly at 0.0 on eviw_0903
    else:
        p3 = np.polyfit(kfs[pre], pos_kf[pre], 3)
        v_end = float(np.polyval(np.polyder(p3), 2048.0))
        y_2048 = float(np.polyval(p3, 2048.0))
        pos_smooth_src = np.where(frames <= 2048, np.polyval(p3, frames), y_2048 + v_end * (frames - 2048.0))
        pos_smooth_render = pos_smooth_src - pos_smooth_src[0]
        print(f"==> Camera motion fitted with smooth cubic (linear rms={res1_pre_rms:.3f} px)")

    # 4. Measure exact fade curve across n = 2045..2165 (using clean side bands vs frame 2048 shifted)
    print("[4] Measuring exact fade curve (n=2045..2165)...")
    f2048_b = mm[2048].astype(np.float32)[:, :, BAND_COLS]
    f2048_b_c = f2048_b.copy(); f2048_b_c[1:] -= 128.0
    fade_meas = np.ones(N_END + 1, dtype=np.float64)
    for n in range(2045, N_END + 1):
        dy = float(pos_smooth_src[n] - pos_smooth_src[2048])
        # For n < 2048, dy < 0; handle both signs
        if dy >= 0:
            nrows = H0 - int(np.ceil(dy)) - 4
            yb = np.arange(2, 2 + nrows, dtype=np.float64)
            A_sl = f2048_b_c[:, 2:2 + nrows]
            Fn = mm[min(n, NF - 1)].astype(np.float32)[:, :, BAND_COLS]
            B_sl = resample_y_catmull_rom(Fn, yb + dy)
            B_sl[1:] -= 128.0
        else:
            d = -dy
            nrows = H0 - int(np.ceil(d)) - 4
            yb = np.arange(2, 2 + nrows, dtype=np.float64)
            A_sl = resample_y_catmull_rom(f2048_b, yb + d)
            A_sl[1:] -= 128.0
            Fn = mm[min(n, NF - 1)].astype(np.float32)[:, :, BAND_COLS]
            B_sl = Fn[:, 2:2 + nrows].copy()
            B_sl[1:] -= 128.0
        den = float(np.sum(A_sl * A_sl))
        fade_meas[n] = float(np.sum(A_sl * B_sl) / max(den, 1e-9))

    # Fit piecewise-linear fade curve: 1.0 for n <= n_fade_start, linear ramp to 0.0 at n_fade_end
    # Fit straight line to reliable middle of fade (fade in [0.15, 0.85])
    mid = np.nonzero((np.arange(N_END + 1) >= 2055) & (fade_meas >= 0.12) & (fade_meas <= 0.88))[0]
    pf = np.polyfit(mid, fade_meas[mid], 1)
    n_fade_start = (1.0 - pf[1]) / pf[0]
    n_fade_end = (0.0 - pf[1]) / pf[0]
    fade_smooth = np.clip(np.polyval(pf, frames), 0.0, 1.0)
    fade_res = fade_meas[mid] - fade_smooth[mid]
    print(f"    Linear fade fit: start={n_fade_start:.2f} (t={n_fade_start/30:.3f}s), "
          f"end={n_fade_end:.2f} (t={n_fade_end/30:.3f}s), slope={pf[0]:.6f}/frame")
    print(f"    Fade fit residual on [0.12..0.88]: rms={np.sqrt(np.mean(fade_res**2)):.5f}, max={np.abs(fade_res).max():.5f}")
    for n in range(2054, 2166, 6):
        print(f"      n={n:4d}: meas={fade_meas[n]:.4f}, smooth={fade_smooth[n]:.4f}")

    # Save calibration
    out_npz = os.path.join(HERE, "calibration.npz")
    np.savez(
        out_npz,
        kfs=kfs,
        pos_kf=pos_kf,
        pos_smooth_src=pos_smooth_src,
        pos_smooth_render=pos_smooth_render,
        s0_eviw=np.array(s0, dtype=np.float64),
        bias_yuv=bias,
        fade_meas=fade_meas,
        fade_smooth=fade_smooth,
        n_fade_start=np.array(n_fade_start, dtype=np.float64),
        n_fade_end=np.array(n_fade_end, dtype=np.float64),
        linear_slope=np.array(p1[0], dtype=np.float64),
    )
    print(f"Saved {out_npz} in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
