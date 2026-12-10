# -*- coding: utf-8 -*-
"""
SiglusEngine exe 汉化译文导入脚本 (v2)

用法:
    python import_strings.py <exe路径> <译文文件路径> [新exe输出路径]

译文文件由 export_strings.py (v2) 生成, 格式为每条三行:
    #@<偏移>|<区域>|...|cap <容量上限>
    原文(对照)
    译文(由您填写; 留空表示不修改)

导入规则:
    1. rdata(普通文本池): 按偏移直接替换。译文可短于原文(不足补0), 不可超长。
    2. rsrc(对话框资源): 按 资源id|item序号|字段 定位, 修改 DLGTEMPLATE 中
       对应控件文本, 重新序列化整个对话框模板(重新计算 DWORD 对齐),
       然后更新 .rsrc 资源表(该资源 Size 与后续所有资源 data_rva)并搬移数据。
       译文长度不限(可不等长), 安全。
    3. 生成新的 exe 文件。
"""

import sys
import struct

try:
    import dlgtemplate
except ImportError:
    sys.path.insert(0, __file__ and __file__.rsplit('\\', 1)[0])
    import dlgtemplate


# ---------------------------------------------------------------------------
# PE / 资源表
# ---------------------------------------------------------------------------
def parse_pe(data):
    if data[:2] != b'MZ':
        raise ValueError('不是有效的 PE 文件')
    pe_off = struct.unpack_from('<I', data, 0x3C)[0]
    num_sec = struct.unpack_from('<H', data, pe_off + 6)[0]
    opt_size = struct.unpack_from('<H', data, pe_off + 20)[0]
    sec_start = pe_off + 24 + opt_size
    image_base = struct.unpack_from('<I', data, pe_off + 24 + 28)[0]
    sections = []
    for i in range(num_sec):
        off = sec_start + i * 40
        name = data[off:off + 8].rstrip(b'\x00').decode('ascii', 'replace')
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from('<IIII', data, off + 8)
        # 与 dlgtemplate 一致: 第4项为 RVA (vaddr)
        sections.append((name, raw_ptr, raw_size, vaddr, vsize))
    return sections, image_base


def _read_utf16(data, start, rend):
    buf = []
    i = start
    while i + 1 < rend:
        c = data[i] | (data[i + 1] << 8)
        if c == 0:
            return ''.join(buf), i + 2
        buf.append(chr(c))
        i += 2
    return None, None


# ---------------------------------------------------------------------------
# 译文文件解析
# ---------------------------------------------------------------------------
def _unesc(text):
    return (text.replace('\\\\', '\x00BSLASH\x00')
                .replace('\\n', '\n').replace('\\r', '\r').replace('\\t', '\t')
                .replace('\x00BSLASH\x00', '\\'))


def parse_translation_file(path):
    """返回 [(header_dict, original, translation), ...]
    header_dict = {'off': int, 'region': str, 'extra': str, 'cap': int}
    """
    with open(path, 'r', encoding='utf-8-sig') as f:
        raw_lines = f.read().split('\n')
    out = []
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i].rstrip('\r')
        if line.startswith('#@'):
            if i + 2 < len(raw_lines):
                hdr = line[2:]
                parts = hdr.split('|')
                off = int(parts[0], 16)
                region = parts[1] if len(parts) > 1 else 'rdata'
                extra = ''
                cap = None
                for p in parts[2:]:
                    if p.startswith('cap '):
                        cap = int(p[4:])
                    elif p:
                        extra = (extra + '|' + p) if extra else p
                orig = _unesc(raw_lines[i + 1].rstrip('\r'))
                trans = _unesc(raw_lines[i + 2].rstrip('\r'))
                out.append(({'off': off, 'region': region, 'extra': extra, 'cap': cap}, orig, trans))
                i += 3
            else:
                i += 1
        elif line.startswith('#') or line.strip() == '':
            i += 1
        else:
            if i + 1 < len(raw_lines):
                orig = _unesc(line)
                trans = _unesc(raw_lines[i + 1].rstrip('\r'))
                out.append(({'off': None, 'region': 'rdata', 'extra': '', 'cap': None}, orig, trans))
                i += 2
            else:
                i += 1
    return out


