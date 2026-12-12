# -*- coding: utf-8 -*-
"""كاشف محرك Ren'Py (6.99 / 7.x / 8.x) وتحديد الإصدار ومعمارية التشغيل ودعم HarfBuzz."""

import os
import re
from typing import List, Optional, Tuple

from core.models import EngineInfo
from engines.unity.detector import read_pe_architecture


_IGNORED_EXE_TOKENS = ("crashhandler", "unins", "python", "zsync")
_VERSION_TUPLE_RE = re.compile(r"version_tuple\s*=\s*(?:VersionTuple)?\s*\(([^)]+)\)")
_VERSION_STR_RE = re.compile(r"(?:Ren'Py|version\s*=)\s*['\"]?(\d+\.\d+\.\d+(?:\.\d+)?)", re.IGNORECASE)


def _dir_has_renpy_files(game_sub_dir: str, max_depth: int = 3) -> bool:
    if not os.path.isdir(game_sub_dir):
        return False
    base_depth = game_sub_dir.rstrip("\\/").count(os.sep)
    for root, dirs, files in os.walk(game_sub_dir):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "cache", "saves")]
        cur_depth = root.rstrip("\\/").count(os.sep) - base_depth
        if cur_depth > max_depth:
            dirs[:] = []
            continue
        for fname in files:
            if fname.lower().endswith((".rpy", ".rpyc", ".rpa", ".rpym", ".rpymc")):
                return True
    return False


def _is_renpy_root(candidate_dir: str) -> bool:
    """التحقق مما إذا كان المجلد يمثّل جذراً حقيقياً للعبة أو مشروع Ren'Py."""
    game_sub = os.path.join(candidate_dir, "game")
    if not os.path.isdir(game_sub):
        return False

    if os.path.isdir(os.path.join(candidate_dir, "renpy")):
        return True

    lib_dir = os.path.join(candidate_dir, "lib")
    if os.path.isdir(lib_dir):
        try:
            for entry in os.listdir(lib_dir):
                low = entry.lower()
                if low.startswith(("py3-", "py2-", "windows-", "linux-", "darwin-")):
                    return True
        except OSError:
            pass

    return _dir_has_renpy_files(game_sub)


def resolve_renpy_game_root(path_in_game: str) -> str:
    """تحديد جذر لعبة Ren'Py انطلاقاً من الجذر أو مجلد game/ أو ملف داخله."""
    abs_path = os.path.abspath(path_in_game)
    cur = abs_path if os.path.isdir(abs_path) else os.path.dirname(abs_path)

    # دعم حزم macOS .app (Contents/Resources/autorun)
    autorun = os.path.join(cur, "Contents", "Resources", "autorun")
    if _is_renpy_root(autorun):
        return autorun

    probe = cur
    for _ in range(6):
        if _is_renpy_root(probe):
            return probe
        parent = os.path.dirname(probe)
        if not parent or parent == probe:
            break
        probe = parent

    return cur


def _parse_version_tuple_from_text(text: str) -> Optional[Tuple[int, ...]]:
    m = _VERSION_TUPLE_RE.search(text or "")
    if m:
        nums = [int(tok) for tok in re.findall(r"\d+", m.group(1))]
        if len(nums) >= 2:
            return tuple(nums[:4])
    m2 = _VERSION_STR_RE.search(text or "")
    if m2:
        nums = [int(tok) for tok in m2.group(1).split(".") if tok.isdigit()]
        if len(nums) >= 2:
            return tuple(nums[:4])
    return None


def _detect_renpy_version(root_dir: str) -> Tuple[Optional[Tuple[int, ...]], str]:
    """استخراج رقم إصدار Ren'Py من ملفات renpy/vc_version.py أو __init__.py أو log.txt."""
    candidates = (
        os.path.join(root_dir, "renpy", "vc_version.py"),
        os.path.join(root_dir, "renpy", "__init__.py"),
        os.path.join(root_dir, "log.txt"),
    )
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                snippet = f.read(32768)
            ver = _parse_version_tuple_from_text(snippet)
            if ver:
                return ver, ".".join(str(x) for x in ver[:3])
        except OSError:
            continue

    pyc_candidates: List[str] = [
        os.path.join(root_dir, "renpy", "vc_version.pyc"),
        os.path.join(root_dir, "renpy", "__init__.pyc"),
    ]
    pycache_dir = os.path.join(root_dir, "renpy", "__pycache__")
    if os.path.isdir(pycache_dir):
        try:
            for fname in sorted(os.listdir(pycache_dir)):
                low = fname.lower()
                if low.endswith(".pyc") and (low.startswith("vc_version") or low.startswith("__init__")):
                    pyc_candidates.append(os.path.join(pycache_dir, fname))
        except OSError:
            pass

    for pyc_path in pyc_candidates:
        if not os.path.isfile(pyc_path):
            continue
        try:
            with open(pyc_path, "rb") as f:
                raw = f.read(16384)
            text = raw.decode("latin1", errors="ignore")
            m = re.search(r"(\d+\.\d+\.\d+(?:\.\d+)?)", text)
            if m:
                nums = tuple(int(x) for x in m.group(1).split(".")[:4])
                return nums, ".".join(str(x) for x in nums[:3])
        except OSError:
            pass

    return None, ""


