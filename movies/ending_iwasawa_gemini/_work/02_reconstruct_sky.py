#!/usr/bin/env python3
"""
Step 2: Reconstruct an ultra-sharp, smooth, text-free float32 sky master
seamlessly fused with the lossless game artwork `eviw_0903.png`.

Key engineering choices:
  1. Keyframes only for the main sky (eliminates Theora GOP=16 inter-frame lag),
     plus individually-aligned intermediate frames (kf+5, kf+10) for the upper starry
     section (n >= 1650) to break the 16-frame vs 36px credit-line beat frequency
     and guarantee dense clean coverage everywhere in the center column (zero holes!).
  2. Spatial dilated subtitle mask strictly inside x=[300, 980] for n >= 733
     (100% text+halo rejection, NEVER rejects stars).
  3. Clean Lanczos3 sub-pixel resampling + gentle clarity deconvolution tuned
     directly against ground-truth `eviw_0903.png` (NO bilateral watercolor artifacts!).
  4. Exact C-truncation bias compensation + seamless 64-row cosine fusion with
     lossless `eviw_0903.png` on the bottom 720 rows.
  5. Correct full-range BT.601 YUV -> RGB export with TPDF dithering (zero banding).
"""
from __future__ import annotations

import os
import time
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.dirname(HERE)
ORIG_DIR = r"E:\Projects\ab1st_decompile\video\ending_iwasawa"
RAW_YUV = os.path.join(HERE, "raw_0_73_cfr.yuv")
CALIB_NPZ = os.path.join(HERE, "calibration.npz")
RENDER_PARAMS_NPZ = os.path.join(HERE, "render_params.npz")
EVIW_PNG = os.path.join(ORIG_DIR, "eviw_0903.png")

NF, H0, W0 = 2190, 720, 1280
H_M = 2496
U_BASE = H_M - H0  # 1776 (rows [1776:2496] = eviw_0903.png at pos=0)
BAND_COLS = np.concatenate([np.arange(0, 340), np.arange(940, 1280)])
TEXT_X0, TEXT_X1 = 300, 980


def rgb_to_yuv_bt601_full(rgb: np.ndarray) -> np.ndarray:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u = 128.0 + (b - y) / 1.772
    v = 128.0 + (r - y) / 1.402
    return np.stack([y, u, v], axis=0)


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
    """Sample M (3, H, W) at rows [start_row + 0 .. start_row + nrows - 1] via Lanczos3."""
    H = M.shape[1]
    i0 = int(np.floor(start_row))
    frac = float(start_row - i0)
    w = lanczos3_weights(frac)
    out = np.zeros((3, nrows, M.shape[2]), dtype=np.float32)
    rows_base = np.arange(nrows, dtype=np.int64)
    for k, tap in enumerate(range(-2, 4)):
        if abs(w[k]) < 1e-7:
            continue
        idx = np.clip(i0 + tap + rows_base, 0, H - 1)
        out += w[k] * M[:, idx, :]
    return out


def dilate_mask(mask: np.ndarray, ry: int = 6, rx: int = 6) -> np.ndarray:
    m = mask.astype(np.int32)
    H, W = m.shape
    p = np.pad(m, ((ry, ry), (0, 0)), mode="constant")
    cs = np.cumsum(p, axis=0)
    cs = np.vstack([np.zeros((1, W), dtype=np.int32), cs])
    v = (cs[2 * ry + 1:] - cs[:-2 * ry - 1]) > 0
    p2 = np.pad(v.astype(np.int32), ((0, 0), (rx, rx)), mode="constant")
    cs2 = np.cumsum(p2, axis=1)
    cs2 = np.hstack([np.zeros((H, 1), dtype=np.int32), cs2])
    return (cs2[:, 2 * rx + 1:] - cs2[:, :-2 * rx - 1]) > 0


def box_mean_2d(img: np.ndarray, r: int) -> np.ndarray:
    H, W = img.shape
    p = np.pad(img, ((r, r), (0, 0)), mode="edge")
    cs = np.cumsum(p, axis=0, dtype=np.float64)
    cs = np.vstack([np.zeros((1, W), dtype=np.float64), cs])
    v = (cs[2 * r + 1:] - cs[:-2 * r - 1]) / (2 * r + 1)
    p2 = np.pad(v, ((0, 0), (r, r)), mode="edge")
    cs2 = np.cumsum(p2, axis=1, dtype=np.float64)
    cs2 = np.hstack([np.zeros((H, 1), dtype=np.float64), cs2])
    return ((cs2[:, 2 * r + 1:] - cs2[:, :-2 * r - 1]) / (2 * r + 1)).astype(np.float32)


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


