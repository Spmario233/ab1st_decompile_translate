#!/usr/bin/env python3
"""
Pack GameInstaller stub.exe + repository binary/ directory into a single
self-extracting installer executable (ABPK v1 format).
"""

import argparse
import os
import struct
import sys
import time
import zlib
from pathlib import Path

ABPK_MAGIC = b"AB1STPK1"
ABPK_VERSION = 1
METHOD_STORE = 0
METHOD_DEFLATE = 1

FOOTER_STRUCT = struct.Struct("<8sIIQQQQII")  # 56 bytes
RECORD_STRUCT = struct.Struct("<QQQIHH")     # 32 bytes

PRECOMPRESSED_EXTS = {
    ".mp3", ".mp4", ".m4a", ".aac", ".ogg", ".opus", ".flac",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".omv",
    ".zip", ".7z", ".rar", ".gz", ".xz", ".bz2", ".zst",
}

UNINSTALLER_REL_PATH = "Uninstall_CHS.exe"

REQUIRED_REL_PATHS = [
    "GameLauncher.exe",
    "1st_beat/SiglusMovieFF.resources.txt",
    "1st_beat/SiglusEngine_CHS_RECOMPILE.exe",
    "1st_beat/SiglusMovieFF.dll",
    "1st_beat/Scene.pck.recompile",
    "1st_beat/Gameexe.dat.recompile",
]


def collect_files(binary_dir: Path) -> list[tuple[str, Path]]:
    items: list[tuple[str, Path]] = []
    for root, dirs, files in os.walk(binary_dir):
        dirs.sort()
        files.sort()
        for name in files:
            full = Path(root) / name
            rel = full.relative_to(binary_dir).as_posix()
            items.append((rel, full))
    items.sort(key=lambda x: x[0].lower())
    return items


def compress_raw_deflate(data: bytes, level: int = 6) -> bytes:
    co = zlib.compressobj(level=level, method=zlib.DEFLATED, wbits=-15)
    return co.compress(data) + co.flush()


