# -*- coding: utf-8 -*-
"""مكتشف ومحدّد جذر اللعبة تلقائياً انطلاقاً من أي مجلد رئيسي أو متداخل أو فرعي."""

from collections import deque
from dataclasses import dataclass, field
import os
import re
import tempfile
from typing import Dict, List, Optional, Sequence, Set, Tuple

from core.models import EngineInfo
from engines.base import GameEngineAdapter
from engines.unreal.detector import SHIPPING_EXE_RE, resolve_unreal_game_root


DEFAULT_MAX_DEPTH = 4
DEFAULT_MAX_UP_LEVELS = 4
DEFAULT_MAX_DIRS_VISITED = 400
DEFAULT_MAX_DISCOVERED = 12

_BUILTIN_ADAPTER_NAMES = frozenset(
    {
        "UnityAdapter",
        "RPGMakerAdapter",
        "GodotAdapter",
        "UnrealAdapter",
        "RenPyAdapter",
    }
)

_SKIP_DESCENT_DIRS = frozenset(
    {
        ".arabic_translator",
        ".git",
        ".svn",
        ".hg",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
        ".vs",
        ".vscode",
        ".idea",
        "$recycle.bin",
        "system volume information",
        "_commonredist",
        "commonredist",
        "redist",
        "redistributables",
        "directx",
        "vcredist",
        "dotnet",
        "prerequisites",
        "prereq",
        "installers",
        "support",
        "crashdumps",
        "logs",
        "saved",
        "saves",
        "screenshots",
        "replays",
        "cache",
        "temp",
        "tmp",
        "shader_cache",
        "shadercache",
        "backups",
        "backup",
        "soundtrack",
        "ost",
        "artbook",
        "wallpapers",
        "manuals",
        "manual",
        "extras",
        "bonus",
        "bonus content",
        "goodies",
        "monobleedingedge",
        "il2cpp_data",
        "streamingassets",
        "managed",
        "unitysubsystems",
        "plugins",
        "mods",
        "~mods",
        "bepinex",
        "melonloader",
        "swiftshader",
    }
)

_AUX_GAME_DIR_TOKENS = frozenset(
    {
        "dedicatedserver",
        "server",
        "modtools",
        "modtool",
        "sdk",
        "editor",
        "tools",
        "tool",
        "launcher",
        "configurator",
        "setup",
        "crashreporter",
        "crashhandler",
        "benchmark",
        "demo",
        "trial",
        "prologue",
        "test",
        "tests",
    }
)

_KNOWN_INTERNAL_SUBDIR_NAMES = frozenset(
    {
        "managed",
        "streamingassets",
        "il2cpp_data",
        "resources",
        "binaries",
        "win64",
        "win32",
        "wingdk",
        "winarm64",
        "content",
        "paks",
        "localization",
        "language",
        "languages",
        "languagefiles",
        "locale",
        "locales",
        "translations",
        "www",
        "data",
        "js",
        "game",
        "renpy",
        "tl",
        "packs",
        "bin",
        "assets",
        "config",
        "cookedpc",
        "cookedpcconsole",
    }
)

_GAME_FILE_EXTS = frozenset(
    {
        ".exe",
        ".dll",
        ".pck",
        ".pak",
        ".utoc",
        ".ucas",
        ".locres",
        ".locmeta",
        ".uproject",
        ".rpy",
        ".rpyc",
        ".rpa",
        ".assets",
        ".unity3d",
        ".json",
        ".csv",
        ".tsv",
        ".po",
        ".pot",
        ".xml",
        ".ini",
        ".yaml",
        ".yml",
        ".txt",
        ".bytes",
        ".godot",
        ".cfg",
    }
)

_UNREAL_INTERNAL_SUBDIR_NAMES = frozenset(
    {
        "win64",
        "win32",
        "wingdk",
        "winarm64",
        "binaries",
        "paks",
        "content",
        "localization",
        "config",
        "cookedpc",
        "cookedpcconsole",
    }
)

_PRIORITY_WRAPPER_NAMES = frozenset(
    {
        "game",
        "bin",
        "windows",
        "win64",
        "pc",
        "build",
        "release",
        "files",
    }
)

_RECOGNIZED_UNSUPPORTED_NAMES = frozenset(
    {"", "Unknown", "Unity", "RPG Maker", "Godot", "Unreal Engine", "Ren'Py"}
)


