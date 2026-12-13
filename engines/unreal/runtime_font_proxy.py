# -*- coding: utf-8 -*-
"""محلل ملفات PE وناشر وكيل حقن الخط العربي وقت التشغيل (FreeType Runtime Font Proxy) لـ Unreal Engine."""

from collections import deque
from dataclasses import dataclass, field
import os
import struct
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from core.backup import BackupManager, atomic_copy_file, atomic_write_text, compute_sha256
from core.fonts import get_assets_fonts_dir, get_translator_root


PROXY_CANDIDATES: Tuple[str, ...] = ("version.dll", "winhttp.dll", "dwmapi.dll")
INI_FILENAME = "arabic_ue_font.ini"
LOG_FILENAME = "arabic_ue_font.log"

_ANTI_CHEAT_PATH_TOKENS: Tuple[Tuple[str, str], ...] = (
    ("easyanticheat", "EasyAntiCheat (EAC)"),
    ("eac_launcher", "EasyAntiCheat (EAC)"),
    ("start_protected_game", "EasyAntiCheat (Start_Protected_Game)"),
    ("battleye", "BattlEye"),
    ("beservice", "BattlEye Service"),
    ("beclient", "BattlEye Client"),
    ("bedaisy", "BattlEye (BEDaisy)"),
    ("gameguard", "nProtect GameGuard"),
    ("npggnt", "nProtect GameGuard"),
    ("gamemon", "nProtect GameGuard"),
    ("xigncode", "XIGNCODE3"),
    ("x3.xem", "XIGNCODE3"),
    ("vanguard", "Riot Vanguard"),
    ("vgk.sys", "Riot Vanguard"),
    ("vgc.exe", "Riot Vanguard"),
    ("denuvo", "Denuvo Anti-Cheat"),
    ("anti_cheat_expert", "Anti-Cheat Expert (ACE)"),
    ("ace-base", "Anti-Cheat Expert (ACE)"),
    ("ace-ats", "Anti-Cheat Expert (ACE)"),
    ("sguard", "Tencent ACE (SGuard)"),
    ("equ8", "EQU8 Anti-Cheat"),
    ("ricochet", "RICOCHET Anti-Cheat"),
    ("randgrid", "RICOCHET (Randgrid)"),
    ("punkbuster", "PunkBuster"),
    ("pbcl.dll", "PunkBuster"),
    ("pbsvc", "PunkBuster"),
    ("blackcipher", "Nexon BlackCipher"),
    ("xhunter1", "Wellbia XIGNCODE3"),
    ("wellbia", "Wellbia Anti-Cheat"),
    ("faceit_ac", "FACEIT Anti-Cheat"),
    ("faceitanticheat", "FACEIT Anti-Cheat"),
    ("eseaclient", "ESEA Anti-Cheat"),
)

_ANTI_CHEAT_IMPORT_TOKENS: Tuple[Tuple[str, str], ...] = (
    ("easyanticheat", "EasyAntiCheat"),
    ("beclient", "BattlEye"),
    ("battleye", "BattlEye"),
    ("xigncode", "XIGNCODE3"),
    ("gameguard", "nProtect GameGuard"),
    ("npggnt", "nProtect GameGuard"),
    ("equ8", "EQU8 Anti-Cheat"),
    ("blackcipher", "Nexon BlackCipher"),
    ("sguard", "Tencent ACE (SGuard)"),
    ("ace-ats", "Anti-Cheat Expert (ACE)"),
    ("randgrid", "RICOCHET Anti-Cheat"),
    ("vanguard", "Riot Vanguard"),
    ("denuvo", "Denuvo Anti-Cheat"),
    ("wellbia", "Wellbia Anti-Cheat"),
    ("faceit", "FACEIT Anti-Cheat"),
)

_LAZY_FONT_MARKER_U16 = "Took %f seconds to synchronously load lazily loaded font".encode("utf-16-le")


@dataclass
class UnrealExeFontHookInfo:
    """نتائج تحليل ملف التشغيل التنفيذي للعبة Unreal لتحديد دالة FreeType ووكيل DLL."""

    exe_path: str
    arch: str = "unknown"
    time_date_stamp: int = 0
    size_of_image: int = 0
    imported_dlls: List[str] = field(default_factory=list)
    anti_cheat_detected: bool = False
    anti_cheat_reason: Optional[str] = None
    chosen_proxy_dll: Optional[str] = None
    hook_target_rva: Optional[int] = None
    hook_call_sites: List[int] = field(default_factory=list)
    discovery_method: str = ""
    warnings: List[str] = field(default_factory=list)


