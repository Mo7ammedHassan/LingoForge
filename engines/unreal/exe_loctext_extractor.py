# -*- coding: utf-8 -*-
"""مستخرج نصوص C++ LOCTEXT / NSLOCTEXT الساكن من ملفات التشغيل التنفيذية (PE64) لمحرك Unreal Engine."""

from collections import OrderedDict
from dataclasses import dataclass, field
import mmap
import os
import re
import struct
import threading
from typing import Dict, List, Optional, Sequence, Set, Tuple


_ANCHOR_NAMESPACES: Tuple[str, ...] = ("InputKeys", "ColorPicker", "CommonFrameRates")

# نطاقات داخلية تابعة لمحرك Unreal وإضافاته القياسية وليست نصوص اللعبة
# تقسيم الأسماء القصيرة/العامة إلى مطابقة تامة (أو متبوعة بفاصل وحدة) لتفادي إسقاط ألعاب مثل WaterWorld / CoreRPG
_ENGINE_NAMESPACE_EXACT_OR_SCOPED: Tuple[str, ...] = (
    "core",
    "engine",
    "slate",
    "audio",
    "chaos",
    "mass",
    "widget",
    "media",
    "physics",
    "anim",
    "editor",
    "water",
)

_ENGINE_NAMESPACE_SCOPED_PREFIXES: Tuple[str, ...] = tuple(
    f"{name}{sep}"
    for name in _ENGINE_NAMESPACE_EXACT_OR_SCOPED
    for sep in (".", "::", "/")
)

_ENGINE_NAMESPACE_DENYLIST_PREFIXES: Tuple[str, ...] = (
    "inputkeys",
    "engineinit",
    "engineloop",
    "launchengineloop",
    "colorpicker",
    "commonframerates",
    "landscape",
    "enhancedinput",
    "gameplaytasks",
    "aiblueprint",
    "envquery",
    "metasound",
    "fniagara",
    "niagara",
    "fgroom",
    "fnanite",
    "fraytracing",
    "pcg",
    "moviescene",
    "mvvm",
    "ue::",
    "scolor",
    "uviewmode",
    "ueditmesh",
    "udynamicmesh",
    "umesh",
    "floudness",
    "onlinesubsystem",
    "levelsequence",
    "instancedfoliage",
    "proceduralfoliage",
    "imagesequence",
    "userdefinedimage",
    "controlrig",
    "paper2d",
    "interchange",
    "rigvm",
    "gameplaytags",
    "umg",
    "movieplayer",
    "navigation",
    "toolmenus",
    "propertyeditor",
    "assettools",
    "unrealed",
    "kismet",
    "blueprint",
    "clothing",
    "datasmith",
    "livelink",
    "hairstrands",
    "virtualtexturing",
    "nanite",
    "lumen",
    "takerecorder",
    "composure",
    "chaoscloth",
    "concert",
    "replication",
    "networking",
    "fmaterial",
    "umaterial",
    "ustaticmesh",
    "uskeletalmesh",
    "usound",
    "fslate",
    "swidget",
    "ftext",
    "fstring",
)

_VOLATILE_REGS = frozenset((0, 1, 2, 8, 9, 10, 11))
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_ALNUM_RE = re.compile(r"[^a-z0-9]")
_RIP_LEA_RE = re.compile(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]")

_EXE_LOCTEXT_CACHE_LOCK = threading.Lock()
_EXE_LOCTEXT_CACHE: "OrderedDict[Tuple[str, int, int, str], ExeLocTextResult]" = OrderedDict()
_EXE_LOCTEXT_CACHE_MAX = 4


def clear_exe_loctext_cache() -> None:
    """مسح ذاكرة التخزين المؤقت لاستخراج نصوص LOCTEXT من الملف التنفيذي."""
    with _EXE_LOCTEXT_CACHE_LOCK:
        _EXE_LOCTEXT_CACHE.clear()


@dataclass
class ExeLocTextEntry:
    """مدخل نصي مستخرج من استدعاء LOCTEXT / NSLOCTEXT في ثنائي اللعبة."""

    namespace: str
    key: str
    source: str
    call_rva: int


@dataclass
class ExeLocTextResult:
    """نتيجة استخراج نصوص LOCTEXT / NSLOCTEXT من الملف التنفيذي."""

    exe_path: str
    loctext_fn_rva: Optional[int] = None
    arg_order: str = ""
    entries: List[ExeLocTextEntry] = field(default_factory=list)
    all_namespace_counts: Dict[str, int] = field(default_factory=dict)
    selected_namespaces: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass
class _PeSection:
    name: str
    virtual_address: int
    virtual_size: int
    raw_ptr: int
    raw_size: int
    characteristics: int


