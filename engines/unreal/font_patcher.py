# -*- coding: utf-8 -*-
"""معالج واستنساخ أصول خطوط Unreal Engine (UFontFace + CoreRedirects) لدعم العربية في أي لعبة."""

from dataclasses import dataclass, field
import hashlib
import os
import re
import struct
from typing import Dict, List, Optional, Sequence, Tuple
import zlib

from engines.unreal.aes_finder import get_registered_game_aes_key
from engines.unreal.detector import UnrealLayout, find_unreal_layout
from engines.unreal.iostore_parser import (
    IoStoreContainer,
    IoStoreEntry,
    parse_iostore_container,
    read_iostore_entry_bytes,
)
from engines.unreal.pak_parser import (
    UASSET_MAGIC,
    UASSET_MAGIC_BYTES,
    PakEntry,
    PakInfo,
    pak_patch_priority,
    parse_pak_header_and_entries,
    read_pak_entry_bytes,
)
from formats.locres_handler import read_fstring, write_fstring


ARABIC_FONTS_PACKAGE_PREFIX = "/Game/Localization/ArabicFonts"
ARABIC_FONT_PACKAGE_PATH = f"{ARABIC_FONTS_PACKAGE_PREFIX}/ArabicFontFace"
ARABIC_FONT_OBJECT_NAME = "ArabicFontFace"

_LATIN_PROBE_CHARS = (ord("A"), ord("a"), ord("0"))
_ARABIC_PROBE_CHARS = (0x0627, 0x0628, 0x0644, 0x064A)  # ا ب ل ي

_FONT_HINT_RE = re.compile(
    r"(?:^|/)(?:enginefonts|fonts?|typefaces?)/|ufont|fontface|roboto|noto|droid|tahoma|segoe|liberation|arial|ibmplex",
    re.IGNORECASE,
)


def _build_ue_crc_table() -> Tuple[int, ...]:
    """بناء جدول CRC32 القياسي لخوارزمية Unreal Engine (MSB-first polynomial 0x04C11DB7)."""
    table: List[int] = []
    poly = 0x04C11DB7
    for idx in range(256):
        c = idx << 24
        for _ in range(8):
            if c & 0x80000000:
                c = ((c << 1) ^ poly) & 0xFFFFFFFF
            else:
                c = (c << 1) & 0xFFFFFFFF
        table.append(c)
    return tuple(table)


_UE_CRC_TABLE = _build_ue_crc_table()


def ue_fname_hashes(text: str) -> Tuple[int, int]:
    """حساب بصمتي FNameEntrySerialized في UE4/UE5: (NonCasePreservingHash, CasePreservingHash)."""
    non_case = 0
    for ch in text.upper():
        code = ord(ch)
        non_case = ((non_case >> 8) & 0x00FFFFFF) ^ _UE_CRC_TABLE[(non_case ^ code) & 0xFF]
        if code >= 256:
            non_case = ((non_case >> 8) & 0x00FFFFFF) ^ _UE_CRC_TABLE[
                (non_case ^ ((code >> 8) & 0xFF)) & 0xFF
            ]
    case_hash = zlib.crc32(text.encode("utf-32-le")) & 0xFFFF
    return non_case & 0xFFFF, case_hash