def _runtime_x64_dir() -> str:
    return os.path.join(get_translator_root(), "injectors", "unreal_runtime", "x64")


def _assets_fonts_dir() -> str:
    return get_assets_fonts_dir()


def _is_tracked_created(game_dir: str, target_path: str) -> bool:
    abs_game = os.path.abspath(game_dir)
    key, _ = BackupManager.make_manifest_key(abs_game, target_path)
    manifest = BackupManager.load_manifest(abs_game)
    return any(p.lower() == key.lower() for p in manifest.get("created_files", []))


def _is_our_proxy_dll(path: str, cand_name: Optional[str] = None) -> bool:
    """التحقق من أن ملف الـ DLL الموجود هو نسخة من وكيل خط الأداة نفسه وليس إضافة طرف ثالث."""
    if not os.path.isfile(path):
        return False
    bundled = os.path.join(_runtime_x64_dir(), cand_name or os.path.basename(path))
    if os.path.isfile(bundled):
        try:
            if compute_sha256(path) == compute_sha256(bundled):
                return True
        except OSError:
            pass
    try:
        if os.path.getsize(path) <= 512 * 1024:
            with open(path, "rb") as f:
                raw = f.read()
            if b"arabic_ue_font.ini" in raw or "arabic_ue_font.ini".encode("utf-16-le") in raw:
                return True
    except OSError:
        pass
    return False


def _detect_anti_cheat(game_dir: str, exe_dir: str, imported_dlls: Sequence[str]) -> Optional[str]:
    """فحص سريع لمؤشرات أنظمة مكافحة الغش لحماية المستخدم ومنع الحقن عند وجودها."""
    for dll in imported_dlls:
        low = dll.lower()
        for tok, label in _ANTI_CHEAT_IMPORT_TOKENS:
            if tok in low:
                return label

    scan_roots: List[Tuple[str, int]] = [(exe_dir, 5)]
    if os.path.abspath(game_dir) != os.path.abspath(exe_dir):
        scan_roots.append((game_dir, 5))

    seen_dirs: Set[str] = set()
    for root_path, max_depth in scan_roots:
        if not root_path or not os.path.isdir(root_path):
            continue
        norm_root = os.path.normcase(os.path.abspath(root_path))
        if norm_root in seen_dirs:
            continue
        seen_dirs.add(norm_root)

        for cur_root, dirs, files in os.walk(root_path):
            rel = os.path.relpath(cur_root, root_path)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirs[:] = [
                d for d in dirs
                if d.lower()
                not in (
                    ".arabic_translator",
                    ".git",
                    "__pycache__",
                    "saved",
                    "paks",
                    "content",
                    "intermediate",
                    "deriveddatacache",
                )
                and depth < max_depth
            ]
            for name in list(dirs) + list(files):
                low = name.lower()
                for tok, label in _ANTI_CHEAT_PATH_TOKENS:
                    if tok in low:
                        return label
    return None


@dataclass
class _PeSection:
    name: str
    virtual_size: int
    virtual_address: int
    raw_size: int
    raw_ptr: int


