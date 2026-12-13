# -*- coding: utf-8 -*-
"""محلل ومعدّل أصول الخطوط الثنائية غير المتصلة (Offline/DistanceField UFont + Texture2D) لدعم TextRenderComponent."""

from contextlib import ExitStack
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import math
import os
import struct
from typing import Dict, List, Optional, Sequence, Tuple

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    _HAS_SDF_RENDER_DEPS = True
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    _HAS_SDF_RENDER_DEPS = False

from engines.unreal.aes_finder import get_registered_game_aes_key
from engines.unreal.detector import find_unreal_layout
from engines.unreal.font_patcher import (
    parse_uasset_property_tag,
    parse_uasset_summary_and_names,
    patch_summary_offsets_after_name_resize,
    ue_fname_hashes,
)
from engines.unreal.iostore_parser import (
    IoStoreContainer,
    IoStoreEntry,
    _open_ucas_handles,
    parse_iostore_container,
    read_iostore_entry_bytes,
)
from engines.unreal.pak_parser import (
    UASSET_MAGIC_BYTES,
    PakEntry,
    PakInfo,
    pak_patch_priority,
    parse_pak_header_and_entries,
    read_pak_entry_bytes,
)
from formats.locres_handler import read_fstring, write_fstring


_FONT_CHARACTER_STRUCT_FMT = "<iiiiBi"
_FONT_CHARACTER_SIZE = 21  # 4 + 4 + 4 + 4 + 1 + 4

_ZERO_WIDTH_CODEPOINTS = tuple(
    [0x061C, 0x0670, 0xFEFF]
    + list(range(0x064B, 0x0660))
    + list(range(0x200B, 0x2010))
    + list(range(0x202A, 0x202F))
    + list(range(0x2066, 0x206A))
)

_ARABIC_ATLAS_CODEPOINTS = tuple(
    [0x060C, 0x061B, 0x061F]
    + list(range(0x0621, 0x063B))
    + list(range(0x0640, 0x064B))
    + list(range(0x0660, 0x066A))
    + list(range(0xFE80, 0xFEFD))
)


def _can_render_offline_fonts() -> bool:
    return bool(_HAS_SDF_RENDER_DEPS or os.name == "nt")


@dataclass
class OfflineFontCharacter:
    """بنية FFontCharacter داخل UFont.Characters."""

    start_u: int
    start_v: int
    u_size: int
    v_size: int
    texture_index: int = 0
    vertical_offset: int = 0


@dataclass
class ParsedOfflineUFont:
    """تمثيل كامل لأصل UFont غير متصل (Export 0: UFont + Export 1: Texture2D)."""

    uasset_bytes: bytes
    uexp_bytes: bytes
    parsed_summary: dict
    exp0_end: int
    exp1_len: int
    exp0_serial_pair_off: int
    exp1_serial_pair_off: int
    serial_is_64: bool
    bulk_data_start_off: Optional[int]
    # Export 0 (UFont)
    characters: List[OfflineFontCharacter]
    chars_prop_size_off: int
    chars_count_off: int
    chars_inner_size_off: int
    chars_data_start: int
    chars_data_end: int
    is_remapped: int
    is_remapped_val_off: Optional[int]
    exp0_none_off: int
    has_guid_flag: int
    char_remap: Dict[int, int]
    char_remap_off: int
    is_distance_field: bool
    x_padding: int
    y_padding: int
    tex_page_width_off: Optional[int]
    # Export 1 (Texture2D)
    imported_size_off: Optional[int]
    skip_offset_off: int
    size_x: int
    size_y: int
    size_xy_off: int
    pixel_format: str
    num_mips_off: int
    mip0_elem_count_off: int
    mip0_size_on_disk_off: int
    mip0_offset_in_file_off: int
    mip0_payload_rel_off: int
    mip0_tail_dims_off: int
    pixel_bytes: bytes
    mip_has_size_z: bool = True
    exp1_none_fname_bytes: bytes = b""
    file_version_ue5: int = 0
    extra_exports_info: List[dict] = field(default_factory=list)


def _read_fname(buf: bytes, pos: int, limit: int, names: Sequence[str]) -> Optional[Tuple[str, int, int]]:
    if pos + 8 > limit:
        return None
    ni, nn = struct.unpack_from("<ii", buf, pos)
    if not (0 <= ni < len(names)):
        return None
    return names[ni], nn, pos + 8


def _parse_prop_tag(
    buf: bytes,
    pos: int,
    limit: int,
    names: Sequence[str],
    file_version_ue5: int = 0,
    file_version_ue4: int = 0,
) -> Optional[dict]:
    return parse_uasset_property_tag(
        buf,
        pos,
        limit,
        names,
        file_version_ue5=file_version_ue5,
        file_version_ue4=file_version_ue4,
    )


def _locate_exports_serial(
    uasset_bytes: bytes,
    parsed: dict,
    exp_sizes_and_offsets: Sequence[Tuple[int, int]],
    bulk_target: int,
) -> Optional[Tuple[List[int], bool, Optional[int]]]:
    exp_start = parsed["export_offset"]
    total_hdr = parsed["total_header_size"]

    def _find_pair(target: Tuple[int, int], start_scan: int, is_64: bool) -> Optional[int]:
        fmt = "<qq" if is_64 else "<ii"
        width = 16 if is_64 else 8
        for pos in range(start_scan, total_hdr - width + 1, 4):
            if struct.unpack_from(fmt, uasset_bytes, pos) == target:
                return pos
        return None

    for is_64 in ((True, False) if 0 < parsed["file_version_ue4"] < 511 else (True,)):
        pair_offs: List[int] = []
        cursor = exp_start + 24
        ok = True
        width = 16 if is_64 else 8
        for idx, pair in enumerate(exp_sizes_and_offsets):
            found = _find_pair(pair, cursor, is_64)
            if found is None:
                ok = False
                break
            pair_offs.append(found)
            cursor = found + width
        if ok:
            bulk_off: Optional[int] = None
            search_from = max(parsed["after_name_off"], parsed["export_count_off"] + 16)
            for b_pos in range(search_from, parsed["name_offset"] - 8 + 1):
                if struct.unpack_from("<q", uasset_bytes, b_pos)[0] == bulk_target:
                    bulk_off = b_pos
                    break
            return pair_offs, is_64, bulk_off
    return None


def _locate_two_exports_serial(
    uasset_bytes: bytes,
    parsed: dict,
    exp0_size: int,
    exp0_off: int,
    exp1_size: int,
    exp1_off: int,
    bulk_target: int,
) -> Optional[Tuple[int, int, bool, Optional[int]]]:
    located = _locate_exports_serial(
        uasset_bytes,
        parsed,
        [(exp0_size, exp0_off), (exp1_size, exp1_off)],
        bulk_target,
    )
    if located is None:
        return None
    pair_offs, is_64, bulk_off = located
    return pair_offs[0], pair_offs[1], is_64, bulk_off


def _parse_extra_texture2d_export_offsets(
    exp_bytes: bytes,
    exp_file_offset: int,
    names: Sequence[str],
    file_version_ue5: int,
    mip_has_size_z: bool = True,
    file_version_ue4: int = 0,
) -> Optional[dict]:
    """تحليل خفيف لصفحة Texture2D إضافية (Export 2+) لاستخراج إزاحات SkipOffset وMips."""
    exp_len = len(exp_bytes)
    p = 0
    while True:
        tag = _parse_prop_tag(
            exp_bytes,
            p,
            exp_len,
            names,
            file_version_ue5=file_version_ue5,
            file_version_ue4=file_version_ue4,
        )
        if tag is None:
            return None
        p = tag["next_pos"]
        if tag["name"] == "None":
            break
    if p + 36 > exp_len:
        return None
    has_guid = struct.unpack_from("<i", exp_bytes, p)[0]
    p += 4 + (16 if has_guid == 1 else 0)
    if has_guid not in (0, 1) or p + 24 > exp_len:
        return None
    p += 4  # FStripDataFlags
    b_cooked = struct.unpack_from("<i", exp_bytes, p)[0]
    p += 4
    if b_cooked != 1:
        return None
    pf_fn = _read_fname(exp_bytes, p, exp_len, names)
    if pf_fn is None:
        return None
    p = pf_fn[2]
    if p + 24 > exp_len:
        return None
    skip_off_rel = p
    skip_val = struct.unpack_from("<q", exp_bytes, p)[0]
    if skip_val != exp_file_offset + exp_len - 8:
        return None
    p += 20  # SkipOffset(8) + SizeX/Y/PackedData(12)
    try:
        pixel_format, p = read_fstring(exp_bytes, p)
    except ValueError:
        return None
    _ = pixel_format
    if p + 8 > exp_len:
        return None
    p += 4  # FirstMip
    num_mips = struct.unpack_from("<i", exp_bytes, p)[0]
    p += 4
    if num_mips < 1:
        return None

    mip_offset_fields: List[int] = []
    for mip_idx in range(num_mips):
        if p + 24 > exp_len:
            return None
        mip_cooked = struct.unpack_from("<i", exp_bytes, p)[0]
        p += 4
        if mip_cooked != 1:
            return None
        _flags, elem_cnt, disk_sz, mip_file_off = struct.unpack_from("<iiiq", exp_bytes, p)
        if disk_sz < 0 or p + 20 + disk_sz > exp_len:
            return None
        if mip_file_off == exp_file_offset + p + 20:
            mip_offset_fields.append(p + 12)
        p += 20 + disk_sz + 8  # payload + SizeX + SizeY
        if mip_has_size_z and p + 4 <= exp_len:
            if mip_idx < num_mips - 1 or (exp_len - p) >= 12:
                p += 4  # SizeZ (UE 4.20+)
    return {
        "skip_off_rel": skip_off_rel,
        "mip_offset_fields": mip_offset_fields,
    }