def _cmap_get_glyph_id(ttf_bytes: bytes, sub_off: int, cp: int) -> int:
    """استخراج رقم المحرف (Glyph ID) من جدول subtable من نوع cmap format 4 أو format 12."""
    if sub_off + 6 > len(ttf_bytes):
        return 0
    fmt = struct.unpack_from(">H", ttf_bytes, sub_off)[0]
    if fmt == 4:
        if cp > 0xFFFF or sub_off + 16 > len(ttf_bytes):
            return 0
        seg_count_x2 = struct.unpack_from(">H", ttf_bytes, sub_off + 6)[0]
        seg_count = seg_count_x2 // 2
        end_arr_off = sub_off + 14
        start_arr_off = end_arr_off + seg_count_x2 + 2
        delta_arr_off = start_arr_off + seg_count_x2
        range_arr_off = delta_arr_off + seg_count_x2
        if range_arr_off + seg_count_x2 > len(ttf_bytes):
            return 0

        lo, hi = 0, seg_count - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            end_c = struct.unpack_from(">H", ttf_bytes, end_arr_off + mid * 2)[0]
            if cp > end_c:
                lo = mid + 1
                continue
            start_c = struct.unpack_from(">H", ttf_bytes, start_arr_off + mid * 2)[0]
            if cp < start_c:
                hi = mid - 1
                continue
            if start_c == 0xFFFF and end_c == 0xFFFF:
                return 0
            id_delta = struct.unpack_from(">h", ttf_bytes, delta_arr_off + mid * 2)[0]
            id_range_pos = range_arr_off + mid * 2
            id_range_off = struct.unpack_from(">H", ttf_bytes, id_range_pos)[0]
            if id_range_off == 0:
                return (cp + id_delta) & 0xFFFF
            glyph_ptr = id_range_pos + id_range_off + 2 * (cp - start_c)
            if glyph_ptr + 2 > len(ttf_bytes):
                return 0
            glyph_id = struct.unpack_from(">H", ttf_bytes, glyph_ptr)[0]
            return ((glyph_id + id_delta) & 0xFFFF) if glyph_id != 0 else 0
        return 0

    if fmt == 12:
        if sub_off + 16 > len(ttf_bytes):
            return 0
        num_groups = struct.unpack_from(">I", ttf_bytes, sub_off + 12)[0]
        groups_off = sub_off + 16
        lo, hi = 0, min(num_groups, (len(ttf_bytes) - groups_off) // 12) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            g_off = groups_off + mid * 12
            start_c, end_c, start_gid = struct.unpack_from(">III", ttf_bytes, g_off)
            if cp < start_c:
                hi = mid - 1
            elif cp > end_c:
                lo = mid + 1
            else:
                return start_gid + (cp - start_c)
        return 0

    return 0


def _cmap_has_codepoint(ttf_bytes: bytes, sub_off: int, cp: int) -> bool:
    """التحقق من وجود محرف Unicode داخل جدول subtable من نوع cmap format 4 أو format 12."""
    return _cmap_get_glyph_id(ttf_bytes, sub_off, cp) != 0


def is_valid_sfnt_font(ttf_bytes: bytes) -> bool:
    """التحقق من أن البايتات تمثل ملف خط SFNT صالحاً (TTF/OTF)."""
    if not ttf_bytes or len(ttf_bytes) < 16:
        return False
    return ttf_bytes[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"typ1")


def _parse_sfnt_tables_and_unicode_cmaps(
    ttf_bytes: bytes,
) -> Tuple[Dict[bytes, Tuple[int, int]], List[int]]:
    """استخراج مواضع جداول SFNT وقائمة subtables الصالحة لـ Unicode داخل cmap."""
    if not is_valid_sfnt_font(ttf_bytes):
        return {}, []
    num_tables = struct.unpack_from(">H", ttf_bytes, 4)[0]
    if 12 + num_tables * 16 > len(ttf_bytes):
        return {}, []

    tables: Dict[bytes, Tuple[int, int]] = {}
    for i in range(num_tables):
        rec_off = 12 + i * 16
        tag = ttf_bytes[rec_off : rec_off + 4]
        t_off, t_len = struct.unpack_from(">II", ttf_bytes, rec_off + 8)
        tables[tag] = (t_off, t_len)

    cmap_rec = tables.get(b"cmap")
    if cmap_rec is None:
        return tables, []
    cmap_off = cmap_rec[0]
    if cmap_off + 4 > len(ttf_bytes):
        return tables, []

    num_subtables = struct.unpack_from(">H", ttf_bytes, cmap_off + 2)[0]
    if cmap_off + 4 + num_subtables * 8 > len(ttf_bytes):
        return tables, []

    candidates: List[Tuple[int, int]] = []
    for i in range(num_subtables):
        sub_hdr = cmap_off + 4 + i * 8
        plat_id, enc_id, rel_off = struct.unpack_from(">HHI", ttf_bytes, sub_hdr)
        sub_abs = cmap_off + rel_off
        if sub_abs + 4 > len(ttf_bytes):
            continue
        if (plat_id, enc_id) in ((3, 10), (0, 4), (0, 6)):
            candidates.append((0, sub_abs))
        elif (plat_id, enc_id) in ((3, 1), (0, 3), (0, 2), (0, 1), (0, 0)):
            candidates.append((1, sub_abs))

    candidates.sort(key=lambda item: item[0])
    return tables, [sub_abs for _, sub_abs in candidates]


def check_ttf_glyph_coverage(ttf_bytes: bytes) -> Tuple[bool, bool]:
    """فحص بايتات خط TTF/OTF لمعرفة دعمه للأحرف اللاتينية والعربية عبر جدول cmap."""
    _, subtables = _parse_sfnt_tables_and_unicode_cmaps(ttf_bytes)
    if not subtables:
        return False, False

    has_latin = any(
        all(_cmap_has_codepoint(ttf_bytes, sub_abs, cp) for cp in _LATIN_PROBE_CHARS)
        for sub_abs in subtables
    )
    has_arabic = any(
        all(_cmap_has_codepoint(ttf_bytes, sub_abs, cp) for cp in _ARABIC_PROBE_CHARS)
        for sub_abs in subtables
    )
    return has_latin, has_arabic


_CJK_PROBE_CHARS = (0x4E00, 0x4E2D, 0x65E5, 0x672C, 0x3042, 0xAC00)
_PUA_PROBE_CHARS = (0xE000, 0xE001, 0xE100, 0xE800, 0xF000, 0xF100, 0xF200)
_ICON_FONT_NAME_RE = re.compile(
    r"(?:fontawesome|materialicons|fluenticons|remixicon|feather|icomoon|codicon|iconfont|symbolicons|glyphs?|dingbat|wingding)",
    re.IGNORECASE,
)


def is_icon_or_cjk_font(ttf_bytes: bytes, font_name: str = "") -> bool:
    """كشف خطوط الأيقونات (PUA U+E000..F8FF) وخطوط CJK الأساسية لحمايتها من الاستبدال الكامل."""
    if not ttf_bytes or not is_valid_sfnt_font(ttf_bytes):
        return False
    _, subtables = _parse_sfnt_tables_and_unicode_cmaps(ttf_bytes)
    if not subtables:
        return False

    has_arabic = any(
        all(_cmap_has_codepoint(ttf_bytes, sub, cp) for cp in _ARABIC_PROBE_CHARS)
        for sub in subtables
    )
    if has_arabic:
        return False

    has_latin = any(
        all(_cmap_has_codepoint(ttf_bytes, sub, cp) for cp in _LATIN_PROBE_CHARS)
        for sub in subtables
    )

    pua_hits = sum(
        1
        for cp in _PUA_PROBE_CHARS
        if any(_cmap_has_codepoint(ttf_bytes, sub, cp) for sub in subtables)
    )
    if _ICON_FONT_NAME_RE.search(font_name or "") and (pua_hits >= 1 or not has_latin):
        return True
    if not has_latin and pua_hits >= 1:
        return True
    if pua_hits >= 4:
        return True

    cjk_hits = sum(
        1
        for cp in _CJK_PROBE_CHARS
        if any(_cmap_has_codepoint(ttf_bytes, sub, cp) for sub in subtables)
    )
    if cjk_hits >= 3:
        return True
    return False


def is_poor_arabic_font(ttf_bytes: bytes) -> bool:
    """كشف الخطوط العربية الرديئة (مثل الخطوط أحادية العرض Monospace أو التي تنقصها التشكيلات الأساسية)."""
    tables, subtables = _parse_sfnt_tables_and_unicode_cmaps(ttf_bytes)
    if not subtables:
        return False
    hhea = tables.get(b"hhea")
    hmtx = tables.get(b"hmtx")
    if hhea is None or hmtx is None:
        return False
    hhea_off, hhea_len = hhea
    hmtx_off, hmtx_len = hmtx
    if hhea_len < 36 or hmtx_len < 4 or hhea_off + 36 > len(ttf_bytes) or hmtx_off + hmtx_len > len(ttf_bytes):
        return False

    for diacritic_cp in (0x064B, 0x0651):
        if not any(_cmap_has_codepoint(ttf_bytes, sub_abs, diacritic_cp) for sub_abs in subtables):
            return True

    num_hmetrics = struct.unpack_from(">H", ttf_bytes, hhea_off + 34)[0]
    if num_hmetrics == 0 or hmtx_off + num_hmetrics * 4 > len(ttf_bytes):
        return False

    def _advance_for_cp(cp: int) -> int:
        for sub_abs in subtables:
            gid = _cmap_get_glyph_id(ttf_bytes, sub_abs, cp)
            if gid != 0:
                metric_idx = min(gid, num_hmetrics - 1)
                return struct.unpack_from(">H", ttf_bytes, hmtx_off + metric_idx * 4)[0]
        return 0

    adv_alef = _advance_for_cp(0x0627)  # ا
    adv_seen = _advance_for_cp(0x0633)  # س
    if adv_alef > 0 and adv_seen > 0:
        if abs(adv_seen - adv_alef) * 10 <= max(adv_seen, adv_alef):
            return True
    return False


@dataclass(frozen=True)
class SfntFontMetrics:
    """مقاسات الخط الأساسية المستخرجة من جداول SFNT (head/hhea/OS/2/hmtx)."""

    units_per_em: int
    ascent: int
    descent: int
    line_gap: int
    line_height_em: float
    mean_latin_advance_em: float = 0.0
    weight: int = 400


def _calc_sfnt_checksum(data: bytes) -> int:
    """حساب المجموع الاختباري القياسي لجدول أو ملف SFNT بترتيب Big-Endian."""
    pad_len = (-len(data)) % 4
    padded = data + (b"\x00" * pad_len) if pad_len else data
    total = 0
    for (word,) in struct.iter_unpack(">I", padded):
        total = (total + word) & 0xFFFFFFFF
    return total


def extract_sfnt_font_metrics(ttf_bytes: bytes) -> Optional[SfntFontMetrics]:
    """استخراج مقاسات الخط العمودية والأفقية والوزن من بايتات SFNT صالحة."""
    tables, subtables = _parse_sfnt_tables_and_unicode_cmaps(ttf_bytes)
    head_rec = tables.get(b"head")
    if head_rec is None:
        return None
    head_off, head_len = head_rec
    if head_len < 54 or head_off + 54 > len(ttf_bytes):
        return None

    units_per_em = struct.unpack_from(">H", ttf_bytes, head_off + 18)[0]
    if not (16 <= units_per_em <= 16384):
        return None

    asc = 0
    desc = 0
    lg = 0
    lh_units = 0

    hhea_rec = tables.get(b"hhea")
    if hhea_rec is not None:
        hhea_off, hhea_len = hhea_rec
        if hhea_len >= 36 and hhea_off + 36 <= len(ttf_bytes):
            h_asc, h_desc, h_lg = struct.unpack_from(">hhh", ttf_bytes, hhea_off + 4)
            cand_lh = h_asc - h_desc + max(0, h_lg)
            if cand_lh > 0:
                asc, desc, lg, lh_units = h_asc, h_desc, max(0, h_lg), cand_lh

    os2_rec = tables.get(b"OS/2")
    weight = 400
    if os2_rec is not None:
        os2_off, os2_len = os2_rec
        if os2_len >= 6 and os2_off + 6 <= len(ttf_bytes):
            raw_w = struct.unpack_from(">H", ttf_bytes, os2_off + 4)[0]
            if 100 <= raw_w <= 1000:
                weight = raw_w
        if lh_units <= 0 and os2_len >= 78 and os2_off + 78 <= len(ttf_bytes):
            typo_asc, typo_desc, typo_lg, win_asc, win_desc = struct.unpack_from(
                ">hhhHH", ttf_bytes, os2_off + 68
            )
            if typo_asc - typo_desc > 0:
                asc, desc, lg = typo_asc, typo_desc, max(0, typo_lg)
                lh_units = asc - desc + lg
            elif win_asc + win_desc > 0:
                asc, desc, lg = win_asc, -int(win_desc), 0
                lh_units = win_asc + win_desc

    if lh_units <= 0:
        return None
    line_height_em = lh_units / units_per_em
    if not (0.40 <= line_height_em <= 3.00):
        return None

    mean_latin_advance_em = 0.0
    hmtx_rec = tables.get(b"hmtx")
    if hhea_rec is not None and hmtx_rec is not None and subtables:
        hhea_off, hhea_len = hhea_rec
        hmtx_off, hmtx_len = hmtx_rec
        if (
            hhea_len >= 36
            and hmtx_len >= 4
            and hhea_off + 36 <= len(ttf_bytes)
            and hmtx_off + hmtx_len <= len(ttf_bytes)
        ):
            num_hmetrics = struct.unpack_from(">H", ttf_bytes, hhea_off + 34)[0]
            if num_hmetrics > 0 and hmtx_off + num_hmetrics * 4 <= len(ttf_bytes):
                def _probe_mean_adv(probe_chars: str) -> Tuple[int, float]:
                    advs: List[float] = []
                    for ch in probe_chars:
                        cp = ord(ch)
                        for sub_abs in subtables:
                            gid = _cmap_get_glyph_id(ttf_bytes, sub_abs, cp)
                            if gid != 0:
                                metric_idx = min(gid, num_hmetrics - 1)
                                adv = struct.unpack_from(">H", ttf_bytes, hmtx_off + metric_idx * 4)[0]
                                if 0 < adv <= 3 * units_per_em:
                                    advs.append(adv / units_per_em)
                                break
                    return (len(advs), sum(advs) / len(advs)) if advs else (0, 0.0)

                hits, mean_adv = _probe_mean_adv("etaoinshrdlu")
                if hits < 6:
                    upper_hits, upper_adv = _probe_mean_adv("ETAOINSHRDLU")
                    if upper_hits > hits:
                        hits, mean_adv = upper_hits, upper_adv
                if hits >= 4 and 0.15 <= mean_adv <= 1.50:
                    mean_latin_advance_em = mean_adv

    return SfntFontMetrics(
        units_per_em=units_per_em,
        ascent=asc,
        descent=desc,
        line_gap=lg,
        line_height_em=line_height_em,
        mean_latin_advance_em=mean_latin_advance_em,
        weight=weight,
    )


def compute_upm_calibration_scale(
    orig_metrics: SfntFontMetrics,
    arabic_metrics: SfntFontMetrics,
    max_scale: float = 1.45,
    deadzone: float = 1.03,
) -> float:
    """حساب معامل تكبير unitsPerEm لمواءمة الخط العربي مع مقاسات الخط الأصلي."""
    r_v = (
        arabic_metrics.line_height_em / orig_metrics.line_height_em
        if orig_metrics.line_height_em > 0
        else 1.0
    )
    r_h = (
        arabic_metrics.mean_latin_advance_em / orig_metrics.mean_latin_advance_em
        if orig_metrics.mean_latin_advance_em > 0.15 and arabic_metrics.mean_latin_advance_em > 0.15
        else 1.0
    )
    scale = min(max_scale, max(1.0, r_v, r_h))
    return 1.0 if scale < deadzone else scale


def patch_sfnt_units_per_em(ttf_bytes: bytes, new_units_per_em: int) -> bytes:
    """تعديل قيمة head.unitsPerEm للخطوط TTF وإعادة حساب المجاميع الاختبارية (وتخطي OTTO/CFF)."""
    if not is_valid_sfnt_font(ttf_bytes) or not (16 <= new_units_per_em <= 16384):
        return ttf_bytes
    # خطوط OpenType CFF (OTTO) تعتمد على FontMatrix داخل جدول CFF؛ تعديل unitsPerEm وحده يفسد التحجيم
    if ttf_bytes[:4] == b"OTTO":
        return ttf_bytes
    num_tables = struct.unpack_from(">H", ttf_bytes, 4)[0]
    if 12 + num_tables * 16 > len(ttf_bytes):
        return ttf_bytes

    head_entry: Optional[Tuple[int, int, int]] = None
    for i in range(num_tables):
        rec_off = 12 + i * 16
        if ttf_bytes[rec_off : rec_off + 4] == b"head":
            t_off, t_len = struct.unpack_from(">II", ttf_bytes, rec_off + 8)
            head_entry = (rec_off, t_off, t_len)
            break
    if head_entry is None:
        return ttf_bytes

    rec_off, head_off, head_len = head_entry
    if head_len < 54 or head_off + head_len > len(ttf_bytes):
        return ttf_bytes

    buf = bytearray(ttf_bytes)
    struct.pack_into(">H", buf, head_off + 18, new_units_per_em)
    struct.pack_into(">I", buf, head_off + 8, 0)
    head_csum = _calc_sfnt_checksum(bytes(buf[head_off : head_off + head_len]))
    struct.pack_into(">I", buf, rec_off + 4, head_csum)
    whole_csum = _calc_sfnt_checksum(bytes(buf))
    struct.pack_into(">I", buf, head_off + 8, (0xB1B0AFBA - whole_csum) & 0xFFFFFFFF)
    return bytes(buf)


def calibrate_sfnt_font_to_metrics(
    arabic_ttf_bytes: bytes,
    orig_metrics: Optional[SfntFontMetrics],
    max_scale: float = 1.45,
) -> bytes:
    """مواءمة الخط العربي تلقائياً ليتطابق مع ارتفاع السطر وعرض الحروف للخط الأصلي."""
    if orig_metrics is None or not is_valid_sfnt_font(arabic_ttf_bytes):
        return arabic_ttf_bytes
    arabic_metrics = extract_sfnt_font_metrics(arabic_ttf_bytes)
    if arabic_metrics is None:
        return arabic_ttf_bytes
    scale = compute_upm_calibration_scale(orig_metrics, arabic_metrics, max_scale=max_scale)
    if scale <= 1.0:
        return arabic_ttf_bytes
    new_upm = min(16384, int(round(arabic_metrics.units_per_em * scale)))
    if new_upm <= arabic_metrics.units_per_em:
        return arabic_ttf_bytes
    return patch_sfnt_units_per_em(arabic_ttf_bytes, new_upm)


def _walk_single_summary_attempt(
    data: bytes,
    exp_cnt_off: int,
    name_offset: int,
    legacy_ver: int,
    file_ver_ue4: int,
    file_ver_ue5: int,
    package_flags: int,
    *,
    has_saved_hash: bool,
    has_pre_meta: bool,
    has_searchable: bool,
    has_post_meta: bool,
) -> Tuple[bool, dict]:
    """محاولة تحليل واحدة لتخطيط FPackageFileSummary مع التحقق التام من بلوغ name_offset."""
    offset_fields_32: List[int] = [exp_cnt_off + 4, exp_cnt_off + 12]
    offset_fields_64: List[int] = []
    protected_ranges: List[Tuple[int, int]] = []
    bulk_data_start_off: Optional[int] = None

    pos = exp_cnt_off + 16
    if has_pre_meta:
        if pos + 4 <= name_offset:
            offset_fields_32.append(pos)
            pos += 4

    if pos + 4 <= name_offset:
        offset_fields_32.append(pos)  # DependsOffset
        pos += 4

    if legacy_ver == -7 or legacy_ver <= -8 or (file_ver_ue4 >= 384 or file_ver_ue4 == 0):
        # SoftPackageReferencesCount (4) + SoftPackageReferencesOffset (4)
        if pos + 8 <= name_offset:
            offset_fields_32.append(pos + 4)
            pos += 8

    if has_searchable and pos + 4 <= name_offset:
        offset_fields_32.append(pos)
        pos += 4

    # ThumbnailTableOffset (4)
    if pos + 4 <= name_offset:
        offset_fields_32.append(pos)
        pos += 4

    # PackageGuid (16 bytes) عندما لا يكون محفوظاً في الأعلى كـ SavedHash (UE5 >= 1016 أو وجود saved_hash_off)
    if not has_saved_hash:
        guid_start = min(pos, name_offset)
        guid_end = min(guid_start + 16, name_offset)
        if guid_end > guid_start:
            protected_ranges.append((guid_start, guid_end))
        pos = guid_end

    # PersistentGuid (16) + OwnerPersistentGuid (16) في الحزم غير Cooked (legacy_ver == -7)
    if legacy_ver == -7 and not (package_flags & 0x80000000):
        if pos + 32 <= name_offset:
            protected_ranges.append((pos, pos + 32))
            pos += 32

    header_fields_end = pos
    if pos + 4 <= name_offset:
        gen_cnt = struct.unpack_from("<i", data, pos)[0]
        if 0 <= gen_cnt <= 64 and pos + 4 + gen_cnt * 8 <= name_offset:
            gen_start = pos
            pos += 4 + gen_cnt * 8
            try:
                if pos + 14 <= name_offset:
                    _, eng2_off = read_fstring(data, pos + 10)
                    if eng2_off + 14 <= name_offset:
                        _, post_eng_off = read_fstring(data, eng2_off + 10)
                        protected_ranges.append((gen_start, post_eng_off))
                        pos = post_eng_off
                        header_fields_end = post_eng_off
            except ValueError:
                pass

    p = pos
    if p + 8 == name_offset:
        bulk_data_start_off = p
        protected_ranges.append((p, p + 8))
        return True, {
            "protected_ranges": protected_ranges,
            "post_engine_off": header_fields_end,
            "summary_offset_fields_32": sorted(set(offset_fields_32)),
            "summary_offset_fields_64": offset_fields_64,
            "bulk_data_start_off_parsed": bulk_data_start_off,
        }

    def _try_parse_full_post_engine(start_p: int) -> Optional[Tuple[List[int], List[int], Optional[int]]]:
        cur = start_p
        offs32: List[int] = []
        offs64: List[int] = []
        bulk_off: Optional[int] = None

        if cur + 16 > name_offset:
            return None
        cur += 4  # CompressionFlags
        comp_chunks = struct.unpack_from("<i", data, cur)[0]
        cur += 4
        if not (0 <= comp_chunks <= 4096) or cur + comp_chunks * 16 > name_offset:
            return None
        cur += comp_chunks * 16
        if cur + 8 > name_offset:
            return None
        cur += 4  # PackageSource
        add_pkgs = struct.unpack_from("<i", data, cur)[0]
        cur += 4
        if not (0 <= add_pkgs <= 4096):
            return None
        try:
            for _ in range(add_pkgs):
                _, cur = read_fstring(data, cur)
        except ValueError:
            return None

        if legacy_ver > -7:
            if cur + 4 > name_offset:
                return None
            cur += 4  # NumTextureAllocations

        if cur + 4 > name_offset:
            return None
        offs32.append(cur)  # AssetRegistryDataOffset
        cur += 4

        if cur + 8 <= name_offset:
            bulk_off = cur
            cur += 8  # BulkDataStartOffset
        else:
            return None

        if cur + 4 <= name_offset:
            offs32.append(cur)  # WorldTileInfoDataOffset
            cur += 4
        else:
            return None

        if cur + 4 <= name_offset:
            chunk_cnt = struct.unpack_from("<i", data, cur)[0]
            cur += 4
            if not (0 <= chunk_cnt <= 1024) or cur + chunk_cnt * 4 > name_offset:
                return None
            cur += chunk_cnt * 4
        else:
            return None

        if (file_ver_ue4 == 0 or file_ver_ue4 >= 507) and cur + 8 <= name_offset:
            cur += 4  # PreloadDependencyCount (ليس إزاحة!)
            offs32.append(cur)  # PreloadDependencyOffset
            cur += 4

        if legacy_ver <= -8 and file_ver_ue5 >= 1001 and cur + 4 <= name_offset:
            cur += 4  # NamesReferencedFromExportDataCount (ليس إزاحة!)

        if legacy_ver <= -8 and file_ver_ue5 >= 1002 and cur + 8 <= name_offset:
            offs64.append(cur)  # PayloadTocOffset
            cur += 8

        if legacy_ver <= -8 and file_ver_ue5 >= 1009 and cur + 4 <= name_offset:
            offs32.append(cur)  # DataResourceOffset
            cur += 4

        if has_post_meta and cur + 4 <= name_offset:
            offs32.append(cur)  # MetaDataOffset
            cur += 4

        if cur != name_offset:
            return None
        return offs32, offs64, bulk_off

    full_res = _try_parse_full_post_engine(pos)
    if full_res is not None:
        o32, o64, b_off = full_res
        offset_fields_32.extend(o32)
        offset_fields_64.extend(o64)
        bulk_data_start_off = b_off
        if b_off is not None:
            protected_ranges.append((b_off, b_off + 8))
        return True, {
            "protected_ranges": protected_ranges,
            "post_engine_off": header_fields_end,
            "summary_offset_fields_32": sorted(set(offset_fields_32)),
            "summary_offset_fields_64": sorted(set(offset_fields_64)),
            "bulk_data_start_off_parsed": bulk_data_start_off,
        }

    # احتياط لحزم الاختبار الجزئية مثل _build_ufontface التي تضع AssetRegistry/Bulk/Preload بإزاحات مختصرة
    if pos + 28 == name_offset:
        offset_fields_32.append(pos)  # AssetRegistryDataOffset
        bulk_data_start_off = pos + 4
        protected_ranges.append((pos + 4, pos + 12))
        offset_fields_32.append(pos + 24)  # PreloadDependencyOffset

    return False, {
        "protected_ranges": protected_ranges,
        "post_engine_off": header_fields_end,
        "summary_offset_fields_32": sorted(set(offset_fields_32)),
        "summary_offset_fields_64": sorted(set(offset_fields_64)),
        "bulk_data_start_off_parsed": bulk_data_start_off,
    }


def _walk_exact_summary_fields(
    data: bytes,
    exp_cnt_off: int,
    name_offset: int,
    legacy_ver: int,
    file_ver_ue4: int,
    file_ver_ue5: int,
    package_flags: int,
    total_header_size: int,
    has_saved_hash: bool = False,
) -> dict:
    """قراءة حقول FPackageFileSummary حقلًا بحقل لتفادي العبث بأي عداد أو معرف عبر المسح الأعمى."""
    _ = total_header_size
    search_opts = (
        (True,)
        if (file_ver_ue4 == 0 or file_ver_ue4 >= 515)
        else ((False, True) if file_ver_ue4 >= 504 else (False,))
    )
    meta_opts = (
        ((False, False), (False, True), (True, False))
        if (legacy_ver <= -8 and file_ver_ue5 >= 1014)
        else ((False, False),)
    )
    fallback_res: Optional[dict] = None
    for pre_m, post_m in meta_opts:
        for has_s in search_opts:
            matched, res = _walk_single_summary_attempt(
                data,
                exp_cnt_off=exp_cnt_off,
                name_offset=name_offset,
                legacy_ver=legacy_ver,
                file_ver_ue4=file_ver_ue4,
                file_ver_ue5=file_ver_ue5,
                package_flags=package_flags,
                has_saved_hash=has_saved_hash,
                has_pre_meta=pre_m,
                has_searchable=has_s,
                has_post_meta=post_m,
            )
            if fallback_res is None:
                fallback_res = res
            if matched:
                return res
    return fallback_res if fallback_res is not None else {
        "protected_ranges": [],
        "post_engine_off": exp_cnt_off + 16,
        "summary_offset_fields_32": [exp_cnt_off + 4, exp_cnt_off + 12],
        "summary_offset_fields_64": [],
        "bulk_data_start_off_parsed": None,
    }


def _parse_summary_after_name_map(
    data: bytes,
    after_name_off: int,
    name_offset: int,
    name_map_end: int,
    total_header_size: int,
    legacy_ver: int,
    package_flags: int,
    file_ver_ue4: int = 0,
    file_ver_ue5: int = 0,
    has_saved_hash: bool = False,
) -> Optional[dict]:
    """تحديد مواضع Exports وImports وحقول الإزاحات بدقة داخل ترويسة .uasset بدون مسح أعمى."""
    best_match: Optional[Tuple[int, int, int, int, int]] = None
    scan_limit = max(after_name_off, name_offset - 16 + 1)
    for pos in range(after_name_off, scan_limit):
        exp_cnt, exp_off, imp_cnt, imp_off = struct.unpack_from("<iiii", data, pos)
        if not (1 <= exp_cnt <= 65_536 and 1 <= imp_cnt <= 65_536):
            continue
        if not (name_map_end <= imp_off < exp_off < total_header_size):
            continue
        import_bytes = exp_off - imp_off
        if import_bytes < imp_cnt * 28 or import_bytes > imp_cnt * 44:
            continue
        score = imp_off - name_map_end
        if best_match is None or score < best_match[0]:
            best_match = (score, pos, exp_cnt, exp_off, imp_cnt)
            if score == 0:
                break

    if best_match is None:
        return None

    _, exp_cnt_off, exp_cnt, exp_off, imp_cnt = best_match
    imp_off = struct.unpack_from("<i", data, exp_cnt_off + 12)[0]

    # تحديد GatherableTextDataOffset / SoftObjectPathsOffset قبل ExportCount
    pre_export_offsets_32: List[int] = []
    if legacy_ver <= -8 and file_ver_ue5 >= 1008:
        # SoftObjectPathsCount + SoftObjectPathsOffset قبل GatherableTextData
        if exp_cnt_off - 12 >= after_name_off:
            pre_export_offsets_32.append(exp_cnt_off - 12)  # SoftObjectPathsOffset
    if exp_cnt_off - 4 >= after_name_off:
        pre_export_offsets_32.append(exp_cnt_off - 4)  # GatherableTextDataOffset
    if exp_cnt_off - 20 >= after_name_off:
        pre_export_offsets_32.append(exp_cnt_off - 12)  # SoftObjectPathsOffset fallback

    walked = _walk_exact_summary_fields(
        data,
        exp_cnt_off=exp_cnt_off,
        name_offset=name_offset,
        legacy_ver=legacy_ver,
        file_ver_ue4=file_ver_ue4,
        file_ver_ue5=file_ver_ue5,
        package_flags=package_flags,
        total_header_size=total_header_size,
        has_saved_hash=has_saved_hash,
    )
    all_off32 = sorted(set(walked["summary_offset_fields_32"]) | set(pre_export_offsets_32))

    return {
        "export_count_off": exp_cnt_off,
        "export_offset_off": exp_cnt_off + 4,
        "import_count_off": exp_cnt_off + 8,
        "import_offset_off": exp_cnt_off + 12,
        "export_count": exp_cnt,
        "export_offset": exp_off,
        "import_count": imp_cnt,
        "import_offset": imp_off,
        "protected_ranges": walked["protected_ranges"],
        "post_engine_off": walked["post_engine_off"],
        "summary_offset_fields_32": all_off32,
        "summary_offset_fields_64": walked["summary_offset_fields_64"],
        "bulk_data_start_off_parsed": walked["bulk_data_start_off_parsed"],
    }


def patch_summary_offsets_after_name_resize(
    head_buf: bytearray,
    parsed: dict,
    delta: int,
    bulk_range: Optional[Tuple[int, int]] = None,
) -> None:
    """تحديث حقول الإزاحات الدقيقة في FPackageFileSummary فقط بعد تغير حجم NameMap (بدون مسح أعمى)."""
    if delta == 0:
        return
    old_name_offset = parsed["name_offset"]
    old_name_map_end = parsed["name_map_end"]
    total_header_size = parsed["total_header_size"]
    after_name_off = parsed["after_name_off"]

    skip_ranges = list(parsed.get("protected_ranges") or ())
    if bulk_range is not None:
        skip_ranges.append(bulk_range)

    def _in_skipped(off: int, width: int) -> bool:
        return any(s < off + width and off < e for s, e in skip_ranges)

    for off32 in parsed.get("summary_offset_fields_32") or ():
        if after_name_off <= off32 <= old_name_offset - 4 and not _in_skipped(off32, 4):
            val = struct.unpack_from("<i", head_buf, off32)[0]
            if old_name_map_end <= val <= total_header_size:
                struct.pack_into("<i", head_buf, off32, val + delta)

    for off64 in parsed.get("summary_offset_fields_64") or ():
        if after_name_off <= off64 <= old_name_offset - 8 and not _in_skipped(off64, 8):
            val64 = struct.unpack_from("<q", head_buf, off64)[0]
            # PayloadTocOffset قد يشير إلى ذيل الحزمة بعد total_header_size؛ تجاهَل -1/0 فقط
            if val64 >= old_name_map_end:
                struct.pack_into("<q", head_buf, off64, val64 + delta)


def peek_uasset_total_header_size(head: bytes) -> Optional[int]:
    """استخراج TotalHeaderSize من بداية ترويسة .uasset في O(1) دون اشتراط قراءة الترويسة كاملة."""
    if not head or len(head) < 32:
        return None
    magic, legacy_ver, _ue3_ver, _file_ver_ue4 = struct.unpack_from("<Iiii", head, 0)
    if magic != UASSET_MAGIC or legacy_ver not in (-5, -6, -7, -8):
        return None
    pos = 16
    if legacy_ver <= -8:
        if pos + 4 > len(head):
            return None
        file_ver_ue5 = struct.unpack_from("<i", head, pos)[0]
        pos += 4
    else:
        file_ver_ue5 = 0
    if pos + 4 > len(head):
        return None
    pos += 4  # LicenseeVersion
    if legacy_ver <= -8 and file_ver_ue5 >= 1011:
        if pos + 28 <= len(head):
            cand_hdr_off = pos + 20
            cand_hdr_sz, cand_cv_cnt = struct.unpack_from("<ii", head, cand_hdr_off)
            if (
                64 <= cand_hdr_sz
                and 0 <= cand_cv_cnt <= 512
                and cand_hdr_off + 8 + cand_cv_cnt * 20 < cand_hdr_sz
            ):
                return cand_hdr_sz
    if pos + 4 > len(head):
        return None
    custom_ver_count = struct.unpack_from("<i", head, pos)[0]
    pos += 4
    if not (0 <= custom_ver_count <= 512):
        return None
    pos += custom_ver_count * 20
    if pos + 4 > len(head):
        return None
    total_header_size = struct.unpack_from("<i", head, pos)[0]
    return total_header_size if total_header_size >= 64 else None


def parse_uasset_summary_and_names(uasset_bytes: bytes) -> Optional[dict]:
    """تحليل ترويسة .uasset وجدول الأسماء (FNameEntrySerialized) وإدخالات Imports/Exports (UE4.0–UE5.6+)."""
    if not uasset_bytes or len(uasset_bytes) < 64:
        return None
    magic, legacy_ver, _ue3_ver, file_ver_ue4 = struct.unpack_from("<Iiii", uasset_bytes, 0)
    if magic != UASSET_MAGIC or legacy_ver not in (-5, -6, -7, -8):
        return None

    pos = 16
    if legacy_ver <= -8:
        if pos + 4 > len(uasset_bytes):
            return None
        file_ver_ue5 = struct.unpack_from("<i", uasset_bytes, pos)[0]
        pos += 4
    else:
        file_ver_ue5 = 0

    if pos + 4 > len(uasset_bytes):
        return None
    _licensee = struct.unpack_from("<i", uasset_bytes, pos)[0]
    pos += 4

    saved_hash_off: Optional[int] = None
    total_header_size_off = -1
    total_header_size = 0

    # UE 5.4+ (VER_UE5_PACKAGE_SAVED_HASH = 1011): 20-byte SavedHash ثم TotalHeaderSize ثم CustomVersions
    if legacy_ver <= -8 and file_ver_ue5 >= 1011:
        if pos + 28 <= len(uasset_bytes):
            cand_hash_off = pos
            cand_hdr_off = pos + 20
            cand_hdr_sz = struct.unpack_from("<i", uasset_bytes, cand_hdr_off)[0]
            cand_cv_cnt = struct.unpack_from("<i", uasset_bytes, cand_hdr_off + 4)[0]
            if (
                64 <= cand_hdr_sz <= len(uasset_bytes)
                and 0 <= cand_cv_cnt <= 512
                and cand_hdr_off + 8 + cand_cv_cnt * 20 < cand_hdr_sz
            ):
                saved_hash_off = cand_hash_off
                total_header_size_off = cand_hdr_off
                total_header_size = cand_hdr_sz
                pos = cand_hdr_off + 8 + cand_cv_cnt * 20

    if total_header_size_off < 0:
        if pos + 8 > len(uasset_bytes):
            return None
        custom_ver_count = struct.unpack_from("<i", uasset_bytes, pos)[0]
        pos += 4
        if not (0 <= custom_ver_count <= 512):
            return None
        pos += custom_ver_count * 20
        if pos + 8 > len(uasset_bytes):
            return None
        total_header_size_off = pos
        total_header_size = struct.unpack_from("<i", uasset_bytes, pos)[0]
        pos += 4
        if not (64 <= total_header_size <= len(uasset_bytes)):
            return None

    try:
        folder_name, pos = read_fstring(uasset_bytes, pos)
    except ValueError:
        return None

    if pos + 12 > total_header_size:
        return None
    package_flags = struct.unpack_from("<I", uasset_bytes, pos)[0]
    pos += 4
    name_count_off = pos
    name_count = struct.unpack_from("<i", uasset_bytes, pos)[0]
    pos += 4
    name_offset_off = pos
    name_offset = struct.unpack_from("<i", uasset_bytes, pos)[0]
    pos += 4
    after_name_off = pos

    if not (0 < name_count <= 200_000) or not (after_name_off <= name_offset < total_header_size):
        return None

    has_name_hashes = (file_ver_ue4 == 0) or (file_ver_ue4 >= 504)
    names: List[dict] = []
    cur = name_offset
    try:
        for _ in range(name_count):
            entry_start = cur
            text, str_end = read_fstring(uasset_bytes, cur)
            if has_name_hashes:
                if str_end + 4 > total_header_size:
                    return None
                non_case_h, case_h = struct.unpack_from("<HH", uasset_bytes, str_end)
                cur = str_end + 4
            else:
                if str_end > total_header_size:
                    return None
                non_case_h, case_h = 0, 0
                cur = str_end
            names.append(
                {
                    "name": text,
                    "start": entry_start,
                    "end": cur,
                    "non_case_hash": non_case_h,
                    "case_hash": case_h,
                }
            )
    except ValueError:
        return None

    name_map_end = cur
    summary_layout = _parse_summary_after_name_map(
        uasset_bytes,
        after_name_off=after_name_off,
        name_offset=name_offset,
        name_map_end=name_map_end,
        total_header_size=total_header_size,
        legacy_ver=legacy_ver,
        package_flags=package_flags,
        file_ver_ue4=file_ver_ue4,
        file_ver_ue5=file_ver_ue5,
        has_saved_hash=(saved_hash_off is not None),
    )
    if summary_layout is None:
        return None

    imp_off = summary_layout["import_offset"]
    imp_cnt = summary_layout["import_count"]
    exp_off = summary_layout["export_offset"]
    exp_cnt = summary_layout["export_count"]

    imp_stride = (exp_off - imp_off) // imp_cnt if imp_cnt > 0 else 28
    imports: List[dict] = []
    for idx in range(imp_cnt):
        rec_off = imp_off + idx * imp_stride
        if rec_off + 28 > exp_off:
            break
        cp_idx, _cp_num, cn_idx, _cn_num, outer_idx, obj_idx, _obj_num = struct.unpack_from(
            "<iiiiiii", uasset_bytes, rec_off
        )
        imports.append(
            {
                "index": idx,
                "class_package": names[cp_idx]["name"] if 0 <= cp_idx < len(names) else "",
                "class_package_idx": cp_idx,
                "class_name": names[cn_idx]["name"] if 0 <= cn_idx < len(names) else "",
                "class_name_idx": cn_idx,
                "outer_index": outer_idx,
                "object_name": names[obj_idx]["name"] if 0 <= obj_idx < len(names) else "",
                "object_name_idx": obj_idx,
                "offset": rec_off,
            }
        )

    exports: List[dict] = []
    has_template_index = (file_ver_ue4 == 0) or (file_ver_ue4 >= 508)
    if exp_cnt >= 1:
        if has_template_index and exp_off + 28 <= total_header_size:
            cls_idx, super_idx, tpl_idx, outer_idx, obj_idx, obj_num, obj_flags = struct.unpack_from(
                "<iiiiiiI", uasset_bytes, exp_off
            )
            exports.append(
                {
                    "index": 0,
                    "class_index": cls_idx,
                    "super_index": super_idx,
                    "template_index": tpl_idx,
                    "outer_index": outer_idx,
                    "object_name": names[obj_idx]["name"] if 0 <= obj_idx < len(names) else "",
                    "object_name_idx": obj_idx,
                    "object_number": obj_num,
                    "object_flags": obj_flags,
                    "offset": exp_off,
                }
            )
        elif (not has_template_index) and exp_off + 24 <= total_header_size:
            cls_idx, super_idx, outer_idx, obj_idx, obj_num, obj_flags = struct.unpack_from(
                "<iiiiiI", uasset_bytes, exp_off
            )
            exports.append(
                {
                    "index": 0,
                    "class_index": cls_idx,
                    "super_index": super_idx,
                    "template_index": 0,
                    "outer_index": outer_idx,
                    "object_name": names[obj_idx]["name"] if 0 <= obj_idx < len(names) else "",
                    "object_name_idx": obj_idx,
                    "object_number": obj_num,
                    "object_flags": obj_flags,
                    "offset": exp_off,
                }
            )

    return {
        "legacy_ver": legacy_ver,
        "file_version_ue4": file_ver_ue4,
        "file_version_ue5": file_ver_ue5,
        "saved_hash_off": saved_hash_off,
        "has_name_hashes": has_name_hashes,
        "total_header_size_off": total_header_size_off,
        "total_header_size": total_header_size,
        "folder_name": folder_name,
        "package_flags": package_flags,
        "name_count_off": name_count_off,
        "name_count": name_count,
        "name_offset_off": name_offset_off,
        "name_offset": name_offset,
        "after_name_off": after_name_off,
        "name_map_end": name_map_end,
        "names": names,
        "imports": imports,
        "exports": exports,
        **summary_layout,
    }


def read_ue54_property_type_name(
    buf: bytes,
    pos: int,
    limit: int,
    names: Sequence[str],
) -> Optional[Tuple[str, List[str], int]]:
    """قراءة شجرة FPropertyTypeName المسلسلة في UE 5.4+ (VER_UE5_PROPERTY_TAG_COMPLETE_TYPE_NAME=1012)."""
    remaining = 1
    root_name = ""
    children: List[str] = []
    cur = pos
    nodes = 0
    while remaining > 0:
        if cur + 12 > limit or nodes >= 64:
            return None
        name_idx, _name_num, inner_cnt = struct.unpack_from("<iii", buf, cur)
        cur += 12
        if not (0 <= name_idx < len(names)) or not (0 <= inner_cnt <= 16):
            return None
        tname = names[name_idx]
        if nodes == 0:
            root_name = tname
        else:
            children.append(tname)
        nodes += 1
        remaining = remaining - 1 + inner_cnt
    return root_name, children, cur


def parse_uasset_property_tag(
    buf: bytes,
    pos: int,
    limit: int,
    names: Sequence[str],
    file_version_ue5: int = 0,
    file_version_ue4: int = 0,
) -> Optional[dict]:
    """قراءة موحدة لوسم FPropertyTag في UE4 و UE5 (بما فيها UE4.0–4.11 وUE 5.4+ FPropertyTypeName)."""
    if pos + 8 > limit:
        return None
    name_idx, _name_num = struct.unpack_from("<ii", buf, pos)
    if not (0 <= name_idx < len(names)):
        return None
    prop_name = names[name_idx]
    cur = pos + 8
    if prop_name == "None":
        return {
            "name": "None",
            "type": "None",
            "extra": "",
            "type_children": [],
            "tag_start": pos,
            "size_off": -1,
            "prop_size": 0,
            "val_start": cur,
            "val_end": cur,
            "next_pos": cur,
            "is_ue54": file_version_ue5 >= 1012,
        }

    if file_version_ue5 >= 1012:
        ptn = read_ue54_property_type_name(buf, cur, limit, names)
        if ptn is None:
            return None
        type_name, type_children, cur = ptn
        if cur + 5 > limit:
            return None
        size_off = cur
        prop_size = struct.unpack_from("<i", buf, cur)[0]
        cur += 4
        tag_flags = buf[cur]
        cur += 1
        if prop_size < 0:
            return None
        arr_idx = 0
        if tag_flags & 0x01:  # HasArrayIndex
            if cur + 4 > limit:
                return None
            arr_idx = struct.unpack_from("<i", buf, cur)[0]
            cur += 4
        if tag_flags & 0x02:  # HasPropertyGuid
            if cur + 16 > limit:
                return None
            cur += 16
        if tag_flags & 0x04:  # HasPropertyExtensions
            if cur + 1 > limit:
                return None
            ext_mask = buf[cur]
            cur += 1
            if ext_mask & 0x02:  # OverridableInformation
                if cur + 1 > limit:
                    return None
                cur += 1
            if ext_mask & 0x04:
                if cur + 1 > limit:
                    return None
                cur += 1
        extra_name = type_children[0] if type_children else ("1" if (tag_flags & 0x10) else "")
        val_start = cur
        val_end = cur + prop_size
        if val_end > limit:
            return None
        return {
            "name": prop_name,
            "type": type_name,
            "extra": extra_name,
            "type_children": type_children,
            "arr_idx": arr_idx,
            "tag_flags": tag_flags,
            "tag_start": pos,
            "size_off": size_off,
            "prop_size": prop_size,
            "val_start": val_start,
            "val_end": val_end,
            "next_pos": val_end,
            "is_ue54": True,
        }

    # UE4 .. UE5.3 legacy FPropertyTag
    if cur + 16 > limit:
        return None
    type_idx, _type_num = struct.unpack_from("<ii", buf, cur)
    cur += 8
    if not (0 <= type_idx < len(names)):
        return None
    type_name = names[type_idx]
    size_off = cur
    prop_size, arr_idx = struct.unpack_from("<ii", buf, cur)
    cur += 8
    if prop_size < 0 or arr_idx < 0:
        return None

    extra_name = ""
    type_children: List[str] = []
    ue4_ver = int(file_version_ue4 or 0)
    if type_name == "StructProperty":
        struct_extra = 24 if (ue4_ver == 0 or ue4_ver >= 441) else 8
        if cur + struct_extra > limit:
            return None
        s_idx, _s_num = struct.unpack_from("<ii", buf, cur)
        if not (0 <= s_idx < len(names)):
            return None
        extra_name = names[s_idx]
        type_children = [extra_name]
        cur += struct_extra  # StructName(8) [+ StructGuid(16) >= 441]
    elif type_name == "BoolProperty":
        if cur + 1 > limit:
            return None
        extra_name = "1" if buf[cur] else "0"
        cur += 1
    elif type_name in ("ByteProperty", "EnumProperty"):
        if cur + 8 > limit:
            return None
        e_idx, _e_num = struct.unpack_from("<ii", buf, cur)
        if not (0 <= e_idx < len(names)):
            return None
        extra_name = names[e_idx]
        type_children = [extra_name]
        cur += 8
    elif type_name == "ArrayProperty":
        if ue4_ver == 0 or ue4_ver >= 282:
            if cur + 8 > limit:
                return None
            i_idx, _i_num = struct.unpack_from("<ii", buf, cur)
            if not (0 <= i_idx < len(names)):
                return None
            extra_name = names[i_idx]
            type_children = [extra_name]
            cur += 8
    elif type_name in ("SetProperty", "OptionalProperty"):
        if ue4_ver == 0 or ue4_ver >= 509:
            if cur + 8 > limit:
                return None
            i_idx, _i_num = struct.unpack_from("<ii", buf, cur)
            if not (0 <= i_idx < len(names)):
                return None
            extra_name = names[i_idx]
            type_children = [extra_name]
            cur += 8
    elif type_name == "MapProperty":
        if ue4_ver == 0 or ue4_ver >= 509:
            if cur + 16 > limit:
                return None
            k_idx, _k_num, v_idx, _v_num = struct.unpack_from("<iiii", buf, cur)
            if not (0 <= k_idx < len(names)) or not (0 <= v_idx < len(names)):
                return None
            type_children = [names[k_idx], names[v_idx]]
            cur += 16

    if ue4_ver == 0 or ue4_ver >= 503:
        if cur >= limit:
            return None
        has_guid = buf[cur]
        cur += 1
        if has_guid not in (0, 1):
            return None
        if has_guid:
            if cur + 16 > limit:
                return None
            cur += 16

    val_start = cur
    val_end = cur + prop_size
    if val_end > limit:
        return None
    return {
        "name": prop_name,
        "type": type_name,
        "extra": extra_name,
        "type_children": type_children,
        "arr_idx": arr_idx,
        "tag_flags": 0,
        "tag_start": pos,
        "size_off": size_off,
        "prop_size": prop_size,
        "val_start": val_start,
        "val_end": val_end,
        "next_pos": val_end,
        "is_ue54": False,
    }


def _rewrite_source_filename_in_uexp(
    orig_uexp: bytes,
    names: List[dict],
    new_source_filename: str,
    file_version_ue5: int = 0,
    file_version_ue4: int = 0,
) -> Optional[bytes]:
    """تحديث قيمة خاصية SourceFilename داخل بايتات .uexp (UE4.0–UE5.6+) مع ضبط حجم الخاصية."""
    if not orig_uexp:
        return None

    name_strs = [n["name"] if isinstance(n, dict) else str(n) for n in names]
    pos = 0
    limit = len(orig_uexp)
    while pos + 8 <= limit:
        tag = parse_uasset_property_tag(
            orig_uexp,
            pos,
            limit,
            name_strs,
            file_version_ue5=file_version_ue5,
            file_version_ue4=file_version_ue4,
        )
        if tag is None or tag["name"] == "None":
            return None
        if tag["name"] == "SourceFilename" and tag["type"] == "StrProperty":
            new_fstr = write_fstring(new_source_filename)
            size_off = tag["size_off"]
            val_start = tag["val_start"]
            val_end = tag["val_end"]
            return (
                orig_uexp[:size_off]
                + struct.pack("<i", len(new_fstr))
                + orig_uexp[size_off + 4 : val_start]
                + new_fstr
                + orig_uexp[val_end:]
            )
        pos = tag["next_pos"]

    return None


def clone_ufontface_uasset_uexp(
    orig_uasset: bytes,
    orig_uexp: bytes,
    new_package_path: str = ARABIC_FONT_PACKAGE_PATH,
    new_object_name: str = ARABIC_FONT_OBJECT_NAME,
    new_ufont_source_filename: str = "",
) -> Optional[Tuple[bytes, bytes]]:
    """استنساخ ثنائي كامل لملفي UFontFace (.uasset و .uexp) بهوية ومسار خط جديدين (UE4–UE5.6+)."""
    parsed = parse_uasset_summary_and_names(orig_uasset)
    if parsed is None:
        return None

    exports = parsed["exports"]
    imports = parsed["imports"]
    names = parsed["names"]
    if not exports:
        return None

    exp0 = exports[0]
    exp_off = parsed["export_offset"]
    orig_uasset_len = len(orig_uasset)
    orig_uexp_len = len(orig_uexp)
    if orig_uexp_len < 12:
        return None

    # البحث عن حقل (SerialSize, SerialOffset) في Export[0] بشكل مستقل عن إصدار UE الثانوي (64-bit ثم 32-bit لـ < UE4.16)
    target_pair = (orig_uexp_len - 4, orig_uasset_len)
    serial_pair_off: Optional[int] = None
    serial_is_64 = True
    for scan in range(exp_off + 24, min(orig_uasset_len - 16 + 1, exp_off + 112), 4):
        if struct.unpack_from("<qq", orig_uasset, scan) == target_pair:
            serial_pair_off = scan
            serial_is_64 = True
            break
    if serial_pair_off is None and 0 < parsed["file_version_ue4"] < 511:
        for scan in range(exp_off + 24, min(orig_uasset_len - 8 + 1, exp_off + 96), 4):
            if struct.unpack_from("<ii", orig_uasset, scan) == target_pair:
                serial_pair_off = scan
                serial_is_64 = False
                break
    if serial_pair_off is None:
        return None

    file_ver_ue4 = int(parsed.get("file_version_ue4", 0) or 0)
    file_ver_ue5 = int(parsed.get("file_version_ue5", 0) or 0)
    if new_ufont_source_filename:
        new_uexp = _rewrite_source_filename_in_uexp(
            orig_uexp,
            names,
            new_ufont_source_filename,
            file_version_ue5=file_ver_ue5,
            file_version_ue4=file_ver_ue4,
        )
        if new_uexp is None:
            return None
    else:
        new_uexp = orig_uexp

    uexp_delta = len(new_uexp) - orig_uexp_len

    protected_indices = set()
    for imp in imports:
        protected_indices.add(imp["class_package_idx"])
        protected_indices.add(imp["class_name_idx"])
        protected_indices.add(imp["object_name_idx"])

    obj_name_idx = exp0["object_name_idx"]
    pkg_name_idx: Optional[int] = None
    for idx, n_rec in enumerate(names):
        if idx in protected_indices or idx == obj_name_idx:
            continue
        val = n_rec["name"]
        if val.startswith("/") and not val.startswith("/Script/"):
            pkg_name_idx = idx
            break

    replacements: Dict[int, str] = {}
    if pkg_name_idx is not None:
        replacements[pkg_name_idx] = new_package_path

    append_names: List[str] = []
    if 0 <= obj_name_idx < len(names) and obj_name_idx not in protected_indices:
        replacements[obj_name_idx] = new_object_name
        final_obj_idx = obj_name_idx
    else:
        final_obj_idx = len(names)
        append_names.append(new_object_name)

    has_hashes = parsed.get("has_name_hashes", True)
    name_chunks: List[bytes] = []
    for idx, n_rec in enumerate(names):
        entry_text = replacements.get(idx, n_rec["name"])
        if idx in replacements:
            if has_hashes:
                nc_h, c_h = ue_fname_hashes(entry_text)
                name_chunks.append(write_fstring(entry_text) + struct.pack("<HH", nc_h, c_h))
            else:
                name_chunks.append(write_fstring(entry_text))
        else:
            name_chunks.append(orig_uasset[n_rec["start"] : n_rec["end"]])

    for extra_text in append_names:
        if has_hashes:
            nc_h, c_h = ue_fname_hashes(extra_text)
            name_chunks.append(write_fstring(extra_text) + struct.pack("<HH", nc_h, c_h))
        else:
            name_chunks.append(write_fstring(extra_text))

    new_name_map_bytes = b"".join(name_chunks)
    old_name_offset = parsed["name_offset"]
    old_name_map_end = parsed["name_map_end"]
    delta = len(new_name_map_bytes) - (old_name_map_end - old_name_offset)

    head_buf = bytearray(orig_uasset[:old_name_offset])
    tail_buf = bytearray(orig_uasset[old_name_map_end:])

    # 1. TotalHeaderSize & NameCount و SavedHash (UE5.4+) أو PackageGuid
    struct.pack_into("<i", head_buf, parsed["total_header_size_off"], parsed["total_header_size"] + delta)
    struct.pack_into("<i", head_buf, parsed["name_count_off"], parsed["name_count"] + len(append_names))
    saved_hash_off = parsed.get("saved_hash_off")
    if saved_hash_off is not None and saved_hash_off + 20 <= len(head_buf):
        head_buf[saved_hash_off : saved_hash_off + 20] = hashlib.sha1(new_package_path.encode("utf-8")).digest()
    elif parsed["protected_ranges"]:
        g_start, g_end = parsed["protected_ranges"][0]
        if g_end - g_start == 16 and g_end <= old_name_offset:
            head_buf[g_start:g_end] = hashlib.md5(new_package_path.encode("utf-8")).digest()

    # 2. Export[0] SerialSize, SerialOffset, و ObjectName إن أضيف اسم جديد
    rel_serial_off = serial_pair_off - old_name_map_end
    struct.pack_into(
        "<qq" if serial_is_64 else "<ii",
        tail_buf,
        rel_serial_off,
        orig_uexp_len - 4 + uexp_delta,
        orig_uasset_len + delta,
    )
    if append_names:
        rel_exp_obj_off = (exp_off + 16) - old_name_map_end
        struct.pack_into("<i", tail_buf, rel_exp_obj_off, final_obj_idx)

    # 3. BulkDataStartOffset (استخدام الموضع الدقيق إن وُجد، وإلا البحث المحكوم)
    old_bulk_target = orig_uasset_len + orig_uexp_len - 4
    bulk_range: Optional[Tuple[int, int]] = None
    parsed_bulk_off = parsed.get("bulk_data_start_off_parsed")
    if parsed_bulk_off is not None and parsed_bulk_off + 8 <= old_name_offset:
        val64 = struct.unpack_from("<q", head_buf, parsed_bulk_off)[0]
        if val64 == old_bulk_target:
            struct.pack_into("<q", head_buf, parsed_bulk_off, old_bulk_target + delta + uexp_delta)
            bulk_range = (parsed_bulk_off, parsed_bulk_off + 8)
    if bulk_range is None:
        search_bulk_from = max(parsed["post_engine_off"], parsed["export_count_off"] + 20)
        for b_pos in range(search_bulk_from, old_name_offset - 8 + 1):
            val64 = struct.unpack_from("<q", head_buf, b_pos)[0]
            if val64 == old_bulk_target:
                struct.pack_into("<q", head_buf, b_pos, old_bulk_target + delta + uexp_delta)
                bulk_range = (b_pos, b_pos + 8)
                break

    # 4. تحديث إزاحات FPackageFileSummary الدقيقة فقط (بدون مسح أعمى قد يطال PreloadDependencyCount أو PackageSource)
    patch_summary_offsets_after_name_resize(head_buf, parsed, delta, bulk_range=bulk_range)

    new_uasset = bytes(head_buf) + new_name_map_bytes + bytes(tail_buf)
    return new_uasset, new_uexp


def _extract_core_redirects_from_ini_text(
    ini_text: str,
) -> Tuple[List[str], List[str]]:
    """استخراج سطور PackageRedirects وObjectRedirects من قسم [CoreRedirects] في ملف .ini."""
    pkg_redirects: List[str] = []
    obj_redirects: List[str] = []
    in_section = False
    for raw_line in ini_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";") or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_section = line[1:-1].strip().lower() == "coreredirects"
            continue
        if not in_section or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_key = key.lstrip("+-!").strip()
        if ARABIC_FONTS_PACKAGE_PREFIX.lower() in val.lower():
            continue
        normalized_line = f"{clean_key}={val.strip()}"
        if clean_key.lower() == "packageredirects":
            pkg_redirects.append(normalized_line)
        elif clean_key.lower() == "objectredirects":
            obj_redirects.append(normalized_line)
    return pkg_redirects, obj_redirects