def _parse_pe64(data: bytes) -> Optional[dict]:
    """تحليل خفيف ومباشر لترويسات PE64 والأقسام وجدول الاستيراد و .pdata."""
    if len(data) < 0x100 or data[:2] != b"MZ":
        return None
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        return None

    machine, num_sec, time_date_stamp = struct.unpack_from("<HHI", data, pe_off + 4)
    opt_size = struct.unpack_from("<H", data, pe_off + 20)[0]
    opt_off = pe_off + 24
    if opt_off + opt_size > len(data) or opt_size < 112:
        return None

    magic = struct.unpack_from("<H", data, opt_off)[0]
    if machine != 0x8664 or magic != 0x020B:
        return {"arch": "x86" if magic == 0x010B else "unknown"}

    size_of_image = struct.unpack_from("<I", data, opt_off + 56)[0]
    image_base = struct.unpack_from("<Q", data, opt_off + 24)[0]
    num_dd = struct.unpack_from("<I", data, opt_off + 108)[0]
    dd_off = opt_off + 112
    if dd_off + 4 * 8 > opt_off + opt_size:
        return None
    imp_rva, _imp_sz = struct.unpack_from("<II", data, dd_off + 8)
    exc_rva, exc_sz = struct.unpack_from("<II", data, dd_off + 24)
    delay_imp_rva = 0
    if num_dd > 13 and dd_off + 14 * 8 <= opt_off + opt_size:
        delay_imp_rva, _delay_sz = struct.unpack_from("<II", data, dd_off + 13 * 8)

    sec_off = opt_off + opt_size
    if sec_off + num_sec * 40 > len(data):
        return None
    sections: List[_PeSection] = []
    for i in range(num_sec):
        s = sec_off + i * 40
        sec_name = data[s : s + 8].rstrip(b"\x00").decode("ascii", "ignore")
        vsize, vrva, rsize, rptr = struct.unpack_from("<IIII", data, s + 8)
        sections.append(_PeSection(sec_name, vsize, vrva, rsize, rptr))

    def rva_to_off(rva: int) -> Optional[int]:
        for sec in sections:
            span = max(sec.virtual_size, sec.raw_size)
            if sec.virtual_address <= rva < sec.virtual_address + span:
                off = sec.raw_ptr + (rva - sec.virtual_address)
                return off if off < len(data) else None
        return None

    def off_to_rva(off: int) -> Optional[int]:
        for sec in sections:
            if sec.raw_ptr <= off < sec.raw_ptr + sec.raw_size:
                return sec.virtual_address + (off - sec.raw_ptr)
        return None

    imported_dlls: List[str] = []
    seen_imp: Set[str] = set()
    cur = rva_to_off(imp_rva) if imp_rva else None
    while cur is not None and cur + 20 <= len(data):
        _oft, _ts, _fc, name_rva, _ft = struct.unpack_from("<IIIII", data, cur)
        if name_rva == 0:
            break
        no = rva_to_off(name_rva)
        if no is not None:
            end = data.find(b"\x00", no, min(len(data), no + 260))
            if end != -1:
                dll_name = data[no:end].decode("ascii", "ignore").strip()
                if dll_name and dll_name.lower() not in seen_imp:
                    seen_imp.add(dll_name.lower())
                    imported_dlls.append(dll_name)
        cur += 20

    # فحص جدول التحميل المؤجل DELAY_IMPORT (DataDirectory[13]) لالتقاط DLLs مضادة للغش تُحمَّل لاحقاً
    dcur = rva_to_off(delay_imp_rva) if delay_imp_rva else None
    while dcur is not None and dcur + 32 <= len(data):
        gr_attrs, dll_name_val = struct.unpack_from("<II", data, dcur)
        if dll_name_val == 0:
            break
        dll_name_rva = dll_name_val if (gr_attrs & 1) else (dll_name_val - image_base)
        if 0 < dll_name_rva < size_of_image:
            no = rva_to_off(dll_name_rva)
            if no is not None:
                end = data.find(b"\x00", no, min(len(data), no + 260))
                if end != -1:
                    dll_name = data[no:end].decode("ascii", "ignore").strip()
                    if dll_name and dll_name.lower() not in seen_imp:
                        seen_imp.add(dll_name.lower())
                        imported_dlls.append(dll_name)
        dcur += 32

    funcs: List[Tuple[int, int]] = []
    func_map: Dict[int, int] = {}
    if exc_rva and exc_sz >= 12:
        eo = rva_to_off(exc_rva)
        if eo is not None:
            limit = min(len(data), eo + exc_sz)
            for off in range(eo, limit - 11, 12):
                b, e, _u = struct.unpack_from("<III", data, off)
                if b == 0:
                    break
                if e > b:
                    funcs.append((b, e))
                    func_map[b] = e
    funcs.sort(key=lambda item: item[0])
    func_index_map: Dict[int, int] = {b: i for i, (b, _) in enumerate(funcs)}

    return {
        "arch": "x64",
        "time_date_stamp": time_date_stamp,
        "size_of_image": size_of_image,
        "sections": sections,
        "imported_dlls": imported_dlls,
        "funcs": funcs,
        "func_map": func_map,
        "func_index_map": func_index_map,
        "rva_to_off": rva_to_off,
        "off_to_rva": off_to_rva,
    }


def _effective_pdata_span(
    funcs: Sequence[Tuple[int, int]],
    func_index_map: Dict[int, int],
    target_rva: int,
) -> Optional[int]:
    """حساب المدى الكلي للدالة في .pdata مع دمج المقاطع المتلاصقة الناتجة عن LTCG/hot-cold splitting."""
    idx = func_index_map.get(target_rva)
    if idx is None:
        return None
    begin, end = funcs[idx]
    steps = 0
    while (
        steps < 8
        and idx + 1 < len(funcs)
        and funcs[idx + 1][0] == end
        and (funcs[idx + 1][1] - begin) <= 16000
    ):
        idx += 1
        end = funcs[idx][1]
        steps += 1
    return end - begin


def _find_enclosing_func(funcs: Sequence[Tuple[int, int]], rva: int) -> Optional[Tuple[int, int]]:
    lo, hi = 0, len(funcs) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        b, e = funcs[mid]
        if rva < b:
            hi = mid - 1
        elif rva >= e:
            lo = mid + 1
        else:
            return b, e
    return None