def _parse_pe64_sections(data: bytes) -> Optional[dict]:
    """تحليل خفيف لأقسام PE64 وجدول الدوال .pdata دون تحميل أي وحدات خارجية."""
    if len(data) < 0x100 or data[:2] != b"MZ":
        return None
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        return None

    machine, num_sec = struct.unpack_from("<HH", data, pe_off + 4)
    opt_size = struct.unpack_from("<H", data, pe_off + 20)[0]
    opt_off = pe_off + 24
    if opt_off + opt_size > len(data) or opt_size < 112:
        return None
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if machine != 0x8664 or magic != 0x020B:
        return None

    dd_off = opt_off + 112
    exc_rva = 0
    exc_sz = 0
    if dd_off + 32 <= opt_off + opt_size:
        exc_rva, exc_sz = struct.unpack_from("<II", data, dd_off + 24)

    sec_off = opt_off + opt_size
    if sec_off + num_sec * 40 > len(data):
        return None

    sections: List[_PeSection] = []
    for i in range(num_sec):
        s = sec_off + i * 40
        sec_name = data[s : s + 8].rstrip(b"\x00").decode("ascii", "ignore")
        vsize, vrva, rsize, rptr = struct.unpack_from("<IIII", data, s + 8)
        chars = struct.unpack_from("<I", data, s + 36)[0]
        sections.append(_PeSection(sec_name, vrva, vsize, rptr, rsize, chars))

    text_secs = [
        sec for sec in sections
        if sec.raw_size > 0 and (sec.name == ".text" or bool(sec.characteristics & 0x20000000))
    ]
    if not text_secs:
        text_secs = [sec for sec in sections if sec.raw_size > 0]

    # أقسام البيانات للقراءة فقط (.rdata و _RDATA وغيرها غير القابلة للتنفيذ/الكتابة)
    rdata_secs = [
        sec for sec in sections
        if sec.raw_size > 0
        and (
            sec.name in (".rdata", "_RDATA", ".rodata")
            or (bool(sec.characteristics & 0x40000000) and not (sec.characteristics & 0x20000000))
        )
    ]
    if not rdata_secs:
        rdata_secs = [sec for sec in sections if sec.raw_size > 0 and sec not in text_secs]

    def rva_to_off(rva: int) -> Optional[int]:
        for sec in sections:
            span = max(sec.virtual_size, sec.raw_size)
            if sec.virtual_address <= rva < sec.virtual_address + span:
                off = sec.raw_ptr + (rva - sec.virtual_address)
                return off if off < len(data) else None
        return None

    func_starts: Set[int] = set()
    if exc_rva and exc_sz >= 12:
        eo = rva_to_off(exc_rva)
        if eo is not None:
            limit = min(len(data), eo + exc_sz)
            for off in range(eo, limit - 11, 12):
                b, e, _u = struct.unpack_from("<III", data, off)
                if b == 0:
                    break
                if e > b:
                    func_starts.add(b)

    return {
        "sections": sections,
        "text_secs": text_secs,
        "rdata_secs": rdata_secs,
        "func_starts": func_starts,
    }


def _read_utf16z(
    data: bytes,
    rdata_secs: Sequence[_PeSection],
    rva: int,
    max_bytes: int = 4096,
) -> Optional[str]:
    """قراءة سلسلة UTF-16LE منتهية بـ NULL من قسم بيانات للقراءة فقط."""
    fo: Optional[int] = None
    sec_end = 0
    for sec in rdata_secs:
        if sec.virtual_address <= rva < sec.virtual_address + sec.raw_size:
            fo = sec.raw_ptr + (rva - sec.virtual_address)
            sec_end = min(len(data), sec.raw_ptr + sec.raw_size)
            break
    if fo is None or fo < 0 or fo + 2 > sec_end:
        return None

    limit = min(sec_end, fo + max_bytes)
    end = fo
    while end + 1 < limit:
        if data[end] == 0 and data[end + 1] == 0:
            break
        end += 2
    else:
        return None

    if end == fo:
        return ""
    raw = data[fo:end]
    try:
        text = raw.decode("utf-16-le")
    except UnicodeDecodeError:
        return None

    for ch in text:
        o = ord(ch)
        if not ((0x20 <= o <= 0x7E) or ch in "\r\n\t" or o >= 0xA0):
            return None
    return text


def _find_null_bounded_u16_rvas(
    data: bytes,
    rdata_secs: Sequence[_PeSection],
    needle: str,
) -> Set[int]:
    """البحث عن RVA لسلسلة UTF-16LE مطابقة تماماً ومسبوقة ومنتهية بـ NULL."""
    pat = needle.encode("utf-16-le") + b"\x00\x00"
    rvas: Set[int] = set()
    for sec in rdata_secs:
        start = sec.raw_ptr
        end = min(len(data), sec.raw_ptr + sec.raw_size)
        pos = start
        while True:
            pos = data.find(pat, pos, end)
            if pos == -1:
                break
            if pos == start or (pos >= start + 2 and data[pos - 2 : pos] == b"\x00\x00"):
                rvas.add(sec.virtual_address + (pos - sec.raw_ptr))
            pos += 2
    return rvas


def _is_in_text_secs(rva: int, text_secs: Sequence[_PeSection]) -> bool:
    for sec in text_secs:
        span = max(sec.virtual_size, sec.raw_size)
        if sec.virtual_address <= rva < sec.virtual_address + span:
            return True
    return False