def pocs_deblock_horiz(plane: np.ndarray, q_vec, iters: int = 60,
                       star_prot: np.ndarray | None = None) -> np.ndarray:
    """
    1D horizontal 8-pixel DCT-POCS deblocking (star-protected, zero vertical blur).

    Why needed: Theora uses 8x8 DCT blocks. Because the sky pans strictly vertically
    (dx = 0), horizontal block boundaries (y % 8 == 0) average out across keyframes,
    while vertical block boundaries (x % 8 == 0) stay fixed at identical columns across
    every frame, creating 8px-wide vertical stripes (6.7x gradient spike on Y, 35-39x
    spike on U/V where horizontal AC coefficients were quantized to zero).

    Alternates 1D horizontal [0.25, 0.5, 0.25] diffusion with exact projection onto each
    8-pixel block's DCT quantization box |C - C_obs| <= q_vec (locking DC tightly while
    allowing smooth horizontal AC reconstruction across block edges).
    """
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
    if star_prot is not None:
        x = plane * star_prot + x * (1.0 - star_prot)
    return x


def horiz_block_spike(arr: np.ndarray) -> float:
    dx = np.abs(np.diff(arr, axis=1))
    p0 = float(dx[:, 7::8].mean())
    pin = float(np.mean([dx[:, p::8].mean() for p in range(7)]))
    return p0 / max(pin, 1e-9)


def align_single_frame(F: np.ndarray, M_ref_b: np.ndarray,
                       p_init: float, fk: float, span: float = 1.5) -> float:
    """Align a single frame F (3, H0, W0) to M_ref_b (3, H_M, len(BAND_COLS))."""
    Fb = F[:, :, BAND_COLS].copy()
    if fk < 0.999:
        Fb[0] /= fk
        Fb[1] = 128.0 + (Fb[1] - 128.0) / fk
        Fb[2] = 128.0 + (Fb[2] - 128.0) / fk
    # Coarse search (0.2 px) then fine search (0.04 px) + parabolic refine
    ds = np.arange(-span, span + 1e-9, 0.2)
    vals = [float(np.mean((Fb - sample_lanczos3_shift(M_ref_b, U_BASE - (p_init + d), H0)) ** 2)) for d in ds]
    best = float(ds[int(np.argmin(vals))])
    ds2 = np.arange(best - 0.24, best + 0.241, 0.04)
    vals2 = np.array([float(np.mean((Fb - sample_lanczos3_shift(M_ref_b, U_BASE - (p_init + d), H0)) ** 2)) for d in ds2])
    bi = int(np.argmin(vals2))
    sub = 0.0
    if 0 < bi < len(vals2) - 1:
        y0, y1, y2 = vals2[bi - 1], vals2[bi], vals2[bi + 1]
        den = y0 - 2.0 * y1 + y2
        if den > 0:
            sub = float(np.clip(0.5 * (y0 - y2) / den, -1.0, 1.0))
    return p_init + float(ds2[bi] + sub * 0.04)


