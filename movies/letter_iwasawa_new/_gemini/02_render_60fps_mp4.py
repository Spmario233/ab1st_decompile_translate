#!/usr/bin/env python3
"""
Native 60 fps Single-Pass H.264/AAC MP4 Renderer for letter_iwasawa_new.

Directly renders all 7556 frames (125.933333 s @ 60 fps = 2x of the 3778 30fps CFR slots)
from high-precision float32 assets and pipes straight into FFmpeg (no huge full.yuv temp!):

  1. White segments (30fps slots 0..147, 919..990, 3435..3777):
       Exact WHITE = (254, 128, 128).
  2. Sky segment (30fps slots 148..918 -> stored frames 65..835):
       Sampled from the rebuilt, 8px-deblocked, full-height float32 sky master
       (`_gemini/sky_master_yuv.npy` + `sky_model.npz`) along exact constant linear
       velocity + exact linear fade-in/fade-out using 6-tap Lanczos3 at native 60 Hz.
  3. Illustration segment (30fps slots 991..3434 -> stored frames 874..3317):
       Uses DeepSeek's verified 4 filtered plates (`_filter/eviw_*_filter.png`),
       expanded trajectories (`_rebuild/traj_fix.pkl`), screen-space elliptical glow
       (`_rebuild/glow_table.npz`), and fine cross-dissolve weights (`_rebuild/model.npz`),
       smoothly interpolated at half-frames (t30 = f60 / 2.0) with bicubic warping
       (cv2.INTER_CUBIC) for true native 60 fps zoom, pan, rotate, and cross-dissolves.
  4. Single-pass FFmpeg encode:
       - Burns `ef_iw_letter00_notext_lossless.ass` natively at 60 fps in full-range BT.601
         (the 5px floating move animations glide smoothly at 60 Hz!).
       - Converts via zscale (error_diffusion) to standard BT.709 limited range.
       - Encodes libx264 (yuv444p, CRF 13, preset slow, GOP 120, aq-mode 3).
       - Encodes optional audio track(s) to AAC-LC 256k, padded/trimmed with apad+atrim
         so audio duration strictly equals the exact 125.933333 s video stream duration.
"""
from __future__ import annotations

import argparse
import os
import pickle
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

GW = os.path.dirname(os.path.abspath(__file__))
NEW_DIR = os.path.dirname(GW)
REBUILD_DIR = os.path.join(NEW_DIR, "_rebuild")

DEFAULT_FFMPEG = r"E:\Videos\ffmpeg\ffmpeg71\ffmpeg.exe"
W, H = 1280, 720
WHITE = np.array([254.0, 128.0, 128.0], dtype=np.float32)
SLOTS_30 = 3778
PLATES = ["eviw_0801.png", "eviw_0301.png", "eviw_0401.png", "eviw_0701.png"]

# Exact 1-to-1 CFR slot -> stored frame mappings verified in letter_iwasawa_new/_rebuild/README.md
# Sky  : 30fps slots 148..918  <-> stored frames 65..835   (offset = -83)
# Illus: 30fps slots 991..3434 <-> stored frames 874..3317 (offset = -117)
SKY_SLOT_LO, SKY_SLOT_HI, SKY_OFFSET = 148, 918, 83
ILL_SLOT_LO, ILL_SLOT_HI, ILL_OFFSET = 991, 3434, 117


