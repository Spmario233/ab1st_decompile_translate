# 从 siglus-ssu (v0.5.9, Unlicense) 中摘取的最小化 DBS 编译模块
# 仅保留将官方格式 CSV 编译为 SiglusEngine .dbs 数据库文件所需的纯 Python 逻辑，
# 用于固化在 GameLauncher 中，避免受外部 siglus-ssu 版本更新及接口变动影响。

import csv
import os
import re
import struct
import sys
import tempfile
from pathlib import Path

DBS_XOR32_CODE = 0x89F4622D
DBS_XOR32_CODE_A = 0x7190C70E
DBS_XOR32_CODE_B = 0x499BF135
DBS_MAP_WIDTH = 16
DBS_TILE_WIDTH = 5
DBS_TILE_HEIGHT = 5
DBS_TILE = bytes(
    [
        255, 0, 0, 255, 255,
        0, 0, 255, 255, 0,
        255, 255, 255, 0, 255,
        0, 0, 255, 0, 0,
        0, 0, 0, 255, 255,
    ]
)

_MSVCRT_MULTIPLIER = 214013
_MSVCRT_INCREMENT = 2531011
_MSVCRT_RAND_STATE = 1


def reset_msvcrt_rand(seed: int = 1) -> None:
    global _MSVCRT_RAND_STATE
    _MSVCRT_RAND_STATE = int(seed) & 0xFFFFFFFF


def _msvcrt_rand_byte() -> int:
    global _MSVCRT_RAND_STATE
    _MSVCRT_RAND_STATE = (
        _MSVCRT_RAND_STATE * _MSVCRT_MULTIPLIER + _MSVCRT_INCREMENT
    ) & 0xFFFFFFFF
    return ((_MSVCRT_RAND_STATE >> 16) & 0x7FFF) & 0xFF


def _xor_cycle_inplace(b: bytearray, code: bytes, st: int = 0) -> None:
    if not code:
        return
    n = len(code)
    for i in range(len(b)):
        b[i] ^= code[(st + i) % n]


