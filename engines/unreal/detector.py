# -*- coding: utf-8 -*-
"""كاشف محرك Unreal Engine (UE4 / UE5) ومعماريته وهيكلة مجلدات Content / Paks / IoStore."""

from dataclasses import dataclass, field
import json
import os
import re
import struct
from typing import List, Optional, Tuple

from core.models import EngineInfo
from engines.unity.detector import read_pe_architecture
from engines.unreal.pak_parser import parse_pak_header_and_entries, read_pak_footer_version


SHIPPING_EXE_RE = re.compile(r"-(?:Win64|Win32|WinGDK|WinArm64)-Shipping\.exe$", re.IGNORECASE)
NON_SHIPPING_PLATFORM_EXE_RE = re.compile(
    r"-(?:Win64|Win32|WinGDK|WinArm64)-(?:Shipping|Test|DebugGame|Debug)\.exe$",
    re.IGNORECASE,
)
IGNORED_EXE_TOKENS = (
    "crashreport",
    "unrealcefsubprocess",
    "unins",
    "ue3redist",
    "ueprereqsetup",
    "ue4prereqsetup",
    "prereqsetup",
    "epicwebhelper",
    "shadercompileworker",
    "unrealpak",
    "bootstrappackagedgame",
)
IGNORED_SCAN_DIRS = {".arabic_translator", ".git", "__pycache__", "saved", "intermediate"}


@dataclass
class UnrealLayout:
    """بنية مجلدات وملفات Unreal Engine المكتشفة."""

    game_dir: str
    is_unreal: bool = False
    is_ue3: bool = False
    project_name: Optional[str] = None
    uproject_path: Optional[str] = None
    exe_path: Optional[str] = None
    content_dir: Optional[str] = None
    paks_dir: Optional[str] = None
    config_dir: Optional[str] = None
    ue3_cooked_dir: Optional[str] = None
    pak_files: List[str] = field(default_factory=list)
    sig_files: List[str] = field(default_factory=list)
    utoc_files: List[str] = field(default_factory=list)
    ucas_files: List[str] = field(default_factory=list)
    locres_files: List[str] = field(default_factory=list)
    locmeta_files: List[str] = field(default_factory=list)
    text_data_files: List[str] = field(default_factory=list)
    has_engine_binaries: bool = False
    has_ue4_binary_hint: bool = False
    has_ue5_binary_hint: bool = False
    has_ue3_redist: bool = False
    ue3_upk_count: int = 0
    ue3_int_count: int = 0
    ue_major: Optional[int] = None
    ue_version_hint: str = "UE4/UE5"


def resolve_unreal_game_root(path_in_game: str) -> str:
    """تحديد الجذر الرئيسي للعبة Unreal انطلاقاً من ملف أو مجلد داخلها."""
    cur = os.path.abspath(path_in_game)
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)

    ancestors: List[str] = []
    probe = cur
    for _ in range(6):
        ancestors.append(probe)
        parent = os.path.dirname(probe)
        if not parent or parent == probe:
            break
        probe = parent

    # 1. الأولوية القصوى لجذر المحرك (Engine/) ثم (.uproject)، حتى لا يحجب .arabic_translator متداخل الجذر الحقيقي
    for anc in ancestors:
        if os.path.isdir(os.path.join(anc, "Engine")):
            return anc
    for anc in ancestors:
        try:
            entries = os.listdir(anc)
        except OSError:
            continue
        if any(e.lower().endswith(".uproject") for e in entries):
            return anc
    for anc in ancestors:
        if os.path.isdir(os.path.join(anc, ".arabic_translator")):
            return anc
    for anc in ancestors:
        if os.path.basename(anc).lower() in ("win64", "win32", "wingdk", "winarm64", "binaries"):
            continue
        try:
            entries = os.listdir(anc)
        except OSError:
            continue
        if any(SHIPPING_EXE_RE.search(e) for e in entries):
            return anc

    # 2. الرجوع إلى أب Content أو أب مجلد .pak
    for anc in ancestors:
        if os.path.basename(anc).lower() == "content":
            proj_dir = os.path.dirname(anc)
            return proj_dir if proj_dir else anc
    return cur