def _discover_loctext_function(
    data: bytes,
    text_secs: Sequence[_PeSection],
    rdata_secs: Sequence[_PeSection],
    func_starts: Set[int],
) -> Optional[Tuple[int, str, Tuple[int, int, int]]]:
    """اكتشاف دالة بناء LOCTEXT وترتيب المعاملات تلقائياً عبر مراجع نطاقات Unreal المرجعية."""
    anchor_rvas: Set[int] = set()
    for anchor in _ANCHOR_NAMESPACES:
        anchor_rvas.update(_find_null_bounded_u16_rvas(data, rdata_secs, anchor))
    if not anchor_rvas:
        return None

    call_counts: Dict[int, int] = {}
    reg_counts_by_target: Dict[int, Dict[int, int]] = {}

    for sec in text_secs:
        sec_start = sec.raw_ptr
        sec_end = min(len(data), sec.raw_ptr + sec.raw_size)
        tva = sec.virtual_address
        for m in _RIP_LEA_RE.finditer(data, sec_start, sec_end):
            m_pos = m.start()
            if m_pos + 7 > sec_end:
                continue
            disp = struct.unpack_from("<i", data, m_pos + 3)[0]
            rel_idx = m_pos + 1 - sec_start
            ref_rva = tva + rel_idx + 6 + disp
            if ref_rva in anchor_rvas:
                reg = ((data[m_pos] & 4) << 1) | ((data[m_pos + 2] >> 3) & 7)
                search_end = min(sec_end - 5, m_pos + 71)
                for k in range(m_pos + 7, search_end):
                    if data[k] == 0xE8:
                        cd = struct.unpack_from("<i", data, k + 1)[0]
                        ct = tva + (k - sec_start) + 5 + cd
                        valid_fn = (ct in func_starts) if func_starts else _is_in_text_secs(ct, text_secs)
                        if valid_fn:
                            call_counts[ct] = call_counts.get(ct, 0) + 1
                            reg_map = reg_counts_by_target.setdefault(ct, {})
                            reg_map[reg] = reg_map.get(reg, 0) + 1
                            break

    if not call_counts:
        return None

    best_fn, best_hits = max(call_counts.items(), key=lambda kv: kv[1])
    if best_hits < 3:
        return None

    reg_map = reg_counts_by_target.get(best_fn, {})
    if not reg_map:
        return None
    ns_reg = max(reg_map.items(), key=lambda kv: kv[1])[0]

    if ns_reg == 2:  # rdx -> FText::AsLocalizable_Advanced(Ret, Ns, Key, Src)
        return best_fn, "ue5_ns_key_src", (2, 8, 9)
    if ns_reg == 8:  # r8 -> UE4 CreateText(Ret, Src, Ns, Key)
        return best_fn, "ue4_src_ns_key", (8, 9, 2)
    return None


def _is_valid_call_target(target_rva: int, text_secs: Sequence[_PeSection], func_starts: Set[int], loctext_fn_rva: int) -> bool:
    if target_rva == loctext_fn_rva:
        return True
    if func_starts:
        return target_rva in func_starts
    return _is_in_text_secs(target_rva, text_secs)


def _scan_reg_window(
    tbytes: bytes,
    tva: int,
    start_off: int,
    end_off: int,
    text_secs: Sequence[_PeSection],
    func_starts: Set[int],
    loctext_fn_rva: int,
    cached_utf16,
    clear_keys_on_far_jmp: Optional[Tuple[int, int]] = None,
) -> Dict[int, str]:
    """مسح نافذة بايتات لتتبع قيم السجلات الناتجة عن LEA / MOV مع مسح المتقلبات عند CALL."""
    regs: Dict[int, str] = {}
    p = max(0, start_off)
    while p < end_off:
        b0 = tbytes[p]
        if b0 in (0x48, 0x4C) and p + 7 <= end_off and tbytes[p + 1] == 0x8D and (tbytes[p + 2] & 0xC7) == 0x05:
            d = struct.unpack_from("<i", tbytes, p + 3)[0]
            ref_rva = tva + p + 7 + d
            reg = ((b0 & 4) << 1) | ((tbytes[p + 2] >> 3) & 7)
            s = cached_utf16(ref_rva)
            if s is not None:
                regs[reg] = s
            p += 7
            continue

        if (
            b0 in (0x48, 0x49, 0x4C, 0x4D)
            and p + 3 <= end_off
            and tbytes[p + 1] in (0x89, 0x8B)
            and (tbytes[p + 2] & 0xC0) == 0xC0
        ):
            if tbytes[p + 1] == 0x89:
                sr = ((b0 & 4) << 1) | ((tbytes[p + 2] >> 3) & 7)
                dr = ((b0 & 1) << 3) | (tbytes[p + 2] & 7)
            else:
                dr = ((b0 & 4) << 1) | ((tbytes[p + 2] >> 3) & 7)
                sr = ((b0 & 1) << 3) | (tbytes[p + 2] & 7)
            if sr in regs:
                regs[dr] = regs[sr]
            else:
                regs.pop(dr, None)
            p += 3
            continue

        # CMOVcc r64, r64 (0F 40..4F) — تعبيرات ثلاثية محسّنة
        if (
            b0 in (0x48, 0x49, 0x4C, 0x4D)
            and p + 4 <= end_off
            and tbytes[p + 1] == 0x0F
            and 0x40 <= tbytes[p + 2] <= 0x4F
            and (tbytes[p + 3] & 0xC0) == 0xC0
        ):
            dr = ((b0 & 4) << 1) | ((tbytes[p + 3] >> 3) & 7)
            sr = ((b0 & 1) << 3) | (tbytes[p + 3] & 7)
            if sr in regs and dr not in regs:
                regs[dr] = regs[sr]
            p += 4
            continue

        if clear_keys_on_far_jmp is not None and b0 == 0xE9 and p + 5 <= end_off:
            jd = struct.unpack_from("<i", tbytes, p + 1)[0]
            jt = p + 5 + jd
            if jt < start_off or jt > end_off:
                regs.pop(clear_keys_on_far_jmp[0], None)
                regs.pop(clear_keys_on_far_jmp[1], None)
                p += 5
                continue

        if b0 == 0xE8 and p + 5 <= end_off:
            cd = struct.unpack_from("<i", tbytes, p + 1)[0]
            ct = tva + p + 5 + cd
            if _is_valid_call_target(ct, text_secs, func_starts, loctext_fn_rva):
                for vreg in _VOLATILE_REGS:
                    regs.pop(vreg, None)
                p += 5
                continue

        p += 1
    return regs


