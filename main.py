# -*- coding: utf-8 -*-
"""نقطة الدخول الرسمية لأداة التعريب التلقائية للألعاب والبرامج."""

import argparse
import json
import os
import sys
import threading

def _configure_console_utf8() -> None:
    """ضبط تدفقات الطرفية (stdout/stderr/stdin) على UTF-8 بأمان دون كسر التدفقات المقيّدة."""
    for stream_name in ("stdout", "stderr", "stdin"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError, AttributeError):
                pass


_configure_console_utf8()

# ضمان إتاحة الاستيراد النسبي عند التشغيل المباشر للملف
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.backup import TransactionJournal
from core.fonts import validate_custom_font_arg
from core.history import DevGamesHistory
from core.pipeline import AutoTranslatorPipeline


def _print_scan_report(report) -> None:
    eng = report.engine
    print("=== نتيجة فحص المحرك ===")
    print(f"المحرك: {eng.engine_name} | مدعوم: {'نعم' if eng.supported else 'لا'}")
    print(f"المعمارية: {eng.architecture} | نظام البناء: {eng.scripting_backend}")
    if getattr(eng, "resolution_kind", "direct") in ("nested", "parent") and getattr(eng, "requested_dir", ""):
        print(f"مجلد اللعبة المكتشف تلقائياً: {eng.game_dir} (من: {eng.requested_dir})")
    if eng.engine_name.lower() == "unity" or eng.has_tmp or eng.has_ugui:
        print(f"TextMeshPro: {'نعم' if eng.has_tmp else 'لا'} | UGUI: {'نعم' if eng.has_ugui else 'لا'}")
    u_ver = getattr(eng, "unity_version", "")
    loc_sys = getattr(eng, "localization_systems", [])
    if u_ver:
        print(f"إصدار Unity: {u_ver}")
    if loc_sys:
        print(f"أنظمة التعريب/الحزم المكتشفة: {', '.join(loc_sys)}")
    if eng.exe_path:
        print(f"الملف التنفيذي: {eng.exe_path}")
    if eng.data_dir:
        print(f"مجلد البيانات: {eng.data_dir}")

    discovered_games = getattr(eng, "discovered_game_dirs", None) or []
    if getattr(eng, "resolution_kind", "") == "ambiguous" and discovered_games:
        print(f"\n=== الألعاب المكتشفة داخل المجلد ({len(discovered_games)}) ===")
        for idx, g in enumerate(discovered_games, start=1):
            print(
                f"  [{idx}] {g.get('relative_path', '')} | {g.get('engine_name', '')} "
                f"({g.get('architecture', '')}) -> {g.get('game_dir', '')}"
            )

    if report.dll_hints:
        print(f"\n=== أدلة اللغة المستخرجة ({len(report.dll_hints)}) ===")
        for h in report.dll_hints[:12]:
            print(f"  - {h}")

    if report.candidates:
        print(f"\n=== أعلى ملفات اللغة المرشحة ({len(report.candidates)}) ===")
        for idx, c in enumerate(report.candidates[:5], start=1):
            print(
                f"  [{idx}] الدرجة: {c.score}/100 | الصيغة: {c.format_name} | "
                f"قابل للترجمة: {c.translatable_entries}/{c.total_entries} | {c.relative_path}"
            )
            for reason in c.reasons:
                print(f"       • {reason}")

    if report.selected_file:
        print(f"\n>> الملف الفائز المختار تلقائياً: {report.selected_file.relative_path} (الدرجة: {report.selected_file.score}/100)")
        print(f"   المسار: {report.selected_file.path}")
        if len(report.selected_files) > 1:
            print(f">> المصادر الإضافية المختارة للدمج ({len(report.selected_files) - 1}):")
            for extra in report.selected_files[1:]:
                print(f"   + {extra.relative_path} [{extra.format_name}] (الدرجة: {extra.score}/100)")
                print(f"     المسار: {extra.path}")

    interrupted = TransactionJournal.get_interrupted_session_summary(eng.game_dir)
    if interrupted.get("has_interrupted"):
        done = interrupted.get("completed_lines", 0)
        total = interrupted.get("total_unique_lines", 0)
        pct = interrupted.get("percent", 0)
        print(
            f"\n[أمان الجلسة] تقدم ترجمة محفوظ: {done}/{total} ({pct}%) | الحالة: {interrupted.get('status')}"
        )

    for w in report.warnings:
        print(f"[تحذير] {w}")
    for e in report.errors:
        print(f"[خطأ] {e}")


