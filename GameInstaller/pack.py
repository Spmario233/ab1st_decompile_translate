#!/usr/bin/env python3
"""
Pack GameInstaller stub.exe + repository binary/ directory into a single
self-extracting installer executable (ABPK v2 format, AES-256-CTR encrypted
using SHA-256 of the original game's 1st_beat/bgm/Treasure.ogg).
"""

import argparse
import ctypes
import hashlib
import os
import struct
import sys
import time
import zlib
from pathlib import Path

ABPK_MAGIC = b"AB1STPK2"
ABPK_VERSION = 2
FOOTER_FLAG_ENCRYPTED = 0x00000001

METHOD_STORE = 0
METHOD_DEFLATE = 1
METHOD_FLAG_ENCRYPTED = 0x0100

FOOTER_STRUCT = struct.Struct("<8sIIQQQQII16s")  # 72 bytes
RECORD_STRUCT = struct.Struct("<QQQIHH")        # 32 bytes

PRECOMPRESSED_EXTS = {
    ".mp3", ".mp4", ".m4a", ".aac", ".ogg", ".opus", ".flac",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".omv",
    ".zip", ".7z", ".rar", ".gz", ".xz", ".bz2", ".zst",
}

UNINSTALLER_REL_PATH = "Uninstall_CHS.exe"

# Kept unencrypted so the installer can scan/verify the game directory before unlocking the payload.
PLAINTEXT_REL_PATHS = {
    "1st_beat/siglusmovieff.resources.txt",
}

REQUIRED_REL_PATHS = [
    "GameLauncher.exe",
    "1st_beat/SiglusMovieFF.resources.txt",
    "1st_beat/SiglusEngine_CHS_RECOMPILE.exe",
    "1st_beat/SiglusMovieFF.dll",
    "1st_beat/Scene.pck.recompile",
    "1st_beat/Gameexe.dat.recompile",
]


def compute_file_sha256(path: Path) -> bytes:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.digest()


def derive_key_verify_tag(master_key: bytes) -> bytes:
    return hashlib.sha256(b"ABPK2-KEY-VERIFY\x00" + master_key).digest()[:16]


def derive_entry_ctr_iv(master_key: bytes, entry_index: int, rel_path_utf8: bytes) -> bytes:
    return hashlib.sha256(
        b"ABPK2-ENTRY-IV\x00" + master_key + struct.pack("<I", entry_index) + rel_path_utf8
    ).digest()[:16]