def _has_rdx_null_check(code: bytes) -> bool:
    """التحقق من فحص المؤشر الثاني rdx==nullptr بأنماط MSVC و Clang."""
    if b"\x48\x85\xd2" in code or b"\x48\x83\xfa\x00" in code:
        return True
    sz = len(code)
    for i in range(sz - 2):
        if code[i] in (0x48, 0x49) and code[i + 1] == 0x89 and 0xD0 <= code[i + 2] <= 0xD7:
            reg = code[i + 2] & 0x07
            hi = code[i] == 0x49
            rex_test = 0x4D if hi else 0x48
            rex_cmp = 0x49 if hi else 0x48
            modrm_test = 0xC0 | (reg << 3) | reg
            modrm_cmp = 0xF8 | reg
            end = min(sz, i + 25)
            for j in range(i + 3, end - 3):
                if code[j] == rex_test and code[j + 1] == 0x85 and code[j + 2] == modrm_test:
                    return True
                if (
                    code[j] == rex_cmp
                    and code[j + 1] == 0x83
                    and code[j + 2] == modrm_cmp
                    and code[j + 3] == 0x00
                ):
                    return True
    return False


def _has_ft_invalid_arg_6(code: bytes) -> bool:
    """التحقق من إرجاع FT_Err_Invalid_Argument (6) بأنماط lea/mov/push-pop."""
    sz = len(code)
    for i in range(sz - 2):
        if code[i] == 0x8D and 0x40 <= code[i + 1] <= 0x47 and code[i + 2] == 0x06:
            return True
        if code[i] == 0x6A and code[i + 1] == 0x06 and code[i + 2] == 0x58:
            return True
        if (
            i + 5 <= sz
            and 0xB8 <= code[i] <= 0xBF
            and code[i + 1 : i + 5] == b"\x06\x00\x00\x00"
        ):
            return True
    return False


def _has_ft_open_memory_1(code: bytes) -> bool:
    """التحقق من تهيئة FT_OPEN_MEMORY (1) في FT_Open_Args."""
    if b"\x01\x00\x00\x00" in code:
        return True
    sz = len(code)
    for i in range(sz - 3):
        if code[i] == 0xC6:
            if code[i + 1] == 0x04 and code[i + 2] == 0x24 and code[i + 3] == 0x01:
                return True
            if code[i + 1] == 0x45 and code[i + 3] == 0x01:
                return True
            if i + 5 <= sz and code[i + 1] == 0x44 and code[i + 2] == 0x24 and code[i + 4] == 0x01:
                return True
    return False


def _resolve_pdata_target_span(
    data: bytes,
    rva_to_off: Callable[[int], Optional[int]],
    func_map: Dict[int, int],
    target: int,
    funcs: Optional[Sequence[Tuple[int, int]]] = None,
    func_index_map: Optional[Dict[int, int]] = None,
) -> Optional[Tuple[int, int, int]]:
    """حل مدى الدالة الهدف مع دعم التمرير عبر غلاف رقيق (2-hop FT_Open_Face)."""
    if funcs is not None and func_index_map is not None:
        total_span = _effective_pdata_span(funcs, func_index_map, target)
    else:
        te = func_map.get(target)
        total_span = (te - target) if te is not None else None
    if total_span is not None and 400 <= total_span <= 12000:
        return target, 0, total_span

    te = func_map.get(target)
    if te is None:
        return None
    direct_sz = te - target
    if not (12 <= direct_sz <= 64):
        return None
    tfo = rva_to_off(target)
    if tfo is None or tfo + direct_sz > len(data):
        return None
    tcode = data[tfo : tfo + direct_sz]
    inner_hits: List[Tuple[int, int, int]] = []
    for k in range(len(tcode) - 4):
        if tcode[k] in (0xE8, 0xE9):
            disp = struct.unpack_from("<i", tcode, k + 1)[0]
            inner_target = target + k + 5 + disp
            if funcs is not None and func_index_map is not None:
                ispan = _effective_pdata_span(funcs, func_index_map, inner_target)
            else:
                ite = func_map.get(inner_target)
                ispan = (ite - inner_target) if ite is not None else None
            if ispan is not None and 400 <= ispan <= 12000:
                inner_hits.append((inner_target, target + k, ispan))
    if len(inner_hits) == 1:
        return inner_hits[0]
    return None


