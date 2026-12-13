# -*- coding: utf-8 -*-
"""المنسّق العام لخط سير التعريب التلقائي (AutoTranslatorPipeline)."""

import inspect
import os
import re
import shutil
import threading
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from arabic.protector import mask_line, unmask_line, verify_placeholders
from arabic.shaper import process_text
from core.backup import (
    COMMIT_TMP_SUFFIX,
    BackupManager,
    GameProcessLock,
    TransactionJournal,
    atomic_copy_file,
    compute_sha256,
    is_file_likely_arabic,
)
from core.fonts import validate_custom_font_arg
from core.game_locator import resolve_existing_state_dir, resolve_game_root
from core.history import DevGamesHistory
from core.models import CandidateFile, EngineInfo, PipelineReport, TranslationStats
from engines.base import GameEngineAdapter
from engines.registry import detect_engine_adapter, get_default_adapter
from formats.assets_override_handler import (
    CAPTURED_TEXTS_FILENAME,
    load_captured_texts_file,
    merge_translations_into_override,
)
from formats.base import ParsedDocument, PathTuple
from formats.registry import get_format_handler
from translators.glossary import GamingGlossary
from translators.google_batch import (
    GoogleBatchTranslator,
    TranslationInterruptedError,
    TranslatorProvider,
)


ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_OVERLAY_FORMATS = (
    "unity_assets",
    "unity_code",
    "godot_pck",
    "godot_csharp",
    "renpy_game",
    "unreal_pak",
    "unreal_exe_loctext",
    "unreal_uasset_ftext",
    "unreal_uasset_datatable",
)


