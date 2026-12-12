# -*- coding: utf-8 -*-
"""محوّل محرك Ren'Py الكامل عبر واجهة GameEngineAdapter."""

import re
from typing import Any, Dict, List, Optional, Tuple

from core.models import CandidateFile, EngineInfo, InjectionResult
from engines.base import GameEngineAdapter
from engines.renpy.detector import RenPyDetector
from engines.renpy.injector import RenPyInjector
from engines.renpy.scanner import (
    RENPY_PLACEHOLDER_RE,
    RenPyLanguageScanner,
    is_translatable_value,
)


class RenPyAdapter(GameEngineAdapter):
    """تنفيذ واجهة GameEngineAdapter لمحرك Ren'Py (6.99 / 7.x / 8.x)."""

    def __init__(self) -> None:
        self.detector = RenPyDetector()
        self.scanner = RenPyLanguageScanner()
        self.injector = RenPyInjector()
        self._font_path: Optional[str] = None
        self.options: Dict[str, Any] = {}

    def configure(self, options: Optional[Dict[str, Any]] = None) -> None:
        super().configure(options)
        raw_font = self.options.get("font_path")
        self._font_path = str(raw_font).strip() if raw_font else None

    def detect(self, game_dir: str) -> EngineInfo:
        return self.detector.detect(game_dir)

    def scan_language_files(self, engine: EngineInfo) -> Tuple[List[CandidateFile], List[str]]:
        return self.scanner.scan(engine)

    def select_language_files(
        self,
        engine: EngineInfo,
        candidates: List[CandidateFile],
        min_score: int = 45,
    ) -> List[CandidateFile]:
        """تحديد كافة مصادر نصوص Ren'Py الصالحة للترجمة والدمج في الحزمة العربية."""
        return [
            c
            for c in candidates
            if c.score >= min_score and c.translatable_entries > 0
        ]

    def is_translatable_value(self, key: str, value: str) -> bool:
        return is_translatable_value(key, value)

    def get_extra_placeholder_pattern(self, engine: EngineInfo) -> Optional[re.Pattern]:
        return RENPY_PLACEHOLDER_RE

    def inject(
        self,
        engine: EngineInfo,
        language_file: Optional[CandidateFile],
        skip_runtime_font: bool = False,
    ) -> InjectionResult:
        return self.injector.inject(
            engine,
            skip_runtime_font=skip_runtime_font,
            custom_font_path=self._font_path,
        )

    def update_font(
        self,
        engine: EngineInfo,
        custom_font_path: Optional[str] = None,
    ) -> InjectionResult:
        return self.injector.update_arabic_font(engine, custom_font_path=custom_font_path)