def _read_uproject_ue_major(uproject_path: str) -> Tuple[Optional[int], Optional[str]]:
    """استخراج رقم إصدار المحرك واسم المشروع من ملف .uproject إن كان نصياً."""
    proj_name = os.path.splitext(os.path.basename(uproject_path))[0]
    try:
        with open(uproject_path, "r", encoding="utf-8-sig", errors="replace") as f:
            data = json.load(f)
        assoc = str(data.get("EngineAssociation") or "").strip()
        if assoc.startswith("5"):
            return 5, proj_name
        if assoc.startswith("4"):
            return 4, proj_name
    except Exception:
        pass
    return None, proj_name


def read_pe_version_major_minor(exe_path: Optional[str]) -> Optional[Tuple[int, int]]:
    """قراءة رقم الإصدار الرئيسي والفرعي (مثل (4, 17)) من VS_FIXEDFILEINFO في ملف PE التنفيذي."""
    if not exe_path or not os.path.isfile(exe_path):
        return None
    try:
        file_size = os.path.getsize(exe_path)
        if file_size < 0x100:
            return None
        with open(exe_path, "rb") as f:
            head = f.read(min(file_size, 4096))
            if head[:2] != b"MZ":
                return None
            pe_off = struct.unpack_from("<I", head, 0x3C)[0]
            if pe_off + 24 > len(head) or head[pe_off : pe_off + 4] != b"PE\x00\x00":
                return None
            num_sec = struct.unpack_from("<H", head, pe_off + 6)[0]
            opt_sz = struct.unpack_from("<H", head, pe_off + 20)[0]
            sec_off = pe_off + 24 + opt_sz
            if sec_off + num_sec * 40 > len(head):
                f.seek(0)
                head = f.read(min(file_size, sec_off + num_sec * 40 + 40))
            for i in range(num_sec):
                s = sec_off + i * 40
                if s + 40 > len(head):
                    break
                sec_name = head[s : s + 8].split(b"\x00", 1)[0].decode("ascii", "ignore").lower()
                if sec_name != ".rsrc":
                    continue
                _vsize, _vrva, rsize, rptr = struct.unpack_from("<IIII", head, s + 8)
                if rsize <= 0 or rptr <= 0:
                    continue
                f.seek(rptr)
                rsrc_blob = f.read(min(rsize, 1024 * 1024))
                sig_pos = rsrc_blob.find(b"\xbd\x04\xef\xfe")
                if sig_pos != -1 and sig_pos + 20 <= len(rsrc_blob):
                    file_ver_ms = struct.unpack_from("<I", rsrc_blob, sig_pos + 8)[0]
                    ver_major = (file_ver_ms >> 16) & 0xFFFF
                    ver_minor = file_ver_ms & 0xFFFF
                    if ver_major in (4, 5):
                        return ver_major, ver_minor
                    prod_ver_ms = struct.unpack_from("<I", rsrc_blob, sig_pos + 16)[0]
                    prod_major = (prod_ver_ms >> 16) & 0xFFFF
                    prod_minor = prod_ver_ms & 0xFFFF
                    if prod_major in (4, 5):
                        return prod_major, prod_minor
                break
    except OSError:
        return None
    return None


def _read_pe_version_major(exe_path: Optional[str]) -> Optional[int]:
    """قراءة رقم الإصدار الرئيسي (4 أو 5) من VS_FIXEDFILEINFO في ملف PE التنفيذي."""
    ver = read_pe_version_major_minor(exe_path)
    return ver[0] if ver is not None else None