def _xor32_inplace(barr: bytearray, code: int) -> None:
    if not barr:
        return
    n = (len(barr) // 4) * 4
    code = int(code) & 0xFFFFFFFF
    words = memoryview(barr).cast("B")[:n].cast("I")
    code = int.from_bytes(struct.pack("<I", code), sys.byteorder)
    for i in range(len(words)):
        words[i] ^= code


def _dbs_plane_xor_merge(data: bytes) -> bytes | None:
    size = len(data)
    yl = size // (DBS_MAP_WIDTH * 4)
    if yl <= 0:
        return None
    codes = b"".join(
        struct.pack(
            "<I",
            DBS_XOR32_CODE_A
            if DBS_TILE[y * DBS_TILE_WIDTH + x % DBS_TILE_WIDTH] >= 128
            else DBS_XOR32_CODE_B,
        )
        for y in range(DBS_TILE_HEIGHT)
        for x in range(DBS_MAP_WIDTH)
    )
    dst = bytearray(data)
    _xor_cycle_inplace(dst, codes, 0)
    end = yl * DBS_MAP_WIDTH * 4
    dst[end:] = b"\0" * (size - end)
    return bytes(dst)


def _lzss_matches(src: bytes, window_size: int, max_match_len: int):
    src_cnt = len(src)
    root = window_size
    unused = window_size + 1
    parent = [unused] * (window_size + 2)
    sml = [unused] * (window_size + 2)
    big = [unused] * (window_size + 2)
    parent[0] = root
    parent[root] = 0
    big[root] = 0
    heads = [src[0]] * window_size
    offsets = [0] * window_size
    src_index = 0
    window_top = 0
    match_size = 0
    match_target = 0
    while src_index < src_cnt:
        yield src_index, match_size, window_top, match_target
        replace_cnt = match_size or 1
        for step in range(replace_cnt):
            src_index += 1
            window_top = (window_top + 1) % window_size
            node_parent = parent[window_top]
            if node_parent != unused:
                if big[window_top] == unused:
                    following = sml[window_top]
                elif sml[window_top] == unused:
                    following = big[window_top]
                else:
                    predecessor = sml[window_top]
                    while big[predecessor] != unused:
                        predecessor = big[predecessor]
                    predecessor_parent = parent[predecessor]
                    following = sml[predecessor]
                    parent[following] = predecessor_parent
                    if big[predecessor_parent] == predecessor:
                        big[predecessor_parent] = following
                    else:
                        sml[predecessor_parent] = following
                    if sml[node_parent] == window_top:
                        sml[node_parent] = predecessor
                    else:
                        big[node_parent] = predecessor
                    parent[predecessor] = node_parent
                    sml[predecessor] = sml[window_top]
                    big[predecessor] = big[window_top]
                    parent[sml[window_top]] = predecessor
                    parent[big[window_top]] = predecessor
                    parent[window_top] = unused
                    node_parent = unused
                if node_parent != unused:
                    parent[following] = node_parent
                    if big[node_parent] == window_top:
                        big[node_parent] = following
                    else:
                        sml[node_parent] = following
                    parent[window_top] = unused
            match_size = 0
            src_left = src_cnt - src_index
            if src_left == 0:
                break
            matching_loop_cnt = max_match_len
            if matching_loop_cnt > src_left:
                matching_loop_cnt = src_left
            target = big[root]
            offsets[window_top] = src_index
            first = src[src_index]
            heads[window_top] = first
            prefix_len = 1 if step + 1 == replace_cnt else matching_loop_cnt
            prefix = src[src_index : src_index + prefix_len] if prefix_len > 1 else None
            while True:
                if prefix_len == 1:
                    result = first - heads[target]
                else:
                    other = offsets[target]
                    other_prefix = src[other : other + prefix_len]
                    if prefix > other_prefix:
                        result = 1
                    elif prefix < other_prefix:
                        result = -1
                    else:
                        result = 0
                if result == 0:
                    other = offsets[target]
                    matched = prefix_len
                    while matched < matching_loop_cnt:
                        result = src[src_index + matched] - src[other + matched]
                        if result:
                            break
                        matched += 1
                    match_size = matched
                    match_target = target
                    if matched == matching_loop_cnt:
                        node_parent = parent[target]
                        if sml[node_parent] == target:
                            sml[node_parent] = window_top
                        else:
                            big[node_parent] = window_top
                        parent[window_top] = node_parent
                        sml[window_top] = sml[target]
                        big[window_top] = big[target]
                        parent[sml[target]] = window_top
                        parent[big[target]] = window_top
                        parent[target] = unused
                        break
                    prefix_len = matched + 1
                    prefix = src[src_index : src_index + prefix_len]
                children = big if result >= 0 else sml
                child = children[target]
                if child == unused:
                    children[target] = window_top
                    parent[window_top] = target
                    big[window_top] = unused
                    sml[window_top] = unused
                    break
                target = child


def _lzss_pack(src: bytes, suppress_empty_tail_group: bool = False) -> bytes:
    if not src:
        return b""
    if len(src) > 0xFFFFFFFF:
        raise ValueError("LZSS source size exceeds 32 bits")
    index_bits = 12
    break_even = 1
    length_bits = 16 - index_bits
    look_ahead = (1 << length_bits) + break_even
    window_size = 1 << index_bits
    pack_buf = bytearray(b"\0" * 8)
    pack_data = bytearray(1 + (3 * 8))
    pack_bit_count = 0
    pack_data_count = 1
    bit_mask = (1, 2, 4, 8, 16, 32, 64, 128)
    for src_index, match_size, window_top, match_target in _lzss_matches(
        src, window_size, look_ahead
    ):
        if match_size <= break_even:
            pack_data[0] |= bit_mask[pack_bit_count]
            pack_data[pack_data_count] = src[src_index]
            pack_data_count += 1
        else:
            tok = ((window_top - match_target) % window_size) << length_bits
            tok |= match_size - break_even - 1
            pack_data[pack_data_count : pack_data_count + 2] = tok.to_bytes(2, "little")
            pack_data_count += 2
        pack_bit_count += 1
        if pack_bit_count == 8:
            pack_buf.extend(pack_data[:pack_data_count])
            pack_bit_count = 0
            pack_data_count = 1
            pack_data[0] = 0
    if pack_data_count > 1 or (pack_data_count == 1 and not suppress_empty_tail_group):
        pack_buf.extend(pack_data[:pack_data_count])
    if len(pack_buf) > 0xFFFFFFFF:
        raise ValueError("LZSS packed size exceeds 32 bits")
    struct.pack_into("<II", pack_buf, 0, len(pack_buf), len(src))
    return bytes(pack_buf)


def _wtoi_prefix(s, *, call_location=None):
    if s is None:
        return None
    m = re.match(r"^[\s]*([+-]?\d+)", str(s))
    if not m:
        return None
    try:
        value = int(m.group(1), 10)
    except ValueError:
        value = None
    if call_location is not None and (
        value is None or not -(1 << 31) <= value < 1 << 31
    ):
        path, line, column = call_location
        raise ValueError(
            f"{path}:{line}:{column}: call number must fit a signed 32-bit integer"
        )
    return value


def _read_official_csv(csv_path: str):
    csv.field_size_limit(2**31 - 1)
    with open(csv_path, mode="r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, strict=True)
        rows = []
        row_lines = []
        while True:
            line_no = reader.line_num + 1
            try:
                row = next(reader)
            except StopIteration:
                break
            except csv.Error as exc:
                raise ValueError(
                    f"{csv_path}:{line_no}: CSV parse error: {exc}"
                ) from exc
            rows.append(row)
            row_lines.append(line_no)
    datano_i = None
    datatype_i = None
    for i, row in enumerate(rows):
        if not row:
            continue
        k = (row[0] or "").strip().upper()
        if k == "#DATANO" and datano_i is None:
            datano_i = i
        if k == "#DATATYPE" and datatype_i is None:
            datatype_i = i
        if datano_i is not None and datatype_i is not None:
            break
    if datano_i is None:
        raise ValueError("#DATANO not found")
    if datatype_i is None:
        raise ValueError("#DATATYPE not found")
    datano_row = rows[datano_i]
    datatype_row = rows[datatype_i]
    max_cols = max(len(datano_row), len(datatype_row))
    col_specs = []
    for ci in range(1, max_cols):
        call_no = _wtoi_prefix(
            datano_row[ci] if ci < len(datano_row) else "",
            call_location=(csv_path, row_lines[datano_i], ci + 1),
        )
        if call_no is None:
            continue
        t = (datatype_row[ci] if ci < len(datatype_row) else "").strip().upper()
        if t == "S":
            dt = 83
        elif t == "V":
            dt = 86
        else:
            raise ValueError(f"invalid datatype for call number {int(call_no)}: {t!r}")
        col_specs.append((ci, int(call_no), int(dt)))
    if not col_specs:
        raise ValueError("no columns found in #DATANO/#DATATYPE")
    data_rows = []
    data_lines = []
    row_calls = []
    for i, row in enumerate(rows[datatype_i + 1 :], datatype_i + 1):
        if not row:
            continue
        row_call = _wtoi_prefix(row[0], call_location=(csv_path, row_lines[i], 1))
        if row_call is None:
            continue
        if len(row) > max_cols:
            raise ValueError(
                f"{csv_path}:{row_lines[i]}:{max_cols + 1}: "
                f"CSV row has {len(row)} fields, expected at most {max_cols}"
            )
        row_calls.append(int(row_call))
        data_rows.append(row)
        data_lines.append(row_lines[i])
    return col_specs, row_calls, data_rows, data_lines


def _dbs_encode_text(m_type: int, text: str) -> bytes:
    s = "" if text is None else str(text)
    if int(m_type) == 0:
        return s.encode("cp932") + b"\x00"
    return s.encode("utf-16le") + b"\x00\x00"


def _dbs_pack(m_type: int, expanded: bytes) -> bytes:
    merged = _dbs_plane_xor_merge(expanded)
    if merged is None:
        raise ValueError("dbs expanded data too small to pack")
    packed = bytearray(_lzss_pack(merged))
    _xor32_inplace(packed, DBS_XOR32_CODE)
    return struct.pack("<i", int(m_type)) + bytes(packed)


def build_dbs_from_csv(csv_path: str, *, m_type: int = 1) -> bytes:
    col_specs, row_calls, data_rows, data_lines = _read_official_csv(csv_path)
    row_cnt = len(row_calls)
    col_cnt = len(col_specs)
    row_ofs = 28
    col_ofs = row_ofs + row_cnt * 4
    data_ofs = col_ofs + col_cnt * 8
    str_ofs = data_ofs + row_cnt * col_cnt * 4
    prefix = bytearray(str_ofs)
    str_blob = bytearray()
    struct.pack_into(
        "<7i", prefix, 0, 0, row_cnt, col_cnt, row_ofs, col_ofs, data_ofs, str_ofs
    )
    for i, call_no in enumerate(row_calls):
        struct.pack_into("<i", prefix, row_ofs + i * 4, int(call_no))
    for i, (_csv_idx, call_no, dt) in enumerate(col_specs):
        struct.pack_into("<2i", prefix, col_ofs + i * 8, int(call_no), int(dt))
    for r in range(row_cnt):
        row = data_rows[r]
        base = data_ofs + (r * col_cnt * 4)
        for c in range(col_cnt):
            csv_idx, call_no, dt = col_specs[c]
            cell = row[csv_idx] if csv_idx < len(row) else ""
            if dt == 83:
                ofs = len(str_blob)
                try:
                    encoded = _dbs_encode_text(m_type, cell)
                except UnicodeEncodeError as exc:
                    line_no = data_lines[r]
                    raise ValueError(
                        f"{csv_path}:{line_no}:{csv_idx + 1}: "
                        f"cannot encode value for call {call_no}: "
                        f"{cell[exc.start : exc.end]!r}"
                    ) from exc
                str_blob.extend(encoded)
                struct.pack_into("<I", prefix, base + c * 4, int(ofs))
            else:
                v = _wtoi_prefix(cell)
                if v is None:
                    v = 0
                struct.pack_into("<I", prefix, base + c * 4, int(v) & 0xFFFFFFFF)
    data_size = str_ofs + len(str_blob)
    struct.pack_into("<i", prefix, 0, int(data_size))
    expanded = bytes(prefix) + bytes(str_blob)
    align = int(DBS_MAP_WIDTH * 4)
    padded_size = (len(expanded) + (align - 1)) // align * align
    dst = bytearray(padded_size)
    dst[: len(expanded)] = expanded
    if padded_size > len(expanded):
        st = len(expanded) + 1
        if st < padded_size:
            for i in range(st, padded_size):
                dst[i] = _msvcrt_rand_byte()
    return _dbs_pack(int(m_type), bytes(dst))


def create_one_dbs_from_csv(
    csv_path: str, out_dbs_path: str, *, m_type: int = 1
) -> None:
    data = build_dbs_from_csv(str(csv_path), m_type=m_type)
    out_path = Path(out_dbs_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp_", suffix=".dbs", dir=str(out_path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_name, out_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