def _has_valid_call_in_range(
    tbytes: bytes,
    tva: int,
    start_off: int,
    end_off: int,
    text_secs: Sequence[_PeSection],
    func_starts: Set[int],
    loctext_fn_rva: int,
) -> bool:
    """التحقق من وجود استدعاء CALL حقيقي يعترض المسار بين هدف القفز ونداء LOCTEXT."""
    p = max(0, start_off)
    while p < end_off:
        b0 = tbytes[p]
        if b0 in (0x48, 0x4C) and p + 7 <= end_off and tbytes[p + 1] == 0x8D and (tbytes[p + 2] & 0xC7) == 0x05:
            p += 7
            continue
        if (
            b0 in (0x48, 0x49, 0x4C, 0x4D)
            and p + 3 <= end_off
            and tbytes[p + 1] in (0x89, 0x8B)
            and (tbytes[p + 2] & 0xC0) == 0xC0
        ):
            p += 3
            continue
        if (
            b0 in (0x48, 0x49, 0x4C, 0x4D)
            and p + 4 <= end_off
            and tbytes[p + 1] == 0x0F
            and 0x40 <= tbytes[p + 2] <= 0x4F
            and (tbytes[p + 3] & 0xC0) == 0xC0
        ):
            p += 4
            continue
        if b0 == 0xE8 and p + 5 <= end_off:
            cd = struct.unpack_from("<i", tbytes, p + 1)[0]
            ct = tva + p + 5 + cd
            if _is_valid_call_target(ct, text_secs, func_starts, loctext_fn_rva):
                return True
        p += 1
    return False