def _find_all_export_bounds_from_uasset(
    uasset_bytes: bytes,
    parsed: dict,
    total_uexp_payload_len: int,
) -> Optional[List[Tuple[int, int, int]]]:
    """استخراج (pair_off, serial_size, serial_offset) لكل تصدير عندما يحتوي الأصل > 2 تصديرات."""
    exp_cnt = parsed["export_count"]
    exp_off = parsed["export_offset"]
    total_hdr = parsed["total_header_size"]
    ua_len = len(uasset_bytes)
    if exp_cnt < 2:
        return None

    for is_64 in ((True, False) if 0 < parsed["file_version_ue4"] < 511 else (True,)):
        fmt = "<qq" if is_64 else "<ii"
        width = 16 if is_64 else 8
        # نجد Export[0] أولاً بالشرط: SerialOffset == ua_len
        for scan0 in range(exp_off + 24, min(total_hdr - width + 1, exp_off + 128), 4):
            s0, o0 = struct.unpack_from(fmt, uasset_bytes, scan0)
            if o0 == ua_len and 16 <= s0 < total_uexp_payload_len:
                # نبحث عن باقي التصديرات متسلسلة بحيث كل SerialOffset == مجموع السابق
                pairs = [(scan0, s0, o0)]
                expected_off = o0 + s0
                cur_scan = scan0 + width
                ok = True
                for _e in range(1, exp_cnt):
                    found = None
                    for sc in range(cur_scan, total_hdr - width + 1, 4):
                        se, oe = struct.unpack_from(fmt, uasset_bytes, sc)
                        if oe == expected_off and 16 <= se <= total_uexp_payload_len:
                            found = (sc, se, oe)
                            break
                    if found is None:
                        ok = False
                        break
                    pairs.append(found)
                    expected_off = found[2] + found[1]
                    cur_scan = found[0] + width
                if ok and expected_off == ua_len + total_uexp_payload_len:
                    return pairs
    return None