class _WindowsBcryptAesEcb:
    """Zero-dependency AES-256-ECB primitive via Windows built-in bcrypt.dll."""

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("AES-256 requires a 32-byte key")
        if os.name != "nt":
            raise RuntimeError("ABPK v2 packing uses Windows CNG (bcrypt.dll) and must run on Windows")

        bcrypt = ctypes.WinDLL("bcrypt.dll")
        self._bcrypt = bcrypt

        bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong
        ]
        bcrypt.BCryptOpenAlgorithmProvider.restype = ctypes.c_long

        bcrypt.BCryptSetProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong
        ]
        bcrypt.BCryptSetProperty.restype = ctypes.c_long

        bcrypt.BCryptGetProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong
        ]
        bcrypt.BCryptGetProperty.restype = ctypes.c_long

        bcrypt.BCryptGenerateSymmetricKey.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_ulong,
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong
        ]
        bcrypt.BCryptGenerateSymmetricKey.restype = ctypes.c_long

        bcrypt.BCryptEncrypt.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong
        ]
        bcrypt.BCryptEncrypt.restype = ctypes.c_long

        bcrypt.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
        bcrypt.BCryptDestroyKey.restype = ctypes.c_long

        bcrypt.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        bcrypt.BCryptCloseAlgorithmProvider.restype = ctypes.c_long

        self._h_alg = ctypes.c_void_p()
        self._h_key = ctypes.c_void_p()
        self._key_obj = None

        st = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(self._h_alg), "AES", None, 0)
        if st < 0:
            raise OSError(f"BCryptOpenAlgorithmProvider(AES) failed: 0x{st & 0xFFFFFFFF:08X}")

        mode_buf = ctypes.create_unicode_buffer("ChainingModeECB")
        st = bcrypt.BCryptSetProperty(
            self._h_alg, "ChainingMode", mode_buf, ctypes.sizeof(mode_buf), 0
        )
        if st < 0:
            self.close()
            raise OSError(f"BCryptSetProperty(ChainingModeECB) failed: 0x{st & 0xFFFFFFFF:08X}")

        obj_len = ctypes.c_ulong(0)
        cb_data = ctypes.c_ulong(0)
        st = bcrypt.BCryptGetProperty(
            self._h_alg, "ObjectLength", ctypes.byref(obj_len), ctypes.sizeof(obj_len),
            ctypes.byref(cb_data), 0
        )
        if st < 0 or obj_len.value == 0:
            self.close()
            raise OSError(f"BCryptGetProperty(ObjectLength) failed: 0x{st & 0xFFFFFFFF:08X}")

        self._key_obj = (ctypes.c_ubyte * obj_len.value)()
        key_buf = (ctypes.c_ubyte * len(key)).from_buffer_copy(key)
        st = bcrypt.BCryptGenerateSymmetricKey(
            self._h_alg, ctypes.byref(self._h_key),
            self._key_obj, obj_len.value,
            key_buf, len(key), 0
        )
        if st < 0:
            self.close()
            raise OSError(f"BCryptGenerateSymmetricKey failed: 0x{st & 0xFFFFFFFF:08X}")

    def encrypt_blocks(self, blocks_bytes: bytes | bytearray) -> bytes:
        n = len(blocks_bytes)
        if n == 0:
            return b""
        if (n & 15) != 0:
            raise ValueError("ECB input must be a multiple of 16 bytes")
        if isinstance(blocks_bytes, bytearray):
            in_buf = (ctypes.c_ubyte * n).from_buffer(blocks_bytes)
        else:
            in_buf = (ctypes.c_ubyte * n).from_buffer_copy(blocks_bytes)
        out_buf = (ctypes.c_ubyte * n)()
        cb_res = ctypes.c_ulong(0)
        st = self._bcrypt.BCryptEncrypt(
            self._h_key, in_buf, n, None, None, 0, out_buf, n, ctypes.byref(cb_res), 0
        )
        if st < 0 or cb_res.value != n:
            raise OSError(f"BCryptEncrypt failed: 0x{st & 0xFFFFFFFF:08X}")
        return bytes(out_buf)

    def close(self) -> None:
        if getattr(self, "_h_key", None) and self._h_key.value:
            self._bcrypt.BCryptDestroyKey(self._h_key)
            self._h_key = ctypes.c_void_p()
        if getattr(self, "_h_alg", None) and self._h_alg.value:
            self._bcrypt.BCryptCloseAlgorithmProvider(self._h_alg, 0)
            self._h_alg = ctypes.c_void_p()
        self._key_obj = None

    def __enter__(self) -> "_WindowsBcryptAesEcb":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class Aes256CtrStream:
    """Streaming AES-256-CTR matching C++ Aes256CtrStream byte-for-byte."""

    def __init__(self, ecb: _WindowsBcryptAesEcb, iv: bytes) -> None:
        if len(iv) != 16:
            raise ValueError("IV must be 16 bytes")
        self._ecb = ecb
        self._nonce = iv[:8]
        self._counter = int.from_bytes(iv[8:16], "little")
        self._ks_rem = b""

    def process(self, data: bytes) -> bytes:
        n = len(data)
        if n == 0:
            return b""

        need = n - len(self._ks_rem)
        if need <= 0:
            ks = self._ks_rem[:n]
            self._ks_rem = self._ks_rem[n:]
        else:
            blocks = (need + 15) // 16
            ctr_buf = bytearray(blocks * 16)
            nonce = self._nonce
            counter = self._counter
            pack_u64 = struct.Struct("<Q").pack_into
            for b in range(blocks):
                off = b * 16
                ctr_buf[off:off + 8] = nonce
                pack_u64(ctr_buf, off + 8, counter)
                counter = (counter + 1) & 0xFFFFFFFFFFFFFFFF
            self._counter = counter
            gen = self._ecb.encrypt_blocks(ctr_buf)
            ks_all = self._ks_rem + gen
            ks = ks_all[:n]
            self._ks_rem = ks_all[n:]

        xored = int.from_bytes(data, "little") ^ int.from_bytes(ks, "little")
        return xored.to_bytes(n, "little")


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
    key_file_path: Path,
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
    if not key_file_path.is_file():
        raise FileNotFoundError(
            f"Original game key file (1st_beat/bgm/Treasure.ogg) not found: {key_file_path}\n"
            f"Pass --key-file <path-to-Treasure.ogg> if your original game is in another location."
        )

    master_key = compute_file_sha256(key_file_path)
    key_verify = derive_key_verify_tag(master_key)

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
    encrypted_count = 0

    print(f"[pack] Stub:    {stub_path} ({payload_offset / 1024:.1f} KB)")
    print(f"[pack] Uninst:  {uninstaller_path} ({uninstaller_path.stat().st_size / 1024:.1f} KB)")
    print(f"[pack] KeyFile: {key_file_path} (SHA-256: {master_key.hex()[:16]}...)")
    print(f"[pack] Source:  {binary_dir} ({len(files)} files incl. {UNINSTALLER_REL_PATH})")
    print(f"[pack] Output:  {output_path}")

    with _WindowsBcryptAesEcb(master_key) as ecb, open(tmp_path, "wb") as out:
        out.write(stub_bytes)
        rel_data_offset = 0

        for idx0, (rel_path, full_path) in enumerate(files):
            raw_size = full_path.stat().st_size
            ext = full_path.suffix.lower()
            path_utf8 = rel_path.encode("utf-8")
            if len(path_utf8) > 65535:
                raise RuntimeError(f"Relative path too long: {rel_path}")

            encrypt_entry = rel_path.lower() not in PLAINTEXT_REL_PATHS
            cipher = None
            if encrypt_entry:
                iv = derive_entry_ctr_iv(master_key, idx0, path_utf8)
                cipher = Aes256CtrStream(ecb, iv)
                encrypted_count += 1

            if ext in PRECOMPRESSED_EXTS or raw_size == 0:
                # Stream directly to avoid loading large media files into RAM.
                crc = 0
                with open(full_path, "rb") as src:
                    while True:
                        chunk = src.read(256 * 1024)
                        if not chunk:
                            break
                        crc = zlib.crc32(chunk, crc)
                        out.write(cipher.process(chunk) if cipher else chunk)
                crc &= 0xFFFFFFFF
                method = METHOD_STORE
                comp_size = raw_size
                stored_count += 1
            else:
                raw_data = full_path.read_bytes()
                crc = zlib.crc32(raw_data) & 0xFFFFFFFF
                comp_data = compress_raw_deflate(raw_data, level=level)
                if len(comp_data) < int(raw_size * 0.98):
                    payload_bytes = comp_data
                    method = METHOD_DEFLATE
                    comp_size = len(comp_data)
                    deflated_count += 1
                else:
                    payload_bytes = raw_data
                    method = METHOD_STORE
                    comp_size = raw_size
                    stored_count += 1

                if cipher:
                    # Encrypt in 256 KB slices to keep temporary buffers small.
                    mv = memoryview(payload_bytes)
                    for off in range(0, len(payload_bytes), 256 * 1024):
                        out.write(cipher.process(bytes(mv[off:off + 256 * 1024])))
                else:
                    out.write(payload_bytes)

            if encrypt_entry:
                method |= METHOD_FLAG_ENCRYPTED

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

            idx = idx0 + 1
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
            FOOTER_FLAG_ENCRYPTED,
            key_verify,
        )
        out.write(footer)
        final_size = out.tell()

    os.replace(tmp_path, output_path)
    elapsed = time.time() - t0
    saved_mb = (total_raw_bytes - total_comp_bytes) / 1048576.0
    print(
        f"[pack] Done in {elapsed:.2f}s | "
        f"Files: {len(files)} (deflate={deflated_count}, store={stored_count}, encrypted={encrypted_count}) | "
        f"Raw: {total_raw_bytes / 1048576:.2f} MB -> EXE: {final_size / 1048576:.2f} MB "
        f"(saved {saved_mb:.2f} MB)"
    )


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    repo_root = script_dir.parent
    default_key_file = repo_root.parent / "binary" / "1st_beat" / "bgm" / "Treasure.ogg"

    parser = argparse.ArgumentParser(description="Pack Angel Beats! -1st beat- CHS Installer SFX (ABPK v2).")
    parser.add_argument("--stub", type=Path, default=script_dir / "build" / "stub.exe")
    parser.add_argument("--uninstaller", type=Path, default=script_dir / "build" / "uninstaller.exe")
    parser.add_argument("--binary", type=Path, default=repo_root / "binary")
    parser.add_argument("--key-file", type=Path, default=default_key_file)
    parser.add_argument(
        "--output",
        type=Path,
        default=script_dir / "dist" / "AngelBeats_1st_beat_CHS_Setup.exe",
    )
    parser.add_argument("--level", type=int, default=6, choices=range(1, 10))
    args = parser.parse_args()

    try:
        pack_installer(
            args.stub,
            args.uninstaller,
            args.binary,
            args.key_file,
            args.output,
            level=args.level,
        )
        return 0
    except Exception as exc:
        print(f"[pack] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