class AutoTranslatorPipeline:
    """يدير كل مراحل الفحص والنسخ الاحتياطي والترجمة والتشبيك والحقن تلقائياً."""

    MIN_CANDIDATE_SCORE = 45

    def __init__(
        self,
        adapter: Optional[GameEngineAdapter] = None,
        translator: Optional[TranslatorProvider] = None,
        shape_arabic: bool = True,
        adapters: Optional[Sequence[GameEngineAdapter]] = None,
        engine_options: Optional[Dict[str, object]] = None,
        use_glossary: bool = True,
        glossary_path: Optional[str] = None,
        glossary: Optional[GamingGlossary] = None,
        font_path: Optional[str] = None,
    ) -> None:
        self._fixed_adapter = adapter
        self._adapters = list(adapters) if adapters is not None else None
        self.adapter: GameEngineAdapter = adapter or get_default_adapter()
        self.translator = translator or GoogleBatchTranslator()
        self.shape_arabic = shape_arabic
        self.engine_options: Dict[str, object] = dict(engine_options or {})
        self.use_glossary = use_glossary
        self.glossary_path = glossary_path
        self._explicit_glossary = glossary
        raw_font = font_path if font_path is not None else self.engine_options.get("font_path")
        self.font_path: Optional[str] = str(raw_font).strip() if raw_font else None
        if self.font_path:
            self.engine_options["font_path"] = self.font_path

    def _resolve_glossary(self, game_dir: str, warnings: List[str]) -> GamingGlossary:
        """تحميل القاموس المناسب وفق إعدادات الخط وسلسلة الأولوية."""
        if self._explicit_glossary is not None:
            return self._explicit_glossary
        if self.use_glossary:
            return GamingGlossary.load(
                game_dir=game_dir,
                custom_glossary_path=self.glossary_path,
                use_default=True,
                use_global=True,
                use_game_glossary=True,
                warnings=warnings,
            )
        if self.glossary_path:
            return GamingGlossary.load(
                game_dir=None,
                custom_glossary_path=self.glossary_path,
                use_default=False,
                use_global=False,
                use_game_glossary=False,
                warnings=warnings,
            )
        return GamingGlossary()

    def _configure_adapter(self, adapter: GameEngineAdapter) -> None:
        configure = getattr(adapter, "configure", None)
        if callable(configure):
            opts = dict(self.engine_options)
            if self.font_path:
                opts["font_path"] = self.font_path
            configure(opts)

    def _resolve_adapter(self, game_dir: str) -> Tuple[GameEngineAdapter, EngineInfo]:
        """تحديد محوّل المحرك المناسب لمجلد اللعبة وتحديث self.adapter."""
        if self._fixed_adapter is not None:
            resolution = resolve_game_root(game_dir, adapters=[self._fixed_adapter])
            self.adapter = self._fixed_adapter
            self._configure_adapter(self._fixed_adapter)
            return self._fixed_adapter, resolution.engine
        adapter, engine = detect_engine_adapter(game_dir, adapters=self._adapters)
        self.adapter = adapter
        self._configure_adapter(adapter)
        return adapter, engine

    @staticmethod
    def _emit_status(
        status_cb: Optional[Callable[[str, str], None]],
        stage: str,
        detail: str,
    ) -> None:
        if status_cb is not None:
            status_cb(stage, detail)

    def scan(
        self,
        game_dir: str,
        status_cb: Optional[Callable[[str, str], None]] = None,
        _pre_resolved: Optional[Tuple[GameEngineAdapter, EngineInfo]] = None,
    ) -> PipelineReport:
        """فحص مجلد اللعبة واكتشاف المحرك وملفات اللغة المرشحة بدون تعديل أي ملف."""
        self._emit_status(status_cb, "detect", "جاري اكتشاف محرك اللعبة ومعمارية التشغيل...")
        if _pre_resolved is not None:
            adapter, engine = _pre_resolved
            self.adapter = adapter
            self._configure_adapter(adapter)
        else:
            adapter, engine = self._resolve_adapter(game_dir)

        effective_dir = engine.game_dir or os.path.abspath(game_dir)
        if (
            engine.supported
            and getattr(engine, "resolution_kind", "direct") in ("nested", "parent")
            and getattr(engine, "requested_dir", "")
        ):
            self._emit_status(
                status_cb,
                "detect",
                f"تم تحديد مجلد اللعبة الفعلي تلقائياً: {os.path.basename(effective_dir)}",
            )

        report = PipelineReport(engine=engine)
        for rw in getattr(engine, "risk_warnings", []):
            if rw not in report.warnings:
                report.warnings.append(rw)
        interrupted_summary = TransactionJournal.get_interrupted_session_summary(effective_dir)
        if interrupted_summary.get("needs_recovery"):
            report.warnings.append(
                "تنبيه أمان: توجد عملية التزام متوقفة أثناء الكتابة؛ ستتم استعادة الملفات الأصلية تلقائياً قبل المتابعة مع الحفاظ على التقدم."
            )
        elif interrupted_summary.get("has_interrupted"):
            done = interrupted_summary.get("completed_lines", 0)
            total = interrupted_summary.get("total_unique_lines", 0)
            pct = interrupted_summary.get("percent", 0)
            report.warnings.append(
                f"يوجد تقدم ترجمة محفوظ مسبقاً ({done}/{total} — {pct}%)؛ ملفات اللعبة سليمة ولم تُمس."
            )
        if not engine.supported:
            report.errors.append(engine.unsupported_reason)
            return report

        self._emit_status(
            status_cb,
            "scan",
            f"جاري فحص ملفات {engine.engine_name} والبحث عن مصادر النصوص...",
        )
        candidates, dll_hints = adapter.scan_language_files(engine)
        dll_hints = list(dll_hints)
        if (
            getattr(engine, "resolution_kind", "direct") in ("nested", "parent")
            and getattr(engine, "requested_dir", "")
        ):
            auto_hint = f"مجلد اللعبة المكتشف تلقائياً: {effective_dir}"
            if auto_hint not in dll_hints:
                dll_hints.insert(0, auto_hint)
        report.candidates = candidates
        report.dll_hints = dll_hints
        self._emit_status(
            status_cb,
            "select",
            f"جاري تقييم وترتيب الملفات المرشحة ({len(candidates)} ملف)...",
        )
        selected_files = adapter.select_language_files(
            engine, candidates, min_score=self.MIN_CANDIDATE_SCORE
        )
        if selected_files:
            report.selected_files = selected_files
            report.selected_file = selected_files[0]
            report.success = True
        else:
            for hint in dll_hints:
                if hint.startswith(("تحذير", "تنبيه")) and hint not in report.warnings:
                    report.warnings.append(hint)
            report.warnings.append(
                "لم يُعثر على ملف لغة بدرجة ثقة كافية (>= 45)؛ قد تكون النصوص مدمجة داخل ملفات اللعبة أو الكود."
            )
        return report

    def _resolve_clean_source(
        self, candidate: CandidateFile, warnings: List[str]
    ) -> Tuple[Optional[str], Optional[str]]:
        """تحديد ملف المصدر النظيف للقراءة مع حماية النسخة الإنجليزية لو كان الملف الحالي معرباً."""
        if candidate.skip_backup or candidate.format_name in _OVERLAY_FORMATS:
            return candidate.path, None

        bak_path = candidate.path + ".bak"
        if candidate.contains_arabic:
            if os.path.isfile(bak_path) and not is_file_likely_arabic(bak_path):
                warnings.append(
                    f"الملف '{candidate.relative_path}' يحتوي عربية مسبقاً؛ تم استخدام النسخة النظيفة '{os.path.basename(bak_path)}' كمصدر للترجمة."
                )
                return bak_path, None
            if os.path.isfile(candidate.path) and not is_file_likely_arabic(candidate.path):
                return candidate.path, None
            return None, (
                f"الملف '{candidate.relative_path}' معرّب مسبقاً ولا توجد نسخة .bak إنجليزية نظيفة بجانبه؛ "
                "تم الإيقاف الآمن لعدم إتلاف الترجمة الموجودة."
            )
        return candidate.path, None

    @staticmethod
    def _resolve_safe_staging_path(
        game_dir: str, staging_dir: str, selected: CandidateFile
    ) -> str:
        """ضمان بقاء مسار التجهيز المؤقت داخل مجلد staging/ ومنع اجتياز المسار أو الكتابة خارج المنطقة المعزولة."""
        abs_staging = os.path.abspath(staging_dir)
        _manifest_key, safe_rel = BackupManager.make_manifest_key(game_dir, selected.path)
        _drv, no_drv = os.path.splitdrive(safe_rel)
        clean_parts = [
            p for p in re.split(r"[\\/]+", no_drv) if p and p not in (".", "..")
        ]
        if not clean_parts:
            clean_parts = [os.path.basename(selected.path) or "staged_file"]
        candidate = os.path.abspath(os.path.join(abs_staging, *clean_parts))
        try:
            if os.path.commonpath([abs_staging, candidate]) == abs_staging:
                return candidate
        except ValueError:
            pass
        return os.path.abspath(
            os.path.join(abs_staging, "_external", os.path.basename(selected.path) or "staged_file")
        )

    def translate(
        self,
        game_dir: str,
        dry_run: bool = False,
        skip_inject: bool = False,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        status_cb: Optional[Callable[[str, str], None]] = None,
        clear_cache: bool = False,
    ) -> PipelineReport:
        """تشغيل دورة التعريب بنظام الالتزام الآمن على مرحلتين لحماية اللعبة عند انقطاع الكهرباء."""
        if dry_run:
            return self._translate_impl(
                game_dir,
                dry_run=True,
                skip_inject=skip_inject,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                status_cb=status_cb,
                clear_cache=False,
            )

        adapter, engine = self._resolve_adapter(game_dir)
        if not engine.supported:
            return PipelineReport(
                engine=engine,
                errors=[engine.unsupported_reason or "محرك اللعبة غير مدعوم."],
                success=False,
            )
        effective_dir = engine.game_dir or os.path.abspath(game_dir)

        try:
            with GameProcessLock(effective_dir):
                report = self._translate_impl(
                    effective_dir,
                    dry_run=False,
                    skip_inject=skip_inject,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                    status_cb=status_cb,
                    clear_cache=clear_cache,
                    _pre_resolved=(adapter, engine),
                )
                DevGamesHistory.record_translate_report(report, dry_run=False)
                return report
        except RuntimeError as exc:
            report = PipelineReport(
                engine=EngineInfo(engine_name="Unknown", game_dir=os.path.abspath(effective_dir), supported=False)
            )
            report.errors.append(str(exc))
            report.success = False
            return report

    def _translate_impl(
        self,
        game_dir: str,
        dry_run: bool = False,
        skip_inject: bool = False,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        status_cb: Optional[Callable[[str, str], None]] = None,
        clear_cache: bool = False,
        _pre_resolved: Optional[Tuple[GameEngineAdapter, EngineInfo]] = None,
    ) -> PipelineReport:
        pre_warnings: List[str] = []
        if not dry_run:
            recovered, rec_files, rec_warns = TransactionJournal.recover_if_interrupted_commit(game_dir)
            if recovered:
                pre_warnings.append(
                    f"تم اكتشاف انقطاع أثناء الالتزام السابق واستعادة ({len(rec_files)}) ملفاً لحالتها الأصلية بأمان مع الحفاظ على الكاش."
                )
            pre_warnings.extend(rec_warns)
            if clear_cache:
                TransactionJournal.clear_session(game_dir, clear_cache=True)

        # المرحلة 0: الفحص والقراءة فقط دون لمس ملفات اللعبة
        report = self.scan(game_dir, status_cb=status_cb, _pre_resolved=_pre_resolved)
        effective_dir = report.engine.game_dir or os.path.abspath(game_dir)
        if pre_warnings:
            report.warnings = pre_warnings + report.warnings
        if self.font_path:
            ok_font, font_err = validate_custom_font_arg(self.font_path)
            if not ok_font and font_err:
                report.warnings.append(
                    f"تحذير: {font_err}؛ سيتم استخدام الخط العربي الافتراضي."
                )
        if not report.engine.supported:
            return report

        adapter = self.adapter
        targets = report.selected_files or (
            [report.selected_file] if report.selected_file is not None else []
        )
        if not targets:
            report.errors.append(
                "لم يتم العثور على ملف لغة قياسي أو نصوص قابلة للاستخراج بدرجة ثقة كافية."
            )
            report.success = False
            return report

        prepared_files: List[Tuple[CandidateFile, object, ParsedDocument, List[Tuple[PathTuple, str, list]]]] = []
        stats = TranslationStats()
        unique_lines: List[str] = []
        seen_lines = set()
        self._emit_status(status_cb, "glossary", "جاري تحميل قاموس المصطلحات...")
        glossary = self._resolve_glossary(effective_dir, report.warnings)
        glossary_direct_seen: set = set()
        glossary_inline_seen: set = set()
        extra_placeholder_re = adapter.get_extra_placeholder_pattern(report.engine)

        for idx, selected in enumerate(targets, start=1):
            handler = get_format_handler(selected.format_name)
            if handler is None:
                report.errors.append(
                    f"تم اكتشاف ملف اللغة '{selected.relative_path}' بصيغة ({selected.format_name})، "
                    "وهذه الصيغة غير مدعومة حالياً."
                )
                report.success = False
                return report

            source_read_path, resolve_err = self._resolve_clean_source(selected, report.warnings)
            if resolve_err or not source_read_path:
                report.errors.append(resolve_err or "تعذر تحديد مصدر قراءة سليم.")
                report.success = False
                return report

            self._emit_status(
                status_cb,
                "read",
                f"جاري قراءة الملف ({idx}/{len(targets)}): {selected.relative_path}...",
            )
            doc = handler.load(source_read_path)
            if doc.game_dir is None:
                doc.game_dir = os.path.abspath(effective_dir)
            flat_items = doc.entries
            stats.total_keys += len(flat_items)
            parsed_entries: List[Tuple[PathTuple, str, list]] = []

            self._emit_status(
                status_cb,
                "extract",
                f"جاري استخراج النصوص ({idx}/{len(targets)}): {selected.relative_path} ({len(flat_items)} عنصر)...",
            )
            for path_tuple, flat_key, orig_val in flat_items:
                if not adapter.is_translatable_entry(doc, path_tuple, flat_key, orig_val):
                    continue
                stats.translatable_keys += 1
                line_records = self._prepare_line_records(
                    orig_val,
                    seen_lines,
                    unique_lines,
                    glossary=glossary,
                    glossary_direct_seen=glossary_direct_seen,
                    glossary_inline_seen=glossary_inline_seen,
                    extra_placeholder_re=extra_placeholder_re,
                )
                parsed_entries.append((path_tuple, orig_val, line_records))

            prepared_files.append((selected, handler, doc, parsed_entries))

        stats.glossary_hits = len(glossary_direct_seen) + len(glossary_inline_seen)
        stats.unique_lines = len(unique_lines) + len(glossary_direct_seen)
        report.stats = stats

        if dry_run:
            report.success = True
            return report

        # المرحلة 1: الترجمة في العزل التام مع حفظ كل دفعة بـ WAL + fsync (اللعبة لم تُمس بعد)
        cache_path = os.path.join(
            BackupManager.get_state_dir(effective_dir), "translation_cache.json"
        )
        existing_cache = GoogleBatchTranslator._load_cache(cache_path)
        initial_completed = sum(1 for ln in unique_lines if ln in existing_cache)
        target_meta = [
            {
                "relative_path": sel.relative_path,
                "format_name": sel.format_name,
                "sha256": compute_sha256(sel.path) if os.path.isfile(sel.path) else "",
            }
            for sel in targets
        ]
        session_state: Dict[str, object] = {
            "status": "translating",
            "total_unique_lines": len(unique_lines),
            "completed_lines": initial_completed,
            "targets": target_meta,
            "staged_files": [],
        }
        TransactionJournal.save_session(effective_dir, session_state)

        if cancel_event is not None and cancel_event.is_set():
            session_state["status"] = "paused"
            TransactionJournal.save_session(effective_dir, session_state)
            report.interrupted = True
            report.success = False
            report.warnings.append(
                f"تم حفظ التقدم ({initial_completed}/{len(unique_lines)}) وإيقاف العملية بأمان؛ ملفات اللعبة لم تُمس."
            )
            return report

        def _on_batch_saved(done_count: int, total_count: int) -> None:
            session_state["completed_lines"] = done_count
            TransactionJournal.save_session(effective_dir, session_state, write_prev=False)

        tr_kwargs: Dict[str, object] = {
            "source_lang": "en",
            "target_lang": "ar",
            "cache_path": cache_path,
            "progress_cb": progress_cb,
        }
        try:
            sig_params = inspect.signature(self.translator.translate_lines).parameters
            has_kwargs = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
            )
            if has_kwargs or "cancel_event" in sig_params:
                tr_kwargs["cancel_event"] = cancel_event
            if has_kwargs or "batch_saved_cb" in sig_params:
                tr_kwargs["batch_saved_cb"] = _on_batch_saved
        except (TypeError, ValueError):
            pass

        try:
            if unique_lines:
                self._emit_status(
                    status_cb,
                    "translate",
                    f"جاري ترجمة {len(unique_lines)} سطراً فريداً...",
                )
                translated_map, batches_sent, cached_count = self.translator.translate_lines(
                    unique_lines, **tr_kwargs
                )
            else:
                translated_map, batches_sent, cached_count = {}, 0, 0
        except (TranslationInterruptedError, KeyboardInterrupt) as exc:
            latest_cache = GoogleBatchTranslator._load_cache(cache_path)
            done_now = sum(1 for ln in unique_lines if ln in latest_cache)
            done_count = max(done_now, int(getattr(exc, "completed_lines", initial_completed)))
            session_state["status"] = "paused"
            session_state["completed_lines"] = done_count
            TransactionJournal.save_session(effective_dir, session_state)
            report.interrupted = True
            report.success = False
            report.warnings.append(
                f"تم حفظ التقدم ({done_count}/{len(unique_lines)}) وإيقاف العملية بأمان؛ ملفات اللعبة الأصلية سليمة ولم تُمس."
            )
            return report
        except Exception as exc:
            latest_cache = GoogleBatchTranslator._load_cache(cache_path)
            session_state["completed_lines"] = sum(1 for ln in unique_lines if ln in latest_cache)
            TransactionJournal.save_session(effective_dir, session_state)
            report.errors.append(
                f"انقطعت الترجمة ({exc})؛ تم حفظ التقدم المحقق حتى الآن ولم تُعدّل ملفات اللعبة."
            )
            report.success = False
            return report

        stats.batches_sent = batches_sent
        stats.cached_lines = cached_count
        stats.translated_lines = len(translated_map) + len(glossary_direct_seen)

        if cancel_event is not None and cancel_event.is_set():
            session_state["status"] = "paused"
            session_state["completed_lines"] = len(unique_lines)
            TransactionJournal.save_session(effective_dir, session_state)
            report.interrupted = True
            report.success = False
            report.warnings.append(
                f"تم حفظ كامل الترجمات ({len(unique_lines)}/{len(unique_lines)}) وإيقاف العملية قبل التطبيق؛ ملفات اللعبة لم تُمس."
            )
            return report

        # المرحلة 2: التحضير والتحقق في مجلد معزول (staging/) — اللعبة لا تزال سليمة 100%
        self._emit_status(
            status_cb,
            "stage",
            "جاري تجهيز وتجميع الملفات المترجمة في المنطقة المعزولة...",
        )
        session_state["status"] = "staging"
        session_state["completed_lines"] = len(unique_lines)
        TransactionJournal.save_session(effective_dir, session_state)

        staging_dir = TransactionJournal.get_staging_dir(effective_dir)
        if os.path.isdir(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)
        os.makedirs(staging_dir, exist_ok=True)

        should_shape = self.shape_arabic and adapter.requires_arabic_shaping(report.engine)
        direct_ops: List[Tuple[CandidateFile, str]] = []
        overlay_ops: List[Tuple[CandidateFile, object, ParsedDocument, Dict[PathTuple, str]]] = []
        staged_files_meta: List[Dict[str, str]] = []

        try:
            for pf_idx in range(len(prepared_files)):
                item = prepared_files[pf_idx]
                if item is None:
                    continue
                selected, handler, doc, parsed_entries = item
                replacements: Dict[PathTuple, str] = {}
                for path_tuple, orig_val, line_records in parsed_entries:
                    assembled_val = self._assemble_line_records(
                        orig_val,
                        line_records,
                        translated_map,
                        stats,
                        should_shape,
                        report.warnings,
                        key_label=".".join(map(str, path_tuple)),
                    )
                    replacements[path_tuple] = adapter.postprocess_translated_entry(
                        report.engine, doc, path_tuple, assembled_val
                    )

                is_overlay = selected.skip_backup or selected.format_name in _OVERLAY_FORMATS
                if is_overlay:
                    overlay_ops.append((selected, handler, doc, replacements))
                    prepared_files[pf_idx] = None  # type: ignore[call-overload]
                else:
                    staged_path = self._resolve_safe_staging_path(effective_dir, staging_dir, selected)
                    os.makedirs(os.path.dirname(staged_path), exist_ok=True)
                    handler.save(staged_path, doc, replacements)
                    if not os.path.isfile(staged_path) or os.path.getsize(staged_path) == 0:
                        raise RuntimeError(
                            f"فشل التحقق من الملف المجهز في المنطقة المعزولة: {selected.relative_path}"
                        )
                    direct_ops.append((selected, staged_path))
                    staged_files_meta.append(
                        {
                            "relative_path": selected.relative_path,
                            "staged_path": staged_path,
                            "sha256": compute_sha256(staged_path),
                        }
                    )
                    prepared_files[pf_idx] = None  # type: ignore[call-overload]
        except Exception as exc:
            shutil.rmtree(staging_dir, ignore_errors=True)
            session_state["status"] = "paused"
            TransactionJournal.save_session(effective_dir, session_state)
            report.errors.append(
                f"فشل تجهيز الملفات المترجمة في المنطقة المعزولة ({exc})؛ لم تُمس ملفات اللعبة الأصلية."
            )
            report.success = False
            return report

        session_state["staged_files"] = staged_files_meta
        # المرحلة 3: الالتزام الذري السريع (نسخ احتياطي أولاً -> استبدال ذري -> تطبيق overlays -> حقن)
        self._emit_status(
            status_cb,
            "commit",
            "جاري حفظ النسخة الاحتياطية وتطبيق الملفات وحقن الخط...",
        )
        session_state["status"] = "committing"
        TransactionJournal.mark_tmp_cleanup_needed(effective_dir)
        TransactionJournal.save_session(effective_dir, session_state)

        try:
            for selected, _ in direct_ops:
                _, bak_warnings = BackupManager.backup_file(effective_dir, selected.path)
                report.warnings.extend(bak_warnings)

            for selected, staged_path in direct_ops:
                atomic_copy_file(staged_path, selected.path, tmp_suffix=COMMIT_TMP_SUFFIX)

            if any(sel.format_name == "renpy_game" for sel, _, _, _ in overlay_ops):
                from formats.renpy_handler import clear_renpy_staging

                clear_renpy_staging(effective_dir)

            if any(
                sel.format_name in (
                    "unreal_pak",
                    "unreal_exe_loctext",
                    "unreal_uasset_ftext",
                    "unreal_uasset_datatable",
                )
                for sel, _, _, _ in overlay_ops
            ):
                from formats.unreal_pak_handler import clear_unreal_staging

                clear_unreal_staging(effective_dir)

            for selected, handler, doc, replacements in overlay_ops:
                handler.save(selected.path, doc, replacements)

            injection = adapter.inject(
                report.engine, report.selected_file, skip_runtime_font=skip_inject
            )
        except Exception as exc:
            _, rb_warns = BackupManager.rollback(effective_dir)
            report.warnings.extend(rb_warns)
            report.errors.append(
                f"حدث خلل أثناء التطبيق وتمت استعادة اللعبة لحالتها الأصلية بأمان مع حفظ الترجمات: {exc}"
            )
            report.success = False
            return report

        TransactionJournal.clear_session(effective_dir, clear_cache=False)
        report.injection = injection
        if getattr(injection, "warnings", None):
            report.warnings.extend(injection.warnings)
        if not injection.success:
            report.warnings.append(injection.message)
        report.success = True
        return report

    @staticmethod
    def _prepare_line_records(
        orig_val: str,
        seen_lines: set,
        unique_lines: List[str],
        glossary: Optional[GamingGlossary] = None,
        glossary_direct_seen: Optional[set] = None,
        glossary_inline_seen: Optional[set] = None,
        extra_placeholder_re: Optional[re.Pattern] = None,
    ) -> list:
        parts = re.split(r"(\r\n|\n|\r)", orig_val)
        line_records = []
        for idx, part in enumerate(parts):
            if idx % 2 == 1:
                line_records.append(("sep", part))
                continue

            masked_obj = mask_line(part, extra_re=extra_placeholder_re)
            if not ASCII_LETTER_RE.search(masked_obj.masked):
                line_records.append(("raw", part))
                continue

            if glossary is not None and not glossary.is_empty:
                exact_core = glossary.match_exact_ui_masked(masked_obj)
                if exact_core is not None:
                    line_records.append(("glossary_exact", masked_obj, exact_core))
                    if glossary_direct_seen is not None:
                        glossary_direct_seen.add((masked_obj.masked, exact_core))
                    continue

                inline_masked, inline_hit = glossary.apply_inline_terms(masked_obj)
                if inline_hit:
                    if not ASCII_LETTER_RE.search(inline_masked.masked):
                        line_records.append(("glossary_exact", inline_masked, inline_masked.masked))
                        if glossary_direct_seen is not None:
                            glossary_direct_seen.add((masked_obj.masked, inline_masked.masked))
                        continue

                    line_records.append(("trans", inline_masked))
                    if inline_masked.masked not in seen_lines:
                        seen_lines.add(inline_masked.masked)
                        unique_lines.append(inline_masked.masked)
                    if glossary_inline_seen is not None:
                        glossary_inline_seen.add(inline_masked.masked)
                    continue

            line_records.append(("trans", masked_obj))
            if masked_obj.masked not in seen_lines:
                seen_lines.add(masked_obj.masked)
                unique_lines.append(masked_obj.masked)
        return line_records

    @staticmethod
    def _assemble_line_records(
        orig_val: str,
        line_records: list,
        translated_map: Dict[str, str],
        stats: TranslationStats,
        should_shape: bool,
        warnings: List[str],
        key_label: str,
    ) -> str:
        chunks: List[str] = []
        for item in line_records:
            kind = item[0]
            if kind in ("sep", "raw"):
                chunks.append(item[1])
            else:
                masked_obj = item[1]
                trans_core = (
                    item[2]
                    if kind == "glossary_exact"
                    else translated_map.get(masked_obj.masked, masked_obj.masked)
                )
                unmasked, repairs = unmask_line(
                    trans_core,
                    masked_obj.placeholders,
                    masked_obj.lead_ws,
                    masked_obj.trail_ws,
                )
                stats.repaired_placeholders += repairs
                missing = verify_placeholders(masked_obj.placeholders, unmasked)
                if missing:
                    warnings.append(
                        f"فقدان متغيرات في مفتاح ({key_label}): {missing}؛ تم الإبقاء على الأصل الآمن."
                    )
                    return orig_val
                chunks.append(unmasked)
        assembled = "".join(chunks)
        return process_text(assembled) if should_shape else assembled

    def translate_captured_texts(
        self,
        game_dir: str,
        skip_inject: bool = False,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        status_cb: Optional[Callable[[str, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        clear_cache: bool = False,
    ) -> PipelineReport:
        """استيراد وترجمة النصوص الملتقطة وقت التشغيل (arabic_captured_texts.txt) ودمجها في ArabicOverride.json."""
        self._emit_status(status_cb, "detect", "جاري اكتشاف محرك اللعبة ومعمارية التشغيل...")
        adapter, engine = self._resolve_adapter(game_dir)
        if not engine.supported:
            return PipelineReport(
                engine=engine,
                errors=[engine.unsupported_reason or "محرك اللعبة غير مدعوم."],
                success=False,
            )
        abs_dir = os.path.abspath(engine.game_dir or game_dir)
        try:
            with GameProcessLock(abs_dir):
                return self._translate_captured_texts_impl(
                    abs_dir,
                    skip_inject=skip_inject,
                    progress_cb=progress_cb,
                    status_cb=status_cb,
                    cancel_event=cancel_event,
                    clear_cache=clear_cache,
                    _pre_resolved=(adapter, engine),
                )
        except RuntimeError as exc:
            report = PipelineReport(
                engine=EngineInfo(engine_name="Unknown", game_dir=abs_dir, supported=False)
            )
            report.errors.append(str(exc))
            report.success = False
            return report

    def _translate_captured_texts_impl(
        self,
        abs_dir: str,
        skip_inject: bool = False,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        status_cb: Optional[Callable[[str, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        clear_cache: bool = False,
        _pre_resolved: Optional[Tuple[GameEngineAdapter, EngineInfo]] = None,
    ) -> PipelineReport:
        if _pre_resolved is not None:
            adapter, engine = _pre_resolved
            self.adapter = adapter
            self._configure_adapter(adapter)
        else:
            self._emit_status(status_cb, "detect", "جاري اكتشاف محرك اللعبة ومعمارية التشغيل...")
            adapter, engine = self._resolve_adapter(abs_dir)
        report = PipelineReport(engine=engine, success=False)
        if not engine.supported:
            report.errors.append(engine.unsupported_reason or "محرك اللعبة غير مدعوم.")
            return report

        captured_path = os.path.join(abs_dir, CAPTURED_TEXTS_FILENAME)
        if not os.path.isfile(captured_path):
            report.errors.append(
                f"لم يُعثر على ملف النصوص الملتقطة '{CAPTURED_TEXTS_FILENAME}' داخل مجلد اللعبة؛ "
                "شغّل اللعبة أولاً لالتقاط أي نصوص ديناميكية غير مترجمة."
            )
            return report

        if os.path.isdir(BackupManager.get_state_dir(abs_dir)):
            did_rec, restored, rec_warnings = TransactionJournal.recover_if_interrupted_commit(abs_dir)
            report.warnings.extend(rec_warnings)
            if did_rec and restored:
                report.warnings.append(
                    f"تمت استعادة {len(restored)} ملفاً تلقائياً بعد توقف التزام سابق قبل ترجمة النصوص الملتقطة."
                )

        if clear_cache:
            TransactionJournal.clear_session(abs_dir, clear_cache=True)

        self._emit_status(
            status_cb,
            "read",
            f"جاري قراءة النصوص الملتقطة من {CAPTURED_TEXTS_FILENAME}...",
        )
        raw_captured = load_captured_texts_file(captured_path)
        stats = TranslationStats(total_keys=len(raw_captured))
        unique_lines: List[str] = []
        seen_lines = set()
        prepared: List[Tuple[str, list]] = []
        glossary = self._resolve_glossary(abs_dir, report.warnings)
        glossary_direct_seen: set = set()
        glossary_inline_seen: set = set()
        extra_placeholder_re = adapter.get_extra_placeholder_pattern(engine)

        self._emit_status(
            status_cb,
            "extract",
            f"جاري استخراج وتجهيز النصوص الملتقطة ({len(raw_captured)} سطر)...",
        )
        for text in raw_captured:
            if not adapter.is_translatable_value("captured", text):
                continue
            stats.translatable_keys += 1
            records = self._prepare_line_records(
                text,
                seen_lines,
                unique_lines,
                glossary=glossary,
                glossary_direct_seen=glossary_direct_seen,
                glossary_inline_seen=glossary_inline_seen,
                extra_placeholder_re=extra_placeholder_re,
            )
            prepared.append((text, records))

        if not prepared:
            report.stats = stats
            report.errors.append(
                f"ملف '{CAPTURED_TEXTS_FILENAME}' لا يحتوي على نصوص إنجليزية قابلة للترجمة."
            )
            return report

        stats.glossary_hits = len(glossary_direct_seen) + len(glossary_inline_seen)
        stats.unique_lines = len(unique_lines) + len(glossary_direct_seen)
        report.stats = stats

        if cancel_event is not None and cancel_event.is_set():
            report.interrupted = True
            report.success = False
            report.warnings.append("تم إيقاف ترجمة النصوص الملتقطة بأمان قبل الإرسال.")
            return report

        cache_path = os.path.join(
            BackupManager.get_state_dir(abs_dir), "translation_cache.json"
        )
        tr_kwargs: Dict[str, object] = {
            "source_lang": "en",
            "target_lang": "ar",
            "cache_path": cache_path,
            "progress_cb": progress_cb,
        }
        try:
            sig_params = inspect.signature(self.translator.translate_lines).parameters
            has_kwargs = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
            )
            if has_kwargs or "cancel_event" in sig_params:
                tr_kwargs["cancel_event"] = cancel_event
        except (TypeError, ValueError):
            pass

        try:
            if unique_lines:
                self._emit_status(
                    status_cb,
                    "translate",
                    f"جاري ترجمة {len(unique_lines)} نصاً ملتقطاً...",
                )
                translated_map, batches_sent, cached_count = self.translator.translate_lines(
                    unique_lines, **tr_kwargs
                )
            else:
                translated_map, batches_sent, cached_count = {}, 0, 0
        except (TranslationInterruptedError, KeyboardInterrupt):
            report.interrupted = True
            report.success = False
            report.warnings.append(
                "تم حفظ التقدم المحقق في الكاش وإيقاف ترجمة النصوص الملتقطة بأمان."
            )
            return report
        except Exception as exc:
            report.errors.append(f"تعذر إكمال ترجمة النصوص الملتقطة: {exc}")
            report.success = False
            return report

        if cancel_event is not None and cancel_event.is_set():
            report.interrupted = True
            report.success = False
            report.warnings.append("تم حفظ الترجمات المكتملة في الكاش وإيقاف الدمج بأمان.")
            return report

        stats.batches_sent = batches_sent
        stats.cached_lines = cached_count
        stats.translated_lines = len(translated_map) + len(glossary_direct_seen)

        should_shape = self.shape_arabic and adapter.requires_arabic_shaping(engine)
        new_by_source: Dict[str, str] = {}
        for idx, (orig_val, records) in enumerate(prepared):
            assembled_val = self._assemble_line_records(
                orig_val,
                records,
                translated_map,
                stats,
                should_shape,
                report.warnings,
                key_label=f"captured_{idx}",
            )
            new_by_source[orig_val] = adapter.postprocess_translated_text(engine, assembled_val)

        try:
            self._emit_status(
                status_cb,
                "commit",
                "جاري دمج الترجمات في ArabicOverride.json...",
            )
            override_path = merge_translations_into_override(
                abs_dir,
                new_by_source=new_by_source,
                source_label=CAPTURED_TEXTS_FILENAME,
                warnings=report.warnings,
            )
            report.warnings.append(
                f"تم دمج {len(new_by_source)} نصاً مترجماً من {CAPTURED_TEXTS_FILENAME} في {os.path.basename(override_path)}."
            )

            if not skip_inject:
                injection = adapter.inject(engine, None, skip_runtime_font=False)
                report.injection = injection
                if getattr(injection, "warnings", None):
                    report.warnings.extend(injection.warnings)
                if not injection.success:
                    report.warnings.append(injection.message)
        except Exception as exc:
            report.errors.append(f"حدث خطأ أثناء دمج النصوص الملتقطة: {exc}")
            report.success = False
            return report

        report.success = True
        return report

    def update_font(self, game_dir: str, font_path: Optional[str] = None) -> PipelineReport:
        """إضافة أو تحديث الخط العربي الافتراضي أو المختار على لعبة معرّبة مسبقاً دون تعديل نصوصها."""
        adapter, engine = self._resolve_adapter(game_dir)
        if not engine.supported:
            abs_input = os.path.abspath(game_dir)
            if (
                getattr(engine, "resolution_kind", "direct") != "ambiguous"
                and os.path.isdir(BackupManager.get_state_dir(abs_input))
            ):
                try:
                    with GameProcessLock(abs_input):
                        pass
                except RuntimeError as exc:
                    report = PipelineReport(engine=engine, success=False)
                    report.errors.append(str(exc))
                    return report
            report = PipelineReport(engine=engine, success=False)
            report.errors.append(engine.unsupported_reason or "محرك اللعبة غير مدعوم.")
            return report
        effective_dir = engine.game_dir or os.path.abspath(game_dir)
        try:
            with GameProcessLock(effective_dir):
                report = PipelineReport(engine=engine, success=False)
                chosen_font = font_path if font_path is not None else self.font_path
                if chosen_font:
                    ok_font, font_err = validate_custom_font_arg(chosen_font)
                    if not ok_font:
                        report.errors.append(font_err or f"ملف الخط المحدد غير صالح: '{chosen_font}'")
                        report.success = False
                        return report
                injection = adapter.update_font(engine, custom_font_path=chosen_font)
                report.injection = injection
                if getattr(injection, "warnings", None):
                    report.warnings.extend(injection.warnings)
                report.success = injection.success
                if not injection.success:
                    report.errors.append(injection.message)
                return report
        except RuntimeError as exc:
            report = PipelineReport(
                engine=EngineInfo(engine_name="Unknown", game_dir=os.path.abspath(effective_dir), supported=False)
            )
            report.errors.append(str(exc))
            report.success = False
            return report

    @staticmethod
    def rollback(game_dir: str, clear_cache: bool = False) -> Tuple[List[str], List[str]]:
        resolved_dir, resolve_err = resolve_existing_state_dir(game_dir)
        if resolve_err or not resolved_dir:
            return [], [resolve_err or "تعذر تحديد مجلد اللعبة للاسترجاع."]
        if not os.path.isdir(resolved_dir):
            return BackupManager.rollback(resolved_dir, clear_cache=clear_cache)
        try:
            with GameProcessLock(resolved_dir):
                restored, warnings = BackupManager.rollback(resolved_dir, clear_cache=clear_cache)
                DevGamesHistory.mark_rolled_back(resolved_dir)
                return restored, warnings
        except RuntimeError as exc:
            return [], [str(exc)]

    @staticmethod
    def recover(game_dir: str) -> Tuple[bool, List[str], List[str]]:
        resolved_dir, resolve_err = resolve_existing_state_dir(game_dir)
        if resolve_err or not resolved_dir:
            return False, [], [resolve_err or "تعذر تحديد مجلد اللعبة للاستعادة."]
        return TransactionJournal.recover_if_interrupted_commit(resolved_dir)