def parse_offline_ufont_pair(
    uasset_bytes: bytes,
    uexp_bytes: bytes,
) -> Optional[ParsedOfflineUFont]:
    """تحليل ثنائي صارم لأصل خط Unreal غير متصل (UFont + Texture2D متعددة صفحات/mips، UE4–UE5.6+)."""
    if not uasset_bytes or not uexp_bytes or len(uasset_bytes) < 64 or len(uexp_bytes) < 64:
        return None
    if uexp_bytes[-4:] != UASSET_MAGIC_BYTES:
        return None

    parsed = parse_uasset_summary_and_names(uasset_bytes)
    if parsed is None or parsed["export_count"] < 2:
        return None

    file_ver_ue4 = int(parsed.get("file_version_ue4", 0) or 0)
    file_ver_ue5 = int(parsed.get("file_version_ue5", 0) or 0)
    names = [n["name"] for n in parsed["names"]]
    imports = parsed["imports"]
    exp0_meta = parsed["exports"][0]
    cls_idx = exp0_meta["class_index"]
    if cls_idx >= 0:
        return None
    imp_idx = -cls_idx - 1
    if not (0 <= imp_idx < len(imports)) or imports[imp_idx]["object_name"] != "Font":
        return None
    if not any(imp["object_name"] == "Texture2D" for imp in imports):
        return None

    payload_all = uexp_bytes[:-4]
    payload_len = len(payload_all)

    # تحليل Export 0 (UFont)
    pos = 0
    characters: List[OfflineFontCharacter] = []
    chars_prop_size_off = -1
    chars_count_off = -1
    chars_inner_size_off = -1
    chars_data_start = -1
    chars_data_end = -1
    is_remapped = 0
    is_remapped_val_off: Optional[int] = None
    is_df_import = False
    x_padding = 2
    y_padding = 2
    tex_page_width_off: Optional[int] = None
    exp0_none_off = -1

    while True:
        tag = _parse_prop_tag(
            payload_all,
            pos,
            payload_len,
            names,
            file_version_ue5=file_ver_ue5,
            file_version_ue4=file_ver_ue4,
        )
        if tag is None:
            return None
        if tag["name"] == "None":
            exp0_none_off = tag["tag_start"]
            pos = tag["next_pos"]
            break

        pname = tag["name"]
        ptype = tag["type"]
        vs, ve = tag["val_start"], tag["val_end"]

        if pname == "Characters" and ptype == "ArrayProperty":
            if vs + 4 > ve:
                return None
            chars_prop_size_off = tag["size_off"]
            chars_count_off = vs
            cnt = struct.unpack_from("<i", payload_all, vs)[0]
            if cnt < 0:
                return None
            if file_ver_ue5 >= 1012 and (ve - (vs + 4)) == cnt * _FONT_CHARACTER_SIZE:
                chars_inner_size_off = -1
                chars_data_start = vs + 4
                chars_data_end = ve
            else:
                inner_tag = _parse_prop_tag(
                    payload_all,
                    vs + 4,
                    ve,
                    names,
                    file_version_ue5=file_ver_ue5,
                    file_version_ue4=file_ver_ue4,
                )
                if inner_tag is None or inner_tag["type"] != "StructProperty":
                    return None
                chars_inner_size_off = inner_tag["size_off"]
                chars_data_start = inner_tag["val_start"]
                chars_data_end = ve
            if chars_data_end - chars_data_start != cnt * _FONT_CHARACTER_SIZE:
                return None
            for i in range(cnt):
                off = chars_data_start + i * _FONT_CHARACTER_SIZE
                su, sv, us, vsz, tidx, voff = struct.unpack_from(
                    _FONT_CHARACTER_STRUCT_FMT, payload_all, off
                )
                characters.append(
                    OfflineFontCharacter(su, sv, us, vsz, tidx, voff)
                )
        elif pname == "IsRemapped" and ptype == "IntProperty" and tag["prop_size"] == 4:
            is_remapped = struct.unpack_from("<i", payload_all, vs)[0]
            is_remapped_val_off = vs
        elif pname == "ImportOptions" and ptype == "StructProperty":
            sub_pos = vs
            while sub_pos < ve:
                stag = _parse_prop_tag(
                    payload_all,
                    sub_pos,
                    ve,
                    names,
                    file_version_ue5=file_ver_ue5,
                    file_version_ue4=file_ver_ue4,
                )
                if stag is None:
                    return None
                if stag["name"] == "None":
                    break
                if stag["name"] == "bUseDistanceFieldAlpha" and stag["type"] == "BoolProperty":
                    is_df_import = stag["extra"] == "1"
                elif stag["name"] == "XPadding" and stag["type"] == "IntProperty" and stag["prop_size"] == 4:
                    x_padding = max(1, struct.unpack_from("<i", payload_all, stag["val_start"])[0])
                elif stag["name"] == "YPadding" and stag["type"] == "IntProperty" and stag["prop_size"] == 4:
                    y_padding = max(1, struct.unpack_from("<i", payload_all, stag["val_start"])[0])
                elif stag["name"] == "TexturePageWidth" and stag["type"] == "IntProperty" and stag["prop_size"] == 4:
                    tex_page_width_off = stag["val_start"]
                sub_pos = stag["next_pos"]

        pos = tag["next_pos"]

    if chars_data_start < 0 or not characters:
        return None

    if pos + 8 > payload_len:
        return None
    has_guid_flag = struct.unpack_from("<i", payload_all, pos)[0]
    pos += 4
    if has_guid_flag == 1:
        pos += 16
    elif has_guid_flag != 0:
        return None

    if pos + 4 > payload_len:
        return None
    char_remap_off = pos
    remap_cnt = struct.unpack_from("<i", payload_all, pos)[0]
    pos += 4
    if remap_cnt < 0 or pos + remap_cnt * 4 > payload_len:
        return None
    char_remap: Dict[int, int] = {}
    for i in range(remap_cnt):
        k_cp, v_idx = struct.unpack_from("<HH", payload_all, pos + i * 4)
        char_remap[k_cp] = v_idx
    pos += remap_cnt * 4

    exp0_end = pos
    ua_len = len(uasset_bytes)

    extra_exports_info: List[dict] = []
    if parsed["export_count"] == 2:
        exp1_len = payload_len - exp0_end
        if exp1_len < 64:
            return None
        located = _locate_two_exports_serial(
            uasset_bytes,
            parsed=parsed,
            exp0_size=exp0_end,
            exp0_off=ua_len,
            exp1_size=exp1_len,
            exp1_off=ua_len + exp0_end,
            bulk_target=ua_len + len(uexp_bytes) - 4,
        )
        if located is None:
            return None
        exp0_pair_off, exp1_pair_off, serial_is_64, bulk_off = located
    else:
        all_pairs = _find_all_export_bounds_from_uasset(uasset_bytes, parsed, payload_len)
        if not all_pairs or all_pairs[0][1] != exp0_end:
            return None
        exp0_pair_off = all_pairs[0][0]
        exp1_pair_off, exp1_len, exp1_off = all_pairs[1]
        if exp1_off != ua_len + exp0_end or exp1_len < 64:
            return None
        serial_is_64 = True if (0 >= file_ver_ue4 or file_ver_ue4 >= 511) else (
            struct.unpack_from("<qq", uasset_bytes, exp0_pair_off) == (exp0_end, ua_len)
        )
        bulk_off = None
        bulk_target = ua_len + len(uexp_bytes) - 4
        search_from = max(parsed["after_name_off"], parsed["export_count_off"] + 16)
        for b_pos in range(search_from, parsed["name_offset"] - 8 + 1):
            if struct.unpack_from("<q", uasset_bytes, b_pos)[0] == bulk_target:
                bulk_off = b_pos
                break
        for extra_pair_off, extra_sz, extra_off in all_pairs[2:]:
            rel_start = extra_off - ua_len
            extra_blob = payload_all[rel_start : rel_start + extra_sz]
            extra_meta = _parse_extra_texture2d_export_offsets(
                extra_blob,
                extra_off,
                names,
                file_ver_ue5,
                mip_has_size_z=((file_ver_ue4 == 0) or (file_ver_ue4 >= 516)),
                file_version_ue4=file_ver_ue4,
            )
            if extra_meta is None:
                return None
            extra_exports_info.append(
                {
                    "pair_off": extra_pair_off,
                    "serial_size": extra_sz,
                    "serial_offset": extra_off,
                    "rel_start": rel_start,
                    **extra_meta,
                }
            )

    # تحليل Export 1 (Texture2D)
    exp1 = payload_all[exp0_end : exp0_end + exp1_len]
    p1 = 0
    imported_size_off: Optional[int] = None
    is_df_comp = False
    while True:
        tag1 = _parse_prop_tag(
            exp1,
            p1,
            exp1_len,
            names,
            file_version_ue5=file_ver_ue5,
            file_version_ue4=file_ver_ue4,
        )
        if tag1 is None:
            return None
        if tag1["name"] == "None":
            p1 = tag1["next_pos"]
            break
        if tag1["name"] == "ImportedSize" and tag1["type"] == "StructProperty" and tag1["prop_size"] == 8:
            imported_size_off = tag1["val_start"]
        elif tag1["name"] == "CompressionSettings" and tag1["type"] == "ByteProperty" and tag1["prop_size"] == 8:
            comp_fn = _read_fname(exp1, tag1["val_start"], tag1["val_end"], names)
            if comp_fn and "distancefield" in comp_fn[0].lower():
                is_df_comp = True
        p1 = tag1["next_pos"]

    if p1 + 36 > exp1_len:
        return None
    tex_has_guid = struct.unpack_from("<i", exp1, p1)[0]
    p1 += 4 + (16 if tex_has_guid == 1 else 0)
    if tex_has_guid not in (0, 1) or p1 + 32 > exp1_len:
        return None

    p1 += 4  # FStripDataFlags
    b_cooked = struct.unpack_from("<i", exp1, p1)[0]
    p1 += 4
    if b_cooked != 1:
        return None

    pf_name = _read_fname(exp1, p1, exp1_len, names)
    if pf_name is None:
        return None
    p1 = pf_name[2]
    if p1 + 24 > exp1_len:
        return None
    skip_offset_off = p1
    skip_offset_val = struct.unpack_from("<q", exp1, p1)[0]
    p1 += 8
    expected_skip = ua_len + exp0_end + exp1_len - 8
    if skip_offset_val != expected_skip:
        return None

    size_xy_off = p1
    size_x, size_y, _packed_data = struct.unpack_from("<iii", exp1, p1)
    p1 += 12
    if not (16 <= size_x <= 8192 and 16 <= size_y <= 8192):
        return None

    try:
        pixel_format, p1 = read_fstring(exp1, p1)
    except ValueError:
        return None
    if pixel_format not in ("PF_G8", "PF_B8G8R8A8"):
        return None
    bpp = 1 if pixel_format == "PF_G8" else 4

    if p1 + 28 > exp1_len:
        return None
    _first_mip = struct.unpack_from("<i", exp1, p1)[0]
    p1 += 4
    num_mips_off = p1
    num_mips = struct.unpack_from("<i", exp1, p1)[0]
    p1 += 4
    if num_mips < 1:
        return None

    mip0_cooked = struct.unpack_from("<i", exp1, p1)[0]
    p1 += 4
    if mip0_cooked != 1:
        return None

    _bulk_flags = struct.unpack_from("<i", exp1, p1)[0]
    mip0_elem_count_off = p1 + 4
    elem_count = struct.unpack_from("<i", exp1, mip0_elem_count_off)[0]
    mip0_size_on_disk_off = p1 + 8
    size_on_disk = struct.unpack_from("<i", exp1, mip0_size_on_disk_off)[0]
    mip0_offset_in_file_off = p1 + 12
    offset_in_file = struct.unpack_from("<q", exp1, mip0_offset_in_file_off)[0]
    p1 += 20

    mip0_payload_rel_off = p1
    expected_mip_bytes = size_x * size_y * bpp
    if elem_count != expected_mip_bytes or size_on_disk != expected_mip_bytes:
        return None
    if offset_in_file != ua_len + exp0_end + mip0_payload_rel_off:
        return None
    if p1 + expected_mip_bytes + 16 > exp1_len:
        return None

    pixel_bytes = exp1[p1 : p1 + expected_mip_bytes]
    mip0_tail_dims_off = p1 + expected_mip_bytes

    tail_dx, tail_dy = struct.unpack_from("<ii", exp1, mip0_tail_dims_off)
    if (tail_dx, tail_dy) != (size_x, size_y):
        return None

    # التحقق من FName("None") الفعلي في نهاية Export 1 (دعم multi-mip Texture2D وUE <= 4.19 بدون SizeZ)
    if exp1_len < 8:
        return None
    none_tail = _read_fname(exp1, exp1_len - 8, exp1_len, names)
    if none_tail is None or none_tail[0] != "None":
        return None
    exp1_none_fname_bytes = exp1[exp1_len - 8 : exp1_len]

    if num_mips == 1:
        if mip0_tail_dims_off + 20 == exp1_len:
            mip_has_size_z = True
        elif mip0_tail_dims_off + 16 == exp1_len:
            mip_has_size_z = False
        else:
            return None
    else:
        has_sz_by_ver = (file_ver_ue4 == 0) or (file_ver_ue4 >= 516)
        if has_sz_by_ver and mip0_tail_dims_off + 20 <= exp1_len and struct.unpack_from("<i", exp1, mip0_tail_dims_off + 8)[0] == 1:
            mip_has_size_z = True
        else:
            mip_has_size_z = False

    return ParsedOfflineUFont(
        uasset_bytes=uasset_bytes,
        uexp_bytes=uexp_bytes,
        parsed_summary=parsed,
        exp0_end=exp0_end,
        exp1_len=exp1_len,
        exp0_serial_pair_off=exp0_pair_off,
        exp1_serial_pair_off=exp1_pair_off,
        serial_is_64=serial_is_64,
        bulk_data_start_off=bulk_off,
        characters=characters,
        chars_prop_size_off=chars_prop_size_off,
        chars_count_off=chars_count_off,
        chars_inner_size_off=chars_inner_size_off,
        chars_data_start=chars_data_start,
        chars_data_end=chars_data_end,
        is_remapped=is_remapped,
        is_remapped_val_off=is_remapped_val_off,
        exp0_none_off=exp0_none_off,
        has_guid_flag=has_guid_flag,
        char_remap=char_remap,
        char_remap_off=char_remap_off,
        is_distance_field=(is_df_import or is_df_comp),
        x_padding=x_padding,
        y_padding=y_padding,
        tex_page_width_off=tex_page_width_off,
        imported_size_off=imported_size_off,
        skip_offset_off=skip_offset_off,
        size_x=size_x,
        size_y=size_y,
        size_xy_off=size_xy_off,
        pixel_format=pixel_format,
        num_mips_off=num_mips_off,
        mip0_elem_count_off=mip0_elem_count_off,
        mip0_size_on_disk_off=mip0_size_on_disk_off,
        mip0_offset_in_file_off=mip0_offset_in_file_off,
        mip0_payload_rel_off=mip0_payload_rel_off,
        mip0_tail_dims_off=mip0_tail_dims_off,
        pixel_bytes=pixel_bytes,
        mip_has_size_z=mip_has_size_z,
        exp1_none_fname_bytes=exp1_none_fname_bytes,
        file_version_ue5=file_ver_ue5,
        extra_exports_info=extra_exports_info,
    )


