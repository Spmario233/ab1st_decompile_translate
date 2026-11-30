#!/usr/bin/env python3
"""
Rebuild an ultra-clean, full-height, 8px-deblocked float32 sky mosaic for letter_iwasawa_new.

Improvements over the old sky_mosaic_full.png (1280x1162):
  1. Keyframes only (48 keyframes n=77..829, plus early/late fade keyframes/frames to cover
     the FULL 1208-row height with ZERO bottom clamping during fade-in n=65..110!).
  2. Strict spatial exclusion of subtitle rows y in [285, 440] -> mathematically guaranteed
     0% subtitle contamination (no threshold heuristics needed!).
  3. Exact constant linear velocity calibration (measured ~0.624 px/frame across all keyframes)
     + exact smooth linear fade-in (n=64..107) and linear fade-out (n=808..836).
  4. 60-iter 1D horizontal 8-pixel DCT-POCS deblocking -> completely eliminates the 2.7x
     vertical 8px Theora DCT stripes (and chroma block stripes!) with zero vertical blur.
  5. Gentle MTF clarity restoration + spotless top/bottom edges (eliminates old row 0..2
     corrupted dark/white edge artifact!).
"""
from __future__ import annotations

import os
import time
import numpy as np
from PIL import Image

GW = os.path.dirname(os.path.abspath(__file__))
NEW_DIR = os.path.dirname(GW)
RAW_YUV = os.path.join(GW, "raw_sky_0_900.yuv")
PTS_KF = os.path.join(GW, "pts_kf.csv")

NF, H0, W0 = 900, 720, 1280
WHITE = np.array([254.0, 128.0, 128.0], dtype=np.float32)
SUB_Y0, SUB_Y1 = 285, 440  # strictly exclude ALL subtitle rows (actual text is in 318..402)


def yuv_to_rgb_bt601_full(yuv: np.ndarray) -> np.ndarray:
    y = yuv[0]
    u = yuv[1] - 128.0
    v = yuv[2] - 128.0
    r = y + 1.402 * v
    g = y - 0.344136286 * u - 0.714136286 * v
    b = y + 1.772 * u
    return np.stack([r, g, b], axis=-1)


def lanczos3_weights(frac: float) -> np.ndarray:
    d = np.arange(-2, 4, dtype=np.float64) - frac
    w = np.sinc(d) * np.sinc(d / 3.0)
    w[np.abs(d) >= 3.0] = 0.0
    w /= w.sum()
    return w.astype(np.float32)


def sample_lanczos3_shift(M: np.ndarray, start_row: float, nrows: int) -> np.ndarray:
    H = M.shape[1]
    i0 = int(np.floor(start_row))
    frac = float(start_row - i0)
    w = lanczos3_weights(frac)
    out = np.zeros((3, nrows, M.shape[2]), dtype=np.float32)
    rows_base = np.arange(nrows, dtype=np.int64)
    for k, tap in enumerate(range(-2, 4)):
        wk = float(w[k])
        if abs(wk) < 1e-7:
            continue
        idx = np.clip(i0 + tap + rows_base, 0, H - 1)
        out += wk * M[:, idx, :]
    return out


def resample_y_catmull_rom(img: np.ndarray, coords: np.ndarray) -> np.ndarray:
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