# ---------------------------------------------------------------------------
# rdata 替换
# ---------------------------------------------------------------------------
def replace_rdata(data, off, orig, trans):
    """rdata 文本: 按偏移替换, 译文可短于原文(补0), 不可超长。"""
    cap = len(orig)  # 至少等长; 若有更大空间(到下一非零)可略放宽, 但保守用原文长
    new_bytes = trans.encode('utf-16-le') + b'\x00\x00'
    if len(new_bytes) > cap * 2 + 2:
        return False, f'译文超长: {orig[:20]} -> {trans[:20]} ({len(trans)}>={len(orig)})'
    data[off:off + len(new_bytes)] = new_bytes
    for j in range(off + len(new_bytes), off + cap * 2 + 2):
        if j < len(data):
            data[j] = 0
    return True, ''


# ---------------------------------------------------------------------------
# rsrc 替换 (重新序列化 + 更新资源表)
# ---------------------------------------------------------------------------
def build_rsrc_index(data, sections):
    """返回 {raw_off: (rid, lang, data_rva, size)}"""
    return dlgtemplate.get_dlg_resources(data, sections)


def apply_rsrc_translations(data, sections, dlg_translations):
    """
    按 (rid, item_idx, field) 原位替换对话框资源中的文本。

    策略: 在原始 DLGTEMPLATEEX 模板的精确字节位置替换字符串, 译文填充到
    与原文字节数相同(不足用零宽空格 U+200B 补齐, 不占显示宽度), 从而保持
    模板布局完全不变, 不触发重新对齐, 避免 Windows/游戏解析错位。

    译文不能超过原字段字节数(超长则报错跳过)。
    """
    errors = []

    # 原位替换: 每个要修改的字符串字段, 在原始模板的精确字节位置替换文本。
    # 译文填充到与原文字节数相同(用零宽空格 U+200B, 不占显示宽度),
    # 从而保持 DLGTEMPLATEEX 模板布局完全不变, 不触发重新对齐。
    modified_dlgs = {}  # raw_off -> set()
    for raw_off, texts in dlg_translations.items():
        dlg, st = dlgtemplate.parse_dlg(data, raw_off)
        if st != 'OK':
            errors.append(f'解析对话框 {raw_off:#x} 失败: {st}')
            continue
        for item_idx, field_map in texts.items():
            for field, newval in field_map.items():
                if newval is None:
                    continue
                if item_idx == -1:
                    # 对话框窗口标题 (header title)
                    if field == 'htitle':
                        part = dlg['header_parts'][2]
                    else:
                        continue
                elif item_idx < len(dlg['items']):
                    it = dlg['items'][item_idx]
                    part = it[field]
                else:
                    errors.append(f'对话框 {raw_off:#x} item{item_idx} 越界')
                    continue
                if not (isinstance(part, tuple) and len(part) == 4 and part[0] == 'str'):
                    errors.append(f'对话框 {raw_off:#x} item{item_idx} {field} 不是可替换文本')
                    continue
                str_start, str_end = part[2], part[3]
                orig_len = str_end - str_start  # 原文字节数(含null终止符)
                # 译文编码为 UTF-16LE
                body = newval.encode('utf-16-le')
                if len(body) + 2 > orig_len:
                    # 译文超长: 无法原位替换
                    errors.append(f'对话框 {raw_off:#x} item{item_idx} {field} 译文超长'
                                  f'({len(body) + 2} > {orig_len}字节)')
                    continue
                # 不足部分用零宽空格(U+200B)填充在 null 之前, 保持 null 在字段末尾
                while len(body) + 2 < orig_len:
                    body += '\u200b'.encode('utf-16-le')
                new_b = body + b'\x00\x00'
                data[str_start:str_end] = new_b
                modified_dlgs.setdefault(raw_off, set()).add((item_idx, field))


    if errors:
        return False, errors

    # 原位替换不改变任何资源的大小或偏移, 无需更新资源表。
    return True, errors


def rva_to_raw_from(data, sections, rva):
    for name, rptr, rsize, vaddr, vsize in sections:
        if vaddr <= rva < vaddr + max(vsize, rsize):
            return rptr + (rva - vaddr)
    return None


