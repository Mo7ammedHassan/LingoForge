# -*- coding: utf-8 -*-
"""اختبارات تحصين Batch 3 لمحرك Unreal Engine (تغطية شاملة لجميع بنود UNREAL-01..20 في Python)."""

import hashlib
import os
import struct
import sys
import tempfile
import unittest
from typing import Dict, Tuple
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.backup import BackupManager
from core.models import EngineInfo
from engines.unity.injector import resolve_arabic_font_path
from engines.unreal.aes_finder import (
    _KeyTester,
    _scan_static_data_arrays,
    aes256_ecb_encrypt,
    clear_aes_key_caches,
    find_aes_key_in_pe_with_tester,
    get_cached_container_aes_key,
    get_registered_game_aes_key,
    register_game_aes_key,
    resolve_pak_aes_key,
)
from engines.unreal.detector import find_unreal_layout
from engines.unreal.exe_loctext_extractor import (
    _is_engine_namespace,
    clear_exe_loctext_cache,
    extract_unreal_exe_loctext,
)
from engines.unreal.font_patcher import (
    is_icon_or_cjk_font,
    parse_uasset_property_tag,
    parse_uasset_summary_and_names,
    patch_sfnt_units_per_em,
    patch_summary_offsets_after_name_resize,
    ue_fname_hashes,
)
from engines.unreal.injector import (
    UnrealInjector,
    _write_game_ini_localization_override,
)
from engines.unreal.iostore_parser import (
    _LazyCompressionBlocks,
    build_iostore_container_blobs,
    parse_iostore_container,
)
from engines.unreal.offline_font_patcher import (
    parse_offline_ufont_pair,
    patch_game_offline_ufonts,
    patch_offline_ufont_pair,
)
from engines.unreal.pak_parser import (
    PAK_MAGIC,
    UASSET_MAGIC,
    UASSET_MAGIC_BYTES,
    _try_zstd_decompress,
    build_unreal_pak_blob,
    build_utoc_blob,
    extract_pak_entry_by_path,
    normalize_mod_pak_version,
    pak_patch_priority,
    parse_pak_header_and_entries,
    parse_utoc_header,
)
from engines.unreal.runtime_font_proxy import _detect_anti_cheat, _parse_pe64
from engines.unreal.scanner import UnrealLanguageScanner
from engines.unreal.uasset_datatable import (
    _classify_datatable_text_render_rows,
    clear_uasset_datatable_cache,
    extract_unreal_datatable_strings,
    parse_datatable_uasset_pair,
    patch_datatable_uasset_pair,
)
from engines.unreal.uasset_ftext_extractor import (
    _get_zen_header_slice,
    _should_skip_zen_media_header,
    clear_uasset_ftext_cache,
    extract_ftexts_from_uasset_blob,
    extract_unreal_uasset_ftexts,
)
from formats.locres_handler import (
    VERSION_OPTIMIZED,
    VERSION_OPTIMIZED_CITYHASH64,
    build_locres_bytes,
    cityhash64,
    parse_locres_bytes,
    unreal_cityhash64_utf16_hash,
    unreal_str_crc32,
    write_fstring,
)
from formats.unreal_pak_handler import (
    UnrealUassetDataTableFormatHandler,
    _merge_locres_data,
)


def _clear_all_unreal_caches() -> None:
    clear_aes_key_caches()
    clear_uasset_datatable_cache()
    clear_uasset_ftext_cache()
    clear_exe_loctext_cache()


def _build_sfnt_with_ranges(ranges, sfnt_magic: bytes = b"\x00\x01\x00\x00", units_per_em: int = 1000) -> bytes:
    """بناء خط SFNT اصطناعي بنطاقات Unicode وجدول head مضبوط للاختبار."""
    segments = sorted(ranges) + [(0xFFFF, 0xFFFF)]
    seg_count = len(segments)
    end_counts = b"".join(struct.pack(">H", e) for _, e in segments)
    start_counts = b"".join(struct.pack(">H", s) for s, _ in segments)
    deltas = b"".join(
        struct.pack(">H", (1 - s) & 0xFFFF if s != 0xFFFF else 1)
        for s, _ in segments
    )
    range_offs = b"\x00\x00" * seg_count
    sub_body = end_counts + b"\x00\x00" + start_counts + deltas + range_offs
    sub_len = 14 + len(sub_body)
    sub_hdr = struct.pack(">HHHHHHH", 4, sub_len, 0, seg_count * 2, 2, 0, 0)
    cmap_tbl = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub_hdr + sub_body

    head_tbl = bytearray(54)
    struct.pack_into(">IIHH", head_tbl, 0, 0x00010000, 0x00010000, 0, 0)
    struct.pack_into(">II", head_tbl, 12, 0x5F0F3CF5, 0)
    struct.pack_into(">H", head_tbl, 18, units_per_em)

    num_tables = 2
    dir_end = 12 + num_tables * 16
    cmap_off = dir_end
    head_off = cmap_off + len(cmap_tbl)
    sfnt_hdr = (
        sfnt_magic
        + struct.pack(">HHHH", num_tables, 32, 1, 0)
        + b"cmap"
        + struct.pack(">III", 0, cmap_off, len(cmap_tbl))
        + b"head"
        + struct.pack(">III", 0, head_off, len(head_tbl))
    )
    return sfnt_hdr + cmap_tbl + bytes(head_tbl)


def _build_encrypted_pak_v8_blob(
    files: Dict[str, bytes],
    aes_key: bytes,
    mount_point: str = "../../../",
    encrypt_index: bool = False,
    encrypt_entries: bool = True,
) -> bytes:
    """بناء حزمة Pak v8 بمدخلات مشفرة (وفهرس مشفر أو غير مشفر) بالبنية القياسية."""
    chunks = []
    cursor = 0
    index_records = []
    for rel_path in sorted(files.keys()):
        raw = files[rel_path]
        sha1 = hashlib.sha1(raw).digest()
        if encrypt_entries:
            pad = (-len(raw)) % 16
            disk_payload = aes256_ecb_encrypt(raw + (b"\x00" * pad), aes_key)
            flags = 1
        else:
            disk_payload = raw
            flags = 0
        # ملاحظة: _parse_local_pak_entry_header / parse_pak_header يحسب encrypted size من aligned/actual
        local_hdr = struct.pack("<qqqI20sBI", 0, len(raw), len(raw), 0, sha1, flags, 0)
        entry_off = cursor
        chunks.append(local_hdr)
        chunks.append(disk_payload)
        cursor += len(local_hdr) + len(disk_payload)
        index_records.append((rel_path.replace("\\", "/").lstrip("/"), entry_off, len(raw), sha1, flags))

    index_off = cursor
    idx_chunks = [write_fstring(mount_point), struct.pack("<I", len(index_records))]
    for rpath, eoff, rlen, sha1, flags in index_records:
        idx_chunks.append(write_fstring(rpath))
        idx_chunks.append(struct.pack("<qqqI20sBI", eoff, rlen, rlen, 0, sha1, flags, 0))
    index_raw = b"".join(idx_chunks)

    if encrypt_index:
        pad_idx = (-len(index_raw)) % 16
        index_plain = index_raw + (b"\x00" * pad_idx)
        index_hash = hashlib.sha1(index_plain).digest()
        chunks.append(aes256_ecb_encrypt(index_plain, aes_key))
        index_len_footer = len(index_plain)
        b_enc = b"\x01"
    else:
        index_hash = hashlib.sha1(index_raw).digest()
        chunks.append(index_raw)
        index_len_footer = len(index_raw)
        b_enc = b"\x00"

    footer = (
        (b"\x00" * 16)
        + b_enc
        + struct.pack("<IIqq", PAK_MAGIC, 8, index_off, index_len_footer)
        + index_hash
        + (b"\x00" * (5 * 32))
    )
    chunks.append(footer)
    return b"".join(chunks)


def _build_ue54_datatable_uasset_uexp(
    asset_pkg_path: str = "/Game/Data/DT_UE54",
    asset_name: str = "DT_UE54",
) -> Tuple[bytes, bytes]:
    """بناء ملف .uasset/.uexp لجدول DataTable بإصدار UE 5.4 (file_version_ue5=1012 + FPropertyTypeName)."""
    names = [
        "None",
        asset_pkg_path,
        "/Script/CoreUObject",
        "/Script/Engine",
        "Class",
        "DataTable",
        "Default__DataTable",
        asset_name,
        "Package",
        "RowStruct",
        "ObjectProperty",
        "StrProperty",
        "SpeakerName",
        "DialogueText",
        "UserDefinedStruct",
    ]
    nidx = {n: i for i, n in enumerate(names)}

    def fn(s: str, num: int = 0) -> bytes:
        return struct.pack("<ii", nidx[s], num)

    def prop_type_name(base_name: str) -> bytes:
        return fn(base_name) + struct.pack("<i", 0)

    name_map = b"".join(write_fstring(n) + struct.pack("<HH", *ue_fname_hashes(n)) for n in names)
    imports = [
        (nidx["/Script/CoreUObject"], nidx["Package"], 0, nidx["/Script/CoreUObject"]),
        (nidx["/Script/CoreUObject"], nidx["Package"], 0, nidx["/Script/Engine"]),
        (nidx["/Script/CoreUObject"], nidx["Class"], -2, nidx["DataTable"]),
        (nidx["/Script/Engine"], nidx["DataTable"], -2, nidx["Default__DataTable"]),
        (nidx["/Script/CoreUObject"], nidx["UserDefinedStruct"], -1, nidx["UserDefinedStruct"]),
    ]
    imp_bytes = b"".join(struct.pack("<iiiiiii", cp, 0, cn, 0, o, obj, 0) for cp, cn, o, obj in imports)

    s1 = write_fstring("Commander")
    s2 = write_fstring("Protect the northern gate before dawn.")
    uexp_payload = b"".join([
        fn("RowStruct"),
        prop_type_name("ObjectProperty"),
        struct.pack("<i", 4),
        b"\x00",
        struct.pack("<i", -5),
        fn("None"),
        struct.pack("<i", 0),
        struct.pack("<i", 1),
        fn("SpeakerName", 0),
        fn("SpeakerName"),
        prop_type_name("StrProperty"),
        struct.pack("<i", len(s1)),
        b"\x00",
        s1,
        fn("DialogueText"),
        prop_type_name("StrProperty"),
        struct.pack("<i", len(s2)),
        b"\x00",
        s2,
        fn("None"),
    ])
    uexp = uexp_payload + UASSET_MAGIC_BYTES

    folder_fstr = write_fstring("None")
    eng_str = write_fstring("")
    pre = bytearray()
    pre += struct.pack("<Iiiii", UASSET_MAGIC, -8, 0, 522, 1012)
    pre += struct.pack("<i", 0)
    saved_hash_off = len(pre)
    pre += b"\x33" * 20
    total_hdr_off = len(pre)
    pre += struct.pack("<i", 0)
    pre += struct.pack("<i", 0)
    pre += folder_fstr
    pre += struct.pack("<I", 0x80000000)
    name_cnt_off = len(pre)
    pre += struct.pack("<ii", len(names), 0)
    pre += struct.pack("<ii", 0, 0)
    pre += struct.pack("<ii", 0, 0)
    exp_cnt_off = len(pre)
    pre += struct.pack("<iiii", 1, 0, len(imports), 0)
    depends_off = len(pre)
    pre += struct.pack("<iiii", 0, 0, 0, 0)
    pre += struct.pack("<i", 0)
    pre += struct.pack("<i", 0)
    pre += struct.pack("<HHHI", 5, 4, 0, 0) + eng_str
    pre += struct.pack("<HHHI", 5, 4, 0, 0) + eng_str
    pre += struct.pack("<ii", 0, 0)
    pre += struct.pack("<ii", 0, 0)
    asset_reg_off = len(pre)
    pre += struct.pack("<i", 0)
    bulk_off_pos = len(pre)
    pre += struct.pack("<q", 0)
    pre += struct.pack("<iiii", 0, 0, 0, 0)
    pre += struct.pack("<i", len(names))
    pre += struct.pack("<q", -1)
    pre += struct.pack("<i", -1)

    name_off = len(pre)
    imp_off = name_off + len(name_map)
    exp_off = imp_off + len(imp_bytes)
    exp_sz = 96
    total_hdr_sz = exp_off + exp_sz

    struct.pack_into("<i", pre, total_hdr_off, total_hdr_sz)
    struct.pack_into("<i", pre, name_cnt_off + 4, name_off)
    struct.pack_into("<i", pre, exp_cnt_off + 4, exp_off)
    struct.pack_into("<i", pre, exp_cnt_off + 12, imp_off)
    struct.pack_into("<i", pre, depends_off, exp_off + exp_sz)
    struct.pack_into("<i", pre, asset_reg_off, exp_off + exp_sz)
    struct.pack_into("<q", pre, bulk_off_pos, total_hdr_sz + len(uexp_payload))
    struct.pack_into("<i", pre, saved_hash_off, total_hdr_sz)

    exp_entry = bytearray(exp_sz)
    struct.pack_into(
        "<iiiiiiiqq",
        exp_entry,
        0,
        -3,
        0,
        -4,
        0,
        nidx[asset_name],
        0,
        1,
        len(uexp_payload),
        total_hdr_sz,
    )
    uasset = bytes(pre) + name_map + imp_bytes + bytes(exp_entry)
    return uasset, uexp