def main(argv=None) -> int:
    _configure_console_utf8()
    parser = argparse.ArgumentParser(
        description="أداة التعريب التلقائية للألعاب (اكتشاف، نسخ احتياطي، ترجمة مجمعة، تشبيك، وحقن)."
    )
    sub = parser.add_subparsers(dest="command", required=False)

    p_gui = sub.add_parser("gui", help="تشغيل الواجهة الرسومية (الوضع الافتراضي)")
    p_gui.add_argument("game_dir", nargs="?", default="", help="مسار مجلد اللعبة الاختياري")

    p_scan = sub.add_parser("scan", help="فحص اللعبة واكتشاف ملف اللغة بدون تعديل")
    p_scan.add_argument("game_dir", help="مسار مجلد اللعبة")
    p_scan.add_argument(
        "--fast-scan",
        "--no-deep-scan",
        action="store_true",
        dest="fast_scan",
        help="Unity: تعطيل الفحص العميق وإيقاف البحث عند وجود ملف لغة خارجي قوي",
    )
    p_scan.add_argument(
        "--aes-key",
        default=None,
        help="Unreal: مفتاح فك تشفير حزم .pak (Hex 64 خانة أو Base64)",
    )

    p_sw = sub.add_parser("scan-worker", help=argparse.SUPPRESS)
    p_sw.add_argument("game_dir", help="مسار مجلد اللعبة")
    p_sw.add_argument(
        "--fast-scan",
        "--no-deep-scan",
        action="store_true",
        dest="fast_scan",
    )
    p_sw.add_argument("--aes-key", default=None)

    p_tr = sub.add_parser("translate", help="تشغيل التعريب والحقن التلقائي الكامل")
    p_tw = sub.add_parser("translate-worker", help=argparse.SUPPRESS)
    for sp in (p_tr, p_tw):
        sp.add_argument("game_dir", help="مسار مجلد اللعبة")
        sp.add_argument("--dry-run", action="store_true", help="معاينة الإحصائيات بدون ترجمة أو تعديل")
        sp.add_argument("--skip-inject", action="store_true", help="ترجمة النصوص فقط بدون بناء/حقن الخط")
        sp.add_argument("--no-shape", action="store_true", help="عدم تشبيك الحروف وعكس الاتجاه")
        sp.add_argument(
            "--fast-scan",
            "--no-deep-scan",
            action="store_true",
            dest="fast_scan",
            help="Unity: تعطيل الفحص العميق وإيقاف البحث عند وجود ملف لغة خارجي قوي",
        )
        sp.add_argument(
            "--aes-key",
            default=None,
            help="Unreal: مفتاح فك تشفير حزم .pak (Hex 64 خانة أو Base64)",
        )
        sp.add_argument(
            "--no-rpgmaker-text-fix",
            action="store_true",
            help="RPG Maker: عدم نشر إضافة رسم الحوار العربي متصلاً (AutoTranslator_ArabicText.js)",
        )
        sp.add_argument(
            "--rpgmaker-text-mode",
            choices=("word", "line"),
            default="word",
            help="RPG Maker: رسم الحوار كلمةً كلمة (word، افتراضي) أو المقطع كاملاً (line)",
        )
        sp.add_argument(
            "--font",
            default=None,
            help="معرّف خط مدمج (noto_kufi, noto_sans, vazirmatn, amiri, ibm_plex) أو مسار خط TTF/OTF",
        )

    p_rb = sub.add_parser("rollback", help="استرجاع النسخة الأصلية للملفات المعدّلة")
    p_rb.add_argument("game_dir", help="مسار مجلد اللعبة")
    p_rb.add_argument(
        "--clear-cache",
        action="store_true",
        help="حذف كاش الترجمة المحفوظ (translation_cache.json) أيضاً مع الاسترجاع",
    )

    p_rec = sub.add_parser(
        "recover",
        help="فحص واستعادة أي عملية كتابة متوقفة عند انقطاع الكهرباء مع الحفاظ على التقدم",
    )
    p_rec.add_argument("game_dir", help="مسار مجلد اللعبة")

    p_uf = sub.add_parser("update-font", help="إضافة أو تحديث الخط العربي الافتراضي على لعبة معرّبة مسبقاً")
    p_uf.add_argument("game_dir", help="مسار مجلد اللعبة")
    p_uf.add_argument("--font", default=None, help="مسار خط TTF/OTF مخصص اختياري")
    p_uf.add_argument(
        "--no-rpgmaker-text-fix",
        action="store_true",
        help="RPG Maker: عدم نشر إضافة رسم الحوار العربي متصلاً",
    )
    p_uf.add_argument("--rpgmaker-text-mode", choices=("word", "line"), default="word")

    p_cap = sub.add_parser(
        "translate-captured",
        help="ترجمة arabic_captured_texts.txt ودمجه في ArabicOverride.json",
    )
    p_cap.add_argument("game_dir", help="مسار مجلد اللعبة")
    p_cap.add_argument("--skip-inject", action="store_true", help="تحديث ArabicOverride.json فقط دون إعادة الحقن")
    p_cap.add_argument("--no-shape", action="store_true", help="عدم تشبيك الحروف وعكس الاتجاه")

    p_hist = sub.add_parser(
        "history",
        help="عرض سجل الألعاب المعرّبة وعددها لكل محرك",
    )
    p_hist.add_argument("--engine", default=None, help="تصفية حسب اسم المحرك (مثل Unity أو Ren'Py)")
    p_hist.add_argument("--json", action="store_true", dest="as_json", help="طباعة السجل بصيغة JSON")

    for sp in (p_tr, p_cap, p_tw):
        sp.add_argument(
            "--glossary",
            default=None,
            help="مسار ملف قاموس مخصص (JSON) لتعريف مصطلحات وأسماء إضافية",
        )
        sp.add_argument(
            "--no-glossary",
            action="store_true",
            help="تعطيل قاموس مصطلحات الألعاب التلقائي (باستثناء --glossary إن مُرّر)",
        )
        sp.add_argument(
            "--clear-cache",
            action="store_true",
            help="حذف كاش الترجمة المحفوظ مسبقاً وإعادة الترجمة من الصفر",
        )

    args = parser.parse_args(argv)
    if args.command in (None, "gui"):
        from ui.gui import launch_gui

        return launch_gui(getattr(args, "game_dir", "") or "")

    font_arg = getattr(args, "font", None)
    if args.command in ("translate", "translate-worker", "update-font") and font_arg:
        ok_font, err_font = validate_custom_font_arg(font_arg)
        if not ok_font:
            if args.command == "translate-worker":
                print(json.dumps({"type": "error", "message": err_font}, ensure_ascii=False))
                return 1
            print(f"[خطأ] {err_font}", file=sys.stderr)
            return 1

    if args.command == "history":
        summary = DevGamesHistory.load_summary(engine_filter=getattr(args, "engine", None))
        if getattr(args, "as_json", False):
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        print(f"=== سجل الألعاب المعرّبة ({summary['total_games']}) ===")
        counts = summary.get("by_engine_counts") or {}
        if counts:
            print("حسب المحرك:")
            for eng_name, cnt in counts.items():
                print(f"  • {eng_name}: {cnt}")
        games = summary.get("games") or []
        if not games:
            print("لا توجد ألعاب مسجلة حتى الآن.")
        else:
            print("\nالقائمة:")
            for idx, g in enumerate(games, start=1):
                print(
                    f"  [{idx}] {g.get('game_name')} | {g.get('engine')} ({g.get('architecture')}) "
                    f"| الحالة: {g.get('last_status')} | المترجمة: {g.get('translated_lines', 0)} "
                    f"| {g.get('game_dir')}"
                )
        return 0

    engine_options = {
        "rpgmaker_text_fix": not getattr(args, "no_rpgmaker_text_fix", False),
        "rpgmaker_text_fix_mode": getattr(args, "rpgmaker_text_mode", "word"),
        "deep_scan": not getattr(args, "fast_scan", False),
        "unreal_aes_key": getattr(args, "aes_key", None),
    }
    pipeline = AutoTranslatorPipeline(
        shape_arabic=not getattr(args, "no_shape", False),
        engine_options=engine_options,
        use_glossary=not getattr(args, "no_glossary", False),
        glossary_path=getattr(args, "glossary", None),
        font_path=getattr(args, "font", None),
    )

    if args.command == "scan":
        report = pipeline.scan(args.game_dir)
        _print_scan_report(report)
        return 0 if report.success else 1

    if args.command == "scan-worker":
        proto_out = sys.stdout
        emit_lock = threading.Lock()

        def _emit_scan_json(payload: dict) -> None:
            line = json.dumps(payload, ensure_ascii=False)
            with emit_lock:
                try:
                    proto_out.write(line + "\n")
                    proto_out.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass

        def _emit(stage: str, detail: str) -> None:
            _emit_scan_json({"type": "status", "stage": stage, "detail": detail})

        sys.stdout = sys.stderr
        try:
            report = pipeline.scan(args.game_dir, status_cb=_emit)
            _emit_scan_json({"type": "done", "report": report.to_dict()})
            return 0
        except Exception as exc:
            _emit_scan_json({"type": "error", "message": str(exc)})
            return 1
        finally:
            sys.stdout = proto_out

    if args.command == "translate-worker":
        proto_out = sys.stdout
        cancel_ev = threading.Event()
        emit_lock = threading.Lock()

        def _emit_json(payload: dict) -> None:
            line = json.dumps(payload, ensure_ascii=False)
            with emit_lock:
                try:
                    proto_out.write(line + "\n")
                    proto_out.flush()
                except (BrokenPipeError, OSError, ValueError):
                    cancel_ev.set()

        def _emit_status(stage: str, detail: str) -> None:
            _emit_json({"type": "status", "stage": stage, "detail": detail})

        def _emit_progress(cur: int, total: int) -> None:
            _emit_json({"type": "progress", "cur": cur, "total": total})

        def _watch_stdin() -> None:
            try:
                for raw_ln in sys.stdin:
                    if raw_ln.strip().lower() == "cancel":
                        cancel_ev.set()
                        break
            except Exception:
                pass

        threading.Thread(target=_watch_stdin, daemon=True).start()

        sys.stdout = sys.stderr
        try:
            report = pipeline.translate(
                args.game_dir,
                dry_run=args.dry_run,
                skip_inject=args.skip_inject,
                progress_cb=_emit_progress,
                cancel_event=cancel_ev,
                status_cb=_emit_status,
                clear_cache=getattr(args, "clear_cache", False),
            )
            _emit_json({"type": "done", "report": report.to_dict()})
            if getattr(report, "interrupted", False):
                return 130
            return 0 if report.success else 1
        except Exception as exc:
            _emit_json({"type": "error", "message": str(exc)})
            return 1
        finally:
            sys.stdout = proto_out

    if args.command == "translate":
        def _progress(cur: int, total: int) -> None:
            print(f"جاري الترجمة: الدفعة {cur} / {total}...")

        try:
            report = pipeline.translate(
                args.game_dir,
                dry_run=args.dry_run,
                skip_inject=args.skip_inject,
                progress_cb=_progress,
                clear_cache=getattr(args, "clear_cache", False),
            )
        except KeyboardInterrupt:
            print("\n[إيقاف آمن] تم حفظ التقدم المكتمل على القرص ولم تُعدّل ملفات اللعبة.")
            return 130
        _print_scan_report(report)
        if report.stats:
            st = report.stats
            print("\n=== إحصائيات الترجمة ===")
            print(
                f"إجمالي النصوص: {st.total_keys} | القابلة للترجمة: {st.translatable_keys} | "
                f"الأسطر الفريدة: {st.unique_lines} | من القاموس: {st.glossary_hits} | "
                f"من الكاش: {st.cached_lines} | الدفعات المرسلة: {st.batches_sent} | "
                f"متغيرات مُصلحة: {st.repaired_placeholders}"
            )
        if report.injection:
            inj = report.injection
            print("\n=== نتيجة حقن الخط ===")
            print(f"الأسلوب: {inj.method} | النجاح: {'نعم' if inj.success else 'لا'} | {inj.message}")
        if getattr(report, "interrupted", False):
            print("\n[إيقاف آمن] تم حفظ التقدم بأمان ولم تُعدّل ملفات اللعبة الأصلية.")
            return 130
        return 0 if report.success else 1

    if args.command == "rollback":
        restored, warnings = pipeline.rollback(
            args.game_dir, clear_cache=getattr(args, "clear_cache", False)
        )
        print(f"الملفات المسترجعة ({len(restored)}):")
        for rel in restored:
            print(f"  ✓ {rel}")
        for w in warnings:
            print(f"[تحذير] {w}")
        return 0

    if args.command == "recover":
        recovered, restored, warnings = pipeline.recover(args.game_dir)
        summary = TransactionJournal.get_interrupted_session_summary(args.game_dir)
        if recovered:
            print(f"تمت استعادة ({len(restored)}) ملفاً بعد التوقف أثناء الالتزام:")
            for rel in restored:
                print(f"  ✓ {rel}")
        elif summary.get("has_interrupted"):
            print(
                f"تقدم محفوظ بأمان ({summary.get('completed_lines', 0)}/"
                f"{summary.get('total_unique_lines', 0)}) — ملفات اللعبة سليمة ولم تُمس."
            )
        else:
            print("ملفات اللعبة سليمة ولا توجد جلسة التزام عالقة.")
        for w in warnings:
            print(f"[تحذير] {w}")
        return 0

    if args.command == "update-font":
        report = pipeline.update_font(args.game_dir, font_path=args.font)
        if report.injection:
            inj = report.injection
            print(f"الأسلوب: {inj.method} | النجاح: {'نعم' if inj.success else 'لا'} | {inj.message}")
        for e in report.errors:
            print(f"[خطأ] {e}")
        return 0 if report.success else 1

    if args.command == "translate-captured":
        def _cap_progress(cur: int, total: int) -> None:
            print(f"جاري ترجمة الملتقطات: الدفعة {cur} / {total}...")

        try:
            report = pipeline.translate_captured_texts(
                args.game_dir,
                skip_inject=args.skip_inject,
                progress_cb=_cap_progress,
                clear_cache=getattr(args, "clear_cache", False),
            )
        except KeyboardInterrupt:
            print("\n[إيقاف آمن] تم إيقاف ترجمة النصوص الملتقطة بأمان.")
            return 130
        _print_scan_report(report)
        if report.stats:
            st = report.stats
            print(
                f"\nالنصوص الملتقطة المترجمة: {st.translatable_keys} / {st.total_keys} "
                f"(من القاموس: {st.glossary_hits})"
            )
        if getattr(report, "interrupted", False):
            return 130
        return 0 if report.success else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