def _extract_all_loctext_calls(
    data: bytes,
    text_secs: Sequence[_PeSection],
    rdata_secs: Sequence[_PeSection],
    func_starts: Set[int],
    loctext_fn_rva: int,
    reg_roles: Tuple[int, int, int],
) -> List[ExeLocTextEntry]:
    """استخراج جميع استدعاءات LOCTEXT بمسح واحد لـ .text مع دعم الفروع القريبة والبعيدة المدمجة بـ JMP."""
    ns_reg, key_reg, src_reg = reg_roles
    entries: List[ExeLocTextEntry] = []
    utf16_cache: Dict[int, Optional[str]] = {}

    def _cached_utf16(rva: int) -> Optional[str]:
        if rva not in utf16_cache:
            utf16_cache[rva] = _read_utf16z(data, rdata_secs, rva)
        return utf16_cache[rva]

    for sec in text_secs:
        sec_start = sec.raw_ptr
        sec_end = min(len(data), sec.raw_ptr + sec.raw_size)
        if sec_end <= sec_start:
            continue
        tva_bias = sec.virtual_address - sec_start

        call_positions: List[int] = []
        for op in (b"\xe8", b"\xe9"):
            pos = sec_start
            while True:
                pos = data.find(op, pos, sec_end)
                if pos == -1 or pos + 5 > sec_end:
                    break
                disp = struct.unpack_from("<i", data, pos + 1)[0]
                if tva_bias + pos + 5 + disp == loctext_fn_rva:
                    call_positions.append(pos)
                pos += 1
        call_positions.sort()

        for pos in call_positions:
            call_rva = tva_bias + pos
            win_start = max(sec_start, pos - 220)
            p = win_start
            regs: Dict[int, str] = {}
            cmov_alt: Dict[int, str] = {}
            while p < pos:
                b0 = data[p]
                # LEA r64, [rip + disp32]
                if b0 in (0x48, 0x4C) and p + 7 <= pos and data[p + 1] == 0x8D and (data[p + 2] & 0xC7) == 0x05:
                    d = struct.unpack_from("<i", data, p + 3)[0]
                    ref_rva = tva_bias + p + 7 + d
                    reg = ((b0 & 4) << 1) | ((data[p + 2] >> 3) & 7)
                    s = _cached_utf16(ref_rva)
                    if s is not None:
                        regs[reg] = s
                        cmov_alt.pop(reg, None)
                    p += 7
                    continue

                # MOV r64, r64
                if (
                    b0 in (0x48, 0x49, 0x4C, 0x4D)
                    and p + 3 <= pos
                    and data[p + 1] in (0x89, 0x8B)
                    and (data[p + 2] & 0xC0) == 0xC0
                ):
                    if data[p + 1] == 0x89:
                        sr = ((b0 & 4) << 1) | ((data[p + 2] >> 3) & 7)
                        dr = ((b0 & 1) << 3) | (data[p + 2] & 7)
                    else:
                        dr = ((b0 & 4) << 1) | ((data[p + 2] >> 3) & 7)
                        sr = ((b0 & 1) << 3) | (data[p + 2] & 7)
                    if sr in regs:
                        regs[dr] = regs[sr]
                    else:
                        regs.pop(dr, None)
                    if sr in cmov_alt:
                        cmov_alt[dr] = cmov_alt[sr]
                    else:
                        cmov_alt.pop(dr, None)
                    p += 3
                    continue

                # CMOVcc r64, r64 (0F 40..4F) — تعبيرات ثلاثية أو إسناد شرطي بدون قفز
                if (
                    b0 in (0x48, 0x49, 0x4C, 0x4D)
                    and p + 4 <= pos
                    and data[p + 1] == 0x0F
                    and 0x40 <= data[p + 2] <= 0x4F
                    and (data[p + 3] & 0xC0) == 0xC0
                ):
                    dr = ((b0 & 4) << 1) | ((data[p + 3] >> 3) & 7)
                    sr = ((b0 & 1) << 3) | (data[p + 3] & 7)
                    if sr in regs:
                        if dr in regs:
                            if regs[dr] != regs[sr]:
                                cmov_alt[dr] = regs[sr]
                        else:
                            regs[dr] = regs[sr]
                    elif sr in cmov_alt and dr in regs:
                        cmov_alt[dr] = cmov_alt[sr]
                    p += 4
                    continue

                # فحص القفز غير المشروط JMP rel8 / JMP rel32 المدمج في التعبيرات الثلاثية (? :)
                if b0 == 0xEB and p + 2 <= pos:
                    jdisp = struct.unpack_from("<b", data, p + 1)[0]
                    target_off = p + 2 + jdisp
                    if (pos - 16) <= target_off <= (pos + 4):
                        if ns_reg in regs and key_reg in regs and src_reg in regs:
                            entries.append(
                                ExeLocTextEntry(
                                    namespace=regs[ns_reg],
                                    key=regs[key_reg],
                                    source=regs[src_reg],
                                    call_rva=call_rva,
                                )
                            )
                            regs.pop(key_reg, None)
                            regs.pop(src_reg, None)
                            cmov_alt.pop(key_reg, None)
                            cmov_alt.pop(src_reg, None)
                        p += 2
                        continue

                if b0 == 0xE9 and p + 5 <= pos:
                    jdisp = struct.unpack_from("<i", data, p + 1)[0]
                    target_off = p + 5 + jdisp
                    if (pos - 16) <= target_off <= (pos + 4):
                        if ns_reg in regs and key_reg in regs and src_reg in regs:
                            entries.append(
                                ExeLocTextEntry(
                                    namespace=regs[ns_reg],
                                    key=regs[key_reg],
                                    source=regs[src_reg],
                                    call_rva=call_rva,
                                )
                            )
                            regs.pop(key_reg, None)
                            regs.pop(src_reg, None)
                            cmov_alt.pop(key_reg, None)
                            cmov_alt.pop(src_reg, None)
                        p += 5
                        continue

                # مسح السجلات المتقلبة عند استدعاء دالة وسطية حقيقية داخل النافذة
                if b0 == 0xE8 and p + 5 <= pos:
                    cd = struct.unpack_from("<i", data, p + 1)[0]
                    ct = tva_bias + p + 5 + cd
                    if _is_valid_call_target(ct, text_secs, func_starts, loctext_fn_rva):
                        for vreg in _VOLATILE_REGS:
                            regs.pop(vreg, None)
                            cmov_alt.pop(vreg, None)
                        p += 5
                        continue

                p += 1

            direct_ns = regs.get(ns_reg)
            if ns_reg in regs and key_reg in regs and src_reg in regs:
                entries.append(
                    ExeLocTextEntry(
                        namespace=regs[ns_reg],
                        key=regs[key_reg],
                        source=regs[src_reg],
                        call_rva=call_rva,
                    )
                )
            if cmov_alt:
                alt_ns = cmov_alt.get(ns_reg, regs.get(ns_reg))
                alt_key = cmov_alt.get(key_reg, regs.get(key_reg))
                alt_src = cmov_alt.get(src_reg, regs.get(src_reg))
                if (
                    alt_ns is not None
                    and alt_key is not None
                    and alt_src is not None
                    and (alt_ns, alt_key, alt_src) != (regs.get(ns_reg), regs.get(key_reg), regs.get(src_reg))
                ):
                    entries.append(
                        ExeLocTextEntry(
                            namespace=alt_ns,
                            key=alt_key,
                            source=alt_src,
                            call_rva=call_rva,
                        )
                    )

            # مسح واسع غير متخطٍ للفروع البعيدة المدمجة عبر JMP rel32 / JMP rel8 إلى ذيل الدمج المشترك
            win_lo = max(sec_start, pos - 4096)
            win_hi = min(sec_end, pos + 2048)
            tail_cache: Dict[int, Optional[Dict[int, str]]] = {}

            for op, oplen, fmt in ((b"\xe9", 5, "<i"), (b"\xeb", 2, "<b")):
                jp = win_lo
                while True:
                    jp = data.find(op, jp, win_hi)
                    if jp == -1 or jp + oplen > win_hi:
                        break
                    if jp != pos:
                        jd = struct.unpack_from(fmt, data, jp + 1)[0]
                        jt = jp + oplen + jd
                        if (pos - 48) <= jt <= pos and jt >= sec_start:
                            if jt not in tail_cache:
                                if _has_valid_call_in_range(
                                    data, tva_bias, jt, pos, text_secs, func_starts, loctext_fn_rva
                                ):
                                    tail_cache[jt] = None
                                else:
                                    tail_cache[jt] = _scan_reg_window(
                                        data,
                                        tva_bias,
                                        jt,
                                        pos,
                                        text_secs,
                                        func_starts,
                                        loctext_fn_rva,
                                        _cached_utf16,
                                    )
                            tail_regs = tail_cache[jt]
                            if tail_regs is not None:
                                branch_regs = _scan_reg_window(
                                    data,
                                    tva_bias,
                                    max(win_lo, jp - 100),
                                    jp,
                                    text_secs,
                                    func_starts,
                                    loctext_fn_rva,
                                    _cached_utf16,
                                    clear_keys_on_far_jmp=(key_reg, src_reg),
                                )
                                ns = tail_regs.get(ns_reg) or branch_regs.get(ns_reg) or direct_ns
                                key = branch_regs.get(key_reg) or tail_regs.get(key_reg)
                                src = branch_regs.get(src_reg) or tail_regs.get(src_reg)
                                if ns and key is not None and src is not None:
                                    entries.append(
                                        ExeLocTextEntry(
                                            namespace=ns,
                                            key=key,
                                            source=src,
                                            call_rva=call_rva,
                                        )
                                    )
                    jp += 1

    return entries


def _is_engine_namespace(ns: str) -> bool:
    low = (ns or "").strip().lower()
    if not low:
        return True
    if low in _ENGINE_NAMESPACE_EXACT_OR_SCOPED:
        return True
    if low.startswith(_ENGINE_NAMESPACE_SCOPED_PREFIXES):
        return True
    if low in _ENGINE_NAMESPACE_DENYLIST_PREFIXES:
        return True
    return any(low.startswith(pref) for pref in _ENGINE_NAMESPACE_DENYLIST_PREFIXES)


