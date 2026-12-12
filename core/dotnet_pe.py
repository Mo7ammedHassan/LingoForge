# -*- coding: utf-8 -*-
"""قارئ خالص بلغة Python لتدفقات بيانات تعريف .NET PE (BSJB / #US) المشترك بين Unity وGodot C#."""

import struct
from typing import Callable, Dict, List, Optional, Tuple


def read_compressed_uint(data: bytes, offset: int) -> Tuple[int, int]:
    """قراءة طول مضغوط وفق تنسيق بيانات تعريف .NET CLI (#US / #Blob)."""
    b0 = data[offset]
    if (b0 & 0x80) == 0:
        return b0, offset + 1
    if (b0 & 0xC0) == 0x80 and offset + 1 < len(data):
        val = ((b0 & 0x3F) << 8) | data[offset + 1]
        return val, offset + 2
    if (b0 & 0xE0) == 0xC0 and offset + 3 < len(data):
        val = (
            ((b0 & 0x1F) << 24)
            | (data[offset + 1] << 16)
            | (data[offset + 2] << 8)
            | data[offset + 3]
        )
        return val, offset + 4
    return 0, offset + 1


def parse_dotnet_pe_streams(
    dll_path: str,
) -> Optional[Tuple[bytes, Callable[[int], Optional[int]], Dict[str, Tuple[int, int]]]]:
    """قراءة ترويسة .NET PE وجداول تدفقات البيانات التعريفية (BSJB)."""
    try:
        with open(dll_path, "rb") as f:
            data = f.read()
    except OSError:
        return None

    if len(data) < 256 or data[:2] != b"MZ":
        return None

    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        return None

    num_sections = struct.unpack_from("<H", data, pe_off + 6)[0]
    opt_hdr_size = struct.unpack_from("<H", data, pe_off + 20)[0]
    opt_off = pe_off + 24
    if opt_off + opt_hdr_size > len(data):
        return None

    magic = struct.unpack_from("<H", data, opt_off)[0]
    data_dir_off = opt_off + (96 if magic == 0x10B else 112)
    clr_dir_off = data_dir_off + 14 * 8
    if clr_dir_off + 8 > len(data):
        return None

    clr_rva, clr_size = struct.unpack_from("<II", data, clr_dir_off)
    if clr_rva == 0 or clr_size == 0:
        return None

    sec_table_off = opt_off + opt_hdr_size
    sections: List[Tuple[int, int, int]] = []
    for idx in range(num_sections):
        sh_off = sec_table_off + idx * 40
        if sh_off + 40 > len(data):
            break
        v_size, v_addr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, sh_off + 8)
        sections.append((v_addr, max(v_size, raw_size), raw_ptr))

    def rva_to_off(rva: int) -> Optional[int]:
        for v_addr, span, raw_ptr in sections:
            if v_addr <= rva < v_addr + span:
                return raw_ptr + (rva - v_addr)
        return None

    clr_off = rva_to_off(clr_rva)
    if clr_off is None or clr_off + 16 > len(data):
        return None

    meta_rva, _ = struct.unpack_from("<II", data, clr_off + 8)
    meta_off = rva_to_off(meta_rva)
    if meta_off is None or meta_off + 16 > len(data) or data[meta_off : meta_off + 4] != b"BSJB":
        return None

    ver_len = struct.unpack_from("<I", data, meta_off + 12)[0]
    ver_padded = (ver_len + 3) & ~3
    streams_hdr_off = meta_off + 16 + ver_padded
    if streams_hdr_off + 4 > len(data):
        return None

    num_streams = struct.unpack_from("<H", data, streams_hdr_off + 2)[0]
    cur = streams_hdr_off + 4
    streams: Dict[str, Tuple[int, int]] = {}
    for _ in range(num_streams):
        if cur + 8 > len(data):
            break
        s_off, s_size = struct.unpack_from("<II", data, cur)
        cur += 8
        name_start = cur
        while cur < len(data) and data[cur] != 0:
            cur += 1
        s_name = data[name_start:cur].decode("ascii", errors="ignore")
        cur += 1
        cur = (cur + 3) & ~3
        if s_name:
            streams[s_name] = (meta_off + s_off, s_size)

    return data, rva_to_off, streams


def extract_dotnet_us_strings(dll_path: str) -> List[str]:
    """استخراج السلاسل النصية مباشرة من مجرى #US في ملفات .NET PE."""
    parsed = parse_dotnet_pe_streams(dll_path)
    if parsed is None:
        return []
    data, _, streams = parsed
    if "#US" not in streams:
        return []
    us_offset, us_size = streams["#US"]
    if us_offset + us_size > len(data):
        return []

    us_blob = data[us_offset : us_offset + us_size]
    strings: List[str] = []
    pos = 1
    while pos < len(us_blob):
        byte_len, next_pos = read_compressed_uint(us_blob, pos)
        if next_pos <= pos:
            break
        pos = next_pos
        if byte_len <= 1:
            pos += byte_len
            continue
        end = min(len(us_blob), pos + byte_len - 1)
        try:
            s = us_blob[pos:end].decode("utf-16-le", errors="ignore")
            if s:
                strings.append(s)
        except Exception:
            pass
        pos += byte_len

    return strings