def pack_installer(
    stub_path: Path,
    uninstaller_path: Path,
    binary_dir: Path,
    output_path: Path,
    level: int = 6,
) -> None:
    t0 = time.time()

    if not stub_path.is_file():
        raise FileNotFoundError(f"Stub executable not found: {stub_path}")
    if not uninstaller_path.is_file():
        raise FileNotFoundError(f"Uninstaller executable not found: {uninstaller_path}")
    if not binary_dir.is_dir():
        raise FileNotFoundError(f"Binary directory not found: {binary_dir}")

    files = collect_files(binary_dir)
    if not files:
        raise RuntimeError(f"Binary directory is empty: {binary_dir}")

    # Inject built uninstaller into the packed archive as Uninstall_CHS.exe
    files = [(rel, p) for rel, p in files if rel.lower() != UNINSTALLER_REL_PATH.lower()]
    files.append((UNINSTALLER_REL_PATH, uninstaller_path))
    files.sort(key=lambda x: x[0].lower())

    rel_lower = {rel.lower() for rel, _ in files}
    missing_req = [req for req in REQUIRED_REL_PATHS if req.lower() not in rel_lower]
    if missing_req:
        raise RuntimeError(
            "binary/ 缺少关键汉化补丁文件，请先运行 compile_scene.bat / compile_exe.bat / compile_launcher.bat：\n  - "
            + "\n  - ".join(missing_req)
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")

    stub_bytes = stub_path.read_bytes()
    payload_offset = len(stub_bytes)

    index_chunks: list[bytes] = []
    total_raw_bytes = 0
    total_comp_bytes = 0
    stored_count = 0
    deflated_count = 0

    print(f"[pack] Stub:   {stub_path} ({payload_offset / 1024:.1f} KB)")
    print(f"[pack] Uninst: {uninstaller_path} ({uninstaller_path.stat().st_size / 1024:.1f} KB)")
    print(f"[pack] Source: {binary_dir} ({len(files)} files incl. {UNINSTALLER_REL_PATH})")
    print(f"[pack] Output: {output_path}")

    with open(tmp_path, "wb") as out:
        out.write(stub_bytes)
        rel_data_offset = 0

        for idx, (rel_path, full_path) in enumerate(files, 1):
            raw_size = full_path.stat().st_size
            ext = full_path.suffix.lower()
            path_utf8 = rel_path.encode("utf-8")
            if len(path_utf8) > 65535:
                raise RuntimeError(f"Relative path too long: {rel_path}")

            if ext in PRECOMPRESSED_EXTS or raw_size == 0:
                # Stream directly to avoid loading large media files into RAM.
                crc = 0
                with open(full_path, "rb") as src:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        crc = zlib.crc32(chunk, crc)
                        out.write(chunk)
                crc &= 0xFFFFFFFF
                method = METHOD_STORE
                comp_size = raw_size
                stored_count += 1
            else:
                raw_data = full_path.read_bytes()
                crc = zlib.crc32(raw_data) & 0xFFFFFFFF
                comp_data = compress_raw_deflate(raw_data, level=level)
                if len(comp_data) < int(raw_size * 0.98):
                    out.write(comp_data)
                    method = METHOD_DEFLATE
                    comp_size = len(comp_data)
                    deflated_count += 1
                else:
                    out.write(raw_data)
                    method = METHOD_STORE
                    comp_size = raw_size
                    stored_count += 1

            rec = RECORD_STRUCT.pack(
                rel_data_offset,
                comp_size,
                raw_size,
                crc,
                method,
                len(path_utf8),
            )
            index_chunks.append(rec + path_utf8)

            rel_data_offset += comp_size
            total_raw_bytes += raw_size
            total_comp_bytes += comp_size

            if idx % 50 == 0 or idx == len(files):
                print(
                    f"[pack] Progress: {idx}/{len(files)} files "
                    f"({total_comp_bytes / 1048576:.1f} MB / {total_raw_bytes / 1048576:.1f} MB raw)"
                )

        index_blob = b"".join(index_chunks)
        index_offset = out.tell()
        index_size = len(index_blob)
        index_crc = zlib.crc32(index_blob) & 0xFFFFFFFF
        out.write(index_blob)

        footer = FOOTER_STRUCT.pack(
            ABPK_MAGIC,
            ABPK_VERSION,
            len(files),
            payload_offset,
            index_offset,
            index_size,
            total_raw_bytes,
            index_crc,
            0,
        )
        out.write(footer)
        final_size = out.tell()

    os.replace(tmp_path, output_path)
    elapsed = time.time() - t0
    saved_mb = (total_raw_bytes - total_comp_bytes) / 1048576.0
    print(
        f"[pack] Done in {elapsed:.2f}s | "
        f"Files: {len(files)} (deflate={deflated_count}, store={stored_count}) | "
        f"Raw: {total_raw_bytes / 1048576:.2f} MB -> EXE: {final_size / 1048576:.2f} MB "
        f"(saved {saved_mb:.2f} MB)"
    )


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    repo_root = script_dir.parent

    parser = argparse.ArgumentParser(description="Pack Angel Beats! -1st beat- CHS Installer SFX.")
    parser.add_argument("--stub", type=Path, default=script_dir / "build" / "stub.exe")
    parser.add_argument("--uninstaller", type=Path, default=script_dir / "build" / "uninstaller.exe")
    parser.add_argument("--binary", type=Path, default=repo_root / "binary")
    parser.add_argument(
        "--output",
        type=Path,
        default=script_dir / "dist" / "AngelBeats_1st_beat_CHS_Setup.exe",
    )
    parser.add_argument("--level", type=int, default=6, choices=range(1, 10))
    args = parser.parse_args()

    try:
        pack_installer(args.stub, args.uninstaller, args.binary, args.output, level=args.level)
        return 0
    except Exception as exc:
        print(f"[pack] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