def _measure_original_baseline_and_cap(font_info: ParsedOfflineUFont) -> Tuple[int, int]:
    """قياس خط الأساس وارتفاع الحرف الكبير 'H' من أطلس الخط الأصلي دون تبعيات خارجية."""
    v_size = max(12, max((c.v_size for c in font_info.characters if c.v_size > 0), default=26))
    default_base = max(4, int(round(v_size * 0.77)))
    default_cap = max(6, int(round(v_size * 0.58)))

    if font_info.is_remapped and 72 in font_info.char_remap:
        h_idx = font_info.char_remap[72]
    else:
        h_idx = 72
    if not (0 <= h_idx < len(font_info.characters)):
        return default_base, default_cap

    ch = font_info.characters[h_idx]
    if ch.u_size <= 0 or ch.v_size <= 0:
        return default_base, default_cap
    if ch.start_u + ch.u_size > font_info.size_x or ch.start_v + ch.v_size > font_info.size_y:
        return default_base, default_cap

    bpp = 1 if font_info.pixel_format == "PF_G8" else 4
    px = font_info.pixel_bytes
    stride = font_info.size_x * bpp
    alpha_off = 0 if bpp == 1 else 3
    ink_rows: List[int] = []
    for row in range(ch.v_size):
        base_off = (ch.start_v + row) * stride + ch.start_u * bpp + alpha_off
        if any(px[base_off + col * bpp] >= 128 for col in range(ch.u_size)):
            ink_rows.append(row)

    if not ink_rows:
        return default_base, default_cap
    top_y = ink_rows[0]
    bot_y = ink_rows[-1]
    cap_h = max(6, bot_y - top_y + 1)
    baseline_y = bot_y + 1
    return baseline_y, cap_h


# ---------------------------------------------------------------------------
# حساب تحويل المسافة الإقليدي ثنائي الأبعاد (Numpy أو Python خالص)
# ---------------------------------------------------------------------------

def _edt_1d_numpy(f: "np.ndarray") -> "np.ndarray":
    n = f.shape[0]
    v = [0] * n
    z = [0.0] * (n + 1)
    k = 0
    v[0] = 0
    z[0] = -1e18
    z[1] = 1e18
    for q in range(1, n):
        fq = float(f[q])
        while True:
            vk = v[k]
            s = ((fq + q * q) - (float(f[vk]) + vk * vk)) / (2.0 * (q - vk))
            if s <= z[k]:
                k -= 1
            else:
                break
        k += 1
        v[k] = q
        z[k] = s
        z[k + 1] = 1e18

    d = np.empty(n, dtype=np.float32)
    k = 0
    for q in range(n):
        while z[k + 1] < q:
            k += 1
        diff = q - v[k]
        d[q] = float(f[v[k]]) + diff * diff
    return d


def _edt_2d_numpy(binary_mask: "np.ndarray") -> "np.ndarray":
    h, w = binary_mask.shape
    inf = np.float32(1e12)
    grid = np.where(binary_mask, np.float32(0.0), inf)
    temp = np.empty((h, w), dtype=np.float32)
    for y in range(h):
        temp[y] = _edt_1d_numpy(grid[y])
    out = np.empty((h, w), dtype=np.float32)
    for x in range(w):
        out[:, x] = _edt_1d_numpy(temp[:, x])
    return np.sqrt(np.maximum(out, np.float32(0.0)))


def _edt_1d_py(f: List[float]) -> List[float]:
    """تحويل مسافة إقليدي تربيعي أحادي البعد بلغة Python خالصة."""
    n = len(f)
    v = [0] * n
    z = [0.0] * (n + 1)
    k = 0
    v[0] = 0
    z[0] = -1e18
    z[1] = 1e18
    for q in range(1, n):
        fq = f[q]
        qq = q * q
        while True:
            vk = v[k]
            s = ((fq + qq) - (f[vk] + vk * vk)) / (2.0 * (q - vk))
            if s <= z[k]:
                k -= 1
            else:
                break
        k += 1
        v[k] = q
        z[k] = s
        z[k + 1] = 1e18

    d = [0.0] * n
    k = 0
    for q in range(n):
        while z[k + 1] < q:
            k += 1
        diff = q - v[k]
        d[q] = f[v[k]] + diff * diff
    return d


def _edt_2d_py(mask_rows: List[List[bool]]) -> List[List[float]]:
    """تحويل مسافة إقليدي ثنائي الأبعاد بلغة Python خالصة (لشبكة Boolean)."""
    h = len(mask_rows)
    w = len(mask_rows[0]) if h else 0
    inf = 1e12
    temp: List[List[float]] = [
        _edt_1d_py([0.0 if val else inf for val in row])
        for row in mask_rows
    ]
    out: List[List[float]] = [[0.0] * w for _ in range(h)]
    sqrt = math.sqrt
    for x in range(w):
        col_d = _edt_1d_py([temp[y][x] for y in range(h)])
        for y in range(h):
            val = col_d[y]
            out[y][x] = sqrt(val) if val > 0.0 else 0.0
    return out


def _downsample_grid_py(
    hi_vals: List[List[int]],
    cell_w: int,
    cell_h: int,
    ss: int,
) -> bytes:
    out = bytearray(cell_w * cell_h)
    area = ss * ss
    half = area // 2
    for cy in range(cell_h):
        sy0 = cy * ss
        row_out = cy * cell_w
        for cx in range(cell_w):
            sx0 = cx * ss
            total = 0
            for dy in range(ss):
                r = hi_vals[sy0 + dy]
                for dx in range(ss):
                    total += r[sx0 + dx]
            val = (total + half) // area
            out[row_out + cx] = 255 if val > 255 else (0 if val < 0 else val)
    return bytes(out)


def _compute_sdf_cell_bytes_py(
    hi_gray: List[List[int]],
    cell_w: int,
    cell_h: int,
    ss: int,
    cap_h: int,
    x_pad: int,
    y_pad: int,
    is_distance_field: bool,
) -> bytes:
    if not is_distance_field:
        return _downsample_grid_py(hi_gray, cell_w, cell_h, ss)

    ss_h = cell_h * ss
    ss_w = cell_w * ss
    inside = [[hi_gray[y][x] >= 128 for x in range(ss_w)] for y in range(ss_h)]
    if not any(any(r) for r in inside):
        return bytes(cell_w * cell_h)

    dist_out = _edt_2d_py(inside)
    outside = [[not v for v in r] for r in inside]
    dist_in = _edt_2d_py(outside)

    spread_1x = max(2.2, min(float(max(x_pad, y_pad)), float(cap_h) * 0.25))
    denom = 2.0 * spread_1x * float(ss)
    hi_sdf: List[List[int]] = [[0] * ss_w for _ in range(ss_h)]
    for y in range(ss_h):
        in_row = inside[y]
        do_row = dist_out[y]
        di_row = dist_in[y]
        sdf_row = hi_sdf[y]
        for x in range(ss_w):
            signed = (di_row[x] - 0.5) if in_row[x] else -(do_row[x] - 0.5)
            norm = 0.5 + signed / denom
            if norm <= 0.0:
                sdf_row[x] = 0
            elif norm >= 1.0:
                sdf_row[x] = 255
            else:
                sdf_row[x] = int(round(norm * 255.0))
    return _downsample_grid_py(hi_sdf, cell_w, cell_h, ss)


# ---------------------------------------------------------------------------
# محرك الرسم 1: Pillow + Numpy (عند توفرهما)
# ---------------------------------------------------------------------------

def _choose_arabic_pil_font(ttf_path: str, target_cap_h: int) -> Tuple[object, int]:
    kwargs = {}
    if hasattr(ImageFont, "Layout") and hasattr(ImageFont.Layout, "BASIC"):
        kwargs["layout_engine"] = ImageFont.Layout.BASIC

    probe_size = max(12, int(round(target_cap_h * 1.35)))
    font = ImageFont.truetype(ttf_path, size=probe_size, **kwargs)
    probe_img = Image.new("L", (probe_size * 2, probe_size * 3), 0)
    probe_draw = ImageDraw.Draw(probe_img)
    probe_draw.text((10, probe_size), "\u0627", fill=255, font=font, anchor="ls")
    bbox = probe_img.getbbox()
    if bbox:
        alef_h = max(1, bbox[3] - bbox[1])
        calibrated = max(10, int(round(probe_size * (target_cap_h / float(alef_h)))))
        font = ImageFont.truetype(ttf_path, size=calibrated, **kwargs)
        return font, calibrated
    return font, probe_size


