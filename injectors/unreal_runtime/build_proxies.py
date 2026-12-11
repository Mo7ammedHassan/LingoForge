# -*- coding: utf-8 -*-
"""مولد وباني مكتبات الوكيل الأصلية (version.dll / winhttp.dll / dwmapi.dll x64) لـ Unreal Runtime Font Proxy."""

import os
import struct
import subprocess
import tempfile
from typing import List, Optional, Tuple


RUNTIME_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_X64_DIR = os.path.join(RUNTIME_DIR, "x64")
CPP_SOURCE = os.path.join(RUNTIME_DIR, "unreal_font_proxy.cpp")

VCVARS64_CANDIDATES = [
    r"C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat",
    r"C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvars64.bat",
    r"C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Auxiliary\Build\vcvars64.bat",
    r"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat",
]


def find_vcvars64() -> str:
    for p in VCVARS64_CANDIDATES:
        if os.path.isfile(p):
            return p
    raise FileNotFoundError("Could not find vcvars64.bat for Visual Studio 2022.")


def read_system_dll_exports(
    dll_path: str,
    include_noname: bool = False,
) -> List[Tuple[int, int, Optional[str]]]:
    """قراءة جدول التصديرات الكامل (index, ordinal, name_or_None) لملف DLL من System32."""
    with open(dll_path, "rb") as f:
        data = f.read()

    pe = struct.unpack_from("<I", data, 0x3C)[0]
    ns = struct.unpack_from("<H", data, pe + 6)[0]
    osize = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)
    erva, _esz = struct.unpack_from("<II", data, dd)

    secs = []
    for i in range(ns):
        s = opt + osize + i * 40
        vs, vr, rs, rp = struct.unpack_from("<IIII", data, s + 8)
        secs.append((vr, max(vs, rs), rp))

    def r2o(r: int) -> Optional[int]:
        for vr, sz, rp in secs:
            if vr <= r < vr + sz:
                return rp + (r - vr)
        return None

    eo = r2o(erva)
    if eo is None:
        raise ValueError(f"Missing export directory in {dll_path}")

    ord_base, nfuncs, nnames, addr_f, addr_n, addr_o = struct.unpack_from("<IIIIII", data, eo + 16)
    fo = r2o(addr_f)
    no = r2o(addr_n)
    oo = r2o(addr_o)
    if fo is None or no is None or oo is None:
        raise ValueError(f"Invalid export table RVAs in {dll_path}")

    names_by_idx = {}
    for i in range(nnames):
        nrva = struct.unpack_from("<I", data, no + i * 4)[0]
        oidx = struct.unpack_from("<H", data, oo + i * 2)[0]
        ns_o = r2o(nrva)
        if ns_o is not None:
            end = data.find(b"\x00", ns_o)
            names_by_idx[oidx] = data[ns_o:end].decode("ascii", "ignore")

    exports: List[Tuple[int, int, Optional[str]]] = []
    for idx in range(nfuncs):
        frva = struct.unpack_from("<I", data, fo + idx * 4)[0]
        if frva == 0:
            continue
        exp_name = names_by_idx.get(idx)
        if exp_name is None and not include_noname:
            continue
        exports.append((len(exports), ord_base + idx, exp_name))
    return exports


