# -*- coding: utf-8 -*-
"""هياكل البيانات الموحدة بين جميع مراحل خط العمل والمحركات."""

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Optional, Type, TypeVar


_T = TypeVar("_T")


def _construct_dataclass(dc_cls: Type[_T], payload: Optional[Dict[str, Any]]) -> _T:
    valid_names = {f.name for f in fields(dc_cls)}
    filtered = {k: v for k, v in (payload or {}).items() if k in valid_names}
    return dc_cls(**filtered)


@dataclass
class EngineInfo:
    """معلومات المحرك والمعمارية المكتشفة لمجلد اللعبة."""

    engine_name: str
    supported: bool
    game_dir: str
    architecture: str = "unknown"
    scripting_backend: str = "unknown"
    exe_path: Optional[str] = None
    data_dir: Optional[str] = None
    managed_dir: Optional[str] = None
    il2cpp_metadata_path: Optional[str] = None
    il2cpp_interop_dir: Optional[str] = None
    mod_loader: str = "none"
    has_tmp: bool = False
    has_ugui: bool = False
    requires_arabic_shaping: bool = True
    unsupported_reason: str = ""
    unity_version: str = ""
    localization_systems: List[str] = field(default_factory=list)
    risk_warnings: List[str] = field(default_factory=list)
    requested_dir: str = ""
    resolution_kind: str = "direct"
    discovered_game_dirs: List[Dict[str, str]] = field(default_factory=list)


@dataclass
class CandidateFile:
    """ملف لغة مرشح مع نتيجة التقييم وأسبابه."""

    path: str
    relative_path: str
    format_name: str
    score: int
    reasons: List[str] = field(default_factory=list)
    dll_matched: bool = False
    contains_arabic: bool = False
    total_entries: int = 0
    translatable_entries: int = 0
    skip_backup: bool = False


@dataclass
class LocalizationEntry:
    """عنصر نصي مستخرج من ملف اللغة."""

    key: str
    value: str
    translatable: bool = True


@dataclass
class TranslationStats:
    """إحصائيات عملية الترجمة والحماية."""

    total_keys: int = 0
    translatable_keys: int = 0
    unique_lines: int = 0
    cached_lines: int = 0
    translated_lines: int = 0
    repaired_placeholders: int = 0
    batches_sent: int = 0
    glossary_hits: int = 0


@dataclass
class InjectionResult:
    """نتيجة بناء وحقن الخط العربي وقت التشغيل."""

    success: bool
    method: str
    compiled_dll: Optional[str] = None
    output_files: List[str] = field(default_factory=list)
    message: str = ""
    warnings: List[str] = field(default_factory=list)


@dataclass
class PipelineReport:
    """التقرير النهائي الشامل لعملية الفحص أو التعريب."""

    engine: EngineInfo
    candidates: List[CandidateFile] = field(default_factory=list)
    selected_file: Optional[CandidateFile] = None
    selected_files: List[CandidateFile] = field(default_factory=list)
    dll_hints: List[str] = field(default_factory=list)
    stats: Optional[TranslationStats] = None
    injection: Optional[InjectionResult] = None
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    success: bool = False
    interrupted: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """تحويل التقرير إلى قاموس قابل للتسلسل بصيغة JSON."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PipelineReport":
        """إعادة بناء PipelineReport من قاموس ناتج عن to_dict."""
        raw = dict(data or {})
        eng_raw = dict(raw.get("engine") or {})
        eng_raw.setdefault("engine_name", "unknown")
        eng_raw.setdefault("supported", False)
        eng_raw.setdefault("game_dir", "")
        engine = _construct_dataclass(EngineInfo, eng_raw)

        candidates = [
            _construct_dataclass(CandidateFile, item)
            for item in (raw.get("candidates") or [])
            if isinstance(item, dict)
        ]
        selected_raw = raw.get("selected_file")
        selected_file = (
            _construct_dataclass(CandidateFile, selected_raw)
            if isinstance(selected_raw, dict)
            else None
        )
        selected_files = [
            _construct_dataclass(CandidateFile, item)
            for item in (raw.get("selected_files") or [])
            if isinstance(item, dict)
        ]
        stats_raw = raw.get("stats")
        stats = (
            _construct_dataclass(TranslationStats, stats_raw)
            if isinstance(stats_raw, dict)
            else None
        )
        inj_raw = raw.get("injection")
        if isinstance(inj_raw, dict):
            inj_copy = dict(inj_raw)
            inj_copy.setdefault("success", False)
            inj_copy.setdefault("method", "none")
            injection: Optional[InjectionResult] = _construct_dataclass(InjectionResult, inj_copy)
        else:
            injection = None

        return cls(
            engine=engine,
            candidates=candidates,
            selected_file=selected_file,
            selected_files=selected_files,
            dll_hints=list(raw.get("dll_hints") or []),
            stats=stats,
            injection=injection,
            warnings=list(raw.get("warnings") or []),
            errors=list(raw.get("errors") or []),
            success=bool(raw.get("success", False)),
            interrupted=bool(raw.get("interrupted", False)),
        )