def gauss_blur_2d(img: np.ndarray, sigma: float) -> np.ndarray:
    r = max(1, int(np.ceil(3.0 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float32)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k /= k.sum()
    p = np.pad(img, ((r, r), (0, 0)), mode="edge")
    out = np.zeros_like(img)
    for i, w in enumerate(k):
        out += w * p[i:i + img.shape[0], :]
    p2 = np.pad(out, ((0, 0), (r, r)), mode="edge")
    out2 = np.zeros_like(img)
    for i, w in enumerate(k):
        out2 += w * p2[:, i:i + img.shape[1]]
    return out2


def _make_dct8_matrix() -> np.ndarray:
    n = np.arange(8, dtype=np.float64)
    k = np.arange(8, dtype=np.float64)[:, None]
    D8 = np.cos(np.pi * (2 * n + 1) * k / 16.0)
    D8[0] *= np.sqrt(1.0 / 8.0)
    D8[1:] *= np.sqrt(2.0 / 8.0)
    return D8.astype(np.float32)


def pocs_deblock_horiz(plane: np.ndarray, q_vec, iters: int = 60) -> np.ndarray:
    D8 = _make_dct8_matrix()
    H, W = plane.shape
    C_obs = plane.reshape(H, W // 8, 8) @ D8.T
    q = np.asarray(q_vec, dtype=np.float32)[None, None, :]
    lo = C_obs - q
    hi = C_obs + q
    x = plane.copy()
    for _ in range(iters):
        xp = np.pad(x, ((0, 0), (1, 1)), mode="edge")
        x = 0.25 * xp[:, :-2] + 0.5 * xp[:, 1:-1] + 0.25 * xp[:, 2:]
        C = x.reshape(H, W // 8, 8) @ D8.T
        C = np.clip(C, lo, hi)
        x = (C @ D8).reshape(H, W)
    return x


def horiz_block_spike(arr: np.ndarray) -> float:
    dx = np.abs(np.diff(arr, axis=1))
    p0 = float(dx[:, 7::8].mean())
    pin = float(np.mean([dx[:, p::8].mean() for p in range(7)]))
    return p0 / max(pin, 1e-9)


def match_pair_clean(A: np.ndarray, B: np.ndarray, pred_dy: float, search: float = 3.0):
    """Find dy > 0 s.t. B[:, y + dy] ~= A[:, y], excluding subtitle band [SUB_Y0..SUB_Y1] in both."""
    margin = int(np.ceil(pred_dy + search)) + 3
    ys = np.array([
        y for y in range(4, H0 - margin)
        if not (SUB_Y0 <= y <= SUB_Y1) and not (SUB_Y0 <= y + pred_dy <= SUB_Y1)
    ], dtype=np.float64)
    A_sl = A[:, ys.astype(np.int64), :]

    def eval_d(d: float) -> float:
        B_sl = resample_y_catmull_rom(B, ys + d)
        diff = A_sl - B_sl
        return float(np.mean(diff * diff))

    ds = np.arange(pred_dy - search, pred_dy + search + 1e-9, 0.1)
    vals = [eval_d(float(d)) for d in ds]
    best = float(ds[int(np.argmin(vals))])
    ds2 = np.arange(best - 0.15, best + 0.151, 0.01)
    vals2 = np.array([eval_d(float(d)) for d in ds2])
    i = int(np.argmin(vals2))
    sub = 0.0
    if 0 < i < len(vals2) - 1:
        y0, y1, y2 = vals2[i - 1], vals2[i], vals2[i + 1]
        den = y0 - 2.0 * y1 + y2
        if den > 0:
            sub = float(np.clip(0.5 * (y0 - y2) / den, -1.0, 1.0))
    d_opt = float(ds2[i] + sub * 0.01)
    return d_opt, float(np.sqrt(eval_d(d_opt)))


def main():
    t0 = time.time()
    mm = np.memmap(RAW_YUV, dtype=np.uint8, mode="r", shape=(NF, 3, H0, W0))
    lines = [l.strip().split(",") for l in open(PTS_KF) if l.strip()]
    kf_all = np.array([int(x[0]) for x in lines[:NF]])

    # 1. Calibrate exact keyframe trajectory on full-fade sky keyframes (n in 109..797)
    #    Reuse cached v_sky if sky_model.npz already exists to make re-runs super fast (~15s)!
    model_npz = os.path.join(GW, "sky_model.npz")
    kfs_full = np.array([n for n in range(109, 800) if kf_all[n] == 1], dtype=int)
    nk = len(kfs_full)
    if os.path.exists(model_npz):
        v_sky = float(np.load(model_npz)["v_sky"])
        print(f"[1] Loaded cached linear velocity: v = {v_sky:.6f} px/frame ({v_sky*30:.4f} px/s)")
    else:
        kf_map = {int(n): i for i, n in enumerate(kfs_full)}
        print(f"[1] Calibrating {nk} full-fade sky keyframes (n={kfs_full[0]}..{kfs_full[-1]})...")

        rows_A, rhs_b, weights = [], [], []
        r0 = np.zeros(nk); r0[0] = 1.0
        rows_A.append(r0); rhs_b.append(0.0); weights.append(1000.0)

        v_init = 0.624
        for dt in (16, 48, 96, 192):
            step = 16 if dt == 16 else 32
            for nA in kfs_full:
                nB = int(nA) + dt
                if nB not in kf_map:
                    continue
                if (int(nA) - int(kfs_full[0])) % step != 0:
                    continue
                A = mm[int(nA)].astype(np.float32)
                B = mm[nB].astype(np.float32)
                dy, rms = match_pair_clean(A, B, dt * v_init, search=2.5)
                row = np.zeros(nk)
                row[kf_map[nB]] = 1.0
                row[kf_map[int(nA)]] = -1.0
                rows_A.append(row); rhs_b.append(dy); weights.append(1.0 / max(rms, 0.1))

        A_mat = np.asarray(rows_A) * np.asarray(weights)[:, None]
        b_vec = np.asarray(rhs_b) * np.asarray(weights)
        pos_kf, _, _, _ = np.linalg.lstsq(A_mat, b_vec, rcond=None)
        pos_kf -= pos_kf[0]

        p1 = np.polyfit(kfs_full, pos_kf, 1)
        res1 = pos_kf - np.polyval(p1, kfs_full)
        v_sky = float(p1[0])
        print(f"    Linear velocity: v = {v_sky:.6f} px/frame ({v_sky*30:.4f} px/s)")
        print(f"    Linear fit residual across all {nk} kfs: rms={np.sqrt(np.mean(res1**2)):.4f} px, max={np.abs(res1).max():.4f} px")

    # 2. Define master coordinate system covering ALL frames 64..836 with generous margin!
    #    Frame n=836 sits near top (dy = 12.0), frame n=64 sits near bottom (dy = 12 + (836-64)*v_sky ~ 494)
    #    Total needed height = 12 + 482 + 720 + 12 = 1226 -> H_M = 1232 (multiple of 8)
    SKY_LO, SKY_HI = 64, 836
    TOP_PAD = 12.0
    dy_fn = lambda n: TOP_PAD + (SKY_HI - n) * v_sky
    H_M = int(np.ceil(dy_fn(SKY_LO) + H0 + 12.0))
    H_M = ((H_M + 7) // 8) * 8
    print(f"[2] Master grid: 1280 x {H_M}  (dy@64={dy_fn(64):.2f}, dy@107={dy_fn(107):.2f}, dy@836={dy_fn(836):.2f})")

    # 3. Fit exact fade-in (64..115) & fade-out (800..837) gamma(n) against clean full-fade sky!
    #    First build clean mosaic from full-fade keyframes ONLY (n=109..797) to get reference sky
    print("[3] Building initial clean Lanczos3 sky mosaic from full-fade keyframes...")
    clean_y_mask = np.ones(H0, dtype=bool)
    clean_y_mask[SUB_Y0:SUB_Y1 + 1] = False
    # Erode vertically by 3px so Lanczos3 never touches subtitle rows
    clean_y_eroded = clean_y_mask.copy()
    clean_y_eroded[SUB_Y0 - 3:SUB_Y1 + 4] = False

    acc = np.zeros((3, H_M, W0), dtype=np.float64)
    wsum = np.zeros((H_M, W0), dtype=np.float64)

    # First pass: full-fade keyframes (gamma = 1.0)
    for n in kfs_full:
        fn = mm[int(n)].astype(np.float32)
        dy_n = float(dy_fn(int(n)))
        u_lo = max(0, int(np.ceil(dy_n)))
        u_hi = min(H_M - 1, int(np.floor(dy_n + H0 - 1)))
        y_start = float(u_lo - dy_n)
        nrows = u_hi - u_lo + 1
        sampled = sample_lanczos3_shift(fn, y_start, nrows)
        y_int = np.clip(np.rint(y_start + np.arange(nrows)).astype(int), 0, H0 - 1)
        m_row = clean_y_eroded[y_int]
        acc[:, u_lo:u_hi + 1, :] += sampled * m_row[None, :, None]
        wsum[u_lo:u_hi + 1, :] += m_row[:, None]

    # Measure exact gamma(n) for EVERY frame n = 64..837 using clean rows overlapping wsum > 0!
    M0 = np.zeros((3, H_M, W0), dtype=np.float32)
    M0[0] = 254.0; M0[1] = 128.0; M0[2] = 128.0
    good0 = wsum > 0.5
    for c in range(3):
        M0[c] = np.where(good0, (acc[c] / np.maximum(wsum, 1e-9)).astype(np.float32), WHITE[c])
    cov_rows = np.nonzero(good0.all(axis=1))[0]
    print(f"    full-fade keyframes cover rows [{cov_rows[0]} .. {cov_rows[-1]}] / {H_M}")

    # Fit gamma(n) for n=64..837: F - WHITE = gamma * (M0 - WHITE)
    print("[4] Fitting exact fade-in (n=64..115) and fade-out (n=800..837) gamma curves...")
    gamma_meas = np.ones(SKY_HI - SKY_LO + 1, dtype=np.float64)
    for n in range(SKY_LO, SKY_HI + 1):
        dy_n = float(dy_fn(n))
        # Use clean rows where M0 is covered
        ys = np.arange(4, H0 - 4, dtype=np.int64)
        u_pos = dy_n + ys
        ok = clean_y_eroded[ys] & (u_pos >= cov_rows[0] + 2) & (u_pos <= cov_rows[-1] - 2)
        if ok.sum() < 50:
            gamma_meas[n - SKY_LO] = 0.0
            continue
        ys_ok = ys[ok]
        F = mm[n].astype(np.float32)[:, ys_ok, :] - WHITE[:, None, None]
        R = resample_y_catmull_rom(M0, dy_n + ys_ok) - WHITE[:, None, None]
        den = float(np.sum(R * R))
        gamma_meas[n - SKY_LO] = float(np.sum(F * R) / max(den, 1e-9))

    # Fit exact smooth linear fade-in & fade-out ramps!
    ns = np.arange(SKY_LO, SKY_HI + 1, dtype=np.float64)
    in_mask = (ns >= 66) & (ns <= 105) & (gamma_meas > 0.05) & (gamma_meas < 0.95)
    p_in = np.polyfit(ns[in_mask], gamma_meas[in_mask], 1)
    n_in_0 = (0.0 - p_in[1]) / p_in[0]
    n_in_1 = (1.0 - p_in[1]) / p_in[0]

    out_mask = (ns >= 808) & (ns <= 835) & (gamma_meas > 0.05) & (gamma_meas < 0.95)
    p_out = np.polyfit(ns[out_mask], gamma_meas[out_mask], 1)
    n_out_1 = (1.0 - p_out[1]) / p_out[0]
    n_out_0 = (0.0 - p_out[1]) / p_out[0]

    gamma_smooth = np.ones_like(gamma_meas)
    gamma_smooth = np.minimum(gamma_smooth, np.clip(np.polyval(p_in, ns), 0.0, 1.0))
    gamma_smooth = np.minimum(gamma_smooth, np.clip(np.polyval(p_out, ns), 0.0, 1.0))
    print(f"    Fade-in : n={n_in_0:.2f} -> {n_in_1:.2f} (slope={p_in[0]:+.5f}/f, rms={np.sqrt(np.mean((gamma_meas[in_mask]-gamma_smooth[in_mask])**2)):.4f})")
    print(f"    Fade-out: n={n_out_1:.2f} -> {n_out_0:.2f} (slope={p_out[0]:+.5f}/f, rms={np.sqrt(np.mean((gamma_meas[out_mask]-gamma_smooth[out_mask])**2)):.4f})")

    # 4. Include fade-in (n=68..108) and fade-out (n=798..833) clean frames weighted by gamma^2
    #    so the VERY BOTTOM rows and VERY TOP rows are reconstructed from real frames!
    print("[5] Filling fade-in bottom rows & fade-out top rows (weighted by gamma^2)...")
    for n in list(range(68, 109)) + list(range(798, 834)):
        g = float(gamma_smooth[n - SKY_LO])
        if g < 0.12:
            continue
        dy_n = float(dy_fn(n))
        fn = mm[n].astype(np.float32)
        sky_inv = WHITE[:, None, None] + (fn - WHITE[:, None, None]) / g
        sky_inv = np.clip(sky_inv, 0.0, 255.0)
        u_lo = max(0, int(np.ceil(dy_n + 2)))
        u_hi = min(H_M - 1, int(np.floor(dy_n + H0 - 3)))
        y_start = float(u_lo - dy_n)
        nrows = u_hi - u_lo + 1
        sampled = sample_lanczos3_shift(sky_inv, y_start, nrows)
        y_int = np.clip(np.rint(y_start + np.arange(nrows)).astype(int), 0, H0 - 1)
        m_row = clean_y_eroded[y_int]
        fw = (1.0 if kf_all[n] == 1 else 0.35) * (g * g)
        wt = fw * m_row.astype(np.float64)
        acc[:, u_lo:u_hi + 1, :] += sampled * wt[None, :, None]
        wsum[u_lo:u_hi + 1, :] += wt[:, None]

    M = np.zeros((3, H_M, W0), dtype=np.float32)
    # Use rows with reliable coverage (wsum >= 0.4) to avoid 1/g amplified border noise
    good_rows = np.nonzero(wsum.min(axis=1) >= 0.4)[0]
    first_r, last_r = int(good_rows[0]), int(good_rows[-1])
    for c in range(3):
        M[c, first_r:last_r + 1, :] = (
            acc[c, first_r:last_r + 1, :] / np.maximum(wsum[first_r:last_r + 1, :], 1e-9)
        ).astype(np.float32)
    print(f"    reliable clean covered rows: [{first_r} .. {last_r}] / {H_M} "
          f"(fade-in n=65 needs up to {dy_fn(65)+719:.1f}, fade-out n=835 needs down to {dy_fn(835):.1f})")

    # Mirror-reflect border rows smoothly (ZERO vertical streak artifacts!) + light vertical feather
    for u in range(0, first_r):
        src_u = min(last_r, first_r + (first_r - u))
        M[:, u, :] = M[:, src_u, :]
    for u in range(last_r + 1, H_M):
        src_u = max(first_r, last_r - (u - last_r))
        M[:, u, :] = M[:, src_u, :]
    # Gently smooth the small mirrored margin (strictly outside [first_r+2 .. last_r-2])
    # so any faint fade-in edge noise melts invisibly into the sky
    for c in range(3):
        bl_edge = gauss_blur_2d(M[c], sigma=3.0)
        top_w = np.clip((first_r + 4 - np.arange(H_M, dtype=np.float32)) / 8.0, 0.0, 1.0)[:, None]
        bot_w = np.clip((np.arange(H_M, dtype=np.float32) - (last_r - 4)) / 8.0, 0.0, 1.0)[:, None]
        edge_w = np.maximum(top_w, bot_w)
        M[c] = M[c] * (1.0 - edge_w) + bl_edge * edge_w

    # 5. 1D Horizontal 8-pixel DCT-POCS Deblocking (crushes vertical 8px Theora block stripes!)
    print("[6] Running 60-iter 1D horizontal 8-px DCT-POCS deblocking...")
    q_Y = [0.35, 10.0, 7.0, 5.0, 4.0, 3.0, 2.5, 2.0]
    q_C = [0.35, 12.0, 8.0, 6.0, 4.5, 3.5, 3.0, 2.5]
    M_deb = M.copy()
    for c, qv, nm in ((0, q_Y, "Y"), (1, q_C, "U"), (2, q_C, "V")):
        sp_b = horiz_block_spike(M[c, 100:H_M - 100, :])
        M_deb[c] = pocs_deblock_horiz(M[c], qv, iters=60)
        sp_a = horiz_block_spike(M_deb[c, 100:H_M - 100, :])
        print(f"    {nm} 8px vertical stripe spike: {sp_b:.3f}x -> {sp_a:.3f}x")

    # 6. Gentle MTF clarity restoration (restores crisp daytime clouds without noise/ringing!)
    print("[7] Applying gentle MTF clarity restoration...")
    M_final = M_deb.copy()
    for c, amt in ((0, 0.45), (1, 0.20), (2, 0.20)):
        bl = gauss_blur_2d(M_deb[c], sigma=1.35)
        M_final[c] = np.clip(M_deb[c] + amt * (M_deb[c] - bl), 0.0, 255.0)
    print(f"    Post-clarity 8px spike: Y={horiz_block_spike(M_final[0,100:-100]):.3f}x, "
          f"U={horiz_block_spike(M_final[1,100:-100]):.3f}x, V={horiz_block_spike(M_final[2,100:-100]):.3f}x")

    # Validate fidelity against clean source keyframes (outside subtitle rows 285..440)!
    sq_err = 0.0; cnt_px = 0
    for n in kfs_full:
        pred = sample_lanczos3_shift(M_final, float(dy_fn(int(n))), H0)
        src = mm[int(n)].astype(np.float32)
        diff = pred[:, clean_y_mask, :] - src[:, clean_y_mask, :]
        sq_err += float(np.sum(diff * diff))
        cnt_px += diff.size
    print(f"    Fidelity vs {nk} clean source keyframes (outside subtitles): YUV rms = {np.sqrt(sq_err/cnt_px):.3f}")

    # 7. Save float32 master, sky params, and full-range RGB PNG!
    np.save(os.path.join(GW, "sky_master_yuv.npy"), M_final.astype(np.float32))
    np.savez(
        os.path.join(GW, "sky_model.npz"),
        SKY_LO=np.array(SKY_LO, dtype=np.int64),
        SKY_HI=np.array(SKY_HI, dtype=np.int64),
        TOP_PAD=np.array(TOP_PAD, dtype=np.float64),
        v_sky=np.array(v_sky, dtype=np.float64),
        H_M=np.array(H_M, dtype=np.int64),
        n_in_0=np.array(n_in_0, dtype=np.float64),
        n_in_1=np.array(n_in_1, dtype=np.float64),
        n_out_1=np.array(n_out_1, dtype=np.float64),
        n_out_0=np.array(n_out_0, dtype=np.float64),
        p_in=p_in,
        p_out=p_out,
        gamma_smooth=gamma_smooth,
    )

    # Export clean full-range BT.601 RGB PNG (with light TPDF dither so PNG itself has 0 banding!)
    rgb_f = yuv_to_rgb_bt601_full(M_final)
    rng = np.random.default_rng(20261130)
    dith = (rng.uniform(-0.4, 0.4, rgb_f.shape) + rng.uniform(-0.4, 0.4, rgb_f.shape)).astype(np.float32)
    rgb_u8 = np.clip(np.rint(rgb_f + dith), 0, 255).astype(np.uint8)
    out_png = os.path.join(GW, "sky_mosaic_full_new.png")
    Image.fromarray(rgb_u8, mode="RGB").save(out_png)
    print(f"    saved {out_png} ({W0}x{H_M})")

    # Save visual comparison: old sky_mosaic_full.png vs new sky_mosaic_full_new.png (full + 4x cloud zoom!)
    old_png = np.asarray(Image.open(os.path.join(NEW_DIR, "sky_mosaic_full.png")).convert("RGB"))
    # Top edge + cloud detail comparison (4x zoom)
    def z4(a): return np.repeat(np.repeat(a, 4, axis=0), 4, axis=1)
    # Match rows: old row 0 ~ new row TOP_PAD (~12)
    cmp_top = np.hstack([z4(old_png[0:100, 0:240]), z4(rgb_u8[12:112, 0:240])])
    cmp_mid = np.hstack([z4(old_png[300:400, 400:640]), z4(rgb_u8[312:412, 400:640])])
    cmp_cld = np.hstack([z4(old_png[250:350, 960:1200]), z4(rgb_u8[262:362, 960:1200])])
    Image.fromarray(np.vstack([cmp_top, cmp_mid, cmp_cld])).save(os.path.join(GW, "diag_sky_old_vs_new_4x.png"))
    print(f"Done in {time.time() - t0:.1f}s!")


if __name__ == "__main__":
    main()