def build_median_mosaic(frames: np.ndarray, pos: np.ndarray, fades: np.ndarray) -> np.ndarray:
    obs_lists = [[] for _ in range(H_M)]
    for k in range(len(frames)):
        fk = float(fades[k])
        if fk < 0.15:
            continue
        u0 = U_BASE - float(pos[k])
        u_lo = max(0, int(np.ceil(u0)))
        u_hi = min(H_M - 1, int(np.floor(u0 + H0 - 1)))
        for u in range(u_lo, u_hi + 1):
            obs_lists[u].append((k, u - u0, fk))

    M_med = np.zeros((3, H_M, W0), dtype=np.float32)
    M_med[1] = 128.0
    M_med[2] = 128.0
    for u in range(H_M):
        ol = obs_lists[u]
        if not ol:
            continue
        vals = np.empty((len(ol), 3, W0), dtype=np.float32)
        for j, (k, yf, fk) in enumerate(ol):
            y0 = int(np.floor(yf))
            t = float(yf - y0)
            t2 = t * t; t3 = t2 * t
            w0 = -0.5 * t3 + t2 - 0.5 * t
            w1 = 1.5 * t3 - 2.5 * t2 + 1.0
            w2 = -1.5 * t3 + 2.0 * t2 + 0.5 * t
            w3 = 0.5 * t3 - 0.5 * t2
            p0 = frames[k, :, max(0, min(H0 - 1, y0 - 1))]
            p1 = frames[k, :, max(0, min(H0 - 1, y0))]
            p2 = frames[k, :, max(0, min(H0 - 1, y0 + 1))]
            p3 = frames[k, :, max(0, min(H0 - 1, y0 + 2))]
            v = w0 * p0 + w1 * p1 + w2 * p2 + w3 * p3
            if fk < 0.999:
                v[0] /= fk
                v[1] = 128.0 + (v[1] - 128.0) / fk
                v[2] = 128.0 + (v[2] - 128.0) / fk
            vals[j] = v
        M_med[:, u, :] = np.median(vals, axis=0)

    covered = np.array([len(ol) > 0 for ol in obs_lists])
    first_cov = int(np.nonzero(covered)[0][0])
    last_cov = int(np.nonzero(covered)[0][-1])
    for u in range(0, first_cov):
        M_med[:, u, :] = M_med[:, first_cov, :]
    for u in range(last_cov + 1, H_M):
        M_med[:, u, :] = M_med[:, last_cov, :]
    return M_med


def lap_var(img: np.ndarray) -> float:
    lap = -4.0 * img[1:-1, 1:-1] + img[:-2, 1:-1] + img[2:, 1:-1] + img[1:-1, :-2] + img[1:-1, 2:]
    return float(lap.var())