# ---------------------------------------------------------------------------
# .text 中 MSVC std::wstring 硬编码字面量长度修正
# ---------------------------------------------------------------------------
# MSVC 在编译 std::wstring(L"...", len) / operator+ / append 时会把原文字面量长度
# 硬编码为 push imm 指令。rdata 缩短补 0 后，若不修正这些硬编码长度，std::wstring
# 内部会携带尾部 \0，导致后续拼接内容（如系统错误详情、对象名、字体名等）被截断。
_WSTRING_HELPER_RVAS = (0x131e70, 0x1362e0, 0x162f30)


def _modrm_len(buf, pos):
    """返回 x86-32 ModRM(+SIB+disp) 的字节数。"""
    if pos >= len(buf):
        return None
    modrm = buf[pos]
    mod = (modrm >> 6) & 3
    rm = modrm & 7
    n = 1
    if mod == 3:
        return n
    if rm == 4:  # SIB
        if pos + 1 >= len(buf):
            return None
        sib = buf[pos + 1]
        n += 1
        if mod == 0 and (sib & 7) == 5:
            n += 4
    elif mod == 0 and rm == 5:
        n += 4
    if mod == 1:
        n += 1
    elif mod == 2:
        n += 4
    return n


def _only_safe_mid_insns(buf, start, end):
    """校验 [start, end) 内仅包含编译器插入的已知非栈修改指令。"""
    p = start
    while p < end:
        b0 = buf[p]
        if b0 == 0x0F and p + 2 <= end:
            b1 = buf[p + 1]
            if b1 == 0x57 and p + 3 <= end and buf[p + 2] == 0xC0:
                # xorps xmm0, xmm0
                p += 3
                continue
            if b1 in (0x11, 0x47):
                # movups [mem], xmm / cmova reg, [mem]
                ml = _modrm_len(buf, p + 2)
                if ml is None:
                    return False
                p += 2 + ml
                continue
            return False
        if b0 == 0xC7:
            # mov dword ptr [mem], 0
            ml = _modrm_len(buf, p + 1)
            if ml is None or p + 1 + ml + 4 > end:
                return False
            if buf[p + 1 + ml:p + 1 + ml + 4] != b'\x00\x00\x00\x00':
                return False
            p += 1 + ml + 4
            continue
        if b0 == 0x89:
            # mov [mem], reg
            ml = _modrm_len(buf, p + 1)
            if ml is None:
                return False
            p += 1 + ml
            continue
        if b0 == 0xA3 and p + 5 <= end:
            # mov [moffs32], eax
            p += 5
            continue
        return False
    return p == end