def _detect_exe_and_arch(root_dir: str) -> Tuple[Optional[str], str]:
    exe_path: Optional[str] = None
    arch = "unknown"
    try:
        for name in sorted(os.listdir(root_dir)):
            low = name.lower()
            if not low.endswith(".exe"):
                continue
            if any(tok in low for tok in _IGNORED_EXE_TOKENS):
                continue
            cand = os.path.join(root_dir, name)
            if os.path.isfile(cand):
                exe_path = cand
                arch = read_pe_architecture(cand)
                break
    except OSError:
        pass

    if arch == "unknown":
        lib_dir = os.path.join(root_dir, "lib")
        if os.path.isdir(lib_dir):
            try:
                names = " ".join(os.listdir(lib_dir)).lower()
                if "x86_64" in names or "win64" in names:
                    arch = "x64"
                elif "i686" in names or "x86" in names:
                    arch = "x86"
            except OSError:
                pass

    return exe_path, arch


def _detect_python_major(root_dir: str, ver_tuple: Optional[Tuple[int, ...]]) -> str:
    lib_dir = os.path.join(root_dir, "lib")
    if os.path.isdir(lib_dir):
        try:
            names = [n.lower() for n in os.listdir(lib_dir)]
            if any(n.startswith("py3-") for n in names):
                return "Python 3"
            if any(n.startswith("py2-") for n in names):
                return "Python 2"
        except OSError:
            pass
    if ver_tuple:
        return "Python 3" if ver_tuple[0] >= 8 else "Python 2"
    return "Python 2/3"


def _detect_harfbuzz(root_dir: str, ver_tuple: Optional[Tuple[int, ...]]) -> bool:
    if ver_tuple:
        major_minor = (ver_tuple[0], ver_tuple[1] if len(ver_tuple) > 1 else 0)
        if major_minor >= (8, 2) or ((7, 7) <= major_minor < (8, 0)):
            return True
    text_dir = os.path.join(root_dir, "renpy", "text")
    if os.path.isdir(text_dir):
        try:
            for fname in os.listdir(text_dir):
                if "hbfont" in fname.lower():
                    return True
        except OSError:
            pass
    lib_dir = os.path.join(root_dir, "lib")
    if os.path.isdir(lib_dir):
        base_depth = lib_dir.rstrip("\\/").count(os.sep)
        try:
            for root, dirs, files in os.walk(lib_dir):
                cur_depth = root.rstrip("\\/").count(os.sep) - base_depth
                if cur_depth >= 2:
                    dirs[:] = []
                for fname in files:
                    low = fname.lower()
                    if "hbfont" in low and low.endswith((".pyd", ".so")):
                        return True
        except OSError:
            pass
    return False


def detect_renpy_version_and_harfbuzz(root_dir: str) -> Tuple[Optional[Tuple[int, ...]], bool]:
    """استرجاع رقم إصدار Ren'Py وحالة دعم HarfBuzz لتحديد متطلبات الخط والـ RTL."""
    resolved = resolve_renpy_game_root(root_dir)
    ver_tuple, _ = _detect_renpy_version(resolved)
    return ver_tuple, _detect_harfbuzz(resolved, ver_tuple)


class RenPyDetector:
    """كاشف محرك Ren'Py (يدعم إصدارات 6.99 / 7.x / 8.x وأرشيفات RPA)."""

    def detect(self, game_dir: str) -> EngineInfo:
        abs_input = os.path.abspath(game_dir)
        if not os.path.isdir(abs_input):
            return EngineInfo(
                engine_name="Unknown",
                supported=False,
                game_dir=abs_input,
                unsupported_reason=f"المجلد غير موجود: {abs_input}",
            )

        root_dir = resolve_renpy_game_root(abs_input)
        if not _is_renpy_root(root_dir):
            return EngineInfo(
                engine_name="Unknown",
                supported=False,
                game_dir=abs_input,
                unsupported_reason="لم يتم العثور على بنية محرك Ren'Py (مجلد game/ وملفات .rpy/.rpyc/.rpa).",
            )

        game_sub_dir = os.path.join(root_dir, "game")
        ver_tuple, ver_str = _detect_renpy_version(root_dir)
        exe_path, arch = _detect_exe_and_arch(root_dir)
        py_label = _detect_python_major(root_dir, ver_tuple)
        has_hb = _detect_harfbuzz(root_dir, ver_tuple)
        shaper_label = "HarfBuzz RTL" if has_hb else "FriBidi RTL"

        loc_systems: List[str] = []
        rpa_count = 0
        has_rpyc = False
        has_rpy = False
        for root, dirs, files in os.walk(game_sub_dir):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "cache", "saves")]
            for fname in files:
                low = fname.lower()
                if low.endswith(".rpa"):
                    rpa_count += 1
                elif low.endswith((".rpyc", ".rpymc")):
                    has_rpyc = True
                elif low.endswith((".rpy", ".rpym")):
                    has_rpy = True

        if rpa_count:
            loc_systems.append(f"RPA Archives ({rpa_count})")
        if has_rpyc:
            loc_systems.append("RPYC Bytecode")
        if has_rpy:
            loc_systems.append("RPY Scripts")
        if os.path.isdir(os.path.join(game_sub_dir, "tl")):
            loc_systems.append("tl/ Translations")
        loc_systems.append(shaper_label)

        ver_part = f" {ver_str}" if ver_str else ""
        backend_label = f"Ren'Py{ver_part} ({py_label} / {shaper_label})"

        return EngineInfo(
            engine_name="Ren'Py",
            supported=True,
            game_dir=root_dir,
            architecture=arch,
            scripting_backend=backend_label,
            exe_path=exe_path,
            data_dir=game_sub_dir,
            requires_arabic_shaping=False,
            localization_systems=loc_systems,
        )