def resolve_pak_project_prefix(
    game_dir: str,
    proj_name: Optional[str],
    layout: Optional[UnrealLayout] = None,
) -> str:
    """تحديد بادئة '<ProjectName>/' لمسارات حزم التعديل عند اختيار جذر اللعبة أو مجلد المشروع الفرعي."""
    clean_proj = (proj_name or "").strip().strip("/\\")
    if not clean_proj:
        return ""
    if os.path.isdir(os.path.join(game_dir, clean_proj, "Content")):
        return f"{clean_proj}/"
    if os.path.isdir(os.path.join(game_dir, "Content")):
        abs_dir = os.path.abspath(game_dir)
        parent_dir = os.path.dirname(abs_dir)
        if os.path.basename(abs_dir).lower() == clean_proj.lower():
            if os.path.isdir(os.path.join(parent_dir, "Engine")):
                return f"{clean_proj}/"
            if layout is not None and layout.pak_files:
                proj_low_prefix = f"{clean_proj.lower()}/"
                for pak_p in layout.pak_files[:2]:
                    try:
                        pinfo = parse_pak_header_and_entries(
                            pak_p, auto_resolve_key=True, exe_path=layout.exe_path
                        )
                    except Exception:
                        pinfo = None
                    if pinfo is None:
                        continue
                    if pinfo.mount_point == "../../../" or any(
                        e.path.replace("\\", "/").lstrip("/").lower().startswith(proj_low_prefix)
                        for e in pinfo.entries[:50]
                    ):
                        return f"{clean_proj}/"
                    break
        return ""
    return f"{clean_proj}/"


def _detect_ue_major_from_pe_or_paks(
    exe_path: Optional[str],
    pak_files: List[str],
    pak_version: Optional[int],
) -> Optional[int]:
    """تمييز UE5 مقابل UE4 في الألعاب الأحادية (non-IoStore) عبر ترويسة الموارد أو لاحقة -Windows.pak."""
    pe_major = _read_pe_version_major(exe_path)
    if pe_major in (4, 5):
        return pe_major
    pak_names = [os.path.basename(p).lower() for p in pak_files]
    if any(n.endswith("-windowsnoeditor.pak") for n in pak_names):
        return 4
    if any(n.endswith("-windows.pak") for n in pak_names) and (pak_version is None or pak_version >= 11):
        return 5
    return None