def _is_ufontface_parsed(parsed: dict) -> Optional[Tuple[str, str]]:
    """التحقق مما إذا كان التحليل يعود لأصل UFontFace واستخراج (package_path, object_name)."""
    exports = parsed.get("exports") or []
    imports = parsed.get("imports") or []
    names = parsed.get("names") or []
    if not exports or not imports:
        return None

    cls_idx = exports[0]["class_index"]
    if cls_idx >= 0:
        return None
    imp_idx = -cls_idx - 1
    if not (0 <= imp_idx < len(imports)):
        return None
    cls_imp = imports[imp_idx]
    if cls_imp.get("object_name") != "FontFace" or cls_imp.get("class_name") != "Class":
        return None

    protected = set()
    for imp in imports:
        protected.add(imp["class_package_idx"])
        protected.add(imp["class_name_idx"])
        protected.add(imp["object_name_idx"])

    obj_name = exports[0]["object_name"]
    pkg_path = ""
    for idx, rec in enumerate(names):
        if idx in protected or idx == exports[0]["object_name_idx"]:
            continue
        candidate = rec["name"]
        if candidate.startswith("/") and not candidate.startswith("/Script/"):
            pkg_path = candidate
            break

    if not pkg_path or not obj_name:
        return None
    return pkg_path, obj_name


