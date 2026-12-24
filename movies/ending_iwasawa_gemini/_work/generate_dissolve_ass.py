#!/usr/bin/env python3
"""
Generate pixel-sampled stardust-shatter dissolve fade-out for cn_ef_sr_iw00.ass.

Keeps the original 300ms fade-in unchanged, and replaces the fade-out (default 600ms)
of every lyric Dialogue line with a smooth, zero-seam, Image-2-style micro-particle shatter:
  1. Static phase [Start, End - dissolve_ms]: original single Dialogue with \\fad(300,0).
  2. Smooth diagonal erosion of the intact text (1 copy per sub-line, wiped left->right
     with zero vertical strip gaps or black bars).
  3. 200-350 tiny glowing blue-white stardust fragments (\\p1) sampled directly from the
     actual rendered glyph ink pixels of each lyric line, detaching along an organic noisy
     wave right over the erosion front and drifting gently upward-left.

Usage:
    python generate_dissolve_ass.py --dissolve-ms 600
"""
from __future__ import annotations

import argparse
import os
import random
import re
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.dirname(HERE)
IN_ASS = os.path.join(HERE, "cn_ef_sr_iw00_orig.ass")
OUT_ASS = os.path.join(FOLDER, "cn_ef_sr_iw00.ass")

DEFAULT_FADE_IN_MS = 300
DEFAULT_DISSOLVE_MS = 600

# Style Default: 华文中宋, Fontsize=24, Bold=-1, Alignment=7, MarginL=10, MarginV=10
MARGIN_L = 10
MARGIN_V = 10
LINE_H = 26

FONT_PATH = r"C:\Windows\Fonts\STZHONGS.TTF"
try:
    MEASURE_FONT = ImageFont.truetype(FONT_PATH, 24)
except OSError:
    MEASURE_FONT = None


def parse_ts_cs(ts: str) -> int:
    h, m, s = ts.strip().split(":")
    sec, cs = s.split(".")
    return ((int(h) * 3600 + int(m) * 60 + int(sec)) * 100) + int(cs)


def fmt_ts_cs(cs: int) -> str:
    cs = max(0, int(round(cs)))
    h = cs // 360000
    cs %= 360000
    m = cs // 6000
    cs %= 6000
    s = cs // 100
    c = cs % 100
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def strip_override_tags(text: str) -> str:
    return re.sub(r"\{[^}]*\}", "", text)


def sample_subline_ink_points(
    text: str,
    y_base: float,
    rng: random.Random,
    target_count: int,
) -> tuple[float, list[tuple[float, float]]]:
    """
    Render `text` in Pillow using STZhongsong to sample real glyph ink coordinates (x, y)
    so particles shatter directly off the actual character strokes.
    """
    if not text:
        return 0.0, []

    if MEASURE_FONT is None:
        w = sum(13.0 if ord(ch) < 128 else 24.5 for ch in text)
        pts = [
            (MARGIN_L + rng.uniform(0.0, w), y_base + rng.uniform(4.0, 22.0))
            for _ in range(target_count)
        ]
        return w, pts

    raw_w = float(MEASURE_FONT.getlength(text))
    # Bold (-1) in libass/DirectWrite is ~4-5% wider than regular TTF
    scale_x = 1.045
    est_w = raw_w * scale_x
    img_w = max(16, int(np.ceil(raw_w)) + 16)
    img_h = 36

    im = Image.new("L", (img_w, img_h), 0)
    draw = ImageDraw.Draw(im)
    draw.text((2, 2), text, font=MEASURE_FONT, fill=255)
    arr = np.asarray(im)

    ys, xs = np.nonzero(arr > 45)
    if len(xs) == 0:
        pts = [
            (MARGIN_L + rng.uniform(0.0, est_w), y_base + rng.uniform(4.0, 22.0))
            for _ in range(target_count)
        ]
        return est_w, pts

    # Subsample evenly across the glyph ink pixels
    n_avail = len(xs)
    k = min(target_count, n_avail)
    chosen = rng.sample(range(n_avail), k)
    pts: list[tuple[float, float]] = []
    for idx in chosen:
        px = MARGIN_L + (float(xs[idx]) - 2.0) * scale_x + rng.uniform(-0.8, 0.8)
        py = y_base + (float(ys[idx]) - 2.0) + rng.uniform(-0.8, 0.8)
        pts.append((px, py))
    return est_w, pts


