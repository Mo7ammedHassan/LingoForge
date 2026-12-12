# -*- coding: utf-8 -*-
"""اختبارات التحصين للدفعة الرابعة (Batch 4): وكيل Unreal الأصلي C++/ASM وتصديرات System32."""

import os
import struct
import subprocess
import sys
import tempfile
import unittest

TRANSLATOR_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TRANSLATOR_ROOT not in sys.path:
    sys.path.insert(0, TRANSLATOR_ROOT)

from injectors.unreal_runtime import build_proxies  # noqa: E402
from engines.unreal.runtime_font_proxy import (  # noqa: E402
    PROXY_CANDIDATES,
    inspect_unreal_exe_for_font_proxy,
)


def _parse_pe_sections_and_exports_and_pdata(dll_path: str) -> dict:
    with open(dll_path, "rb") as f:
        data = f.read()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    ns = struct.unpack_from("<H", data, pe + 6)[0]
    osize = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    assert magic == 0x20B, f"Expected PE64, got {hex(magic)}"
    dd = opt + 112
    erva, esz = struct.unpack_from("<II", data, dd)
    irva, isz = struct.unpack_from("<II", data, dd + 8)
    prva, psz = struct.unpack_from("<II", data, dd + 24)

    secs = []
    for i in range(ns):
        s = opt + osize + i * 40
        vs, vr, rs, rp = struct.unpack_from("<IIII", data, s + 8)
        secs.append((vr, max(vs, rs), rp))

    def r2o(r: int):
        for vr, sz, rp in secs:
            if vr <= r < vr + sz:
                return rp + (r - vr)
        return None

    eo = r2o(erva)
    _ob, nfuncs, nnames = struct.unpack_from("<III", data, eo + 16)

    imports = []
    cur = r2o(irva) if irva else None
    while cur is not None and cur + 20 <= len(data):
        _oft, _ts, _fc, nrva, _ft = struct.unpack_from("<IIIII", data, cur)
        if nrva == 0:
            break
        no = r2o(nrva)
        if no is not None:
            end = data.find(b"\x00", no)
            imports.append(data[no:end].decode("ascii", "ignore"))
        cur += 20

    unwind_matches = []
    po = r2o(prva) if prva and psz >= 12 else None
    if po is not None:
        limit = min(len(data), po + psz)
        for off in range(po, limit - 11, 12):
            begin_rva, end_rva, unwind_rva = struct.unpack_from("<III", data, off)
            if begin_rva == 0:
                break
            uo = r2o(unwind_rva)
            if uo is None or uo + 4 > len(data):
                continue
            ver_flags, _prolog_sz, count_codes, _frame_reg = struct.unpack_from("<BBBB", data, uo)
            codes = []
            for ci in range(count_codes):
                coff = uo + 4 + ci * 2
                if coff + 2 > len(data):
                    break
                _code_off, op_info = struct.unpack_from("<BB", data, coff)
                codes.append((op_info & 0x0F, (op_info >> 4) & 0x0F))
            unwind_matches.append((begin_rva, end_rva, ver_flags & 0x07, codes))

    return {
        "imports": imports,
        "nfuncs": nfuncs,
        "nnames": nnames,
        "pdata_entries": unwind_matches,
    }