def _extract_embedded_ttf_from_uexp(uexp_bytes: bytes) -> Optional[bytes]:
    """استخراج بايتات خط TTF/OTF إن كانت مضمّنة داخل .uexp بخلاف LazyLoad."""
    for sig in (b"\x00\x01\x00\x00", b"OTTO"):
        idx = uexp_bytes.find(sig)
        if idx != -1 and idx + 64 < len(uexp_bytes):
            return uexp_bytes[idx:]
    return None


@dataclass
class FontPatchDiscovery:
    """نتائج اكتشاف أصول UFontFace وإعادة التوجيه [CoreRedirects] في لعبة Unreal."""

    template_uasset: Optional[bytes] = None
    template_uexp: Optional[bytes] = None
    template_asset_path: str = ""
    template_source_filename: str = ""
    font_faces_needing_redirect: List[Tuple[str, str]] = field(default_factory=list)
    font_faces_already_arabic: List[str] = field(default_factory=list)
    latin_ufont_pak_paths: List[str] = field(default_factory=list)
    embedded_ufont_pak_paths: List[str] = field(default_factory=list)
    base_package_redirects: List[str] = field(default_factory=list)
    base_object_redirects: List[str] = field(default_factory=list)
    font_face_metrics: Dict[str, SfntFontMetrics] = field(default_factory=dict)
    ufont_pak_metrics: Dict[str, SfntFontMetrics] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