def _build_ufontface_uasset_uexp(
    pkg_path: str,
    obj_name: str,
    ufont_src: str = "../../../Content/Fonts/Main.ufont",
) -> Tuple[bytes, bytes]:
    """بناء أصل UFontFace اصطناعي صالح للاستنساخ وإعادة التوجيه."""
    names = [
        pkg_path,
        "/Script/CoreUObject",
        "/Script/Engine",
        "Class",
        obj_name,
        "Default__FontFace",
        "FontFace",
        "None",
        "Package",
        "SourceFilename",
        "StrProperty",
    ]
    name_map = b"".join(write_fstring(s) + struct.pack("<HH", *ue_fname_hashes(s)) for s in names)
    src_fstr = write_fstring(ufont_src)
    uexp = (
        struct.pack("<ii", 9, 0)
        + struct.pack("<ii", 10, 0)
        + struct.pack("<ii", len(src_fstr), 0)
        + b"\x00"
        + src_fstr
        + struct.pack("<ii", 7, 0)
        + (b"\x00" * 8)
        + UASSET_MAGIC_BYTES
    )
    imp0 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 1, 0)
    imp1 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 2, 0)
    imp2 = struct.pack("<iiiiiii", 1, 0, 3, 0, -2, 6, 0)
    imports_bytes = imp0 + imp1 + imp2

    folder_fstr = write_fstring("None")
    eng_str = write_fstring("")
    pre = bytearray()
    pre += struct.pack("<Iiiiii", UASSET_MAGIC, -7, 0, 518, 0, 0)
    total_hdr_off = len(pre)
    pre += struct.pack("<i", 0)
    pre += folder_fstr
    pre += struct.pack("<I", 0x80000000)
    name_cnt_off = len(pre)
    pre += struct.pack("<ii", len(names), 0)
    pre += struct.pack("<ii", 0, 0)
    exp_cnt_off = len(pre)
    pre += struct.pack("<iiii", 1, 0, 3, 0)
    depends_off = len(pre)
    pre += struct.pack("<iiiii", 0, 0, 0, 0, 0)
    pre += b"\x11" * 16
    pre += struct.pack("<i", 0)
    pre += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
    pre += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
    bulk_off_pos = len(pre)
    pre += struct.pack("<q", 0)

    name_off = len(pre)
    imp_off = name_off + len(name_map)
    exp_off = imp_off + len(imports_bytes)
    exp_sz = 104
    total_hdr_sz = exp_off + exp_sz

    struct.pack_into("<i", pre, total_hdr_off, total_hdr_sz)
    struct.pack_into("<i", pre, name_cnt_off + 4, name_off)
    struct.pack_into("<i", pre, exp_cnt_off + 4, exp_off)
    struct.pack_into("<i", pre, exp_cnt_off + 12, imp_off)
    struct.pack_into("<i", pre, depends_off, total_hdr_sz)
    struct.pack_into("<q", pre, bulk_off_pos, total_hdr_sz + len(uexp) - 4)

    exp0 = bytearray(exp_sz)
    struct.pack_into("<iiiiiiiqq", exp0, 0, -3, 0, 0, 0, 4, 0, 1, len(uexp) - 4, total_hdr_sz)
    return bytes(pre) + name_map + imports_bytes + bytes(exp0), uexp


