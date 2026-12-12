# -*- coding: utf-8 -*-
"""محلل وكاتب صيغة renpy_game لتجميع ترجمات Ren'Py في منطقة staging دون تعديل الأرشيفات الأصلية."""

import json
import os
import re
import shutil
from typing import Any, Dict, List, Tuple

from core.backup import BackupManager, atomic_write_text
from formats.base import FormatHandler, ParsedDocument, PathTuple


RENPY_STAGING_DIRNAME = "renpy_staging"
RENPY_STAGING_FILENAME = "translations.json"

_TEMPLATE_PH_RE = re.compile(
    r"\{[0-9A-Za-z_]*\}|%[-+#0 ]*[0-9]*(?:\.[0-9]+)?[sdifuxXoOgGc]"
)


def get_renpy_staging_file(game_dir: str) -> str:
    """إرجاع مسار ملف تجميع ترجمات Ren'Py المؤقت داخل .arabic_translator."""
    return os.path.join(
        BackupManager.get_state_dir(game_dir),
        RENPY_STAGING_DIRNAME,
        RENPY_STAGING_FILENAME,
    )


def clear_renpy_staging(game_dir: str) -> None:
    """حذف بقايا تجميع Ren'Py السابق قبل كتابة جولة ترجمة جديدة."""
    staging_dir = os.path.join(BackupManager.get_state_dir(game_dir), RENPY_STAGING_DIRNAME)
    if os.path.isdir(staging_dir):
        shutil.rmtree(staging_dir, ignore_errors=True)


def load_renpy_staging(game_dir: str) -> Dict[str, Any]:
    """قراءة بيانات ترجمة Ren'Py المجمّعة (by_id / by_source / strings / character_names)."""
    path = get_renpy_staging_file(game_dir)
    default_payload: Dict[str, Any] = {
        "by_id": {},
        "by_source": {},
        "strings": {},
        "character_names": {},
        "templates": {},
    }
    if not os.path.isfile(path):
        return default_payload
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return default_payload
        for k in default_payload:
            if not isinstance(data.get(k), dict):
                data[k] = {}
        return data
    except Exception:
        return default_payload


def _resolve_group_id_from_path(file_path: str, game_dir: str) -> str:
    abs_p = os.path.abspath(file_path)
    low = abs_p.lower()
    base = os.path.basename(abs_p)
    if low.endswith(".rpa"):
        return f"rpa:{base}"
    if base == "__renpy_common__":
        return "renpy_common"
    if base == "__renpy_data__":
        return "data_files"
    norm = abs_p.replace("\\", "/").lower()
    if norm.endswith("/tl/english") or norm.endswith("/tl/en"):
        return "tl_english"
    return "loose"


class RenPyFormatHandler(FormatHandler):
    """محول صيغة renpy_game الذي يقرأ مصادر Ren'Py ويحفظ الترجمات إلى staging/translations.json."""

    format_names = ("renpy_game",)

    def load(self, file_path: str) -> ParsedDocument:
        from engines.renpy.detector import resolve_renpy_game_root
        from engines.renpy.scanner import collect_renpy_sources

        game_dir = resolve_renpy_game_root(file_path)
        group_id = _resolve_group_id_from_path(file_path, game_dir)
        collection = collect_renpy_sources(game_dir)

        target_group = next((g for g in collection.groups if g.group_id == group_id), None)
        entries: List[Tuple[PathTuple, str, str]] = []
        meta: Dict[PathTuple, Dict[str, Any]] = {}

        if target_group is not None:
            for idx, ent in enumerate(target_group.entries):
                key_hint = ent.identifier or ent.old_key or f"src_{idx}"
                path_tuple: PathTuple = (idx, ent.kind, key_hint)
                entries.append((path_tuple, f"{ent.kind}:{key_hint}", ent.text))
                meta[path_tuple] = {
                    "kind": ent.kind,
                    "text": ent.text,
                    "identifier": ent.identifier,
                    "alternate": ent.alternate,
                    "old_key": ent.old_key,
                    "source_file": ent.source_file,
                }

        return ParsedDocument(
            format_name="renpy_game",
            raw_data={
                "game_dir": game_dir,
                "group_id": group_id,
                "meta": meta,
            },
            entries=entries,
            game_dir=game_dir,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        from engines.renpy.detector import resolve_renpy_game_root

        raw = doc.raw_data if isinstance(doc.raw_data, dict) else {}
        game_dir = doc.game_dir or raw.get("game_dir") or resolve_renpy_game_root(file_path)
        meta: Dict[PathTuple, Dict[str, Any]] = raw.get("meta") or {}

        payload = load_renpy_staging(game_dir)
        by_id: Dict[str, str] = payload["by_id"]
        by_source: Dict[str, str] = payload["by_source"]
        strings: Dict[str, str] = payload["strings"]
        character_names: Dict[str, str] = payload["character_names"]
        templates: Dict[str, str] = payload.setdefault("templates", {})

        for path_tuple, translated in replacements.items():
            info = meta.get(path_tuple)
            if not info:
                continue
            orig_text = str(info.get("text") or "")
            kind = str(info.get("kind") or "")
            ident = info.get("identifier")
            alt = info.get("alternate")
            old_key = info.get("old_key")

            if not translated or translated == orig_text:
                continue

            if kind in ("say", "tl_dialogue"):
                if ident:
                    by_id[str(ident)] = translated
                if alt:
                    by_id[str(alt)] = translated
                if orig_text:
                    by_source[orig_text] = translated
            elif kind == "character_name":
                if orig_text:
                    character_names[orig_text] = translated
                    strings[orig_text] = translated
            elif kind in ("tl_string", "menu_choice", "screen_text", "translatable_call", "config_text"):
                str_key = str(old_key) if old_key else orig_text
                if str_key:
                    strings[str_key] = translated
                    if _TEMPLATE_PH_RE.search(str_key):
                        templates[str_key] = translated
                if orig_text:
                    by_source[orig_text] = translated
            elif kind == "python_template":
                if orig_text:
                    templates[orig_text] = translated
                    by_source[orig_text] = translated
            elif kind in ("data_text", "python_data"):
                if orig_text:
                    strings[orig_text] = translated
                    by_source[orig_text] = translated
            elif kind == "menu_caption":
                if orig_text:
                    by_source[orig_text] = translated

        staging_path = get_renpy_staging_file(game_dir)
        atomic_write_text(
            staging_path,
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