def _match_ft_new_memory_face_candidate(
    data: bytes,
    rva_to_off: Callable[[int], Optional[int]],
    func_map: Dict[int, int],
    b: int,
    e: int,
    funcs: Optional[Sequence[Tuple[int, int]]] = None,
    func_index_map: Optional[Dict[int, int]] = None,
) -> Optional[Tuple[int, int]]:
    """التحقق من مطابقة الدالة لبنية FT_New_Memory_Face وإرجاع (call_site_rva, target_rva)."""
    sz = e - b
    if not (32 <= sz <= 240):
        return None
    fo = rva_to_off(b)
    if fo is None or fo + sz > len(data):
        return None
    code = data[fo : fo + sz]
    if not _has_rdx_null_check(code):
        return None
    if not _has_ft_invalid_arg_6(code):
        return None
    if not _has_ft_open_memory_1(code):
        return None

    hits: List[Tuple[int, int]] = []
    for k in range(len(code) - 4):
        if code[k] in (0xE8, 0xE9):
            disp = struct.unpack_from("<i", code, k + 1)[0]
            target = b + k + 5 + disp
            resolved = _resolve_pdata_target_span(
                data,
                rva_to_off,
                func_map,
                target,
                funcs=funcs,
                func_index_map=func_index_map,
            )
            if resolved is not None:
                real_target, two_hop_site, _span = resolved
                site = two_hop_site if two_hop_site else (b + k)
                hits.append((site, real_target))
    if len(hits) == 1:
        return hits[0]
    return None


def _collect_thin_wrapper_sites(
    data: bytes,
    rva_to_off: Callable[[int], Optional[int]],
    funcs: Sequence[Tuple[int, int]],
    target_rva: int,
    existing_sites: Sequence[int],
) -> List[int]:
    """جمع مواقع الاستدعاء داخل الأغلفة الرقيقة (مثل FT_Open_Face) المتجهة لنفس دالة FreeType."""
    out = list(existing_sites)
    seen = set(out)
    for b, e in funcs:
        sz = e - b
        if not (12 <= sz <= 64):
            continue
        fo = rva_to_off(b)
        if fo is None or fo + sz > len(data):
            continue
        code = data[fo : fo + sz]
        for k in range(len(code) - 4):
            if code[k] in (0xE8, 0xE9):
                disp = struct.unpack_from("<i", code, k + 1)[0]
                if b + k + 5 + disp == target_rva:
                    site = b + k
                    if site not in seen:
                        seen.add(site)
                        out.append(site)
    return out


def _disambiguate_freetype_candidates_structurally(
    data: bytes,
    pe: dict,
    matches: Sequence[Tuple[int, int]],
) -> Optional[Tuple[int, List[int]]]:
    """الاستراتيجية C: ترجيح بنيوي مستقل عن السجلات (يعمل في بناءات NO_LOGGING=1)."""
    targets = list({t for _, t in matches})
    if len(targets) < 2:
        return None
    rva_to_off = pe["rva_to_off"]
    funcs = pe["funcs"]
    func_map = pe["func_map"]
    func_index_map = pe["func_index_map"]
    match_sites = {s for s, _ in matches}

    scored: List[Tuple[int, int]] = []
    for t in targets:
        score = 0
        wrapper_sites = _collect_thin_wrapper_sites(data, rva_to_off, funcs, t, [])
        for ws in wrapper_sites:
            if ws not in match_sites:
                score += 3

        for s, mt in matches:
            if mt != t:
                continue
            cf = _find_enclosing_func(funcs, s)
            if cf is not None:
                cfo = rva_to_off(cf[0])
                csz = cf[1] - cf[0]
                if cfo is not None and cfo + csz <= len(data):
                    ccode = data[cfo : cfo + csz]
                    if b"\x48\x8d\x54\x24" in ccode or b"\x48\x8d\x55" in ccode:
                        score += 2

        tspan = _effective_pdata_span(funcs, func_index_map, t)
        if tspan:
            tfo = rva_to_off(t)
            if tfo is not None and tfo + tspan <= len(data):
                tcode = data[tfo : tfo + tspan]
                if (
                    b"\xa8\x01" in tcode
                    or b"\xf6\x02\x01" in tcode
                    or b"\xa8\x02" in tcode
                    or b"\xf6\x02\x02" in tcode
                ):
                    score += 2
        scored.append((score, t))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_score, top_target = scored[0]
    second_score = scored[1][0]
    if top_score < 3 or (top_score - second_score) < 2:
        return None
    sites = _collect_thin_wrapper_sites(
        data,
        rva_to_off,
        funcs,
        top_target,
        [s for s, t in matches if t == top_target],
    )
    return top_target, sites


