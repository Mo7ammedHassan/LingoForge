# -*- coding: utf-8 -*-
"""محوّل محرك Unreal Engine (UE4 / UE5) الكامل عبر GameEngineAdapter."""

import os
from typing import Dict, List, Optional, Tuple

from arabic.shaper import shape_unreal_text_render, stabilize_unreal_bidi_text
from core.models import CandidateFile, EngineInfo, InjectionResult
from engines.base import GameEngineAdapter
from engines.unreal.aes_finder import parse_aes_key_text, register_game_aes_key
from engines.unreal.detector import UnrealDetector
from engines.unreal.injector import UnrealInjector
from engines.unreal.pak_parser import pak_patch_priority
from engines.unreal.scanner import (
    UnrealLanguageScanner,
    _is_engine_internal_path,
    is_translatable_value,
)


class UnrealAdapter(GameEngineAdapter):
    """تنفيذ واجهة GameEngineAdapter لمحرك Unreal Engine 4 و Unreal Engine 5."""

    def __init__(self, requires_arabic_shaping: Optional[bool] = None) -> None:
        self._shaping_override = requires_arabic_shaping
        self._aes_key: Optional[bytes] = None
        self._font_path: Optional[str] = None
        self.detector = UnrealDetector()
        self.scanner = UnrealLanguageScanner()
        self.injector = UnrealInjector()

    def configure(self, options: Dict[str, object]) -> None:
        super().configure(options)
        raw_key = self.options.get("unreal_aes_key")
        if isinstance(raw_key, (bytes, bytearray)) and len(raw_key) == 32:
            self._aes_key = bytes(raw_key)
        elif isinstance(raw_key, str) and raw_key.strip():
            self._aes_key = parse_aes_key_text(raw_key)
        else:
            self._aes_key = None
        raw_font = self.options.get("font_path")
        self._font_path = str(raw_font).strip() if raw_font else None

    def detect(self, game_dir: str) -> EngineInfo:
        info = self.detector.detect(game_dir)
        if self._aes_key is not None:
            register_game_aes_key(info.game_dir or game_dir, self._aes_key)
        if self._shaping_override is not None:
            info.requires_arabic_shaping = self._shaping_override
        return info

    def scan_language_files(self, engine: EngineInfo) -> Tuple[List[CandidateFile], List[str]]:
        if self._aes_key is not None and engine.game_dir:
            register_game_aes_key(engine.game_dir, self._aes_key)
        return self.scanner.scan(engine, aes_key=self._aes_key)

    def select_language_files(
        self,
        engine: EngineInfo,
        candidates: List[CandidateFile],
        min_score: int = 45,
    ) -> List[CandidateFile]:
        """تحديد ملفات اللغة المصدر القابلة للترجمة مع استبعاد ملفات المحرك وتفضيل حزم التحديث *_P."""
        def _rank(c: CandidateFile) -> Tuple[int, int, int, int, int]:
            if "::" not in c.relative_path:
                return (1, 0, 0, 0, c.score)
            container = c.relative_path.split("::")[0]
            pp = pak_patch_priority(container)
            return (0, pp[0], pp[1], pp[2], c.score)

        best_by_key: Dict[str, CandidateFile] = {}
        order_keys: List[str] = []
        for c in candidates:
            if c.score < min_score or c.translatable_entries <= 0:
                continue
            key = c.relative_path.split("::")[-1].replace("\\", "/").lstrip("/").lower()
            prev = best_by_key.get(key)
            if prev is None:
                best_by_key[key] = c
                order_keys.append(key)
            elif _rank(c) > _rank(prev):
                best_by_key[key] = c

        selected: List[CandidateFile] = [best_by_key[k] for k in order_keys]

        if not selected:
            return selected

        def _internal(c: CandidateFile) -> str:
            return c.relative_path.split("::")[-1].replace("\\", "/").lstrip("/").lower()

        has_project_locres = any(
            (
                _internal(c).endswith(".locres")
                or c.format_name in (
                    "unreal_exe_loctext",
                    "unreal_uasset_ftext",
                    "unreal_uasset_datatable",
                )
            )
            and not _is_engine_internal_path(c.relative_path)
            for c in selected
        )
        if has_project_locres:
            selected = [c for c in selected if not _is_engine_internal_path(c.relative_path)]

        locres_dirs = {
            os.path.dirname(_internal(c))
            for c in selected
            if _internal(c).endswith(".locres")
        }
        if locres_dirs:
            filtered: List[CandidateFile] = []
            for c in selected:
                internal = _internal(c)
                if internal.endswith((".po", ".pot")):
                    parent_dir = os.path.dirname(internal)
                    if parent_dir in locres_dirs or any(
                        ld.startswith(parent_dir + "/") for ld in locres_dirs
                    ):
                        continue
                filtered.append(c)
            selected = filtered

        return selected

    def is_translatable_value(self, key: str, value: str) -> bool:
        return is_translatable_value(key, value)

    def inject(
        self,
        engine: EngineInfo,
        language_file: Optional[CandidateFile],
        skip_runtime_font: bool = False,
    ) -> InjectionResult:
        if self._aes_key is not None and engine.game_dir:
            register_game_aes_key(engine.game_dir, self._aes_key)
        return self.injector.inject(
            engine,
            skip_runtime_font=skip_runtime_font,
            custom_font_path=self._font_path,
            aes_key=self._aes_key,
        )

    def update_font(
        self,
        engine: EngineInfo,
        custom_font_path: Optional[str] = None,
    ) -> InjectionResult:
        if self._aes_key is not None and engine.game_dir:
            register_game_aes_key(engine.game_dir, self._aes_key)
        return self.injector.update_arabic_font(
            engine,
            custom_font_path=custom_font_path,
            aes_key=self._aes_key,
        )

    def requires_arabic_shaping(self, engine: EngineInfo) -> bool:
        if self._shaping_override is not None:
            return self._shaping_override
        return engine.requires_arabic_shaping

    def postprocess_translated_text(self, engine: EngineInfo, text: str) -> str:
        """تطبيق تثبيت BiDi لنصوص Unreal غير المشبّكة لمنع انجراف الصناديق لليسار."""
        if self.requires_arabic_shaping(engine):
            return text
        return stabilize_unreal_bidi_text(text)

    def postprocess_translated_entry(
        self,
        engine: EngineInfo,
        doc: object,
        path_tuple: tuple,
        text: str,
    ) -> str:
        """تشكيل نصوص TextRenderComponent ثلاثية الأبعاد بصرياً، وتثبيت BiDi فقط لباقي نصوص Unreal."""
        raw_data = getattr(doc, "raw_data", None)
        tr_paths = raw_data.get("text_render_paths") if isinstance(raw_data, dict) else None
        if tr_paths and path_tuple in tr_paths:
            return shape_unreal_text_render(text)
        return self.postprocess_translated_text(engine, text)