def _build_multimip_multipage_offline_ufont(
    pkg_path: str = "/Game/Fonts/OfflineUI",
    obj_name: str = "OfflineUI",
    tex_w: int = 256,
    tex_h: int = 128,
) -> Tuple[bytes, bytes]:
    """بناء أصل UFont غير متصل بـ Texture2D متعدد Mip + تصدير ثالث إضافي لاختبار إزاحة الصفحات."""
    names = [
        "None",
        pkg_path,
        "/Script/CoreUObject",
        "/Script/Engine",
        "Class",
        "Package",
        "Font",
        "Default__Font",
        "Texture2D",
        "Default__Texture2D",
        obj_name,
        f"{obj_name}_PageA",
        f"{obj_name}_PageB",
        "Characters",
        "ArrayProperty",
        "StructProperty",
        "FontCharacter",
        "ImportOptions",
        "FontImportOptionsData",
        "BoolProperty",
        "IntProperty",
        "bUseDistanceFieldAlpha",
        "XPadding",
        "YPadding",
        "TexturePageWidth",
        "ImportedSize",
        "IntPoint",
        "CompressionSettings",
        "ByteProperty",
        "TextureCompressionSettings",
        "TC_DistanceFieldFont",
        "PF_G8",
    ]
    nidx = {n: i for i, n in enumerate(names)}

    def fn(s: str, num: int = 0) -> bytes:
        return struct.pack("<ii", nidx[s], num)

    name_map = b"".join(write_fstring(n) + struct.pack("<HH", *ue_fname_hashes(n)) for n in names)
    imports = [
        (nidx["/Script/CoreUObject"], nidx["Package"], 0, nidx["/Script/Engine"]),
        (nidx["/Script/CoreUObject"], nidx["Class"], -1, nidx["Font"]),
        (nidx["/Script/CoreUObject"], nidx["Class"], -1, nidx["Texture2D"]),
        (nidx["/Script/Engine"], nidx["Font"], -1, nidx["Default__Font"]),
        (nidx["/Script/Engine"], nidx["Texture2D"], -1, nidx["Default__Texture2D"]),
    ]
    imp_bytes = b"".join(struct.pack("<iiiiiii", cp, 0, cn, 0, o, obj, 0) for cp, cn, o, obj in imports)

    chars_blobs = []
    pixels = bytearray(tex_w * tex_h)
    for code in range(128):
        su = 4 + (code % 12) * 18
        sv = 4 + (code // 12) * 10
        us = 10 if code >= 32 else 0
        vs = 16
        chars_blobs.append(struct.pack("<iiiiBi", su, sv, us, vs, 0, 0))
        if code == 72:
            for y in range(sv + 2, sv + 13):
                for x in range(su + 1, su + 8):
                    if y < tex_h and x < tex_w:
                        pixels[y * tex_w + x] = 200
    chars_raw = b"".join(chars_blobs)
    inner_chars_tag = (
        fn("Characters")
        + fn("StructProperty")
        + struct.pack("<ii", len(chars_raw), 0)
        + fn("FontCharacter")
        + (b"\x00" * 16)
        + b"\x00"
        + chars_raw
    )
    arr_payload = struct.pack("<i", 128) + inner_chars_tag
    chars_prop = (
        fn("Characters")
        + fn("ArrayProperty")
        + struct.pack("<ii", len(arr_payload), 0)
        + fn("StructProperty")
        + b"\x00"
        + arr_payload
    )
    imp_opts_inner = (
        fn("bUseDistanceFieldAlpha") + fn("BoolProperty") + struct.pack("<ii", 0, 0) + b"\x01\x00"
        + fn("XPadding") + fn("IntProperty") + struct.pack("<ii", 4, 0) + b"\x00" + struct.pack("<i", 3)
        + fn("YPadding") + fn("IntProperty") + struct.pack("<ii", 4, 0) + b"\x00" + struct.pack("<i", 3)
        + fn("TexturePageWidth") + fn("IntProperty") + struct.pack("<ii", 4, 0) + b"\x00" + struct.pack("<i", tex_w)
        + fn("None")
    )
    imp_opts_prop = (
        fn("ImportOptions")
        + fn("StructProperty")
        + struct.pack("<ii", len(imp_opts_inner), 0)
        + fn("FontImportOptionsData")
        + (b"\x00" * 16)
        + b"\x00"
        + imp_opts_inner
    )
    exp0_bytes = chars_prop + imp_opts_prop + fn("None") + struct.pack("<ii", 0, 0)

    folder_fstr = write_fstring("None")
    eng_str = write_fstring("")
    pre = bytearray()
    pre += struct.pack("<Iiiiii", UASSET_MAGIC, -7, 0, 518, 0, 0)
    total_hdr_off = len(pre)
    pre += struct.pack("<i", 0)
    pre += folder_fstr
    pre += struct.pack("<I", 0x80000000)
    name_cnt_off = len(pre)
    pre += struct.pack("<ii", len(names), 0)
    pre += struct.pack("<ii", 0, 0)
    exp_cnt_off = len(pre)
    pre += struct.pack("<iiii", 3, 0, len(imports), 0)  # 3 exports (Font + PageA + PageB)
    depends_off = len(pre)
    pre += struct.pack("<iiiii", 0, 0, 0, 0, 0)
    pre += b"\x22" * 16
    pre += struct.pack("<i", 0)
    pre += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
    pre += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
    bulk_off_pos = len(pre)
    pre += struct.pack("<q", 0)

    name_off = len(pre)
    imp_off = name_off + len(name_map)
    exp_off = imp_off + len(imp_bytes)
    exp_entry_sz = 104
    total_hdr_sz = exp_off + exp_entry_sz * 3

    # Export 1 (Texture2D with NumMips=2)
    exp1_head_props = (
        fn("ImportedSize") + fn("StructProperty") + struct.pack("<ii", 8, 0) + fn("IntPoint") + (b"\x00" * 16) + b"\x00" + struct.pack("<ii", tex_w, tex_h)
        + fn("CompressionSettings") + fn("ByteProperty") + struct.pack("<ii", 8, 0) + fn("TextureCompressionSettings") + b"\x00" + fn("TC_DistanceFieldFont")
        + fn("None")
        + struct.pack("<i", 0)
        + b"\x01\x00\x01\x00"
        + struct.pack("<i", 1)
        + fn("PF_G8")
    )
    pf_str = write_fstring("PF_G8")
    mip_hdr_prefix = (
        struct.pack("<iii", tex_w, tex_h, 1)
        + pf_str
        + struct.pack("<iii", 0, 2, 1)  # FirstMip=0, NumMips=2, bMipCooked=1
    )
    skip_off_rel = len(exp1_head_props)
    mip0_bulk_rel = skip_off_rel + 8 + len(mip_hdr_prefix)
    mip0_payload_rel = mip0_bulk_rel + 20
    mip0_tail = struct.pack("<iii", tex_w, tex_h, 1)
    # Mip 1 (half size)
    mw1, mh1 = max(1, tex_w // 2), max(1, tex_h // 2)
    pix1 = b"\x00" * (mw1 * mh1)
    mip1_cooked = struct.pack("<i", 1)
    mip1_bulk_rel = mip0_payload_rel + len(pixels) + len(mip0_tail) + len(mip1_cooked)
    mip1_payload_rel = mip1_bulk_rel + 20
    mip1_tail = struct.pack("<iii", mw1, mh1, 1) + fn("None")
    exp1_len = mip1_payload_rel + len(pix1) + len(mip1_tail)

    exp1_buf = bytearray()
    exp1_buf += exp1_head_props
    exp1_buf += struct.pack("<q", total_hdr_sz + len(exp0_bytes) + exp1_len - 8)
    exp1_buf += mip_hdr_prefix
    exp1_buf += struct.pack("<iiiq", 72, len(pixels), len(pixels), total_hdr_sz + len(exp0_bytes) + mip0_payload_rel)
    exp1_buf += pixels
    exp1_buf += mip0_tail
    exp1_buf += mip1_cooked
    exp1_buf += struct.pack("<iiiq", 72, len(pix1), len(pix1), total_hdr_sz + len(exp0_bytes) + mip1_payload_rel)
    exp1_buf += pix1
    exp1_buf += mip1_tail

    # Export 2 (صفحة Texture2D ثانية صالحة PageB لاختبار تعدد الصفحات)
    w2, h2 = 16, 16
    pix2 = b"\x00" * (w2 * h2)
    exp2_head_props = (
        fn("ImportedSize") + fn("StructProperty") + struct.pack("<ii", 8, 0) + fn("IntPoint") + (b"\x00" * 16) + b"\x00" + struct.pack("<ii", w2, h2)
        + fn("None")
        + struct.pack("<i", 0)
        + b"\x01\x00\x01\x00"
        + struct.pack("<i", 1)
        + fn("PF_G8")
    )
    e2_mip_hdr = struct.pack("<iii", w2, h2, 1) + pf_str + struct.pack("<iii", 0, 1, 1)
    e2_skip_rel = len(exp2_head_props)
    e2_bulk_rel = e2_skip_rel + 8 + len(e2_mip_hdr)
    e2_pay_rel = e2_bulk_rel + 20
    e2_tail = struct.pack("<iii", w2, h2, 1) + fn("None")
    e2_len = e2_pay_rel + len(pix2) + len(e2_tail)
    e2_file_base = total_hdr_sz + len(exp0_bytes) + len(exp1_buf)

    exp2_buf = bytearray()
    exp2_buf += exp2_head_props
    exp2_buf += struct.pack("<q", e2_file_base + e2_len - 8)
    exp2_buf += e2_mip_hdr
    exp2_buf += struct.pack("<iiiq", 72, len(pix2), len(pix2), e2_file_base + e2_pay_rel)
    exp2_buf += pix2
    exp2_buf += e2_tail
    exp2_bytes = bytes(exp2_buf)

    uexp_payload = exp0_bytes + bytes(exp1_buf) + exp2_bytes
    uexp = uexp_payload + UASSET_MAGIC_BYTES

    struct.pack_into("<i", pre, total_hdr_off, total_hdr_sz)
    struct.pack_into("<i", pre, name_cnt_off + 4, name_off)
    struct.pack_into("<i", pre, exp_cnt_off + 4, exp_off)
    struct.pack_into("<i", pre, exp_cnt_off + 12, imp_off)
    struct.pack_into("<i", pre, depends_off, total_hdr_sz)
    struct.pack_into("<q", pre, bulk_off_pos, total_hdr_sz + len(uexp_payload))

    e0_entry = bytearray(exp_entry_sz)
    struct.pack_into("<iiiiiiiqq", e0_entry, 0, -2, 0, -4, 0, nidx[obj_name], 0, 1, len(exp0_bytes), total_hdr_sz)
    e1_entry = bytearray(exp_entry_sz)
    struct.pack_into(
        "<iiiiiiiqq",
        e1_entry,
        0,
        -3,
        0,
        -5,
        1,
        nidx[f"{obj_name}_PageA"],
        0,
        1,
        len(exp1_buf),
        total_hdr_sz + len(exp0_bytes),
    )
    e2_entry = bytearray(exp_entry_sz)
    struct.pack_into(
        "<iiiiiiiqq",
        e2_entry,
        0,
        -3,
        0,
        -5,
        1,
        nidx[f"{obj_name}_PageB"],
        0,
        1,
        len(exp2_bytes),
        total_hdr_sz + len(exp0_bytes) + len(exp1_buf),
    )
    uasset = bytes(pre) + name_map + imp_bytes + bytes(e0_entry) + bytes(e1_entry) + bytes(e2_entry)
    return uasset, uexp


def _build_minimal_pe64_blob(
    sections_spec,
    delay_imports=None,
    image_base: int = 0x140000000,
) -> bytes:
    """بناء ثنائي PE64 خفيف بأقسام مخصصة واختيارياً جدول DELAY_IMPORT."""
    e_lfanew = 0x80
    num_sec = len(sections_spec)
    opt_sz = 240
    hdr_end = e_lfanew + 24 + opt_sz + num_sec * 40
    first_raw = ((hdr_end + 0x1FF) // 0x200) * 0x200
    total_buf = bytearray(first_raw)

    total_buf[:2] = b"MZ"
    struct.pack_into("<I", total_buf, 0x3C, e_lfanew)
    total_buf[e_lfanew : e_lfanew + 4] = b"PE\x00\x00"
    struct.pack_into("<HHIIIHH", total_buf, e_lfanew + 4, 0x8664, num_sec, 0x65000000, 0, 0, opt_sz, 0x22)
    opt_off = e_lfanew + 24
    struct.pack_into("<H", total_buf, opt_off, 0x020B)
    struct.pack_into("<Q", total_buf, opt_off + 24, image_base)
    struct.pack_into("<II", total_buf, opt_off + 32, 0x1000, 0x200)
    struct.pack_into("<I", total_buf, opt_off + 108, 16)

    cur_raw = first_raw
    cur_rva = 0x1000
    sec_tbl_off = opt_off + opt_sz
    sec_map = {}
    for idx, (name, payload, chars) in enumerate(sections_spec):
        raw_sz = max(0x200, ((len(payload) + 0x1FF) // 0x200) * 0x200)
        vsize = max(0x1000, len(payload))
        total_buf.extend(payload.ljust(raw_sz, b"\x00"))
        s = sec_tbl_off + idx * 40
        total_buf[s : s + 8] = name.encode("ascii")[:8].ljust(8, b"\x00")
        struct.pack_into("<IIII", total_buf, s + 8, vsize, cur_rva, raw_sz, cur_raw)
        struct.pack_into("<I", total_buf, s + 36, chars)
        sec_map[name] = (cur_rva, cur_raw)
        cur_raw += raw_sz
        cur_rva += ((vsize + 0xFFF) // 0x1000) * 0x1000

    if delay_imports and ".rdata" in sec_map:
        r_rva, r_raw = sec_map[".rdata"]
        dd_off = opt_off + 112
        d_off = r_raw + 0x100
        s_off = r_raw + 0x200
        d_rva = r_rva + 0x100
        if d_off + (len(delay_imports) + 1) * 32 <= len(total_buf) and s_off + 256 <= len(total_buf):
            struct.pack_into("<II", total_buf, dd_off + 13 * 8, d_rva, (len(delay_imports) + 1) * 32)
            str_cursor = s_off
            for idx, dll_name in enumerate(delay_imports):
                enc = dll_name.encode("ascii") + b"\x00"
                total_buf[str_cursor : str_cursor + len(enc)] = enc
                name_rva = r_rva + (str_cursor - r_raw)
                struct.pack_into("<II", total_buf, d_off + idx * 32, 1, name_rva)
                str_cursor += len(enc)

    struct.pack_into("<I", total_buf, opt_off + 56, cur_rva)
    return bytes(total_buf)


class Batch3UnrealHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        _clear_all_unreal_caches()

    def tearDown(self) -> None:
        _clear_all_unreal_caches()

    def test_unreal01_default_engine_seeding_and_no_shadowing(self) -> None:
        # 1. لعبة محزّمة بدون DefaultEngine.ini داخل .pak لا تنشئ ملفاً فارغاً يحجب الحزم
        with tempfile.TemporaryDirectory() as tmp1:
            proj = os.path.join(tmp1, "MyGame")
            paks = os.path.join(proj, "Content", "Paks")
            os.makedirs(paks, exist_ok=True)
            loc = build_locres_bytes([("HUD", "Ok", "Confirm")], version=3)
            with open(os.path.join(paks, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"MyGame/Content/Localization/Game/en/Game.locres": loc}, version=11))

            engine = EngineInfo(
                engine_name="Unreal Engine",
                supported=True,
                architecture="x64",
                game_dir=tmp1,
                data_dir=os.path.join(proj, "Content"),
            )
            res = UnrealInjector().inject(engine)
            self.assertTrue(res.success, res.message)
            ini_path = os.path.join(proj, "Config", "DefaultEngine.ini")
            self.assertFalse(os.path.exists(ini_path), "يجب عدم إنشاء DefaultEngine.ini غير مستخلص للحزم المغلفة")

        # 2. لعبة IoStore-only تحتوي DefaultEngine.ini داخل .utoc يتم استخلاصها مع حذف ArabicFontPath
        with tempfile.TemporaryDirectory() as tmp2:
            proj = os.path.join(tmp2, "EchoGame")
            paks = os.path.join(proj, "Content", "Paks")
            os.makedirs(paks, exist_ok=True)
            orig_ini = b"[/Script/EngineSettings.GameMapsSettings]\nGameDefaultMap=/Game/Entry\n"
            utoc_b, ucas_b = build_iostore_container_blobs(
                {"Config/DefaultEngine.ini": orig_ini},
                mount_point="../../../EchoGame/",
            )
            with open(os.path.join(paks, "pakchunk0-Windows.utoc"), "wb") as f:
                f.write(utoc_b)
            with open(os.path.join(paks, "pakchunk0-Windows.ucas"), "wb") as f:
                f.write(ucas_b)

            engine = EngineInfo(
                engine_name="Unreal Engine",
                supported=True,
                architecture="x64",
                game_dir=tmp2,
                data_dir=os.path.join(proj, "Content"),
            )
            res = UnrealInjector().inject(engine)
            self.assertTrue(res.success, res.message)
            ini_path = os.path.join(proj, "Config", "DefaultEngine.ini")
            self.assertTrue(os.path.isfile(ini_path))
            with open(ini_path, "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertIn("GameDefaultMap=/Game/Entry", txt)
            self.assertIn("+LocalizationPaths=%GAMEDIR%Content/Localization/Game", txt)
            self.assertNotIn("ArabicFontPath", txt)

            BackupManager.rollback(tmp2)
            self.assertFalse(os.path.exists(ini_path))

    def test_unreal04_19_aes_propagation_negative_cache_and_avx2_pe_scan(self) -> None:
        key = bytes(range(0x10, 0x30))
        key_hex = "0x" + key.hex()
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "CryptGame")
            paks = os.path.join(proj, "Content", "Paks")
            bin_dir = os.path.join(proj, "Binaries", "Win64")
            os.makedirs(paks, exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)

            # بناء EXE مزيف يحتوي نمط AVX2 vmovdqu (C5 FE 6F 05 [disp32]) يشير للمفتاح في .rdata
            key_rva = 0x2040
            disp32 = key_rva - 0x1007
            text_bytes = b"\xc5\xfe\x6f\x05" + struct.pack("<i", disp32) + b"\xc3"
            rdata_bytes = (b"\x00" * 0x40) + key + (b"\x00" * 64)
            exe_path = os.path.join(bin_dir, "CryptGame-Win64-Shipping.exe")
            with open(exe_path, "wb") as f:
                f.write(
                    _build_minimal_pe64_blob([
                        (".text", text_bytes, 0x60000020),
                        (".rdata", rdata_bytes, 0x40000040),
                    ])
                )

            loc = build_locres_bytes([("Menu", "Play", "Begin")], version=3)
            # 1. حزمة مشفرة الفهرس في مجلد منفصل بدون EXE لاختبار الكاش السلبي وملف .aes
            no_exe_paks = os.path.join(tmp, "NoExe", "Content", "Paks")
            os.makedirs(no_exe_paks, exist_ok=True)
            enc_idx_pak = os.path.join(no_exe_paks, "pakchunk0_idx-Windows.pak")
            with open(enc_idx_pak, "wb") as f:
                f.write(
                    _build_encrypted_pak_v8_blob(
                        {"NoExe/Content/Localization/Game/en/Game.locres": loc},
                        aes_key=key,
                        encrypt_index=True,
                        encrypt_entries=True,
                    )
                )

            # بدون مفتاح يُسجّل None، ثم إضافة ملف .aes لاحقاً يجد المفتاح دون أن يحجبه الكاش السلبي
            self.assertIsNone(resolve_pak_aes_key(enc_idx_pak))
            key_file = os.path.join(no_exe_paks, "custom_key.aes")
            with open(key_file, "w", encoding="utf-8") as f:
                f.write(key_hex + "\n")
            self.assertEqual(resolve_pak_aes_key(enc_idx_pak), key)
            os.remove(key_file)
            clear_aes_key_caches()

            # 2. حزمة بفهرس غير مشفر ومدخلات مشفرة تستفيد من المفتاح المسجّل للعبة
            unenc_idx_pak = os.path.join(paks, "pakchunk1_entry-Windows.pak")
            with open(unenc_idx_pak, "wb") as f:
                f.write(
                    _build_encrypted_pak_v8_blob(
                        {"CryptGame/Content/Localization/Game/en/Game.locres": loc},
                        aes_key=key,
                        encrypt_index=False,
                        encrypt_entries=True,
                    )
                )

            tester = _KeyTester(ctx=None, predicate=lambda k: k == key, max_tests=100)
            self.assertEqual(find_aes_key_in_pe_with_tester(exe_path, tester), key)

            # حاوية IoStore مشفرة تسترجع المفتاح عبر EXE AVX2
            utoc_b, ucas_b = build_iostore_container_blobs(
                {"CryptGame/Content/Localization/Game/en/Game.locres": loc},
                aes_key=key,
            )
            utoc_path = os.path.join(paks, "pakchunk0-Windows.utoc")
            with open(utoc_path, "wb") as f:
                f.write(utoc_b)
            with open(os.path.join(paks, "pakchunk0-Windows.ucas"), "wb") as f:
                f.write(ucas_b)

            c = parse_iostore_container(utoc_path, exe_path=exe_path, auto_resolve_key=True)
            self.assertIsNotNone(c)
            self.assertTrue(c.index_decrypted)
            self.assertEqual(c.aes_key, key)
            self.assertEqual(get_cached_container_aes_key(utoc_path), key)

            register_game_aes_key(tmp, key)
            self.assertEqual(get_registered_game_aes_key(tmp), key)
            extracted = extract_pak_entry_by_path(unenc_idx_pak, "CryptGame/Content/Localization/Game/en/Game.locres")
            self.assertIsNotNone(extracted)
            self.assertEqual(parse_locres_bytes(extracted[2]).namespaces[0].entries[0].text, "Begin")

            # التأكد من سقف _KeyTester وعدم الدوران اللانهائي
            cap_tester = _KeyTester(ctx=None, predicate=lambda _k: True, max_tests=3)
            outcomes = [cap_tester.test(bytes([idx]) * 32) for idx in range(5)]
            self.assertEqual(outcomes, [True, True, True, False, False])
            self.assertEqual(cap_tester._count, 3)
            self.assertIsNone(_scan_static_data_arrays(key + (b"\x00" * 992), {".data": (0, 1024, 0, 1024)}, cap_tester))
            static_tester = _KeyTester(ctx=None, predicate=lambda k: k == key, max_tests=10)
            self.assertEqual(
                _scan_static_data_arrays((b"\x00" * 16) + key + (b"\x00" * 976), {".data": (0, 1024, 0, 1024)}, static_tester),
                key,
            )

    def test_unreal05_06_ue54_datatable_and_iostore_only_extraction(self) -> None:
        uasset, uexp = _build_ue54_datatable_uasset_uexp()
        parsed = parse_datatable_uasset_pair(uasset, uexp, uasset_path="Game/Content/Data/DT_UE54.uasset")
        self.assertIsNotNone(parsed)
        self.assertEqual(parse_uasset_summary_and_names(uasset)["file_version_ue5"], 1012)
        self.assertEqual(len(parsed.fields), 2)
        self.assertEqual(parsed.fields[1].value, "Protect the northern gate before dawn.")

        p_uasset, p_uexp = patch_datatable_uasset_pair(
            parsed,
            {1: "احمِ البوابة الشمالية قبل الفجر."},
        )
        reparsed = parse_datatable_uasset_pair(p_uasset, p_uexp)
        self.assertIsNotNone(reparsed)
        self.assertEqual(reparsed.fields[1].value, "احمِ البوابة الشمالية قبل الفجر.")

        # تغليف DataTable داخل IoStore-only (بدون أي ملف .pak) والاستخراج منه عبر pipeline handler
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "IoDataGame")
            paks = os.path.join(proj, "Content", "Paks")
            os.makedirs(os.path.join(proj, "Binaries", "Win64"), exist_ok=True)
            os.makedirs(paks, exist_ok=True)
            utoc_b, ucas_b = build_iostore_container_blobs(
                {
                    "IoDataGame/Content/Data/DT_UE54.uasset": uasset,
                    "IoDataGame/Content/Data/DT_UE54.uexp": uexp,
                },
                mount_point="../../../",
            )
            utoc_path = os.path.join(paks, "pakchunk0-Windows.utoc")
            with open(utoc_path, "wb") as f:
                f.write(utoc_b)
            with open(os.path.join(paks, "pakchunk0-Windows.ucas"), "wb") as f:
                f.write(ucas_b)

            dt_scan = extract_unreal_datatable_strings(tmp, utoc_files=[utoc_path])
            self.assertEqual(len(dt_scan.assets), 1)
            self.assertIn("Protect the northern gate before dawn.", [fld.value for fld in dt_scan.assets[0].fields])

            cont = parse_iostore_container(utoc_path)
            self.assertIsNotNone(cont)
            _classify_datatable_text_render_rows([], {}, dt_scan.assets, tmp, resolved_iostore=[cont])
            self.assertFalse(dt_scan.assets[0].fields[0].is_text_render)

            handler = UnrealUassetDataTableFormatHandler()
            doc = handler.load(f"{utoc_path}::UASSET_DATATABLE/IoDataGame")
            self.assertGreaterEqual(len(doc.entries), 1)

    def test_unreal07_zen_header_custom_key_and_utf16_namespace(self) -> None:
        # 1. UE 4.26-4.27 FPackageSummary header slicing & small Zen keeps
        zen_ue4 = bytearray(512)
        struct.pack_into("<IIII", zen_ue4, 16, 0, 256, 64, 128)
        hdr_slice, hdr_sz = _get_zen_header_slice(bytes(zen_ue4))
        self.assertEqual(hdr_sz, 256)
        self.assertEqual(len(hdr_slice), 256)
        self.assertFalse(_should_skip_zen_media_header(b"\x01\x00\x00\x00" + b"SoundWaveData" * 400, full_size=2048))

        # 2. Custom non-GUID key في ETextHistoryType::Base مع نطاق UTF-16LE، ومفتاح BADKEY مرفوض بدون نطاق في EX_TextConst
        ns_u16 = "QuestUI".encode("utf-16-le") + b"\x00\x00"
        ns_hdr_u16 = struct.pack("<i", -(len("QuestUI") + 1)) + ns_u16
        key_valid = write_fstring("HUD.Main_Start")
        src_valid = write_fstring("Start Quest Now")
        blob = (
            b"\x00\x00\x00\x00\x00" + ns_hdr_u16 + key_valid + src_valid
            + b"\x00\x00"
            + b"\x29\x01\x1fNotAGuidSrc\x00\x1fBADKEY\x00\x1f\x00"
        )
        items = extract_ftexts_from_uasset_blob(blob, asset_path="Game/UI/TestWidget.uasset")
        self.assertEqual([(e.namespace, e.key, e.source) for e in items], [("QuestUI", "HUD.Main_Start", "Start Quest Now")])

    def test_unreal08_pak_v9_frozen_index_and_version_normalization(self) -> None:
        self.assertEqual(normalize_mod_pak_version(None), 8)
        self.assertEqual(normalize_mod_pak_version(2), 3)
        self.assertEqual(normalize_mod_pak_version(3), 3)
        self.assertEqual(normalize_mod_pak_version(4), 4)
        self.assertEqual(normalize_mod_pak_version(7), 4)
        self.assertEqual(normalize_mod_pak_version(8), 8)
        self.assertEqual(normalize_mod_pak_version(9), 8)
        self.assertEqual(normalize_mod_pak_version(11), 8)

        with tempfile.TemporaryDirectory() as tmp:
            pak_v9_path = os.path.join(tmp, "pakchunk0-WindowsNoEditor.pak")
            blob = build_unreal_pak_blob({"Game/Content/Data/Test.txt": b"Hello Pak v9!"}, version=9)
            with open(pak_v9_path, "wb") as f:
                f.write(blob)

            info = parse_pak_header_and_entries(pak_v9_path)
            self.assertIsNotNone(info)
            self.assertEqual(info.version, 9)
            extracted = extract_pak_entry_by_path(pak_v9_path, "Game/Content/Data/Test.txt")
            self.assertIsNotNone(extracted)
            self.assertEqual(extracted[2], b"Hello Pak v9!")

            utoc_path = os.path.join(tmp, "test_v4.utoc")
            with open(utoc_path, "wb") as f:
                f.write(build_utoc_blob(toc_entry_count=1, compression_methods=["Oodle"], version=4, compressed=True))
            uinfo = parse_utoc_header(utoc_path)
            self.assertIsNotNone(uinfo)
            self.assertEqual(uinfo.version, 4)
            self.assertIn("Oodle", uinfo.compression_methods)

    def test_unreal09_locres_cityhash64_and_bounds(self) -> None:
        self.assertEqual(cityhash64(b""), 0x9AE16A3B2F90404F)
        self.assertEqual(cityhash64(b"a"), 0xB3454265B6DF75E3)
        self.assertEqual(cityhash64(b"abc"), 0x24A5B3A074E7F369)
        self.assertNotEqual(unreal_cityhash64_utf16_hash("Combat"), unreal_str_crc32("Combat"))
        self.assertNotEqual(cityhash64(b"A" * 17), cityhash64(b"B" * 17))
        self.assertNotEqual(cityhash64(b"A" * 43), cityhash64(b"B" * 43))
        self.assertNotEqual(cityhash64(b"A" * 80), cityhash64(b"B" * 80))

        v3_blob = build_locres_bytes([("Combat", "Strike_01", "Critical Hit!")], version=VERSION_OPTIMIZED_CITYHASH64)
        ns_off = 16 + 1 + 8 + 4 + 4
        written_ns_hash = struct.unpack_from("<I", v3_blob, ns_off)[0]
        self.assertEqual(written_ns_hash, unreal_cityhash64_utf16_hash("Combat"))

        parsed_v3 = parse_locres_bytes(v3_blob)
        self.assertEqual(parsed_v3.namespaces[0].name_hash, unreal_cityhash64_utf16_hash("Combat"))
        self.assertEqual(parsed_v3.namespaces[0].entries[0].key_hash, unreal_cityhash64_utf16_hash("Strike_01"))
        self.assertEqual(parsed_v3.namespaces[0].entries[0].source_hash, unreal_str_crc32("Critical Hit!"))

        v2_blob = build_locres_bytes([("Menu", "PlayBtn", "Start")], version=VERSION_OPTIMIZED)
        v2_parsed = parse_locres_bytes(v2_blob)
        v3_inc = parse_locres_bytes(build_locres_bytes([("Menu", "PlayBtn", "ابدأ")], version=VERSION_OPTIMIZED_CITYHASH64))
        merged = _merge_locres_data(v2_parsed, v3_inc)
        self.assertEqual(merged.namespaces[0].name_hash, unreal_cityhash64_utf16_hash("Menu"))
        self.assertEqual(merged.namespaces[0].entries[0].key_hash, unreal_cityhash64_utf16_hash("PlayBtn"))

        with self.assertRaises(ValueError):
            parse_locres_bytes(v3_blob[:24])

    def test_unreal10_12_font_patcher_ue54_summary_and_icon_cjk_guards(self) -> None:
        self.assertTrue(is_icon_or_cjk_font(_build_sfnt_with_ranges([(0xE000, 0xE050)]), "IconFont"))
        self.assertTrue(
            is_icon_or_cjk_font(
                _build_sfnt_with_ranges([(0x3042, 0x3044), (0x4E00, 0x4E30), (0x65E5, 0x6730), (0xAC00, 0xAC10)]),
                "NotoSansJP",
            )
        )
        self.assertFalse(is_icon_or_cjk_font(_build_sfnt_with_ranges([(0x0041, 0x005A)]), "Roboto"))

        cff_font = _build_sfnt_with_ranges([(0x0041, 0x005A)], sfnt_magic=b"OTTO", units_per_em=1000)
        self.assertEqual(patch_sfnt_units_per_em(cff_font, 2048), cff_font)

        uasset, _uexp = _build_ue54_datatable_uasset_uexp()
        parsed = parse_uasset_summary_and_names(uasset)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["file_version_ue5"], 1012)
        orig_saved_val = struct.unpack_from("<i", uasset, parsed["saved_hash_off"])[0]
        orig_exp_off = parsed["export_offset"]
        head_buf = bytearray(uasset[:orig_exp_off])
        delta = 12
        patch_summary_offsets_after_name_resize(head_buf, parsed, delta)
        self.assertEqual(struct.unpack_from("<i", head_buf, parsed["saved_hash_off"])[0], orig_saved_val)
        new_exp_off = struct.unpack_from("<i", head_buf, parsed["export_offset_off"])[0]
        self.assertEqual(new_exp_off, orig_exp_off + delta)

        names = [n["name"] for n in parsed["names"]]
        tag_buf = (
            struct.pack("<ii", names.index("DialogueText"), 0)
            + struct.pack("<ii", names.index("StrProperty"), 0)
            + struct.pack("<i", 0)
            + struct.pack("<i", 16)
            + b"\x00"
            + (b"\x00" * 16)
        )
        tag = parse_uasset_property_tag(tag_buf, 0, len(tag_buf), names, file_version_ue5=1012)
        self.assertIsNotNone(tag)
        self.assertEqual(tag["name"], "DialogueText")
        self.assertEqual(tag["type"], "StrProperty")
        self.assertEqual(tag["prop_size"], 16)

    def test_unreal10_offline_ufont_multimip_multipage_and_iostore(self) -> None:
        arabic_ttf = resolve_arabic_font_path()
        self.assertIsNotNone(arabic_ttf)
        uasset, uexp = _build_multimip_multipage_offline_ufont()

        parsed_off = parse_offline_ufont_pair(uasset, uexp)
        self.assertIsNotNone(parsed_off)
        self.assertEqual(len(parsed_off.extra_exports_info), 1, "يجب رصد التصدير الإضافي متعدد الصفحات PageB")

        patched = patch_offline_ufont_pair(uasset, uexp, arabic_ttf)
        self.assertIsNotNone(patched, "فشل ترقيع أصل UFont متعدد Mip/الصفحات")
        p_uasset, p_uexp = patched

        reparsed = parse_offline_ufont_pair(p_uasset, p_uexp)
        self.assertIsNotNone(reparsed)
        self.assertIn(0x200E, reparsed.char_remap)
        self.assertIn(0xFE8D, reparsed.char_remap)
        # التحقق من صحة جدول التصديرات بالكامل بعد الإزاحة
        p_sum = parse_uasset_summary_and_names(p_uasset)
        self.assertIsNotNone(p_sum)
        self.assertEqual(p_sum["export_count"], 3)

        # اختبار IoStore-only في patch_game_offline_ufonts
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "OffIoGame")
            paks = os.path.join(proj, "Content", "Paks")
            os.makedirs(paks, exist_ok=True)
            utoc_b, ucas_b = build_iostore_container_blobs(
                {
                    "OffIoGame/Content/Fonts/OfflineUI.uasset": uasset,
                    "OffIoGame/Content/Fonts/OfflineUI.uexp": uexp,
                },
                mount_point="../../../",
            )
            utoc_p = os.path.join(paks, "pakchunk0-Windows.utoc")
            with open(utoc_p, "wb") as f:
                f.write(utoc_b)
            with open(os.path.join(paks, "pakchunk0-Windows.ucas"), "wb") as f:
                f.write(ucas_b)

            out_entries, patched_cnt, warns = patch_game_offline_ufonts(
                game_dir=tmp,
                ttf_path=arabic_ttf,
                pak_files=[],
                utoc_files=[utoc_p],
            )
            self.assertEqual(patched_cnt, 1, warns)
            self.assertIn("OffIoGame/Content/Fonts/OfflineUI.uasset", out_entries)

    def test_unreal11_additive_game_ini_and_staging_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ini_path = os.path.join(tmp, "Saved", "Config", "Windows", "Game.ini")
            staging_dir = os.path.join(BackupManager.get_state_dir(tmp), "unreal_staging")
            os.makedirs(staging_dir, exist_ok=True)
            with open(os.path.join(staging_dir, "manifest.json"), "w", encoding="utf-8") as f:
                f.write("{}")

            _write_game_ini_localization_override(
                tmp, ini_path, ["%GAMEDIR%Content/Localization/ArabicOverride"]
            )
            with open(ini_path, "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertIn("+LocalizationPaths=%GAMEDIR%Content/Localization/ArabicOverride", txt)
            self.assertTrue(os.access(ini_path, os.W_OK))

            BackupManager.rollback(tmp)
            self.assertFalse(os.path.exists(ini_path))
            self.assertFalse(os.path.exists(staging_dir))

    def test_unreal14_15_16_17_detection_anticheat_and_priority(self) -> None:
        # 1. Anti-cheat عميق (Depth 4) + DELAY_IMPORT + منع الإيجابية الخاطئة ResearchLab
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = os.path.join(tmp, "Game", "Binaries", "Win64")
            nested_ac = os.path.join(tmp, "Game", "Plugins", "ThirdParty", "AC", "SGuard64.dll")
            os.makedirs(exe_dir, exist_ok=True)
            os.makedirs(os.path.dirname(nested_ac), exist_ok=True)
            with open(os.path.join(exe_dir, "ResearchLab.dll"), "wb") as f:
                f.write(b"ok")
            self.assertIsNone(_detect_anti_cheat(tmp, exe_dir, []))

            with open(nested_ac, "wb") as f:
                f.write(b"ac")
            self.assertIsNotNone(_detect_anti_cheat(tmp, exe_dir, []))

            pe_delay = _build_minimal_pe64_blob(
                [(".text", b"\xc3", 0x60000020), (".rdata", b"\x00" * 1024, 0x40000040)],
                delay_imports=["EasyAntiCheat_x64.dll"],
            )
            parsed_pe = _parse_pe64(pe_delay)
            self.assertIsNotNone(parsed_pe)
            self.assertIn("EasyAntiCheat_x64.dll", parsed_pe["imported_dlls"])
            self.assertIsNotNone(_detect_anti_cheat(tmp, exe_dir, parsed_pe["imported_dlls"]))

        # 2. أولوية حزم الترقيع _P / _0_P / _1_P
        order = [
            "pakchunk0-Windows.pak",
            "pakchunk0-Windows_P.pak",
            "pakchunk0-Windows_0_P.pak",
            "pakchunk0-Windows_1_P.pak",
        ]
        ranked = sorted(order, key=pak_patch_priority)
        self.assertEqual(ranked, order)

        # 3. تخطيط المحرك: WinArm64 + تجاهل ~mods بالجزء الدقيق + منع Engine/Content/Paks + UE5 monolithic via PE
        with tempfile.TemporaryDirectory() as tmp:
            proj_bin = os.path.join(tmp, "ArmGame", "Binaries", "WinArm64")
            proj_paks = os.path.join(tmp, "ArmGame", "Content", "Paks")
            mods_dir = os.path.join(proj_paks, "~mods")
            non_mods_dir = os.path.join(proj_paks, "MyModsNotTilde")
            eng_paks = os.path.join(tmp, "Engine", "Content", "Paks")
            sup_content = os.path.join(tmp, "Support", "Content")
            os.makedirs(proj_bin, exist_ok=True)
            os.makedirs(mods_dir, exist_ok=True)
            os.makedirs(non_mods_dir, exist_ok=True)
            os.makedirs(eng_paks, exist_ok=True)
            os.makedirs(sup_content, exist_ok=True)

            rsrc = b"\xbd\x04\xef\xfe" + struct.pack("<III", 0x10000, (5 << 16) | 3, 0) + b"\x00" * 16
            exe_p = os.path.join(proj_bin, "ArmGame-WinArm64-Shipping.exe")
            with open(exe_p, "wb") as f:
                f.write(_build_minimal_pe64_blob([(".text", b"\xc3", 0x60000020), (".rsrc", rsrc, 0x40000040)]))

            loc = build_locres_bytes([("HUD", "Title", "Main Menu")], version=3)
            with open(os.path.join(proj_paks, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"ArmGame/Content/Localization/Game/fr/Game.locres": loc}, version=11))
            with open(os.path.join(mods_dir, "user_mod.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"dummy": b"x"}, version=11))
            with open(os.path.join(non_mods_dir, "pakchunk1-Windows.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"dummy": b"y"}, version=11))
            with open(os.path.join(eng_paks, "engine.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"Engine/dummy": b"z"}, version=11))

            layout = find_unreal_layout(tmp)
            self.assertEqual(layout.ue_major, 5)
            self.assertEqual(os.path.abspath(layout.content_dir), os.path.abspath(os.path.join(tmp, "ArmGame", "Content")))
            basenames = [os.path.basename(p) for p in layout.pak_files]
            self.assertIn("pakchunk0-Windows.pak", basenames)
            self.assertIn("pakchunk1-Windows.pak", basenames)
            self.assertNotIn("user_mod.pak", basenames)
            self.assertNotIn("engine.pak", basenames)

            # 4. UNREAL-16: وجود fr/Game.locres فقط لا يحجب استخراج FText
            uasset_ftext = (
                UASSET_MAGIC_BYTES
                + b"\x00" * 32
                + b"\x00\x00\x00\x00\x00"
                + write_fstring("QuestUI")
                + write_fstring("00112233445566778899AABBCCDDEEFF")
                + write_fstring("Explore Ruins")
            )
            with open(os.path.join(non_mods_dir, "pakchunk1-Windows.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"ArmGame/Content/UI/Quest.uasset": uasset_ftext}, version=11))
            cands, _hints = UnrealLanguageScanner().scan(
                EngineInfo(
                    engine_name="Unreal Engine",
                    supported=True,
                    architecture="x64",
                    game_dir=tmp,
                )
            )
            formats = [c.format_name for c in cands]
            self.assertIn("unreal_uasset_ftext", formats)

    def test_unreal20_6_cloned_by_pkg_same_leaf_name_disambiguation(self) -> None:
        # اختبار عدم تصادم مساري حزمتين مختلفتين تتشاركان اسم الكائن "Main" عند الاستنساخ
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "DualFontGame")
            paks = os.path.join(proj, "Content", "Paks")
            os.makedirs(paks, exist_ok=True)
            ua1, ue1 = _build_ufontface_uasset_uexp("/Game/UI/Fonts/Main", "Main")
            ua2, ue2 = _build_ufontface_uasset_uexp("/Game/HUD/Fonts/Main", "Main")
            latin_ttf = _build_sfnt_with_ranges([(0x0020, 0x007E)])
            with open(os.path.join(paks, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "DualFontGame/Content/UI/Fonts/Main.uasset": ua1,
                            "DualFontGame/Content/UI/Fonts/Main.uexp": ue1,
                            "DualFontGame/Content/HUD/Fonts/Main.uasset": ua2,
                            "DualFontGame/Content/HUD/Fonts/Main.uexp": ue2,
                            "DualFontGame/Content/Fonts/Main.ufont": latin_ttf,
                        },
                        version=11,
                    )
                )

            engine = EngineInfo(
                engine_name="Unreal Engine",
                supported=True,
                architecture="x64",
                game_dir=tmp,
                data_dir=os.path.join(proj, "Content"),
            )
            res = UnrealInjector().inject(engine)
            self.assertTrue(res.success, res.message)
            eng_ini_win = os.path.join(proj, "Saved", "Config", "Windows", "Engine.ini")
            eng_ini_noe = os.path.join(proj, "Saved", "Config", "WindowsNoEditor", "Engine.ini")
            eng_ini = eng_ini_win if os.path.isfile(eng_ini_win) else eng_ini_noe
            self.assertTrue(os.path.isfile(eng_ini), res.output_files)
            with open(eng_ini, "r", encoding="utf-8") as f:
                ini_txt = f.read()
            self.assertIn('OldName="/Game/UI/Fonts/Main"', ini_txt)
            self.assertIn('OldName="/Game/HUD/Fonts/Main"', ini_txt)
            self.assertIn('NewName="/Game/Localization/ArabicFonts/Main"', ini_txt)
            self.assertIn('NewName="/Game/Localization/ArabicFonts/Main_', ini_txt)

    def test_unreal20_python_hardening_items(self) -> None:
        # 1. _LazyCompressionBlocks indexing & slicing without eager allocation
        raw_blk = (
            (10).to_bytes(5, "little") + (5).to_bytes(3, "little") + (5).to_bytes(3, "little") + bytes([0])
            + (20).to_bytes(5, "little") + (8).to_bytes(3, "little") + (8).to_bytes(3, "little") + bytes([1])
        )
        lazy = _LazyCompressionBlocks(raw_blk, 2, 12)
        self.assertEqual(len(lazy), 2)
        self.assertEqual(lazy[0].offset, 10)
        self.assertEqual(lazy[1].compression_method_index, 1)
        self.assertEqual([b.offset for b in lazy[0:2]], [10, 20])

        # 2. _try_zstd_decompress with mocked backend returning exact expected_size
        class _MockZstd:
            def decompress(self, chunk, max_output_size=0):
                return b"ZSTD_OK!"

        with patch("engines.unreal.pak_parser._get_zstd_module", return_value=_MockZstd()):
            self.assertEqual(_try_zstd_decompress(b"\x28\xb5\x2f\xfd" + b"\x00" * 16, 8), b"ZSTD_OK!")

        # 3. exe_loctext_extractor scoped denylist + CMOVcc conditional branch
        self.assertFalse(_is_engine_namespace("WaterWorld"))
        self.assertFalse(_is_engine_namespace("CoreRPG"))
        self.assertFalse(_is_engine_namespace("ChaosQuest"))
        self.assertTrue(_is_engine_namespace("Water"))
        self.assertTrue(_is_engine_namespace("Core"))
        self.assertTrue(_is_engine_namespace("Water.Depth"))
        self.assertTrue(_is_engine_namespace("UE::Audio"))

        with tempfile.TemporaryDirectory() as tmp:
            strings_blob = bytearray(b"\x00\x00")
            str_offsets = {}
            for s in ("InputKeys", "QuestUI", "K_A", "Val Alpha", "K_B", "Val Beta", "K1", "S1", "K2", "S2", "K3", "S3"):
                str_offsets[s] = len(strings_blob)
                strings_blob.extend(s.encode("utf-16-le") + b"\x00\x00")
            rdata_rva = 0x2000
            text_rva = 0x1000
            loctext_rva = text_rva + 0x300
            code = bytearray(0x400)
            p = 0

            def emit_lea(reg_idx: int, target_str: str) -> None:
                nonlocal p
                rex = 0x4C if reg_idx >= 8 else 0x48
                modrm = 0x05 | ((reg_idx & 7) << 3)
                disp = (rdata_rva + str_offsets[target_str]) - (text_rva + p + 7)
                code[p : p + 7] = bytes([rex, 0x8D, modrm]) + struct.pack("<i", disp)
                p += 7

            def emit_call(target_rva: int) -> None:
                nonlocal p
                disp = target_rva - (text_rva + p + 5)
                code[p : p + 5] = b"\xe8" + struct.pack("<i", disp)
                p += 5

            for k, s in (("K1", "S1"), ("K2", "S2"), ("K3", "S3")):
                emit_lea(2, "InputKeys")
                emit_lea(8, k)
                emit_lea(9, s)
                emit_call(loctext_rva)
                p += 1

            emit_lea(2, "QuestUI")
            emit_lea(8, "K_A")
            emit_lea(9, "Val Alpha")
            emit_lea(0, "K_B")
            emit_lea(10, "Val Beta")
            code[p : p + 4] = b"\x4c\x0f\x45\xc0"
            p += 4
            code[p : p + 4] = b"\x4d\x0f\x45\xca"
            p += 4
            emit_call(loctext_rva)

            code[0x300] = 0xC3
            exe_p = os.path.join(tmp, "CmovGame-Win64-Shipping.exe")
            with open(exe_p, "wb") as f:
                f.write(_build_minimal_pe64_blob([(".text", bytes(code), 0x60000020), (".rdata", bytes(strings_blob), 0x40000040)]))
            res = extract_unreal_exe_loctext(exe_p, project_name="QuestUI")
            extracted_pairs = {(e.key, e.source) for e in res.entries}
            self.assertIn(("K_A", "Val Alpha"), extracted_pairs)
            self.assertIn(("K_B", "Val Beta"), extracted_pairs)

        # 4. update_arabic_font بدون staging يحافظ على .locres الموجودة داخل ~mods/z_ArabicL10n_P.pak
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "FontPresGame")
            paks = os.path.join(proj, "Content", "Paks")
            mods_dir = os.path.join(paks, "~mods")
            os.makedirs(mods_dir, exist_ok=True)
            loc_en = build_locres_bytes([("HUD", "SavedKey", "Keep Me!")], version=3)
            mod_pak = os.path.join(mods_dir, "z_ArabicL10n_P.pak")
            with open(mod_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "FontPresGame/Content/Localization/Game/en/Game.locres": loc_en,
                            "FontPresGame/Content/Slate/Fonts/OldFont.ttf": b"OLDFONT",
                        },
                        version=4,
                    )
                )
            with open(os.path.join(paks, "pakchunk0-WindowsNoEditor.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"FontPresGame/Content/Data/Stub.txt": b"1"}, version=4))

            custom_ttf = resolve_arabic_font_path()
            self.assertIsNotNone(custom_ttf)
            engine = EngineInfo(
                engine_name="Unreal Engine",
                supported=True,
                architecture="x64",
                game_dir=tmp,
                data_dir=os.path.join(proj, "Content"),
            )
            upd = UnrealInjector().update_arabic_font(engine, custom_font_path=custom_ttf)
            self.assertTrue(upd.success, upd.message)
            preserved = extract_pak_entry_by_path(mod_pak, "FontPresGame/Content/Localization/Game/en/Game.locres")
            self.assertIsNotNone(preserved, "update_arabic_font بدون staging مسح .locres المحقونة!")
            self.assertEqual(parse_locres_bytes(preserved[2]).namespaces[0].entries[0].text, "Keep Me!")
            self.assertEqual(parse_pak_header_and_entries(mod_pak).version, 4)

    def test_batch3_reviewer_regression_guards(self) -> None:
        """حراسة جميع حالات الحافة الحساسة التي رصدتها المراجعة المستقلة لـ Batch 3."""
        # 1. High #1: UE 5.4 حقيقي (file_ver_ue5=1012 بدون SavedHash ومع PackageGuid 16B) لا ينزاح 16 بايت
        names_ue54 = ["None", "/Game/UI/T", "/Script/CoreUObject", "Package", "/Script/Engine", "Class", "DataTable", "Default__DataTable", "T"]
        nmap = b"".join(write_fstring(n) + struct.pack("<HH", *ue_fname_hashes(n)) for n in names_ue54)
        imp_b = struct.pack("<iiiiiii", 2, 0, 3, 0, 0, 4, 0) + struct.pack("<iiiiiii", 2, 0, 5, 0, 0, 6, 0)
        pre = bytearray()
        pre += struct.pack("<Iiiii", UASSET_MAGIC, -8, 0, 522, 1012)
        pre += struct.pack("<i", 0)  # LicenseeVersion
        tot_off = len(pre)
        pre += struct.pack("<i", 0)  # TotalHeaderSize (لا يوجد SavedHash؛ TotalHeaderSize قبل CustomVersions؟ في UE5.4 بدون SavedHash: CustomVersions بعد Licensee ثم TotalHeaderSize)
        # في parse_uasset_summary_and_names: عندما saved_hash_off is None يقرأ CustomVersions (4) ثم TotalHeaderSize (4)
        pre = pre[:tot_off] + struct.pack("<ii", 0, 0)  # CustomVersionsCount=0 + TotalHeaderSize
        tot_off += 4
        pre += write_fstring("None") + struct.pack("<I", 0x80000000)
        nc_off = len(pre)
        pre += struct.pack("<ii", len(names_ue54), 0)  # NameCount, NameOffset
        pre += struct.pack("<iiii", 0, 0, 0, 0)  # SoftObjectPaths + GatherableTextData
        ec_off = len(pre)
        pre += struct.pack("<iiii", 1, 0, 2, 0)  # ExpCnt=1, ExpOff, ImpCnt=2, ImpOff
        dep_off = len(pre)
        pre += struct.pack("<iiii", 0, 0, 0, 0)  # Depends, SoftPkgCnt, SoftPkgOff, Searchable
        pre += struct.pack("<i", 0)  # ThumbnailTableOffset
        guid_off = len(pre)
        pre += b"\xAB" * 16  # 16-byte PackageGuid في UE 5.4 قبل VER_UE5_PACKAGE_SAVED_HASH (1016)
        eng_s = write_fstring("")
        pre += struct.pack("<i", 0) + struct.pack("<HHHI", 5, 4, 0, 0) + eng_s + struct.pack("<HHHI", 5, 4, 0, 0) + eng_s
        pre += struct.pack("<iiii", 0, 0, 0, 0)  # CompFlags, Chunks, PkgSrc, AddPkgs
        areg_off = len(pre)
        pre += struct.pack("<i", 0)
        bulk_off = len(pre)
        pre += struct.pack("<q", 0)
        wtile_off = len(pre)
        pre += struct.pack("<iiii", 0, 0, 0, 0)  # WorldTile, ChunkCnt, PreloadCnt, PreloadOff
        pre += struct.pack("<i", len(names_ue54))  # NamesReferencedFromExportDataCount
        ptoc_off = len(pre)
        pre += struct.pack("<q", 0)
        dres_off = len(pre)
        pre += struct.pack("<i", 0)

        nm_off = len(pre)
        im_off = nm_off + len(nmap)
        ex_off = im_off + len(imp_b)
        tot_sz = ex_off + 96
        struct.pack_into("<i", pre, tot_off, tot_sz)
        struct.pack_into("<i", pre, nc_off + 4, nm_off)
        struct.pack_into("<i", pre, ec_off + 4, ex_off)
        struct.pack_into("<i", pre, ec_off + 12, im_off)
        struct.pack_into("<i", pre, dep_off, tot_sz)
        struct.pack_into("<i", pre, areg_off, tot_sz)
        struct.pack_into("<i", pre, wtile_off, tot_sz)
        struct.pack_into("<i", pre, wtile_off + 12, tot_sz)
        struct.pack_into("<q", pre, ptoc_off, tot_sz + 8)
        struct.pack_into("<i", pre, dres_off, tot_sz)
        struct.pack_into("<q", pre, bulk_off, tot_sz + 32)
        exp_b = bytearray(96)
        struct.pack_into("<iiiiiiiqq", exp_b, 0, -2, 0, 0, 0, 8, 0, 1, 32, tot_sz)
        ue54_ua = bytes(pre) + nmap + imp_b + bytes(exp_b)
        parsed_ue54 = parse_uasset_summary_and_names(ue54_ua)
        self.assertIsNotNone(parsed_ue54)
        self.assertIsNone(parsed_ue54["saved_hash_off"])
        self.assertEqual(parsed_ue54["bulk_data_start_off_parsed"], bulk_off)
        self.assertIn(areg_off, parsed_ue54["summary_offset_fields_32"])
        self.assertIn(dres_off, parsed_ue54["summary_offset_fields_32"])
        self.assertIn(ptoc_off, parsed_ue54["summary_offset_fields_64"])
        head54 = bytearray(ue54_ua[:ex_off])
        patch_summary_offsets_after_name_resize(head54, parsed_ue54, 16)
        self.assertEqual(head54[guid_off : guid_off + 16], b"\xAB" * 16)
        self.assertEqual(struct.unpack_from("<i", head54, ec_off + 4)[0], ex_off + 16)
        self.assertEqual(struct.unpack_from("<i", head54, areg_off)[0], tot_sz + 16)
        self.assertEqual(struct.unpack_from("<q", head54, ptoc_off)[0], tot_sz + 24)
        # BulkDataStartOffset محمي عمداً في protected_ranges ليُحدثه مستدعي إعادة التصدير دون تكرار الجمع
        self.assertEqual(struct.unpack_from("<q", head54, bulk_off)[0], tot_sz + 32)

        # 2. High #2: صفحة Texture2D إضافية متعددة Mip (NumMips=2 + SizeZ=1) تحافظ على إزاحة Mip 1 بعد التصحيح
        from engines.unreal.offline_font_patcher import _parse_extra_texture2d_export_offsets

        pf_s = write_fstring("PF_G8")
        pnames = ["None", "ImportedSize", "StructProperty", "IntPoint", "PF_G8"]
        nfn = lambda idx: struct.pack("<ii", idx, 0)
        e2_props = (
            nfn(1) + nfn(2) + struct.pack("<ii", 8, 0) + nfn(3) + (b"\x00" * 16) + b"\x00" + struct.pack("<ii", 16, 16)
            + nfn(0) + struct.pack("<i", 0) + b"\x01\x00\x01\x00" + struct.pack("<i", 1) + nfn(4)
        )
        m_hdr = struct.pack("<iii", 16, 16, 1) + pf_s + struct.pack("<iii", 0, 2, 1)
        m0_pay_rel = len(e2_props) + 8 + len(m_hdr) + 20
        m0_pix = b"\x11" * 256
        m1_off_rel = m0_pay_rel + len(m0_pix) + 12 + 4  # SizeX, SizeY, SizeZ(1) + mip1_cooked(1)
        m1_pay_rel = m1_off_rel + 20
        m1_pix = b"\x22" * 64
        m1_tail = struct.pack("<iii", 8, 8, 1) + nfn(0)
        e2_tot = m1_pay_rel + len(m1_pix) + len(m1_tail)
        e2_fbase = 2000
        e2_buf = (
            e2_props
            + struct.pack("<q", e2_fbase + e2_tot - 8)
            + m_hdr
            + struct.pack("<iiiq", 72, 256, 256, e2_fbase + m0_pay_rel)
            + m0_pix
            + struct.pack("<iii", 16, 16, 1)
            + struct.pack("<i", 1)
            + struct.pack("<iiiq", 72, 64, 64, e2_fbase + m1_pay_rel)
            + m1_pix
            + m1_tail
        )
        ex_res = _parse_extra_texture2d_export_offsets(e2_buf, e2_fbase, pnames, file_version_ue5=0, mip_has_size_z=True)
        self.assertIsNotNone(ex_res)
        self.assertEqual(len(ex_res["mip_offset_fields"]), 2, "يجب استخراج إزاحتي Mip 0 وMip 1 في الصفحة الإضافية")

        # 3. High #3: حزمة ترقيع *_P.pak تحجب الأصل المتجاوَر لنفس المسار عند استخراج FText
        with tempfile.TemporaryDirectory() as tmp:
            paks = os.path.join(tmp, "OvGame", "Content", "Paks")
            os.makedirs(paks, exist_ok=True)
            base_blob = (
                UASSET_MAGIC_BYTES + b"\x00" * 16 + b"\x00\x00\x00\x00\x00"
                + write_fstring("UI") + write_fstring("00001111222233334444555566667777") + write_fstring("Old Base Line")
            )
            patch_blob = (
                UASSET_MAGIC_BYTES + b"\x00" * 16 + b"\x00\x00\x00\x00\x00"
                + write_fstring("UI") + write_fstring("88889999AAAABBBBCCCCDDDDEEEEFFFF") + write_fstring("Patched Override Only")
            )
            with open(os.path.join(paks, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"OvGame/Content/UI/Menu.uexp": base_blob}, version=11))
            with open(os.path.join(paks, "pakchunk0-Windows_P.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"OvGame/Content/UI/Menu.uexp": patch_blob}, version=11))
            ft_res = extract_unreal_uasset_ftexts(tmp, pak_files=[os.path.join(paks, "pakchunk0-Windows.pak"), os.path.join(paks, "pakchunk0-Windows_P.pak")])
            srcs = [e.source for e in ft_res.entries]
            self.assertIn("Patched Override Only", srcs)
            self.assertNotIn("Old Base Line", srcs)

        # 4. Medium #1 & #2: PE >= 4096 bytes على مسار mmap + AVX2 C5 7E 6F (ymm8..15) + Zero fallback
        key = bytes(range(0x20, 0x40))
        with tempfile.TemporaryDirectory() as tmp:
            key_rva = 0x2080
            disp32 = key_rva - 0x1007
            text_sec = b"\xc5\x7e\x6f\x05" + struct.pack("<i", disp32) + b"\xc3"
            rdata_sec = (b"\x00" * 0x80) + key + (b"\x00" * 4096)  # يتجاوز 4096 بايت لتفعيل mmap
            exe_p = os.path.join(tmp, "BigMapped.exe")
            with open(exe_p, "wb") as f:
                f.write(_build_minimal_pe64_blob([(".text", text_sec, 0x60000020), (".rdata", rdata_sec, 0x40000040)]))
            self.assertGreaterEqual(os.path.getsize(exe_p), 4096)
            tester = _KeyTester(ctx=None, predicate=lambda k: k == key, max_tests=50)
            self.assertEqual(find_aes_key_in_pe_with_tester(exe_p, tester), key)

        # 5. Medium #3: Python 3.14 compression.zstd.ZstdDecompressor(max_length=...) fallback
        class _Py314ZstdMod:
            class ZstdDecompressor:
                def decompress(self, data, max_length=-1):
                    return b"PY314OK"

        with patch("engines.unreal.pak_parser._get_zstd_module", return_value=_Py314ZstdMod()):
            self.assertEqual(_try_zstd_decompress(b"\x28\xb5\x2f\xfd\x00\x00", 7), b"PY314OK")

        # 6. Medium #4 & #5: early rollback cleans unreal_staging & update_arabic_font preserves non-font entries under custom mount_point
        with tempfile.TemporaryDirectory() as tmp:
            stg_dir = os.path.join(BackupManager.get_state_dir(tmp), "unreal_staging")
            os.makedirs(stg_dir, exist_ok=True)
            with open(os.path.join(stg_dir, "orphan.tmp"), "wb") as f:
                f.write(b"1")
            BackupManager.rollback(tmp)
            self.assertFalse(os.path.exists(stg_dir))

            proj = os.path.join(tmp, "EchoMount")
            paks = os.path.join(proj, "Content", "Paks")
            mods_dir = os.path.join(paks, "~mods")
            os.makedirs(mods_dir, exist_ok=True)
            loc_b = build_locres_bytes([("UI", "K", "Preserve Mount")], version=3)
            mod_pak = os.path.join(mods_dir, "z_ArabicL10n_P.pak")
            with open(mod_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {"Content/Localization/Game/ar/Game.locres": loc_b},
                        mount_point="../../../EchoMount/",
                        version=8,
                    )
                )
            with open(os.path.join(paks, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(build_unreal_pak_blob({"EchoMount/Content/Stub.txt": b"x"}, version=8))
            ttf = resolve_arabic_font_path()
            eng = EngineInfo(engine_name="Unreal Engine", supported=True, architecture="x64", game_dir=tmp, data_dir=os.path.join(proj, "Content"))
            upd = UnrealInjector().update_arabic_font(eng, custom_font_path=ttf)
            self.assertTrue(upd.success, upd.message)
            info = parse_pak_header_and_entries(mod_pak)
            paths = [e.path for e in info.entries]
            self.assertIn("EchoMount/Content/Localization/Game/ar/Game.locres", paths)
            self.assertFalse(any("EchoMount/EchoMount" in p for p in paths))

    def test_unreal3_detection_reports_unsupported_and_ignores_redist(self) -> None:
        from engines.registry import detect_engine_adapter
        from engines.unreal.detector import UnrealDetector

        pe32_buf = bytearray(256)
        pe32_buf[0:2] = b"MZ"
        struct.pack_into("<I", pe32_buf, 0x3C, 0x80)
        pe32_buf[0x80:0x84] = b"PE\x00\x00"
        struct.pack_into("<H", pe32_buf, 0x84, 0x014C)
        pe32 = bytes(pe32_buf)

        with tempfile.TemporaryDirectory() as tmp:
            redist_dir = os.path.join(tmp, "Binaries", "Redist")
            win32_dir = os.path.join(tmp, "Binaries", "Win32")
            eng_cfg = os.path.join(tmp, "Engine", "Config")
            cooked_dir = os.path.join(tmp, "P13", "CookedPC")
            loc_dir = os.path.join(tmp, "P13", "Localization", "INT")
            for d in (redist_dir, win32_dir, eng_cfg, cooked_dir, loc_dir):
                os.makedirs(d, exist_ok=True)

            main_exe = os.path.join(win32_dir, "SampleUE3.exe")
            launcher_exe = os.path.join(win32_dir, "SampleUE3Launcher.exe")
            with open(main_exe, "wb") as f:
                f.write(pe32)
            with open(launcher_exe, "wb") as f:
                f.write(pe32 + b"\x00" * 4096)
            with open(os.path.join(redist_dir, "UE3Redist.exe"), "wb") as f:
                f.write(pe32)
            with open(os.path.join(eng_cfg, "BaseEngine.ini"), "w", encoding="utf-8") as f:
                f.write("[URL]\n")
            with open(os.path.join(cooked_dir, "P13_LOC_INT.upk"), "wb") as f:
                f.write(b"\xC1\x83\x2A\x9E")
            with open(os.path.join(loc_dir, "P13.int"), "w", encoding="utf-8") as f:
                f.write("[Menu]\nm_Play=Play\n")

            _adapter, info = detect_engine_adapter(tmp)
            self.assertFalse(info.supported)
            self.assertEqual(info.engine_name, "Unreal Engine 3")
            self.assertEqual(info.architecture, "x86")
            self.assertIn("UE3", info.scripting_backend)
            self.assertEqual(os.path.abspath(info.exe_path or ""), os.path.abspath(main_exe))
            self.assertIn("Unreal Engine 3", info.unsupported_reason or "")
            self.assertIn("Unreal Engine 4", info.unsupported_reason or "")

        with tempfile.TemporaryDirectory() as empty_dir:
            self.assertEqual(UnrealDetector().detect(empty_dir).engine_name, "Unreal Engine")
            _a, unk = detect_engine_adapter(empty_dir)
            self.assertEqual(unk.engine_name, "Unknown")

    def test_plugin_locres_does_not_suppress_ftext_extraction_and_subproject_prefix(self) -> None:
        from core.pipeline import AutoTranslatorPipeline
        from engines.unreal.adapter import UnrealAdapter
        from formats.locres_handler import build_locmeta_bytes, build_locres_bytes, parse_locmeta_bytes
        from translators.google_batch import GoogleBatchTranslator

        _clear_all_unreal_caches()

        def _build_pe_with_version(major: int, minor: int) -> bytes:
            rsrc = b"\x00" * 16 + struct.pack("<IIII", 0xFEEF04BD, 0x00010000, (major << 16) | minor, 0) + b"\x00" * 32
            buf = bytearray(0x400 + len(rsrc))
            buf[0:2] = b"MZ"
            struct.pack_into("<I", buf, 0x3C, 0x80)
            buf[0x80:0x84] = b"PE\x00\x00"
            struct.pack_into("<H", buf, 0x84, 0x8664)
            struct.pack_into("<H", buf, 0x86, 1)
            struct.pack_into("<H", buf, 0x94, 0xF0)
            sec_off = 0x80 + 24 + 0xF0
            buf[sec_off : sec_off + 8] = b".rsrc\x00\x00\x00"
            struct.pack_into("<IIII", buf, sec_off + 8, len(rsrc), 0x1000, len(rsrc), 0x400)
            buf[0x400 : 0x400 + len(rsrc)] = rsrc
            return bytes(buf)

        def _build_ue4_menu_uasset(text_val: str, guid_hex: str) -> bytes:
            # Minimal non-split uasset with TextProperty + FText Base (Flags=8, HistoryType=0, empty ns, 32-hex key)
            ftext_blob = (
                struct.pack("<IB", 8, 0)
                + write_fstring("")
                + write_fstring(guid_hex)
                + write_fstring(text_val)
            )
            return UASSET_MAGIC_BYTES + b"\x00" * 16 + b"TextProperty\x00" + ftext_blob

        with tempfile.TemporaryDirectory() as tmp_root, tempfile.TemporaryDirectory() as tmp_local:
            os.makedirs(os.path.join(tmp_root, "Engine", "Binaries"), exist_ok=True)
            proj_dir = os.path.join(tmp_root, "MyGame")
            bin_dir = os.path.join(proj_dir, "Binaries", "Win64")
            paks_dir = os.path.join(proj_dir, "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            exe_path = os.path.join(bin_dir, "MyGame-Win64-Shipping.exe")
            with open(exe_path, "wb") as f:
                f.write(_build_pe_with_version(4, 17))

            plugin_locres = build_locres_bytes([("Online", "Xbox", "Xbox Live")], version=1)
            plugin_locmeta = build_locmeta_bytes("en", "en/OnlineSubsystemLive.locres", [], version=0)
            menu_uasset = _build_ue4_menu_uasset("Start Adventure", "11112222333344445555666677778888")

            pak_path = os.path.join(paks_dir, "MyGame-WindowsNoEditor.pak")
            with open(pak_path, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "MyGame/Plugins/OnlineSubsystemLive/Content/Localization/OnlineSubsystemLive/en/OnlineSubsystemLive.locres": plugin_locres,
                            "MyGame/Plugins/OnlineSubsystemLive/Content/Localization/OnlineSubsystemLive/OnlineSubsystemLive.locmeta": plugin_locmeta,
                            "MyGame/Content/UMG/MainMenu.uasset": menu_uasset,
                        },
                        mount_point="../../../",
                        version=4,
                    )
                )

            adapter = UnrealAdapter()
            eng = adapter.detect(proj_dir)
            cands, _ = adapter.scan_language_files(eng)
            fmt_names = {c.format_name for c in cands}
            self.assertIn("unreal_uasset_ftext", fmt_names)
            selected = adapter.select_language_files(eng, cands)
            self.assertTrue(any(c.format_name == "unreal_uasset_ftext" for c in selected))

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Start Adventure", "ابدأ المغامرة")

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
                )
                rep = pipe.translate(proj_dir)
                self.assertTrue(rep.success, rep.errors)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertTrue(os.path.isfile(mod_pak))
            ext_en = extract_pak_entry_by_path(mod_pak, "MyGame/Content/Localization/Game/en/Game.locres")
            ext_meta = extract_pak_entry_by_path(mod_pak, "MyGame/Content/Localization/Game/Game.locmeta")
            self.assertIsNotNone(ext_en)
            self.assertIsNotNone(ext_meta)
            self.assertEqual(parse_locmeta_bytes(ext_meta[2]).version, 0)

            ov_meta_path = os.path.join(proj_dir, "Content", "Localization", "ArabicOverride", "ArabicOverride.locmeta")
            self.assertTrue(os.path.isfile(ov_meta_path))
            with open(ov_meta_path, "rb") as f:
                self.assertEqual(parse_locmeta_bytes(f.read()).version, 0)

            # UE 4.25 / Pak v8 still builds .locmeta v1
            with tempfile.TemporaryDirectory() as tmp_ue425:
                paks_425 = os.path.join(tmp_ue425, "Content", "Paks")
                bin_425 = os.path.join(tmp_ue425, "Binaries", "Win64")
                os.makedirs(paks_425, exist_ok=True)
                os.makedirs(bin_425, exist_ok=True)
                with open(os.path.join(bin_425, "ModernGame-Win64-Shipping.exe"), "wb") as f:
                    f.write(_build_pe_with_version(4, 25))
                with open(os.path.join(paks_425, "ModernGame-WindowsNoEditor.pak"), "wb") as f:
                    f.write(
                        build_unreal_pak_blob(
                            {"Content/Localization/Game/en/Game.locres": build_locres_bytes([("UI", "K", "Play")], version=2)},
                            version=8,
                        )
                    )
                from engines.unreal.detector import find_unreal_layout
                from engines.unreal.injector import _detect_locmeta_version
                self.assertEqual(_detect_locmeta_version(find_unreal_layout(tmp_ue425), pak_version=8), 1)

    def test_multilang_datatable_ftext_extracts_english_only(self) -> None:
        from engines.unreal.uasset_ftext_extractor import _extract_multilang_datatable_ftexts

        names = [
            "None",
            "/Game/Localization/DB_Localization",
            "/Script/CoreUObject",
            "/Script/Engine",
            "Class",
            "DataTable",
            "Package",
            "RowStruct",
            "ObjectProperty",
            "TextProperty",
            "UserDefinedStruct",
            "LocStruct",
            "DB_Localization",
            "EN_2_F73F16554A8C358984F6E0B4D726062F",
            "French_52_0015191C4DB751B6BA94EAA61EF3D51C",
            "ChineseSimplified_67_366660E541E894E121AC278CA0CE4681",
            "PortugueseBrazil_43_A463841E49C2F603C4537094B55F74D0",
            "Arabic_70_9D6CADD24C1A1C0E47CFEB9793D9C9D1",
            "descr_continue",
        ]
        nidx = {n: i for i, n in enumerate(names)}

        def fn(name: str, num: int = 0) -> bytes:
            return struct.pack("<ii", nidx[name], num)

        def ftext_prop(col_name: str, guid_hex: str, text_val: str) -> bytes:
            val = struct.pack("<IB", 0, 0) + write_fstring("") + write_fstring(guid_hex) + write_fstring(text_val)
            return fn(col_name) + fn("TextProperty") + struct.pack("<ii", len(val), 0) + b"\x00" + val

        name_map = b"".join(write_fstring(n) + struct.pack("<HH", *ue_fname_hashes(n)) for n in names)
        imports = [
            (nidx["/Script/CoreUObject"], nidx["Package"], 0, nidx["/Script/CoreUObject"]),
            (nidx["/Script/CoreUObject"], nidx["Class"], -1, nidx["DataTable"]),
        ]
        imp_bytes = b"".join(struct.pack("<iiiiiii", cp, 0, cn, 0, o, obj, 0) for cp, cn, o, obj in imports)
        exp_payload = b"".join([
            fn("RowStruct") + fn("ObjectProperty") + struct.pack("<ii", 4, 0) + b"\x00" + struct.pack("<i", -2),
            fn("None"),
            struct.pack("<i", 0),
            struct.pack("<i", 1),
            fn("descr_continue"),
            ftext_prop("EN_2_F73F16554A8C358984F6E0B4D726062F", "979172E3462BE029C4EE4E83249CF09A", "CONTINUE"),
            ftext_prop("French_52_0015191C4DB751B6BA94EAA61EF3D51C", "1AF8D103482DA51DD612BFBA325662B9", "CONTINUER"),
            ftext_prop("ChineseSimplified_67_366660E541E894E121AC278CA0CE4681", "11111111111111111111111111111111", "继续"),
            ftext_prop("PortugueseBrazil_43_A463841E49C2F603C4537094B55F74D0", "22222222222222222222222222222222", "CONTINUAR"),
            ftext_prop("Arabic_70_9D6CADD24C1A1C0E47CFEB9793D9C9D1", "33333333333333333333333333333333", "استمرار"),
            fn("None"),
        ])

        folder_fstr = write_fstring("None")
        eng_str = write_fstring("")
        pre = bytearray()
        pre += struct.pack("<Iiiii", UASSET_MAGIC, -7, 0, 513, 0)
        pre += struct.pack("<i", 0)
        total_hdr_off = len(pre)
        pre += struct.pack("<i", 0)
        pre += folder_fstr
        pre += struct.pack("<I", 0x80000000)
        name_cnt_off = len(pre)
        pre += struct.pack("<ii", len(names), 0)
        pre += struct.pack("<ii", 0, 0)
        exp_cnt_off = len(pre)
        pre += struct.pack("<iiii", 1, 0, len(imports), 0)
        depends_off = len(pre)
        pre += struct.pack("<iiii", 0, 0, 0, 0)
        pre += struct.pack("<i", 0)
        pre += struct.pack("<16s", b"\x00" * 16)
        pre += struct.pack("<ii", 1, 1)
        pre += struct.pack("<HHHI", 4, 17, 2, 0) + eng_str
        pre += struct.pack("<HHHI", 4, 17, 2, 0) + eng_str
        pre += struct.pack("<ii", 0, 0)
        pre += struct.pack("<ii", 0, 0)
        asset_reg_off = len(pre)
        pre += struct.pack("<i", 0)
        bulk_off_pos = len(pre)
        pre += struct.pack("<q", 0)
        pre += struct.pack("<iiii", 0, 0, 0, 0)
        pre += struct.pack("<i", len(names))
        pre += struct.pack("<q", -1)
        pre += struct.pack("<i", -1)

        name_off = len(pre)
        imp_off = name_off + len(name_map)
        exp_off = imp_off + len(imp_bytes)
        exp_entry = bytearray(72)
        struct.pack_into("<iiiiiiiqq", exp_entry, 0, -2, 0, 0, 0, nidx["DB_Localization"], 0, 11, len(exp_payload), exp_off + 72)
        total_hdr_sz = exp_off + len(exp_entry)

        struct.pack_into("<i", pre, total_hdr_off, total_hdr_sz)
        struct.pack_into("<ii", pre, name_cnt_off, len(names), name_off)
        struct.pack_into("<iiii", pre, exp_cnt_off, 1, exp_off, len(imports), imp_off)
        struct.pack_into("<i", pre, depends_off, total_hdr_sz)
        struct.pack_into("<i", pre, asset_reg_off, total_hdr_sz)
        struct.pack_into("<q", pre, bulk_off_pos, total_hdr_sz + len(exp_payload))

        uasset = bytes(pre) + name_map + imp_bytes + bytes(exp_entry) + exp_payload
        entries = _extract_multilang_datatable_ftexts(uasset, None, "Content/Localization/DB_Localization.uasset")
        self.assertIsNotNone(entries)
        self.assertEqual([e.source for e in entries], ["CONTINUE"])
        self.assertEqual([e.key for e in entries], ["979172E3462BE029C4EE4E83249CF09A"])


if __name__ == "__main__":
    unittest.main()