def _locate_freetype_via_lazy_font_marker(
    data: bytes,
    pe: dict,
) -> Optional[Tuple[int, List[int]]]:
    """استراتيجية بديلة عبر سلسلة تحميل الخط الكسول داخل FFreeTypeFace عند تعدد أو غياب النتائج."""
    marker_off = data.find(_LAZY_FONT_MARKER_U16)
    if marker_off == -1:
        return None
    marker_rva = pe["off_to_rva"](marker_off)
    if marker_rva is None:
        return None

    rva_to_off = pe["rva_to_off"]
    funcs = pe["funcs"]
    func_map = pe["func_map"]
    func_index_map = pe["func_index_map"]
    sections: List[_PeSection] = pe["sections"]

    text_secs = [s for s in sections if s.name == ".text"] or [
        s for s in sections if s.raw_size > 0
    ]
    start_funcs: List[Tuple[int, int]] = []
    for sec in text_secs:
        tbytes = data[sec.raw_ptr : sec.raw_ptr + sec.raw_size]
        idx = 0
        while True:
            idx = tbytes.find(b"\x8d", idx)
            if idx == -1 or idx + 6 > len(tbytes):
                break
            if (tbytes[idx + 1] & 0xC7) == 0x05:
                disp = struct.unpack_from("<i", tbytes, idx + 2)[0]
                if sec.virtual_address + idx + 6 + disp == marker_rva:
                    fn = _find_enclosing_func(funcs, sec.virtual_address + idx)
                    if fn and fn not in start_funcs:
                        start_funcs.append(fn)
            idx += 1

    if not start_funcs:
        return None

    # تتبع شجرة الاستدعاءات حتى عمق 4 مستويات للعثور على FT_New_Memory_Face
    visited: Set[int] = set()
    queue: deque = deque((fn[0], 0) for fn in start_funcs)
    matched: List[Tuple[int, int]] = []

    while queue:
        b, depth = queue.popleft()
        if b in visited or depth > 4:
            continue
        visited.add(b)
        e = func_map.get(b)
        if e is None:
            continue

        cand = _match_ft_new_memory_face_candidate(
            data, rva_to_off, func_map, b, e, funcs=funcs, func_index_map=func_index_map
        )
        if cand is not None:
            matched.append(cand)
            continue

        sz = e - b
        if sz > 2000 or depth == 4:
            continue
        fo = rva_to_off(b)
        if fo is None or fo + sz > len(data):
            continue
        code = data[fo : fo + sz]
        for k in range(len(code) - 4):
            if code[k] in (0xE8, 0xE9):
                disp = struct.unpack_from("<i", code, k + 1)[0]
                t = b + k + 5 + disp
                if t in func_map and t not in visited:
                    queue.append((t, depth + 1))

    if not matched:
        return None
    targets = {t for _, t in matched}
    if len(targets) != 1:
        return None
    target_rva = next(iter(targets))
    sites = _collect_thin_wrapper_sites(
        data, rva_to_off, funcs, target_rva, [s for s, _ in matched]
    )
    return target_rva, sites