@dataclass
class DiscoveredGame:
    """لعبة أو مشروع مكتشف أثناء تحديد الجذر الفعلي."""

    game_dir: str
    relative_path: str
    adapter: GameEngineAdapter
    engine: EngineInfo
    depth: int
    direction: str
    priority_penalty: int = 0


@dataclass
class GameResolutionResult:
    """نتيجة تحديد الجذر الفعلي للعبة انطلاقاً من المسار المعطى."""

    input_dir: str
    resolved_dir: str
    adapter: GameEngineAdapter
    engine: EngineInfo
    resolution_kind: str
    discovered_games: List[DiscoveredGame] = field(default_factory=list)


def _norm_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _is_temp_root(path: str) -> bool:
    try:
        return _norm_key(path) == _norm_key(tempfile.gettempdir())
    except OSError:
        return False


def _is_fs_root(path: str) -> bool:
    try:
        abs_p = os.path.abspath(path)
        return os.path.dirname(abs_p) == abs_p
    except OSError:
        return False


def _is_skipped_dir_name(name: str) -> bool:
    return name.lower() in _SKIP_DESCENT_DIRS


def _scandir_names(dir_path: str) -> Tuple[List[Tuple[str, str]], List[str]]:
    """قراءة سريعة لأسماء المجلدات الفرعية والملفات المباشرة بدون تتبع الروابط الرمزية."""
    sub_dirs: List[Tuple[str, str]] = []
    file_names: List[str] = []
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        sub_dirs.append((entry.name, entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        file_names.append(entry.name)
                except OSError:
                    continue
    except OSError:
        pass
    return sub_dirs, file_names


def _child_has_unreal_markers(child_path: str) -> Tuple[bool, bool]:
    """فحص وجود مؤشرات محرك (Engine/.uproject) أو مؤشرات مشروع (Content/Binaries/CookedPC) في مجلد ابن."""
    has_engine_or_uproj = False
    has_project_tree = False
    sub_dirs, files = _scandir_names(child_path)
    for dname, _ in sub_dirs:
        low = dname.lower()
        if low == "engine":
            has_engine_or_uproj = True
        elif low in ("content", "binaries", "cookedpc", "cookedpcconsole"):
            has_project_tree = True
    for fname in files:
        if fname.lower().endswith(".uproject"):
            has_engine_or_uproj = True
            break
    return has_engine_or_uproj, has_project_tree


def _is_direct_unreal_root(dir_path: str) -> bool:
    """التحقق من أن المجلد جذر Unreal مباشر وليس مجلداً غلافاً أو مجلد تجميع ألعاب."""
    sub_dirs, files = _scandir_names(dir_path)
    low_dirs = {name.lower() for name, _ in sub_dirs}
    low_files = [name.lower() for name in files]

    if "engine" in low_dirs or "content" in low_dirs or "paks" in low_dirs:
        return True
    if any(
        f.endswith((".uproject", ".pak", ".utoc", ".ucas", ".locres", ".locmeta"))
        for f in low_files
    ):
        return True

    project_children_count = 0
    for dname, dpath in sub_dirs:
        if _is_skipped_dir_name(dname):
            continue
        has_eng_uproj, has_proj_tree = _child_has_unreal_markers(dpath)
        if has_eng_uproj:
            return False
        if has_proj_tree:
            project_children_count += 1

    if project_children_count == 1:
        return True
    if project_children_count >= 2:
        return False

    base_low = os.path.basename(os.path.abspath(dir_path)).lower()
    if base_low not in ("win64", "win32", "wingdk", "winarm64", "binaries"):
        if any(SHIPPING_EXE_RE.search(name) for name in files):
            return True
    return False


def _dir_directly_has_engine_or_uproject(dir_path: str) -> bool:
    sub_dirs, files = _scandir_names(dir_path)
    if any(name.lower() == "engine" for name, _ in sub_dirs):
        return True
    return any(name.lower().endswith(".uproject") for name in files)


def _maybe_resolve_unreal_ancestor(dir_path: str) -> Optional[str]:
    """التحقق من وجود جذر Unreal أعلى عند تمرير مجلد فرعي داخلي (مثل Binaries/Win64 أو Content/Paks)."""
    abs_dir = os.path.abspath(dir_path)
    if _dir_directly_has_engine_or_uproject(abs_dir):
        return None
    ancestor = os.path.abspath(resolve_unreal_game_root(abs_dir))
    if _norm_key(ancestor) == _norm_key(abs_dir):
        return None
    if not os.path.isdir(ancestor) or _is_fs_root(ancestor) or _is_temp_root(ancestor):
        return None
    if _dir_directly_has_engine_or_uproject(ancestor):
        return ancestor
    base_low = os.path.basename(abs_dir).lower()
    if base_low in _UNREAL_INTERNAL_SUBDIR_NAMES and _is_direct_unreal_root(ancestor):
        return ancestor
    return None


def _dir_has_builtin_engine_markers(dir_path: str) -> bool:
    """فحص سطحي سريع لوجود مؤشرات أي من المحركات الخمسة المدعومة لتسريع BFS."""
    sub_dirs, files = _scandir_names(dir_path)
    low_dirs = {name.lower() for name, _ in sub_dirs}
    low_files = [name.lower() for name in files]

    # Unity
    if any(d.endswith("_data") for d in low_dirs) or any(
        f in ("unityplayer.dll", "gameassembly.dll") for f in low_files
    ):
        return True
    # RPG Maker
    if "www" in low_dirs or "data" in low_dirs or any(
        f in ("game.rpgproject", "nw.dll", "game.exe", "nw.exe") for f in low_files
    ):
        return True
    # Godot
    if (
        any(f in ("project.godot", "override.cfg") or f.endswith(".pck") for f in low_files)
        or any(d.startswith("data_") or d == "godotsharp" for d in low_dirs)
        or any(f.endswith(".exe") for f in low_files)
    ):
        return True
    # Ren'Py (بما فيها حزم macOS .app)
    if ("game" in low_dirs and ("renpy" in low_dirs or "lib" in low_dirs)) or "game" in low_dirs:
        return True
    if "contents" in low_dirs and os.path.isdir(
        os.path.join(dir_path, "Contents", "Resources", "autorun")
    ):
        return True
    # Unreal
    if any(d in ("engine", "content", "paks", "binaries") for d in low_dirs) or any(
        f.endswith((".uproject", ".pak", ".utoc", ".ucas", ".locres", ".locmeta"))
        for f in low_files
    ):
        return True
    for dname, dpath in sub_dirs:
        if _is_skipped_dir_name(dname):
            continue
        has_eng, has_proj = _child_has_unreal_markers(dpath)
        if has_eng or has_proj:
            return True
    return False


def _is_plausible_game_subpath(dir_path: str) -> bool:
    """التحقق من أن المجلد يبدو كمجلد فرعي داخل لعبة وليس مجلداً فارغاً أو غير ذي صلة."""
    abs_dir = os.path.abspath(dir_path)
    base_low = os.path.basename(abs_dir).lower()
    if base_low.endswith("_data") or base_low in _KNOWN_INTERNAL_SUBDIR_NAMES:
        return True
    _, files = _scandir_names(abs_dir)
    for fname in files:
        _, ext = os.path.splitext(fname.lower())
        if ext in _GAME_FILE_EXTS:
            return True
    return False


def _compute_priority_penalty(rel_path: str) -> int:
    """إعطاء أفضلية للعبة الرئيسية على مجلدات الخوادم أو الأدوات أو النسخ التجريبية."""
    parts = re.split(r"[\\/._\-\s]+", rel_path.lower())
    for tok in parts:
        if tok and tok in _AUX_GAME_DIR_TOKENS:
            return 10
    return 0


def _detect_direct_at(
    dir_path: str,
    adapters: Sequence[GameEngineAdapter],
    allow_unreal_wrapper: bool = False,
) -> Tuple[
    Optional[GameEngineAdapter],
    Optional[EngineInfo],
    Optional[Tuple[GameEngineAdapter, EngineInfo]],
]:
    """تشغيل المحوّلات مباشرة على مجلد واحد مع حماية Unreal من ادعاء الأغلفة أو المجلدات الفرعية."""
    recognized_unsupported: Optional[Tuple[GameEngineAdapter, EngineInfo]] = None

    for adapter in adapters:
        is_unreal_adapter = type(adapter).__name__ == "UnrealAdapter"
        if is_unreal_adapter:
            if _maybe_resolve_unreal_ancestor(dir_path) is not None:
                continue
            if not allow_unreal_wrapper and not _is_direct_unreal_root(dir_path):
                continue

        if type(adapter).__name__ == "RPGMakerAdapter":
            abs_cur = os.path.abspath(dir_path)
            if os.path.basename(abs_cur).lower() == "www":
                has_own_root_marker = any(
                    os.path.isfile(os.path.join(abs_cur, marker))
                    for marker in ("Game.exe", "nw.exe", "js/rmmz_core.js", "Game.rpgproject")
                )
                if not has_own_root_marker:
                    parent = os.path.dirname(abs_cur)
                    if parent and parent != abs_cur and os.path.isdir(parent):
                        parent_info = adapter.detect(parent)
                        if parent_info is not None and parent_info.supported:
                            continue

        info = adapter.detect(dir_path)
        if info is None:
            continue
        if info.supported:
            return adapter, info, recognized_unsupported
        if (
            recognized_unsupported is None
            and info.engine_name not in _RECOGNIZED_UNSUPPORTED_NAMES
        ):
            recognized_unsupported = (adapter, info)

    return None, None, recognized_unsupported


def _order_child_dirs(
    sub_dirs: List[Tuple[str, str]],
    parent_name_low: str,
) -> List[Tuple[str, str]]:
    """ترتيب المجلدات الفرعية لإعطاء أولوية للمجلدات المطابقة لاسم الأب أو كلمات التغليف الشائعة."""
    filtered = [(name, path) for name, path in sub_dirs if not _is_skipped_dir_name(name)]

    def _rank(item: Tuple[str, str]) -> Tuple[int, str]:
        low = item[0].lower()
        if parent_name_low and (low == parent_name_low or parent_name_low in low):
            return (0, low)
        if low in _PRIORITY_WRAPPER_NAMES:
            return (1, low)
        return (2, low)

    return sorted(filtered, key=_rank)


def resolve_game_root(
    input_dir: str,
    adapters: Optional[Sequence[GameEngineAdapter]] = None,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_up_levels: int = DEFAULT_MAX_UP_LEVELS,
    max_dirs_visited: int = DEFAULT_MAX_DIRS_VISITED,
    max_discovered: int = DEFAULT_MAX_DISCOVERED,
) -> GameResolutionResult:
    """تحديد الجذر الفعلي للعبة انطلاقاً من الجذر أو مجلد متداخل أو فرعي داخلي أو ملف."""
    if adapters is None:
        from engines.registry import get_registered_adapters

        candidates: List[GameEngineAdapter] = get_registered_adapters()
    else:
        candidates = list(adapters)

    if not candidates:
        raise RuntimeError("لا توجد محركات مسجلة في سجل المحركات.")

    abs_input = os.path.abspath(input_dir)
    input_was_file = os.path.isfile(abs_input)
    probe_dir = os.path.dirname(abs_input) if input_was_file else abs_input

    if not os.path.isdir(probe_dir):
        not_found_info = EngineInfo(
            engine_name="Unknown",
            supported=False,
            game_dir=abs_input,
            requested_dir=abs_input if input_was_file else "",
            resolution_kind="not_found",
            unsupported_reason=f"المجلد غير موجود: {abs_input}",
        )
        return GameResolutionResult(
            input_dir=abs_input,
            resolved_dir=abs_input,
            adapter=candidates[0],
            engine=not_found_info,
            resolution_kind="not_found",
        )

    use_marker_prefilter = all(
        type(a).__name__ in _BUILTIN_ADAPTER_NAMES for a in candidates
    )

    # المرحلة 1: الفحص المباشر للمجلد الهدف (depth 0)
    direct_adapter, direct_info, direct_rec_unsupported = _detect_direct_at(
        probe_dir, candidates
    )
    if direct_adapter is not None and direct_info is not None:
        resolved_dir = os.path.abspath(direct_info.game_dir or probe_dir)
        norm_resolved = _norm_key(resolved_dir)
        norm_probe = _norm_key(probe_dir)
        if norm_resolved != norm_probe or input_was_file:
            res_kind = "parent"
            direct_info.requested_dir = abs_input
        else:
            res_kind = "direct"
        direct_info.resolution_kind = res_kind
        return GameResolutionResult(
            input_dir=abs_input,
            resolved_dir=resolved_dir,
            adapter=direct_adapter,
            engine=direct_info,
            resolution_kind=res_kind,
        )

    # المرحلة 2: البحث المتدرج لأسفل (BFS) داخل المجلدات المتداخلة
    discovered_supported: List[DiscoveredGame] = []
    discovered_unsupported: List[DiscoveredGame] = []
    seen_roots: Set[str] = set()
    visited_real: Set[str] = set()
    try:
        visited_real.add(_norm_key(os.path.realpath(probe_dir)))
    except OSError:
        visited_real.add(_norm_key(probe_dir))

    queue: deque = deque()
    top_sub_dirs, _ = _scandir_names(probe_dir)
    for _, child_path in _order_child_dirs(
        top_sub_dirs, os.path.basename(probe_dir).lower()
    ):
        queue.append((child_path, 1))

    visited_count = 0
    while queue and visited_count < max_dirs_visited and len(discovered_supported) < max_discovered:
        sub_dir, depth = queue.popleft()
        try:
            real_key = _norm_key(os.path.realpath(sub_dir))
        except OSError:
            real_key = _norm_key(sub_dir)
        if real_key in visited_real:
            continue
        visited_real.add(real_key)
        visited_count += 1

        if use_marker_prefilter and not _dir_has_builtin_engine_markers(sub_dir):
            if depth < max_depth:
                sub_children, _ = _scandir_names(sub_dir)
                for _, child_path in _order_child_dirs(
                    sub_children, os.path.basename(sub_dir).lower()
                ):
                    queue.append((child_path, depth + 1))
            continue

        sub_adapter, sub_info, sub_rec_unsupported = _detect_direct_at(
            sub_dir, candidates
        )
        if sub_adapter is not None and sub_info is not None:
            resolved_sub = os.path.abspath(sub_info.game_dir or sub_dir)
            rkey = _norm_key(resolved_sub)
            if rkey not in seen_roots:
                seen_roots.add(rkey)
                rel_p = os.path.relpath(resolved_sub, probe_dir)
                penalty = _compute_priority_penalty(rel_p)
                discovered_supported.append(
                    DiscoveredGame(
                        game_dir=resolved_sub,
                        relative_path=rel_p,
                        adapter=sub_adapter,
                        engine=sub_info,
                        depth=depth,
                        direction="nested",
                        priority_penalty=penalty,
                    )
                )
            continue

        if sub_rec_unsupported is not None:
            unsup_adapter, unsup_info = sub_rec_unsupported
            resolved_unsup = os.path.abspath(unsup_info.game_dir or sub_dir)
            rkey = _norm_key(resolved_unsup)
            if rkey not in seen_roots:
                seen_roots.add(rkey)
                discovered_unsupported.append(
                    DiscoveredGame(
                        game_dir=resolved_unsup,
                        relative_path=os.path.relpath(resolved_unsup, probe_dir),
                        adapter=unsup_adapter,
                        engine=unsup_info,
                        depth=depth,
                        direction="nested",
                    )
                )
            continue

        if depth < max_depth:
            sub_children, _ = _scandir_names(sub_dir)
            for _, child_path in _order_child_dirs(
                sub_children, os.path.basename(sub_dir).lower()
            ):
                queue.append((child_path, depth + 1))

    if len(discovered_supported) == 1:
        winner = discovered_supported[0]
        winner.engine.requested_dir = abs_input
        winner.engine.resolution_kind = "nested"
        return GameResolutionResult(
            input_dir=abs_input,
            resolved_dir=winner.game_dir,
            adapter=winner.adapter,
            engine=winner.engine,
            resolution_kind="nested",
            discovered_games=discovered_supported,
        )

    if len(discovered_supported) > 1:
        primaries = [g for g in discovered_supported if g.priority_penalty == 0]
        if len(primaries) == 1:
            winner = primaries[0]
            winner.engine.requested_dir = abs_input
            winner.engine.resolution_kind = "nested"
            return GameResolutionResult(
                input_dir=abs_input,
                resolved_dir=winner.game_dir,
                adapter=winner.adapter,
                engine=winner.engine,
                resolution_kind="nested",
                discovered_games=discovered_supported,
            )

        sorted_games = sorted(
            discovered_supported,
            key=lambda g: (g.priority_penalty, g.depth, g.relative_path.lower()),
        )
        discovered_payload = [
            {
                "game_dir": g.game_dir,
                "relative_path": g.relative_path,
                "engine_name": g.engine.engine_name,
                "architecture": g.engine.architecture,
                "scripting_backend": g.engine.scripting_backend,
            }
            for g in sorted_games
        ]
        ambiguous_info = EngineInfo(
            engine_name="Multiple",
            supported=False,
            game_dir=probe_dir,
            requested_dir=abs_input,
            resolution_kind="ambiguous",
            discovered_game_dirs=discovered_payload,
            unsupported_reason=(
                f"تم العثور على {len(sorted_games)} ألعاب/مشاريع داخل المجلد المحدد؛ "
                "يرجى اختيار مجلد اللعبة المطلوبة تحديداً لعدم تعديل لعبة أخرى بالخطأ."
            ),
        )
        return GameResolutionResult(
            input_dir=abs_input,
            resolved_dir=probe_dir,
            adapter=candidates[0],
            engine=ambiguous_info,
            resolution_kind="ambiguous",
            discovered_games=sorted_games,
        )

    # المرحلة 3: البحث الصاعد للمجلدات الأعلى (parent) عند اختيار مجلد داخلي داخل اللعبة
    has_unreal_adapter = any(
        type(a).__name__ == "UnrealAdapter" for a in candidates
    )
    ue_anc = _maybe_resolve_unreal_ancestor(probe_dir) if has_unreal_adapter else None
    can_ascend_unreal = ue_anc is not None and _dir_has_builtin_engine_markers(probe_dir)
    if direct_rec_unsupported is None and (can_ascend_unreal or _is_plausible_game_subpath(probe_dir)):
        ancestors: List[str] = []
        if ue_anc is not None:
            ancestors.append(ue_anc)

        cur = os.path.dirname(probe_dir)
        for _ in range(max_up_levels):
            if not cur or _is_fs_root(cur) or _is_temp_root(cur):
                break
            if not any(_norm_key(a) == _norm_key(cur) for a in ancestors):
                ancestors.append(cur)
            parent = os.path.dirname(cur)
            if not parent or _norm_key(parent) == _norm_key(cur):
                break
            cur = parent

        for anc in ancestors:
            if not os.path.isdir(anc):
                continue
            anc_adapter, anc_info, _ = _detect_direct_at(anc, candidates)
            if anc_adapter is not None and anc_info is not None:
                resolved_anc = os.path.abspath(anc_info.game_dir or anc)
                anc_info.requested_dir = abs_input
                anc_info.resolution_kind = "parent"
                return GameResolutionResult(
                    input_dir=abs_input,
                    resolved_dir=resolved_anc,
                    adapter=anc_adapter,
                    engine=anc_info,
                    resolution_kind="parent",
                )

    # المرحلة 4: fallback لحالات المحرك غير المدعوم أو غير المعروف
    if direct_rec_unsupported is not None:
        u_adapter, u_info = direct_rec_unsupported
        u_info.resolution_kind = "direct"
        return GameResolutionResult(
            input_dir=abs_input,
            resolved_dir=os.path.abspath(u_info.game_dir or probe_dir),
            adapter=u_adapter,
            engine=u_info,
            resolution_kind="direct",
        )

    if len(discovered_unsupported) == 1:
        unsup = discovered_unsupported[0]
        unsup.engine.requested_dir = abs_input
        unsup.engine.resolution_kind = "nested"
        return GameResolutionResult(
            input_dir=abs_input,
            resolved_dir=unsup.game_dir,
            adapter=unsup.adapter,
            engine=unsup.engine,
            resolution_kind="nested",
            discovered_games=discovered_unsupported,
        )

    if len(candidates) == 1:
        single_info = candidates[0].detect(probe_dir)
        if single_info is not None:
            single_info.resolution_kind = "not_found"
            return GameResolutionResult(
                input_dir=abs_input,
                resolved_dir=probe_dir,
                adapter=candidates[0],
                engine=single_info,
                resolution_kind="not_found",
            )

    unknown_info = EngineInfo(
        engine_name="Unknown",
        supported=False,
        game_dir=probe_dir,
        requested_dir=abs_input if input_was_file else "",
        resolution_kind="not_found",
        unsupported_reason=(
            "لم يتم التعرف على محرك مدعوم في مجلد اللعبة المحدد "
            "(Unity / Unreal Engine / Godot / RPG Maker / Ren'Py)."
        ),
    )
    return GameResolutionResult(
        input_dir=abs_input,
        resolved_dir=probe_dir,
        adapter=candidates[0],
        engine=unknown_info,
        resolution_kind="not_found",
    )


def resolve_existing_state_dir(
    game_dir: str,
    adapters: Optional[Sequence[GameEngineAdapter]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """تحديد المجلد الفعلي الذي يحتوي .arabic_translator لأغراض الاسترجاع والاستعادة."""
    abs_dir = os.path.abspath(game_dir)
    if os.path.isfile(abs_dir):
        abs_dir = os.path.dirname(abs_dir)
    if os.path.isdir(os.path.join(abs_dir, ".arabic_translator")):
        return abs_dir, None
    if os.path.isdir(abs_dir):
        res = resolve_game_root(abs_dir, adapters=adapters)
        if res.resolution_kind == "ambiguous":
            return None, res.engine.unsupported_reason
        if res.engine.supported or os.path.isdir(
            os.path.join(res.resolved_dir, ".arabic_translator")
        ):
            return res.resolved_dir, None
    return abs_dir, None