def _render_arabic_cells_pil(
    ttf_path: str,
    codepoints: Sequence[int],
    v_size: int,
    x_pad: int,
    y_pad: int,
    baseline_y: int,
    cap_h: int,
    is_distance_field: bool,
) -> List[Tuple[int, int, int, int, bytes]]:
    ss = 4 if is_distance_field else 2
    pil_font_1x, font_px = _choose_arabic_pil_font(ttf_path, cap_h)
    kwargs = {}
    if hasattr(ImageFont, "Layout") and hasattr(ImageFont.Layout, "BASIC"):
        kwargs["layout_engine"] = ImageFont.Layout.BASIC
    pil_font_ss = ImageFont.truetype(ttf_path, size=font_px * ss, **kwargs)

    rendered: List[Tuple[int, int, int, int, bytes]] = []
    spread_1x = max(2.2, min(float(max(x_pad, y_pad)), float(cap_h) * 0.25))
    spread_px = spread_1x * float(ss)

    for cp in codepoints:
        ch = chr(cp)
        try:
            adv_f = float(pil_font_1x.getlength(ch))
        except Exception:
            adv_f = float(v_size) * 0.5
        u_size = max(1, int(round(adv_f)))

        cell_w = u_size + 2 * x_pad
        cell_h = v_size + 2 * y_pad
        ss_w = cell_w * ss
        ss_h = cell_h * ss
        ss_canvas = Image.new("L", (ss_w, ss_h), 0)
        ss_draw = ImageDraw.Draw(ss_canvas)
        draw_x = x_pad * ss
        draw_y = (y_pad + baseline_y) * ss
        try:
            ss_draw.text((draw_x, draw_y), ch, fill=255, font=pil_font_ss, anchor="ls")
        except Exception:
            ss_draw.text((draw_x, y_pad * ss), ch, fill=255, font=pil_font_ss)

        if is_distance_field:
            hi_arr = np.asarray(ss_canvas, dtype=np.uint8)
            inside = hi_arr >= 128
            if not np.any(inside):
                cell_bytes = bytes(cell_w * cell_h)
            else:
                dist_out = _edt_2d_numpy(inside)
                dist_in = _edt_2d_numpy(~inside)
                signed = np.where(inside, dist_in - np.float32(0.5), -(dist_out - np.float32(0.5)))
                norm = np.clip(np.float32(0.5) + signed / np.float32(2.0 * spread_px), 0.0, 1.0)
                hi_sdf = np.clip(np.round(norm * 255.0), 0, 255).astype(np.uint8)
                cell_img = Image.fromarray(hi_sdf, mode="L").resize(
                    (cell_w, cell_h), Image.Resampling.BILINEAR
                )
                cell_bytes = np.asarray(cell_img, dtype=np.uint8).tobytes()
        else:
            cell_img = ss_canvas.resize((cell_w, cell_h), Image.Resampling.LANCZOS)
            cell_bytes = np.asarray(cell_img, dtype=np.uint8).tobytes()

        rendered.append((cp, u_size, cell_w, cell_h, cell_bytes))
    return rendered


# ---------------------------------------------------------------------------
# محرك الرسم 2: Windows GDI الأصلي (صفر تبعيات خارجية)
# ---------------------------------------------------------------------------