def find_unreal_layout(game_dir: str) -> UnrealLayout:
    """مسح مجلد اللعبة لاكتشاف مؤشرات Unreal Engine ومسارات Content/Paks/Localization."""
    abs_dir = os.path.abspath(game_dir)
    layout = UnrealLayout(game_dir=abs_dir)
    if not os.path.isdir(abs_dir):
        return layout

    if os.path.isdir(os.path.join(abs_dir, "Engine", "Binaries")):
        layout.has_engine_binaries = True

    shipping_exes: List[str] = []
    project_bin_exes: List[str] = []
    other_exes: List[str] = []
    best_content_score: Tuple[int, int, str] = (-1, 99, "")
    fallback_paks_dir: Optional[str] = None
    fallback_pak_files: List[str] = []
    fallback_sig_files: List[str] = []
    fallback_utoc_files: List[str] = []
    fallback_ucas_files: List[str] = []
    has_ue3_engine_tree = False
    ue3_core_u_count = 0

    for root, dirs, files in os.walk(abs_dir):
        rel = os.path.relpath(root, abs_dir)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = [
            d for d in sorted(dirs)
            if d.lower() not in IGNORED_SCAN_DIRS and depth < 6
        ]

        low_root = root.replace("\\", "/").lower()
        base_dir = os.path.basename(root).lower()
        rel_parts = [] if rel == "." else [p.lower() for p in rel.replace("\\", "/").split("/") if p]
        in_engine_tree = bool(rel_parts and rel_parts[0] == "engine")
        in_mods_dir = "~mods" in rel_parts
        is_project_binaries_platform_dir = (
            (not in_engine_tree)
            and len(rel_parts) >= 2
            and rel_parts[-2] == "binaries"
            and rel_parts[-1] in ("win64", "win32", "wingdk", "winarm64")
        )

        if base_dir == "binaries" and os.path.basename(os.path.dirname(root)).lower() == "engine":
            layout.has_engine_binaries = True

        if base_dir == "content" and not in_engine_tree:
            parent_dir = os.path.dirname(root)
            parent_name = os.path.basename(parent_dir)
            has_paks_child = os.path.isdir(os.path.join(root, "Paks"))
            has_cfg_or_bin = (
                os.path.isdir(os.path.join(parent_dir, "Config"))
                or os.path.isdir(os.path.join(parent_dir, "Binaries"))
            )
            c_score = (
                (4 if has_paks_child else 0)
                + (2 if has_cfg_or_bin else 0)
                + (1 if os.path.abspath(parent_dir) != abs_dir else 0),
                -depth,
                root.lower(),
            )
            if layout.content_dir is None or c_score > best_content_score:
                best_content_score = c_score
                layout.content_dir = root
                if os.path.abspath(parent_dir) != abs_dir:
                    layout.project_name = parent_name
                cfg_candidate = os.path.join(parent_dir, "Config")
                layout.config_dir = cfg_candidate if os.path.isdir(cfg_candidate) else None

        if base_dir == "paks" and not in_mods_dir:
            if not in_engine_tree and layout.paks_dir is None:
                layout.paks_dir = root
            elif in_engine_tree and fallback_paks_dir is None:
                fallback_paks_dir = root

        if base_dir == "config" and not in_engine_tree and layout.config_dir is None:
            if depth <= 2:
                layout.config_dir = root

        if in_engine_tree and base_dir in ("config", "localization", "shaders"):
            has_ue3_engine_tree = True

        in_cooked_pc_dir = (not in_engine_tree) and base_dir in ("cookedpc", "cookedpcconsole")
        if in_cooked_pc_dir and layout.ue3_cooked_dir is None:
            layout.ue3_cooked_dir = root
            parent_dir = os.path.dirname(root)
            if not layout.project_name and os.path.abspath(parent_dir) != abs_dir:
                layout.project_name = os.path.basename(parent_dir)
            if layout.config_dir is None:
                cfg_candidate = os.path.join(parent_dir, "Config")
                if os.path.isdir(cfg_candidate):
                    layout.config_dir = cfg_candidate

        for fname in sorted(files):
            low = fname.lower()
            full = os.path.join(root, fname)

            if low.endswith(".uproject") and layout.uproject_path is None:
                layout.uproject_path = full
            elif low.endswith(".exe"):
                if "ue3redist" in low:
                    layout.has_ue3_redist = True
                if any(tok in low for tok in IGNORED_EXE_TOKENS):
                    continue
                if SHIPPING_EXE_RE.search(fname) and not in_engine_tree:
                    shipping_exes.append(full)
                elif is_project_binaries_platform_dir:
                    project_bin_exes.append(full)
                elif depth <= 1:
                    other_exes.append(full)
                if low.startswith("ue4"):
                    layout.has_ue4_binary_hint = True
                elif low.startswith("unrealgame") or low.startswith("unrealeditor"):
                    layout.has_ue5_binary_hint = True
            elif low.endswith(".dll"):
                if low.startswith("ue4-") or low.startswith("ue4editor-"):
                    layout.has_ue4_binary_hint = True
                elif low.startswith("unrealeditor-") or low.startswith("unrealgame-"):
                    layout.has_ue5_binary_hint = True
            elif low.endswith(".pak"):
                if not in_mods_dir and low != "z_arabicl10n_p.pak":
                    if in_engine_tree:
                        fallback_pak_files.append(full)
                    else:
                        layout.pak_files.append(full)
            elif low.endswith(".sig"):
                if not in_mods_dir and not low.startswith("z_arabicl10n_p."):
                    if in_engine_tree:
                        fallback_sig_files.append(full)
                    else:
                        layout.sig_files.append(full)
            elif low.endswith(".utoc"):
                if not in_mods_dir and not low.startswith("z_arabicl10n_p."):
                    if in_engine_tree:
                        fallback_utoc_files.append(full)
                    else:
                        layout.utoc_files.append(full)
            elif low.endswith(".ucas"):
                if not in_mods_dir and not low.startswith("z_arabicl10n_p."):
                    if in_engine_tree:
                        fallback_ucas_files.append(full)
                    else:
                        layout.ucas_files.append(full)
            elif low.endswith(".locres"):
                if "/localization/arabicoverride" not in low_root and not low.startswith("arabicoverride"):
                    layout.locres_files.append(full)
            elif low.endswith(".locmeta"):
                if "/localization/arabicoverride" not in low_root and not low.startswith("arabicoverride"):
                    layout.locmeta_files.append(full)
            elif in_cooked_pc_dir and low.endswith((".upk", ".xxx")):
                layout.ue3_upk_count += 1
            elif in_cooked_pc_dir and low in ("core.u", "engine.u", "gfxui.u", "gameframework.u"):
                ue3_core_u_count += 1
            elif (not in_engine_tree) and low.endswith(".upk"):
                layout.ue3_upk_count += 1
            elif low.endswith(".int") and "localization" in rel_parts:
                layout.ue3_int_count += 1
            elif low.endswith((".csv", ".tsv", ".json", ".po", ".ini", ".txt", ".yaml", ".yml")):
                if any(
                    tok in low_root
                    for tok in ("localization", "language", "locale", "dialog", "subtitle", "strings", "/text", "/data")
                ) and not (
                    low.startswith(("default", "base", "compat", "engine", "manifest", "assetregistry"))
                    or low in ("backup_manifest.json", "arabic_font_log.txt", "arabic_translator_log.txt")
                ):
                    layout.text_data_files.append(full)

    if shipping_exes:
        layout.exe_path = shipping_exes[0]
        if not layout.project_name:
            layout.project_name = SHIPPING_EXE_RE.sub("", os.path.basename(layout.exe_path))
    elif project_bin_exes:
        proj_low = (layout.project_name or "").lower()

        def _bin_exe_rank(p: str) -> Tuple[int, int, int, str]:
            stem = os.path.splitext(
                NON_SHIPPING_PLATFORM_EXE_RE.sub("", os.path.basename(p))
            )[0].lower()
            try:
                fsize = os.path.getsize(p)
            except OSError:
                fsize = 0
            is_launcher = 1 if stem.endswith("launcher") else 0
            return (0 if proj_low and stem == proj_low else 1, is_launcher, -fsize, p.lower())

        project_bin_exes.sort(key=_bin_exe_rank)
        layout.exe_path = project_bin_exes[0]
        if not layout.project_name:
            layout.project_name = os.path.splitext(
                NON_SHIPPING_PLATFORM_EXE_RE.sub("", os.path.basename(layout.exe_path))
            )[0]
    elif other_exes:
        layout.exe_path = other_exes[0]
        if not layout.project_name:
            layout.project_name = os.path.splitext(os.path.basename(layout.exe_path))[0]

    uproj_major: Optional[int] = None
    if layout.uproject_path:
        uproj_major, uproj_name = _read_uproject_ue_major(layout.uproject_path)
        if uproj_name:
            layout.project_name = uproj_name

    if not layout.pak_files and not layout.utoc_files:
        layout.pak_files.extend(fallback_pak_files)
        layout.sig_files.extend(fallback_sig_files)
        layout.utoc_files.extend(fallback_utoc_files)
        layout.ucas_files.extend(fallback_ucas_files)

    # التحقق من مؤشرات Unreal Engine الفعلية
    layout.is_unreal = bool(
        layout.uproject_path
        or layout.has_engine_binaries
        or shipping_exes
        or layout.pak_files
        or layout.utoc_files
        or layout.ucas_files
        or layout.locres_files
    )

    if not layout.is_unreal:
        has_cooked_ue3 = bool(layout.ue3_cooked_dir) and (
            layout.ue3_upk_count > 0 or ue3_core_u_count > 0
        )
        has_upk_signals = layout.ue3_upk_count > 0 and (
            layout.has_ue3_redist or has_ue3_engine_tree or layout.ue3_int_count > 0
        )
        has_redist_signals = layout.has_ue3_redist and (
            layout.ue3_int_count > 0 or has_ue3_engine_tree
        )
        layout.is_ue3 = bool(has_cooked_ue3 or has_upk_signals or has_redist_signals)
        if layout.is_ue3:
            layout.ue_major = 3
            layout.ue_version_hint = "UE3 (CookedPC / UPK)"
        return layout

    # تحديد UE4 مقابل UE5
    pak_version: Optional[int] = None
    for p in layout.pak_files[:3]:
        pak_ver = read_pak_footer_version(p)
        if pak_ver is not None:
            pak_version = pak_ver
            break

    has_iostore = bool(layout.utoc_files or layout.ucas_files)
    monolithic_major = _detect_ue_major_from_pe_or_paks(
        layout.exe_path, layout.pak_files, pak_version
    )
    if uproj_major is not None:
        layout.ue_major = uproj_major
        layout.ue_version_hint = f"UE{uproj_major}"
    elif layout.has_ue5_binary_hint or (has_iostore and not layout.has_ue4_binary_hint) or monolithic_major == 5:
        layout.ue_major = 5
        layout.ue_version_hint = "UE5 (IoStore)" if has_iostore else "UE5"
    elif layout.has_ue4_binary_hint or (pak_version is not None and pak_version <= 9 and not has_iostore) or monolithic_major == 4:
        layout.ue_major = 4
        layout.ue_version_hint = f"UE4 (Pak v{pak_version})" if pak_version else "UE4"
    elif pak_version is not None and pak_version >= 10:
        layout.ue_version_hint = f"UE4.25+ / UE5 (Pak v{pak_version})"
    else:
        layout.ue_version_hint = "UE4/UE5"

    if layout.paks_dir is None:
        if layout.pak_files:
            layout.paks_dir = os.path.dirname(layout.pak_files[0])
        elif fallback_paks_dir is not None:
            layout.paks_dir = fallback_paks_dir
    if layout.content_dir is None and layout.paks_dir:
        parent = os.path.dirname(layout.paks_dir)
        if os.path.basename(parent).lower() == "content":
            layout.content_dir = parent

    return layout


