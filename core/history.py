# -*- coding: utf-8 -*-
"""سجل محلي للألعاب المعرّبة والمختبرة أثناء التطوير مصنفاً حسب المحرك."""

from datetime import datetime
import json
import os
import tempfile
import threading
from typing import Any, Dict, List, Optional

from core.backup import atomic_write_text
from core.fonts import get_user_data_dir
from core.models import PipelineReport


DEV_GAMES_HISTORY_FILENAME = "dev_games_history.json"
_HISTORY_LOCK = threading.Lock()


def get_dev_games_history_path() -> str:
    """إرجاع المسار الافتراضي لملف سجل الألعاب المحلي (يدعم التجميد في `%APPDATA%\\LingoForge`)."""
    return os.path.join(get_user_data_dir(), DEV_GAMES_HISTORY_FILENAME)


def _is_temp_path(path: str) -> bool:
    """تجنب تلويث السجل الفعلي أثناء الاختبارات الآلية التي تعمل في مجلد Temp."""
    if not path:
        return True
    try:
        abs_target = os.path.normcase(os.path.abspath(path))
        abs_temp = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
        return os.path.commonpath([abs_target, abs_temp]) == abs_temp
    except (ValueError, OSError):
        return False


def _normalize_game_key(game_dir: str) -> str:
    return os.path.normcase(os.path.abspath(game_dir))


def _derive_game_name(game_dir: str, exe_path: Optional[str]) -> str:
    abs_dir = os.path.abspath(game_dir)
    folder_name = os.path.basename(abs_dir.rstrip("\\/"))
    if folder_name:
        return folder_name
    if exe_path:
        stem = os.path.splitext(os.path.basename(exe_path))[0]
        if stem:
            return stem
    return abs_dir


def _recompute_summary(games: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for item in games:
        eng = str(item.get("engine") or "Unknown").strip() or "Unknown"
        counts[eng] = counts.get(eng, 0) + 1
    sorted_counts = dict(
        sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    )
    return {
        "total_games": len(games),
        "by_engine_counts": sorted_counts,
        "games": games,
    }


def _load_raw_games(path: str) -> List[Dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    raw_games = data.get("games")
    if not isinstance(raw_games, list):
        return []
    return [dict(item) for item in raw_games if isinstance(item, dict)]


class DevGamesHistory:
    """تخزين وقراءة سجل الألعاب المعرّبة محلياً وإحصائياتها لكل محرك."""

    @staticmethod
    def load_summary(
        history_path: Optional[str] = None,
        engine_filter: Optional[str] = None,
    ) -> Dict[str, Any]:
        """قراءة ملخص الألعاب المعرّبة وعددها لكل محرك بأمان."""
        target_path = history_path or get_dev_games_history_path()
        with _HISTORY_LOCK:
            games = _load_raw_games(target_path)
        summary = _recompute_summary(games)
        if engine_filter:
            needle = engine_filter.strip().lower()
            filtered = [
                g for g in games if str(g.get("engine", "")).strip().lower() == needle
            ]
            summary = {
                "total_games": len(filtered),
                "by_engine_counts": _recompute_summary(filtered)["by_engine_counts"],
                "games": filtered,
            }
        return summary

    @staticmethod
    def record_translate_report(
        report: PipelineReport,
        dry_run: bool = False,
        history_path: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """تسجيل أو تحديث بيانات اللعبة بعد تشغيل التعريب."""
        if dry_run or report is None or report.engine is None:
            return None
        eng = report.engine
        if not eng.game_dir:
            return None
        if not eng.supported and not report.success:
            return None
        if history_path is None and _is_temp_path(eng.game_dir):
            return None

        target_path = history_path or get_dev_games_history_path()
        abs_dir = os.path.abspath(eng.game_dir)
        key = _normalize_game_key(abs_dir)
        now_iso = datetime.now().isoformat(timespec="seconds")

        if report.success:
            status = "success"
        elif getattr(report, "interrupted", False):
            status = "interrupted"
        else:
            status = "failed"

        stats = report.stats
        sel = report.selected_file
        exe_name = os.path.basename(eng.exe_path) if eng.exe_path else ""

        with _HISTORY_LOCK:
            games = _load_raw_games(target_path)
            existing_idx: Optional[int] = None
            for idx, item in enumerate(games):
                existing_dir = str(item.get("game_dir") or "")
                if existing_dir and _normalize_game_key(existing_dir) == key:
                    existing_idx = idx
                    break

            prev = games[existing_idx] if existing_idx is not None else {}
            attempts = int(prev.get("attempts") or 0) + 1
            first_seen = str(prev.get("first_seen") or now_iso)

            entry: Dict[str, Any] = {
                "game_name": _derive_game_name(abs_dir, eng.exe_path),
                "game_dir": abs_dir,
                "engine": eng.engine_name,
                "architecture": eng.architecture,
                "scripting_backend": eng.scripting_backend,
                "exe_name": exe_name or str(prev.get("exe_name") or ""),
                "last_status": status,
                "attempts": attempts,
                "translatable_keys": (
                    int(stats.translatable_keys)
                    if stats is not None
                    else int(prev.get("translatable_keys") or 0)
                ),
                "translated_lines": (
                    int(stats.translated_lines)
                    if stats is not None
                    else int(prev.get("translated_lines") or 0)
                ),
                "selected_source": (
                    sel.relative_path
                    if sel is not None
                    else str(prev.get("selected_source") or "")
                ),
                "first_seen": first_seen,
                "last_updated": now_iso,
            }

            if existing_idx is not None:
                games[existing_idx] = entry
            else:
                games.append(entry)

            payload = _recompute_summary(games)
            try:
                atomic_write_text(
                    target_path,
                    json.dumps(payload, ensure_ascii=False, indent=2),
                )
            except OSError:
                return None
            return entry

    @staticmethod
    def mark_rolled_back(
        game_dir: str,
        history_path: Optional[str] = None,
    ) -> bool:
        """تحديث حالة اللعبة في السجل إلى rolled_back مع إبقاء سجل التجربة محفوظاً."""
        if not game_dir:
            return False
        if history_path is None and _is_temp_path(game_dir):
            return False

        target_path = history_path or get_dev_games_history_path()
        key = _normalize_game_key(game_dir)
        now_iso = datetime.now().isoformat(timespec="seconds")

        with _HISTORY_LOCK:
            games = _load_raw_games(target_path)
            updated = False
            for item in games:
                existing_dir = str(item.get("game_dir") or "")
                if existing_dir and _normalize_game_key(existing_dir) == key:
                    item["last_status"] = "rolled_back"
                    item["last_updated"] = now_iso
                    updated = True
                    break
            if not updated:
                return False
            payload = _recompute_summary(games)
            try:
                atomic_write_text(
                    target_path,
                    json.dumps(payload, ensure_ascii=False, indent=2),
                )
            except OSError:
                return False
            return True