def _read_ttf_family_name(ttf_path: str) -> Optional[str]:
    """قراءة اسم عائلة الخط من جدول SFNT 'name' دون تبعيات خارجية."""
    try:
        with open(ttf_path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if len(data) < 12:
        return None
    num_tables = struct.unpack_from(">H", data, 4)[0]
    if 12 + num_tables * 16 > len(data):
        return None
    for i in range(num_tables):
        rec = 12 + i * 16
        if data[rec : rec + 4] == b"name":
            off, length = struct.unpack_from(">II", data, rec + 8)
            if off + 6 > len(data) or off + length > len(data):
                return None
            cnt, str_off = struct.unpack_from(">HH", data, off + 2)
            base = off + str_off
            fallback: Optional[str] = None
            for j in range(cnt):
                nrec = off + 6 + j * 12
                if nrec + 12 > len(data):
                    break
                pid, eid, _lid, nid, slen, soff = struct.unpack_from(">HHHHHH", data, nrec)
                if nid not in (1, 16) or base + soff + slen > len(data):
                    continue
                raw = data[base + soff : base + soff + slen]
                if pid == 3 and eid in (1, 10):
                    val = raw.decode("utf-16-be", errors="ignore").strip("\x00 ").strip()
                    if val:
                        if nid == 1:
                            return val
                        if fallback is None:
                            fallback = val
                elif pid == 1 and fallback is None:
                    val = raw.decode("latin-1", errors="ignore").strip("\x00 ").strip()
                    if val:
                        fallback = val
            return fallback
    return None


class _GdiBitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _render_arabic_cells_gdi(
    ttf_path: str,
    codepoints: Sequence[int],
    v_size: int,
    x_pad: int,
    y_pad: int,
    baseline_y: int,
    cap_h: int,
    is_distance_field: bool,
) -> List[Tuple[int, int, int, int, bytes]]:
    """رسم محارف العربية عبر Windows GDI (gdi32.dll) وحساب SDF بلغة Python خالصة."""
    if os.name != "nt":
        raise RuntimeError("محرك GDI متاح على Windows فقط.")

    family_name = _read_ttf_family_name(ttf_path)
    if not family_name:
        raise RuntimeError(f"تعذر قراءة اسم عائلة الخط من '{ttf_path}'.")
    gdi_face = family_name[:31]  # GDI LOGFONT lfFaceName يقتطع عند 31 محرفاً + '\0'

    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi32.AddFontResourceExW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    gdi32.AddFontResourceExW.restype = ctypes.c_int
    gdi32.RemoveFontResourceExW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    gdi32.RemoveFontResourceExW.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
    gdi32.CreateFontW.restype = wintypes.HFONT
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
    gdi32.SetTextAlign.argtypes = [wintypes.HDC, wintypes.UINT]
    gdi32.GetTextExtentPoint32W.argtypes = [
        wintypes.HDC,
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.SIZE),
    ]
    gdi32.GetTextExtentPoint32W.restype = wintypes.BOOL
    gdi32.ExtTextOutW.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_void_p,
    ]
    gdi32.ExtTextOutW.restype = wintypes.BOOL
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP

    fr_private = 0x10
    added = gdi32.AddFontResourceExW(ttf_path, fr_private, None)
    if not added:
        raise RuntimeError(f"فشل تحميل الخط '{ttf_path}' عبر AddFontResourceExW.")

    ss = 2
    dib_w = max(128, (v_size + 2 * x_pad) * ss * 3)
    dib_h = max(128, (v_size + 2 * y_pad) * ss * 2)
    hdc = None
    hbmp = None
    hfont = None
    old_bmp = None
    old_font = None

    try:
        hdc = gdi32.CreateCompatibleDC(None)
        if not hdc:
            raise RuntimeError("فشل CreateCompatibleDC أثناء توليد أطلس الخط.")

        bmi = _GdiBitmapInfoHeader()
        bmi.biSize = ctypes.sizeof(_GdiBitmapInfoHeader)
        bmi.biWidth = dib_w
        bmi.biHeight = -dib_h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            raise RuntimeError("فشل CreateDIBSection أثناء توليد أطلس الخط.")

        old_bmp = gdi32.SelectObject(hdc, hbmp)
        gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
        gdi32.SetTextColor(hdc, 0x00FFFFFF)
        gdi32.SetTextAlign(hdc, 0x0018)  # TA_BASELINE | TA_LEFT

        quality = 3 if is_distance_field else 4  # NONANTIALIASED_QUALITY vs ANTIALIASED_QUALITY
        probe_px = max(12, int(round(cap_h * 1.35))) * ss
        hfont_probe = gdi32.CreateFontW(-probe_px, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, quality, 0, gdi_face)
        if not hfont_probe:
            raise RuntimeError(f"فشل CreateFontW للخط '{gdi_face}'.")
        old_font = gdi32.SelectObject(hdc, hfont_probe)

        # معايرة حجم الخط بمقياس الألف 'ا' ليطابق cap_h * ss
        ctypes.memset(bits_ptr, 0, dib_w * dib_h * 4)
        gdi32.ExtTextOutW(hdc, 16, dib_h // 2 + 10, 0, None, "\u0627", 1, None)
        raw_arr = (ctypes.c_ubyte * (dib_w * dib_h * 4)).from_address(bits_ptr.value)
        raw_bytes = bytes(raw_arr)
        ink_ys = [
            y for y in range(dib_h)
            if any(raw_bytes[(y * dib_w + x) * 4] > 0 for x in range(dib_w))
        ]
        calibrated_px = probe_px
        if ink_ys:
            alef_h = max(1, ink_ys[-1] - ink_ys[0] + 1)
            calibrated_px = max(10 * ss, int(round(probe_px * ((cap_h * ss) / float(alef_h)))))

        if calibrated_px != probe_px:
            hfont = gdi32.CreateFontW(-calibrated_px, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, quality, 0, gdi_face)
            if hfont:
                gdi32.SelectObject(hdc, hfont)
                gdi32.DeleteObject(hfont_probe)
            else:
                hfont = hfont_probe
        else:
            hfont = hfont_probe

        rendered: List[Tuple[int, int, int, int, bytes]] = []
        ext_sz = wintypes.SIZE()
        draw_x = x_pad * ss
        draw_y = (y_pad + baseline_y) * ss
        eto_clip = 0x0004  # ETO_CLIPPED
        clip_rect = wintypes.RECT()

        for cp in codepoints:
            ch = chr(cp)
            gdi32.GetTextExtentPoint32W(hdc, ch, 1, ctypes.byref(ext_sz))
            u_size = max(1, int(round(ext_sz.cx / float(ss))))
            cell_w = min(dib_w // ss, u_size + 2 * x_pad)
            cell_h = min(dib_h // ss, v_size + 2 * y_pad)
            ss_w = cell_w * ss
            ss_h = cell_h * ss

            ctypes.memset(bits_ptr, 0, dib_w * ss_h * 4)
            clip_rect.left = 0
            clip_rect.top = 0
            clip_rect.right = ss_w
            clip_rect.bottom = ss_h
            gdi32.ExtTextOutW(hdc, draw_x, draw_y, eto_clip, ctypes.byref(clip_rect), ch, 1, None)

            slice_bytes = bytes((ctypes.c_ubyte * (dib_w * ss_h * 4)).from_address(bits_ptr.value))
            row_stride = dib_w * 4
            hi_gray: List[List[int]] = [
                [slice_bytes[y * row_stride + x * 4] for x in range(ss_w)]
                for y in range(ss_h)
            ]

            cell_bytes = _compute_sdf_cell_bytes_py(
                hi_gray=hi_gray,
                cell_w=cell_w,
                cell_h=cell_h,
                ss=ss,
                cap_h=cap_h,
                x_pad=x_pad,
                y_pad=y_pad,
                is_distance_field=is_distance_field,
            )
            rendered.append((cp, u_size, cell_w, cell_h, cell_bytes))

        return rendered
    finally:
        if hdc and old_font:
            gdi32.SelectObject(hdc, old_font)
        if hfont:
            gdi32.DeleteObject(hfont)
        if hdc and old_bmp:
            gdi32.SelectObject(hdc, old_bmp)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc:
            gdi32.DeleteDC(hdc)
        gdi32.RemoveFontResourceExW(ttf_path, fr_private, None)


def _build_expanded_arabic_atlas(
    font_info: ParsedOfflineUFont,
    ttf_path: str,
    backend: str = "auto",
) -> Tuple[int, int, bytes, List[OfflineFontCharacter], Dict[int, int]]:
    """توسيع أطلس Texture2D وإضافة محارف العربية (الأساسية + Presentation Forms-B) بدقة SDF."""
    if not _can_render_offline_fonts():
        raise RuntimeError("لا تتوفر مكتبات الرسم (Pillow/numpy أو Windows GDI) لتوليد أطلس الخط العربي.")

    orig_w = font_info.size_x
    orig_h = font_info.size_y
    v_size = max(12, max((c.v_size for c in font_info.characters if c.v_size > 0), default=26))
    x_pad = max(2, font_info.x_padding)
    y_pad = max(2, font_info.y_padding)
    baseline_y, cap_h = _measure_original_baseline_and_cap(font_info)

    existing_remap = dict(font_info.char_remap)
    new_codepoints = [cp for cp in _ARABIC_ATLAS_CODEPOINTS if cp not in existing_remap]

    chosen_backend = backend.lower().strip()
    if chosen_backend == "auto":
        chosen_backend = "pil" if _HAS_SDF_RENDER_DEPS else "gdi"

    if chosen_backend == "pil":
        if not _HAS_SDF_RENDER_DEPS:
            raise RuntimeError("مكتبتا Pillow و numpy غير متوفرتين لوضع 'pil'.")
        rendered_cells = _render_arabic_cells_pil(
            ttf_path=ttf_path,
            codepoints=new_codepoints,
            v_size=v_size,
            x_pad=x_pad,
            y_pad=y_pad,
            baseline_y=baseline_y,
            cap_h=cap_h,
            is_distance_field=font_info.is_distance_field,
        )
    elif chosen_backend == "gdi":
        rendered_cells = _render_arabic_cells_gdi(
            ttf_path=ttf_path,
            codepoints=new_codepoints,
            v_size=v_size,
            x_pad=x_pad,
            y_pad=y_pad,
            baseline_y=baseline_y,
            cap_h=cap_h,
            is_distance_field=font_info.is_distance_field,
        )
    else:
        raise ValueError(f"محرك رسم غير مدعوم: {backend}")

    bpp = 1 if font_info.pixel_format == "PF_G8" else 4
    new_w = max(orig_w, 1024)
    new_h = max(orig_h * 2, 512)
    packed_positions: Optional[List[Tuple[int, int, int, int, int, int, bytes]]] = None

    while new_h <= 4096:
        cur_x = orig_w + x_pad + 2
        cur_y = y_pad + 2
        row_step = v_size + 2 * y_pad + 2
        placements: List[Tuple[int, int, int, int, int, int, bytes]] = []
        fit_ok = True

        for cp, u_size, cell_w, cell_h, cell_bytes in rendered_cells:
            if cur_x + cell_w + 2 > new_w:
                cur_y += row_step
                cur_x = (orig_w + x_pad + 2) if cur_y < orig_h else (x_pad + 2)
            if cur_y + cell_h + 2 > new_h:
                fit_ok = False
                break
            glyph_u = cur_x + x_pad
            glyph_v = cur_y + y_pad
            placements.append((cp, glyph_u, glyph_v, u_size, cell_w, cell_h, cell_bytes))
            cur_x += cell_w + 2

        if fit_ok:
            packed_positions = placements
            break
        if new_w < 2048 and new_w <= new_h:
            new_w *= 2
        else:
            new_h *= 2

    if packed_positions is None:
        raise RuntimeError("تعذر استيعاب جميع المحارف العربية داخل حدود أطلس الخط (4096x4096).")

    # نسخ الأطلس الأصلي ولصق الخلايا العربية بلغة Python خالصة
    new_atlas = bytearray(new_w * new_h * bpp)
    orig_stride = orig_w * bpp
    new_stride = new_w * bpp
    orig_px = font_info.pixel_bytes
    for row in range(orig_h):
        dst_off = row * new_stride
        src_off = row * orig_stride
        new_atlas[dst_off : dst_off + orig_stride] = orig_px[src_off : src_off + orig_stride]

    for _cp, glyph_u, glyph_v, _u_size, cell_w, cell_h, cell_bytes in packed_positions:
        px = glyph_u - x_pad
        py = glyph_v - y_pad
        if bpp == 1:
            for r in range(cell_h):
                dst_off = (py + r) * new_stride + px
                src_off = r * cell_w
                new_atlas[dst_off : dst_off + cell_w] = cell_bytes[src_off : src_off + cell_w]
        else:
            for r in range(cell_h):
                dst_off = (py + r) * new_stride + px * 4
                src_off = r * cell_w
                for c in range(cell_w):
                    a = cell_bytes[src_off + c]
                    d = dst_off + c * 4
                    new_atlas[d] = 255
                    new_atlas[d + 1] = 255
                    new_atlas[d + 2] = 255
                    new_atlas[d + 3] = a

    new_chars = list(font_info.characters)
    new_remap = dict(existing_remap)
    if not new_remap:
        for idx_c in range(len(font_info.characters)):
            new_remap[idx_c] = idx_c

    for zw_cp in _ZERO_WIDTH_CODEPOINTS:
        new_remap.setdefault(zw_cp, 0)

    for cp, glyph_u, glyph_v, u_size, _cw, _ch, _cb in packed_positions:
        char_idx = len(new_chars)
        new_chars.append(
            OfflineFontCharacter(
                start_u=glyph_u,
                start_v=glyph_v,
                u_size=u_size,
                v_size=v_size,
                texture_index=0,
                vertical_offset=0,
            )
        )
        new_remap[cp] = char_idx

    return new_w, new_h, bytes(new_atlas), new_chars, new_remap


def _append_uasset_names_for_offline_font(
    orig_uasset: bytes,
    parsed: dict,
    needed_names: Sequence[str],
    bulk_data_start_off: Optional[int] = None,
) -> Tuple[bytes, Dict[str, int], int]:
    """إضافة أسماء ناقصة (مثل IsRemapped/IntProperty) لجدول أسماء .uasset مع تحديث الإزاحات الدقيقة."""
    names = [n["name"] for n in parsed["names"]]
    name_to_idx = {n: i for i, n in enumerate(names)}
    to_append = [n for n in needed_names if n not in name_to_idx]
    if not to_append:
        return orig_uasset, name_to_idx, 0

    has_hashes = parsed.get("has_name_hashes", True)
    extra_chunks: List[bytes] = []
    for text in to_append:
        name_to_idx[text] = len(names)
        names.append(text)
        if has_hashes:
            nc_h, c_h = ue_fname_hashes(text)
            extra_chunks.append(write_fstring(text) + struct.pack("<HH", nc_h, c_h))
        else:
            extra_chunks.append(write_fstring(text))

    extra_bytes = b"".join(extra_chunks)
    delta = len(extra_bytes)
    old_name_map_end = parsed["name_map_end"]

    head_buf = bytearray(orig_uasset[:old_name_map_end]) + extra_bytes
    tail_buf = bytearray(orig_uasset[old_name_map_end:])

    struct.pack_into("<i", head_buf, parsed["total_header_size_off"], parsed["total_header_size"] + delta)
    struct.pack_into("<i", head_buf, parsed["name_count_off"], parsed["name_count"] + len(to_append))

    bulk_range = (
        (bulk_data_start_off, bulk_data_start_off + 8)
        if bulk_data_start_off is not None
        else None
    )
    patch_summary_offsets_after_name_resize(head_buf, parsed, delta, bulk_range=bulk_range)

    return bytes(head_buf) + bytes(tail_buf), name_to_idx, delta


def patch_offline_ufont_pair(
    uasset_bytes: bytes,
    uexp_bytes: bytes,
    ttf_path: str,
    backend: str = "auto",
) -> Optional[Tuple[bytes, bytes]]:
    """حقن محارف العربية في أصل UFont غير متصل (.uasset + .uexp) مع التحقق الدائري الصارم."""
    font_info = parse_offline_ufont_pair(uasset_bytes, uexp_bytes)
    if font_info is None:
        return None

    new_w, new_h, new_pixels, new_chars, new_remap = _build_expanded_arabic_atlas(
        font_info,
        ttf_path,
        backend=backend,
    )

    new_uasset_hdr, name_to_idx, ua_delta = _append_uasset_names_for_offline_font(
        uasset_bytes,
        font_info.parsed_summary,
        ("IsRemapped", "IntProperty"),
        bulk_data_start_off=font_info.bulk_data_start_off,
    )

    # 1. إعادة بناء Export 0 (UFont)
    orig_exp0 = uexp_bytes[: font_info.exp0_end]
    exp0_buf = bytearray(orig_exp0)

    if font_info.tex_page_width_off is not None:
        struct.pack_into("<i", exp0_buf, font_info.tex_page_width_off, new_w)
    if font_info.is_remapped_val_off is not None:
        struct.pack_into("<i", exp0_buf, font_info.is_remapped_val_off, 1)

    new_chars_blob = b"".join(
        struct.pack(
            _FONT_CHARACTER_STRUCT_FMT,
            c.start_u,
            c.start_v,
            c.u_size,
            c.v_size,
            c.texture_index,
            c.vertical_offset,
        )
        for c in new_chars
    )
    chars_delta = len(new_chars_blob) - (font_info.chars_data_end - font_info.chars_data_start)
    old_outer_sz = struct.unpack_from("<i", exp0_buf, font_info.chars_prop_size_off)[0]
    struct.pack_into("<i", exp0_buf, font_info.chars_prop_size_off, old_outer_sz + chars_delta)
    struct.pack_into("<i", exp0_buf, font_info.chars_count_off, len(new_chars))
    if font_info.chars_inner_size_off >= 0:
        old_inner_sz = struct.unpack_from("<i", exp0_buf, font_info.chars_inner_size_off)[0]
        struct.pack_into("<i", exp0_buf, font_info.chars_inner_size_off, old_inner_sz + chars_delta)

    remap_items = sorted(new_remap.items())
    new_remap_blob = struct.pack("<i", len(remap_items)) + b"".join(
        struct.pack("<HH", k, v) for k, v in remap_items
    )
    exp0_buf[font_info.char_remap_off :] = new_remap_blob

    if font_info.is_remapped_val_off is None:
        if font_info.file_version_ue5 >= 1012:
            # UE 5.4+ FPropertyTag: Name(8) + TypeName(12: FName(8)+InnerCnt=0(4)) + Size(4) + Flags=0(1) + int32(1)
            is_remapped_prop = (
                struct.pack("<ii", name_to_idx["IsRemapped"], 0)
                + struct.pack("<iii", name_to_idx["IntProperty"], 0, 0)
                + struct.pack("<iB", 4, 0)
                + struct.pack("<i", 1)
            )
        else:
            is_remapped_prop = (
                struct.pack("<iiiiii", name_to_idx["IsRemapped"], 0, name_to_idx["IntProperty"], 0, 4, 0)
                + b"\x00"
                + struct.pack("<i", 1)
            )
        exp0_buf[font_info.exp0_none_off : font_info.exp0_none_off] = is_remapped_prop

    exp0_buf[font_info.chars_data_start : font_info.chars_data_end] = new_chars_blob
    new_exp0 = bytes(exp0_buf)

    # 2. إعادة بناء Export 1 (Texture2D) مع الحفاظ على FName("None") الأخير ودعم multi-mip وUE <= 4.19
    new_uasset_len = len(new_uasset_hdr)
    new_exp0_len = len(new_exp0)
    orig_exp1 = uexp_bytes[font_info.exp0_end : font_info.exp0_end + font_info.exp1_len]
    exp1_buf = bytearray(orig_exp1)

    if font_info.imported_size_off is not None:
        struct.pack_into("<ii", exp1_buf, font_info.imported_size_off, new_w, new_h)
    struct.pack_into("<ii", exp1_buf, font_info.size_xy_off, new_w, new_h)
    struct.pack_into("<i", exp1_buf, font_info.num_mips_off, 1)
    struct.pack_into("<i", exp1_buf, font_info.mip0_elem_count_off, len(new_pixels))
    struct.pack_into("<i", exp1_buf, font_info.mip0_size_on_disk_off, len(new_pixels))
    struct.pack_into(
        "<q",
        exp1_buf,
        font_info.mip0_offset_in_file_off,
        new_uasset_len + new_exp0_len + font_info.mip0_payload_rel_off,
    )

    mip0_dims = (
        struct.pack("<iii", new_w, new_h, 1)
        if font_info.mip_has_size_z
        else struct.pack("<ii", new_w, new_h)
    )
    new_exp1_head = bytes(exp1_buf[: font_info.mip0_payload_rel_off])
    new_exp1_buf = bytearray(new_exp1_head + new_pixels + mip0_dims + font_info.exp1_none_fname_bytes)
    new_exp1_len = len(new_exp1_buf)
    struct.pack_into(
        "<q",
        new_exp1_buf,
        font_info.skip_offset_off,
        new_uasset_len + new_exp0_len + new_exp1_len - 8,
    )
    new_exp1 = bytes(new_exp1_buf)

    # 2b. إزاحة الصفحات الإضافية (Export 2+) إن كان الأصل متعدد صفحات Texture2D
    extra_chunks: List[bytes] = []
    shift_after_exp1 = ua_delta + (new_exp0_len - font_info.exp0_end) + (new_exp1_len - font_info.exp1_len)
    ua_buf = bytearray(new_uasset_hdr)
    pair_fmt = "<qq" if font_info.serial_is_64 else "<ii"

    for extra_info in font_info.extra_exports_info:
        rel_st = extra_info["rel_start"]
        sz = extra_info["serial_size"]
        ex_buf = bytearray(uexp_bytes[rel_st : rel_st + sz])
        sk_rel = extra_info["skip_off_rel"]
        old_sk = struct.unpack_from("<q", ex_buf, sk_rel)[0]
        struct.pack_into("<q", ex_buf, sk_rel, old_sk + shift_after_exp1)
        for m_off in extra_info["mip_offset_fields"]:
            old_moff = struct.unpack_from("<q", ex_buf, m_off)[0]
            struct.pack_into("<q", ex_buf, m_off, old_moff + shift_after_exp1)
        extra_chunks.append(bytes(ex_buf))
        struct.pack_into(
            pair_fmt,
            ua_buf,
            extra_info["pair_off"] + ua_delta,
            sz,
            extra_info["serial_offset"] + shift_after_exp1,
        )

    extra_total_len = sum(len(c) for c in extra_chunks)

    # 3. تحديث Export[0], Export[1], BulkDataStartOffset في .uasset
    struct.pack_into(
        pair_fmt,
        ua_buf,
        font_info.exp0_serial_pair_off + ua_delta,
        new_exp0_len,
        new_uasset_len,
    )
    struct.pack_into(
        pair_fmt,
        ua_buf,
        font_info.exp1_serial_pair_off + ua_delta,
        new_exp1_len,
        new_uasset_len + new_exp0_len,
    )
    if font_info.bulk_data_start_off is not None:
        struct.pack_into(
            "<q",
            ua_buf,
            font_info.bulk_data_start_off,
            new_uasset_len + new_exp0_len + new_exp1_len + extra_total_len,
        )

    final_uasset = bytes(ua_buf)
    final_uexp = new_exp0 + new_exp1 + b"".join(extra_chunks) + UASSET_MAGIC_BYTES

    verified = parse_offline_ufont_pair(final_uasset, final_uexp)
    if (
        verified is None
        or verified.is_remapped != 1
        or len(verified.characters) != len(new_chars)
        or 0xFEE3 not in verified.char_remap
        or 0x0645 not in verified.char_remap
        or 0x200E not in verified.char_remap
        or verified.char_remap.get(0x200E) != new_remap.get(0x200E)
    ):
        raise RuntimeError("فشل التحقق الدائري لأصل الخط غير المتصل (Offline UFont) بعد التعديل.")

    return final_uasset, final_uexp


def patch_game_offline_ufonts(
    game_dir: str,
    ttf_path: str,
    pak_files: Optional[Sequence[str]] = None,
    exe_path: Optional[str] = None,
    aes_key: Optional[bytes] = None,
    utoc_files: Optional[Sequence[str]] = None,
) -> Tuple[Dict[str, bytes], int, List[str]]:
    """اكتشاف وتعديل خطوط Unreal غير المتصلة (مثل RobotoDistanceField) في .pak وIoStore لإضافة العربية."""
    if not ttf_path or not os.path.isfile(ttf_path):
        return {}, 0, []
    if not _can_render_offline_fonts():
        return (
            {},
            0,
            ["تعذر حقن محارف TextRenderComponent ثلاثية الأبعاد لعدم توفر Pillow/numpy أو Windows GDI."],
        )

    abs_dir = os.path.abspath(game_dir)
    layout = find_unreal_layout(abs_dir)
    if pak_files is None:
        pak_files = layout.pak_files
    if utoc_files is None:
        utoc_files = layout.utoc_files
    if exe_path is None:
        exe_path = layout.exe_path

    effective_aes_key = aes_key or get_registered_game_aes_key(abs_dir)

    filtered_paks = [
        os.path.abspath(p)
        for p in (pak_files or ())
        if os.path.basename(p).lower() != "z_arabicl10n_p.pak"
        and "~mods" not in os.path.dirname(os.path.abspath(p)).replace("\\", "/").lower().split("/")
    ]
    filtered_paks.sort(key=pak_patch_priority)

    latest_candidates: Dict[str, Tuple[PakInfo, PakEntry, PakEntry]] = {}
    for pak_path in filtered_paks:
        pinfo = parse_pak_header_and_entries(
            pak_path,
            aes_key=effective_aes_key,
            auto_resolve_key=True,
            exe_path=exe_path,
        )
        if pinfo is None or (pinfo.encrypted_index and not pinfo.index_decrypted):
            continue
        if effective_aes_key is None and pinfo.aes_key is not None:
            effective_aes_key = pinfo.aes_key
        by_low = {e.path.replace("\\", "/").lstrip("/").lower(): e for e in pinfo.entries}
        for low_p, entry in by_low.items():
            if not low_p.endswith(".uasset"):
                continue
            if "font" not in low_p and "roboto" not in low_p:
                continue
            uexp_entry = by_low.get(low_p[:-7] + ".uexp")
            if uexp_entry is None:
                continue
            latest_candidates[low_p] = (pinfo, entry, uexp_entry)

    pak_entries: Dict[str, bytes] = {}
    patched_count = 0
    warnings: List[str] = []
    pak_handles: Dict[str, object] = {}

    try:
        for low_p in sorted(latest_candidates):
            pinfo, ua_entry, uexp_entry = latest_candidates[low_p]
            if (ua_entry.encrypted or uexp_entry.encrypted) and not pinfo.aes_key:
                continue
            fp = pak_handles.get(pinfo.container_path)
            if fp is None:
                try:
                    fp = open(pinfo.container_path, "rb")
                    pak_handles[pinfo.container_path] = fp
                except OSError:
                    continue

            ua_bytes = read_pak_entry_bytes(pinfo, ua_entry, file_obj=fp)
            if not ua_bytes or b"FontCharacter" not in ua_bytes or b"Texture2D" not in ua_bytes:
                continue
            ue_bytes = read_pak_entry_bytes(pinfo, uexp_entry, file_obj=fp)
            if not ue_bytes:
                continue

            parsed = parse_offline_ufont_pair(ua_bytes, ue_bytes)
            if parsed is None:
                continue
            if 0xFEE3 in parsed.char_remap and 0x0645 in parsed.char_remap:
                continue

            try:
                patched = patch_offline_ufont_pair(ua_bytes, ue_bytes, ttf_path)
            except Exception as exc:
                warnings.append(f"تعذر حقن العربية في الخط غير المتصل '{ua_entry.path}': {exc}")
                continue
            if patched is None:
                continue

            new_ua, new_ue = patched
            ua_rel = ua_entry.path.replace("\\", "/").lstrip("/")
            ue_rel = uexp_entry.path.replace("\\", "/").lstrip("/")
            pak_entries[ua_rel] = new_ua
            pak_entries[ue_rel] = new_ue
            patched_count += 1
    finally:
        for fp in pak_handles.values():
            try:
                fp.close()
            except OSError:
                pass

    # دعم أصول UFont غير المتصلة الكلاسيكية داخل حاويات IoStore (.utoc/.ucas)
    filtered_utocs = [
        os.path.abspath(u)
        for u in (utoc_files or ())
        if "~mods" not in os.path.dirname(os.path.abspath(u)).replace("\\", "/").lower().split("/")
    ]
    filtered_utocs.sort(key=pak_patch_priority)
    latest_io: Dict[str, Tuple[IoStoreContainer, IoStoreEntry, IoStoreEntry]] = {}
    resolved_utoc_list: List[IoStoreContainer] = []
    for upath in filtered_utocs:
        cont = parse_iostore_container(
            upath,
            aes_key=effective_aes_key,
            auto_resolve_key=True,
            exe_path=exe_path,
        )
        if cont is None or not cont.ucas_present or (cont.encrypted and not cont.index_decrypted):
            continue
        resolved_utoc_list.append(cont)
        io_by_low = {e.path.replace("\\", "/").lstrip("/").lower(): e for e in cont.entries}
        for low_p, entry in io_by_low.items():
            if not low_p.endswith(".uasset") or low_p in latest_candidates:
                continue
            if "font" not in low_p and "roboto" not in low_p:
                continue
            uexp_entry = io_by_low.get(low_p[:-7] + ".uexp")
            if uexp_entry is None:
                continue
            latest_io[low_p] = (cont, entry, uexp_entry)

    for cont in resolved_utoc_list:
        io_keys = [nk for nk, (c, _, _) in latest_io.items() if c is cont]
        if not io_keys:
            continue
        with ExitStack() as io_stack:
            io_handles = _open_ucas_handles(cont, io_stack)
            if not any(h is not None for h in io_handles):
                continue
            for low_p in sorted(io_keys):
                _, ua_entry, uexp_entry = latest_io[low_p]
                ua_bytes = read_iostore_entry_bytes(cont, ua_entry, partition_handles=io_handles)
                if not ua_bytes or b"FontCharacter" not in ua_bytes or b"Texture2D" not in ua_bytes:
                    continue
                ue_bytes = read_iostore_entry_bytes(cont, uexp_entry, partition_handles=io_handles)
                if not ue_bytes:
                    continue
                parsed = parse_offline_ufont_pair(ua_bytes, ue_bytes)
                if parsed is None:
                    continue
                if 0xFEE3 in parsed.char_remap and 0x0645 in parsed.char_remap:
                    continue
                try:
                    patched = patch_offline_ufont_pair(ua_bytes, ue_bytes, ttf_path)
                except Exception as exc:
                    warnings.append(f"تعذر حقن العربية في الخط غير المتصل '{ua_entry.path}': {exc}")
                    continue
                if patched is None:
                    continue
                new_ua, new_ue = patched
                pak_entries[ua_entry.path.replace("\\", "/").lstrip("/")] = new_ua
                pak_entries[uexp_entry.path.replace("\\", "/").lstrip("/")] = new_ue
                patched_count += 1

    return pak_entries, patched_count, warnings