def _resolve_unreal_arch(layout: UnrealLayout) -> str:
    """تحديد معمارية اللعبة من ملف التشغيل التنفيذي أو مساره."""
    arch = read_pe_architecture(layout.exe_path) if layout.exe_path else "unknown"
    if arch == "unknown" and layout.exe_path:
        low_exe = os.path.basename(layout.exe_path).lower()
        low_path = layout.exe_path.replace("\\", "/").lower()
        if "winarm64" in low_exe or "/winarm64/" in low_path:
            arch = "arm64"
        elif "win64" in low_exe or "/win64/" in low_path:
            arch = "x64"
        elif "win32" in low_exe or "/win32/" in low_path:
            arch = "x86"
    if arch == "unknown" and (layout.pak_files or layout.locres_files or layout.uproject_path):
        arch = "x64"
    return arch


class UnrealDetector:
    """يكتشف ألعاب ومشاريع Unreal Engine (UE4 / UE5) ومعماريتها بدون تعديل أي ملف."""

    def detect(self, game_dir: str) -> EngineInfo:
        abs_dir = os.path.abspath(game_dir)
        if not os.path.isdir(abs_dir):
            return EngineInfo(
                engine_name="Unreal Engine",
                supported=False,
                game_dir=abs_dir,
                unsupported_reason=f"المجلد غير موجود: {abs_dir}",
            )

        layout = find_unreal_layout(abs_dir)
        if not layout.is_unreal:
            if layout.is_ue3:
                return EngineInfo(
                    engine_name="Unreal Engine 3",
                    supported=False,
                    game_dir=abs_dir,
                    architecture=_resolve_unreal_arch(layout),
                    scripting_backend=layout.ue_version_hint,
                    exe_path=layout.exe_path,
                    data_dir=layout.ue3_cooked_dir or layout.content_dir or abs_dir,
                    unsupported_reason=(
                        "تم اكتشاف لعبة بمحرك Unreal Engine 3 (UE3)؛ "
                        "تدعم الأداة حالياً Unreal Engine 4 و 5 فقط (.pak / IoStore / .locres) "
                        "ولا تدعم حزم UE3 (.upk / .int / Scaleform GFx)."
                    ),
                )
            return EngineInfo(
                engine_name="Unreal Engine",
                supported=False,
                game_dir=abs_dir,
                unsupported_reason=(
                    "لم يُعثر على مؤشرات Unreal Engine (*.uproject أو Engine/Binaries أو "
                    "*-Shipping.exe أو Content/Paks/*.pak أو ملفات .locres)."
                ),
            )

        arch = _resolve_unreal_arch(layout)

        return EngineInfo(
            engine_name="Unreal Engine",
            supported=True,
            game_dir=abs_dir,
            architecture=arch,
            scripting_backend=layout.ue_version_hint,
            exe_path=layout.exe_path,
            data_dir=layout.content_dir or abs_dir,
            # محرك Unreal Engine 4/5 يدعم HarfBuzz/ICU وتشكيل العربية أصلاً عند توفر خط عربي
            requires_arabic_shaping=False,
        )