def patch_wstring_lengths(data, sections, image_base, rdata_shortened):
    """将 .text 中针对已缩短 rdata 字面量的硬编码 push <orig_len> 更新为 <new_len>。"""
    if not rdata_shortened:
        return 0
    text_sec = next((s for s in sections if s[0] == '.text'), None)
    rdata_sec = next((s for s in sections if s[0] == '.rdata'), None)
    if not text_sec or not rdata_sec:
        return 0
    _, t_raw, t_size, t_rva, _ = text_sec
    _, r_raw, r_size, r_rva, _ = rdata_sec

    helper_vas = {image_base + rva for rva in _WSTRING_HELPER_RVAS}
    for rva in _WSTRING_HELPER_RVAS:
        raw = t_raw + (rva - t_rva)
        if not (t_raw <= raw < t_raw + t_size - 4):
            return 0
        if data[raw] not in (0x53, 0x55, 0x56, 0x57, 0x8B):
            return 0

    text_view = bytes(data[t_raw:t_raw + t_size])
    patched = 0
    for off, orig_len, new_len in rdata_shortened:
        if not (r_raw <= off < r_raw + r_size):
            continue
        va = image_base + r_rva + (off - r_raw)
        pat = b'\x68' + struct.pack('<I', va)
        pos = 0
        while True:
            idx = text_view.find(pat, pos)
            if idx == -1:
                break
            snip_end = min(len(text_view), idx + 40)
            has_helper = False
            for k in range(idx + 5, snip_end - 4):
                if text_view[k] == 0xE8:
                    rel = struct.unpack_from('<i', text_view, k + 1)[0]
                    if (image_base + t_rva + k + 5 + rel) in helper_vas:
                        has_helper = True
                        break
            if has_helper:
                for back in range(2, min(32, idx + 1)):
                    p = idx - back
                    if orig_len < 128:
                        if text_view[p] == 0x6A and text_view[p + 1] == orig_len:
                            if _only_safe_mid_insns(text_view, p + 2, idx):
                                data[t_raw + p + 1] = new_len
                                patched += 1
                                break
                    else:
                        if text_view[p] == 0x68 and struct.unpack_from('<I', text_view, p + 1)[0] == orig_len:
                            if _only_safe_mid_insns(text_view, p + 5, idx):
                                struct.pack_into('<I', data, t_raw + p + 1, new_len)
                                patched += 1
                                break
            pos = idx + 1
    return patched


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    exe_path = sys.argv[1]
    trans_path = sys.argv[2]
    out_path = sys.argv[3] if len(sys.argv) > 3 else exe_path + '.patched.exe'

    with open(exe_path, 'rb') as f:
        data = bytearray(f.read())
    sections, image_base = parse_pe(data)

    pairs = parse_translation_file(trans_path)
    print(f'译文文件共 {len(pairs)} 条记录')

    replaced = 0
    unchanged = 0
    not_found = []
    too_long = []
    rsrc_trans = {}  # raw_off -> {item_idx: {field: newval}}
    rsrc_entries = []  # 记录 rsrc 条目的 id/item/f 用于定位
    rdata_shortened = []  # [(off, orig_u16_len, new_u16_len), ...]

    # 先收集 rsrc 翻译, 再统一处理
    for hdr, orig, trans in pairs:
        if not trans:
            unchanged += 1
            continue
        if hdr['region'] == 'rsrc':
            # extra 格式: id=X|item=Y|f=Z (或 id=X|f=htitle 表示对话框窗口标题)
            extra = hdr['extra']
            import re
            m_id = re.search(r'id=(\d+)', extra)
            m_item = re.search(r'item=(\d+)', extra)
            m_f = re.search(r'f=(\w+)', extra)
            if not (m_id and m_f):
                not_found.append((orig, trans))
                continue
            rid = int(m_id.group(1))
            item_idx = int(m_item.group(1)) if m_item else -1
            field = m_f.group(1)
            # 找到该 id 的对话框 raw_off
            raw_off = None
            for r_off, (r_id, lang, drva, size) in dlgtemplate.get_dlg_resources(data, sections).items():
                if r_id == rid:
                    raw_off = r_off
                    break
            if raw_off is None:
                not_found.append((orig, trans))
                continue
            rsrc_trans.setdefault(raw_off, {}).setdefault(item_idx, {})[field] = trans
            rsrc_entries.append((raw_off, item_idx, field, orig, trans))
        else:
            # rdata
            off = hdr['off']
            if off is None:
                not_found.append((orig, trans))
                continue
            ok, err = replace_rdata(data, off, orig, trans)
            if ok:
                replaced += 1
                orig_u16 = len(orig.encode('utf-16-le')) // 2
                new_u16 = len(trans.encode('utf-16-le')) // 2
                if new_u16 < orig_u16:
                    rdata_shortened.append((off, orig_u16, new_u16))
            else:
                too_long.append((orig, trans))

    # 修正 .text 中已缩短 rdata 字面量的硬编码 std::wstring 长度，避免内嵌 \0 截断拼接文本
    patched_lens = patch_wstring_lengths(data, sections, image_base, rdata_shortened)

    # 处理 rsrc 对话框
    if rsrc_trans:
        ok, errs = apply_rsrc_translations(data, sections, rsrc_trans)
        if ok:
            replaced += sum(len(v) for v in rsrc_trans.values())
        else:
            print('rsrc 处理错误:')
            for e in errs:
                print('  ', e)
            sys.exit(1)

    print(f'成功替换: {replaced} 条')
    print(f'修正硬编码 wstring 长度: {patched_lens} 处')
    print(f'译文留空(未修改): {unchanged} 条')
    print(f'超长被跳过: {len(too_long)} 条')
    for orig, trans in too_long[:20]:
        print(f'  [超长] {orig[:30]} -> {trans[:30]}')
    print(f'未找到: {len(not_found)} 条')

    if replaced == 0 and not too_long:
        print('没有写入任何译文，未生成新文件。')
        return

    with open(out_path, 'wb') as f:
        f.write(data)
    print(f'已生成 -> {out_path}')


if __name__ == '__main__':
    main()