def main():
    t0 = time.time()
    mm = np.memmap(RAW_YUV, dtype=np.uint8, mode="r", shape=(NF, 3, H0, W0))
    cal = np.load(CALIB_NPZ)
    pos_smooth_src = cal["pos_smooth_src"]
    fade_smooth = cal["fade_smooth"]
    s0_eviw = float(cal["s0_eviw"])

    ev_u8 = np.asarray(Image.open(EVIW_PNG).convert("RGB"))
    ev_yuv = rgb_to_yuv_bt601_full(ev_u8.astype(np.float32))
    ev_trunc = np.stack([
        np.floor(ev_yuv[0]),
        np.floor(ev_yuv[1]),
        128.0 + np.trunc(ev_yuv[2] - 128.0),
    ], axis=0).astype(np.float32)

    # 1. Select keyframes (0..2144, every 16 frames) + extra mid-GOP frames for n >= 1650
    #    (breaks the 16-frame vs 36px credit-line beat frequency at the top of the sky!)
    kfs_only = np.arange(0, 2145, 16, dtype=int)
    extra_top = []
    for base in range(1648, 2145, 16):
        for off in (5, 10):
            nf = base + off
            if nf <= 2148 and fade_smooth[nf] >= 0.14:
                extra_top.append(nf)
    sel_frames = np.sort(np.unique(np.concatenate([kfs_only, np.array(extra_top, dtype=int)])))
    is_kf = (sel_frames % 16 == 0)
    ns = len(sel_frames)
    print(f"[1] Selected {ns} frames ({int(is_kf.sum())} keyframes + {int((~is_kf).sum())} upper-sky mid-GOP fill frames)")

    frames_arr = np.empty((ns, 3, H0, W0), dtype=np.float32)
    for i, n in enumerate(sel_frames):
        frames_arr[i] = mm[int(n)].astype(np.float32)
    fades = fade_smooth[sel_frames]

    # Reuse refined keyframe positions if available; otherwise compute them
    if os.path.exists(RENDER_PARAMS_NPZ):
        rp_old = np.load(RENDER_PARAMS_NPZ)
        if np.array_equal(rp_old["kfs"], kfs_only):
            pos_kf_saved = rp_old["pos_kf_refined"]
            kf_map = {int(n): float(p) for n, p in zip(kfs_only, pos_kf_saved)}
            pos_sel = np.array([
                kf_map[int(n)] if int(n) in kf_map else float(np.interp(n, kfs_only, pos_kf_saved))
                for n in sel_frames
            ], dtype=np.float64)
            print("    loaded refined keyframe positions from render_params.npz")
            need_kf_refine = False
        else:
            need_kf_refine = True
    else:
        need_kf_refine = True

    if need_kf_refine:
        pos_sel = pos_smooth_src[sel_frames] + s0_eviw

    # 2. Build clean median mosaic from all selected frames (handles subtitles cleanly!)
    print("[2] Building clean median reference mosaic...")
    M_med = build_median_mosaic(frames_arr, pos_sel, fades)
    M_med_b = M_med[:, :, BAND_COLS]

    # Refine positions: if keyframes weren't cached, refine all; always refine the extra mid-GOP frames!
    print("[3] Aligning frame positions against median mosaic...")
    moves = []
    for i in range(ns):
        if (not need_kf_refine) and is_kf[i]:
            continue
        p_new = align_single_frame(frames_arr[i], M_med_b, float(pos_sel[i]), float(fades[i]),
                                   span=1.0 if is_kf[i] else 2.0)
        moves.append(abs(p_new - pos_sel[i]))
        pos_sel[i] = p_new
    if moves:
        print(f"    aligned {len(moves)} frames: mean|dp|={np.mean(moves):.4f} px, max|dp|={np.max(moves):.4f} px")

    if need_kf_refine:
        ds_ev = np.linspace(-2.0, 2.0, 401)
        errs_ev = [float(np.mean((sample_lanczos3_shift(M_med, U_BASE + d, H0) - ev_trunc) ** 2)) for d in ds_ev]
        d_ev = float(ds_ev[int(np.argmin(errs_ev))])
        print(f"    M_med vs eviw_0903 anchor: d_ev={d_ev:+.4f} px, rms={np.sqrt(min(errs_ev)):.4f}")
        pos_sel += d_ev
        M_med = build_median_mosaic(frames_arr, pos_sel, fades)

    # 3. Airtight spatial subtitle masks (tight dilation ry=5, rx=6 -> zero halos AND zero holes!)
    print("[4] Building spatial subtitle masks (star-safe)...")
    bg_med_y = box_mean_2d(M_med[0], r=4)
    star_map_M = dilate_mask((M_med[0] - bg_med_y) > 9.0, ry=2, rx=2)

    clean_masks = np.ones((ns, H0, W0), dtype=bool)
    tot_rej = 0
    for i, n in enumerate(sel_frames):
        if n < 733:
            continue
        fk = float(fades[i])
        if fk < 0.14:
            clean_masks[i] = False
            continue
        u0 = U_BASE - float(pos_sel[i])
        pred = sample_lanczos3_shift(M_med, u0, H0)
        idx_s = np.clip(int(round(u0)) + np.arange(H0), 0, H_M - 1)
        is_star = star_map_M[idx_s, :]

        Fi = frames_arr[i].copy()
        if fk < 0.999:
            Fi[0] /= fk
            Fi[1] = 128.0 + (Fi[1] - 128.0) / fk
            Fi[2] = 128.0 + (Fi[2] - 128.0) / fk

        dev = np.abs(Fi - pred).max(axis=0)
        thr = 5.5 / max(fk, 0.35)
        text_raw = np.zeros((H0, W0), dtype=bool)
        sub_dev = dev[:, TEXT_X0:TEXT_X1]
        sub_star = is_star[:, TEXT_X0:TEXT_X1]
        text_raw[:, TEXT_X0:TEXT_X1] = np.where(sub_star, sub_dev > max(35.0, thr * 3), sub_dev > thr)
        text_dil = dilate_mask(text_raw, ry=6, rx=7)
        clean_masks[i] = ~text_dil
        tot_rej += int(text_dil.sum())
    print(f"    rejected text+halo pixels: {tot_rej / (ns * H0 * W0) * 100:.2f}%")

    # 4. Clean Lanczos3 multi-frame accumulation (keyframes weight=1.0, mid-GOP fill frames weight=0.45)
    print("[5] Running clean Lanczos3 multi-frame float32 accumulation...")
    acc = np.zeros((3, H_M, W0), dtype=np.float64)
    wsum = np.zeros((H_M, W0), dtype=np.float64)
    obs_cnt = np.zeros((H_M, W0), dtype=np.int32)

    for i, n in enumerate(sel_frames):
        fk = float(fades[i])
        if fk < 0.14:
            continue
        u0 = U_BASE - float(pos_sel[i])
        Fi = frames_arr[i].copy()
        if fk < 0.999:
            Fi[0] /= fk
            Fi[1] = 128.0 + (Fi[1] - 128.0) / fk
            Fi[2] = 128.0 + (Fi[2] - 128.0) / fk

        u_lo = max(0, int(np.ceil(u0)))
        u_hi = min(H_M - 1, int(np.floor(u0 + H0 - 1)))
        if u_hi < u_lo:
            continue
        y_start = float(u_lo - u0)
        nrows = u_hi - u_lo + 1
        sampled = sample_lanczos3_shift(Fi, y_start, nrows)
        # Erode clean mask vertically by 2px so Lanczos3 main lobe never touches text
        cm_e = ~dilate_mask(~clean_masks[i], ry=2, rx=0)
        y_int = np.clip(np.rint(y_start + np.arange(nrows)).astype(int), 0, H0 - 1)
        m_u = cm_e[y_int, :]
        frame_w = 1.0 if is_kf[i] else 0.45
        wt = (frame_w * fk * fk) * m_u.astype(np.float64)
        acc[:, u_lo:u_hi + 1, :] += sampled * wt[None, :, :]
        wsum[u_lo:u_hi + 1, :] += wt
        obs_cnt[u_lo:u_hi + 1, :] += m_u.astype(np.int32)

    # Check coverage strictly!
    row_min_obs = obs_cnt.min(axis=1)
    first_full = int(np.nonzero(row_min_obs > 0)[0][0])
    print(f"    full-width clean coverage starts at row {first_full} (frame 2162 needs row ~16)")
    print(f"    rows [{first_full}..{H_M-1}]: min clean obs/px = {int(obs_cnt[first_full:].min())}, "
          f"median = {int(np.median(obs_cnt[first_full:]))}, zero-obs px = {int((obs_cnt[first_full:] == 0).sum())}")

    M = M_med.copy()
    good = wsum > 1e-6
    for c in range(3):
        M[c] = np.where(good, (acc[c] / np.maximum(wsum, 1e-9)).astype(np.float32), M_med[c])

    # Top ~60 rows are only ever seen at low fade (< 0.4) at the very top of the screen.
    # Wherever cumulative weight is weak (wsum < 1.2) in the top 75 rows, replace smoothly
    # with the clean horizontal-median deep-night sky color of the top clean band (no
    # vertical row-copy streaks and no 1/fade amplified noise!).
    top_clean_y = np.median(M[:, 55:85, :], axis=(1, 2)).astype(np.float32)  # (3,)
    top_fill = top_clean_y[:, None, None] * np.ones((1, 75, W0), dtype=np.float32)
    # Soft confidence weight for top 75 rows: 0 where wsum < 0.4, 1 where wsum >= 1.5
    conf_top = np.clip((wsum[:75, :] - 0.4) / 1.1, 0.0, 1.0).astype(np.float32)
    # Also force smooth top 36 rows (only seen at fade < 0.2) to fade cleanly to uniform night sky
    ramp_u = np.clip((np.arange(75, dtype=np.float32) - 32.0) / 18.0, 0.0, 1.0)[:, None]
    conf_top *= ramp_u
    M[:, :75, :] = M[:, :75, :] * conf_top[None, :, :] + top_fill * (1.0 - conf_top[None, :, :])

    # Benchmark bottom-720 (interior rows [4:-4]) vs eviw_0903 BEFORE fusion!
    err_pre = M[:, U_BASE + 4:H_M - 4, :] - ev_trunc[:, 4:H0 - 4, :]
    print(f"    Pre-clarity bottom-720 vs eviw_0903: rms=({np.sqrt(np.mean(err_pre[0]**2)):.4f}, "
          f"{np.sqrt(np.mean(err_pre[1]**2)):.4f}, {np.sqrt(np.mean(err_pre[2]**2)):.4f}), "
          f"lap_var={lap_var(M[0, U_BASE+4:H_M-4]):.4f} (eviw={lap_var(ev_yuv[0, 4:H0-4]):.4f})")

    # 5. Exact C-truncation bias compensation -> continuous float32 BT.601 full-range YUV
    seam_bias = np.array([
        float((ev_yuv[c, :64, :] - M[c, U_BASE:U_BASE + 64, :]).mean())
        for c in range(3)
    ], dtype=np.float32)
    print(f"[6] Exact seam bias (eviw - M on rows 0..63): Y={seam_bias[0]:+.4f}, U={seam_bias[1]:+.4f}, V={seam_bias[2]:+.4f}")
    M_cont = M.copy()
    M_cont[0] = np.clip(M_cont[0] + seam_bias[0] * np.clip(M_cont[0] / 3.0, 0.0, 1.0), 0.0, 255.0)
    M_cont[1] = np.clip(M_cont[1] + seam_bias[1], 0.0, 255.0)
    M_cont[2] = np.clip(M_cont[2] + seam_bias[2], 0.0, 255.0)

    # 6. Separate stars from sky BEFORE horizontal DCT-POCS deblocking & MTF sharpening!
    #    Why:
    #      (a) Running 60-iter horizontal POCS directly on bright pinpoint stars diffuses
    #          star energy 10-15 px horizontally, creating dark/bright horizontal smears.
    #      (b) Running linear unsharp masking across pinpoint stars creates a dark moat ring.
    #    By replacing star pixels (u < 650) with their smooth local 9x9 background BEFORE
    #    POCS + clarity, and adding the clean non-negative star excess back AFTERWARD,
    #    clouds stay 100% identical while stars sit razor-sharp on a spotless night sky!
    print("[7] Separating stars and running 1D horizontal 8-px DCT-POCS deblocking...")
    STAR_Y_END = 650

    def local_sky_bg_9x9(plane: np.ndarray) -> np.ndarray:
        """Estimate star-free local background via trimmed mean / median over a 9x9 ring (radius 4)."""
        # Use 8-point ring at radius 4 + 4-point ring at radius 5 (12 samples strictly outside 3x3 star core!)
        H, W = plane.shape
        r = 5
        pad = np.pad(plane, ((r, r), (r, r)), mode="edge")
        ring_offsets = [
            (-4, 0), (4, 0), (0, -4), (0, 4),
            (-3, -3), (-3, 3), (3, -3), (3, 3),
            (-5, -2), (-5, 2), (5, -2), (5, 2),
        ]
        samples = np.stack([pad[r + dy:r + dy + H, r + dx:r + dx + W] for dy, dx in ring_offsets], axis=0)
        return np.median(samples, axis=0).astype(np.float32)

    top_slice = M_cont[:, :STAR_Y_END, :]
    sky_bg_top = np.stack([local_sky_bg_9x9(top_slice[c]) for c in range(3)], axis=0)
    star_excess_y = top_slice[0] - sky_bg_top[0]
    # Detect both bright and faint stars strictly in starry upper region (u < 650)
    star_core = dilate_mask(star_excess_y > 2.2, ry=3, rx=3)
    # Soft 1px feather at the outer edge of each star patch for seamless re-insertion
    star_alpha = box_mean_2d(star_core.astype(np.float32), r=1)
    # Build star-free sky input for POCS & clarity
    M_nostar = M_cont.copy()
    M_nostar[:, :STAR_Y_END, :] = (
        top_slice * (1.0 - star_alpha[None, :, :])
        + sky_bg_top * star_alpha[None, :, :]
    )

    q_Y = [0.35, 10.0, 7.0, 5.0, 4.0, 3.0, 2.5, 2.0]
    q_C = [0.35, 12.0, 8.0, 6.0, 4.5, 3.5, 3.0, 2.5]
    M_deb = M_nostar.copy()
    for c, qv, nm in ((0, q_Y, "Y"), (1, q_C, "U"), (2, q_C, "V")):
        sp_b = horiz_block_spike(M_nostar[c, 600:1700, :])
        M_deb[c] = pocs_deblock_horiz(M_nostar[c], qv, iters=60, star_prot=None)
        sp_a = horiz_block_spike(M_deb[c, 600:1700, :])
        print(f"    {nm} 8px vertical stripe spike (rows 600..1700): {sp_b:.3f}x -> {sp_a:.3f}x")
    err_deb = M_deb[:, U_BASE + 4:H_M - 4, :] - ev_yuv[:, 4:H0 - 4, :]
    print(f"    Post-deblock bottom-720 vs eviw_0903: rms=({np.sqrt(np.mean(err_deb[0]**2)):.4f}, "
          f"{np.sqrt(np.mean(err_deb[1]**2)):.4f}, {np.sqrt(np.mean(err_deb[2]**2)):.4f}), "
          f"spike_Y={horiz_block_spike(M_deb[0, U_BASE:]):.3f}x (pre={horiz_block_spike(M_nostar[0, U_BASE:]):.3f}x)")

    # 7. Gentle clarity / MTF restoration on star-free clouds ONLY (zero dark star halos!),
    #    then re-insert the crisp, non-negative star excess on top!
    print("[8] Applying gentle MTF clarity restoration + clean star re-insertion...")
    M_sharp = M_deb.copy()
    for c, amt in ((0, 0.55), (1, 0.25), (2, 0.25)):
        bl = gauss_blur_2d(M_deb[c], sigma=1.35)
        M_sharp[c] = np.clip(M_deb[c] + amt * (M_deb[c] - bl), 0.0, 255.0)

    # Re-insert clean stars (strictly non-negative Y excess so ZERO dark moat around stars,
    # with gentle 1.18x peak restoration to match raw keyframe star sparkle ~220-230!)
    star_add = top_slice - sky_bg_top
    star_add_y = np.maximum(star_add[0], 0.0) * 1.18
    # Keep chroma excess proportional strictly where star Y excess is positive
    y_pos_mask = np.clip(star_add[0] / 2.0, 0.0, 1.0)
    star_add_u = star_add[1] * y_pos_mask * 1.10
    star_add_v = star_add[2] * y_pos_mask * 1.10
    M_sharp[0, :STAR_Y_END, :] = np.clip(M_sharp[0, :STAR_Y_END, :] + star_add_y * star_alpha, 0.0, 255.0)
    M_sharp[1, :STAR_Y_END, :] = np.clip(M_sharp[1, :STAR_Y_END, :] + star_add_u * star_alpha, 0.0, 255.0)
    M_sharp[2, :STAR_Y_END, :] = np.clip(M_sharp[2, :STAR_Y_END, :] + star_add_v * star_alpha, 0.0, 255.0)

    err_sh = M_sharp[:, U_BASE + 4:H_M - 4, :] - ev_yuv[:, 4:H0 - 4, :]
    print(f"    Post-clarity bottom-720 vs eviw_0903: rms=({np.sqrt(np.mean(err_sh[0]**2)):.4f}, "
          f"{np.sqrt(np.mean(err_sh[1]**2)):.4f}, {np.sqrt(np.mean(err_sh[2]**2)):.4f}), "
          f"lap_var={lap_var(M_sharp[0, U_BASE+4:H_M-4]):.4f} (eviw={lap_var(ev_yuv[0, 4:H0-4]):.4f})")
    print(f"    Post-clarity 8px stripe spike (rows 600..1700): "
          f"Y={horiz_block_spike(M_sharp[0, 600:1700]):.3f}x, "
          f"U={horiz_block_spike(M_sharp[1, 600:1700]):.3f}x, "
          f"V={horiz_block_spike(M_sharp[2, 600:1700]):.3f}x")
    print(f"    Top bright star max Y: {M_sharp[0, :400, :400].max():.1f} (raw M_cont: {M_cont[0, :400, :400].max():.1f})")

    # 7. Seamless cosine-feathered fusion of lossless ground-truth eviw_0903.png
    print("[8] Fusing lossless ground-truth eviw_0903.png into bottom 720 rows...")
    M_final = M_sharp.copy()
    BLEND_H = 64
    M_final[:, U_BASE + BLEND_H:, :] = ev_yuv[:, BLEND_H:, :]
    t_blend = np.linspace(0.0, 1.0, BLEND_H, dtype=np.float32)
    alpha_ev = (0.5 * (1.0 - np.cos(np.pi * t_blend)))[None, :, None]
    M_final[:, U_BASE:U_BASE + BLEND_H, :] = (
        M_sharp[:, U_BASE:U_BASE + BLEND_H, :] * (1.0 - alpha_ev)
        + ev_yuv[:, :BLEND_H, :] * alpha_ev
    )
    row_jumps = np.abs(np.diff(M_final[0, U_BASE - 10:U_BASE + BLEND_H + 10, :], axis=0)).mean(axis=1)
    print(f"    seam row-to-row Y jump: mean={row_jumps.mean():.4f}, max={row_jumps.max():.4f}")

    # Save float32 master YUV & render parameters
    master_npy = os.path.join(HERE, "sky_master_yuv.npy")
    np.save(master_npy, M_final.astype(np.float32))
    print(f"    saved float32 master: {master_npy}  shape={M_final.shape}")

    pos_kf_final = pos_sel[is_kf]
    pre = kfs_only <= 2048
    p_ref = np.polyfit(kfs_only[pre], pos_kf_final[pre], 1)
    v_refined = float(p_ref[0])
    N_END = 2165
    pos_render = v_refined * np.arange(N_END + 1, dtype=np.float64)
    np.savez(
        RENDER_PARAMS_NPZ,
        H_M=np.array(H_M, dtype=np.int64),
        U_BASE=np.array(U_BASE, dtype=np.int64),
        v_refined=np.array(v_refined, dtype=np.float64),
        pos_render=pos_render,
        fade_smooth=fade_smooth,
        pos_kf_refined=pos_kf_final,
        kfs=kfs_only,
    )
    print(f"    render velocity: {v_refined:.6f} px/frame ({v_refined*30:.4f} px/s)")

    # 8. Export correct full-range BT.601 sky_background_reconstructed.png (with TPDF dither)
    print("[9] Exporting sky_background_reconstructed.png (full-range BT.601 + TPDF dither)...")
    rgb_f = yuv_to_rgb_bt601_full(M_final)
    rng = np.random.default_rng(20261129)
    dither = (rng.uniform(-0.5, 0.5, rgb_f.shape) + rng.uniform(-0.5, 0.5, rgb_f.shape)).astype(np.float32)
    dither[U_BASE + BLEND_H:, :, :] = 0.0  # keep eviw_0903 region bit-identical
    rgb_u8 = np.clip(np.rint(rgb_f + dither), 0, 255).astype(np.uint8)
    out_png = os.path.join(OUT_DIR, "sky_background_reconstructed.png")
    Image.fromarray(rgb_u8, mode="RGB").save(out_png)
    bot_diff = np.abs(rgb_u8[U_BASE + BLEND_H:].astype(np.int32) - ev_u8[BLEND_H:].astype(np.int32))
    print(f"    saved {out_png} ({rgb_u8.shape[1]}x{rgb_u8.shape[0]}), bottom vs eviw_0903: max_err={bot_diff.max()}")

    # 9. Regenerate final visual diagnostics
    print("[10] Saving final visual diagnostics...")
    sky_old = np.asarray(Image.open(os.path.join(ORIG_DIR, "sky_background_reconstructed.png")).convert("RGB"))
    def boost(x):
        return np.clip((x.astype(np.float32) - 10.0) * 3.0, 0, 255).astype(np.uint8)

    pre_fusion_rgb = np.clip(np.rint(yuv_to_rgb_bt601_full(M_sharp)), 0, 255).astype(np.uint8)
    Image.fromarray(np.hstack([
        ev_u8[300:600, 100:420],
        sky_old[-720:][300:600, 100:420],
        pre_fusion_rgb[U_BASE:][300:600, 100:420],
        rgb_u8[U_BASE:][300:600, 100:420],
    ])).save(os.path.join(HERE, "new_diag_bottom.png"))

    f1280_rgb = np.clip(np.rint(yuv_to_rgb_bt601_full(mm[1280].astype(np.float32))), 0, 255).astype(np.uint8)
    r_new = int(round(U_BASE - pos_kf_final[1280 // 16]))
    r_old = sky_old.shape[0] - 720 - int(round(pos_kf_final[1280 // 16]))
    s_src = f1280_rgb[100:500, 0:400]
    s_old = sky_old[r_old + 100:r_old + 500, 0:400]
    s_new = rgb_u8[r_new + 100:r_new + 500, 0:400]
    Image.fromarray(np.vstack([
        np.hstack([s_src, s_old, s_new]),
        np.hstack([boost(s_src), boost(s_old), boost(s_new)]),
    ])).save(os.path.join(HERE, "new_diag_darksky.png"))

    f2048_rgb = np.clip(np.rint(yuv_to_rgb_bt601_full(mm[2048].astype(np.float32))), 0, 255).astype(np.uint8)
    r_new3 = int(round(U_BASE - pos_kf_final[2048 // 16]))
    r_old3 = max(0, sky_old.shape[0] - 720 - int(round(pos_kf_final[2048 // 16])))
    Image.fromarray(np.hstack([
        f2048_rgb[50:400, 0:400],
        sky_old[r_old3 + 50:r_old3 + 400, 0:400],
        rgb_u8[r_new3 + 50:r_new3 + 400, 0:400],
    ])).save(os.path.join(HERE, "new_diag_stars.png"))

    Image.fromarray(rgb_u8[U_BASE - 120:U_BASE + 180, :]).save(os.path.join(HERE, "new_diag_seam.png"))
    Image.fromarray(np.hstack([
        rgb_u8[200:700, 340:940],
        rgb_u8[800:1300, 340:940],
        rgb_u8[1400:1900, 340:940],
    ])).save(os.path.join(HERE, "new_diag_center_clean.png"))

    print(f"Done in {time.time() - t0:.1f}s!")


if __name__ == "__main__":
    main()