def rgb_to_yuv_bt601_full(rgb: np.ndarray) -> np.ndarray:
    """(H, W, 3) float32 RGB -> (H, W, 3) full-range BT.601 YUV."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u = 128.0 + (b - y) / 1.772
    v = 128.0 + (r - y) / 1.402
    return np.stack([y, u, v], axis=-1)


def sim_from_params(p: np.ndarray) -> np.ndarray:
    s, th, tx, ty = p
    c, sn = np.cos(th) * s, np.sin(th) * s
    return np.array([[c, -sn, tx], [sn, c, ty]], dtype=np.float32)


def lanczos3_weights(frac: float) -> np.ndarray:
    d = np.arange(-2, 4, dtype=np.float64) - frac
    w = np.sinc(d) * np.sinc(d / 3.0)
    w[np.abs(d) >= 3.0] = 0.0
    w /= w.sum()
    return w.astype(np.float32)


def sample_sky_lanczos3_hwc(sky_hwc: np.ndarray, start_row: float) -> np.ndarray:
    """Sample sky_hwc (H_M, W, 3) at float rows [start_row .. start_row + H - 1]."""
    H_M = sky_hwc.shape[0]
    i0 = int(np.floor(start_row))
    frac = float(start_row - i0)
    w = lanczos3_weights(frac)
    out = np.zeros((H, W, 3), dtype=np.float32)
    rows_base = np.arange(H, dtype=np.int64)
    for k, tap in enumerate(range(-2, 4)):
        wk = float(w[k])
        if abs(wk) < 1e-7:
            continue
        idx = np.clip(i0 + tap + rows_base, 0, H_M - 1)
        out += wk * sky_hwc[idx]
    return out


class LetterAssets60:
    def __init__(self, sky_png: str | None = None):
        # 1. Sky master (rebuilt deblocked float32 YUV, or custom PNG)
        sm = np.load(os.path.join(GW, "sky_model.npz"))
        self.SKY_LO = int(sm["SKY_LO"])
        self.SKY_HI = int(sm["SKY_HI"])
        self.TOP_PAD = float(sm["TOP_PAD"])
        self.v_sky = float(sm["v_sky"])
        self.p_in = sm["p_in"]
        self.p_out = sm["p_out"]

        if sky_png:
            rgb = np.asarray(Image.open(sky_png).convert("RGB"), dtype=np.float32)
            self.sky_hwc = rgb_to_yuv_bt601_full(rgb)
            print(f"sky      : custom PNG {sky_png} {self.sky_hwc.shape[:2]}")
        else:
            sky_chw = np.load(os.path.join(GW, "sky_master_yuv.npy")).astype(np.float32)
            self.sky_hwc = np.ascontiguousarray(np.transpose(sky_chw, (1, 2, 0)))
            print(f"sky      : float32 rebuilt master {self.sky_hwc.shape[:2]} (v={self.v_sky:.5f} px/30f)")

        # 2. DeepSeek's verified illustration plates, trajectories, glow table, and dissolve model
        traj_path = os.path.join(REBUILD_DIR, "traj_fix.pkl")
        with open(traj_path, "rb") as f:
            self.traj = pickle.load(f)
        mod = np.load(os.path.join(REBUILD_DIR, "model.npz"))
        self.amp = mod["amp"].astype(np.float64)
        self.pid = mod["pid"]
        self.pwt = mod["pwt"].astype(np.float64)
        self.n_stored = len(self.amp)

        # Expand (pid, pwt) into clean dense 4-plate weight array W_plate[n, 4] for smooth interpolation!
        self.w_plate = np.zeros((self.n_stored, 4), dtype=np.float64)
        for n in range(self.n_stored):
            for s in (0, 1):
                j = int(self.pid[n, s])
                if j >= 0:
                    self.w_plate[n, j] += float(self.pwt[n, s])

        self.plates = []
        for p in PLATES:
            fp = os.path.join(NEW_DIR, "_filter", p.replace(".png", "_filter.png"))
            rgb = np.asarray(Image.open(fp).convert("RGB"), dtype=np.float32)
            self.plates.append(rgb_to_yuv_bt601_full(rgb))
        print(f"plates   : loaded 4 filtered plates from {os.path.join(NEW_DIR, '_filter')}")

        gt = np.load(os.path.join(REBUILD_DIR, "glow_table.npz"))
        Y, X = np.mgrid[0:H, 0:W]
        rr = np.sqrt(((X - 640.0) / 640.0) ** 2 + ((Y - 360.0) / 360.0) ** 2).astype(np.float32)
        self.V = np.interp(rr, gt["r"], gt["v"], left=gt["v"][0], right=0.0).astype(np.float32)[..., None]

    def _params_at(self, pname: str, t: float) -> np.ndarray:
        """Continuous similarity parameters (s, th, tx, ty) at fractional stored frame t."""
        tt, P = self.traj[pname]
        lo, hi = int(tt[0]), int(tt[-1])
        if t <= lo:
            p0, p1 = np.asarray(P[0], np.float64), np.asarray(P[1], np.float64)
            return p0 + (p1 - p0) * (t - lo)
        if t >= hi:
            p0, p1 = np.asarray(P[-2], np.float64), np.asarray(P[-1], np.float64)
            return p1 + (p1 - p0) * (t - hi)
        i = int(np.floor(t)) - lo
        f = t - (lo + i)
        if i >= len(P) - 1:
            return np.asarray(P[-1], np.float64)
        return (1.0 - f) * np.asarray(P[i], np.float64) + f * np.asarray(P[i + 1], np.float64)

    def sky_at(self, t30: float) -> np.ndarray:
        """Render sky frame at continuous stored-frame time t30 in [64..836]."""
        g_in = float(np.clip(np.polyval(self.p_in, t30), 0.0, 1.0))
        g_out = float(np.clip(np.polyval(self.p_out, t30), 0.0, 1.0))
        gam = min(g_in, g_out)
        if gam <= 1e-5:
            return np.broadcast_to(WHITE, (H, W, 3)).copy()
        dy = self.TOP_PAD + (self.SKY_HI - t30) * self.v_sky
        band = sample_sky_lanczos3_hwc(self.sky_hwc, dy)
        return WHITE + np.float32(gam) * (band - WHITE)

    def ill_at(self, t30: float) -> np.ndarray:
        """Render illustration frame at continuous stored-frame time t30 in [873..3318]."""
        k = int(np.floor(t30))
        f = float(t30 - k)
        k0 = max(0, min(self.n_stored - 1, k))
        k1 = max(0, min(self.n_stored - 1, k + 1))

        amp = (1.0 - f) * self.amp[k0] + f * self.amp[k1]
        if amp <= 1e-5:
            return np.broadcast_to(WHITE, (H, W, 3)).copy()

        ws0, ws1 = self.w_plate[k0], self.w_plate[k1]
        s0, s1 = float(ws0.sum()), float(ws1.sum())
        if s0 <= 1e-5 and s1 > 1e-5:
            ws = ws1
        elif s1 <= 1e-5 and s0 > 1e-5:
            ws = ws0
        else:
            ws = (1.0 - f) * ws0 + f * ws1
        den = np.zeros((H, W, 3), dtype=np.float32)
        for j in range(4):
            w = float(ws[j])
            if w <= 1e-5:
                continue
            M = sim_from_params(self._params_at(PLATES[j], t30))
            P = cv2.warpAffine(
                self.plates[j], M, (W, H),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE,
            )
            den += np.float32(w) * (P - WHITE)
        return WHITE + np.float32(amp) * self.V * den

    def render_slot(self, slot30: float) -> np.ndarray | None:
        """Render frame at fractional 30fps slot position `slot30`. Returns None for pure white."""
        if SKY_SLOT_LO - 1.0 <= slot30 <= SKY_SLOT_HI + 1.0:
            return self.sky_at(slot30 - SKY_OFFSET)
        if ILL_SLOT_LO - 1.0 <= slot30 <= ILL_SLOT_HI + 1.0:
            return self.ill_at(slot30 - ILL_OFFSET)
        return None


def _escape_ass_path(p: str) -> str:
    s = p.replace("\\", "/")
    s = s.replace(":", r"\:")
    s = s.replace("'", r"\'")
    return s


def main() -> None:
    ap = argparse.ArgumentParser(description="Native 60 fps H.264/AAC MP4 renderer for letter_iwasawa_new")
    ap.add_argument("--fps", type=int, default=60, help="Output frame rate (default: 60)")
    ap.add_argument("--ass", default=os.path.join(NEW_DIR, "ef_iw_letter00_notext_lossless.ass"),
                    help="ASS subtitle file to burn in (pass 'none' to disable)")
    ap.add_argument("--bgm", action="append", default=[],
                    help="Audio file to mux (can be specified twice to mix BGM + SE!)")
    ap.add_argument("--audio-bitrate", default="256k", help="AAC bitrate (default: 256k)")
    ap.add_argument("--crf", type=float, default=13.0, help="libx264 CRF (default: 13.0)")
    ap.add_argument("--preset", default="slow", help="libx264 preset (default: slow)")
    ap.add_argument("--pix-fmt", default="yuv444p", choices=("yuv444p", "yuv444p10le", "yuv420p", "yuv420p10le"),
                    help="Output pixel format (default: yuv444p)")
    ap.add_argument("--sky-png", default=None, help="Optional custom sky PNG")
    ap.add_argument("-o", "--out", default=os.path.join(NEW_DIR, "cn_ef_iw_letter00.mp4"),
                    help="Output MP4/MKV path")
    ap.add_argument("--ffmpeg", default=DEFAULT_FFMPEG)
    a = ap.parse_args()

    t0 = time.time()
    ff = a.ffmpeg
    fp = ff.replace("ffmpeg.exe", "ffprobe.exe")
    out = Path(os.path.abspath(a.out))

    fps = a.fps
    fps_mult = fps / 30.0
    total_frames = int(round(SLOTS_30 * fps_mult))  # 7556 at 60 fps
    exact_dur = total_frames / float(fps)           # 125.933333 s

    ass_abs = None
    if a.ass and a.ass.lower() != "none":
        ass_abs = os.path.abspath(a.ass)
        if not os.path.exists(ass_abs):
            sys.exit(f"[ERROR] ASS file not found: {ass_abs}")

    bgm_list = [os.path.abspath(b) for b in a.bgm if b and b.lower() != "none"]
    for b in bgm_list:
        if not os.path.exists(b):
            sys.exit(f"[ERROR] Audio file not found: {b}")

    assets = LetterAssets60(sky_png=a.sky_png)
    gop = max(30, int(round(fps * 2.0)))

    # Build FFmpeg command: stdin raw yuv444p (full-range BT.601) -> zscale BT.709 limited -> ASS -> x264 + AAC!
    vf_parts = [
        "setparams=range=full:colorspace=bt470bg:color_primaries=bt709:color_trc=bt709",
        "zscale=matrix=709:range=limited:dither=error_diffusion",
    ]
    if ass_abs:
        vf_parts.append(f"ass='{_escape_ass_path(ass_abs)}'")
    vf_parts.append(f"format={a.pix_fmt}")
    vf_str = ",".join(vf_parts)

    cmd = [
        ff, "-hide_banner", "-v", "warning", "-y",
        "-f", "rawvideo", "-pix_fmt", "yuv444p", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
    ]
    for b in bgm_list:
        cmd += ["-i", b]

    # Map video + audio (with exact duration apad+atrim; if 2 audio inputs, amix cleanly!)
    if len(bgm_list) == 0:
        cmd += ["-vf", vf_str, "-map", "0:v:0", "-an"]
    elif len(bgm_list) == 1:
        af_str = f"apad=whole_dur={exact_dur:.6f},atrim=0:{exact_dur:.6f}"
        cmd += ["-vf", vf_str, "-map", "0:v:0", "-map", "1:a:0",
                "-af", af_str, "-c:a", "aac", "-b:a", a.audio_bitrate, "-ar", "44100", "-ac", "2"]
    else:
        # Mix multiple audio inputs cleanly without volume attenuation (normalize=0) and pad to exact_dur
        amix_in = "".join(f"[{i+1}:a]" for i in range(len(bgm_list)))
        fc = (
            f"[0:v]{vf_str}[vout];"
            f"{amix_in}amix=inputs={len(bgm_list)}:duration=longest:dropout_transition=0:normalize=0,"
            f"apad=whole_dur={exact_dur:.6f},atrim=0:{exact_dur:.6f}[aout]"
        )
        cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "[aout]",
                "-c:a", "aac", "-b:a", a.audio_bitrate, "-ar", "44100", "-ac", "2"]

    x264_params = "aq-mode=3:aq-strength=0.9:deblock=-1,-1:chroma-qp-offset=-2:bframes=6:ref=5"
    cmd += [
        "-c:v", "libx264", "-crf", f"{a.crf:g}", "-preset", a.preset, "-g", str(gop),
        "-pix_fmt", a.pix_fmt, "-x264-params", x264_params,
        "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
    ]
    if out.suffix.lower() == ".mp4":
        cmd += ["-movflags", "+faststart"]
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd.append(str(out))

    print(f"timing   : {fps} fps  ({total_frames} frames, exact {exact_dur:.6f} s)")
    print(f"subtitle : {ass_abs or '(none)'}")
    print(f"audio    : {bgm_list if bgm_list else '(none)'}")
    print(f"codec    : libx264 ({a.pix_fmt}, CRF={a.crf:g}, preset={a.preset}, g={gop}, BT.709 limited)")
    print(f"output   : {out}\n")

    enc_log = os.path.join(GW, "last_encode.log")
    flog = open(enc_log, "wb")
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=flog, bufsize=10 ** 8)

    white_frame = np.empty((3, H, W), dtype=np.uint8)
    white_frame[0] = 254
    white_frame[1] = 128
    white_frame[2] = 128
    white_bytes = white_frame.tobytes()

    t_ren = time.time()
    for n in range(total_frames):
        slot30 = n / fps_mult
        img = assets.render_slot(slot30)
        if img is None:
            blob = white_bytes
        else:
            u8 = np.clip(np.rint(img), 0.0, 255.0).astype(np.uint8)
            # HWC -> CHW planar yuv444p
            blob = np.ascontiguousarray(np.transpose(u8, (2, 0, 1))).tobytes()
        try:
            enc.stdin.write(blob)
        except (BrokenPipeError, OSError):
            flog.close()
            err = open(enc_log, "rb").read().decode("utf-8", "replace")
            sys.exit(f"[ERROR] ffmpeg died at frame {n}:\n{err[-3000:]}")
        if n % 500 == 0 and n > 0:
            el = time.time() - t_ren
            print(f"  frame {n:5d}/{total_frames}  ({n/max(el,1e-9):.1f} fps, {el:.0f}s)", flush=True)

    enc.stdin.close()
    enc.wait()
    flog.close()
    if enc.returncode != 0:
        err = open(enc_log, "rb").read().decode("utf-8", "replace")
        sys.exit(f"[ERROR] ffmpeg exited with {enc.returncode}:\n{err[-3000:]}")

    # Verify final MP4 streams & exact durations
    print("\n[Verifying output...]")
    pr = subprocess.run(
        [fp, "-v", "error", "-count_frames",
         "-show_entries", "format=duration,size:stream=codec_type,codec_name,pix_fmt,width,height,r_frame_rate,nb_read_frames,sample_rate,channels,duration",
         "-of", "default=noprint_wrappers=1", str(out)],
        capture_output=True, text=True, check=True,
    ).stdout
    print(pr.strip())

    dec = subprocess.run([ff, "-v", "error", "-i", str(out), "-f", "null", "-"], capture_output=True, text=True)
    if dec.returncode != 0 or dec.stderr.strip():
        sys.exit(f"[ERROR] Verification decode failed:\n{dec.stderr}")

    sz_mb = out.stat().st_size / (1024 * 1024)
    print(f"\n[OK] Verified 60 fps output ({sz_mb:.2f} MiB) in {time.time() - t0:.1f}s: {out}")


if __name__ == "__main__":
    main()