def generate_proxy_sources(
    dll_name: str,
    exports: List[Tuple[int, int, Optional[str]]],
    work_dir: str,
) -> Tuple[str, str, str]:
    """توليد ملفات .inc و .asm و .def لمكتبة وكيلة x64."""
    stem = os.path.splitext(dll_name)[0]
    inc_path = os.path.join(work_dir, f"{stem}_exports.inc")
    asm_path = os.path.join(work_dir, f"{stem}_stubs.asm")
    def_path = os.path.join(work_dir, f"{stem}.def")

    inc_lines = [
        f'#define PROXY_DLL_NAME L"{dll_name}"',
        f"#define PROXY_EXPORT_COUNT {len(exports)}u",
        "static const ProxyExportMeta kProxyExports[PROXY_EXPORT_COUNT] = {",
    ]
    for _idx, ord_num, name in exports:
        if name:
            inc_lines.append(f'    {{ "{name}", 0u }},')
        else:
            inc_lines.append(f"    {{ nullptr, {ord_num}u }},")
    inc_lines.append("};")
    with open(inc_path, "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(inc_lines) + "\n")

    asm_lines = [
        "EXTERN g_real_procs:QWORD",
        "EXTERN ResolveRealProc:PROC",
        "",
        ".code",
        "",
        "PUBLIC ProxyDispatchSlow",
        "ProxyDispatchSlow PROC FRAME",
        "    push rcx",
        "    .pushreg rcx",
        "    push rdx",
        "    .pushreg rdx",
        "    push r8",
        "    .pushreg r8",
        "    push r9",
        "    .pushreg r9",
        "    sub rsp, 68h",
        "    .allocstack 68h",
        "    .endprolog",
        "",
        "    movdqu XMMWORD PTR [rsp + 20h], xmm0",
        "    movdqu XMMWORD PTR [rsp + 30h], xmm1",
        "    movdqu XMMWORD PTR [rsp + 40h], xmm2",
        "    movdqu XMMWORD PTR [rsp + 50h], xmm3",
        "",
        "    mov ecx, r11d",
        "    call ResolveRealProc",
        "",
        "    movdqu xmm0, XMMWORD PTR [rsp + 20h]",
        "    movdqu xmm1, XMMWORD PTR [rsp + 30h]",
        "    movdqu xmm2, XMMWORD PTR [rsp + 40h]",
        "    movdqu xmm3, XMMWORD PTR [rsp + 50h]",
        "",
        "    test rax, rax",
        "    jz return_zero",
        "    add rsp, 68h",
        "    pop r9",
        "    pop r8",
        "    pop rdx",
        "    pop rcx",
        "    jmp rax",
        "return_zero:",
        "    xor eax, eax",
        "    add rsp, 68h",
        "    pop r9",
        "    pop r8",
        "    pop rdx",
        "    pop rcx",
        "    ret",
        "ProxyDispatchSlow ENDP",
        "",
        "ProxyDispatchCommon PROC",
        "    lea r10, g_real_procs",
        "    mov r11d, eax",
        "    mov rax, QWORD PTR [r10 + r11*8]",
        "    test rax, rax",
        "    jz ProxyDispatchSlow",
        "    jmp rax",
        "ProxyDispatchCommon ENDP",
        "",
    ]
    for idx, _ord_num, _name in exports:
        asm_lines.append(f"PUBLIC ProxyStub_{idx}")
        asm_lines.append(f"ProxyStub_{idx} PROC")
        if idx == 0:
            asm_lines.append("    xor eax, eax")
        else:
            asm_lines.append(f"    mov eax, {idx}")
        asm_lines.append("    jmp ProxyDispatchCommon")
        asm_lines.append(f"ProxyStub_{idx} ENDP")
    asm_lines.append("")
    asm_lines.append("END")
    with open(asm_path, "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(asm_lines) + "\n")

    def_lines = [f"LIBRARY {stem}", "EXPORTS"]
    for idx, ord_num, name in exports:
        if name:
            priv = " PRIVATE" if name in ("DllCanUnloadNow", "DllGetClassObject") else ""
            def_lines.append(f"    {name}=ProxyStub_{idx}{priv}")
        else:
            def_lines.append(f"    ProxyStub_{idx} @{ord_num} NONAME")
    with open(def_path, "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(def_lines) + "\n")

    return inc_path, asm_path, def_path


def inspect_built_dll(dll_path: str) -> Tuple[List[str], int, int]:
    """التحقق من استيرادات وتصديرات ملف DLL المبني."""
    with open(dll_path, "rb") as f:
        data = f.read()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    ns = struct.unpack_from("<H", data, pe + 6)[0]
    osize = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)
    erva, _ = struct.unpack_from("<II", data, dd)
    irva, _ = struct.unpack_from("<II", data, dd + 8)

    secs = []
    for i in range(ns):
        s = opt + osize + i * 40
        vs, vr, rs, rp = struct.unpack_from("<IIII", data, s + 8)
        secs.append((vr, max(vs, rs), rp))

    def r2o(r: int) -> Optional[int]:
        for vr, sz, rp in secs:
            if vr <= r < vr + sz:
                return rp + (r - vr)
        return None

    eo = r2o(erva)
    _ob, nfuncs, nnames = struct.unpack_from("<III", data, eo + 16)

    imports: List[str] = []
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

    return imports, nfuncs, nnames


def build_proxy_dll(dll_name: str, vcvars64: str) -> str:
    sys_dll = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", dll_name)
    exports = read_system_dll_exports(sys_dll)
    os.makedirs(OUT_X64_DIR, exist_ok=True)
    out_dll = os.path.join(OUT_X64_DIR, dll_name)

    with tempfile.TemporaryDirectory(prefix=f"ue_proxy_{dll_name}_") as work_dir:
        inc_path, asm_path, def_path = generate_proxy_sources(dll_name, exports, work_dir)
        inc_basename = os.path.basename(inc_path)
        stem = os.path.splitext(dll_name)[0]
        stubs_obj = os.path.join(work_dir, "stubs.obj")
        cpp_obj = os.path.join(work_dir, "proxy.obj")
        implib_path = os.path.join(work_dir, f"{stem}.lib")
        bat_path = os.path.join(work_dir, "build.bat")

        bat_content = "\r\n".join([
            "@echo off",
            f'call "{vcvars64}" >nul || exit /b 1',
            f'ml64.exe /nologo /c /Fo"{stubs_obj}" "{asm_path}" || exit /b 1',
            (
                f'cl.exe /nologo /O2 /MT /DNDEBUG /GS- /EHsc /std:c++17 '
                f'/I"{work_dir}" /DPROXY_EXPORTS_INC=\\"{inc_basename}\\" '
                f'/c "{CPP_SOURCE}" /Fo"{cpp_obj}" || exit /b 1'
            ),
            (
                f'link.exe /nologo /DLL /OUT:"{out_dll}" /DEF:"{def_path}" '
                f'/IMPLIB:"{implib_path}" '
                f'/SUBSYSTEM:WINDOWS /MACHINE:X64 /OPT:REF /OPT:ICF '
                f'"{cpp_obj}" "{stubs_obj}" kernel32.lib || exit /b 1'
            ),
        ]) + "\r\n"

        with open(bat_path, "w", encoding="ascii") as f:
            f.write(bat_content)

        res = subprocess.run(
            ["cmd.exe", "/c", bat_path],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"Failed building {dll_name} (code {res.returncode}):\n"
                f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
            )

    imports, nfuncs, nnames = inspect_built_dll(out_dll)
    print(f"Built {out_dll} ({os.path.getsize(out_dll)} bytes): imports={imports}, exports={nfuncs} (named={nnames})")
    return out_dll


def main() -> None:
    vcvars64 = find_vcvars64()
    for dll_name in ("version.dll", "winhttp.dll", "dwmapi.dll"):
        build_proxy_dll(dll_name, vcvars64)


if __name__ == "__main__":
    main()