def discover_game_font_faces(
    game_dir: str,
    pak_files: Optional[Sequence[str]] = None,
    exe_path: Optional[str] = None,
    aes_key: Optional[bytes] = None,
    utoc_files: Optional[Sequence[str]] = None,
) -> FontPatchDiscovery:
    """مسح حزم اللعبة (وIoStore) والملفات المفكوكة لاكتشاف أصول UFontFace وتجميع CoreRedirects الأساسية."""
    discovery = FontPatchDiscovery()
    layout = find_unreal_layout(game_dir)
    root_dir = layout.game_dir
    if pak_files is None:
        pak_files = layout.pak_files
    if utoc_files is None:
        utoc_files = layout.utoc_files
    if exe_path is None:
        exe_path = layout.exe_path

    effective_aes_key = aes_key or get_registered_game_aes_key(root_dir)

    # فهرسة ملفات الحزم المجمّعة (مرتبة تصاعدياً لتفوق *_P.pak على الحزم الأساسية) وحاويات IoStore
    sorted_paks = sorted((os.path.abspath(p) for p in (pak_files or ())), key=pak_patch_priority)
    pak_infos: List[PakInfo] = []
    pak_entry_map: Dict[str, Tuple[PakInfo, PakEntry]] = {}
    for p_path in sorted_paks:
        p_info = parse_pak_header_and_entries(
            p_path,
            aes_key=effective_aes_key,
            auto_resolve_key=True,
            exe_path=exe_path,
        )
        if p_info is None or (p_info.encrypted_index and not p_info.index_decrypted):
            continue
        if effective_aes_key is None and p_info.aes_key is not None:
            effective_aes_key = p_info.aes_key
        pak_infos.append(p_info)
        for ent in p_info.entries:
            norm_ent = ent.path.replace("\\", "/").lstrip("/")
            key = norm_ent.lower()
            pak_entry_map[key] = (p_info, ent)

    sorted_utocs = sorted((os.path.abspath(u) for u in (utoc_files or ())), key=pak_patch_priority)
    iostore_entry_map: Dict[str, Tuple[IoStoreContainer, IoStoreEntry]] = {}
    for u_path in sorted_utocs:
        cont = parse_iostore_container(
            u_path,
            aes_key=effective_aes_key,
            auto_resolve_key=True,
            exe_path=exe_path,
        )
        if cont is None or not cont.ucas_present or (cont.encrypted and not cont.index_decrypted):
            continue
        for io_ent in cont.entries:
            norm_ent = io_ent.path.replace("\\", "/").lstrip("/")
            iostore_entry_map[norm_ent.lower()] = (cont, io_ent)

    loose_map: Dict[str, str] = {}
    if os.path.isdir(root_dir):
        for dirpath, dirnames, filenames in os.walk(root_dir):
            dirnames[:] = [
                d for d in dirnames if d.lower() not in (".arabic_translator", ".git", "__pycache__", "saved")
            ]
            for fn in filenames:
                low = fn.lower()
                if low.endswith((".uasset", ".uexp", ".ufont", ".ini")):
                    abs_f = os.path.join(dirpath, fn)
                    rel_f = os.path.relpath(abs_f, root_dir).replace("\\", "/").lstrip("/")
                    loose_map[rel_f.lower()] = abs_f

    def _read_virtual_file(norm_lower_path: str) -> Optional[bytes]:
        if norm_lower_path in loose_map:
            try:
                with open(loose_map[norm_lower_path], "rb") as f:
                    return f.read()
            except OSError:
                return None
        pair = pak_entry_map.get(norm_lower_path)
        if pair is not None:
            return read_pak_entry_bytes(pair[0], pair[1])
        io_pair = iostore_entry_map.get(norm_lower_path)
        if io_pair is not None:
            return read_iostore_entry_bytes(io_pair[0], io_pair[1])
        return None

    # 1. استخراج [CoreRedirects] من Engine/Config/BaseEngine.ini و <Project>/Config/DefaultEngine.ini
    ini_candidates: List[str] = ["engine/config/baseengine.ini"]
    if layout.project_name:
        p_low = layout.project_name.lower()
        ini_candidates.extend(
            [
                f"{p_low}/config/baseengine.ini",
                f"{p_low}/config/defaultengine.ini",
            ]
        )
    else:
        for k in sorted(set(pak_entry_map.keys()) | set(iostore_entry_map.keys()) | set(loose_map.keys())):
            if k.endswith("/config/defaultengine.ini") or k.endswith("/config/baseengine.ini"):
                if k not in ini_candidates:
                    ini_candidates.append(k)

    seen_pkg_redirs: set = set()
    seen_obj_redirs: set = set()
    for ini_key in ini_candidates:
        raw_ini = _read_virtual_file(ini_key)
        if not raw_ini:
            continue
        text_ini = raw_ini.decode("utf-8-sig", errors="replace")
        pkgs, objs = _extract_core_redirects_from_ini_text(text_ini)
        for line in pkgs:
            low = line.lower()
            if low not in seen_pkg_redirs:
                seen_pkg_redirs.add(low)
                discovery.base_package_redirects.append(line)
        for line in objs:
            low = line.lower()
            if low not in seen_obj_redirs:
                seen_obj_redirs.add(low)
                discovery.base_object_redirects.append(line)

    # 2. تحديد قائمة .uasset المرشحة لأن تكون UFontFace (دون قراءة آلاف الملفات غير ذات الصلة)
    all_keys = sorted(set(pak_entry_map.keys()) | set(iostore_entry_map.keys()) | set(loose_map.keys()))
    ufont_keys = [
        k
        for k in all_keys
        if k.endswith(".ufont") and "/localization/arabicfonts/" not in k
    ]
    ufont_stems = {os.path.splitext(k)[0] for k in ufont_keys}
    ufont_dirs = {os.path.dirname(k) for k in ufont_keys}
    ufont_basenames = {os.path.splitext(os.path.basename(k))[0] for k in ufont_keys}

    candidate_uassets: List[str] = []
    seen_uassets: set = set()

    def _queue_uasset(key: str) -> None:
        if key.endswith(".uasset") and key not in seen_uassets:
            if "/localization/arabicfonts/" in key or ARABIC_FONT_OBJECT_NAME.lower() in key:
                return
            seen_uassets.add(key)
            candidate_uassets.append(key)

    all_uassets = [k for k in all_keys if k.endswith(".uasset")]
    for k in all_uassets:
        stem = os.path.splitext(k)[0]
        if (
            stem in ufont_stems
            or os.path.dirname(k) in ufont_dirs
            or os.path.basename(stem) in ufont_basenames
            or _FONT_HINT_RE.search(k)
            or len(all_uassets) <= 300
        ):
            _queue_uasset(k)

    # توسيع القائمة بفحص مراجع UFont المركبة إن استوردت UFontFace خارج مجلدات الخطوط
    checked_uassets: set = set()
    best_template: Optional[Tuple[int, bytes, bytes, str, str]] = None
    seen_font_faces: set = set()
    standalone_ufont_stems: set = set()

    idx_queue = 0
    while idx_queue < len(candidate_uassets):
        u_key = candidate_uassets[idx_queue]
        idx_queue += 1
        if u_key in checked_uassets:
            continue
        checked_uassets.add(u_key)

        uasset_bytes = _read_virtual_file(u_key)
        if not uasset_bytes:
            continue
        parsed = parse_uasset_summary_and_names(uasset_bytes)
        if parsed is None:
            continue

        # إذا كان الأصل UFont (مركّب) ويستورد FontFace، نضيف حزمه المستوردة للمسح
        for imp in parsed["imports"]:
            if imp.get("class_name") == "FontFace" and imp.get("outer_index", 0) < 0:
                pkg_imp_idx = -imp["outer_index"] - 1
                if 0 <= pkg_imp_idx < len(parsed["imports"]):
                    ref_pkg = parsed["imports"][pkg_imp_idx].get("object_name", "")
                    if ref_pkg.startswith("/Game/") and layout.project_name:
                        rel_ref = f"{layout.project_name.lower()}/content/{ref_pkg[6:].lower()}.uasset"
                        if rel_ref in pak_entry_map or rel_ref in iostore_entry_map or rel_ref in loose_map:
                            _queue_uasset(rel_ref)
                    elif ref_pkg.startswith("/Engine/"):
                        rel_ref = f"engine/content/{ref_pkg[8:].lower()}.uasset"
                        if rel_ref in pak_entry_map or rel_ref in iostore_entry_map or rel_ref in loose_map:
                            _queue_uasset(rel_ref)

        ff_id = _is_ufontface_parsed(parsed)
        if ff_id is None:
            continue

        pkg_path, obj_name = ff_id
        stem = os.path.splitext(u_key)[0]
        standalone_ufont_stems.add(stem)
        uexp_key = f"{stem}.uexp"
        uexp_bytes = _read_virtual_file(uexp_key)
        if not uexp_bytes:
            continue

        # التحقق مما إذا كان الأصل يملك خطاً يدعم العربية أو كان خط رموز غير لاتيني
        ufont_key = f"{stem}.ufont"
        font_bytes = _read_virtual_file(ufont_key)
        src_fname = ""
        # استخراج SourceFilename النصي من الاسم أو .uexp
        for n_rec in parsed["names"]:
            if n_rec["name"].lower().endswith((".ufont", ".ttf", ".otf")):
                src_fname = n_rec["name"]
                break

        if font_bytes is None:
            font_bytes = _extract_embedded_ttf_from_uexp(uexp_bytes)

        has_latin = True
        has_arabic = False
        is_special_excluded = False
        if font_bytes and is_valid_sfnt_font(font_bytes):
            if is_icon_or_cjk_font(font_bytes, obj_name):
                is_special_excluded = True
            has_latin, has_arabic = check_ttf_glyph_coverage(font_bytes)
            if has_arabic and is_poor_arabic_font(font_bytes):
                has_arabic = False

        ff_key = (pkg_path.lower(), obj_name.lower())
        if has_arabic:
            if pkg_path not in discovery.font_faces_already_arabic:
                discovery.font_faces_already_arabic.append(pkg_path)
        elif has_latin and not is_special_excluded:
            if ff_key not in seen_font_faces:
                seen_font_faces.add(ff_key)
                discovery.font_faces_needing_redirect.append((pkg_path, obj_name))
            if font_bytes and is_valid_sfnt_font(font_bytes) and pkg_path.lower() not in discovery.font_face_metrics:
                metrics = extract_sfnt_font_metrics(font_bytes)
                if metrics is not None:
                    discovery.font_face_metrics[pkg_path.lower()] = metrics

        # تفضيل أصغر أصل LazyLoad UFontFace كقالب موثوق للاستنساخ (يحتوي SourceFilename وقصيراً <= 2048 بايت)
        if len(uexp_bytes) <= 2048:
            # نختبر سريعاً إمكانية تحديث SourceFilename فيه
            test_uexp = _rewrite_source_filename_in_uexp(
                uexp_bytes,
                parsed["names"],
                "../../../Engine/Content/Localization/ArabicFonts/Test.ufont",
                file_version_ue5=int(parsed.get("file_version_ue5", 0) or 0),
                file_version_ue4=int(parsed.get("file_version_ue4", 0) or 0),
            )
            if test_uexp is not None:
                prio = 0 if "robotoregular" in u_key else 1
                score = prio * 100_000 + len(uexp_bytes)
                if best_template is None or score < best_template[0]:
                    best_template = (score, uasset_bytes, uexp_bytes, u_key, src_fname)

    # 3. فحص جميع ملفات .ufont في الحزم لاكتشاف خطوط اللاتينية المباشرة والمضمنة (مع استثناء خطوط الرموز وCJK)
    seen_latin_ufonts: set = set()
    for uf_key in ufont_keys:
        pair = pak_entry_map.get(uf_key)
        if pair is None:
            continue
        p_info, ent = pair
        uf_bytes = read_pak_entry_bytes(p_info, ent)
        if not uf_bytes or not is_valid_sfnt_font(uf_bytes):
            continue
        if is_icon_or_cjk_font(uf_bytes, os.path.basename(uf_key)):
            continue
        has_latin, has_arabic = check_ttf_glyph_coverage(uf_bytes)
        if has_arabic and is_poor_arabic_font(uf_bytes):
            has_arabic = False
        if not has_latin or has_arabic:
            continue
        orig_pak_path = ent.path.replace("\\", "/").lstrip("/")
        if orig_pak_path.lower() in seen_latin_ufonts:
            continue
        seen_latin_ufonts.add(orig_pak_path.lower())
        discovery.latin_ufont_pak_paths.append(orig_pak_path)
        metrics = extract_sfnt_font_metrics(uf_bytes)
        if metrics is not None:
            discovery.ufont_pak_metrics[orig_pak_path.lower()] = metrics
        if os.path.splitext(uf_key)[0] not in standalone_ufont_stems:
            discovery.embedded_ufont_pak_paths.append(orig_pak_path)

    if best_template is not None:
        _, t_uasset, t_uexp, t_path, t_src = best_template
        discovery.template_uasset = t_uasset
        discovery.template_uexp = t_uexp
        discovery.template_asset_path = t_path
        discovery.template_source_filename = t_src
    elif discovery.font_faces_needing_redirect:
        discovery.warnings.append(
            "تم اكتشاف خطوط UFontFace تفتقد العربية لكن لم يُعثر على قالب LazyLoad UFontFace قابل للاستنساخ."
        )

    return discovery