def _build_synthetic_pe64(
    path: str,
    *,
    imported_dlls=("version.dll", "WINHTTP.dll", "dwmapi.dll"),
    text_size=0x6000,
    funcs_spec=(),
    text_writes=(),
    rdata_u16_strings=(),
) -> None:
    text_rptr, text_vrva = 0x0400, 0x1000
    rdata_vrva = 0x1000 + text_size
    rdata_rptr = text_rptr + text_size
    rdata_size = 0x2000
    pdata_vrva = rdata_vrva + rdata_size
    pdata_rptr = rdata_rptr + rdata_size
    pdata_size = 0x1000
    size_of_image = pdata_vrva + pdata_size

    text_buf = bytearray(text_size)
    rdata_buf = bytearray(rdata_size)
    pdata_buf = bytearray(pdata_size)

    imp_desc_off = 0
    str_off = (len(imported_dlls) + 1) * 20
    for idx, dll in enumerate(imported_dlls):
        name_rva = rdata_vrva + str_off
        struct.pack_into("<IIIII", rdata_buf, imp_desc_off + idx * 20, 0, 0, 0, name_rva, 0)
        b_name = dll.encode("ascii") + b"\x00"
        rdata_buf[str_off : str_off + len(b_name)] = b_name
        str_off += len(b_name)
    imp_sz = (len(imported_dlls) + 1) * 20

    str_rvas = {}
    for s in rdata_u16_strings:
        str_off = (str_off + 3) & ~3
        str_rvas[s] = rdata_vrva + str_off
        raw = s.encode("utf-16-le") + b"\x00\x00"
        rdata_buf[str_off : str_off + len(raw)] = raw
        str_off += len(raw)

    for rel_off, payload in text_writes:
        text_buf[rel_off : rel_off + len(payload)] = payload

    pdata_sorted = sorted(funcs_spec, key=lambda x: x[0])
    for idx, (b, e) in enumerate(pdata_sorted):
        struct.pack_into("<III", pdata_buf, idx * 12, b, e, 0)
    exc_sz = len(pdata_sorted) * 12

    hdr = bytearray(0x400)
    hdr[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", hdr, 0x3C, pe_off)
    hdr[pe_off : pe_off + 4] = b"PE\x00\x00"
    opt_size = 240
    struct.pack_into("<HHIIIHH", hdr, pe_off + 4, 0x8664, 3, 0x6789ABCD, 0, 0, opt_size, 0x0022)
    opt_off = pe_off + 24
    struct.pack_into("<H", hdr, opt_off, 0x020B)
    struct.pack_into("<I", hdr, opt_off + 56, size_of_image)
    struct.pack_into("<I", hdr, opt_off + 108, 16)
    dd_off = opt_off + 112
    struct.pack_into("<II", hdr, dd_off + 8, rdata_vrva, imp_sz)
    struct.pack_into("<II", hdr, dd_off + 24, pdata_vrva, exc_sz)

    sec_off = opt_off + opt_size
    for idx, (sname, vsize, vrva, rptr) in enumerate(
        (
            (b".text\x00\x00\x00", text_size, text_vrva, text_rptr),
            (b".rdata\x00\x00", rdata_size, rdata_vrva, rdata_rptr),
            (b".pdata\x00\x00", pdata_size, pdata_vrva, pdata_rptr),
        )
    ):
        s = sec_off + idx * 40
        hdr[s : s + 8] = sname
        struct.pack_into("<IIII", hdr, s + 8, vsize, vrva, vsize, rptr)

    with open(path, "wb") as f:
        f.write(bytes(hdr) + bytes(text_buf) + bytes(rdata_buf) + bytes(pdata_buf))


class Batch4UnrealProxyHardeningTests(unittest.TestCase):
    def test_unreal02_asm_pdata_unwind_movdqu_and_wx_hardening(self):
        # 1. التحقق من توليد كود ASM يلتزم بـ PROC FRAME و movdqu وعدم وجود movdqa
        with tempfile.TemporaryDirectory() as tmp:
            exports = [(0, 1, "GetFileVersionInfoSizeW"), (1, 2, "VerQueryValueW")]
            inc_p, asm_p, def_p = build_proxies.generate_proxy_sources("version.dll", exports, tmp)
            with open(asm_p, "r", encoding="ascii") as f:
                asm_txt = f.read()
            self.assertIn("ProxyDispatchSlow PROC FRAME", asm_txt)
            self.assertIn(".pushreg rcx", asm_txt)
            self.assertIn(".pushreg rdx", asm_txt)
            self.assertIn(".pushreg r8", asm_txt)
            self.assertIn(".pushreg r9", asm_txt)
            self.assertIn(".allocstack 68h", asm_txt)
            self.assertIn(".endprolog", asm_txt)
            self.assertIn("movdqu XMMWORD PTR", asm_txt)
            self.assertNotIn("movdqa", asm_txt)

            with open(inc_p, "r", encoding="ascii") as f:
                inc_txt = f.read()
            self.assertIn('{ "GetFileVersionInfoSizeW", 0u }', inc_txt)

            with open(def_p, "r", encoding="ascii") as f:
                def_txt = f.read()
            self.assertIn("GetFileVersionInfoSizeW=ProxyStub_0\n", def_txt)
            self.assertNotIn("@1", def_txt)

        # 2. التحقق من وجود إدخال UNWIND_INFO الفعلي لـ ProxyDispatchSlow داخل كل DLL مبني
        x64_dir = os.path.join(TRANSLATOR_ROOT, "injectors", "unreal_runtime", "x64")
        # ProxyDispatchSlow: push rcx(1), push rdx(2), push r8(8), push r9(9), allocstack 68h -> UWOP_ALLOC_SMALL(2) info=12
        expected_codes = [(2, 12), (0, 9), (0, 8), (0, 2), (0, 1)]
        for dll_name in ("version.dll", "winhttp.dll", "dwmapi.dll"):
            info = _parse_pe_sections_and_exports_and_pdata(os.path.join(x64_dir, dll_name))
            matched_slow = [
                entry for entry in info["pdata_entries"] if entry[2] == 1 and entry[3] == expected_codes
            ]
            self.assertTrue(matched_slow, f"Missing ProxyDispatchSlow .pdata unwind entry in {dll_name}")

        # 3. التحقق من التزام W^X وعدم استدعاء InitializeArabicFontHook داخل DllMain
        cpp_path = os.path.join(TRANSLATOR_ROOT, "injectors", "unreal_runtime", "unreal_font_proxy.cpp")
        with open(cpp_path, "r", encoding="utf-8") as f:
            cpp_src = f.read()
        self.assertIn("MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE", cpp_src)
        self.assertIn("VirtualProtect(relay, 4096, PAGE_EXECUTE_READ", cpp_src)
        dllmain_idx = cpp_src.index("BOOL APIENTRY DllMain(")
        dllmain_body = cpp_src[dllmain_idx:]
        self.assertNotIn("InitializeArabicFontHook(", dllmain_body)
        self.assertIn("DeferredInitThreadProc", dllmain_body)

    def test_unreal13_zero_noname_exports_and_version_dll_priority(self):
        self.assertEqual(PROXY_CANDIDATES, ("version.dll", "winhttp.dll", "dwmapi.dll"))
        x64_dir = os.path.join(TRANSLATOR_ROOT, "injectors", "unreal_runtime", "x64")

        for dll_name in ("version.dll", "winhttp.dll", "dwmapi.dll"):
            dll_path = os.path.join(x64_dir, dll_name)
            self.assertTrue(os.path.isfile(dll_path), dll_path)
            info = _parse_pe_sections_and_exports_and_pdata(dll_path)
            self.assertEqual(info["imports"], ["KERNEL32.dll"], f"{dll_name} extra imports: {info['imports']}")
            self.assertEqual(
                info["nfuncs"],
                info["nnames"],
                f"{dll_name} has NONAME ordinal exports: nfuncs={info['nfuncs']} nnames={info['nnames']}",
            )

        # التحقق من إسقاط جميع الـ 74 NONAME في dwmapi.dll
        dwm_info = _parse_pe_sections_and_exports_and_pdata(os.path.join(x64_dir, "dwmapi.dll"))
        self.assertEqual(dwm_info["nfuncs"], 44)
        self.assertEqual(dwm_info["nnames"], 44)

    def test_unreal18_clang_patterns_2hop_and_nologging_disambiguation(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1) نمط Clang + سلسلة .pdata مجزأة (7500 بايت عبر 3 أجزاء متلاصقة)
            exe_clang = os.path.join(tmp, "ClangGame.exe")
            # ft_new_memory_face في 0x1000..0x1090 (144 بايت):
            # mov rbx, rdx (48 89 D3); test rbx, rbx (48 85 DB); mov eax, 6 (B8 06 00 00 00); mov byte ptr [rsp+30h], 1 (C6 44 24 30 01); call 0x2000
            ft_new_rva = 0x1000
            call_site_1 = 0x1050
            target_clang = 0x2000
            code_clang = (
                b"\x48\x89\xd3"
                b"\x48\x85\xdb"
                b"\xb8\x06\x00\x00\x00"
                b"\xc6\x44\x24\x30\x01"
            )
            call_1 = b"\xe8" + struct.pack("<i", target_clang - (call_site_1 + 5))
            _build_synthetic_pe64(
                exe_clang,
                funcs_spec=[
                    (ft_new_rva, ft_new_rva + 0x90),
                    (target_clang, target_clang + 2500),
                    (target_clang + 2500, target_clang + 5000),
                    (target_clang + 5000, target_clang + 7500),
                ],
                text_writes=[
                    (ft_new_rva - 0x1000, code_clang),
                    (call_site_1 - 0x1000, call_1),
                ],
            )
            info_clang = inspect_unreal_exe_for_font_proxy(exe_clang, tmp)
            self.assertEqual(info_clang.discovery_method, "pdata_structural")
            self.assertEqual(info_clang.hook_target_rva, target_clang)
            self.assertEqual(info_clang.hook_call_sites, [call_site_1])

            # 2) نمط 2-hop: FT_New_Memory_Face -> غلاف رقيق FT_Open_Face (24B) -> ft_open_face_internal (600B)
            exe_2hop = os.path.join(tmp, "TwoHopGame.exe")
            wrap_rva = 0x1200
            wrap_call_site = 0x1208
            inner_target = 0x2000
            _build_synthetic_pe64(
                exe_2hop,
                funcs_spec=[
                    (0x1000, 0x1060),
                    (wrap_rva, wrap_rva + 24),
                    (inner_target, inner_target + 600),
                ],
                text_writes=[
                    (0x000, b"\x48\x83\xfa\x00\x6a\x06\x58\xc6\x04\x24\x01"),
                    (0x030, b"\xe8" + struct.pack("<i", wrap_rva - (0x1030 + 5))),
                    (wrap_call_site - 0x1000, b"\xe8" + struct.pack("<i", inner_target - (wrap_call_site + 5))),
                ],
            )
            info_2hop = inspect_unreal_exe_for_font_proxy(exe_2hop, tmp)
            self.assertEqual(info_2hop.discovery_method, "pdata_structural")
            self.assertEqual(info_2hop.hook_target_rva, inner_target)
            self.assertEqual(info_2hop.hook_call_sites, [wrap_call_site])

            # 3) فك الالتباس البنيوي بدون سلسلة تسجيل (NO_LOGGING=1)
            exe_nolog = os.path.join(tmp, "NoLoggingGame.exe")
            real_target = 0x2000
            decoy_target = 0x3000
            _build_synthetic_pe64(
                exe_nolog,
                funcs_spec=[
                    (0x1000, 0x1060),  # caller حقيقي يستخدم lea rdx, [rsp+30h]
                    (0x1100, 0x1120),  # غلاف FT_Open_Face رقيق للهدف الحقيقي
                    (0x1500, 0x1560),  # caller مضلل بدون إشارات FreeType
                    (real_target, real_target + 600),
                    (decoy_target, decoy_target + 600),
                ],
                text_writes=[
                    (0x000, b"\x48\x85\xd2\x8d\x42\x06\x48\x8d\x54\x24\x30\xc7\x44\x24\x30\x01\x00\x00\x00"),
                    (0x030, b"\xe8" + struct.pack("<i", real_target - (0x1030 + 5))),
                    (0x108, b"\xe8" + struct.pack("<i", real_target - (0x1108 + 5))),
                    (real_target - 0x1000 + 0x10, b"\xf6\x02\x01"),
                    (0x500, b"\x48\x85\xd2\x8d\x42\x06\xc7\x44\x24\x30\x01\x00\x00\x00"),
                    (0x530, b"\xe8" + struct.pack("<i", decoy_target - (0x1530 + 5))),
                ],
            )
            info_nolog = inspect_unreal_exe_for_font_proxy(exe_nolog, tmp)
            self.assertEqual(info_nolog.discovery_method, "pdata_structural_disambiguated")
            self.assertEqual(info_nolog.hook_target_rva, real_target)
            self.assertIn(0x1030, info_nolog.hook_call_sites)
            self.assertIn(0x1108, info_nolog.hook_call_sites)

    def test_unreal03_20_native_cpp_harness_execution(self):
        try:
            vcvars64 = build_proxies.find_vcvars64()
        except FileNotFoundError:
            self.skipTest("Visual Studio 2022 vcvars64.bat not installed")

        cpp_proxy_path = os.path.join(TRANSLATOR_ROOT, "injectors", "unreal_runtime", "unreal_font_proxy.cpp")
        harness_code = r'''
#define PROXY_UNIT_TEST 1
#include "unreal_font_proxy.cpp"
#include <stdio.h>

static uint8_t* BuildMinimalSfnt(
    uint32_t magic,
    uint16_t units_per_em,
    const uint32_t* codepoints,
    int cp_count,
    uint32_t* out_len)
{
    // Build valid SFNT with head (54B), hhea (36B), hmtx (16B), OS/2 (78B), cmap fmt12
    const uint32_t num_tables = 5;
    const uint32_t dir_sz = 12 + num_tables * 16;
    const uint32_t head_sz = 56;
    const uint32_t hhea_sz = 36;
    const uint32_t hmtx_sz = 16;
    const uint32_t os2_sz = 80;
    const uint32_t cmap_sz = 4 + 8 + 16 + (uint32_t)cp_count * 12;
    const uint32_t total = dir_sz + head_sz + hhea_sz + hmtx_sz + os2_sz + cmap_sz;
    uint8_t* buf = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, total);

    WriteU32BE(buf, magic);
    WriteU16BE(buf + 4, (uint16_t)num_tables);

    uint32_t off = dir_sz;
    auto put_rec = [&](int idx, uint32_t tag, uint32_t sz) {
        uint32_t r = 12 + (uint32_t)idx * 16;
        WriteU32BE(buf + r, tag);
        WriteU32BE(buf + r + 8, off);
        WriteU32BE(buf + r + 12, sz);
        uint32_t cur = off;
        off += sz;
        return cur;
    };

    uint32_t head_off = put_rec(0, 0x68656164u, head_sz);
    uint32_t hhea_off = put_rec(1, 0x68686561u, hhea_sz);
    uint32_t hmtx_off = put_rec(2, 0x686D7478u, hmtx_sz);
    uint32_t os2_off  = put_rec(3, 0x4F532F32u, os2_sz);
    uint32_t cmap_off = put_rec(4, 0x636D6170u, cmap_sz);

    WriteU16BE(buf + head_off + 18, units_per_em);
    // hhea: ascent=900, descent=-250, lineGap=50, numHMetrics=4
    WriteU16BE(buf + hhea_off + 4, (uint16_t)900);
    WriteU16BE(buf + hhea_off + 6, (uint16_t)(int16_t)-250);
    WriteU16BE(buf + hhea_off + 8, (uint16_t)50);
    WriteU16BE(buf + hhea_off + 34, 4);

    // hmtx: gid 1 (alef)=300, gid 2 (seen)=750, gid 3 (latin)=550
    WriteU16BE(buf + hmtx_off + 0, 500);
    WriteU16BE(buf + hmtx_off + 4, 300);
    WriteU16BE(buf + hmtx_off + 8, 750);
    WriteU16BE(buf + hmtx_off + 12, 550);

    // OS/2 weight=400
    WriteU16BE(buf + os2_off + 4, 400);

    // cmap: 1 subtable (platform 3, enc 10, format 12)
    WriteU16BE(buf + cmap_off + 2, 1);
    WriteU16BE(buf + cmap_off + 4, 3);
    WriteU16BE(buf + cmap_off + 6, 10);
    WriteU32BE(buf + cmap_off + 8, 12);
    uint32_t sub = cmap_off + 12;
    WriteU16BE(buf + sub, 12);
    WriteU32BE(buf + sub + 12, (uint32_t)cp_count);
    for (int i = 0; i < cp_count; ++i) {
        uint32_t g = sub + 16 + (uint32_t)i * 12;
        uint32_t cp = codepoints[i];
        uint32_t gid = 3;
        if (cp == 0x0627u) gid = 1;
        else if (cp == 0x0633u) gid = 2;
        WriteU32BE(buf + g, cp);
        WriteU32BE(buf + g + 4, cp);
        WriteU32BE(buf + g + 8, gid);
    }

    *out_len = total;
    return buf;
}

static int g_mock_calls = 0;
static int32_t g_last_face_index = 99999;
static void* g_last_driver = (void*)0x1;
static uint32_t g_last_flags = 0;
static int g_last_num_params = -1;
static int g_force_rc = 0;
static int g_stream_close_count = 0;
static uint32_t g_stream_last_seek = 0;
static const uint8_t* g_stream_backing = nullptr;
static uint32_t g_stream_backing_len = 0;

static bool g_allow_arg_deref = true;

static int __cdecl MockOrigOpenFace(
    void* lib,
    const FT_Open_Args_Win64* args,
    int32_t face_index,
    void** aface,
    uint64_t arg5)
{
    (void)lib; (void)aface; (void)arg5;
    ++g_mock_calls;
    g_last_face_index = face_index;
    if (args && g_allow_arg_deref) {
        g_last_driver = args->driver;
        g_last_flags = args->flags;
        g_last_num_params = args->num_params;
    }
    return g_force_rc;
}

static uint32_t MockStreamRead(FT_StreamRec_Win64* st, uint32_t offset, uint8_t* buf, uint32_t count) {
    g_stream_last_seek = offset;
    st->pos = offset;
    if (count == 0 || !buf) return 0;
    if (offset >= g_stream_backing_len) return 0;
    uint32_t n = count;
    if (offset + n > g_stream_backing_len) n = g_stream_backing_len - offset;
    CopyMem(buf, g_stream_backing + offset, n);
    st->pos = offset + n;
    return n;
}

static void MockStreamClose(FT_StreamRec_Win64* st) {
    (void)st;
    ++g_stream_close_count;
}

int wmain(int argc, wchar_t** argv) {
    const uint32_t ar_cps[] = { '0', 'A', 'a', 0x0627u, 0x0628u, 0x0633u, 0x0644u, 0x064Au, 0x064Bu, 0x0651u };
    uint32_t ar_len = 0;
    uint8_t* ar_font = BuildMinimalSfnt(0x00010000u, 1000, ar_cps, 10, &ar_len);
    g_font_regular.data = ar_font;
    g_font_regular.size = ar_len;
    g_font_regular_meta = InspectTtfBytes(ar_font, ar_len);

    const uint32_t lat_cps[] = { '0', 'A', 'a', 'e', 'i', 'n', 'o', 't' };
    uint32_t lat_len = 0;
    uint8_t* lat_font = BuildMinimalSfnt(0x00010000u, 1000, lat_cps, 8, &lat_len);

    const uint32_t cjk_cps[] = { '0', 'A', 'a', 0x4E00u, 0x4E2Du, 0x65E5u, 0x672Cu };
    uint32_t cjk_len = 0;
    uint8_t* cjk_font = BuildMinimalSfnt(0x00010000u, 1000, cjk_cps, 7, &cjk_len);

    const uint32_t pua_cps[] = { '0', 'A', 'a', 0xE000u, 0xE001u, 0xE100u, 0xE800u };
    uint32_t pua_len = 0;
    uint8_t* pua_font = BuildMinimalSfnt(0x00010000u, 1000, pua_cps, 7, &pua_len);

    uint32_t otf_len = 0;
    uint8_t* otf_font = BuildMinimalSfnt(0x4F54544Fu, 1000, ar_cps, 10, &otf_len);

    g_orig_ft_open_face = MockOrigOpenFace;
    void* dummy_face = nullptr;
    int dummy_param = 42;

    // 1. Variable font face_index > 0 -> 0; driver cleared; FT_OPEN_PARAMS preserved
    FT_Open_Args_Win64 a1 = {};
    a1.flags = FT_OPEN_MEMORY | FT_OPEN_DRIVER | FT_OPEN_PARAMS;
    a1.memory_base = lat_font;
    a1.memory_size = (int32_t)lat_len;
    a1.driver = (void*)0x12345678;
    a1.num_params = 1;
    a1.params = &dummy_param;
    int rc = Detour_FT_Open_Face_Internal(nullptr, &a1, (2 << 16) | 0, &dummy_face, 0);
    if (rc != 0 || g_last_face_index != 0 || g_last_driver != nullptr ||
        g_last_flags != (FT_OPEN_MEMORY | FT_OPEN_PARAMS) || g_last_num_params != 1) {
        fprintf(stderr, "FAIL Test 1: rc=%d fi=%d drv=%p flags=%u\n", rc, g_last_face_index, g_last_driver, g_last_flags);
        return 1;
    }

    // 2. Negative metadata query face_index < 0 -> -1
    rc = Detour_FT_Open_Face_Internal(nullptr, &a1, -2, &dummy_face, 0);
    if (rc != 0 || g_last_face_index != -1) {
        fprintf(stderr, "FAIL Test 2: fi=%d\n", g_last_face_index);
        return 2;
    }

    // 3. FT_OPEN_STREAM stream-mem closes stream once on success
    FT_StreamRec_Win64 st_mem = {};
    st_mem.base = lat_font;
    st_mem.size = lat_len;
    st_mem.close = MockStreamClose;
    FT_Open_Args_Win64 a3 = {};
    a3.flags = FT_OPEN_STREAM;
    a3.stream = &st_mem;
    g_stream_close_count = 0;
    rc = Detour_FT_Open_Face_Internal(nullptr, &a3, 0, &dummy_face, 0);
    if (rc != 0 || g_stream_close_count != 1 || st_mem.close != nullptr) {
        fprintf(stderr, "FAIL Test 3: close=%d\n", g_stream_close_count);
        return 3;
    }

    // 4. FT_OPEN_STREAM stream-io: failure restores pos without closing and falls back; success closes once
    FT_StreamRec_Win64 st_io = {};
    st_io.size = lat_len;
    st_io.pos = 123;
    st_io.read = MockStreamRead;
    st_io.close = MockStreamClose;
    g_stream_backing = lat_font;
    g_stream_backing_len = lat_len;
    FT_Open_Args_Win64 a4 = {};
    a4.flags = FT_OPEN_STREAM;
    a4.stream = &st_io;
    g_stream_close_count = 0;
    g_force_rc = 7;
    g_mock_calls = 0;
    rc = Detour_FT_Open_Face_Internal(nullptr, &a4, 0, &dummy_face, 0);
    if (rc != 7 || g_mock_calls != 2 || g_stream_close_count != 0 || st_io.pos != 123 || g_stream_last_seek != 123) {
        fprintf(stderr, "FAIL Test 4a: rc=%d calls=%d close=%d pos=%u\n", rc, g_mock_calls, g_stream_close_count, st_io.pos);
        return 4;
    }
    g_force_rc = 0;
    rc = Detour_FT_Open_Face_Internal(nullptr, &a4, 0, &dummy_face, 0);
    if (rc != 0 || g_stream_close_count != 1) {
        fprintf(stderr, "FAIL Test 4b: rc=%d close=%d\n", rc, g_stream_close_count);
        return 4;
    }

    // 5. SEH catches bogus LTCG-shifted args pointer without crashing
    g_mock_calls = 0;
    g_allow_arg_deref = false;
    rc = Detour_FT_Open_Face_Internal(nullptr, (const FT_Open_Args_Win64*)0xDEADBEEF1234ULL, 0, &dummy_face, 0);
    g_allow_arg_deref = true;
    if (rc != 0 || g_mock_calls != 1) {
        fprintf(stderr, "FAIL Test 5: rc=%d calls=%d\n", rc, g_mock_calls);
        return 5;
    }

    // 6. CJK & PUA icon fonts are NOT swapped
    TtfInspectResult cjk_meta = InspectTtfBytes(cjk_font, cjk_len);
    TtfInspectResult pua_meta = InspectTtfBytes(pua_font, pua_len);
    if (!cjk_meta.is_icon_or_cjk || !pua_meta.is_icon_or_cjk) {
        fprintf(stderr, "FAIL Test 6a: cjk=%d pua=%d\n", (int)cjk_meta.is_icon_or_cjk, (int)pua_meta.is_icon_or_cjk);
        return 6;
    }
    FT_Open_Args_Win64 a_cjk = {};
    a_cjk.flags = FT_OPEN_MEMORY;
    a_cjk.memory_base = cjk_font;
    a_cjk.memory_size = (int32_t)cjk_len;
    a_cjk.driver = (void*)0xABCD;
    Detour_FT_Open_Face_Internal(nullptr, &a_cjk, 0, &dummy_face, 0);
    if (g_last_driver != (void*)0xABCD) {
        fprintf(stderr, "FAIL Test 6b: CJK was swapped!\n");
        return 6;
    }

    // 7. OTF (OTTO) rejected by PatchSfntUnitsPerEm
    if (PatchSfntUnitsPerEm(otf_font, otf_len, 1200) != nullptr) {
        fprintf(stderr, "FAIL Test 7: OTF patched!\n");
        return 7;
    }

    // 8. g_cal_cache stays strictly bounded <= kCalCacheCap (64) across 100 varied metrics
    for (uint32_t i = 0; i < 100; ++i) {
        TtfInspectResult orig_m = { true, true, false, false, 400, 1000, 820 + i, 500 };
        uint16_t out_upm = 0;
        FontBuffer cal = GetCalibratedArabicFont(&g_font_regular, &g_font_regular_meta, orig_m, &out_upm);
        if (!cal.data || cal.size == 0) {
            fprintf(stderr, "FAIL Test 8a\n");
            return 8;
        }
    }
    if (g_cal_cache_count > kCalCacheCap || g_cal_cache_count == 0) {
        fprintf(stderr, "FAIL Test 8b: count=%u\n", g_cal_cache_count);
        return 8;
    }

    // 9. Long path (>270 chars) canonicalized with \\?\ prefix & read by ReadWholeFile
    if (argc >= 2) {
        wchar_t canon[kLongPathCap];
        CanonicalizeLongPathW(argv[1], canon, kLongPathCap);
        if (!HasLongPathPrefixW(canon)) {
            fprintf(stderr, "FAIL Test 9a: missing \\\\?\\ prefix\n");
            return 9;
        }
        uint8_t* lf = nullptr;
        uint32_t lsz = 0;
        if (!ReadWholeFile(argv[1], 1024 * 1024, &lf, &lsz) || lsz != 12) {
            fprintf(stderr, "FAIL Test 9b: lsz=%u\n", lsz);
            return 9;
        }
        HeapFree(GetProcessHeap(), 0, lf);
    }

    // 10. ScanFreeTypeHooksInMemory finds Clang + chained .pdata target in memory
    uint32_t img_sz = 0x5000;
    uint8_t* img = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, img_sz);
    IMAGE_DOS_HEADER* dos = (IMAGE_DOS_HEADER*)img;
    dos->e_magic = IMAGE_DOS_SIGNATURE;
    dos->e_lfanew = 0x80;
    IMAGE_NT_HEADERS64* nt = (IMAGE_NT_HEADERS64*)(img + 0x80);
    nt->Signature = IMAGE_NT_SIGNATURE;
    nt->OptionalHeader.Magic = IMAGE_NT_OPTIONAL_HDR64_MAGIC;
    nt->OptionalHeader.SizeOfImage = img_sz;
    nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXCEPTION].VirtualAddress = 0x4000;
    nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXCEPTION].Size = 4 * sizeof(RuntimeFuncEntry);

    // Caller at 0x1000..0x1080, chained target at 0x2000..0x29C4..0x3388..0x3D4C (7500B total)
    uint8_t clang_caller[] = { 0x48, 0x89, 0xD3, 0x48, 0x85, 0xDB, 0xB8, 0x06, 0x00, 0x00, 0x00, 0xC6, 0x44, 0x24, 0x30, 0x01 };
    CopyMem(img + 0x1000, clang_caller, sizeof(clang_caller));
    int32_t disp = (int32_t)(0x2000 - (0x1050 + 5));
    img[0x1050] = 0xE8;
    CopyMem(img + 0x1051, &disp, 4);

    RuntimeFuncEntry* pdata = (RuntimeFuncEntry*)(img + 0x4000);
    pdata[0] = { 0x1000, 0x1080, 0 };
    pdata[1] = { 0x2000, 0x29C4, 0 };
    pdata[2] = { 0x29C4, 0x3388, 0 };
    pdata[3] = { 0x3388, 0x3D4C, 0 };

    uint32_t out_target = 0;
    uint32_t out_sites[32] = {};
    uint32_t out_count = 0;
    if (!ScanFreeTypeHooksInMemory(img, img_sz, nt, &out_target, out_sites, &out_count) ||
        out_target != 0x2000 || out_count != 1 || out_sites[0] != 0x1050) {
        fprintf(stderr, "FAIL Test 10: target=0x%x count=%u\n", out_target, out_count);
        return 10;
    }

    printf("CPP_HARNESS_ALL_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            harness_cpp = os.path.join(tmp, "test_harness.cpp")
            harness_obj = os.path.join(tmp, "test_harness.obj")
            harness_exe = os.path.join(tmp, "test_harness.exe")
            bat_path = os.path.join(tmp, "build_test.bat")
            with open(harness_cpp, "w", encoding="utf-8") as f:
                f.write(harness_code)

            inc_dir = os.path.dirname(cpp_proxy_path)
            bat = "\r\n".join([
                "@echo off",
                f'call "{vcvars64}" >nul || exit /b 1',
                (
                    f'cl.exe /nologo /O2 /MT /W3 /EHsc /std:c++17 /I"{inc_dir}" '
                    f'"{harness_cpp}" /Fo:"{harness_obj}" /Fe:"{harness_exe}" kernel32.lib || exit /b 1'
                ),
            ]) + "\r\n"
            with open(bat_path, "w", encoding="ascii") as f:
                f.write(bat)

            bres = subprocess.run(["cmd.exe", "/c", bat_path], capture_output=True, text=True, check=False)
            self.assertEqual(bres.returncode, 0, f"Compile failed:\n{bres.stdout}\n{bres.stderr}")

            # إنشاء مسار طويل > 270 حرف للاختبار #9
            deep_dir = os.path.join(tmp, "a" * 80, "b" * 80, "c" * 80)
            os.makedirs(r"\\?\\" + os.path.abspath(deep_dir), exist_ok=True)
            long_file = os.path.join(deep_dir, "long_font_probe.bin")
            with open(r"\\?\\" + os.path.abspath(long_file), "wb") as f:
                f.write(b"LONGPATH_OK!")
            self.assertGreater(len(os.path.abspath(long_file)), 270)

            rres = subprocess.run([harness_exe, long_file], capture_output=True, text=True, check=False)
            self.assertEqual(rres.returncode, 0, f"Harness failed:\n{rres.stdout}\n{rres.stderr}")
            self.assertIn("CPP_HARNESS_ALL_OK", rres.stdout)


if __name__ == "__main__":
    unittest.main()