def _norm_alnum(s: str) -> str:
    return _ALNUM_RE.sub("", (s or "").lower())


def _has_translatable_source(text: str) -> bool:
    s = (text or "").strip()
    if not s or not _ASCII_LETTER_RE.search(s):
        return False
    low = s.lower()
    if low.startswith(("/game/", "/engine/", "/script/")):
        return False
    return True


def _find_game_module_rva_bounds(
    data: bytes,
    text_secs: Sequence[_PeSection],
    rdata_secs: Sequence[_PeSection],
    project_name: Optional[str],
) -> Optional[Tuple[int, int]]:
    """تقدير نطاق RVA لكود اللعبة في .text عبر مراجع /Game/ أو /Script/<Project>."""
    needles: List[str] = []
    if project_name:
        needles.append(f"/Game/{project_name}")
        needles.append(f"/Script/{project_name}")
    needles.append("/Game/")

    target_rvas: Set[int] = set()
    for needle in needles[:2] if project_name else needles:
        pat = needle.encode("utf-16-le")
        for sec in rdata_secs:
            start = sec.raw_ptr
            end = min(len(data), sec.raw_ptr + sec.raw_size)
            p = start
            while True:
                p = data.find(pat, p, end)
                if p == -1:
                    break
                target_rvas.add(sec.virtual_address + (p - sec.raw_ptr))
                p += 2
        if target_rvas:
            break

    if not target_rvas:
        return None

    xref_rvas: List[int] = []
    for sec in text_secs:
        sec_start = sec.raw_ptr
        sec_end = min(len(data), sec.raw_ptr + sec.raw_size)
        tva = sec.virtual_address
        for m in _RIP_LEA_RE.finditer(data, sec_start, sec_end):
            m_pos = m.start()
            if m_pos + 7 > sec_end:
                continue
            d = struct.unpack_from("<i", data, m_pos + 3)[0]
            rel_idx = m_pos + 1 - sec_start
            if tva + rel_idx + 6 + d in target_rvas:
                xref_rvas.append(tva + rel_idx - 1)

    if not xref_rvas:
        return None
    xref_rvas.sort()
    mid = xref_rvas[len(xref_rvas) // 2]
    # إبعاد القيم الشاذة البعيدة (مثل تسجيل UClass المبكر) عبر التصفية حول الوسيط
    clustered = [r for r in xref_rvas if abs(r - mid) <= 0x200000] or xref_rvas
    return min(clustered) - 0x40000, max(clustered) + 0x40000


def _select_game_namespaces(
    all_entries: Sequence[ExeLocTextEntry],
    data: bytes,
    text_secs: Sequence[_PeSection],
    rdata_secs: Sequence[_PeSection],
    project_name: Optional[str],
) -> Tuple[List[ExeLocTextEntry], List[str], Dict[str, int]]:
    """تصفية النصوص للاحتفاظ بنطاقات اللعبة الخاصة واستبعاد نطاقات محرك Unreal."""
    ns_counts: Dict[str, int] = {}
    ns_rvas: Dict[str, List[int]] = {}
    ns_trans_count: Dict[str, int] = {}

    for e in all_entries:
        ns_counts[e.namespace] = ns_counts.get(e.namespace, 0) + 1
        ns_rvas.setdefault(e.namespace, []).append(e.call_rva)
        if _has_translatable_source(e.source):
            ns_trans_count[e.namespace] = ns_trans_count.get(e.namespace, 0) + 1

    proj_clean = (project_name or "").strip()
    proj_low = proj_clean.lower()
    proj_alnum = _norm_alnum(proj_clean)

    selected_ns: Set[str] = set()
    p1_rvas: List[int] = []

    if proj_low:
        for ns in ns_counts:
            if _is_engine_namespace(ns):
                continue
            ns_low = ns.lower()
            ns_alnum = _norm_alnum(ns)
            if (
                ns_low == proj_low
                or (proj_alnum and ns_alnum == proj_alnum)
                or ns_low.startswith((f"{proj_low}_", f"{proj_low}."))
            ):
                if ns_trans_count.get(ns, 0) > 0:
                    selected_ns.add(ns)
                    p1_rvas.extend(ns_rvas.get(ns, []))

    cluster_bounds: Optional[Tuple[int, int]] = None
    if p1_rvas:
        cluster_bounds = (min(p1_rvas) - 0x40000, max(p1_rvas) + 0x40000)
    else:
        cluster_bounds = _find_game_module_rva_bounds(data, text_secs, rdata_secs, project_name)

    if cluster_bounds is not None:
        c_lo, c_hi = cluster_bounds
        for ns, rvas in ns_rvas.items():
            if ns in selected_ns or _is_engine_namespace(ns):
                continue
            if ns_trans_count.get(ns, 0) <= 0:
                continue
            if any(c_lo <= r <= c_hi for r in rvas):
                selected_ns.add(ns)

    ordered_ns = [
        ns for ns, _ in sorted(ns_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if ns in selected_ns
    ]

    dedup_map: Dict[Tuple[str, str], int] = {}
    filtered: List[ExeLocTextEntry] = []
    for e in all_entries:
        if e.namespace not in selected_ns:
            continue
        kpair = (e.namespace, e.key)
        if kpair in dedup_map:
            prev_idx = dedup_map[kpair]
            if not filtered[prev_idx].source and e.source:
                filtered[prev_idx] = e
            continue
        dedup_map[kpair] = len(filtered)
        filtered.append(e)

    return filtered, ordered_ns, ns_counts


def _copy_exe_loctext_result(res: ExeLocTextResult) -> ExeLocTextResult:
    return ExeLocTextResult(
        exe_path=res.exe_path,
        loctext_fn_rva=res.loctext_fn_rva,
        arg_order=res.arg_order,
        entries=list(res.entries),
        all_namespace_counts=dict(res.all_namespace_counts),
        selected_namespaces=list(res.selected_namespaces),
        warnings=list(res.warnings),
    )


def extract_unreal_exe_loctext(
    exe_path: str,
    project_name: Optional[str] = None,
) -> ExeLocTextResult:
    """استخراج نصوص LOCTEXT/NSLOCTEXT المترجمة في كود C++ من ملف تشغيل Unreal x64."""
    abs_exe = os.path.abspath(exe_path)
    res = ExeLocTextResult(exe_path=abs_exe)
    if not os.path.isfile(abs_exe):
        res.warnings.append(f"الملف التنفيذي غير موجود: {abs_exe}")
        return res

    try:
        st = os.stat(abs_exe)
    except OSError as exc:
        res.warnings.append(f"تعذر قراءة الملف التنفيذي: {exc}")
        return res

    cache_key = (
        abs_exe,
        getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)),
        st.st_size,
        project_name or "",
    )
    with _EXE_LOCTEXT_CACHE_LOCK:
        cached = _EXE_LOCTEXT_CACHE.get(cache_key)
        if cached is not None:
            _EXE_LOCTEXT_CACHE.move_to_end(cache_key)
            return _copy_exe_loctext_result(cached)

    mm_obj: Optional[mmap.mmap] = None
    try:
        with open(abs_exe, "rb") as f:
            if st.st_size > 0:
                try:
                    mm_obj = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
                    data: object = mm_obj
                except (OSError, ValueError):
                    mm_obj = None
                    f.seek(0)
                    data = f.read()
            else:
                data = b""

            try:
                pe = _parse_pe64_sections(data)  # type: ignore[arg-type]
                if pe is None:
                    res.warnings.append("استخراج LOCTEXT من EXE يدعم ثنائيات PE64 (x64) فقط.")
                    return res

                text_secs: List[_PeSection] = pe["text_secs"]
                rdata_secs: List[_PeSection] = pe["rdata_secs"]
                func_starts: Set[int] = pe["func_starts"]

                discovered = _discover_loctext_function(data, text_secs, rdata_secs, func_starts)  # type: ignore[arg-type]
                if discovered is None:
                    res.warnings.append("تعذر اكتشاف دالة بناء FText LOCTEXT داخل الملف التنفيذي.")
                    return res

                fn_rva, arg_order, reg_roles = discovered
                res.loctext_fn_rva = fn_rva
                res.arg_order = arg_order

                raw_entries = _extract_all_loctext_calls(
                    data,  # type: ignore[arg-type]
                    text_secs=text_secs,
                    rdata_secs=rdata_secs,
                    func_starts=func_starts,
                    loctext_fn_rva=fn_rva,
                    reg_roles=reg_roles,
                )
                filtered, selected_ns, ns_counts = _select_game_namespaces(
                    raw_entries,
                    data=data,  # type: ignore[arg-type]
                    text_secs=text_secs,
                    rdata_secs=rdata_secs,
                    project_name=project_name,
                )
                res.entries = filtered
                res.selected_namespaces = selected_ns
                res.all_namespace_counts = ns_counts
            finally:
                if mm_obj is not None:
                    try:
                        mm_obj.close()
                    except Exception:
                        pass
    except OSError as exc:
        res.warnings.append(f"تعذر قراءة الملف التنفيذي: {exc}")
        return res

    with _EXE_LOCTEXT_CACHE_LOCK:
        _EXE_LOCTEXT_CACHE[cache_key] = _copy_exe_loctext_result(res)
        _EXE_LOCTEXT_CACHE.move_to_end(cache_key)
        while len(_EXE_LOCTEXT_CACHE) > _EXE_LOCTEXT_CACHE_MAX:
            _EXE_LOCTEXT_CACHE.popitem(last=False)

    return res