def inspect_unreal_exe_for_font_proxy(
    exe_path: str,
    game_dir: str,
    tracked_created_checker: Optional[Callable[[str, str], bool]] = None,
) -> UnrealExeFontHookInfo:
    """فحص ملف التشغيل التنفيذي للعبة Unreal لاستخلاص RVAs لدالة FreeType واختيار Proxy DLL."""
    info = UnrealExeFontHookInfo(exe_path=os.path.abspath(exe_path))
    if not os.path.isfile(info.exe_path):
        info.warnings.append(f"تعذر العثور على ملف التشغيل التنفيذي: {info.exe_path}")
        return info

    try:
        with open(info.exe_path, "rb") as f:
            data = f.read()
    except OSError as exc:
        info.warnings.append(f"تعذر قراءة ملف التشغيل '{os.path.basename(info.exe_path)}': {exc}")
        return info

    pe = _parse_pe64(data)
    if pe is None:
        info.warnings.append("ملف التشغيل التنفيذي ليس بصيغة PE صالحة.")
        return info

    info.arch = pe["arch"]
    if info.arch != "x64":
        info.warnings.append(f"وكيل خط FreeType يدعم معمارية x64 فقط (المكتشفة: {info.arch}).")
        return info

    info.time_date_stamp = pe["time_date_stamp"]
    info.size_of_image = pe["size_of_image"]
    info.imported_dlls = list(pe["imported_dlls"])

    exe_dir = os.path.dirname(info.exe_path)
    ac_reason = _detect_anti_cheat(game_dir, exe_dir, info.imported_dlls)
    if ac_reason:
        info.anti_cheat_detected = True
        info.anti_cheat_reason = ac_reason
        info.warnings.append(
            f"تم تخطي حقن وكيل الخط وقت التشغيل لوجود نظام مكافحة غش ({ac_reason}) حمايةً للمستخدم."
        )
        return info

    checker = tracked_created_checker or _is_tracked_created
    imp_lower = {d.lower() for d in info.imported_dlls}
    for cand in PROXY_CANDIDATES:
        if cand.lower() not in imp_lower:
            continue
        dst_path = os.path.join(exe_dir, cand)
        if os.path.exists(dst_path) and (checker(game_dir, dst_path) or _is_our_proxy_dll(dst_path, cand)):
            info.chosen_proxy_dll = cand
            break

    if not info.chosen_proxy_dll:
        for cand in PROXY_CANDIDATES:
            if cand.lower() not in imp_lower:
                continue
            dst_path = os.path.join(exe_dir, cand)
            if not os.path.exists(dst_path):
                info.chosen_proxy_dll = cand
                break

    if not info.chosen_proxy_dll:
        info.warnings.append(
            "تعذر اختيار وكيل DLL مناسب (version.dll / winhttp.dll / dwmapi.dll غير مستوردين أو مشغولون بإضافة أخرى)."
        )
        return info

    funcs = pe["funcs"]
    func_map = pe["func_map"]
    func_index_map = pe["func_index_map"]
    rva_to_off = pe["rva_to_off"]
    if not funcs:
        info.warnings.append("ملف التشغيل لا يحتوي جدول دوال x64 (.pdata) لتحديد FreeType بأمان.")
        return info

    # الاستراتيجية A: مسح بنيوي كامل لدالة FT_New_Memory_Face عبر .pdata
    matches_a: List[Tuple[int, int]] = []
    for b, e in funcs:
        cand = _match_ft_new_memory_face_candidate(
            data, rva_to_off, func_map, b, e, funcs=funcs, func_index_map=func_index_map
        )
        if cand is not None:
            matches_a.append(cand)

    targets_a = {t for _, t in matches_a}
    if len(targets_a) == 1:
        target_rva = next(iter(targets_a))
        info.hook_target_rva = target_rva
        info.hook_call_sites = _collect_thin_wrapper_sites(
            data, rva_to_off, funcs, target_rva, [s for s, _ in matches_a]
        )
        info.discovery_method = "pdata_structural"
        return info

    # الاستراتيجية B: التحليل الموجّه عبر سلسلة تحميل الخط الكسول
    fallback = _locate_freetype_via_lazy_font_marker(data, pe)
    if fallback is not None:
        target_rva, sites = fallback
        info.hook_target_rva = target_rva
        info.hook_call_sites = sites
        info.discovery_method = "lazy_font_fallback"
        return info

    # الاستراتيجية C: الترجيح البنيوي المستقل عن السجلات (يعمل في بناءات NO_LOGGING=1)
    if len(targets_a) > 1:
        disambig = _disambiguate_freetype_candidates_structurally(data, pe, matches_a)
        if disambig is not None:
            target_rva, sites = disambig
            info.hook_target_rva = target_rva
            info.hook_call_sites = sites
            info.discovery_method = "pdata_structural_disambiguated"
            return info

    info.warnings.append(
        "تعذر تحديد نقطة اعتراض FreeType (FT_New_Memory_Face) بشكل فريد داخل ثنائي اللعبة."
    )
    return info


from core.fonts import resolve_arabic_font_weights


def _write_tracked_copy(game_dir: str, src_path: str, dst_path: str) -> None:
    existed = os.path.exists(dst_path)
    if existed and not _is_tracked_created(game_dir, dst_path):
        BackupManager.backup_file(game_dir, dst_path)
    elif not existed:
        BackupManager.register_created_file(game_dir, dst_path)
    atomic_copy_file(src_path, dst_path)


def _write_tracked_text(game_dir: str, dst_path: str, text: str) -> None:
    existed = os.path.exists(dst_path)
    if existed and not _is_tracked_created(game_dir, dst_path):
        BackupManager.backup_file(game_dir, dst_path)
    elif not existed:
        BackupManager.register_created_file(game_dir, dst_path)
    atomic_write_text(dst_path, text, encoding="utf-8", newline="\n")


