# -*- coding: utf-8 -*-
"""أدوات وبناة ملفات ثنائية مشتركة لاختبارات حزمة LingoForge."""

import struct


def make_minimal_x64_pe() -> bytes:
    """بناء ترويسة PE صالحة لمعمارية x64 للاختبارات."""
    buf = bytearray(256)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0x8664)
    return bytes(buf)


def build_minimal_dotnet_pe_with_us(us_strings: list) -> bytes:
    """بناء ملف .NET PE DLL صالح يحتوي مجرى #US للاختبارات الآلية."""
    us_buf = bytearray(b"\x00")
    for s in us_strings:
        raw = s.encode("utf-16-le")
        blen = len(raw) + 1
        if blen < 0x80:
            us_buf.append(blen)
        else:
            us_buf.extend(struct.pack(">H", 0x8000 | blen))
        us_buf.extend(raw)
        us_buf.append(0x00)
    while len(us_buf) % 4 != 0:
        us_buf.append(0)

    ver_bytes = b"v4.0"
    s_off = 20 + 4 + 12
    stream_hdr = struct.pack("<II", s_off, len(us_buf)) + b"#US\x00"
    meta_hdr = (
        b"BSJB"
        + b"\x00" * 8
        + struct.pack("<I", len(ver_bytes))
        + ver_bytes
        + struct.pack("<HH", 0, 1)
        + stream_hdr
        + bytes(us_buf)
    )

    total_size = 0x250 + len(meta_hdr) + 64
    buf = bytearray(total_size)
    buf[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off : pe_off + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_off + 6, 1)
    opt_hdr_size = 0xE0
    struct.pack_into("<H", buf, pe_off + 20, opt_hdr_size)
    opt_off = pe_off + 24
    struct.pack_into("<H", buf, opt_off, 0x10B)
    clr_dir_off = opt_off + 96 + 14 * 8
    struct.pack_into("<II", buf, clr_dir_off, 0x2000, 72)

    sec_table_off = opt_off + opt_hdr_size
    struct.pack_into("<IIII", buf, sec_table_off + 8, 0x2000, 0x2000, 0x2000, 0x200)

    struct.pack_into("<II", buf, 0x200 + 8, 0x2050, len(meta_hdr))
    buf[0x250 : 0x250 + len(meta_hdr)] = meta_hdr
    return bytes(buf)