def build_dissolve_lines(
    idx: int,
    start_cs: int,
    end_cs: int,
    style: str,
    name: str,
    ml: str,
    mr: str,
    mv: str,
    effect: str,
    raw_text: str,
    fade_in_ms: int = DEFAULT_FADE_IN_MS,
    dissolve_ms: int = DEFAULT_DISSOLVE_MS,
) -> list[str]:
    clean_text = strip_override_tags(raw_text)
    dissolve_cs = int(round(dissolve_ms / 10.0))
    if end_cs - start_cs <= dissolve_cs + 10:
        return [
            f"Dialogue: 0,{fmt_ts_cs(start_cs)},{fmt_ts_cs(end_cs)},{style},{name},{ml},{mr},{mv},{effect},{raw_text}"
        ]

    split_cs = end_cs - dissolve_cs
    out: list[str] = []

    # 1. Static phase: [Start, End - dissolve_ms] with original 300ms fade-in
    out.append(
        f"Dialogue: 0,{fmt_ts_cs(start_cs)},{fmt_ts_cs(split_cs)},{style},{name},{ml},{mr},{mv},{effect},"
        f"{{\\fad({fade_in_ms},0)}}{clean_text}"
    )

    sublines = clean_text.split("\\N")
    rng = random.Random(20261224 + idx * 131)
    dur_scale = dissolve_ms / 600.0

    # Sample real ink points for each subline
    sub_widths: list[float] = []
    sub_points: list[list[tuple[float, float]]] = []
    for li, sub in enumerate(sublines):
        est_chars = max(1, len(sub))
        # Rich, dense micro-shatter cloud (~6.5 particles per character, capped per line)
        target_n = max(55, min(170, int(round(est_chars * 6.5))))
        w, pts = sample_subline_ink_points(sub, MARGIN_V + li * LINE_H, rng, target_n)
        sub_widths.append(w)
        sub_points.append(pts)

    max_w = max(sub_widths) if sub_widths else 300.0
    x_clip_end = int(round(MARGIN_L + max_w + 28))

    # 2. Smooth diagonal intact-text erosion (3 thin horizontal bands per sub-line,
    #    stationary text with smoothly sliding \clip -> ZERO vertical black bars and
    #    a diagonal upper-left -> lower-right erosion front matching Image 2!)
    wipe_dur = int(round(dissolve_ms * 0.54))
    n_bands = 3
    for li, _sub in enumerate(sublines):
        y_top = 0 if li == 0 else (MARGIN_V + li * LINE_H - 2)
        y_bot = (MARGIN_V + (li + 1) * LINE_H - 2) if li < len(sublines) - 1 else (MARGIN_V + (li + 1) * LINE_H + 18)
        w_line = sub_widths[li]
        x_end_line = int(round(MARGIN_L + w_line + 20))
        band_h = (y_bot - y_top) / n_bands

        for bi in range(n_bands):
            by0 = int(round(y_top + bi * band_h))
            by1 = int(round(y_top + (bi + 1) * band_h)) if bi < n_bands - 1 else y_bot
            # Upper bands erode slightly earlier than lower bands -> organic diagonal front
            t0 = int(round(li * dissolve_ms * 0.08 + bi * dissolve_ms * 0.032))
            t1 = min(dissolve_ms, t0 + wipe_dur)

            tags_wipe = (
                f"{{\\an7\\pos({MARGIN_L},{MARGIN_V})"
                f"\\clip(0,{by0},{x_end_line},{by1})"
                f"\\t({t0},{t1},\\clip({x_end_line},{by0},{x_end_line},{by1}))}}"
            )
            out.append(
                f"Dialogue: 1,{fmt_ts_cs(split_cs)},{fmt_ts_cs(end_cs)},{style},{name},{ml},{mr},{mv},{effect},"
                f"{tags_wipe}{clean_text}"
            )

    # 3. Dense micro-shatter particles (\p1) sampled directly from real glyph strokes
    # Two lightweight 4-vertex shapes (tiny square/diamond) -> super fast in libass & PotPlayer!
    shapes = (
        "m -1 -1 l 1 -1 1 1 -1 1",
        "m 0 -2 l 2 0 0 2 -2 0",
    )
    drift_k = dur_scale ** 0.7

    for li, pts in enumerate(sub_points):
        w_line = max(sub_widths[li], 1.0)
        line_delay = li * dissolve_ms * 0.08

        for (px0, py0) in pts:
            u = max(0.0, min(1.0, (px0 - MARGIN_L) / w_line))

            # Spawn right as the wipe front passes this pixel, with organic noise jitter
            # so the transition edge looks richly shattered like Image 2!
            p_start_ms = int(round(line_delay + u * wipe_dur + rng.uniform(-35.0, 28.0)))
            p_start_ms = max(0, min(dissolve_ms - 100, p_start_ms))

            p_life_ms = int(round(rng.uniform(dissolve_ms * 0.34, dissolve_ms * 0.62)))
            p_end_ms = min(dissolve_ms, p_start_ms + p_life_ms)
            if p_end_ms - p_start_ms < 90:
                p_start_ms = max(0, p_end_ms - 100)

            # Compact upward-left drift (like Maeda Jun stardust)
            pdx = -rng.uniform(12.0, 44.0) * drift_k
            pdy = -rng.uniform(5.0, 24.0) * drift_k
            px1 = px0 + pdx
            py1 = py0 + pdy

            # Mix of fine pixel-dust motes (78%) and slightly brighter blue-white sparks (22%)
            is_spark = rng.random() < 0.22
            if is_spark:
                sc0 = int(round(rng.uniform(75, 125)))
                sc1 = max(25, int(round(sc0 * 0.35)))
                blur_v = 2.4
                bord_v = 1.6
                core_col = "&HFFFFFF&"
                glow_col = "&HFF8A38&"
                shape = shapes[1]
            else:
                sc0 = int(round(rng.uniform(55, 105)))
                sc1 = max(20, int(round(sc0 * 0.30)))
                blur_v = 1.2
                bord_v = 1.0
                # Mix pure white core and luminous sapphire-blue glow motes
                core_col = "&HFFFFFF&" if rng.random() < 0.62 else "&HFFD6A8&"
                glow_col = "&HEB6E24&"
                shape = shapes[0]

            ps_cs = split_cs + int(round(p_start_ms / 10.0))
            pe_cs = split_cs + int(round(p_end_ms / 10.0))
            if pe_cs <= ps_cs:
                pe_cs = min(end_cs, ps_cs + 8)
            life_ms = (pe_cs - ps_cs) * 10
            fin_ms = min(30, life_ms // 5)
            fout_ms = max(60, int(life_ms * 0.72))

            ptags = (
                f"{{\\an5\\bord{bord_v:.1f}\\shad0\\blur{blur_v:.1f}"
                f"\\1c{core_col}\\3c{glow_col}"
                f"\\fscx{sc0}\\fscy{sc0}"
                f"\\move({px0:.1f},{py0:.1f},{px1:.1f},{py1:.1f})"
                f"\\fad({fin_ms},{fout_ms})"
                f"\\t(0,{life_ms},\\fscx{sc1}\\fscy{sc1}\\blur{blur_v + 1.4:.1f})"
                f"\\p1}}{shape}{{\\p0}}"
            )
            out.append(
                f"Dialogue: 2,{fmt_ts_cs(ps_cs)},{fmt_ts_cs(pe_cs)},{style},fx,{ml},{mr},{mv},,{ptags}"
            )

    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate pixel-sampled stardust-shatter ASS subtitles")
    ap.add_argument("--in-ass", default=IN_ASS, help="Input clean ASS file")
    ap.add_argument("--out-ass", default=OUT_ASS, help="Output enhanced ASS file")
    ap.add_argument("--fade-in-ms", type=int, default=DEFAULT_FADE_IN_MS,
                    help="Fade-in duration in ms (default: 300)")
    ap.add_argument("--dissolve-ms", type=int, default=DEFAULT_DISSOLVE_MS,
                    help="Dissolve fade-out duration in ms (default: 600)")
    args = ap.parse_args()

    with open(args.in_ass, "r", encoding="utf-8-sig") as f:
        lines = f.read().splitlines()

    out_lines: list[str] = []
    dlg_idx = 0
    for line in lines:
        if line.startswith("Dialogue:"):
            body = line[len("Dialogue:"):].lstrip()
            parts = body.split(",", 9)
            if len(parts) == 10:
                _layer, start_s, end_s, style, name, ml, mr, mv, effect, text = parts
                if style == "Default":
                    start_cs = parse_ts_cs(start_s)
                    end_cs = parse_ts_cs(end_s)
                    out_lines.extend(
                        build_dissolve_lines(
                            dlg_idx, start_cs, end_cs, style, name, ml, mr, mv, effect, text,
                            fade_in_ms=args.fade_in_ms,
                            dissolve_ms=args.dissolve_ms,
                        )
                    )
                    dlg_idx += 1
                    continue
        out_lines.append(line)

    with open(args.out_ass, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write("\n".join(out_lines) + "\n")

    print(f"[OK] Processed {dlg_idx} lyric lines (fade_in={args.fade_in_ms}ms, dissolve={args.dissolve_ms}ms) "
          f"-> {len(out_lines)} total lines in {args.out_ass}")


if __name__ == "__main__":
    main()