def deploy_unreal_runtime_font_proxy(
    game_dir: str,
    content_dir: str,
    dst_font: str,
    layout,
    custom_font_path: Optional[str] = None,
    tracked_created_checker: Optional[Callable[[str, str], bool]] = None,
) -> Tuple[List[str], Optional[str], List[str]]:
    """نشر وكيل FreeType x64 (version.dll / winhttp.dll / dwmapi.dll) وملف arabic_ue_font.ini وأوزان الخط العربي."""
    if not layout or not getattr(layout, "exe_path", None):
        return [], None, ["لم يُعثر على ملف التشغيل التنفيذي لتفعيل وكيل الخط وقت التشغيل."]

    hook_info = inspect_unreal_exe_for_font_proxy(
        layout.exe_path,
        game_dir=game_dir,
        tracked_created_checker=tracked_created_checker,
    )
    if (
        hook_info.anti_cheat_detected
        or not hook_info.chosen_proxy_dll
        or not hook_info.hook_target_rva
        or not hook_info.hook_call_sites
    ):
        return [], None, list(hook_info.warnings)

    proxy_src = os.path.join(_runtime_x64_dir(), hook_info.chosen_proxy_dll)
    if not os.path.isfile(proxy_src):
        return [], None, [f"ملف الوكيل المبني غير موجود: {proxy_src}"]

    exe_dir = os.path.dirname(hook_info.exe_path)
    fonts_dir = os.path.join(content_dir, "Localization", "ArabicFonts")
    os.makedirs(fonts_dir, exist_ok=True)

    weight_sources = resolve_arabic_font_weights(dst_font, custom_font_path=custom_font_path)
    deployed_fonts: Dict[str, str] = {"regular": dst_font}
    created_files: List[str] = []

    for weight_key in ("bold", "light"):
        src_w = weight_sources.get(weight_key)
        if src_w and os.path.isfile(src_w):
            dst_w = os.path.join(fonts_dir, os.path.basename(src_w))
            if os.path.normcase(os.path.abspath(src_w)) != os.path.normcase(os.path.abspath(dst_w)):
                _write_tracked_copy(game_dir, src_w, dst_w)
                created_files.append(dst_w)
            deployed_fonts[weight_key] = dst_w

    checker = tracked_created_checker or _is_tracked_created
    proxy_dst = os.path.join(exe_dir, hook_info.chosen_proxy_dll)
    if os.path.exists(proxy_dst) and _is_our_proxy_dll(proxy_dst, hook_info.chosen_proxy_dll):
        if not checker(game_dir, proxy_dst):
            BackupManager.register_created_file(game_dir, proxy_dst)
        atomic_copy_file(proxy_src, proxy_dst)
    else:
        _write_tracked_copy(game_dir, proxy_src, proxy_dst)
    created_files.append(proxy_dst)

    # إزالة أي نسخ مكررة قديمة لوكيل الأداة فقط (مثل version.dll + dwmapi.dll معاً) دون مساس بإضافات الطرف الثالث
    for other_cand in PROXY_CANDIDATES:
        if other_cand.lower() == hook_info.chosen_proxy_dll.lower():
            continue
        other_path = os.path.join(exe_dir, other_cand)
        if os.path.isfile(other_path) and _is_our_proxy_dll(other_path, other_cand):
            try:
                os.remove(other_path)
            except OSError:
                pass

    def _rel_to_exe(p: Optional[str]) -> str:
        if not p:
            return ""
        try:
            return os.path.relpath(p, exe_dir)
        except ValueError:
            return p

    sites_str = ",".join(f"0x{rva:X}" for rva in hook_info.hook_call_sites)
    ini_lines = [
        "[ArabicFontProxy]",
        "Enabled=1",
        f"TargetExe={os.path.basename(hook_info.exe_path)}",
        f"RegularFont={_rel_to_exe(deployed_fonts.get('regular'))}",
    ]
    if deployed_fonts.get("bold"):
        ini_lines.append(f"BoldFont={_rel_to_exe(deployed_fonts['bold'])}")
    if deployed_fonts.get("light"):
        ini_lines.append(f"LightFont={_rel_to_exe(deployed_fonts['light'])}")
    ini_lines.extend(
        [
            f"PeTimeDateStamp=0x{hook_info.time_date_stamp:08X}",
            f"PeSizeOfImage=0x{hook_info.size_of_image:08X}",
            f"HookTargetRva=0x{hook_info.hook_target_rva:X}",
            f"HookCallSites={sites_str}",
            f"LogFile={LOG_FILENAME}",
        ]
    )

    ini_dst = os.path.join(exe_dir, INI_FILENAME)
    _write_tracked_text(game_dir, ini_dst, "\n".join(ini_lines) + "\n")
    created_files.append(ini_dst)

    log_dst = os.path.join(exe_dir, LOG_FILENAME)
    if not os.path.exists(log_dst) and not _is_tracked_created(game_dir, log_dst):
        BackupManager.register_created_file(game_dir, log_dst)

    return created_files, hook_info.chosen_proxy_dll, list(hook_info.warnings)