def build_mock_unreal_loctext_pe64(
    entries: Sequence[Tuple[str, str, str]],
    project_name: str = "MockGame",
    ue_mode: str = "ue5",
    include_branch_pair: bool = False,
    include_far_jmp_tail: bool = False,
) -> bytes:
    """بناء ثنائي PE64 اختباري يحتوي مراجع InputKeys ونصوص LOCTEXT للتحقق الآلي."""
    text_va = 0x1000
    rdata_va = 0x4000
    text_raw = 0x400
    rdata_raw = 0x2400

    # بناء قسم .rdata: تجميع السلاسل مع محاذاة 2 بايت
    rdata_buf = bytearray(b"\x00\x00")
    str_rvas: Dict[str, int] = {}

    def _add_str(s: str) -> int:
        if s in str_rvas:
            return str_rvas[s]
        rva = rdata_va + len(rdata_buf)
        rdata_buf.extend(s.encode("utf-16-le") + b"\x00\x00")
        if len(rdata_buf) % 2:
            rdata_buf.append(0)
        str_rvas[s] = rva
        return rva

    anchor_items = [
        ("InputKeys", "A", "A"),
        ("InputKeys", "B", "B"),
        ("InputKeys", "C", "C"),
        ("ColorPicker", "Red", "Red"),
    ]
    all_items: List[Tuple[str, str, str]] = list(anchor_items) + list(entries)
    if include_branch_pair:
        all_items.extend(
            [
                (project_name, "BranchEmpty", "Empty slot"),
                (project_name, "BranchHint", "Select an item"),
            ]
        )
    if include_far_jmp_tail:
        all_items.extend(
            [
                (project_name, "ObjDoor", "Read the security log."),
                (project_name, "BatFull", "The flashlight is already charged."),
            ]
        )
    for ns, key, src in all_items:
        _add_str(ns)
        _add_str(key)
        _add_str(src)
    _add_str(f"/Game/{project_name}/Maps/Main")

    # بناء قسم .text
    text_buf = bytearray(0x2000)
    # دالة LOCTEXT الوهمية عند offset 0x00 (RVA 0x1000)
    loctext_fn_rva = text_va
    text_buf[0] = 0xC3  # ret
    cursor = 0x40

    def _emit_lea(reg: int, target_rva: int) -> None:
        nonlocal cursor
        rex = 0x4C if reg >= 8 else 0x48
        modrm = 0x05 | ((reg & 7) << 3)
        disp = target_rva - (text_va + cursor + 7)
        text_buf[cursor] = rex
        text_buf[cursor + 1] = 0x8D
        text_buf[cursor + 2] = modrm
        struct.pack_into("<i", text_buf, cursor + 3, disp)
        cursor += 7

    def _emit_call(target_rva: int) -> None:
        nonlocal cursor
        disp = target_rva - (text_va + cursor + 5)
        text_buf[cursor] = 0xE8
        struct.pack_into("<i", text_buf, cursor + 1, disp)
        cursor += 5

    ns_reg, key_reg, src_reg = (2, 8, 9) if ue_mode == "ue5" else (8, 9, 2)

    for ns, key, src in anchor_items:
        _emit_lea(ns_reg, str_rvas[ns])
        _emit_lea(key_reg, str_rvas[key])
        _emit_lea(src_reg, str_rvas[src])
        _emit_call(loctext_fn_rva)

    # تخطي فجوة صغيرة لمحاكاة دالة اللعبة وإضافة فرع JMP مدمج اختيارياً
    cursor = (cursor + 15) & ~15
    if include_branch_pair:
        _emit_lea(ns_reg, str_rvas[project_name])
        _emit_lea(key_reg, str_rvas["BranchEmpty"])
        _emit_lea(src_reg, str_rvas["Empty slot"])
        # JMP rel8 فوق الفرع الثاني إلى CALL مباشر (LEA key 7 + LEA src 7 = 14 بايت)
        text_buf[cursor] = 0xEB
        text_buf[cursor + 1] = 14
        cursor += 2
        _emit_lea(key_reg, str_rvas["BranchHint"])
        _emit_lea(src_reg, str_rvas["Select an item"])
        _emit_call(loctext_fn_rva)

    for ns, key, src in entries:
        _emit_lea(ns_reg, str_rvas[ns])
        _emit_lea(key_reg, str_rvas[key])
        _emit_lea(src_reg, str_rvas[src])
        _emit_call(loctext_fn_rva)

    if include_far_jmp_tail:
        cursor = (cursor + 15) & ~15
        _emit_lea(key_reg, str_rvas["ObjDoor"])
        _emit_lea(src_reg, str_rvas["Read the security log."])
        jmp1_off = cursor
        text_buf[cursor] = 0xE9
        cursor += 5
        text_buf[cursor : cursor + 320] = b"\x90" * 320
        cursor += 320

        _emit_lea(key_reg, str_rvas["BatFull"])
        _emit_lea(src_reg, str_rvas["The flashlight is already charged."])
        jmp2_off = cursor
        text_buf[cursor] = 0xE9
        cursor += 5
        text_buf[cursor : cursor + 320] = b"\x90" * 320
        cursor += 320

        tail_off = cursor
        _emit_lea(ns_reg, str_rvas[project_name])
        _emit_call(loctext_fn_rva)
        struct.pack_into("<i", text_buf, jmp1_off + 1, tail_off - (jmp1_off + 5))
        struct.pack_into("<i", text_buf, jmp2_off + 1, tail_off - (jmp2_off + 5))

    text_vsize = cursor
    text_rsize = 0x2000
    rdata_vsize = len(rdata_buf)
    rdata_rsize = ((len(rdata_buf) + 0x1FF) // 0x200) * 0x200
    rdata_padded = bytes(rdata_buf).ljust(rdata_rsize, b"\x00")
    size_of_image = max(0x6000, rdata_va + ((rdata_rsize + 0xFFF) & ~0xFFF))

    pe_off = 0x80
    opt_off = pe_off + 24
    opt_size = 240
    sec_off = opt_off + opt_size

    img = bytearray(rdata_raw + rdata_rsize)
    img[0:2] = b"MZ"
    struct.pack_into("<I", img, 0x3C, pe_off)
    img[pe_off : pe_off + 4] = b"PE\x00\x00"
    struct.pack_into("<HHIIIHH", img, pe_off + 4, 0x8664, 2, 0x65000000, 0, 0, opt_size, 0x0022)
    struct.pack_into("<H", img, opt_off, 0x020B)
    struct.pack_into("<I", img, opt_off + 56, size_of_image)
    struct.pack_into("<I", img, opt_off + 60, 0x400)
    struct.pack_into("<I", img, opt_off + 108, 16)

    # .text section header
    img[sec_off : sec_off + 8] = b".text\x00\x00\x00"
    struct.pack_into("<IIII", img, sec_off + 8, text_vsize, text_va, text_rsize, text_raw)
    struct.pack_into("<I", img, sec_off + 36, 0x60000020)

    # .rdata section header
    s2 = sec_off + 40
    img[s2 : s2 + 8] = b".rdata\x00\x00"
    struct.pack_into("<IIII", img, s2 + 8, rdata_vsize, rdata_va, rdata_rsize, rdata_raw)
    struct.pack_into("<I", img, s2 + 36, 0x40000040)

    img[text_raw : text_raw + text_rsize] = text_buf
    img[rdata_raw : rdata_raw + rdata_rsize] = rdata_padded
    return bytes(img)
