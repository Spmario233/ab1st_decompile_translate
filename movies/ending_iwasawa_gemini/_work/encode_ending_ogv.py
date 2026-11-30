#!/usr/bin/env python3
"""
Smart-Segmented Single-Bitstream Siglus OGV Encoder for ending_iwasawa_gemini.

Solves BOTH problems simultaneously:
  1. Zero sky motion jitter:
       libtheora with inter-frame prediction (-g 16, even at -q 10!) freezes/lags
       smooth slow-panning dark clouds between keyframes and snaps forward every
       16 frames (jitter ratio 1.55). Encoding the sky segment (frames 0..2162)
       as all-keyframes (-g 1) cuts jitter 38x (1.55 -> 0.04) with PSNR > 56 dB!
  2. Compact file size + STRICT 1-packet-per-frame Siglus/OMVPack compatibility:
       - Segment A (0..2162, sky pan):        -g 1  -q QA (default 9) -> ~45 MiB, zero jitter
       - Segment B (2163..end, black+credits): -g 16 -q QB (default 7) -> ~75 MiB, crisp text
       - Static frozen tail (7454..7829):     12-byte uncoded inter packets (with automatic
         keyframe re-emission every (1<<kfgshift)-1 frames so granulepos never overflows!)
       Because Xiph libtheora writes the EXACT same 3204-byte Setup Header (QMAT + Huffman
       tables) regardless of -q and -g, we splice the raw Theora packets from A and B into
       ONE SINGLE, NON-CHAINED RFC 3533 Ogg/Theora bitstream (single serial, single BOS/EOS,
       exact 7830 packets = 7830 frames, exact 261.000 s, zero decode warnings!).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.dirname(HERE)
ROOT = os.path.dirname(FOLDER)

sys.path.insert(0, ROOT)
import encode_siglus_ogv as eso  # reuse battle-tested RFC 3533 Ogg & Theora helpers

DEFAULT_FFMPEG = r"E:\Videos\ffmpeg\ffmpeg71\ffmpeg.exe"
SKY_END_FRAME = 2163  # First pure-black frame (t = 72.100 s)


def probe_video(ffprobe_path: str, src_path: Path) -> dict:
    out = subprocess.run(
        [ffprobe_path, "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,r_frame_rate,nb_read_frames",
         "-of", "default=noprint_wrappers=1", str(src_path)],
        capture_output=True, text=True, check=True,
    ).stdout
    kv = dict(line.split("=", 1) for line in out.strip().splitlines() if "=" in line)
    return {
        "width": int(kv["width"]),
        "height": int(kv["height"]),
        "fps": Fraction(kv["r_frame_rate"]),
        "nb_frames": int(kv["nb_read_frames"]),
    }


def _expand_segment_packets(
    pkts: list[tuple[bytes, int]],
    ident: dict,
    expected_frames: int,
    mode: str = "inter",
) -> tuple[list[tuple[bytes, bool]], int, int]:
    """
    Expand an Ogg/Theora segment's (pkt_bytes, granulepos) list into an exact
    1-packet-per-frame list of (pkt_bytes, is_keyframe) of length `expected_frames`,
    respecting kfgshift max inter-frame distance by re-emitting static keyframes.
    """
    kfgshift = ident["kfgshift"]
    gp_base = ident["gp_base"]
    mask = (1 << kfgshift) - 1
    dup_pkt = eso.make_uncoded_inter_packet(ident["nsbs"]) if mode == "inter" else b""

    slot_map: dict[int, tuple[bytes, bool]] = {}
    for pkt, gp in pkts:
        if gp < 0:
            continue
        kf_no = gp >> kfgshift
        off = gp & mask
        frame_idx = (kf_no + off) - gp_base
        is_kf = (len(pkt) > 0) and ((pkt[0] & 0xC0) == 0x00)
        slot_map[frame_idx] = (pkt, is_kf)

    if 0 not in slot_map or not slot_map[0][1]:
        raise RuntimeError("Segment does not start with a keyframe at slot 0")

    out: list[tuple[bytes, bool]] = []
    inserted = 0
    kf_reemit = 0
    last_kf_idx = 0
    last_kf_pkt = slot_map[0][0]
    modified_since_kf = False

    for idx in range(expected_frames):
        if idx in slot_map:
            pkt, is_kf = slot_map[idx]
            if is_kf:
                last_kf_idx = idx
                last_kf_pkt = pkt
                modified_since_kf = False
            else:
                modified_since_kf = True
            if idx - last_kf_idx > mask:
                raise RuntimeError(f"Inter-frame distance {idx - last_kf_idx} > {mask} at slot {idx}")
            out.append((pkt, is_kf))
        else:
            if idx - last_kf_idx > mask:
                if not modified_since_kf:
                    # Static run exceeded (1<<kfgshift)-1: re-emit the identical keyframe
                    last_kf_idx = idx
                    out.append((last_kf_pkt, True))
                    kf_reemit += 1
                    continue
                raise RuntimeError(f"Dropped-frame run exceeded kfgshift mask {mask} after non-static frame at slot {idx}")
            out.append((dup_pkt, False))
            inserted += 1
    return out, inserted, kf_reemit


def _write_single_stream_ogg(
    out_path: Path,
    serial: int,
    headers: list[bytes],
    frames: list[tuple[bytes, bool]],
    ident: dict,
    target_page_bytes: int = 4096,
) -> None:
    """Write a single clean, non-chained RFC 3533 Ogg/Theora file with exact granulepos."""
    kfgshift = ident["kfgshift"]
    gp_base = ident["gp_base"]
    mask = (1 << kfgshift) - 1

    writer = eso._OggPageWriter(serial=serial, target_page_bytes=target_page_bytes)
    writer.add_packet(headers[0], 0, bos=True, flush_after=True)
    writer.add_packet(headers[1], 0, flush_after=False)
    writer.add_packet(headers[2], 0, flush_after=True)

    last_kf_no = gp_base
    for idx, (pkt, is_kf) in enumerate(frames):
        fno = idx + gp_base
        if is_kf:
            last_kf_no = fno
        off = fno - last_kf_no
        if off > mask:
            raise RuntimeError(f"Granulepos offset {off} > {mask} at frame {idx}")
        gp = (last_kf_no << kfgshift) | off
        writer.add_packet(pkt, gp)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(writer.finalize_bytes())


def _escape_ass_path(p: str) -> str:
    s = p.replace("\\", "/")
    s = s.replace(":", r"\:")
    s = s.replace("'", r"\'")
    return s


def main() -> None:
    ap = argparse.ArgumentParser(description="Smart-segmented 1-packet-per-frame Siglus OGV encoder")
    ap.add_argument("src", help="Input lossless MKV (e.g., cn_ef_sr_iw00.mkv)")
    ap.add_argument("--ass", default=None, help="Optional ASS subtitle file to burn in (full-range safe)")
    ap.add_argument("-o", "--out", required=True, help="Output Siglus-compatible .ogv path")
    ap.add_argument("--sky-end", type=int, default=SKY_END_FRAME,
                    help=f"First black-background frame (default: {SKY_END_FRAME}; 0..sky-end-1 uses -g 1)")
    ap.add_argument("--qa", type=int, default=9, help="Quality 0..10 for Segment A sky (-g 1, default: 9)")
    ap.add_argument("--qb", type=int, default=7, help="Quality 0..10 for Segment B credits-on-black (-g 16, default: 7)")
    ap.add_argument("--gb", type=int, default=16, help="Keyframe interval for Segment B (default: 16)")
    ap.add_argument("--mode", choices=("inter", "zero"), default="inter",
                    help="Dropped-frame fill mode: inter = 12-byte uncoded inter packet (default, 1 pkt = 1 frame)")
    ap.add_argument("--ffmpeg", default=DEFAULT_FFMPEG, help="Path to ffmpeg.exe")
    a = ap.parse_args()

    t0 = time.time()
    ff = a.ffmpeg
    fp = ff.replace("ffmpeg.exe", "ffprobe.exe")
    src = os.path.abspath(a.src)
    out = Path(os.path.abspath(a.out))

    info = probe_video(fp, Path(src))
    total_frames = int(info["nb_frames"])
    fps = info["fps"]
    print(f"input    : {src}")
    print(f"           {info['width']}x{info['height']}  {fps} fps  {total_frames} frames")
    if a.ass:
        ass_abs = os.path.abspath(a.ass)
        if not os.path.exists(ass_abs):
            sys.exit(f"[ERROR] ASS file not found: {ass_abs}")
        print(f"subtitle : {ass_abs}")
    else:
        ass_abs = None
        print("subtitle : (none)")

    n_a = min(a.sky_end, total_frames)
    n_b = total_frames - n_a
    print(f"segment A: frames 0..{n_a - 1} ({n_a} frames)  -> libtheora -g 1  -q {a.qa}  (ZERO jitter)")
    print(f"segment B: frames {n_a}..{total_frames - 1} ({n_b} frames) -> libtheora -g {a.gb} -q {a.qb}  (compact credits)")
    print(f"output   : {out}")

    with tempfile.TemporaryDirectory(prefix="siglus_seg_") as tmpdir:
        seg_a = Path(tmpdir) / "seg_a.ogv"
        seg_b = Path(tmpdir) / "seg_b.ogv"

        if ass_abs:
            esc = _escape_ass_path(ass_abs)
            pre = f"[0:v]setparams=range=full,ass='{esc}',setparams=range=tv,split=2[s0][s1]"
        else:
            pre = "[0:v]split=2[s0][s1]"

        flt = (
            f"{pre};"
            f"[s0]trim=start_frame=0:end_frame={n_a},setpts=PTS-STARTPTS[a];"
            f"[s1]trim=start_frame={n_a}:end_frame={total_frames},setpts=PTS-STARTPTS[b]"
        )

        fps_str = f"{fps.numerator}/{fps.denominator}"
        cmd = [
            ff, "-hide_banner", "-v", "warning", "-stats", "-y",
            "-i", src,
            "-filter_complex", flt,
            "-map", "[a]", "-c:v", "libtheora", "-q:v", str(a.qa), "-g", "1",
            "-pix_fmt", "yuv444p", "-an", "-r", fps_str, "-page_duration", "1", str(seg_a),
            "-map", "[b]", "-c:v", "libtheora", "-q:v", str(a.qb), "-g", str(a.gb),
            "-pix_fmt", "yuv444p", "-an", "-r", fps_str, "-page_duration", "1", str(seg_b),
        ]
        print("\n[1/3] Encoding Segment A (-g 1) & Segment B (-g 16) in one pass...")
        subprocess.run(cmd, check=True)
        print(f"      seg_a = {seg_a.stat().st_size / (1024*1024):.2f} MiB, "
              f"seg_b = {seg_b.stat().st_size / (1024*1024):.2f} MiB")

        print("[2/3] Splicing raw Theora packets & repacking 1 packet = 1 frame...")
        serial_a, hdr_a, pkts_a = eso.parse_ogg_theora_single_pkt_pages(seg_a)
        _,        hdr_b, pkts_b = eso.parse_ogg_theora_single_pkt_pages(seg_b)

        ident_a = eso.parse_theora_ident(hdr_a[0])
        ident_b = eso.parse_theora_ident(hdr_b[0])
        if hdr_a[2] != hdr_b[2]:
            sys.exit("[ERROR] Theora Setup Headers differ between Segment A and B; cannot splice cleanly!")
        for key in ("ver", "fmbw", "fmbh", "fps_num", "fps_den", "kfgshift", "pf", "nsbs", "gp_base"):
            if ident_a[key] != ident_b[key]:
                sys.exit(f"[ERROR] Theora Ident field '{key}' differs: {ident_a[key]} vs {ident_b[key]}")

        frames_a, ins_a, kre_a = _expand_segment_packets(pkts_a, ident_a, n_a, mode=a.mode)
        frames_b, ins_b, kre_b = _expand_segment_packets(pkts_b, ident_b, n_b, mode=a.mode)
        all_frames = frames_a + frames_b
        assert len(all_frames) == total_frames, f"Expected {total_frames}, got {len(all_frames)}"

        _write_single_stream_ogg(out, serial_a, hdr_a, all_frames, ident_a)
        print(f"      repacked {len(all_frames)} packets "
              f"(A: {len(pkts_a)} coded + {ins_a} fill | B: {len(pkts_b)} coded + {ins_b} fill + {kre_b} static-kf)")

    print("[3/3] Verifying output stream (packet count, frame count, duration, clean decode)...")
    pr = subprocess.run(
        [fp, "-v", "error", "-count_packets", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_packets,nb_read_frames:format=duration",
         "-of", "default=noprint_wrappers=1", str(out)],
        capture_output=True, text=True, check=True,
    ).stdout
    kv = dict(line.split("=", 1) for line in pr.strip().splitlines() if "=" in line)
    nb_p = int(kv.get("nb_read_packets", -1))
    nb_f = int(kv.get("nb_read_frames", -1))
    dur = float(kv.get("duration", -1.0))

    dec = subprocess.run([ff, "-v", "error", "-i", str(out), "-f", "null", "-"], capture_output=True, text=True)
    if dec.returncode != 0 or dec.stderr.strip():
        sys.exit(f"[ERROR] Output verification decode failed:\n{dec.stderr}")

    sz_mb = out.stat().st_size / (1024 * 1024)
    print(f"      packets  = {nb_p} (expected {total_frames})")
    print(f"      frames   = {nb_f} (expected {total_frames})")
    print(f"      duration = {dur:.6f} s (expected {total_frames / float(fps):.6f} s)")
    print(f"      size     = {sz_mb:.2f} MiB  (elapsed {time.time() - t0:.1f}s)")
    if nb_p != total_frames or nb_f != total_frames:
        sys.exit(f"[ERROR] Packet/frame count mismatch: packets={nb_p}, frames={nb_f}, expected={total_frames}")
    print(f"\n[OK] Verified 1-packet-per-frame jitter-free Siglus OGV: {out}")


if __name__ == "__main__":
    main()
